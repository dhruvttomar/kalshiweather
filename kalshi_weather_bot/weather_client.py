"""
Fetch observed temperatures and NWS hourly forecast for a city.
Uses the NWS public API (no key required).
"""

from datetime import datetime, timezone
from typing import Optional

import aiohttp
import pytz
import structlog

log = structlog.get_logger()

NWS_BASE = "https://api.weather.gov"

# Cache forecast grid URLs so we don't re-fetch /points on every run
_forecast_url_cache: dict[str, str] = {}


async def get_observed_high_f(
    station_id: str,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> Optional[float]:
    """Return the maximum observed temperature (°F) for the current local day."""
    tz = pytz.timezone(city_tz)
    now_local = datetime.now(tz)
    midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    midnight_utc = midnight_local.astimezone(timezone.utc)
    start_iso = midnight_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    url = f"{NWS_BASE}/stations/{station_id}/observations"
    params = {"start": start_iso, "limit": 48}

    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            data = await r.json()
    except Exception as exc:
        log.warning("noaa_fetch_failed", station=station_id, error=str(exc))
        return None

    features = data.get("features", [])
    if not features:
        log.warning("noaa_no_observations", station=station_id, since=start_iso)
        return None

    temps_c = []
    for feat in features:
        props = feat.get("properties", {})
        val = props.get("temperature", {}).get("value")
        if val is not None:
            temps_c.append(val)

    if not temps_c:
        log.warning("noaa_no_temps", station=station_id)
        return None

    max_c = max(temps_c)
    max_f = max_c * 9 / 5 + 32
    log.info("observed_high", station=station_id, high_f=round(max_f, 1), readings=len(temps_c))
    return max_f


async def get_temp_trend(
    station_id: str,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> str:
    """
    Return 'rising', 'falling', or 'flat' based on the last 3 hourly readings.
    'rising' means the most recent reading is higher than 2 hours ago by >1°F.

    NOTE: not currently used in the live trading path. Retained for potential use
    in future forecast_higher_skip logic or confidence scoring enhancements.
    """
    tz = pytz.timezone(city_tz)
    now_local = datetime.now(tz)
    midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    midnight_utc = midnight_local.astimezone(timezone.utc)
    start_iso = midnight_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    url = f"{NWS_BASE}/stations/{station_id}/observations"
    params = {"start": start_iso, "limit": 48}

    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            data = await r.json()
    except Exception as exc:
        log.warning("trend_fetch_failed", station=station_id, error=str(exc))
        return "flat"

    # NWS returns most recent first — take the last 3 valid readings
    readings = []
    for feat in data.get("features", []):
        val = feat.get("properties", {}).get("temperature", {}).get("value")
        if val is not None:
            readings.append(val * 9 / 5 + 32)
        if len(readings) >= 3:
            break

    if len(readings) < 2:
        return "flat"

    # readings[0] = most recent, readings[-1] = oldest of the set
    delta = readings[0] - readings[-1]
    if delta > 1.0:
        trend = "rising"
    elif delta < -1.0:
        trend = "falling"
    else:
        trend = "flat"

    log.info("temp_trend", station=station_id, recent_f=round(readings[0], 1),
             oldest_f=round(readings[-1], 1), delta=round(delta, 1), trend=trend)
    return trend


async def get_gfs_forecast_high_f(
    lat: float,
    lon: float,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> tuple[Optional[float], list[float]]:
    """
    Fetch today's GFS-seamless daily max forecast from Open-Meteo (free, no key).
    Returns (daily_max, []) — GFS daily endpoint doesn't provide hourly data.
    """
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": "temperature_2m_max",
        "temperature_unit": "fahrenheit",
        "timezone": city_tz,
        "forecast_days": 1,
        "models": "gfs_seamless",
    }
    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            data = await r.json()
        highs = data.get("daily", {}).get("temperature_2m_max", [])
        if not highs or highs[0] is None:
            log.warning("gfs_forecast_empty", lat=lat, lon=lon)
            return None, []
        forecast_f = float(highs[0])
        log.info("gfs_forecast", lat=lat, lon=lon, forecast_f=round(forecast_f, 1))
        return forecast_f, []
    except Exception as exc:
        log.warning("gfs_forecast_failed", lat=lat, lon=lon, error=str(exc))
        return None, []


async def get_ecmwf_forecast_high_f(
    lat: float,
    lon: float,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> tuple[Optional[float], list[float]]:
    """
    Fetch today's ECMWF IFS 0.25° forecast from Open-Meteo (free, no key).
    Returns (daily_max, hourly_temps_for_today).
    Log event: ecmwf_forecast
    """
    url = "https://api.open-meteo.com/v1/forecast"
    params = {
        "latitude": lat,
        "longitude": lon,
        "daily": "temperature_2m_max",
        "hourly": "temperature_2m,precipitation_probability,cloudcover,windspeed_10m",
        "temperature_unit": "fahrenheit",
        "timezone": city_tz,
        "forecast_days": 1,
        "models": "ecmwf_ifs025",
    }
    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            data = await r.json()

        highs = data.get("daily", {}).get("temperature_2m_max", [])
        daily_max: Optional[float] = None
        if highs and highs[0] is not None:
            daily_max = float(highs[0])

        hourly_temps: list[float] = []
        hourly_data = data.get("hourly", {})
        raw_temps = hourly_data.get("temperature_2m", [])
        for t in raw_temps:
            if t is not None:
                hourly_temps.append(float(t))

        log.info(
            "ecmwf_forecast",
            lat=lat,
            lon=lon,
            forecast_f=round(daily_max, 1) if daily_max is not None else None,
            hourly_count=len(hourly_temps),
        )
        return daily_max, hourly_temps
    except Exception as exc:
        log.warning("ecmwf_forecast_failed", lat=lat, lon=lon, error=str(exc))
        return None, []


async def get_nbm_forecast_high_f(
    lat: float,
    lon: float,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> tuple[Optional[float], list[float]]:
    """
    Fetch NWS NBM hourly forecast (via NWS gridpoint hourly API).
    Returns (daily_max_remaining_today, hourly_temps_remaining_today).
    This is the canonical NBM function; get_forecast_high_f delegates to this.
    Log event: nbm_forecast
    """
    cache_key = f"{lat},{lon}"

    if cache_key not in _forecast_url_cache:
        try:
            async with session.get(
                f"{NWS_BASE}/points/{lat},{lon}",
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                r.raise_for_status()
                data = await r.json()
            forecast_url = data["properties"]["forecastHourly"]
            _forecast_url_cache[cache_key] = forecast_url
        except Exception as exc:
            log.warning("nws_points_failed", lat=lat, lon=lon, error=str(exc))
            return None, []

    forecast_url = _forecast_url_cache[cache_key]

    try:
        async with session.get(forecast_url, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            data = await r.json()
    except Exception as exc:
        log.warning("nws_forecast_failed", error=str(exc))
        return None, []

    tz = pytz.timezone(city_tz)
    now_local = datetime.now(tz)
    end_of_day = now_local.replace(hour=23, minute=59, second=59)

    temps_f: list[float] = []
    for period in data.get("properties", {}).get("periods", []):
        try:
            start = datetime.fromisoformat(period["startTime"]).astimezone(tz)
        except Exception:
            continue
        if now_local <= start <= end_of_day:
            t = period.get("temperature")
            unit = period.get("temperatureUnit", "F")
            if t is not None:
                temps_f.append(t if unit == "F" else t * 9 / 5 + 32)

    if not temps_f:
        return None, []

    daily_max = max(temps_f)
    log.info(
        "nbm_forecast",
        lat=lat,
        lon=lon,
        forecast_f=round(daily_max, 1),
        hourly_count=len(temps_f),
    )
    return daily_max, temps_f


async def get_temp_snapshot(
    station_id: str,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> Optional[dict]:
    """
    Return a snapshot dict with:
      current_f      — most recent METAR reading (°F)
      running_high_f — max temp so far today (°F)
      high_set_hour  — local hour when running high was observed
    Returns None on fetch failure.
    """
    tz = pytz.timezone(city_tz)
    now_local = datetime.now(tz)
    midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    midnight_utc = midnight_local.astimezone(timezone.utc)
    start_iso = midnight_utc.strftime("%Y-%m-%dT%H:%M:%SZ")

    url = f"{NWS_BASE}/stations/{station_id}/observations"
    params = {"start": start_iso, "limit": 48}

    try:
        async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=15)) as r:
            r.raise_for_status()
            data = await r.json()
    except Exception as exc:
        log.warning("noaa_snapshot_failed", station=station_id, error=str(exc))
        return None

    features = data.get("features", [])
    if not features:
        return None

    # NWS returns most-recent first
    readings = []
    for feat in features:
        props = feat.get("properties", {})
        val   = props.get("temperature", {}).get("value")
        ts_str = props.get("timestamp", "")
        if val is None:
            continue
        temp_f = val * 9 / 5 + 32
        try:
            obs_dt = datetime.fromisoformat(ts_str).astimezone(tz)
            obs_hour = obs_dt.hour
        except Exception:
            obs_hour = -1
        readings.append((temp_f, obs_hour))

    if not readings:
        return None

    current_f = readings[0][0]                        # most recent
    max_temp, max_hour = max(readings, key=lambda x: x[0])
    return {
        "current_f":      round(current_f, 1),
        "running_high_f": round(max_temp, 1),
        "high_set_hour":  max_hour,
    }


async def get_forecast_high_f(
    lat: float,
    lon: float,
    city_tz: str,
    session: aiohttp.ClientSession,
) -> Optional[float]:
    """
    Return the NWS NBM forecast high (°F) for the remainder of today (local time).
    Backward-compat wrapper around get_nbm_forecast_high_f.
    """
    daily_max, _ = await get_nbm_forecast_high_f(lat, lon, city_tz, session)
    return daily_max
