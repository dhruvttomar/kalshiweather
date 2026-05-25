"""
Kalshi Temperature Market Prediction Pipeline
==============================================

Pulls live NWS observations + NWS gridded forecast (HRRR-blended) for a Kalshi
temperature market's settlement station, estimates the official daily high
under CLI rules (LST-based day, integer rounding), and outputs a probability
distribution over Kalshi strike brackets.

Key design choices
------------------
1. CLI day window uses fixed-offset Local Standard Time (NOT clock time).
   During DST, the LST day runs from 01:00 to 25:00 local clock time.
2. Daily high = max(observed so far in LST day, forecast max for remaining hours).
3. Uncertainty model collapses as the LST day progresses - if peak heating
   is past, std drops fast; if peak heating is still ahead, HRRR forecast
   error dominates.
4. Bracket probabilities use a normal CDF with a half-degree continuity
   correction since the CLI rounds to whole degrees F.

Requirements
------------
    pip install requests pandas numpy scipy

Optional (for direct HRRR access instead of NWS gridded forecast):
    pip install herbie-data xarray cfgrib

Usage
-----
    python kalshi_temp_predictor.py NYC

    or in code:
        from kalshi_temp_predictor import run, Bracket
        run("NYC", [Bracket(74,75), Bracket(76,77), ...])
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import os
import time
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd
import requests
from scipy.stats import norm

# Optional: load .env if python-dotenv is available
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

try:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding as asym_padding
    _CRYPTO_OK = True
except ImportError:
    _CRYPTO_OK = False

KALSHI_API_BASE = "https://api.elections.kalshi.com/trade-api/v2"


# ============================================================================
# Configuration
# ============================================================================

# Update User-Agent per NWS API policy (they request real contact info).
USER_AGENT = "kalshi-temp-predictor (replace-with-your-email@example.com)"

# Kalshi temperature market stations. ALWAYS verify the settlement station
# on the specific contract before trading - Kalshi can change these.
KALSHI_STATIONS: dict[str, dict] = {
    "NYC": {"icao": "KNYC", "tz": "America/New_York",    "lst_utc_offset": -5, "name": "NYC Central Park"},
    "CHI": {"icao": "KMDW", "tz": "America/Chicago",     "lst_utc_offset": -6, "name": "Chicago Midway"},
    "MIA": {"icao": "KMIA", "tz": "America/New_York",    "lst_utc_offset": -5, "name": "Miami Intl"},
    "AUS": {"icao": "KAUS", "tz": "America/Chicago",     "lst_utc_offset": -6, "name": "Austin Bergstrom"},
    "LAX": {"icao": "KLAX", "tz": "America/Los_Angeles", "lst_utc_offset": -8, "name": "LAX"},
    "PHL": {"icao": "KPHL", "tz": "America/New_York",    "lst_utc_offset": -5, "name": "Philadelphia Intl"},
    "BOS": {"icao": "KBOS", "tz": "America/New_York",    "lst_utc_offset": -5, "name": "Boston Logan"},
    "DEN": {"icao": "KDEN", "tz": "America/Denver",      "lst_utc_offset": -7, "name": "Denver Intl"},
}

# Map predictor city codes → Kalshi series tickers
KALSHI_SERIES: dict[str, str] = {
    "NYC": "KXHIGHNY",
    "CHI": "KXHIGHCHI",
    "MIA": "KXHIGHMIA",
    "AUS": "KXHIGHAUS",
    "LAX": "KXHIGHLAX",
    "PHL": "KXHIGHPHIL",
    "DEN": "KXHIGHTEMPDEN",
    "BOS": "KXHIGHTBOS",
}


def _kalshi_signing_headers(method: str, path: str) -> dict:
    """Sync RSA-PSS signing for Kalshi API — mirrors KalshiClient._signing_headers."""
    if not _CRYPTO_OK:
        raise RuntimeError("cryptography package not installed")
    key_id   = os.environ["KALSHI_API_KEY_ID"]
    key_path = os.environ["KALSHI_KEY_PATH"]
    with open(key_path, "rb") as f:
        private_key = serialization.load_pem_private_key(f.read(), password=None)
    ts        = str(int(time.time() * 1000))
    full_path = f"/trade-api/v2{path}"
    msg       = (ts + method.upper() + full_path).encode()
    sig       = private_key.sign(
        msg,
        asym_padding.PSS(mgf=asym_padding.MGF1(hashes.SHA256()), salt_length=asym_padding.PSS.MAX_LENGTH),
        hashes.SHA256(),
    )
    return {
        "KALSHI-ACCESS-KEY":       key_id,
        "KALSHI-ACCESS-TIMESTAMP": ts,
        "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(),
        "Content-Type":            "application/json",
    }


def fetch_kalshi_brackets(city_code: str, date_suffix: str) -> list["Bracket"]:
    """
    Fetch live Kalshi brackets for a city from the real market.
    Returns a list of Bracket objects sorted by lower bound.
    date_suffix: e.g. '26MAY24'
    """
    series = KALSHI_SERIES.get(city_code)
    if not series:
        raise ValueError(f"No Kalshi series configured for {city_code}")

    path    = "/markets"
    headers = _kalshi_signing_headers("GET", path)
    params  = {"series_ticker": series, "status": "open", "limit": 20}
    r = requests.get(f"{KALSHI_API_BASE}{path}", headers=headers, params=params, timeout=15)
    r.raise_for_status()

    brackets = []
    for m in r.json().get("markets", []):
        if date_suffix not in m["ticker"]:
            continue
        if m.get("strike_type") != "between":
            continue
        lo = m.get("floor_strike")
        hi = m.get("cap_strike")
        if lo is None or hi is None:
            continue
        ya = m.get("yes_ask_dollars")
        yb = m.get("yes_bid_dollars")
        b  = Bracket(int(lo), int(hi))
        b.ticker       = m["ticker"]
        b.yes_ask_cents = round(float(ya) * 100) if ya is not None else None
        b.yes_bid_cents = round(float(yb) * 100) if yb is not None else None
        brackets.append(b)

    return sorted(brackets, key=lambda b: b.lower)


# Station-specific bias correction (°F). Calibrate by comparing your forecast
# vs the published CLI over a few weeks. Some stations consistently report
# warmer/cooler than HRRR predicts due to microclimate (e.g. Central Park's
# urban canopy, Bergstrom's runway thermals).
STATION_BIAS_F: dict[str, float] = {
    # "KNYC": -0.4,  # example
    # "KAUS": +0.6,
}


# ============================================================================
# Time helpers - CRITICAL: CLI uses fixed Local Standard Time, not DST
# ============================================================================

def lst_day_window(date_lst: dt.date, lst_utc_offset: int) -> tuple[dt.datetime, dt.datetime]:
    """
    Return UTC start/end of an LST calendar day.

    NWS CLI defines a day as 00:00 to 23:59:59 Local STANDARD Time, regardless
    of whether DST is in effect locally. For NYC (LST = EST = UTC-5), the
    LST day always starts at 05:00 UTC.

    Args:
        date_lst: The LST calendar date.
        lst_utc_offset: Fixed UTC offset of LST in hours (e.g., -5 for ET).
    """
    tz_lst = dt.timezone(dt.timedelta(hours=lst_utc_offset))
    start_utc = dt.datetime.combine(date_lst, dt.time(0, 0), tzinfo=tz_lst).astimezone(dt.timezone.utc)
    end_utc = start_utc + dt.timedelta(days=1)
    return start_utc, end_utc


def current_lst_date(lst_utc_offset: int) -> dt.date:
    """The LST calendar date corresponding to 'now'."""
    tz_lst = dt.timezone(dt.timedelta(hours=lst_utc_offset))
    return dt.datetime.now(dt.timezone.utc).astimezone(tz_lst).date()


# ============================================================================
# Data fetchers (NWS API - free, no key required)
# ============================================================================

def _nws_get(url: str, **params) -> dict:
    """Wrapped GET with required User-Agent header."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/geo+json"}
    r = requests.get(url, headers=headers, params=params, timeout=15)
    r.raise_for_status()
    return r.json()


def fetch_station_metadata(icao: str) -> dict:
    """Get lat/lon and other metadata for an NWS station."""
    data = _nws_get(f"https://api.weather.gov/stations/{icao}")
    coords = data["geometry"]["coordinates"]  # [lon, lat]
    return {"lat": coords[1], "lon": coords[0], "name": data["properties"]["name"]}


def fetch_observations(icao: str, hours_back: int = 36) -> pd.DataFrame:
    """
    Fetch recent observations from NWS. Updates ~every 5 min for ASOS stations.

    Returns DataFrame with columns: timestamp (UTC tz-aware), temp_f.
    Note: NWS API returns Celsius, we convert to Fahrenheit.
    """
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours_back)).isoformat()
    data = _nws_get(
        f"https://api.weather.gov/stations/{icao}/observations",
        start=start,
        limit=500,
    )

    records = []
    for feat in data.get("features", []):
        props = feat["properties"]
        temp = props.get("temperature", {}).get("value")
        if temp is None:
            continue
        records.append({
            "timestamp": pd.Timestamp(props["timestamp"]),
            "temp_f": temp * 9 / 5 + 32,
        })

    if not records:
        return pd.DataFrame(columns=["timestamp", "temp_f"])
    df = pd.DataFrame(records).sort_values("timestamp").reset_index(drop=True)
    return df


def fetch_gridded_forecast(lat: float, lon: float) -> pd.DataFrame:
    """
    Fetch NWS gridded hourly temperature forecast for a point.

    The NWS gridded forecast is a post-processed blend that includes HRRR
    and RAP for the short range, so it's a reasonable proxy for HRRR
    without needing GRIB parsing. For raw HRRR, use Herbie (see optional
    function below).

    Returns DataFrame with columns: timestamp (UTC tz-aware), temp_f.
    """
    point = _nws_get(f"https://api.weather.gov/points/{lat:.4f},{lon:.4f}")
    forecast_url = point["properties"]["forecastHourly"]
    data = _nws_get(forecast_url)

    records = []
    for period in data["properties"]["periods"]:
        t = period["temperature"]
        unit = period.get("temperatureUnit", "F")
        temp_f = t if unit == "F" else t * 9 / 5 + 32
        records.append({
            "timestamp": pd.Timestamp(period["startTime"]).tz_convert("UTC"),
            "temp_f": float(temp_f),
        })
    return pd.DataFrame(records).sort_values("timestamp").reset_index(drop=True)


def fetch_hrrr_point(lat: float, lon: float, hours_ahead: int = 18) -> Optional[pd.DataFrame]:
    """
    OPTIONAL: Direct HRRR 2-meter temp via the Herbie library.
    Higher resolution than NWS gridded forecast (3 km, hourly updates).
    Skips gracefully if Herbie isn't installed.
    """
    try:
        from herbie import Herbie
        import xarray as xr  # noqa: F401
    except ImportError:
        return None

    now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    # Use a run that's at least 2 hours old to ensure availability
    run_time = now - dt.timedelta(hours=2)

    H = Herbie(run_time.strftime("%Y-%m-%d %H:00"), model="hrrr", product="sfc", fxx=0, verbose=False)
    rows = []
    for fxx in range(0, hours_ahead + 1):
        try:
            H_f = Herbie(run_time.strftime("%Y-%m-%d %H:00"), model="hrrr", product="sfc", fxx=fxx, verbose=False)
            ds = H_f.xarray("TMP:2 m")
            # Find nearest grid point
            abslat = np.abs(ds.latitude - lat)
            abslon = np.abs(ds.longitude - lon)
            c = np.maximum(abslat, abslon)
            iy, ix = np.where(c == c.min())
            temp_k = float(ds.t2m.values[iy[0], ix[0]])
            temp_f = (temp_k - 273.15) * 9 / 5 + 32
            rows.append({
                "timestamp": pd.Timestamp(run_time + dt.timedelta(hours=fxx), tz="UTC"),
                "temp_f": temp_f,
            })
        except Exception:
            continue
    return pd.DataFrame(rows) if rows else None


# ============================================================================
# Daily high estimator
# ============================================================================

@dataclass
class DailyHighEstimate:
    station: str
    lst_date: dt.date
    observed_max_f: float
    observed_max_time_utc: Optional[pd.Timestamp]
    forecast_max_remaining_f: float
    forecast_max_time_utc: Optional[pd.Timestamp]
    estimated_high_f: float
    std_f: float
    hours_remaining: float
    notes: list[str]


def _uncertainty(hours_remaining: float, obs_dominates: bool) -> float:
    """
    Std dev of the estimated high in °F.

    Empirical anchors:
    - HRRR 2m temp RMSE: ~1.5-2.5°F for next 6 hours
    - Once peak heating is past, observed max is locked in (std ~0.3-0.5°F)
    - The CLI rounding adds ~0.3°F of additional discretization noise
    """
    if hours_remaining <= 0.25:
        return 0.3
    if obs_dominates:
        # Past peak; small chance of late-afternoon spike
        return 0.4 + 0.15 * hours_remaining
    # Future high expected, model error dominates
    return 0.8 + 0.4 * np.sqrt(max(hours_remaining, 0.1))


def estimate_daily_high(
    icao: str,
    lst_utc_offset: int,
    obs_df: pd.DataFrame,
    forecast_df: Optional[pd.DataFrame] = None,
    bias_f: float = 0.0,
) -> DailyHighEstimate:
    """Combine observations + forecast for the in-progress LST day."""
    notes: list[str] = []
    today_lst = current_lst_date(lst_utc_offset)
    start_utc, end_utc = lst_day_window(today_lst, lst_utc_offset)
    now_utc = pd.Timestamp.now(tz="UTC")

    # DST flag (for sanity-checking the LST window)
    clock_offset = dt.datetime.now().astimezone().utcoffset()
    if clock_offset is not None:
        clock_hours = int(clock_offset.total_seconds() / 3600)
        if clock_hours != lst_utc_offset:
            notes.append(
                f"DST in effect. LST day = {start_utc:%Y-%m-%d %H:%MZ} to "
                f"{end_utc:%Y-%m-%d %H:%MZ}. Overnight warm-ups can still set today's high."
            )

    # Observed max within the LST day so far
    mask = (obs_df["timestamp"] >= pd.Timestamp(start_utc)) & (obs_df["timestamp"] <= min(now_utc, pd.Timestamp(end_utc)))
    obs_today = obs_df.loc[mask]
    if obs_today.empty:
        notes.append("No observations yet in current LST day.")
        observed_max = -np.inf
        observed_max_time = None
    else:
        idx = obs_today["temp_f"].idxmax()
        observed_max = float(obs_today.loc[idx, "temp_f"])
        observed_max_time = obs_today.loc[idx, "timestamp"]

    # Forecast max for remaining hours
    forecast_max = -np.inf
    forecast_max_time = None
    hours_remaining = max((pd.Timestamp(end_utc) - now_utc).total_seconds() / 3600, 0)
    if forecast_df is not None and not forecast_df.empty and hours_remaining > 0:
        f_mask = (forecast_df["timestamp"] >= now_utc) & (forecast_df["timestamp"] <= pd.Timestamp(end_utc))
        f_today = forecast_df.loc[f_mask]
        if not f_today.empty:
            idx = f_today["temp_f"].idxmax()
            forecast_max = float(f_today.loc[idx, "temp_f"])
            forecast_max_time = f_today.loc[idx, "timestamp"]

    # The actual estimate
    candidates = [c for c in [observed_max, forecast_max] if c > -np.inf]
    if not candidates:
        raise RuntimeError("No observations or forecast data available.")
    estimated_high = max(candidates) + bias_f

    obs_dominates = observed_max >= forecast_max
    std = _uncertainty(hours_remaining, obs_dominates)

    return DailyHighEstimate(
        station=icao,
        lst_date=today_lst,
        observed_max_f=observed_max if observed_max > -np.inf else float("nan"),
        observed_max_time_utc=observed_max_time,
        forecast_max_remaining_f=forecast_max if forecast_max > -np.inf else float("nan"),
        forecast_max_time_utc=forecast_max_time,
        estimated_high_f=estimated_high,
        std_f=std,
        hours_remaining=hours_remaining,
        notes=notes,
    )


# ============================================================================
# Kalshi bracket probabilities
# ============================================================================

@dataclass
class Bracket:
    lower: int  # inclusive, integer °F
    upper: int  # inclusive, integer °F
    label: str = ""
    ticker: str = ""
    yes_ask_cents: Optional[int] = None
    yes_bid_cents: Optional[int] = None

    def __post_init__(self):
        if not self.label:
            self.label = f"{self.lower}-{self.upper}" if self.lower != self.upper else f"{self.lower}"


def bracket_probabilities(estimate: DailyHighEstimate, brackets: list[Bracket]) -> pd.DataFrame:
    """
    P(CLI high falls in each bracket) using a normal model with a 0.5°F
    continuity correction (CLI rounds to whole degrees F).
    Includes live Kalshi ask/bid and edge (fair - ask) when available.
    """
    mu    = estimate.estimated_high_f
    sigma = max(estimate.std_f, 0.05)

    rows = []
    for b in brackets:
        p_lo = norm.cdf((b.lower - 0.5 - mu) / sigma)
        p_hi = norm.cdf((b.upper + 0.5 - mu) / sigma)
        p    = float(p_hi - p_lo)
        fair = round(p * 100, 1)
        edge = round(fair - b.yes_ask_cents, 1) if b.yes_ask_cents is not None else None
        rows.append({
            "bracket":      b.label,
            "fair_¢":       fair,
            "ask_¢":        b.yes_ask_cents,
            "bid_¢":        b.yes_bid_cents,
            "edge_¢":       edge,   # positive = we have edge buying YES
            "ticker":       b.ticker or "",
        })
    return pd.DataFrame(rows)


# ============================================================================
# Main pipeline
# ============================================================================

def run(
    city_code: str,
    brackets: Optional[list[Bracket]] = None,
    use_hrrr: bool = False,
    verbose: bool = True,
) -> tuple[DailyHighEstimate, pd.DataFrame]:
    if city_code not in KALSHI_STATIONS:
        raise ValueError(f"Unknown city {city_code}. Choose from {sorted(KALSHI_STATIONS)}")
    cfg  = KALSHI_STATIONS[city_code]
    icao = cfg["icao"]
    bias = STATION_BIAS_F.get(icao, 0.0)

    if verbose:
        print(f"\n=== {cfg['name']} ({icao}) | LST = UTC{cfg['lst_utc_offset']:+d} ===")

    meta     = fetch_station_metadata(icao)
    obs      = fetch_observations(icao, hours_back=36)
    forecast = None
    if use_hrrr:
        forecast = fetch_hrrr_point(meta["lat"], meta["lon"])
        if forecast is None and verbose:
            print("Herbie not installed or HRRR fetch failed; falling back to NWS gridded forecast.")
    if forecast is None:
        forecast = fetch_gridded_forecast(meta["lat"], meta["lon"])

    est = estimate_daily_high(icao, cfg["lst_utc_offset"], obs, forecast, bias_f=bias)

    # Auto-fetch live Kalshi brackets if none supplied
    if brackets is None:
        lst_date    = current_lst_date(cfg["lst_utc_offset"])
        date_suffix = lst_date.strftime("%y%b%d").upper()
        try:
            brackets = fetch_kalshi_brackets(city_code, date_suffix)
            if verbose:
                print(f"Live Kalshi brackets fetched: {len(brackets)} markets ({date_suffix})")
        except Exception as exc:
            if verbose:
                print(f"  [Kalshi fetch failed: {exc}] — no bracket probabilities available")
            brackets = []

    if verbose:
        print(f"LST date:                  {est.lst_date}")
        print(f"Hours remaining in LST day: {est.hours_remaining:.2f}")
        print(f"Observed max so far:       {est.observed_max_f:.1f}°F  at {est.observed_max_time_utc}")
        print(f"Forecast max (remaining):  {est.forecast_max_remaining_f:.1f}°F  at {est.forecast_max_time_utc}")
        if bias:
            print(f"Station bias applied:      {bias:+.2f}°F")
        print(f"Estimated daily high:      {est.estimated_high_f:.2f}°F  (sigma = {est.std_f:.2f}°F)")
        for n in est.notes:
            print(f"  NOTE: {n}")

    if not brackets:
        return est, pd.DataFrame()

    probs = bracket_probabilities(est, brackets)
    if verbose:
        print("\nBracket probabilities vs live Kalshi market:")
        print(probs.to_string(index=False))

    return est, probs


# ============================================================================
# CLI entry point
# ============================================================================

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Kalshi temperature market predictor")
    parser.add_argument("city", choices=sorted(KALSHI_STATIONS.keys()), help="Kalshi city code")
    parser.add_argument("--brackets", type=str, default=None,
                        help="Comma-separated 'lo-hi' brackets, e.g. '70-71,72-73,74-75'")
    parser.add_argument("--center", type=int, default=None,
                        help="Auto-generate 2°F brackets around this center (°F)")
    parser.add_argument("--span", type=int, default=6,
                        help="With --center, how many brackets on each side (default 6)")
    parser.add_argument("--hrrr", action="store_true", help="Try direct HRRR via Herbie")
    args = parser.parse_args()

    bs = None  # default: auto-fetch from Kalshi
    if args.brackets:
        bs = []
        for chunk in args.brackets.split(","):
            lo, hi = chunk.split("-")
            bs.append(Bracket(int(lo), int(hi)))
    elif args.center is not None:
        c  = args.center
        bs = [Bracket(c + 2 * i, c + 2 * i + 1) for i in range(-args.span, args.span + 1)]

    run(args.city, bs, use_hrrr=args.hrrr)