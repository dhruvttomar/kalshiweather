#!/usr/bin/env python3
"""
Entry point for the Kalshi weather temperature bot.

Usage:
    python run.py           # live mode (real orders)
    python run.py --paper   # paper mode (no real orders)
    python run.py --test    # fire all city jobs immediately and exit (for debugging)
"""

import argparse
import asyncio
import os
import sys

import structlog
from dotenv import load_dotenv

load_dotenv()

structlog.configure(
    processors=[
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.add_log_level,
        structlog.processors.JSONRenderer(),
    ]
)

log = structlog.get_logger()


def _check_env() -> None:
    missing = [v for v in ("KALSHI_API_KEY_ID", "KALSHI_KEY_PATH") if not os.getenv(v)]
    if missing:
        sys.exit(f"Missing env vars: {', '.join(missing)}. Copy .env.example → .env and fill in.")
    key_path = os.environ["KALSHI_KEY_PATH"]
    if not os.path.exists(key_path):
        sys.exit(f"RSA key file not found: {key_path}")


async def _run_test(paper_mode: bool) -> None:
    """Fire every city bet immediately — used to verify the full pipeline."""
    import aiohttp
    import pytz
    from datetime import datetime
    from kalshi_weather_bot.config import CITIES
    from kalshi_weather_bot.bot import run_city_bet, _today_date_suffix
    from kalshi_weather_bot.kalshi_client import KalshiClient
    from kalshi_weather_bot.weather_client import get_observed_high_f
    from kalshi_weather_bot.strategy import decide

    log.info("test_run_start", cities=len(CITIES), paper=paper_mode)

    for city in CITIES:
        log.info("testing_city", city=city.name)
        async with aiohttp.ClientSession() as http:
            observed = await get_observed_high_f(city.noaa_station, city.timezone, http)
            log.info("observed_high", city=city.name, f=round(observed, 1) if observed else None)

            date_suffix = _today_date_suffix(city.timezone)
            async with KalshiClient(paper_mode=True) as kalshi:  # always paper in test
                markets = await kalshi.get_markets_for_series(city.kalshi_series, date_suffix)
                log.info("markets_found", city=city.name, count=len(markets),
                         tickers=[m.ticker for m in markets])

                if observed and markets:
                    decision = decide(observed, markets)
                    if decision:
                        log.info("would_bet", city=city.name, ticker=decision.market.ticker,
                                 bracket=decision.bracket, price_cents=decision.price_cents,
                                 qty=decision.quantity)
                    else:
                        log.info("no_bet", city=city.name)


def main() -> None:
    parser = argparse.ArgumentParser(description="Kalshi daily temperature bot")
    parser.add_argument("--paper", action="store_true", help="Paper mode (no real orders)")
    parser.add_argument("--test",  action="store_true", help="Run one cycle immediately and exit")
    args = parser.parse_args()

    _check_env()

    paper_mode = args.paper

    if args.test:
        asyncio.run(_run_test(paper_mode=True))
        return

    if not paper_mode:
        log.warning("live_mode_warning", message="LIVE MODE — real orders will be placed on Kalshi")

    from kalshi_weather_bot.bot import run
    asyncio.run(run(paper_mode=paper_mode))


if __name__ == "__main__":
    main()
