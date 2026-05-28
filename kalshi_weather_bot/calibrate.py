"""
Confidence weight calibration harness.

Fits the weights in confidence.py to historical (state, realized outcome) data
using Brier-score minimization. Run this after collecting ≥30 days of live data
via reconcile_pnl.py.

Usage:
    from kalshi_weather_bot.calibrate import calibrate_weights, calibration_report

    observations = [...]   # see format below
    result = calibrate_weights(observations)
    print(calibration_report(result))

Observation format (one dict per bracket per decision point):
    {
        "ecmwf_high":           float | None,
        "gfs_high":             float | None,
        "nbm_high":             float | None,
        "metar_running_high":   float | None,
        "market_yes_ask_cents": int | None,
        "hour_of_day":          int,
        "bracket_floor":        int,
        "bracket_cap":          int,
        "strike_type":          str,    # "between" | "less" | "greater"
        "won":                  bool,   # did this bracket resolve YES?
    }

TODO: collect observations from reconcile_pnl.py + price_log JSONL files and
      run this harness once 30+ trading days of data are available.
"""
from __future__ import annotations


def calibrate_weights(
    observations: list[dict],
    initial_weights: dict | None = None,
) -> dict:
    """
    Fit confidence weights to historical observations by minimizing Brier score.

    Returns:
        {
            "weights": dict,          # fitted weight dict (same keys as WEIGHTS)
            "brier_score": float,     # mean squared error on training data
            "n_observations": int,
        }

    Raises NotImplementedError until real data is available.
    """
    raise NotImplementedError(
        "calibrate_weights() requires ≥30 days of live (state, outcome) data. "
        "Collect observations via reconcile_pnl.py + price_log JSONL files, "
        "then re-run this harness."
    )


def calibration_report(result: dict) -> str:
    """Format a fitted calibration result as a human-readable string."""
    raise NotImplementedError("Run calibrate_weights() first.")


def reliability_diagram(observations: list[dict], weights: dict) -> None:
    """
    Plot a reliability diagram (predicted confidence vs. observed win rate)
    binned into 10 buckets. Requires matplotlib.

    A perfectly calibrated scorer produces points on the diagonal.
    """
    raise NotImplementedError(
        "Collect observations and fitted weights before plotting reliability."
    )
