"""
Betting strategy for Kalshi daily high-temperature markets.

How the markets work:
  Each day Kalshi lists a ladder of "between" binary markets: e.g.
    83–84°F, 85–86°F, 87–88°F, 89–90°F
  plus tail markets: <83°F and >90°F.
  Exactly ONE bracket resolves YES. Settlement uses the official NWS
  Climatological Daily Report (integer °F).

Our edge:
  By the city's bet time (14:00 for Tier 1, etc.) the daily high is already
  locked in with 95–99% confidence (from the 5-year backtest).
  The market still prices each bracket at 25–40¢ because it doesn't know
  which one will win. We observe the current NOAA high, round to integer °F,
  find its bracket, and buy YES — paying ~30¢ for a near-certain $1 payout.

Safety rule:
  If the observed temperature is within 0.5°F of a bracket boundary (could
  round either way), skip the bet to avoid settling in the wrong bracket.
"""

from dataclasses import dataclass
from typing import Optional

import structlog

from .config import BET_SIZE_USD, MAX_YES_BUY_CENTS, PASSIVE_LIMIT_CENTS
from .kalshi_client import KalshiMarket

log = structlog.get_logger()

BOUNDARY_BUFFER_F = 0.6  # skip if observed high is this close to a bracket edge


@dataclass
class BetDecision:
    market: KalshiMarket
    side: str           # always "yes" for this strategy
    price_cents: int    # limit order price in cents
    quantity: int       # contracts ($1 face each)
    observed_high_f: float
    bracket: str        # human-readable range, e.g. "87–88°F"
    reason: str


def _near_boundary(temp_f: float, market: KalshiMarket) -> bool:
    """True if temp_f is too close to a rounding boundary to be safe.

    Settlement rounds temp_f to nearest integer. The real bracket boundaries
    are at floor_strike-0.5 (lower) and cap_strike+0.5 (upper), not at the
    integer floor/cap values themselves.
    """
    if market.floor_strike is not None:
        if abs(temp_f - (market.floor_strike - 0.5)) < BOUNDARY_BUFFER_F:
            return True
    if market.cap_strike is not None:
        if abs(temp_f - (market.cap_strike + 0.5)) < BOUNDARY_BUFFER_F:
            return True
    return False


def decide(
    observed_high_f: float,
    markets: list[KalshiMarket],
    bet_size_usd: float = BET_SIZE_USD,
) -> Optional[BetDecision]:
    """
    Find the between-bracket that contains the current observed high and
    return a YES bet on it.  Returns None if no safe bet is possible.
    """
    if not markets:
        log.warning("no_markets", observed_f=round(observed_high_f, 1))
        return None

    # Find which bracket the current observed high falls into
    matching = [m for m in markets if m.contains(observed_high_f)]

    if not matching:
        log.info(
            "no_bracket_match",
            observed_f=round(observed_high_f, 1),
            brackets=[f"{m.floor_strike}-{m.cap_strike}" for m in markets],
        )
        return None

    market = matching[0]  # should only ever be one match

    # Safety: skip if we're on the boundary between two brackets
    if _near_boundary(observed_high_f, market):
        log.info(
            "near_boundary_skip",
            observed_f=round(observed_high_f, 1),
            bracket=f"{market.floor_strike}-{market.cap_strike}",
        )
        return None

    bracket_label = f"{int(market.floor_strike)}–{int(market.cap_strike)}°F"

    # Pricing: use live ask if reasonable, else post a passive limit
    ask = market.yes_ask_dollars
    if ask is not None and ask <= MAX_YES_BUY_CENTS / 100:
        price_cents = round(ask * 100)
        reason = f"took live YES ask {ask:.2f}"
    else:
        price_cents = PASSIVE_LIMIT_CENTS
        reason = f"no live ask — passive limit at {PASSIVE_LIMIT_CENTS}¢"

    quantity = max(1, int(bet_size_usd / (price_cents / 100)))

    decision = BetDecision(
        market=market,
        side="yes",
        price_cents=price_cents,
        quantity=quantity,
        observed_high_f=observed_high_f,
        bracket=bracket_label,
        reason=reason,
    )

    log.info(
        "bet_decision",
        ticker=market.ticker,
        bracket=bracket_label,
        observed_f=round(observed_high_f, 1),
        rounded_f=round(observed_high_f),
        yes_ask=ask,
        price_cents=price_cents,
        quantity=quantity,
        reason=reason,
    )
    return decision
