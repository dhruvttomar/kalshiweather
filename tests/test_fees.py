"""Tests for the Kalshi fee model and EV gate.

The fee model was refactored for Condition 4: the canonical helpers are now
``fee_cents_per_contract(price_cents)`` and ``fee_cents_total(price_cents,
contracts)``. ``calc_fee_cents`` is kept as an alias of ``fee_cents_total``
(signature ``(price_cents, contracts)``). ``expected_value_cents`` takes
``win_prob`` rather than ``confidence``.
"""
import math

from kalshi_weather_bot.fees import (
    calc_fee_cents,
    expected_value_cents,
    fee_cents_per_contract,
    fee_cents_total,
)
from kalshi_weather_bot.config import FEE_RATE


def test_fee_cents_total_known_value():
    # ceil(0.07 * 10 * 0.5 * 0.5 * 100) = ceil(17.5) = 18
    assert FEE_RATE == 0.07
    # calc_fee_cents is fee_cents_total(price_cents, contracts)
    assert calc_fee_cents(50, 10) == 18
    assert fee_cents_total(50, 10) == math.ceil(0.07 * 10 * 0.5 * 0.5 * 100)


def test_fee_cents_per_contract_endpoints():
    # No trade possible at 0 or 100 -> zero fee.
    assert fee_cents_per_contract(0) == 0
    assert fee_cents_per_contract(100) == 0
    # Mid-book fee is positive.
    assert fee_cents_per_contract(50) > 0


def test_expected_value_negative_when_win_prob_too_low():
    # Pay 50¢ with only 30% win probability -> clearly negative EV.
    ev = expected_value_cents(contracts=10, price_cents=50, win_prob=0.30)
    assert ev < 0, ev


def test_expected_value_positive_with_high_win_prob_cheap_price():
    # Pay 30¢ with 90% win probability -> positive EV even after fees.
    ev = expected_value_cents(contracts=10, price_cents=30, win_prob=0.90)
    assert ev > 0, ev
