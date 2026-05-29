"""
City configurations: Kalshi series tickers, NOAA station IDs, tiers, and confidence thresholds.

Strategies:
  Morning Convergence  — 09:00 local, all cities: multi-model agreement check
  Continuous Monitor   — every 30 min 13:00–20:00 local: confidence-based YES bets
  Post-Fill Rotation   — event-triggered after fill: rotate if market moves against position
  Late Day NO Sweep    — 19:00 local: bet NO on low-confidence brackets
  Condition 3          — 21:00 local: buy YES where market is already ≥85% confident
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CityConfig:
    name: str
    tier: int                  # 1, 2, or 3
    kalshi_series: str         # Kalshi series ticker
    noaa_station: str          # ICAO weather station ID (e.g. KSAT)
    timezone: str              # pytz timezone string
    lat: float = 0.0           # latitude (used for NWS forecast)
    lon: float = 0.0           # longitude
    boundary_buffer_f: float = 0.6  # skip if observed high is this close to a bracket edge (°F)
    metar_offset_f: float = 0.0  # METAR-to-CDR correction: add to METAR reading before bracket matching
    # TODO: calibrate per-city from historical METAR vs NWS CDR divergence


CITIES: list[CityConfig] = [
    # ── Tier 1 ──────────────────────────────────────────────────────────────
    CityConfig("San Antonio", 1, "KXHIGHTSATX", "KSAT", "America/Chicago",    29.53, -98.47),
    CityConfig("Houston",     1, "KXHIGHTHOU",  "KHOU", "America/Chicago",    29.65, -95.28),
    CityConfig("Las Vegas",   1, "KXHIGHTLV",   "KLAS", "America/Los_Angeles",36.08, -115.15),
    CityConfig("Atlanta",     1, "KXHIGHTATL",  "KATL", "America/New_York",   33.64, -84.43),
    CityConfig("Denver",      1, "KXHIGHDEN",    "KDEN","America/Denver",      39.86, -104.67),
    CityConfig("Phoenix",     1, "KXHIGHTPHX",  "KPHX", "America/Phoenix",   33.43, -112.01),
    CityConfig("Austin",      1, "KXHIGHAUS",   "KAUS", "America/Chicago",   30.19, -97.67),

    # ── Tier 2 ──────────────────────────────────────────────────────────────
    CityConfig("Seattle",       2, "KXHIGHTSEA",   "KSEA", "America/Los_Angeles",47.45, -122.31),
    CityConfig("Miami",         2, "KXHIGHMIA",    "KMIA", "America/New_York",   25.80,  -80.29),
    CityConfig("Boston",        2, "KXHIGHTBOS",   "KBOS", "America/New_York",   42.36,  -71.01),
    CityConfig("Dallas",        2, "KXHIGHTDAL",   "KDFW", "America/Chicago",    32.90,  -97.04),
    CityConfig("Minneapolis",   2, "KXHIGHTMIN",   "KMSP", "America/Chicago",    44.88,  -93.22),
    CityConfig("LA",            2, "KXHIGHLAX",    "KLAX", "America/Los_Angeles",33.94, -118.41),
    CityConfig("San Francisco", 2, "KXHIGHTSFO",   "KSFO", "America/Los_Angeles",37.62, -122.38),
    CityConfig("New Orleans",   2, "KXHIGHTNOLA",  "KMSY", "America/Chicago",    29.99,  -90.26),
    CityConfig("Oklahoma City", 2, "KXHIGHTOKC",   "KOKC", "America/Chicago",    35.39,  -97.60),
    CityConfig("Philadelphia",  2, "KXHIGHPHIL",   "KPHL", "America/New_York",   39.87,  -75.24),
    CityConfig("Chicago",       2, "KXHIGHCHI",    "KMDW", "America/Chicago",    41.78,  -87.75),  # Kalshi settles on Midway (KMDW), not O'Hare
    CityConfig("NYC",           2, "KXHIGHNY",     "KNYC", "America/New_York",   40.64,  -73.78),
    CityConfig("Washington DC", 2, "KXHIGHTDC",    "KDCA", "America/New_York",   38.85,  -77.04),
]

# Minimum cents the YES ask must be before we'll bet (market sanity check)
MIN_YES_BUY_CENTS = 10  # skip if market prices YES below 10¢ — market knows something we don't

# Maximum cents we'll pay when there is no ask and we must cross the NO side
MAX_YES_BUY_CENTS = 99  # ceiling when crossing NO asks with no live YES ask
MAX_NO_BUY_CENTS  = 97  # won't pay more than 97¢ for a NO on other brackets

# Base bet size (used for Condition 3 and NO bets)
BASE_BET_SIZE_USD = 1.0

# Confidence thresholds for bet sizing
CONFIDENCE_THRESHOLD_HIGH = 0.95   # → $5 bet
CONFIDENCE_THRESHOLD_MED  = 0.90   # → $2 bet
CONFIDENCE_THRESHOLD_LOW  = 0.85   # → $1 bet

# Morning convergence: skip if model spread exceeds this (°F)
MORNING_CONVERGENCE_SPREAD_F = 1.5
# Morning convergence: skip if YES ask exceeds this
MORNING_MAX_YES_CENTS = 50

# Post-fill rotation: rotate/exit if YES bid drops by this much from fill price
POST_FILL_ROTATION_DROP_CENTS = 30
# Post-fill rotation: exit position if held bracket confidence falls below this
POST_FILL_MIN_CONFIDENCE = 0.50

# Condition 3: at 21:00 local, buy YES on any bracket the market has already
# priced above this threshold — market confidence signal, not weather signal
CONDITION3_MIN_YES_CENTS = 93  # only act when market is ≥93% confident

# How long to wait for a limit order to fill before cancelling (seconds)
FILL_TIMEOUT_SECONDS = 300  # 5 minutes

# Fee model (see kalshi_weather_bot/fees.py)
FEE_RATE = 0.07  # TODO: verify against current Kalshi fee schedule
EV_MARGIN_CENTS = 5  # minimum expected-value edge above fees to place any bet
