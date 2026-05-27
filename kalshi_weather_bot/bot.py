"""
Main bot: schedules a bet job for each city at its configured local time,
then executes the observe → decide → place → wait flow.

Run once per day (start it before 14:00 in the earliest local timezone).
APScheduler fires each city job at the right local hour; the bot then shuts
down after all jobs have run (or at midnight UTC to be safe).
"""

import asyncio
import json
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import pytz
import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .config import CITIES, BET_SIZE_USD, CityConfig, CONDITION3_MIN_YES_CENTS, FILL_TIMEOUT_SECONDS, MAX_YES_BUY_CENTS, MORNING_BET_CITIES, MORNING_BET_SIZE_USD
from .kalshi_client import KalshiClient
from .strategy import decide, decide_no_bets
from .weather_client import get_forecast_high_f, get_gfs_forecast_high_f, get_observed_high_f, get_temp_snapshot, get_temp_trend

log = structlog.get_logger()

# Track which cities have already been attempted today (avoids re-firing on restart)
_attempted: set[str] = set()


def _today_date_suffix(tz: str) -> str:
    """Return the Kalshi date suffix for today in the given timezone, e.g. '26MAY24'."""
    now = datetime.now(pytz.timezone(tz))
    return now.strftime("%y%b%d").upper()


async def run_city_bet(city: CityConfig, paper_mode: bool) -> None:
    """Full observe → decide → place → wait flow for one city."""
    if city.name in _attempted:
        log.info("already_attempted_today", city=city.name)
        return
    _attempted.add(city.name)

    log.info("city_bet_start", city=city.name, tier=city.tier, paper=paper_mode)

    async with aiohttp.ClientSession() as http_session:
        # ── 1. Get current observed high ───────────────────────────────────
        observed_high = await get_observed_high_f(city.noaa_station, city.timezone, http_session)
        if observed_high is None:
            log.error("weather_fetch_failed", city=city.name)
            return

        # ── 1b. Skip if temp is still rising toward a higher forecast ─────────
        if True:
            trend = await get_temp_trend(city.noaa_station, city.timezone, http_session)
            if trend == "rising":
                forecast_high = await get_forecast_high_f(city.lat, city.lon, city.timezone, http_session)
                if forecast_high is not None and forecast_high > observed_high + 2.0:
                    log.info(
                        "temp_still_rising_skip",
                        city=city.name,
                        observed_f=round(observed_high, 1),
                        forecast_f=round(forecast_high, 1),
                        gap_f=round(forecast_high - observed_high, 1),
                    )
                    return

        # ── 2. Get today's Kalshi markets ──────────────────────────────────
        date_suffix = _today_date_suffix(city.timezone)
        async with KalshiClient(paper_mode=paper_mode) as kalshi:
            markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
            if not markets:
                log.warning("no_markets_found", city=city.name, series=city.kalshi_series, date=date_suffix)
                return

            # ── 3. Decide which bracket to bet YES on ──────────────────────
            decision = decide(observed_high, markets)
            if decision is None:
                log.info("no_bet", city=city.name, observed_f=round(observed_high, 1))
                return

            # ── 4. Place the order ─────────────────────────────────────────
            order = await kalshi.place_limit_order(
                ticker=decision.market.ticker,
                side="yes",
                price_cents=decision.price_cents,
                quantity=decision.quantity,
            )
            log.info(
                "order_placed",
                city=city.name,
                ticker=decision.market.ticker,
                bracket=decision.bracket,
                observed_f=round(observed_high, 1),
                price_cents=decision.price_cents,
                quantity=decision.quantity,
                order_id=order.order_id,
                paper=paper_mode,
            )

            # ── 5. Place NO bets on all other brackets ─────────────────────
            no_decisions = decide_no_bets(decision.market, markets)
            no_orders = []
            for no_dec in no_decisions:
                no_order = await kalshi.place_limit_order(
                    ticker=no_dec.market.ticker,
                    side="no",
                    price_cents=100 - no_dec.price_cents,  # API takes yes_price; NO at X¢ = yes_price 100-X
                    quantity=no_dec.quantity,
                )
                no_orders.append((no_dec, no_order))
                log.info(
                    "no_order_placed",
                    city=city.name,
                    ticker=no_dec.market.ticker,
                    bracket=no_dec.bracket,
                    no_price_cents=no_dec.price_cents,
                    quantity=no_dec.quantity,
                    order_id=no_order.order_id,
                    paper=paper_mode,
                )

            # ── 6. Wait for YES fill ───────────────────────────────────────
            filled = await kalshi.wait_for_fill(order, timeout_seconds=FILL_TIMEOUT_SECONDS)
            status = "filled" if filled.status in ("filled", "executed") else filled.status
            log.info(
                "city_bet_done",
                city=city.name,
                bracket=decision.bracket,
                order_id=order.order_id,
                status=status,
                filled_contracts=filled.filled,
                cost_usd=round(filled.filled * decision.price_cents / 100, 2),
            )

            # Wait for NO fills concurrently
            if no_orders:
                no_fills = await asyncio.gather(*[
                    kalshi.wait_for_fill(no_order, timeout_seconds=FILL_TIMEOUT_SECONDS)
                    for _, no_order in no_orders
                ])
                for (no_dec, _), no_filled in zip(no_orders, no_fills):
                    no_status = "filled" if no_filled.status in ("filled", "executed") else no_filled.status
                    log.info(
                        "no_bet_done",
                        city=city.name,
                        bracket=no_dec.bracket,
                        order_id=no_filled.order_id,
                        status=no_status,
                        filled_contracts=no_filled.filled,
                        cost_usd=round(no_filled.filled * no_dec.price_cents / 100, 2),
                    )


async def run_morning_bet(city: CityConfig, paper_mode: bool) -> None:
    """Morning forecast bet: fires at 09:00 local, bets on the predicted bracket.

    Uses NWS NBM hourly forecast as primary (HRRR-blended, most accurate for US).
    Falls back to GFS seamless if NWS is unavailable.
    """
    log.info("morning_bet_start", city=city.name, paper=paper_mode)

    async with aiohttp.ClientSession() as http_session:
        forecast_high = await get_forecast_high_f(city.lat, city.lon, city.timezone, http_session)
        source = "nws_nbm"
        if forecast_high is None:
            log.warning("nws_forecast_unavailable_trying_gfs", city=city.name)
            forecast_high = await get_gfs_forecast_high_f(city.lat, city.lon, city.timezone, http_session)
            source = "gfs_seamless"
        if forecast_high is None:
            log.warning("morning_forecast_unavailable", city=city.name)
            return
        log.info("morning_forecast_source", city=city.name, source=source, forecast_f=round(forecast_high, 1))

        date_suffix = _today_date_suffix(city.timezone)
        async with KalshiClient(paper_mode=paper_mode) as kalshi:
            markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
            if not markets:
                log.warning("morning_no_markets", city=city.name, series=city.kalshi_series)
                return

            decision = decide(forecast_high, markets, bet_size_usd=MORNING_BET_SIZE_USD)
            if decision is None:
                log.info("morning_no_bet", city=city.name, forecast_f=round(forecast_high, 1))
                return

            order = await kalshi.place_limit_order(
                ticker=decision.market.ticker,
                side="yes",
                price_cents=decision.price_cents,
                quantity=decision.quantity,
            )
            log.info(
                "morning_order_placed",
                city=city.name,
                ticker=decision.market.ticker,
                bracket=decision.bracket,
                forecast_f=round(forecast_high, 1),
                forecast_source=source,
                price_cents=decision.price_cents,
                quantity=decision.quantity,
                order_id=order.order_id,
                paper=paper_mode,
            )

            filled = await kalshi.wait_for_fill(order, timeout_seconds=FILL_TIMEOUT_SECONDS)
            status = "filled" if filled.status in ("filled", "executed") else filled.status
            log.info(
                "morning_bet_done",
                city=city.name,
                bracket=decision.bracket,
                order_id=order.order_id,
                status=status,
                filled_contracts=filled.filled,
                cost_usd=round(filled.filled * decision.price_cents / 100, 2),
            )


_condition3_attempted: set[str] = set()


async def run_condition3_sweep(paper_mode: bool, tz_name: str) -> None:
    """
    Condition 3: runs at 23:00 local for each timezone.
    Only sweeps cities in tz_name — so Pacific cities are swept at 11pm Pacific,
    Eastern cities at 11pm Eastern, etc.
    If market has priced a bracket above CONDITION3_MIN_YES_CENTS, buy YES.
    """
    log.info("condition3_sweep_start", timezone=tz_name, paper=paper_mode)

    async with KalshiClient(paper_mode=paper_mode) as kalshi:
        for city in CITIES:
            if city.timezone != tz_name:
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

            if market.strike_type == "less":
                bracket_label = f"≤{int(market.cap_strike) - 1}°F"
            elif market.strike_type == "greater":
                bracket_label = f"≥{int(market.floor_strike) + 1}°F"
            else:
                bracket_label = f"{int(market.floor_strike)}–{int(market.cap_strike)}°F"

            quantity = max(1, int(BET_SIZE_USD / (ask_cents / 100)))
            _condition3_attempted.add(key)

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


PRICE_LOG_DIR = Path("/root/weatherkalshi/price_log")


async def run_price_snapshot(paper_mode: bool) -> None:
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


def build_scheduler(paper_mode: bool) -> AsyncIOScheduler:
    """Register one cron job per city at its configured local bet hour."""
    scheduler = AsyncIOScheduler()

    for city in CITIES:
        tz = pytz.timezone(city.timezone)
        scheduler.add_job(
            run_city_bet,
            trigger="cron",
            hour=city.bet_hour_local,
            minute=0,
            timezone=tz,
            args=[city, paper_mode],
            id=f"bet_{city.name.replace(' ', '_')}",
            name=f"Bet {city.name} (Tier {city.tier})",
            misfire_grace_time=600,  # 10 min grace if job fires late
            replace_existing=True,
        )
        log.info(
            "job_registered",
            city=city.name,
            tier=city.tier,
            bet_at=f"{city.bet_hour_local:02d}:00 {city.timezone}",
        )

        if city.name in MORNING_BET_CITIES:
            scheduler.add_job(
                run_morning_bet,
                trigger="cron",
                hour=9,
                minute=0,
                timezone=tz,
                args=[city, paper_mode],
                id=f"morning_{city.name.replace(' ', '_')}",
                name=f"Morning GFS Bet {city.name}",
                misfire_grace_time=600,
                replace_existing=True,
            )
            log.info(
                "morning_job_registered",
                city=city.name,
                bet_at=f"09:00 {city.timezone}",
                bet_size_usd=MORNING_BET_SIZE_USD,
            )

    # Condition 3: one job per unique timezone at 23:00 local
    seen_tz: set[str] = set()
    for city in CITIES:
        if city.timezone in seen_tz:
            continue
        seen_tz.add(city.timezone)
        tz = pytz.timezone(city.timezone)
        scheduler.add_job(
            run_condition3_sweep,
            trigger="cron",
            hour=23,
            minute=0,
            timezone=tz,
            args=[paper_mode, city.timezone],
            id=f"condition3_{city.timezone.replace('/', '_')}",
            name=f"Condition 3 sweep ({city.timezone})",
            misfire_grace_time=600,
            replace_existing=True,
        )
        log.info("condition3_job_registered", timezone=city.timezone, bet_at=f"23:00 {city.timezone}")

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

    return scheduler


async def run(paper_mode: bool) -> None:
    mode_label = "PAPER" if paper_mode else "LIVE"
    log.warning("bot_starting", mode=mode_label, cities=len(CITIES))

    scheduler = build_scheduler(paper_mode)
    scheduler.start()

    try:
        # Keep running until tomorrow midnight UTC (bot is designed to start fresh each day)
        now_utc = datetime.now(pytz.utc)
        tomorrow_midnight = now_utc.replace(hour=23, minute=59, second=0, microsecond=0)
        seconds_until_midnight = (tomorrow_midnight - now_utc).total_seconds()
        log.info("bot_running", shutdown_in_hours=round(seconds_until_midnight / 3600, 1))
        await asyncio.sleep(max(seconds_until_midnight, 60))
    finally:
        scheduler.shutdown(wait=False)
        log.info("bot_shutdown")
