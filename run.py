#!/usr/bin/env python3
"""
Entry point for the Kalshi weather temperature bot.

Usage:
    python run.py   # live mode (real orders)
"""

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


def main() -> None:
    _check_env()
    log.warning("live_mode_warning", message="LIVE MODE — real orders will be placed on Kalshi")
    from kalshi_weather_bot.bot import run
    asyncio.run(run(paper_mode=False))


if __name__ == "__main__":
    main()
