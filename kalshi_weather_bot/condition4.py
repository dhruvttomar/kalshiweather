"""
Condition 4 v2 strategy: probability-distribution-over-brackets.

The original Condition 4 design ("the running high is locked, buy the bracket
containing it") implicitly assumes METAR_high == CDR_settlement_max. The IEM
gap analysis showed that assumption is wrong for most cities by several °F
with non-trivial scatter, so the strategy must evaluate the FULL bracket
ladder against the model-implied distribution rather than just betting the
single running-high bracket.

Decision rule, applied per city per scan:
  1. Survival gates (gate sets 1-3 from the original v1):
       - now_local.hour >= tuning.min_hour_local
       - hours_since_high >= tuning.min_hours_since_high
       - (running_high - current_temp) >= tuning.min_temp_below_high_f
     These come from the high_locked.csv analysis; they ensure the METAR
     running high is the day's final METAR max with P ~ 1.0.

  2. Compute P(CDR in bracket) for every bracket on Kalshi's ladder using
     the empirical gap distribution for the city (bracket_distribution.py).

  3. For each bracket, compute expected edge per contract:
       edge_cents = round(100 * P_model) - yes_ask_cents - fee_cents_per_contract(yes_ask_cents)
     A bracket is a candidate IFF:
       edge_cents >= tuning.min_edge_cents
       yes_ask_cents <= tuning.max_yes_ask_c
       (1 - P_model) >= tuning.min_loss_buffer  # avoid buying near 100¢

  4. Among candidates, return the bet with the highest edge_cents. (Multi-
     bracket spreads are supported via decide_condition4_all(); use this
     single-bracket form when the runtime can only execute one ticket per
     scan.)

If gate (1) fails: return None.
If no bracket passes (3): return None.

Notes on conservatism:
  - We refuse to place a bet if the gap data for the city has fewer than
    MIN_N_DAYS observations; small-sample probabilities are unreliable.
  - We refuse if the highest-edge bracket has P_model below
    tuning.min_p_model. Selling NO on near-zero probability brackets is
    the inverse trade and is deliberately not handled here; it belongs in
    a separate function with its own risk treatment.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from .bracket_distribution import CityGap, bracket_probability
from .fees import fee_cents_per_contract

MIN_N_DAYS = 200  # require at least this many gap observations to bet


@dataclass(frozen=True)
class Condition4Tuning:
    min_hour_local: int = 15
    min_hours_since_high: int = 2
    min_temp_below_high_f: float = 1.0
    max_yes_ask_c: int = 60         # set conservatively until lag data confirms
    min_edge_cents: int = 8         # expected edge after fees per contract
    min_p_model: float = 0.35       # don't bet very-low-probability brackets
    min_loss_buffer: float = 0.05   # don't pay above 95¢ (1 - 0.05)
    max_dollar_per_bet: float = 5.0


@dataclass(frozen=True)
class MarketBracket:
    """Minimal market shape this strategy needs - keeps it decoupled from
    KalshiMarket so unit tests don't have to fake API responses.
    """
    ticker: str
    floor: int          # inclusive integer °F
    cap: int            # inclusive integer °F
    yes_ask_cents: Optional[int]   # None if no ask is currently live


@dataclass(frozen=True)
class C4Decision:
    ticker: str
    floor: int
    cap: int
    yes_ask_cents: int
    p_model: float
    edge_cents: int
    contracts: int
    cost_cents: int
    reason: str


@dataclass(frozen=True)
class C4Snapshot:
    running_high_f: float
    current_f: float
    high_set_hour: int   # local hour 0-23 the running high was set


def _passes_survival_gates(
    snap: C4Snapshot, now_local: datetime, tuning: Condition4Tuning
) -> Optional[str]:
    if now_local.hour < tuning.min_hour_local:
        return f"hour {now_local.hour} < min {tuning.min_hour_local}"
    hours_since = now_local.hour - snap.high_set_hour
    if hours_since < tuning.min_hours_since_high:
        return f"hours_since_high {hours_since} < min {tuning.min_hours_since_high}"
    temp_below = snap.running_high_f - snap.current_f
    if temp_below < tuning.min_temp_below_high_f:
        return f"temp_below {temp_below:.1f}F < min {tuning.min_temp_below_high_f}"
    return None


def _evaluate_bracket(
    market: MarketBracket,
    metar_int_max: int,
    gap: CityGap,
    tuning: Condition4Tuning,
    fee_fn: Callable[[int], int] = fee_cents_per_contract,
) -> Optional[C4Decision]:
    """Score one bracket. Returns a decision if it passes, else None."""
    if market.yes_ask_cents is None:
        return None
    ask = market.yes_ask_cents
    if ask > tuning.max_yes_ask_c:
        return None
    if ask >= int(round(100 * (1 - tuning.min_loss_buffer))):
        return None

    p = bracket_probability(metar_int_max, market.floor, market.cap, gap)
    if p < tuning.min_p_model:
        return None

    # Edge in cents per contract:
    #   E[payout] - cost - fee = 100*p - ask - fee
    fee = fee_fn(ask)
    edge_cents = round(100 * p) - ask - fee
    if edge_cents < tuning.min_edge_cents:
        return None

    contracts = max(1, int((tuning.max_dollar_per_bet * 100) // ask))
    cost = contracts * ask + fee_fn(ask) * contracts  # approximate per-contract fee
    return C4Decision(
        ticker=market.ticker,
        floor=market.floor,
        cap=market.cap,
        yes_ask_cents=ask,
        p_model=p,
        edge_cents=edge_cents,
        contracts=contracts,
        cost_cents=cost,
        reason=f"P={p:.3f} ask={ask}c edge={edge_cents}c",
    )


def decide_condition4(
    city: str,
    snap: C4Snapshot,
    markets: list[MarketBracket],
    now_local: datetime,
    tuning: Condition4Tuning,
    gap: CityGap,
    fee_fn: Callable[[int], int] = fee_cents_per_contract,
) -> Optional[C4Decision]:
    """Return the single best bet across all brackets, or None.

    Survival gates apply first. Then every bracket on the supplied ladder is
    scored against the empirical gap distribution; the highest-edge bracket
    that passes the gates is returned.
    """
    if gap.n_days < MIN_N_DAYS:
        return None

    reason = _passes_survival_gates(snap, now_local, tuning)
    if reason is not None:
        return None

    metar_int_max = int(round(snap.running_high_f))
    candidates = []
    for m in markets:
        d = _evaluate_bracket(m, metar_int_max, gap, tuning, fee_fn)
        if d is not None:
            candidates.append(d)

    if not candidates:
        return None
    candidates.sort(key=lambda d: d.edge_cents, reverse=True)
    return candidates[0]


def decide_condition4_all(
    city: str,
    snap: C4Snapshot,
    markets: list[MarketBracket],
    now_local: datetime,
    tuning: Condition4Tuning,
    gap: CityGap,
    fee_fn: Callable[[int], int] = fee_cents_per_contract,
) -> list[C4Decision]:
    """Return EVERY bracket that passes the gates, sorted by edge.

    Use this if the runtime can place multiple YES tickets in one scan
    (a spread bet). Each ticket is still gated by the tuning thresholds
    independently. Caller is responsible for capping total dollar exposure
    across the spread - the per-bet cap in tuning applies to each leg.
    """
    if gap.n_days < MIN_N_DAYS:
        return []
    if _passes_survival_gates(snap, now_local, tuning) is not None:
        return []

    metar_int_max = int(round(snap.running_high_f))
    out = []
    for m in markets:
        d = _evaluate_bracket(m, metar_int_max, gap, tuning, fee_fn)
        if d is not None:
            out.append(d)
    out.sort(key=lambda d: d.edge_cents, reverse=True)
    return out
