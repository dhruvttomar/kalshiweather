"""
City configurations: Kalshi series tickers, NOAA station IDs, bet timing, and tier.

Tiers (from backtest analysis):
  1 — bet at 14:00–15:00 local, 96–99% confidence high is already set
  2 — bet at 16:00–17:00 local, 95–98% confidence (rising-temp check applied)
Condition 3 — separate 23:00 sweep: buy YES where market is already ≥85% confident
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CityConfig:
    name: str
    tier: int                  # 1, 2, or 3
    bet_hour_local: int        # local hour to fire the bet (24h)
    kalshi_series: str         # Kalshi series ticker
    noaa_station: str          # ICAO weather station ID (e.g. KSAT)
    timezone: str              # pytz timezone string
    lat: float = 0.0           # latitude (used for NWS forecast, Tier 2/3 only)
    lon: float = 0.0           # longitude
    boundary_buffer_f: float = 0.6  # skip if observed high is this close to a bracket edge (°F)


CITIES: list[CityConfig] = [
    # ── Tier 1: bet at 14:00 local ─────────────────────────────────────────
    CityConfig("San Antonio", 1, 18, "KXHIGHTSATX", "KSAT", "America/Chicago",    29.53, -98.47),
    CityConfig("Houston",     1, 18, "KXHIGHTHOU",  "KHOU", "America/Chicago",    29.65, -95.28),
    CityConfig("Las Vegas",   1, 14, "KXHIGHTLV",   "KLAS", "America/Los_Angeles",36.08, -115.15),
    CityConfig("Atlanta",     1, 14, "KXHIGHTATL",  "KATL", "America/New_York",   33.64, -84.43),
    CityConfig("Denver",      1, 14, "KXHIGHTEMPDEN","KDEN","America/Denver",      39.86, -104.67),

    # ── Tier 1 (slightly later window): bet at 15:00 local ─────────────────
    CityConfig("Phoenix",     1, 15, "KXHIGHTPHX",  "KPHX", "America/Phoenix",   33.43, -112.01),
    CityConfig("Austin",      1, 15, "KXHIGHAUS",   "KAUS", "America/Chicago",   30.19, -97.67),

    # ── Tier 2: bet at 16:00 local ─────────────────────────────────────────
    CityConfig("Seattle",       2, 16, "KXHIGHTSEA",   "KSEA", "America/Los_Angeles",47.45, -122.31),
    CityConfig("Miami",         2, 16, "KXHIGHMIA",    "KMIA", "America/New_York",   25.80,  -80.29),
    CityConfig("Boston",        2, 16, "KXHIGHTBOS",   "KBOS", "America/New_York",   42.36,  -71.01),
    CityConfig("Dallas",        2, 16, "KXHIGHTDAL",   "KDFW", "America/Chicago",    32.90,  -97.04),
    CityConfig("Minneapolis",   2, 16, "KXHIGHTMIN",   "KMSP", "America/Chicago",    44.88,  -93.22),
    CityConfig("LA",            2, 16, "KXHIGHLAX",    "KLAX", "America/Los_Angeles",33.94, -118.41),
    CityConfig("San Francisco", 2, 16, "KXHIGHTSFO",   "KSFO", "America/Los_Angeles",37.62, -122.38),
    CityConfig("New Orleans",   2, 16, "KXHIGHTNOLA",  "KMSY", "America/Chicago",    29.99,  -90.26),
    CityConfig("Oklahoma City", 2, 17, "KXHIGHTOKC",   "KOKC", "America/Chicago",    35.39,  -97.60),
    CityConfig("Philadelphia",  2, 16, "KXHIGHPHIL",   "KPHL", "America/New_York",   39.87,  -75.24),

    # ── Tier 2 (late window) ────────────────────────────────────────────────
    CityConfig("Chicago",       2, 17, "KXHIGHCHI",    "KORD", "America/Chicago",    41.98,  -87.91),
    CityConfig("NYC",           2, 17, "KXHIGHNY",     "KJFK", "America/New_York",   40.64,  -73.78),
    CityConfig("Washington DC", 2, 17, "KXHIGHTDC",    "KDCA", "America/New_York",   38.85,  -77.04),
]

# Minimum cents the YES ask must be before we'll bet (market sanity check)
MIN_YES_BUY_CENTS = 10  # skip if market prices YES below 10¢ — market knows something we don't

# Maximum cents we'll pay for a single contract (1 contract = $1 face)
MAX_YES_BUY_CENTS = 94  # won't pay more than 94¢ for a YES
MAX_NO_BUY_CENTS  = 97  # won't pay more than 97¢ for a NO on other brackets

# Limit price to post when the orderbook has no ask (market maker role)
PASSIVE_LIMIT_CENTS = 90  # post at 90¢ when no ask is available

# USD to wager per city per day (post-peak / fallback bets)
BET_SIZE_USD = 2.0

# USD to wager on morning GFS forecast bets
MORNING_BET_SIZE_USD = 5.0

# Cities that get a morning GFS forecast bet at 9:00 local
# (name must match a CityConfig.name in CITIES)
MORNING_BET_CITIES = {"Austin", "Oklahoma City", "Las Vegas", "LA"}

# Condition 3: at 23:00 local, buy YES on any bracket the market has already
# priced above this threshold — market confidence signal, not weather signal
CONDITION3_MIN_YES_CENTS = 85  # only act when market is ≥85% confident

# How long to wait for a limit order to fill before cancelling (seconds)
FILL_TIMEOUT_SECONDS = 300  # 5 minutes
