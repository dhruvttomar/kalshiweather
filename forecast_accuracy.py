"""
Compare same-day daily high temperature forecasts from weather models against
IEM ASOS station data (ground truth) across 12 cities, 2022–2025.

Forecast models tested (via Open-Meteo historical forecast API):
  - GFS seamless   (NOAA/NCEP US model)
  - ICON seamless  (DWD German model)
  - GEM seamless   (Environment Canada)
  - ncep_gfs013    (Higher-res GFS)

Ground truth: Iowa Environmental Mesonet (IEM) ASOS hourly station data.

Metrics:
  MAE    — mean absolute error in °F
  Bias   — mean signed error (positive = forecast runs hot)
  Bracket% — % of days forecast lands in correct 2°F Kalshi bracket
"""

import os, time
import pandas as pd
import requests
from tabulate import tabulate

START_DATE = "2022-01-01"   # most models available from ~2022
END_DATE   = "2025-12-31"

CITIES = [
    ("San Antonio", "KSAT",  29.53, -98.47,  "America/Chicago",     "San_Antonio"),
    ("Houston",     "KHOU",  29.65, -95.28,  "America/Chicago",     "Houston"),
    ("Las Vegas",   "KLAS",  36.08, -115.15, "America/Los_Angeles", "Las_Vegas"),
    ("Atlanta",     "KATL",  33.64, -84.43,  "America/New_York",    "Atlanta"),
    ("Phoenix",     "KPHX",  33.43, -112.01, "America/Phoenix",     "Phoenix"),
    ("Austin",      "KAUS",  30.19, -97.67,  "America/Chicago",     "Austin"),
    ("Seattle",     "KSEA",  47.45, -122.31, "America/Los_Angeles", "Seattle"),
    ("Miami",       "KMIA",  25.80, -80.29,  "America/New_York",    "Miami"),
    ("Boston",      "KBOS",  42.36, -71.01,  "America/New_York",    "Boston"),
    ("Dallas",      "KDFW",  32.90, -97.04,  "America/Chicago",     "Dallas"),
    ("Chicago",     "KORD",  41.98, -87.91,  "America/Chicago",     "Chicago"),
    ("NYC",         "KJFK",  40.64, -73.78,  "America/New_York",    "NYC"),
]

MODELS = {
    "GFS":      "gfs_seamless",
    "ICON":     "icon_seamless",
    "GEM":      "gem_seamless",
    "GFS-13km": "ncep_gfs013",
}


# ── IEM ASOS ground truth ────────────────────────────────────────────────────

def load_iem(station: str, tz: str) -> pd.Series:
    cache = f"data/iem/{station}.csv"
    if os.path.exists(cache):
        df = pd.read_csv(cache, parse_dates=["date"])
        s = df.set_index("date")["high_f"]
        return s[s.index >= START_DATE]

    url = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
    params = {
        "station": station, "data": "tmpf",
        "year1": "2021", "month1": "1",  "day1": "1",
        "year2": "2025", "month2": "12", "day2": "31",
        "tz": tz, "format": "comma", "latlon": "no",
        "direct": "no", "report_type": "3",
    }
    r = requests.get(url, params=params, timeout=60)
    r.raise_for_status()
    records = []
    for line in r.text.strip().split("\n"):
        if line.startswith("#") or not line.strip():
            continue
        parts = line.split(",")
        if len(parts) < 3:
            continue
        try:
            dt = pd.to_datetime(parts[1].strip())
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
    return s[s.index >= START_DATE]


# ── Open-Meteo historical forecast ───────────────────────────────────────────

def fetch_model_forecast(lat, lon, tz, model_key, stem) -> pd.Series:
    cache = f"data/forecasts/{stem}_{model_key}.csv"
    os.makedirs("data/forecasts", exist_ok=True)
    if os.path.exists(cache):
        df = pd.read_csv(cache, parse_dates=["date"])
        return df.set_index("date")["high_f"]

    url = "https://historical-forecast-api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat, "longitude": lon,
        "start_date": START_DATE, "end_date": END_DATE,
        "daily": "temperature_2m_max",
        "temperature_unit": "fahrenheit",
        "timezone": tz,
        "models": model_key,
    }
    try:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        df = pd.DataFrame({
            "date": pd.to_datetime(data["daily"]["time"]),
            "high_f": data["daily"]["temperature_2m_max"],
        }).dropna()
        df.to_csv(cache, index=False)
        return df.set_index("date")["high_f"]
    except Exception as e:
        print(f"    {model_key} failed: {e}")
        return pd.Series(dtype=float)


# ── Metrics ──────────────────────────────────────────────────────────────────

def bracket_floor(n, offset):
    return n - ((n - offset) % 2)

def metrics(pred: pd.Series, actual: pd.Series) -> dict:
    common = pred.dropna().index.intersection(actual.dropna().index)
    if len(common) < 10:
        return {"days": 0, "mae": float("nan"), "bias": float("nan"), "bracket": float("nan")}
    p, a = pred[common], actual[common]
    bracket_hits = sum(
        any(bracket_floor(round(p[d]), off) == bracket_floor(round(a[d]), off)
            for off in [0, 1])
        for d in common
    )
    return {
        "days":    len(common),
        "mae":     round(float(abs(p - a).mean()), 2),
        "bias":    round(float((p - a).mean()), 2),
        "bracket": round(bracket_hits / len(common) * 100, 1),
    }


# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    rows = []
    for city, station, lat, lon, tz, stem in CITIES:
        print(f"  {city}...", end=" ", flush=True)
        iem = load_iem(station, tz)
        if iem.empty:
            print("no IEM data")
            continue

        for model_name, model_key in MODELS.items():
            forecast = fetch_model_forecast(lat, lon, tz, model_key, stem)
            time.sleep(0.2)
            if forecast.empty:
                continue
            m = metrics(forecast, iem)
            if m["days"] < 10:
                continue
            rows.append({"city": city, "model": model_name, **m})

        print(f"done ({len(iem)} IEM days)")

    df = pd.DataFrame(rows)
    if df.empty:
        print("No data.")
        return

    print("\n" + "="*76)
    print(f"FORECAST MODEL ACCURACY vs IEM ASOS  |  {START_DATE} – {END_DATE}")
    print("="*76)
    print(tabulate(
        df[["city","model","days","mae","bias","bracket"]],
        headers=["City","Model","Days","MAE°F","Bias°F","Bracket%"],
        tablefmt="rounded_outline", showindex=False, floatfmt=".2f",
    ))

    print("\n── Average across all cities ──")
    summary = (df.groupby("model")
               .agg(avg_mae=("mae","mean"), avg_bias=("bias","mean"), avg_bracket=("bracket","mean"))
               .round(2).sort_values("avg_mae"))
    print(tabulate(summary,
        headers=["Model","Avg MAE°F","Avg Bias°F","Avg Bracket%"],
        tablefmt="rounded_outline", floatfmt=".2f"))

    print("\n── Best model per city ──")
    best = df.loc[df.groupby("city")["mae"].idxmin()][["city","model","mae","bracket"]]
    print(tabulate(best, headers=["City","Best Model","MAE°F","Bracket%"],
        tablefmt="rounded_outline", showindex=False, floatfmt=".2f"))

    df.to_csv("results/forecast_accuracy.csv", index=False)
    print("\nSaved → results/forecast_accuracy.csv")


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    main()
