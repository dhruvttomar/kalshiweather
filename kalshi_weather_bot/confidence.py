"""
Bracket confidence scoring: combines multi-model forecasts, METAR running high,
and market-implied probability into a single 0.0–1.0 confidence estimate.

╔══════════════════════════════════════════════════════════════════════════════╗
║  WARNING: WEIGHTS AND THRESHOLDS ARE UNCALIBRATED                          ║
║                                                                              ║
║  The weights below (ECMWF=0.30, GFS=0.15, NBM=0.25, METAR=0.20,           ║
║  market=0.10) and the betting thresholds (0.85 / 0.90 / 0.95) in           ║
║  config.py are REASONABLE PRIORS, not empirically validated values.         ║
║                                                                              ║
║  They have NOT been fit against realized settlement outcomes.                ║
║  Confidence scores should NOT be treated as true probabilities until         ║
║  calibrate.py has been run against ≥30 days of live (state, outcome) data. ║
║                                                                              ║
║  Until calibration is complete, treat this as a directional signal only.    ║
╚══════════════════════════════════════════════════════════════════════════════╝

Weights (to be tuned via backtest):
  ECMWF 0.30 | GFS 0.15 | NBM 0.25 | METAR 0.20 | market-implied 0.10
METAR weight is zeroed before 12:00 local and redistributed proportionally to others.

For "between" brackets each model's contribution decays as a Gaussian centered on
the bracket midpoint. For one-sided tail brackets ("greater"/"less") a Gaussian CDF
is used so that a forecast far on the winning side scores ~1.0 (not 0.0, which the
old midpoint-based Gaussian produced for tails whose synthetic center was 0 or 200).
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


def _norm_cdf(x: float) -> float:
    """Standard normal CDF without a scipy dependency."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _model_contribution(forecast_f: float | None, bracket_center_f: float) -> float:
    """1.0 if forecast is inside bracket, exponential decay with distance otherwise."""
    if forecast_f is None:
        return 0.0
    dist = abs(forecast_f - bracket_center_f)
    return math.exp(-(dist ** 2) / (2 * DECAY_SCALE_F ** 2))


def _one_sided_contribution(forecast_f: float | None, threshold: float, greater: bool) -> float:
    """
    One-sided CDF contribution for tail brackets.
    greater=True: probability forecast clears `threshold` going up -> Phi((f - t)/s).
    greater=False: probability forecast stays below `threshold` -> Phi((t - f)/s).
    Gives 1.0 far on the winning side, 0.5 at the threshold, ~0.0 far on the losing side.
    """
    if forecast_f is None:
        return 0.0
    if greater:
        return _norm_cdf((forecast_f - threshold) / DECAY_SCALE_F)
    return _norm_cdf((threshold - forecast_f) / DECAY_SCALE_F)


def compute_bracket_confidence(
    bracket_floor: int,
    bracket_cap: int,
    strike_type: str,           # "between", "less", "greater"
    ecmwf_high: float | None,
    gfs_high: float | None,
    nbm_high: float | None,
    metar_running_high: float | None,
    market_yes_ask_cents: int | None,
    hour_of_day: int,
) -> float:
    """
    Returns probability (0.0–1.0) that this bracket wins.

    For "between": Gaussian centered on (floor+cap)/2.
    For "greater": one-sided CDF with threshold = bracket_floor.
    For "less":    one-sided CDF with threshold = bracket_cap.
    """
    weights = dict(WEIGHTS)
    # Zero METAR weight before 12:00 local — redistribute proportionally
    if hour_of_day < 12:
        metar_w = weights.pop("metar")
        total_rest = sum(weights.values())
        for k in weights:
            weights[k] += metar_w * (weights[k] / total_rest)
        weights["metar"] = 0.0

    def forecast_contribution(f: float | None) -> float:
        if strike_type == "greater":
            return _one_sided_contribution(f, float(bracket_floor), greater=True)
        if strike_type == "less":
            return _one_sided_contribution(f, float(bracket_cap), greater=False)
        bracket_center = (bracket_floor + bracket_cap) / 2.0
        return _model_contribution(f, bracket_center)

    contributions = {
        "ecmwf":  forecast_contribution(ecmwf_high),
        "gfs":    forecast_contribution(gfs_high),
        "nbm":    forecast_contribution(nbm_high),
        "metar":  forecast_contribution(metar_running_high),
        "market": (market_yes_ask_cents / 100.0) if market_yes_ask_cents is not None else 0.5,
    }

    score = sum(weights[k] * contributions[k] for k in weights)
    return min(max(score, 0.0), 1.0)
