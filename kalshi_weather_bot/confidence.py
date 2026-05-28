"""
Bracket confidence scoring: combines multi-model forecasts, METAR running high,
and market-implied probability into a single 0.0–1.0 confidence estimate.

Weights (to be tuned via backtest):
  ECMWF 0.30 | GFS 0.15 | NBM 0.25 | METAR 0.20 | market-implied 0.10
METAR weight is zeroed before 12:00 local and redistributed proportionally to others.
Each model's contribution decays exponentially with distance (°F) from bracket center.
"""
import math

WEIGHTS = {
    "ecmwf":  0.30,
    "gfs":    0.15,
    "nbm":    0.25,
    "metar":  0.20,
    "market": 0.10,
}

DECAY_SCALE_F = 1.5  # 1 standard deviation in °F for exponential decay


def _model_contribution(forecast_f: float | None, bracket_center_f: float) -> float:
    """1.0 if forecast is inside bracket, exponential decay with distance otherwise."""
    if forecast_f is None:
        return 0.0
    dist = abs(forecast_f - bracket_center_f)
    return math.exp(-(dist ** 2) / (2 * DECAY_SCALE_F ** 2))


def compute_bracket_confidence(
    bracket_floor: int,
    bracket_cap: int,
    ecmwf_high: float | None,
    gfs_high: float | None,
    nbm_high: float | None,
    metar_running_high: float | None,
    market_yes_ask_cents: int | None,
    hour_of_day: int,
) -> float:
    """
    Returns probability (0.0–1.0) that this bracket wins.
    """
    bracket_center = (bracket_floor + bracket_cap) / 2.0

    weights = dict(WEIGHTS)
    # Zero METAR weight before 12:00 local — redistribute proportionally
    if hour_of_day < 12:
        metar_w = weights.pop("metar")
        total_rest = sum(weights.values())
        for k in weights:
            weights[k] += metar_w * (weights[k] / total_rest)
        weights["metar"] = 0.0

    contributions = {
        "ecmwf":  _model_contribution(ecmwf_high, bracket_center),
        "gfs":    _model_contribution(gfs_high, bracket_center),
        "nbm":    _model_contribution(nbm_high, bracket_center),
        "metar":  _model_contribution(metar_running_high, bracket_center),
        "market": (market_yes_ask_cents / 100.0) if market_yes_ask_cents is not None else 0.5,
    }

    score = sum(weights[k] * contributions[k] for k in weights)
    return min(max(score, 0.0), 1.0)
