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
  If the observed temperature is within 0.4°F of a bracket boundary (could
  round either way), skip the bet to avoid settling in the wrong bracket.
"""

from dataclasses import dataclass
from typing import Optional

import structlog

from .config import BASE_BET_SIZE_USD, MAX_NO_BUY_CENTS, MAX_YES_BUY_CENTS, MIN_YES_BUY_CENTS

# Backward-compat alias used by decide() default argument
BET_SIZE_USD = BASE_BET_SIZE_USD
from .kalshi_client import KalshiMarket

log = structlog.get_logger()

BOUNDARY_BUFFER_F = 0.4  # skip if observed high is this close to a bracket edge


@dataclass
class BetDecision:
    market: KalshiMarket
    side: str           # "yes" or "no"
    price_cents: int    # limit order price in cents
    quantity: int       # contracts ($1 face each)
    observed_high_f: float
    bracket: str        # human-readable range, e.g. "87–88°F"
    reason: str


def _near_boundary(temp_f: float, market: KalshiMarket) -> bool:
    """True if temp_f is too close to a rounding boundary to be safe.

    Settlement rounds temp_f to nearest integer. The real bracket boundaries
    are at floor_strike-0.5 (lower) and cap_strike+0.5 (upper), not at the
    integer floor/cap values themselves. less/greater brackets only have one
    boundary to check.
    """
    if market.strike_type == "less":
        # Only upper boundary matters: cap_strike is the cutoff
        if market.cap_strike is not None:
            if abs(temp_f - (market.cap_strike - 0.5)) < BOUNDARY_BUFFER_F:
                return True
        return False
    if market.strike_type == "greater":
        # Only lower boundary matters
        if market.floor_strike is not None:
            if abs(temp_f - (market.floor_strike + 0.5)) < BOUNDARY_BUFFER_F:
                return True
        return False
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

    if market.strike_type == "less":
        bracket_label = f"≤{int(market.cap_strike) - 1}°F"
    elif market.strike_type == "greater":
        bracket_label = f"≥{int(market.floor_strike) + 1}°F"
    else:
        bracket_label = f"{int(market.floor_strike)}–{int(market.cap_strike)}°F"

    # Pricing: always act as a taker — never post passive limits
    ask = market.yes_ask_dollars
    ask_cents = round(ask * 100) if ask is not None else None

    # Skip if market is pricing YES too low — market knows something we don't
    if ask_cents is not None and ask_cents < MIN_YES_BUY_CENTS:
        log.info(
            "low_price_skip",
            observed_f=round(observed_high_f, 1),
            bracket=bracket_label,
            ask_cents=ask_cents,
            min_cents=MIN_YES_BUY_CENTS,
        )
        return None

    if ask is not None:
        # Always take the live YES ask, even if it's near 100¢ — high ask means certainty
        price_cents = ask_cents
        reason = f"took live YES ask {ask:.2f}"
    elif market.no_ask_dollars is not None:
        # No YES ask: cross the NO side for immediate fill
        no_ask_cents = round(market.no_ask_dollars * 100)
        price_cents = min(100 - no_ask_cents, MAX_YES_BUY_CENTS)
        reason = f"no YES ask — crossed NO ask {market.no_ask_dollars:.2f} → YES at {price_cents}¢"
    else:
        # No asks on either side: post aggressive limit
        price_cents = MAX_YES_BUY_CENTS
        reason = f"no asks — aggressive limit at {MAX_YES_BUY_CENTS}¢"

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


def decide_no_bets(
    yes_market: KalshiMarket,
    all_markets: list[KalshiMarket],
    bet_size_usd: float = BET_SIZE_USD,
) -> list[BetDecision]:
    """
    Return NO bets on every bracket except the one we bet YES on.
    Called after decide() returns a valid YES decision.
    price_cents in each BetDecision is the NO price (what we pay).
    The caller must send (100 - price_cents) as yes_price to the Kalshi API.
    """
    no_bets = []
    for market in all_markets:
        if market.ticker == yes_market.ticker:
            continue

        ask = market.no_ask_dollars
        ask_cents = round(ask * 100) if ask is not None else None

        if ask_cents is not None and ask_cents < MIN_YES_BUY_CENTS:
            log.info("no_bet_skip_low_price", ticker=market.ticker, no_ask_cents=ask_cents)
            continue

        if market.strike_type == "less":
            bracket_label = f"≤{int(market.cap_strike) - 1}°F"
        elif market.strike_type == "greater":
            bracket_label = f"≥{int(market.floor_strike) + 1}°F"
        else:
            bracket_label = f"{int(market.floor_strike)}–{int(market.cap_strike)}°F"

        if ask_cents is not None and ask_cents > MAX_NO_BUY_CENTS:
            log.info("no_bet_skip_too_expensive", ticker=market.ticker, no_ask_cents=ask_cents)
            continue

        if ask is not None:
            price_cents = ask_cents
            reason = f"took live NO ask {ask:.2f}"
        elif market.yes_bid_dollars is not None:
            # No NO ask: cross the YES bid for immediate fill
            yes_bid_cents = round(market.yes_bid_dollars * 100)
            price_cents = 100 - yes_bid_cents
            reason = f"no NO ask — crossed YES bid {market.yes_bid_dollars:.2f} → NO at {price_cents}¢"
        else:
            log.info("no_bet_skip_no_liquidity", ticker=market.ticker)
            continue

        quantity = max(1, int(bet_size_usd / (price_cents / 100)))

        no_bets.append(BetDecision(
            market=market,
            side="no",
            price_cents=price_cents,
            quantity=quantity,
            observed_high_f=0.0,
            bracket=bracket_label,
            reason=reason,
        ))
        log.info(
            "no_bet_decision",
            ticker=market.ticker,
            bracket=bracket_label,
            no_ask=ask,
            price_cents=price_cents,
            quantity=quantity,
        )

    return no_bets
