"""
Fee model for Kalshi weather markets.

TODO: VERIFY against current Kalshi fee schedule before live use.
The formula below (fee = 0.07 * contracts * P * (1-P)) is the general
Kalshi fee formula documented at their API docs. The coefficient 0.07
is configurable via FEE_RATE in config.py.
"""
import math

from .config import FEE_RATE


def calc_fee_cents(contracts: int, price_cents: int) -> int:
    """
    Returns estimated fee in cents (rounded up).
    price_cents: YES price in cents (1-99).
    TODO: verify formula and rate against https://kalshi.com/fees
    """
    P = price_cents / 100.0
    return math.ceil(FEE_RATE * contracts * P * (1 - P) * 100)


def expected_value_cents(contracts: int, price_cents: int, confidence: float) -> float:
    """
    EV = contracts * (confidence * (100 - price_cents) - (1 - confidence) * price_cents) - fee
    Returns net EV in cents.
    """
    gross_ev = contracts * (confidence * (100 - price_cents) - (1 - confidence) * price_cents)
    fee = calc_fee_cents(contracts, price_cents)
    return gross_ev - fee
