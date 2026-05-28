"""Tests for the Kalshi fee model and EV gate."""
import math

from kalshi_weather_bot.fees import calc_fee_cents, expected_value_cents
from kalshi_weather_bot.config import FEE_RATE


def test_calc_fee_cents_known_value():
    # ceil(0.07 * 10 * 0.5 * 0.5 * 100) = ceil(17.5) = 18
    assert FEE_RATE == 0.07
    assert calc_fee_cents(10, 50) == 18
    assert calc_fee_cents(10, 50) == math.ceil(0.07 * 10 * 0.5 * 0.5 * 100)


def test_expected_value_negative_when_confidence_too_low():
    # Pay 50¢ with only 30% win probability -> clearly negative EV.
    ev = expected_value_cents(contracts=10, price_cents=50, confidence=0.30)
    assert ev < 0, ev


def test_expected_value_positive_with_high_confidence_cheap_price():
    # Pay 30¢ with 90% win probability -> positive EV even after fees.
    ev = expected_value_cents(contracts=10, price_cents=30, confidence=0.90)
    assert ev > 0, ev
