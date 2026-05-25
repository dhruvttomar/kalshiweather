"""
Comprehensive 3-component strategy backtest  |  2021–2025  |  All 20 Kalshi cities

Component 1 — Morning Forecast Bet
  Fire at 9am local. Use GFS daily-max forecast as proxy for what the market
  knows in the morning. Only for cities where GFS bracket accuracy >= MORNING_MIN_ACC.
  Price assumption: MORNING_PRICE_CENTS (sensitivity tested 10–35¢).

Component 2 — Post-Peak Bet
  Monitor hourly temps. Once the running max has not been exceeded for
  PEAK_CONFIRM_HOURS consecutive hours AND current hour >= MIN_BET_HOUR,
  bet the running-max bracket. Hard cutoff at MAX_BET_HOUR.
  Price assumption: POSTPEAK_PRICE_CENTS (sensitivity tested 75–92¢).

Component 3 — 11pm Fallback
  Any city without a bet by 23:00 local gets a bet at 23:00 on the
  observed running max. Win rate is near-100%; margin thin.
  Price assumption: FALLBACK_PRICE_CENTS (sensitivity tested 88–96¢).

Priority: if a bet is already placed for a city (morning OR post-peak),
skip later components for that city that day.

Outputs:
  results/strategy_peak_timing.csv       — peak hour distributions per city/season
  results/strategy_component_summary.csv — per-city win rates and EV per component
  results/strategy_combined.csv          — combined strategy daily simulation
  results/strategy_price_sensitivity.csv — EV across price assumptions
"""

import os, time
import numpy as np
import pandas as pd
import requests
from tabulate import tabulate

IEM_ASOS_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"

# ── Config ────────────────────────────────────────────────────────────────────

START_DATE = "2021-01-01"
END_DATE   = "2025-12-31"

# Strategy parameters
MIN_BET_HOUR        = 13    # don't bet before 1pm local (post-peak component)
MAX_BET_HOUR        = 20    # hard cutoff for post-peak bet (8pm local)
PEAK_CONFIRM_HOURS  = 2     # hours without new high before peak is "confirmed"
BOUNDARY_BUFFER_F   = 0.6   # skip if within this many °F of bracket rounding boundary
BET_SIZE_USD        = 2.0

# Default price assumptions (cents per contract)
MORNING_PRICE_CENTS  = 15
POSTPEAK_PRICE_CENTS = 85
FALLBACK_PRICE_CENTS = 92

# Minimum GFS bracket accuracy for a city to qualify for morning bets
MORNING_MIN_ACC = 0.0  # show all cities; filter manually from results

SEASONS = {
    "DJF": [12, 1, 2],
    "MAM": [3, 4, 5],
    "JJA": [6, 7, 8],
    "SON": [9, 10, 11],
}

# ── City master table ─────────────────────────────────────────────────────────

CITIES = [
    # name,          stem,            station, lat,    lon,      tz,                   gfs_stem
    ("San Antonio",  "San_Antonio",   "KSAT",  29.53, -98.47,  "America/Chicago",     "San_Antonio"),
    ("Houston",      "Houston",       "KHOU",  29.65, -95.28,  "America/Chicago",     "Houston"),
    ("Las Vegas",    "Las_Vegas",     "KLAS",  36.08,-115.15,  "America/Los_Angeles", "Las_Vegas"),
    ("Atlanta",      "Atlanta",       "KATL",  33.64, -84.43,  "America/New_York",    "Atlanta"),
    ("Denver",       "Denver",        "KDEN",  39.86,-104.67,  "America/Denver",      "Denver"),
    ("Phoenix",      "Phoenix",       "KPHX",  33.43,-112.01,  "America/Phoenix",     "Phoenix"),
    ("Austin",       "Austin",        "KAUS",  30.19, -97.67,  "America/Chicago",     "Austin"),
    ("Seattle",      "Seattle",       "KSEA",  47.45,-122.31,  "America/Los_Angeles", "Seattle"),
    ("Miami",        "Miami",         "KMIA",  25.80, -80.29,  "America/New_York",    "Miami"),
    ("Boston",       "Boston",        "KBOS",  42.36, -71.01,  "America/New_York",    "Boston"),
    ("Dallas",       "Dallas",        "KDFW",  32.90, -97.04,  "America/Chicago",     "Dallas"),
    ("Minneapolis",  "Minneapolis",   "KMSP",  44.88, -93.22,  "America/Chicago",     "Minneapolis"),
    ("LA",           "Los_Angeles",   "KLAX",  33.94,-118.41,  "America/Los_Angeles", "Los_Angeles"),
    ("San Francisco","San_Francisco", "KSFO",  37.62,-122.38,  "America/Los_Angeles", "San_Francisco"),
    ("New Orleans",  "New_Orleans",   "KMSY",  29.99, -90.26,  "America/Chicago",     "New_Orleans"),
    ("Oklahoma City","Oklahoma_City", "KOKC",  35.39, -97.60,  "America/Chicago",     "Oklahoma_City"),
    ("Philadelphia", "Philadelphia",  "KPHL",  39.87, -75.24,  "America/New_York",    "Philadelphia"),
    ("Chicago",      "Chicago",       "KORD",  41.98, -87.91,  "America/Chicago",     "Chicago"),
    ("NYC",          "NYC",           "KJFK",  40.64, -73.78,  "America/New_York",    "NYC"),
    ("Washington DC","Washington_DC", "KDCA",  38.85, -77.04,  "America/New_York",    "Washington_DC"),
]

# ── Bracket helpers ───────────────────────────────────────────────────────────

def bracket_floor(t_int: int, offset: int) -> int:
    return t_int - ((t_int - offset) % 2)

def near_boundary(temp_f: float, floor_s: int, buf: float = BOUNDARY_BUFFER_F) -> bool:
    return (abs(temp_f - (floor_s - 0.5)) < buf or
            abs(temp_f - (floor_s + 1 + 0.5)) < buf)

def bracket_match(obs_f: float, act_f: float) -> str:
    """Returns 'win', 'loss', or 'skip' averaged across both bracket alignments."""
    results = []
    for offset in [0, 1]:
        t_obs = round(obs_f)
        lo = bracket_floor(t_obs, offset)
        if near_boundary(obs_f, lo):
            results.append("skip")
            continue
        t_act = round(act_f)
        if bracket_floor(t_act, offset) == lo:
            results.append("win")
        else:
            results.append("loss")
    wins   = results.count("win")
    losses = results.count("loss")
    skips  = results.count("skip")
    if skips == 2:
        return "skip"
    if wins > losses:
        return "win"
    if losses > wins:
        return "loss"
    return "skip"  # tie → conservative skip

# ── Data fetching ─────────────────────────────────────────────────────────────

def load_hourly(stem: str, lat: float, lon: float, tz: str) -> pd.DataFrame:
    """Load or fetch hourly temperature data from Open-Meteo archive."""
    cache = f"data/{stem}.csv"
    if os.path.exists(cache):
        df = pd.read_csv(cache, parse_dates=["date"])
        df = df[df["date"] >= START_DATE]
        return df

    print(f"    Fetching hourly data for {stem}...", end=" ", flush=True)
    url = "https://archive-api.open-meteo.com/v1/archive"
    params = {
        "latitude": lat, "longitude": lon,
        "start_date": START_DATE, "end_date": END_DATE,
        "hourly": "temperature_2m",
        "temperature_unit": "fahrenheit",
        "timezone": tz,
    }
    try:
        r = requests.get(url, params=params, timeout=60)
        r.raise_for_status()
        data = r.json()
        times = data["hourly"]["time"]
        temps = data["hourly"]["temperature_2m"]
        rows = []
        for t, temp in zip(times, temps):
            if temp is None:
                continue
            dt = pd.to_datetime(t)
            rows.append({
                "date": dt.date(),
                "hour": dt.hour,
                "temp_f": temp,
            })
        df = pd.DataFrame(rows)
        df["date"] = pd.to_datetime(df["date"])
        df.to_csv(cache, index=False)
        print(f"done ({len(df)} rows)")
        time.sleep(0.5)
        return df
    except Exception as e:
        print(f"FAILED: {e}")
        return pd.DataFrame()


def load_gfs_forecast(stem: str, lat: float, lon: float, tz: str) -> pd.Series:
    """Load or fetch GFS seamless daily-max forecast from Open-Meteo historical forecast API."""
    cache = f"data/forecasts/{stem}_gfs_seamless.csv"
    if os.path.exists(cache):
        df = pd.read_csv(cache, parse_dates=["date"])
        return df.set_index("date")["high_f"]

    print(f"    Fetching GFS forecast for {stem}...", end=" ", flush=True)
    url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat, "longitude": lon,
        "start_date": "2022-01-01", "end_date": END_DATE,
        "daily": "temperature_2m_max",
        "temperature_unit": "fahrenheit",
        "timezone": tz,
        "models": "gfs_seamless",
    }
    try:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        df = pd.DataFrame({
            "date": pd.to_datetime(data["daily"]["time"]),
            "high_f": data["daily"]["temperature_2m_max"],
        }).dropna()
        os.makedirs("data/forecasts", exist_ok=True)
        df.to_csv(cache, index=False)
        print(f"done ({len(df)} days)")
        time.sleep(0.5)
        return df.set_index("date")["high_f"]
    except Exception as e:
        print(f"FAILED: {e}")
        return pd.Series(dtype=float)


def load_iem_daily(station: str, tz: str) -> pd.Series:
    """Load or fetch IEM ASOS daily max temperature (°F). Same source as forecast_accuracy.py."""
    cache = f"data/iem/{station}.csv"
    if os.path.exists(cache):
        df = pd.read_csv(cache, parse_dates=["date"])
        s = df.set_index("date")["high_f"]
        return s[s.index >= START_DATE]

    print(f"    Fetching IEM ASOS for {station}...", end=" ", flush=True)
    params = {
        "station": station, "data": "tmpf",
        "year1": "2021", "month1": "1",  "day1": "1",
        "year2": "2025", "month2": "12", "day2": "31",
        "tz": tz, "format": "comma", "latlon": "no",
        "direct": "no", "report_type": "3",
    }
    try:
        r = requests.get(IEM_ASOS_URL, params=params, timeout=60)
        r.raise_for_status()
        records = []
        for line in r.text.strip().split("\n"):
            if line.startswith("#") or not line.strip():
                continue
            parts = line.split(",")
            if len(parts) < 3:
                continue
            try:
                dt  = pd.to_datetime(parts[1].strip())
                val = float(parts[2].strip())
                if val > -99:
                    records.append({"date": dt, "temp_f": val})
            except Exception:
                continue
        os.makedirs("data/iem", exist_ok=True)
        df = pd.DataFrame(records)
        daily = df.groupby(df["date"].dt.date)["temp_f"].max().reset_index()
        daily.columns = ["date", "high_f"]
        daily["date"] = pd.to_datetime(daily["date"])
        daily.to_csv(cache, index=False)
        s = daily.set_index("date")["high_f"]
        result = s[s.index >= START_DATE]
        print(f"done ({len(result)} days)")
        time.sleep(0.3)
        return result
    except Exception as e:
        print(f"FAILED: {e}")
        return pd.Series(dtype=float)


# ── Peak timing analysis ──────────────────────────────────────────────────────

def peak_timing_stats(df: pd.DataFrame, city_name: str) -> dict:
    """For each day, find the hour the daily high occurred. Return distribution stats."""
    records = []
    for date, day in df.groupby("date"):
        day = day.sort_values("hour")
        if day.empty:
            continue
        peak_hour = day.loc[day["temp_f"].idxmax(), "hour"]
        actual_high = day["temp_f"].max()
        month = pd.Timestamp(date).month
        records.append({"date": date, "peak_hour": peak_hour,
                        "actual_high": actual_high, "month": month})

    peak_df = pd.DataFrame(records)
    if peak_df.empty:
        return {}

    def season(m):
        for s, months in SEASONS.items():
            if m in months:
                return s
        return "?"

    peak_df["season"] = peak_df["month"].apply(season)

    stats = {
        "city": city_name,
        "median_peak_hour": int(peak_df["peak_hour"].median()),
        "p80_peak_hour": int(peak_df["peak_hour"].quantile(0.80)),
        "p90_peak_hour": int(peak_df["peak_hour"].quantile(0.90)),
        "p95_peak_hour": int(peak_df["peak_hour"].quantile(0.95)),
        "days": len(peak_df),
    }
    for season_name in ["DJF", "MAM", "JJA", "SON"]:
        sub = peak_df[peak_df["season"] == season_name]
        if len(sub) > 10:
            stats[f"median_{season_name}"] = int(sub["peak_hour"].median())
            stats[f"p80_{season_name}"]    = int(sub["peak_hour"].quantile(0.80))

    return stats


# ── Strategy component simulations ───────────────────────────────────────────

def sim_postpeak(df: pd.DataFrame, gfs: pd.Series, city_name: str) -> pd.DataFrame:
    """
    Simulate post-peak bets. For each day, scan hours >= MIN_BET_HOUR.
    Bet when the running max hasn't changed for PEAK_CONFIRM_HOURS consecutive hours.
    Hard cutoff at MAX_BET_HOUR. Returns one row per day.
    """
    rows = []
    for date, day in df.groupby("date"):
        day = day.sort_values("hour")
        actual_high = day["temp_f"].max()
        month = pd.Timestamp(date).month

        running_max = day[day["hour"] < MIN_BET_HOUR]["temp_f"].max() if not day[day["hour"] < MIN_BET_HOUR].empty else -999
        last_new_max_hour = -999
        bet_hour = None
        observed_at_bet = None

        for _, row in day[day["hour"] >= MIN_BET_HOUR].iterrows():
            h, t = row["hour"], row["temp_f"]
            if t > running_max:
                running_max = t
                last_new_max_hour = h
            if (last_new_max_hour >= MIN_BET_HOUR and
                    h - last_new_max_hour >= PEAK_CONFIRM_HOURS and
                    h <= MAX_BET_HOUR):
                bet_hour = h
                observed_at_bet = running_max
                break

        if bet_hour is None or observed_at_bet is None:
            rows.append({"date": date, "city": city_name, "component": "postpeak",
                         "result": "no_bet_window", "bet_hour": None,
                         "observed_f": None, "actual_high": actual_high, "month": month})
            continue

        result = bracket_match(observed_at_bet, actual_high)
        rows.append({"date": date, "city": city_name, "component": "postpeak",
                     "result": result, "bet_hour": bet_hour,
                     "observed_f": round(observed_at_bet, 1),
                     "actual_high": round(actual_high, 1), "month": month})

    return pd.DataFrame(rows)


def bracket_match_morning(forecast_f: float, actual_f: float) -> str:
    """
    Morning bet accuracy: we SEE the live Kalshi market so we know the
    exact bracket alignment. Check if GFS forecast lands in the same bracket
    as the actual high under EITHER alignment (same logic as forecast_accuracy.py).
    Apply boundary buffer only to the forecast (if forecast is on a boundary,
    we'd see two plausible brackets and should skip).
    """
    t_fore = round(forecast_f)
    t_act  = round(actual_f)
    for offset in [0, 1]:
        lo_fore = bracket_floor(t_fore, offset)
        # Skip if forecast is within buffer of the bracket's rounding boundaries
        if near_boundary(forecast_f, lo_fore):
            continue
        lo_act = bracket_floor(t_act, offset)
        if lo_fore == lo_act:
            return "win"
    # If both alignments skipped due to boundary, return skip; else loss
    both_boundary = all(near_boundary(forecast_f, bracket_floor(t_fore, off)) for off in [0, 1])
    return "skip" if both_boundary else "loss"


def sim_morning(df: pd.DataFrame, gfs: pd.Series, iem: pd.Series, city_name: str) -> pd.DataFrame:
    """
    Simulate morning forecast bets. Ground truth = IEM ASOS daily max (actual station
    observations, same as Kalshi settlement source). GFS daily-max = morning forecast proxy.
    """
    rows = []
    all_dates = df["date"].unique()
    for date in all_dates:
        ts    = pd.Timestamp(date)
        month = ts.month

        # Ground truth from IEM ASOS (station observations)
        if ts not in iem.index or pd.isna(iem[ts]):
            continue
        actual_high = iem[ts]

        if ts not in gfs.index or pd.isna(gfs[ts]):
            rows.append({"date": date, "city": city_name, "component": "morning",
                         "result": "no_forecast", "bet_hour": 9,
                         "observed_f": None, "actual_high": actual_high, "month": month})
            continue

        forecast_f = gfs[ts]
        result = bracket_match_morning(forecast_f, actual_high)
        rows.append({"date": date, "city": city_name, "component": "morning",
                     "result": result, "bet_hour": 9,
                     "observed_f": round(forecast_f, 1),
                     "actual_high": round(actual_high, 1), "month": month})

    return pd.DataFrame(rows)


def sim_fallback(df: pd.DataFrame, city_name: str) -> pd.DataFrame:
    """
    Simulate 11pm fallback. Running max at hour 23 (or latest available) vs actual high.
    """
    rows = []
    for date, day in df.groupby("date"):
        day = day.sort_values("hour")
        actual_high = day["temp_f"].max()
        month = pd.Timestamp(date).month

        late = day[day["hour"] <= 23]
        if late.empty:
            continue
        observed = late["temp_f"].max()
        result = bracket_match(observed, actual_high)
        rows.append({"date": date, "city": city_name, "component": "fallback",
                     "result": result, "bet_hour": 23,
                     "observed_f": round(observed, 1),
                     "actual_high": round(actual_high, 1), "month": month})

    return pd.DataFrame(rows)


# ── Combined strategy simulation ──────────────────────────────────────────────

def pnl(wins: float, bets: float, price_cents: int) -> float:
    contracts = BET_SIZE_USD / (price_cents / 100)
    return wins * contracts * 1.00 - bets * contracts * (price_cents / 100)


def component_metrics(sim_df: pd.DataFrame, price_cents: int) -> dict:
    bets    = sim_df[sim_df["result"].isin(["win", "loss"])]
    wins    = (bets["result"] == "win").sum()
    losses  = (bets["result"] == "loss").sum()
    skips   = (sim_df["result"] == "skip").sum()
    no_bet  = (sim_df["result"].isin(["no_bet_window", "no_forecast"])).sum()
    n_bets  = wins + losses
    wr      = wins / n_bets * 100 if n_bets > 0 else 0
    ev_per_dollar = (wr / 100) - (price_cents / 100)
    total_pnl = pnl(wins, n_bets, price_cents)
    return {
        "days": len(sim_df),
        "bets": int(n_bets),
        "wins": int(wins),
        "losses": int(losses),
        "skips": int(skips),
        "no_bet": int(no_bet),
        "win_rate": round(wr, 1),
        "ev_per_dollar": round(ev_per_dollar, 3),
        "total_pnl": round(total_pnl, 0),
    }


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    os.makedirs("results", exist_ok=True)
    os.makedirs("data/forecasts", exist_ok=True)

    # ── Pass 1: load data, compute peak timing ────────────────────────────────
    print("\n" + "="*70)
    print("LOADING DATA & COMPUTING PEAK TIMING")
    print("="*70)

    all_hourly  = {}
    all_gfs     = {}
    all_iem     = {}
    peak_rows   = []
    morning_eligible = {}  # city → gfs bracket accuracy

    for (name, stem, station, lat, lon, tz, gfs_stem) in CITIES:
        print(f"\n  {name}")

        df = load_hourly(stem, lat, lon, tz)
        if df.empty:
            print(f"    SKIP — no hourly data")
            continue
        all_hourly[name] = df

        gfs = load_gfs_forecast(gfs_stem, lat, lon, tz)
        all_gfs[name] = gfs

        iem = load_iem_daily(station, tz)
        all_iem[name] = iem

        stats = peak_timing_stats(df, name)
        if stats:
            peak_rows.append(stats)
            print(f"    Peak: median={stats['median_peak_hour']}h  "
                  f"p80={stats['p80_peak_hour']}h  p90={stats['p90_peak_hour']}h  "
                  f"p95={stats['p95_peak_hour']}h  ({stats['days']} days)")

    peak_df = pd.DataFrame(peak_rows)

    # ── Pass 2: GFS morning accuracy ──────────────────────────────────────────
    print("\n" + "="*70)
    print("GFS MORNING FORECAST ACCURACY (bracket hit rate)")
    print("="*70)

    gfs_acc_rows = []
    for name in all_hourly:
        df  = all_hourly[name]
        gfs = all_gfs.get(name, pd.Series(dtype=float))
        iem = all_iem.get(name, pd.Series(dtype=float))
        if gfs.empty or iem.empty:
            continue
        sim = sim_morning(df, gfs, iem, name)
        m   = component_metrics(sim, MORNING_PRICE_CENTS)
        morning_eligible[name] = m["win_rate"]
        gfs_acc_rows.append({"city": name, **m,
                              "eligible": "YES" if m["win_rate"] >= MORNING_MIN_ACC else "no"})
        print(f"  {name:15s}  bracket_acc={m['win_rate']:5.1f}%  "
              f"bets={m['bets']:4d}  {'✓ morning eligible' if m['win_rate'] >= MORNING_MIN_ACC else ''}")

    # ── Pass 3: per-city component simulation ─────────────────────────────────
    print("\n" + "="*70)
    print("COMPONENT SIMULATION (per city, per component)")
    print("="*70)

    comp_rows = []
    combined_days = []  # one row per city-day for combined strategy

    for name in all_hourly:
        df  = all_hourly[name]
        gfs = all_gfs.get(name, pd.Series(dtype=float))

        iem    = all_iem.get(name, pd.Series(dtype=float))
        pp_sim = sim_postpeak(df, gfs, name)
        fb_sim = sim_fallback(df, name)
        mo_sim = sim_morning(df, gfs, iem, name) if morning_eligible.get(name, 0) >= MORNING_MIN_ACC else None

        pp_m  = component_metrics(pp_sim, POSTPEAK_PRICE_CENTS)
        fb_m  = component_metrics(fb_sim, FALLBACK_PRICE_CENTS)

        comp_rows.append({"city": name, "component": "postpeak", **pp_m})
        comp_rows.append({"city": name, "component": "fallback", **fb_m})
        if mo_sim is not None:
            mo_m = component_metrics(mo_sim, MORNING_PRICE_CENTS)
            comp_rows.append({"city": name, "component": "morning", **mo_m})

        # Combined strategy: morning → postpeak → fallback (first bet wins)
        pp_by_date  = pp_sim.set_index("date")
        fb_by_date  = fb_sim.set_index("date")
        mo_by_date  = mo_sim.set_index("date") if mo_sim is not None else None

        for date in pp_by_date.index:
            mo_row = mo_by_date.loc[date] if (mo_by_date is not None and date in mo_by_date.index) else None
            pp_row = pp_by_date.loc[date] if date in pp_by_date.index else None
            fb_row = fb_by_date.loc[date] if date in fb_by_date.index else None

            chosen = None
            price  = None

            # Morning first (if eligible and has forecast)
            if mo_row is not None and mo_row["result"] not in ("no_forecast", "skip"):
                chosen = mo_row
                price  = MORNING_PRICE_CENTS

            # Post-peak if no morning bet
            if chosen is None and pp_row is not None and pp_row["result"] not in ("no_bet_window", "skip"):
                chosen = pp_row
                price  = POSTPEAK_PRICE_CENTS

            # 11pm fallback if still no bet
            if chosen is None and fb_row is not None and fb_row["result"] not in ("skip",):
                chosen = fb_row
                price  = FALLBACK_PRICE_CENTS

            if chosen is not None and chosen["result"] in ("win", "loss"):
                combined_days.append({
                    "city": name, "date": date,
                    "component": chosen["component"],
                    "result": chosen["result"],
                    "price_cents": price,
                    "observed_f": chosen["observed_f"],
                    "actual_high": chosen["actual_high"],
                    "month": chosen["month"],
                })

        print(f"  {name:15s}  "
              f"pp={pp_m['win_rate']:5.1f}% ({pp_m['bets']:4d} bets)  "
              f"fb={fb_m['win_rate']:5.1f}% ({fb_m['bets']:4d} bets)"
              + (f"  mo={mo_m['win_rate']:5.1f}% ({mo_m['bets']:4d} bets)" if mo_sim is not None else ""))

    # ── Reports ───────────────────────────────────────────────────────────────

    print("\n" + "="*70)
    print("PEAK TIMING  (local hour when daily high occurs)")
    print("="*70)
    peak_cols = ["city", "days", "median_peak_hour", "p80_peak_hour",
                 "p90_peak_hour", "p95_peak_hour",
                 "median_JJA", "p80_JJA", "median_DJF", "p80_DJF"]
    avail = [c for c in peak_cols if c in peak_df.columns]
    print(tabulate(peak_df[avail].fillna("—"),
                   headers=avail, tablefmt="rounded_outline", showindex=False))

    print("\n" + "="*70)
    print(f"COMPONENT PERFORMANCE  (postpeak @ {POSTPEAK_PRICE_CENTS}¢  |  "
          f"morning @ {MORNING_PRICE_CENTS}¢  |  fallback @ {FALLBACK_PRICE_CENTS}¢)")
    print("="*70)
    comp_df = pd.DataFrame(comp_rows)
    pivot = (comp_df.groupby(["city", "component"])
             .agg(bets=("bets","first"), win_rate=("win_rate","first"),
                  total_pnl=("total_pnl","first"))
             .reset_index())
    print(tabulate(pivot.sort_values(["city","component"]),
                   headers=["City","Component","Bets","Win%","P&L($)"],
                   tablefmt="rounded_outline", showindex=False, floatfmt=".1f"))

    # ── Combined ──────────────────────────────────────────────────────────────
    print("\n" + "="*70)
    print("COMBINED STRATEGY (morning → postpeak → fallback)")
    print("="*70)

    comb_df = pd.DataFrame(combined_days)
    if comb_df.empty:
        print("No combined data.")
    else:
        wins_total   = (comb_df["result"] == "win").sum()
        bets_total   = len(comb_df)
        wr_total     = wins_total / bets_total * 100
        pnl_parts    = []
        for comp, price in [("morning", MORNING_PRICE_CENTS),
                             ("postpeak", POSTPEAK_PRICE_CENTS),
                             ("fallback", FALLBACK_PRICE_CENTS)]:
            sub = comb_df[comb_df["component"] == comp]
            w   = (sub["result"] == "win").sum()
            b   = len(sub)
            pnl_parts.append(pnl(w, b, price))

        total_pnl_combined = sum(pnl_parts)

        # Per-city combined summary
        per_city = []
        for city, grp in comb_df.groupby("city"):
            w  = (grp["result"] == "win").sum()
            b  = len(grp)
            wr = w / b * 100 if b > 0 else 0
            city_pnl = 0.0
            for comp, price in [("morning", MORNING_PRICE_CENTS),
                                  ("postpeak", POSTPEAK_PRICE_CENTS),
                                  ("fallback", FALLBACK_PRICE_CENTS)]:
                sub = grp[grp["component"] == comp]
                wi  = (sub["result"] == "win").sum()
                bi  = len(sub)
                city_pnl += pnl(wi, bi, price)
            by_comp = grp["component"].value_counts().to_dict()
            per_city.append({
                "city": city,
                "total_bets": b,
                "win_rate": round(wr, 1),
                "morning_bets": by_comp.get("morning", 0),
                "postpeak_bets": by_comp.get("postpeak", 0),
                "fallback_bets": by_comp.get("fallback", 0),
                "pnl_usd": round(city_pnl, 0),
            })

        pc_df = pd.DataFrame(per_city).sort_values("win_rate", ascending=False)
        print(tabulate(pc_df, headers=["City","Bets","Win%","Morning","PostPeak","Fallback","P&L($)"],
                       tablefmt="rounded_outline", showindex=False, floatfmt=".1f"))

        print(f"\nOverall win rate  : {wr_total:.1f}%")
        print(f"Total bets        : {bets_total:,}  over {comb_df['city'].nunique()} cities × 5 years")
        print(f"Total P&L         : ${total_pnl_combined:+,.0f}  "
              f"(morning @ {MORNING_PRICE_CENTS}¢ / postpeak @ {POSTPEAK_PRICE_CENTS}¢ / fallback @ {FALLBACK_PRICE_CENTS}¢)")

        # Component share
        print(f"\nBet source breakdown:")
        for comp in ["morning", "postpeak", "fallback"]:
            n = (comb_df["component"] == comp).sum()
            print(f"  {comp:10s}: {n:5d} bets ({n/bets_total*100:.1f}%)")

        # Seasonal breakdown
        print("\nSeasonal win rates (combined strategy):")
        def get_season(m):
            for s, months in SEASONS.items():
                if m in months: return s
            return "?"
        comb_df["season"] = comb_df["month"].apply(get_season)
        for season in ["DJF", "MAM", "JJA", "SON"]:
            sub = comb_df[comb_df["season"] == season]
            if sub.empty: continue
            w = (sub["result"] == "win").sum()
            print(f"  {season}: {w/len(sub)*100:.1f}%  ({len(sub)} bets)")

    # ── Price sensitivity ─────────────────────────────────────────────────────
    print("\n" + "="*70)
    print("PRICE SENSITIVITY (total P&L across assumptions)")
    print("="*70)

    if not comb_df.empty:
        sensitivity_rows = []
        for mo_p in [10, 15, 20, 25]:
            for pp_p in [75, 80, 85, 90]:
                for fb_p in [88, 92, 95]:
                    total = 0.0
                    wr_list = []
                    for comp, price in [("morning", mo_p), ("postpeak", pp_p), ("fallback", fb_p)]:
                        sub = comb_df[comb_df["component"] == comp]
                        w   = (sub["result"] == "win").sum()
                        b   = len(sub)
                        total += pnl(w, b, price)
                        if b > 0: wr_list.append(w / b * 100)
                    sensitivity_rows.append({
                        "morning_¢": mo_p, "postpeak_¢": pp_p, "fallback_¢": fb_p,
                        "total_pnl": round(total, 0),
                    })

        sens_df = pd.DataFrame(sensitivity_rows).sort_values("total_pnl", ascending=False)
        print("Top 10 price combinations by P&L:")
        print(tabulate(sens_df.head(10),
                       headers=["Morning¢","PostPeak¢","Fallback¢","Total P&L($)"],
                       tablefmt="rounded_outline", showindex=False, floatfmt=".0f"))

    # ── Save ──────────────────────────────────────────────────────────────────
    peak_df.to_csv("results/strategy_peak_timing.csv", index=False)
    comp_df.to_csv("results/strategy_component_summary.csv", index=False)
    if not comb_df.empty:
        comb_df.to_csv("results/strategy_combined.csv", index=False)
        sens_df.to_csv("results/strategy_price_sensitivity.csv", index=False)
    print("\nSaved → results/strategy_*.csv")


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    main()
