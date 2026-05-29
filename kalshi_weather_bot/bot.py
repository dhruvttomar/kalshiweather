"""
Main bot: schedules per-city jobs using a multi-model confidence framework.

Strategies per city per day:
  09:00 local — Morning Convergence: bet YES when ECMWF/GFS/NBM agree within 1.5°F
  13:00–20:00 local (every 30 min) — Continuous Monitor: confidence-scored YES bets
  (event-driven) — Post-Fill Rotation: manage open positions for up to 10 min after fill
  19:00 local — Late Day NO Sweep: bet NO on low-confidence brackets
  21:00 local — Condition 3: buy YES where market is already ≥85% confident (unchanged)

Run once per day (start it before 09:00 in the earliest local timezone).
APScheduler fires each city job at the right local hour/interval.
Bot shuts down at 02:00 UTC next calendar day.
"""

import asyncio
import json
import os
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Optional

import aiohttp
import pytz
import structlog
import yaml
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import shadow_positions

from .config import (
    BASE_BET_SIZE_USD,
    CITIES,
    CityConfig,
    CONDITION3_MIN_YES_CENTS,
    CONFIDENCE_THRESHOLD_HIGH,
    CONFIDENCE_THRESHOLD_LOW,
    CONFIDENCE_THRESHOLD_MED,
    EV_MARGIN_CENTS,
    FILL_TIMEOUT_SECONDS,
    MAX_NO_BUY_CENTS,
    MAX_YES_BUY_CENTS,
    MORNING_CONVERGENCE_SPREAD_F,
    MORNING_MAX_YES_CENTS,
    POST_FILL_MIN_CONFIDENCE,
    POST_FILL_ROTATION_DROP_CENTS,
)
from .confidence import compute_bracket_confidence
from .fees import expected_value_cents
from .kalshi_client import KalshiClient, KalshiMarket
from .state import load_state, save_state
from .strategy import decide_no_bets
from .weather_client import (
    get_ecmwf_forecast_high_f,
    get_gfs_forecast_high_f,
    get_nbm_forecast_high_f,
    get_temp_snapshot,
)

log = structlog.get_logger()

# Track positions: city_name -> {ticker: fill_price_cents}
_positions: dict[str, dict[str, int]] = {}

# Forecast cache: "{lat},{lon}" -> (timestamp, ecmwf_result, gfs_result, nbm_result)
_forecast_cache: dict[str, tuple] = {}
FORECAST_CACHE_TTL_SECONDS = 3600 * 6  # forecasts update every ~6h

# Condition 3 dedup
_condition3_attempted: set[str] = set()

# ── Condition 4 shadow trading ───────────────────────────────────────────────
# Where the shadow-trading decision log lives (one JSONL file per Kalshi date
# suffix). Every Condition 4 scan appends one line here whether or not it would
# have placed a bet, so the forward test has a complete audit trail.
CONDITION4_DECISIONS_DIR = Path(os.environ.get("CONDITION4_DECISIONS_DIR", "condition4_decisions"))
_gap_table_cache: dict = {}
_gap_table_cache_date: str = ""


def _load_gap_table_cached() -> dict:
    """Load gap table, reloading once per UTC day."""
    global _gap_table_cache, _gap_table_cache_date
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if today != _gap_table_cache_date:
        gap_csv = Path("analysis/metar_cdr_gap.csv")
        if gap_csv.exists():
            from .bracket_distribution import load_gap_table
            _gap_table_cache = load_gap_table(gap_csv)
            _gap_table_cache_date = today
    return _gap_table_cache


def _persist_state() -> None:
    """Write current in-memory positions and condition-3 dedup set to disk."""
    try:
        save_state(_positions, _condition3_attempted)
    except Exception as exc:  # never let persistence failure kill a trading job
        log.warning("state_save_failed", error=str(exc))


def _restore_state() -> None:
    """Load persisted positions and condition-3 dedup set into memory on startup."""
    global _positions, _condition3_attempted
    try:
        data = load_state()
    except Exception as exc:
        log.warning("state_load_failed", error=str(exc))
        return
    _positions = data.get("positions", {}) or {}
    _condition3_attempted = set(data.get("condition3_attempted", []) or [])
    log.info(
        "state_restored",
        cities_with_positions=len(_positions),
        condition3_attempted=len(_condition3_attempted),
    )


async def reconcile_positions(kalshi: KalshiClient) -> None:
    """
    Fetch live positions from Kalshi and log any discrepancy vs in-memory _positions.
    Does NOT auto-fix — operator reviews logs and decides.
    """
    try:
        data = await kalshi._get("/portfolio/positions", auth=True)
    except Exception as exc:
        log.warning("reconcile_fetch_failed", error=str(exc))
        return

    live_tickers: set[str] = set()
    for pos in data.get("market_positions", []) or []:
        ticker = pos.get("ticker")
        qty = pos.get("position", 0)
        if ticker and qty:
            live_tickers.add(ticker)

    local_tickers = {t for city in _positions.values() for t in city}

    only_local = local_tickers - live_tickers
    only_live = live_tickers - local_tickers
    if only_local:
        log.warning("reconcile_local_not_live", tickers=sorted(only_local))
    if only_live:
        log.warning("reconcile_live_not_local", tickers=sorted(only_live))
    if not only_local and not only_live:
        log.info("reconcile_ok", positions=len(live_tickers))


def _today_date_suffix(tz: str) -> str:
    """Return the Kalshi date suffix for today in the given timezone, e.g. '26MAY24'."""
    now = datetime.now(pytz.timezone(tz))
    return now.strftime("%y%b%d").upper()


async def _get_cached_forecasts(
    city: CityConfig,
    http_session: aiohttp.ClientSession,
) -> tuple[tuple[Optional[float], list[float]], tuple[Optional[float], list[float]], tuple[Optional[float], list[float]]]:
    """
    Return (ecmwf_result, gfs_result, nbm_result), fetching in parallel if cache is stale.
    Each result is a (daily_max, hourly_temps) tuple.
    """
    cache_key = f"{city.lat},{city.lon}"
    now_ts = time.monotonic()

    if cache_key in _forecast_cache:
        cached_ts, ecmwf_r, gfs_r, nbm_r = _forecast_cache[cache_key]
        if now_ts - cached_ts < FORECAST_CACHE_TTL_SECONDS:
            return ecmwf_r, gfs_r, nbm_r

    ecmwf_r, gfs_r, nbm_r = await asyncio.gather(
        get_ecmwf_forecast_high_f(city.lat, city.lon, city.timezone, http_session),
        get_gfs_forecast_high_f(city.lat, city.lon, city.timezone, http_session),
        get_nbm_forecast_high_f(city.lat, city.lon, city.timezone, http_session),
    )
    _forecast_cache[cache_key] = (now_ts, ecmwf_r, gfs_r, nbm_r)
    return ecmwf_r, gfs_r, nbm_r


def _bracket_label(market: KalshiMarket) -> str:
    if market.strike_type == "less":
        return f"≤{int(market.cap_strike) - 1}°F"
    elif market.strike_type == "greater":
        return f"≥{int(market.floor_strike) + 1}°F"
    else:
        return f"{int(market.floor_strike)}–{int(market.cap_strike)}°F"


def _bracket_floor_cap(market: KalshiMarket) -> tuple[int, int]:
    """Return (floor, cap) integers for tail-aware bracket bounds.

    NOTE: no longer used by the confidence scorer (which now reads strike_type
    and the raw strikes directly). Kept for any callers needing synthetic bounds.
    """
    if market.strike_type == "less":
        return 0, int(market.cap_strike) - 1
    elif market.strike_type == "greater":
        return int(market.floor_strike) + 1, 200
    else:
        return int(market.floor_strike), int(market.cap_strike)


def _confidence_bounds(market: KalshiMarket) -> tuple[int, int]:
    """Return (floor, cap) ints passed to compute_bracket_confidence.

    For tails, the relevant threshold is the single defined strike:
      greater -> threshold = floor_strike (used as bracket_floor)
      less    -> threshold = cap_strike   (used as bracket_cap)
    For between, the true floor/cap define the Gaussian center.
    """
    if market.strike_type == "less":
        return 0, int(market.cap_strike)
    elif market.strike_type == "greater":
        return int(market.floor_strike), 0
    else:
        return int(market.floor_strike), int(market.cap_strike)


def _score_markets(
    markets: list[KalshiMarket],
    ecmwf_high: Optional[float],
    gfs_high: Optional[float],
    nbm_high: Optional[float],
    metar_high: Optional[float],
    hour_of_day: int,
) -> list[tuple[KalshiMarket, float]]:
    """Return list of (market, confidence) sorted by confidence descending."""
    scored = []
    for m in markets:
        floor_i, cap_i = _confidence_bounds(m)
        ask_cents = m.yes_ask_cents
        conf = compute_bracket_confidence(
            bracket_floor=floor_i,
            bracket_cap=cap_i,
            strike_type=m.strike_type,
            ecmwf_high=ecmwf_high,
            gfs_high=gfs_high,
            nbm_high=nbm_high,
            metar_running_high=metar_high,
            market_yes_ask_cents=ask_cents,
            hour_of_day=hour_of_day,
        )
        scored.append((m, conf))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored


# ── Morning Convergence ──────────────────────────────────────────────────────

async def run_morning_convergence_bet(city: CityConfig, paper_mode: bool = False) -> None:
    """
    09:00 local: bet YES when ECMWF, GFS, and NBM agree within MORNING_CONVERGENCE_SPREAD_F.
    Uses $5 bet if spread <= 1.0°F, else $2.
    Does NOT place NO bets (morning uncertainty is too high for NO positions).
    """
    log.info("morning_convergence_start", city=city.name, paper=paper_mode)

    async with aiohttp.ClientSession() as http_session:
        ecmwf_r, gfs_r, nbm_r = await _get_cached_forecasts(city, http_session)

    ecmwf_high = ecmwf_r[0]
    gfs_high = gfs_r[0]
    nbm_high = nbm_r[0]

    highs = [h for h in [ecmwf_high, gfs_high, nbm_high] if h is not None]
    if len(highs) < 2:
        log.info("morning_no_bet", city=city.name, reason="insufficient_model_data")
        return

    spread = max(highs) - min(highs)
    if spread > MORNING_CONVERGENCE_SPREAD_F:
        log.info(
            "morning_no_bet",
            city=city.name,
            reason=f"spread {spread:.1f}°F > {MORNING_CONVERGENCE_SPREAD_F}",
            ecmwf_f=ecmwf_high,
            gfs_f=gfs_high,
            nbm_f=nbm_high,
        )
        return

    consensus = sum(highs) / len(highs)
    bet_usd = 5.0 if spread <= 1.0 else 2.0

    date_suffix = _today_date_suffix(city.timezone)
    async with KalshiClient(paper_mode=paper_mode) as kalshi:
        markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
        if not markets:
            log.warning("morning_no_markets", city=city.name, series=city.kalshi_series)
            return

        # Find bracket containing consensus forecast
        matching = [m for m in markets if m.contains(consensus)]
        if not matching:
            log.info(
                "morning_no_bracket",
                city=city.name,
                consensus_f=round(consensus, 1),
            )
            return

        market = matching[0]
        ask_cents = market.yes_ask_cents
        if ask_cents is None or ask_cents > MORNING_MAX_YES_CENTS:
            log.info(
                "morning_no_bet",
                city=city.name,
                reason=f"yes_ask {ask_cents}¢ > morning max {MORNING_MAX_YES_CENTS}¢",
            )
            return

        quantity = max(1, int(bet_usd / (ask_cents / 100)))

        # EV gate: estimate win probability for this bracket and skip if the
        # net expected value (after fees) is below EV_MARGIN_CENTS.
        floor_i, cap_i = _confidence_bounds(market)
        morning_hour = datetime.now(pytz.timezone(city.timezone)).hour
        win_prob = compute_bracket_confidence(
            bracket_floor=floor_i,
            bracket_cap=cap_i,
            strike_type=market.strike_type,
            ecmwf_high=ecmwf_high,
            gfs_high=gfs_high,
            nbm_high=nbm_high,
            metar_running_high=None,
            market_yes_ask_cents=ask_cents,
            hour_of_day=morning_hour,
        )
        ev = expected_value_cents(quantity, ask_cents, win_prob)
        if ev < EV_MARGIN_CENTS:
            log.info(
                "morning_ev_skip",
                city=city.name,
                bracket=_bracket_label(market),
                price_cents=ask_cents,
                win_prob=round(win_prob, 3),
                ev_cents=round(ev, 1),
            )
            return

        order = await kalshi.place_limit_order(
            ticker=market.ticker,
            side="yes",
            price_cents=ask_cents,
            quantity=quantity,
        )
        log.info(
            "morning_order_placed",
            city=city.name,
            ticker=market.ticker,
            bracket=_bracket_label(market),
            consensus_f=round(consensus, 1),
            spread_f=round(spread, 1),
            price_cents=ask_cents,
            quantity=quantity,
            bet_usd=bet_usd,
            order_id=order.order_id,
            paper=paper_mode,
        )

        filled = await kalshi.wait_for_fill(order, timeout_seconds=FILL_TIMEOUT_SECONDS)
        status = "filled" if filled.status in ("filled", "executed") else filled.status
        if status == "filled":
            city_positions = _positions.setdefault(city.name, {})
            city_positions[market.ticker] = ask_cents
            _persist_state()

        log.info(
            "morning_bet_done",
            city=city.name,
            bracket=_bracket_label(market),
            order_id=order.order_id,
            status=status,
            filled_contracts=filled.filled,
            cost_usd=round(filled.filled * ask_cents / 100, 2),
        )


# ── Post-Fill Rotation ───────────────────────────────────────────────────────

async def run_post_fill_rotation(
    city: CityConfig,
    ticker: str,
    fill_price_cents: int,
    paper_mode: bool = False,
) -> None:
    """
    Run for up to 10 minutes after a fill, polling every 60 seconds.
    Rotates to a better bracket if the held one drops significantly in value.
    Exits the position if confidence falls below POST_FILL_MIN_CONFIDENCE.
    """
    log.info("post_fill_rotation_start", city=city.name, ticker=ticker, fill_price=fill_price_cents)
    deadline = time.monotonic() + 600  # 10 minutes

    while time.monotonic() < deadline:
        await asyncio.sleep(60)

        async with aiohttp.ClientSession() as http_session:
            snap = await get_temp_snapshot(city.noaa_station, city.timezone, http_session)
            ecmwf_r, gfs_r, nbm_r = await _get_cached_forecasts(city, http_session)

        metar_high = snap["running_high_f"] if snap else None
        tz = pytz.timezone(city.timezone)
        hour_of_day = datetime.now(tz).hour

        ecmwf_high = ecmwf_r[0]
        gfs_high = gfs_r[0]
        nbm_high = nbm_r[0]

        date_suffix = _today_date_suffix(city.timezone)
        async with KalshiClient(paper_mode=paper_mode) as kalshi:
            markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
            if not markets:
                continue

            scored = _score_markets(markets, ecmwf_high, gfs_high, nbm_high, metar_high, hour_of_day)

            # Find held market
            held_market = next((m for m, _ in scored if m.ticker == ticker), None)
            if held_market is None:
                log.info("rotation_held_market_gone", city=city.name, ticker=ticker)
                return

            held_conf = next(c for m, c in scored if m.ticker == ticker)
            yes_bid = held_market.yes_bid_dollars
            yes_bid_cents = round(yes_bid * 100) if yes_bid is not None else None

            best_market, best_conf = scored[0]

            # Check if we should rotate or exit
            should_exit = False
            should_rotate = False
            rotation_target = None

            if yes_bid_cents is not None and yes_bid_cents < fill_price_cents - POST_FILL_ROTATION_DROP_CENTS:
                if best_conf >= CONFIDENCE_THRESHOLD_LOW and best_market.ticker != ticker:
                    should_rotate = True
                    rotation_target = best_market
                elif held_conf < POST_FILL_MIN_CONFIDENCE:
                    should_exit = True

            if should_rotate and rotation_target is not None:
                # Sell held bracket via NO order, then buy rotation target YES
                exit_price = 100 - (yes_bid_cents or 1)
                exit_qty = max(1, int(BASE_BET_SIZE_USD / (exit_price / 100)))
                exit_order = await kalshi.place_limit_order(
                    ticker=ticker,
                    side="no",
                    price_cents=exit_price,
                    quantity=exit_qty,
                )
                log.info(
                    "rotation_exit_placed",
                    city=city.name,
                    ticker=ticker,
                    exit_price=exit_price,
                    order_id=exit_order.order_id,
                )
                await kalshi.wait_for_fill(exit_order, timeout_seconds=FILL_TIMEOUT_SECONDS)

                new_ask_cents = rotation_target.yes_ask_cents
                if new_ask_cents is not None:
                    new_qty = max(1, int(BASE_BET_SIZE_USD / (new_ask_cents / 100)))
                    new_order = await kalshi.place_limit_order(
                        ticker=rotation_target.ticker,
                        side="yes",
                        price_cents=new_ask_cents,
                        quantity=new_qty,
                    )
                    log.info(
                        "rotation_entry_placed",
                        city=city.name,
                        new_ticker=rotation_target.ticker,
                        new_bracket=_bracket_label(rotation_target),
                        new_conf=round(best_conf, 3),
                        order_id=new_order.order_id,
                    )
                    filled = await kalshi.wait_for_fill(new_order, timeout_seconds=FILL_TIMEOUT_SECONDS)
                    if filled.status in ("filled", "executed"):
                        city_pos = _positions.setdefault(city.name, {})
                        city_pos.pop(ticker, None)
                        city_pos[rotation_target.ticker] = new_ask_cents
                        _persist_state()
                return

            elif should_exit:
                exit_price = 100 - (yes_bid_cents or 1)
                exit_qty = max(1, int(BASE_BET_SIZE_USD / (exit_price / 100)))
                exit_order = await kalshi.place_limit_order(
                    ticker=ticker,
                    side="no",
                    price_cents=exit_price,
                    quantity=exit_qty,
                )
                log.info(
                    "rotation_position_exit",
                    city=city.name,
                    ticker=ticker,
                    held_conf=round(held_conf, 3),
                    exit_price=exit_price,
                    order_id=exit_order.order_id,
                )
                await kalshi.wait_for_fill(exit_order, timeout_seconds=FILL_TIMEOUT_SECONDS)
                city_pos = _positions.setdefault(city.name, {})
                city_pos.pop(ticker, None)
                _persist_state()
                return

    log.info("post_fill_rotation_hold", city=city.name, ticker=ticker)


# ── Continuous Monitor ───────────────────────────────────────────────────────

async def run_continuous_monitor(city: CityConfig, paper_mode: bool = False) -> None:
    """
    Every 30 min 13:00–20:00 local: evaluate bracket confidence and place YES bets.
    Also places NO bets on very-low-confidence brackets.
    Triggers post-fill rotation as a background task after each YES fill.
    """
    tz = pytz.timezone(city.timezone)
    local_now = datetime.now(tz)
    hour_of_day = local_now.hour

    log.info("continuous_monitor_start", city=city.name, hour=hour_of_day, paper=paper_mode)

    async with aiohttp.ClientSession() as http_session:
        snap = await get_temp_snapshot(city.noaa_station, city.timezone, http_session)
        ecmwf_r, gfs_r, nbm_r = await _get_cached_forecasts(city, http_session)

    metar_high = snap["running_high_f"] if snap else None
    ecmwf_high = ecmwf_r[0]
    gfs_high = gfs_r[0]
    nbm_high = nbm_r[0]

    date_suffix = _today_date_suffix(city.timezone)
    async with KalshiClient(paper_mode=paper_mode) as kalshi:
        markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
        if not markets:
            log.warning("monitor_no_markets", city=city.name, series=city.kalshi_series)
            return

        scored = _score_markets(markets, ecmwf_high, gfs_high, nbm_high, metar_high, hour_of_day)
        if not scored:
            return

        best_market, best_conf = scored[0]

        log.info(
            "monitor_top_bracket",
            city=city.name,
            bracket=_bracket_label(best_market),
            confidence=round(best_conf, 3),
            metar_high=metar_high,
            ecmwf_f=ecmwf_high,
            gfs_f=gfs_high,
            nbm_f=nbm_high,
        )

        if best_conf < CONFIDENCE_THRESHOLD_LOW:
            log.info("monitor_no_bet", city=city.name, reason="confidence_below_threshold", conf=round(best_conf, 3))
            return

        # Check if already positioned in this bracket
        city_pos = _positions.get(city.name, {})
        if best_market.ticker in city_pos:
            log.info("monitor_already_positioned", city=city.name, ticker=best_market.ticker)
            return

        ask_cents = best_market.yes_ask_cents
        if ask_cents is None or ask_cents > MAX_YES_BUY_CENTS:
            log.info(
                "monitor_no_bet",
                city=city.name,
                reason=f"yes_ask {ask_cents}¢ > max {MAX_YES_BUY_CENTS}¢",
            )
            return

        # Determine bet size from confidence level
        if best_conf >= CONFIDENCE_THRESHOLD_HIGH:
            bet_usd = 5.0
        elif best_conf >= CONFIDENCE_THRESHOLD_MED:
            bet_usd = 2.0
        else:
            bet_usd = 1.0

        quantity = max(1, int(bet_usd / (ask_cents / 100)))

        # EV gate: skip YES if net expected value (after fees) is below margin.
        ev = expected_value_cents(quantity, ask_cents, best_conf)
        if ev < EV_MARGIN_CENTS:
            log.info(
                "monitor_ev_skip",
                city=city.name,
                bracket=_bracket_label(best_market),
                price_cents=ask_cents,
                confidence=round(best_conf, 3),
                ev_cents=round(ev, 1),
            )
            return

        order = await kalshi.place_limit_order(
            ticker=best_market.ticker,
            side="yes",
            price_cents=ask_cents,
            quantity=quantity,
        )
        log.info(
            "monitor_order_placed",
            city=city.name,
            ticker=best_market.ticker,
            bracket=_bracket_label(best_market),
            confidence=round(best_conf, 3),
            price_cents=ask_cents,
            quantity=quantity,
            bet_usd=bet_usd,
            order_id=order.order_id,
            paper=paper_mode,
        )

        # Place NO bets on very-low-confidence brackets (exclude the YES bracket).
        # fire-and-forget: NO fills don't block YES position management
        low_conf_markets = [m for m, c in scored if c <= 0.05 and m.ticker != best_market.ticker]
        no_bets = decide_no_bets(best_market, low_conf_markets if low_conf_markets else markets)
        for no_dec in no_bets:
            no_order = await kalshi.place_limit_order(
                ticker=no_dec.market.ticker,
                side="no",
                price_cents=100 - no_dec.price_cents,
                quantity=no_dec.quantity,
            )
            log.info(
                "monitor_no_order_placed",
                city=city.name,
                ticker=no_dec.market.ticker,
                bracket=no_dec.bracket,
                no_price_cents=no_dec.price_cents,
                quantity=no_dec.quantity,
                order_id=no_order.order_id,
            )

        filled = await kalshi.wait_for_fill(order, timeout_seconds=FILL_TIMEOUT_SECONDS)
        status = "filled" if filled.status in ("filled", "executed") else filled.status
        log.info(
            "monitor_bet_done",
            city=city.name,
            bracket=_bracket_label(best_market),
            order_id=order.order_id,
            status=status,
            filled_contracts=filled.filled,
            cost_usd=round(filled.filled * ask_cents / 100, 2),
        )

        if status == "filled":
            city_pos = _positions.setdefault(city.name, {})
            city_pos[best_market.ticker] = ask_cents
            _persist_state()
            # Fire post-fill rotation as background task
            asyncio.create_task(
                run_post_fill_rotation(city, best_market.ticker, ask_cents, paper_mode),
                name=f"rotation_{city.name}_{best_market.ticker}",
            )


# ── Late Day NO Sweep ────────────────────────────────────────────────────────

async def run_late_day_no_sweep(city: CityConfig, paper_mode: bool = False) -> None:
    """
    19:00 local: bet NO on all brackets except the highest-confidence one.
    Only proceeds if the daily high appears locked in (high_set_hour is at least 2h ago).
    """
    tz = pytz.timezone(city.timezone)
    local_hour = datetime.now(tz).hour
    log.info("late_day_sweep_start", city=city.name, paper=paper_mode)

    async with aiohttp.ClientSession() as http_session:
        snap = await get_temp_snapshot(city.noaa_station, city.timezone, http_session)
        ecmwf_r, gfs_r, nbm_r = await _get_cached_forecasts(city, http_session)

    if snap is None:
        log.warning("late_day_sweep_no_snap", city=city.name)
        return

    high_set_hour = snap.get("high_set_hour", -1)
    if high_set_hour < local_hour - 2:
        log.info("late_day_high_locked", city=city.name, high_set_hour=high_set_hour)
    else:
        log.info("late_day_high_not_locked", city=city.name, high_set_hour=high_set_hour, local_hour=local_hour)
        return

    metar_high = snap["running_high_f"]
    ecmwf_high = ecmwf_r[0]
    gfs_high = gfs_r[0]
    nbm_high = nbm_r[0]

    date_suffix = _today_date_suffix(city.timezone)
    async with KalshiClient(paper_mode=paper_mode) as kalshi:
        markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
        if not markets:
            log.warning("late_day_sweep_no_markets", city=city.name)
            return

        scored = _score_markets(markets, ecmwf_high, gfs_high, nbm_high, metar_high, local_hour)
        if not scored:
            return

        best_market, best_conf = scored[0]
        log.info(
            "late_day_best_bracket",
            city=city.name,
            bracket=_bracket_label(best_market),
            confidence=round(best_conf, 3),
        )

        # Bet NO on all brackets except the best one. Place each order exactly
        # once, collecting the PlacedOrder objects so we can await their fills.
        no_bets = decide_no_bets(best_market, markets)
        # Per-bracket YES confidence, used to estimate the NO win probability for the EV gate.
        conf_by_ticker = {m.ticker: c for m, c in scored}
        placed_orders = []
        for no_dec in no_bets:
            no_price_cents = 100 - no_dec.price_cents
            # NO wins when this bracket does NOT win: win_prob = 1 - bracket_confidence.
            no_win_prob = 1.0 - conf_by_ticker.get(no_dec.market.ticker, 0.0)
            no_ev = expected_value_cents(no_dec.quantity, no_price_cents, no_win_prob)
            if no_ev < EV_MARGIN_CENTS:
                log.info(
                    "late_day_no_ev_skip",
                    city=city.name,
                    ticker=no_dec.market.ticker,
                    bracket=no_dec.bracket,
                    no_price_cents=no_price_cents,
                    no_win_prob=round(no_win_prob, 3),
                    ev_cents=round(no_ev, 1),
                )
                continue
            no_order = await kalshi.place_limit_order(
                ticker=no_dec.market.ticker,
                side="no",
                price_cents=no_price_cents,
                quantity=no_dec.quantity,
            )
            placed_orders.append(no_order)
            log.info(
                "late_day_no_order",
                city=city.name,
                ticker=no_dec.market.ticker,
                bracket=no_dec.bracket,
                no_price_cents=no_dec.price_cents,
                order_id=no_order.order_id,
                paper=paper_mode,
            )

        # Wait for all NO fills from the orders we already placed above.
        if placed_orders:
            await asyncio.gather(*[
                kalshi.wait_for_fill(o, timeout_seconds=FILL_TIMEOUT_SECONDS)
                for o in placed_orders
            ])
        log.info("late_day_sweep_done", city=city.name, no_bets_placed=len(placed_orders))


# ── Condition 3 (unchanged) ──────────────────────────────────────────────────

async def run_condition3_sweep_all(paper_mode: bool) -> None:
    """Every-15-min wrapper: sweep all cities for Condition 3 signal."""
    await run_condition3_sweep(paper_mode, tz_name=None)


async def run_condition3_sweep(paper_mode: bool, tz_name: str | None = None) -> None:
    """
    Condition 3: fires the moment any bracket is priced >= CONDITION3_MIN_YES_CENTS.
    Runs every 15 min all day. _condition3_attempted dedup ensures one bet per city per day.
    If tz_name is given, only sweeps cities in that timezone (legacy; no longer used).
    """
    log.info("condition3_sweep_start", paper=paper_mode)

    async with KalshiClient(paper_mode=paper_mode) as kalshi:
        for city in CITIES:
            if tz_name is not None and city.timezone != tz_name:
                continue
            key = f"c3_{city.name}"
            if key in _condition3_attempted:
                continue

            date_suffix = _today_date_suffix(city.timezone)
            markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
            if not markets:
                continue

            # Find a bracket the market is highly confident about
            confident = [
                m for m in markets
                if m.yes_ask_dollars is not None
                and round(m.yes_ask_dollars * 100) >= CONDITION3_MIN_YES_CENTS
                and round(m.yes_ask_dollars * 100) <= MAX_YES_BUY_CENTS
            ]
            if not confident:
                log.info("condition3_no_signal", city=city.name)
                continue

            market = max(confident, key=lambda m: m.yes_ask_dollars)
            ask_cents = round(market.yes_ask_dollars * 100)

            bracket_label = _bracket_label(market)
            quantity = max(1, int(BASE_BET_SIZE_USD / (ask_cents / 100)))
            _condition3_attempted.add(key)
            _persist_state()

            order = await kalshi.place_limit_order(
                ticker=market.ticker,
                side="yes",
                price_cents=ask_cents,
                quantity=quantity,
            )
            log.info(
                "condition3_order_placed",
                city=city.name,
                ticker=market.ticker,
                bracket=bracket_label,
                yes_ask_cents=ask_cents,
                quantity=quantity,
                order_id=order.order_id,
                paper=paper_mode,
            )

            filled = await kalshi.wait_for_fill(order, timeout_seconds=FILL_TIMEOUT_SECONDS)
            status = "filled" if filled.status in ("filled", "executed") else filled.status
            log.info(
                "condition3_bet_done",
                city=city.name,
                bracket=bracket_label,
                status=status,
                filled_contracts=filled.filled,
                cost_usd=round(filled.filled * ask_cents / 100, 2),
            )

            # Place NO bets on all other brackets
            no_decisions = decide_no_bets(market, markets)
            no_orders = []
            for no_dec in no_decisions:
                no_order = await kalshi.place_limit_order(
                    ticker=no_dec.market.ticker,
                    side="no",
                    price_cents=100 - no_dec.price_cents,
                    quantity=no_dec.quantity,
                )
                no_orders.append((no_dec, no_order))
                log.info(
                    "condition3_no_order_placed",
                    city=city.name,
                    ticker=no_dec.market.ticker,
                    bracket=no_dec.bracket,
                    no_price_cents=no_dec.price_cents,
                    quantity=no_dec.quantity,
                    order_id=no_order.order_id,
                )

            if no_orders:
                no_fills = await asyncio.gather(*[
                    kalshi.wait_for_fill(no_order, timeout_seconds=FILL_TIMEOUT_SECONDS)
                    for _, no_order in no_orders
                ])
                for (no_dec, _), no_filled in zip(no_orders, no_fills):
                    no_status = "filled" if no_filled.status in ("filled", "executed") else no_filled.status
                    log.info(
                        "condition3_no_bet_done",
                        city=city.name,
                        bracket=no_dec.bracket,
                        order_id=no_filled.order_id,
                        status=no_status,
                        filled_contracts=no_filled.filled,
                        cost_usd=round(no_filled.filled * no_dec.price_cents / 100, 2),
                    )


# ── Price Snapshot (unchanged) ───────────────────────────────────────────────

PRICE_LOG_DIR = Path(os.environ.get("PRICE_LOG_DIR", "price_log"))


async def run_price_snapshot(paper_mode: bool = False) -> None:
    """
    Every 15 min: log current temp + running_high + all Kalshi bracket prices for
    every city whose local hour is within the observation window (10:00–20:59).

    One JSONL file per UTC date in PRICE_LOG_DIR. Each line is one market snapshot.
    Used to measure whether Kalshi prices lag 1-hour METAR observations — the core
    assumption behind the Condition 4 strategy.
    """
    PRICE_LOG_DIR.mkdir(parents=True, exist_ok=True)
    date_str  = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    log_path  = PRICE_LOG_DIR / f"{date_str}.jsonl"
    ts        = datetime.now(timezone.utc).isoformat()

    async with aiohttp.ClientSession() as http_session:
        async with KalshiClient(paper_mode=paper_mode) as kalshi:
            for city in CITIES:
                local_now  = datetime.now(pytz.timezone(city.timezone))
                local_hour = local_now.hour
                if not (10 <= local_hour <= 20):
                    continue

                snap = await get_temp_snapshot(city.noaa_station, city.timezone, http_session)
                if snap is None:
                    log.warning("snapshot_weather_failed", city=city.name)
                    continue

                date_suffix = _today_date_suffix(city.timezone)
                markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
                if not markets:
                    continue

                for mkt in markets:
                    record = {
                        "ts":                   ts,
                        "city":                 city.name,
                        "local_hour":           local_hour,
                        "local_minute":         local_now.minute,
                        "current_f":            snap["current_f"],
                        "running_high_f":       snap["running_high_f"],
                        "high_set_hour":        snap["high_set_hour"],
                        "ticker":               mkt.ticker,
                        "strike_type":          mkt.strike_type,
                        "floor_strike":         mkt.floor_strike,
                        "cap_strike":           mkt.cap_strike,
                        "yes_ask_c":            round(mkt.yes_ask_dollars * 100) if mkt.yes_ask_dollars is not None else None,
                        "yes_bid_c":            round(mkt.yes_bid_dollars * 100) if mkt.yes_bid_dollars is not None else None,
                        "no_ask_c":             round(mkt.no_ask_dollars  * 100) if mkt.no_ask_dollars  is not None else None,
                        "running_high_in_bracket": mkt.contains(snap["running_high_f"]),
                    }
                    with open(log_path, "a") as f:
                        f.write(json.dumps(record) + "\n")

                log.info(
                    "price_snapshot_logged",
                    city=city.name,
                    local_hour=local_hour,
                    running_high_f=snap["running_high_f"],
                    current_f=snap["current_f"],
                    markets=len(markets),
                )


# ── Condition 4 shadow job ───────────────────────────────────────────────────

CONDITION4_TUNING_PATH = Path("analysis/output/tuning.yaml")


async def run_condition4(city: CityConfig, paper_mode: bool = False) -> None:
    """Shadow-trade Condition 4 for one city: evaluate the decision, log it to
    a JSONL audit trail, and "place" it through a DRY_RUN client that can never
    send a real order. No live trading ever happens here.
    """
    # 1. Load per-city tuning ------------------------------------------------
    if not CONDITION4_TUNING_PATH.exists():
        log.warning("condition4_no_tuning_file", path=str(CONDITION4_TUNING_PATH))
        return
    try:
        tuning_doc = yaml.safe_load(CONDITION4_TUNING_PATH.read_text()) or {}
    except Exception as exc:
        log.warning("condition4_tuning_parse_failed", error=str(exc))
        return

    cities_cfg = tuning_doc.get("cities", {}) or {}
    city_cfg = cities_cfg.get(city.name)
    if not city_cfg or not city_cfg.get("enabled", False):
        log.info("condition4_city_disabled", city=city.name)
        return

    from .condition4 import (
        C4Snapshot,
        Condition4Tuning,
        MarketBracket,
        decide_condition4,
    )

    # Build Condition4Tuning from the keys the dataclass actually accepts.
    tuning_fields = Condition4Tuning.__dataclass_fields__.keys()
    tuning_kwargs = {k: v for k, v in city_cfg.items() if k in tuning_fields}
    tuning = Condition4Tuning(**tuning_kwargs)

    # 2. Gap table -----------------------------------------------------------
    gap_table = _load_gap_table_cached()
    if city.name not in gap_table:
        log.warning("condition4_no_gap_data", city=city.name)
        return

    # 3. Weather snapshot ----------------------------------------------------
    async with aiohttp.ClientSession() as http_session:
        snap = await get_temp_snapshot(city.noaa_station, city.timezone, http_session)
    if snap is None:
        log.warning("condition4_no_snapshot", city=city.name)
        return

    # Dedup: one decision per (city, trading date) per session.
    now_local = datetime.now(pytz.timezone(city.timezone))
    today_date = now_local.date()
    if shadow_positions.has_decision(city.name, today_date):
        log.info("condition4_already_logged", city=city.name, date=str(today_date))
        return

    # 4. Markets + decision (always DRY_RUN for shadow testing) --------------
    async with KalshiClient(dry_run=True) as kalshi:
        date_suffix = _today_date_suffix(city.timezone)
        markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
        if not markets:
            log.info("condition4_no_markets", city=city.name, series=city.kalshi_series)
            return

        ladder = [
            MarketBracket(
                ticker=m.ticker,
                floor=int(m.floor_strike),
                cap=int(m.cap_strike),
                yes_ask_cents=m.yes_ask_cents,
            )
            for m in markets
            if m.strike_type == "between"
            and m.floor_strike is not None
            and m.cap_strike is not None
        ]

        c4_snap = C4Snapshot(
            running_high_f=snap["running_high_f"],
            current_f=snap["current_f"],
            high_set_hour=snap["high_set_hour"],
        )

        from .fees import fee_cents_per_contract

        decision = decide_condition4(
            city.name,
            c4_snap,
            ladder,
            now_local,
            tuning,
            gap_table[city.name],
            fee_fn=fee_cents_per_contract,
        )

        # 5. Decision record -------------------------------------------------
        decision_record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "city": city.name,
            "local_hour": now_local.hour,
            "local_minute": now_local.minute,
            "running_high_f": snap["running_high_f"],
            "current_f": snap["current_f"],
            "high_set_hour": snap["high_set_hour"],
            "decision": None,
            "gate_result": "no_signal",
        }

        if decision is not None:
            decision_record["decision"] = {
                "ticker": decision.ticker,
                "floor": decision.floor,
                "cap": decision.cap,
                "yes_ask_cents": decision.yes_ask_cents,
                "p_model": decision.p_model,
                "edge_cents": decision.edge_cents,
                "contracts": decision.contracts,
                "cost_cents": decision.cost_cents,
                "reason": decision.reason,
            }
            decision_record["gate_result"] = "bet_placed"
            # Place through the dry_run client: logs a WARNING and returns a
            # synthetic order; no HTTP request is ever made.
            order = await kalshi.place_limit_order(
                ticker=decision.ticker,
                side="yes",
                price_cents=decision.yes_ask_cents,
                quantity=decision.contracts,
            )
            decision_record["dry_run_order_id"] = order.order_id

    # 6. Persist to JSONL audit log -----------------------------------------
    CONDITION4_DECISIONS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = CONDITION4_DECISIONS_DIR / f"{date_suffix}.jsonl"
    with open(log_path, "a") as f:
        f.write(json.dumps(decision_record) + "\n")

    # Record in the shared position store to dedup later scans this session.
    shadow_positions.record_decision(city.name, today_date, decision_record)

    # 7. Structured log ------------------------------------------------------
    if decision is not None:
        log.info(
            "condition4_decision_logged",
            city=city.name,
            gate_result=decision_record["gate_result"],
            ticker=decision.ticker,
            yes_ask_cents=decision.yes_ask_cents,
            edge_cents=decision.edge_cents,
        )
    else:
        log.info(
            "condition4_decision_logged",
            city=city.name,
            gate_result=decision_record["gate_result"],
        )


async def run_condition4_settlement_check(paper_mode: bool = False) -> None:
    """Append realized P&L to yesterday's Condition 4 decision log.

    For each decision that hasn't been settled yet, fetch the market result and
    record theoretical P&L (these are shadow trades, so P&L is hypothetical):
      result == "yes" -> contracts * (100 - yes_ask_cents)
      result == "no"  -> -contracts * yes_ask_cents
    Markets still open are left unsettled and retried on the next run.
    """
    yesterday_suffix = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%y%b%d").upper()
    log_path = CONDITION4_DECISIONS_DIR / f"{yesterday_suffix}.jsonl"
    if not log_path.exists():
        log.info("condition4_settlement_no_log", date=yesterday_suffix)
        return

    records: list[dict] = []
    with open(log_path) as f:
        for line in f:
            line = line.strip()
            if line:
                records.append(json.loads(line))

    # Per-city tallies for the summary log.
    summary: dict[str, dict] = {}
    total_pnl_cents = 0
    changed = False

    async with KalshiClient(dry_run=True) as kalshi:
        for rec in records:
            decision = rec.get("decision")
            if not decision or "settlement" in rec:
                continue
            ticker = decision["ticker"]
            try:
                data = await kalshi._get(f"/markets/{ticker}")
            except Exception as exc:
                log.warning("condition4_settlement_fetch_failed", ticker=ticker, error=str(exc))
                continue
            result = (data.get("market", {}) or {}).get("result")
            if not result:
                # Still open — leave unsettled, retry next run.
                continue

            contracts = int(decision["contracts"])
            ask = int(decision["yes_ask_cents"])
            if result == "yes":
                pnl = contracts * (100 - ask)
            elif result == "no":
                pnl = -contracts * ask
            else:
                pnl = 0

            rec["settlement"] = {"result": result, "pnl_cents": pnl}
            changed = True

            city = rec.get("city", "?")
            tally = summary.setdefault(city, {"wins": 0, "losses": 0, "pnl_cents": 0})
            if result == "yes":
                tally["wins"] += 1
            elif result == "no":
                tally["losses"] += 1
            tally["pnl_cents"] += pnl
            total_pnl_cents += pnl

    if changed:
        with open(log_path, "w") as f:
            for rec in records:
                f.write(json.dumps(rec) + "\n")

    log.info(
        "condition4_settlement_summary",
        date=yesterday_suffix,
        per_city=summary,
        total_pnl_cents=total_pnl_cents,
        total_pnl_usd=round(total_pnl_cents / 100, 2),
    )


# ── Scheduler ────────────────────────────────────────────────────────────────

def build_scheduler(paper_mode: bool = False) -> AsyncIOScheduler:
    """Register per-city jobs for each strategy.

    Feature flags (env vars, all default OFF):
      ENABLE_MORNING_CONVERGENCE=true  — 09:00 local multi-model convergence bet
      ENABLE_CONTINUOUS_MONITOR=true   — every 30 min 13:00-20:00 confidence bets
      ENABLE_NO_SWEEP=true             — 19:00 local late-day NO sweep

    Always ON: Condition 3 (21:00 local) and price snapshot (every 15 min).
    """
    scheduler = AsyncIOScheduler()

    enable_morning  = os.environ.get("ENABLE_MORNING_CONVERGENCE", "false").lower() == "true"
    enable_monitor  = os.environ.get("ENABLE_CONTINUOUS_MONITOR",  "false").lower() == "true"
    enable_no_sweep = os.environ.get("ENABLE_NO_SWEEP",            "false").lower() == "true"

    log.info(
        "scheduler_flags",
        morning_convergence=enable_morning,
        continuous_monitor=enable_monitor,
        no_sweep=enable_no_sweep,
    )

    for city in CITIES:
        tz = pytz.timezone(city.timezone)

        if enable_morning:
            scheduler.add_job(
                run_morning_convergence_bet,
                trigger="cron",
                hour=9,
                minute=0,
                timezone=tz,
                args=[city, paper_mode],
                id=f"morning_{city.name.replace(' ', '_')}",
                name=f"Morning Convergence {city.name}",
                misfire_grace_time=600,
                replace_existing=True,
            )

        if enable_monitor:
            scheduler.add_job(
                run_continuous_monitor,
                trigger="cron",
                hour="13-20",
                minute="0,30",
                timezone=tz,
                args=[city, paper_mode],
                id=f"monitor_{city.name.replace(' ', '_')}",
                name=f"Continuous Monitor {city.name}",
                misfire_grace_time=300,
                replace_existing=True,
            )

        if enable_no_sweep:
            scheduler.add_job(
                run_late_day_no_sweep,
                trigger="cron",
                hour=19,
                minute=0,
                timezone=tz,
                args=[city, paper_mode],
                id=f"late_sweep_{city.name.replace(' ', '_')}",
                name=f"Late Day NO Sweep {city.name}",
                misfire_grace_time=600,
                replace_existing=True,
            )

        log.info(
            "city_jobs_registered",
            city=city.name,
            tier=city.tier,
            timezone=city.timezone,
        )

    # Condition 3: every 15 min all day (UTC), fires immediately when any bracket
    # crosses CONDITION3_MIN_YES_CENTS. _condition3_attempted dedup prevents repeat bets.
    scheduler.add_job(
        run_condition3_sweep_all,
        trigger="cron",
        minute="0,15,30,45",
        timezone=pytz.utc,
        args=[paper_mode],
        id="condition3_allday",
        name="Condition 3 all-day sweep (every 15 min)",
        misfire_grace_time=300,
        replace_existing=True,
    )
    log.info("condition3_job_registered", schedule="every 15 min all day")

    # Condition 4 data logger: every 15 min, all day (self-filters by local hour inside)
    scheduler.add_job(
        run_price_snapshot,
        trigger="cron",
        minute="0,15,30,45",
        timezone=pytz.utc,
        args=[paper_mode],
        id="price_snapshot",
        name="Condition 4 price logger (every 15 min)",
        misfire_grace_time=300,
        replace_existing=True,
    )
    log.info("price_snapshot_job_registered", interval="every 15 min")

    # Condition 4 shadow trading: dry-run forward test. Gated behind
    # ENABLE_CONDITION4 (default off). Every 15 min, 10:00-22:00 local per city.
    enable_c4 = os.environ.get("ENABLE_CONDITION4", "false").lower() == "true"
    if enable_c4:
        for city in CITIES:
            tz = pytz.timezone(city.timezone)
            scheduler.add_job(
                run_condition4,
                trigger="cron",
                minute="0,15,30,45",
                hour="10-22",
                timezone=tz,
                args=[city, paper_mode],
                id=f"condition4_{city.name.replace(' ', '_')}",
                name=f"Condition 4 shadow {city.name}",
                misfire_grace_time=300,
                replace_existing=True,
            )
        log.info("condition4_jobs_registered", cities=len(CITIES))

        scheduler.add_job(
            run_condition4_settlement_check,
            trigger="cron",
            hour=6, minute=0,
            timezone=pytz.utc,
            args=[paper_mode],
            id="condition4_settlement",
            name="Condition 4 settlement check",
            misfire_grace_time=3600,
            replace_existing=True,
        )

    return scheduler


# Cities where the configured NOAA/METAR station may differ from Kalshi's official
# settlement station (NWS Climatological Daily Report site). Each entry is a
# (note) string logged as a WARNING at startup. Only include cities with a
# concrete, known divergence risk — do not fabricate.
METAR_SETTLEMENT_RISKS: dict[str, str] = {
    "NYC": "KJFK used for METAR; Kalshi may settle on Central Park (KNYC). Verify with Kalshi docs.",
}


async def validate_city_markets(paper_mode: bool) -> None:
    """
    For each city, fetch today's markets and WARN if zero are returned (e.g. a
    wrong/renamed series ticker such as Denver's KXHIGHTEMPDEN). Also emit
    METAR-vs-settlement-station warnings for known-risk cities. Log-only.
    """
    for city, note in METAR_SETTLEMENT_RISKS.items():
        log.warning("metar_settlement_risk", city=city, note=note)

    try:
        async with KalshiClient(paper_mode=paper_mode) as kalshi:
            for city in CITIES:
                date_suffix = _today_date_suffix(city.timezone)
                try:
                    markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
                except Exception as exc:
                    log.warning("startup_market_check_failed", city=city.name, error=str(exc))
                    continue
                if not markets:
                    log.warning(
                        "startup_no_markets",
                        city=city.name,
                        series=city.kalshi_series,
                        date_suffix=date_suffix,
                        note="zero markets returned — verify series ticker",
                    )
                else:
                    log.info("startup_markets_ok", city=city.name, count=len(markets))
    except Exception as exc:
        log.warning("startup_validation_failed", error=str(exc))


async def run(paper_mode: bool = False) -> None:
    mode_label = "PAPER" if paper_mode else "LIVE"
    log.warning("bot_starting", mode=mode_label, cities=len(CITIES))

    # Restore persisted positions / condition-3 dedup before doing anything.
    from .state import STATE_FILE
    state_existed = STATE_FILE.exists()
    _restore_state()

    # Reconcile in-memory positions against live Kalshi state (log-only) if we
    # restored anything from a prior run.
    if state_existed and not paper_mode:
        try:
            async with KalshiClient(paper_mode=paper_mode) as kalshi:
                await reconcile_positions(kalshi)
        except Exception as exc:
            log.warning("reconcile_startup_failed", error=str(exc))

    scheduler = build_scheduler(paper_mode)
    scheduler.start()

    try:
        # Run until 02:00 UTC the next calendar day — covers Pacific cities that bet at 19:00–21:00 PDT
        now_utc = datetime.now(pytz.utc)
        next_day_2am = (now_utc + timedelta(days=1)).replace(hour=2, minute=0, second=0, microsecond=0)
        seconds_until_cutoff = (next_day_2am - now_utc).total_seconds()
        log.info(
            "bot_running",
            shutdown_at_utc=next_day_2am.strftime("%Y-%m-%dT%H:%M:%SZ"),
            shutdown_in_hours=round(seconds_until_cutoff / 3600, 1),
        )
        await asyncio.sleep(max(seconds_until_cutoff, 60))
    finally:
        scheduler.shutdown(wait=False)
        log.info("bot_shutdown")
