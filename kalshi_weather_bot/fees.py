"""Kalshi fee model.

This is a documented placeholder. VERIFY the coefficient and rounding against
Kalshi's current fee schedule before sizing up. As of writing, Kalshi's
published general-markets formula rounds the trading fee UP to the next cent
per order, computed across all contracts in that order rather than per
contract. Implementation here is per-contract for simplicity; aggregate at
the call site if you need exact behavior.
"""
from __future__ import annotations
import math

FEE_COEFFICIENT = 0.07  # VERIFY: Kalshi general markets, current schedule.


def fee_cents_per_contract(price_cents: int) -> int:
    """Per-contract trading fee in cents at the given price (1-99).

    Returns 0 at prices of 0 or 100 (no trade possible). Rounded up at the
    contract level - aggregate price * 0.07 * (1-price) across the order
    and ceil once for the exact Kalshi behavior.
    """
    if price_cents <= 0 or price_cents >= 100:
        return 0
    p = price_cents / 100.0
    raw_dollars = FEE_COEFFICIENT * p * (1 - p)
    return math.ceil(raw_dollars * 100)


def fee_cents_total(price_cents: int, contracts: int) -> int:
    """Total fee in cents for an order of `contracts` at `price_cents`."""
    if contracts <= 0 or price_cents <= 0 or price_cents >= 100:
        return 0
    p = price_cents / 100.0
    raw_dollars = FEE_COEFFICIENT * contracts * p * (1 - p)
    return math.ceil(raw_dollars * 100)


def expected_value_cents(contracts: int, price_cents: int, win_prob: float) -> float:
    """
    Net expected value in cents of a YES bet after fees.

    EV = contracts * (win_prob * (100 - price_cents) - (1 - win_prob) * price_cents)
         - fee_cents_total(price_cents, contracts)
    """
    gross = contracts * (win_prob * (100 - price_cents) - (1 - win_prob) * price_cents)
    return gross - fee_cents_total(price_cents, contracts)


# Alias used in older code paths
calc_fee_cents = fee_cents_total
