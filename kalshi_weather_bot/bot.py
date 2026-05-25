"""
Main bot: schedules a bet job for each city at its configured local time,
then executes the observe → decide → place → wait flow.

Run once per day (start it before 14:00 in the earliest local timezone).
APScheduler fires each city job at the right local hour; the bot then shuts
down after all jobs have run (or at midnight UTC to be safe).
"""

import asyncio
import os
from datetime import datetime

import aiohttp
import pytz
import structlog
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from .config import CITIES, CityConfig, FILL_TIMEOUT_SECONDS
from .kalshi_client import KalshiClient
from .strategy import decide
from .weather_client import get_forecast_high_f, get_observed_high_f, get_temp_trend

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

        # ── 1b. Tier 2/3 only: skip if temp is still rising toward a higher forecast ──
        if city.tier >= 2:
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

            # ── 5. Wait for fill ───────────────────────────────────────────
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
