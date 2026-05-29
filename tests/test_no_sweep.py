"""
Regression test for the late-day NO sweep double-placement bug.

The bug: run_late_day_no_sweep placed every NO order twice — once in the
initial loop, then again inside a second "wait for fills" block that opened a
fresh KalshiClient. This test asserts place_limit_order is called exactly once
per bracket.
"""
import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from kalshi_weather_bot import bot
from kalshi_weather_bot.config import CityConfig
from kalshi_weather_bot.kalshi_client import KalshiMarket, PlacedOrder


def _market(ticker, floor, cap, yes_bid):
    return KalshiMarket(
        ticker=ticker,
        title=ticker,
        strike_type="between",
        floor_strike=floor,
        cap_strike=cap,
        yes_ask_dollars=round(1.0 - yes_bid, 2),
        no_ask_dollars=round(1.0 - yes_bid, 2),
        yes_bid_dollars=yes_bid,
        close_time="",
    )


class _FakeKalshi:
    """Mock client recording every place_limit_order call."""

    def __init__(self, markets):
        self._markets = markets
        self.place_calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get_markets_for_series(self, series, suffix):
        return self._markets

    async def place_limit_order(self, ticker, side, price_cents, quantity):
        self.place_calls.append((ticker, side, price_cents, quantity))
        return PlacedOrder(
            order_id=f"ord-{len(self.place_calls)}",
            client_order_id="cid",
            ticker=ticker,
            side=side,
            price_cents=price_cents,
            quantity=quantity,
            status="filled",
            filled=quantity,
        )

    async def wait_for_fill(self, order, timeout_seconds=300):
        return order


@pytest.fixture
def city():
    return CityConfig("TestCity", 1, "KXTEST", "KTST", "America/Chicago", 30.0, -97.0)


def test_late_day_no_sweep_places_each_order_once(city):
    # Three brackets; best one (60-61, high yes_bid) is the YES winner and is
    # excluded by decide_no_bets. The other two should each get exactly one NO order.
    # Losing brackets priced with moderate yes_bid (0.40) so the NO ask is ~60¢ —
    # cheap enough that the EV gate passes given their ~0 win confidence.
    markets = [
        _market("KXTEST-60", 60, 61, yes_bid=0.90),  # best -> excluded from NO sweep
        _market("KXTEST-62", 62, 63, yes_bid=0.40),
        _market("KXTEST-64", 64, 65, yes_bid=0.40),
    ]
    fake = _FakeKalshi(markets)

    snap = {"running_high_f": 60.5, "high_set_hour": 12, "current_f": 60.5}

    async def fake_snapshot(*a, **k):
        return snap

    async def fake_forecasts(c, sess):
        # ECMWF/GFS/NBM all near 60 -> best bracket is 60-61
        return ((60.0, []), (60.0, []), (60.0, []))

    @asynccontextmanager
    async def fake_session():
        yield None

    with patch.object(bot, "KalshiClient", lambda paper_mode=False: fake), \
         patch.object(bot, "get_temp_snapshot", fake_snapshot), \
         patch.object(bot, "_get_cached_forecasts", fake_forecasts), \
         patch("aiohttp.ClientSession", lambda *a, **k: fake_session()), \
         patch.object(bot, "datetime") as mock_dt:
        # Force local hour to 19 and high_set_hour (12) < 19-2 so high is "locked"
        import datetime as real_datetime

        class _DT:
            @staticmethod
            def now(tz=None):
                return real_datetime.datetime(2026, 5, 28, 19, 0, tzinfo=tz)

        mock_dt.now = _DT.now

        asyncio.run(bot.run_late_day_no_sweep(city, paper_mode=False))

    # Only NO orders, one per non-best bracket (2 brackets) -> exactly 2 calls
    no_calls = [c for c in fake.place_calls if c[1] == "no"]
    assert len(no_calls) == 2, f"expected 2 NO orders, got {fake.place_calls}"

    # No ticker placed more than once
    tickers = [c[0] for c in no_calls]
    assert len(tickers) == len(set(tickers)), f"duplicate placements: {tickers}"
