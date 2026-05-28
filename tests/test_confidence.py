"""
Tests for compute_bracket_confidence, especially tail (greater/less) brackets
which previously used a nonsensical Gaussian center of 0 or 100.
"""
from kalshi_weather_bot.confidence import compute_bracket_confidence


def test_greater_bracket_forecast_well_above_threshold():
    # 95°F forecast vs ">93°F" bracket (greater, threshold=93) -> high confidence
    score = compute_bracket_confidence(
        bracket_floor=93,
        bracket_cap=0,
        strike_type="greater",
        ecmwf_high=95.0,
        gfs_high=95.0,
        nbm_high=95.0,
        metar_running_high=95.0,
        market_yes_ask_cents=90,
        hour_of_day=15,
    )
    assert score > 0.8, score


def test_greater_bracket_forecast_well_below_threshold():
    # 75°F forecast vs ">93°F" bracket -> low confidence
    score = compute_bracket_confidence(
        bracket_floor=93,
        bracket_cap=0,
        strike_type="greater",
        ecmwf_high=75.0,
        gfs_high=75.0,
        nbm_high=75.0,
        metar_running_high=75.0,
        market_yes_ask_cents=5,
        hour_of_day=15,
    )
    assert score < 0.2, score


def test_less_bracket_forecast_well_below_threshold():
    # 60°F forecast vs "<75°F" bracket (less, threshold=75) -> high confidence
    score = compute_bracket_confidence(
        bracket_floor=0,
        bracket_cap=75,
        strike_type="less",
        ecmwf_high=60.0,
        gfs_high=60.0,
        nbm_high=60.0,
        metar_running_high=60.0,
        market_yes_ask_cents=90,
        hour_of_day=15,
    )
    assert score > 0.8, score


def test_between_bracket_gaussian_preserved():
    # Forecast exactly at the center of an 84-86 bracket -> near-max contribution.
    centered = compute_bracket_confidence(
        bracket_floor=84,
        bracket_cap=86,
        strike_type="between",
        ecmwf_high=85.0,
        gfs_high=85.0,
        nbm_high=85.0,
        metar_running_high=85.0,
        market_yes_ask_cents=50,
        hour_of_day=15,
    )
    # All forecast contributions ~1.0 (weight 0.90) + market 0.5*0.10 = 0.95
    assert centered > 0.9, centered

    # Forecast 5°F off-center -> contributions collapse toward 0
    far = compute_bracket_confidence(
        bracket_floor=84,
        bracket_cap=86,
        strike_type="between",
        ecmwf_high=95.0,
        gfs_high=95.0,
        nbm_high=95.0,
        metar_running_high=95.0,
        market_yes_ask_cents=50,
        hour_of_day=15,
    )
    assert far < 0.2, far
    assert far < centered
