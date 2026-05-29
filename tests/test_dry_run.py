"""Tests for the DRY_RUN enforcement layer in KalshiClient.

DRY_RUN is a hard client-layer guard: when on, the client may read production
market data but every mutating path (place_limit_order, cancel_order, _post,
_delete) is blocked. These tests prove no real order can leave the client.
"""
import asyncio
from unittest.mock import patch

import pytest

from kalshi_weather_bot.kalshi_client import KalshiClient, PlacedOrder


@pytest.fixture
def dry_client():
    """A KalshiClient constructed with dry_run=True, with key loading stubbed
    so the test never needs real Kalshi credentials on disk.
    """
    env = {"KALSHI_API_KEY_ID": "test-key-id", "KALSHI_KEY_PATH": "/nonexistent.pem"}
    with patch.dict("os.environ", env, clear=False), \
         patch("kalshi_weather_bot.kalshi_client._load_private_key", return_value=object()):
        client = KalshiClient(dry_run=True)
    return client


def test_dry_run_flag_set_from_kwarg(dry_client):
    assert dry_client.dry_run is True


def test_place_limit_order_returns_synthetic_order(dry_client):
    order = asyncio.run(
        dry_client.place_limit_order(
            ticker="KXHIGHNY-26MAY29-B75",
            side="yes",
            price_cents=42,
            quantity=10,
        )
    )
    assert isinstance(order, PlacedOrder)
    assert order.order_id.startswith("dryrun-")
    assert order.status == "filled"
    assert order.filled == 10
    assert order.price_cents == 42
    assert order.quantity == 10


def test_post_raises_runtimeerror_when_dry_run(dry_client):
    with pytest.raises(RuntimeError, match="DRY_RUN"):
        asyncio.run(dry_client._post("/portfolio/orders", {"ticker": "x"}))


def test_delete_raises_runtimeerror_when_dry_run(dry_client):
    with pytest.raises(RuntimeError, match="DRY_RUN"):
        asyncio.run(dry_client._delete("/portfolio/orders/abc"))


def test_cancel_order_returns_true_without_network(dry_client):
    # No session is opened; if cancel tried to hit the network it would fail.
    result = asyncio.run(dry_client.cancel_order("some-order-id"))
    assert result is True


def test_env_var_default_is_dry_run_true():
    """With no kwarg and KALSHI_DRY_RUN unset, dry_run defaults to True."""
    env = {"KALSHI_API_KEY_ID": "test-key-id", "KALSHI_KEY_PATH": "/nonexistent.pem"}
    with patch.dict("os.environ", env, clear=False), \
         patch("kalshi_weather_bot.kalshi_client._load_private_key", return_value=object()):
        import os
        os.environ.pop("KALSHI_DRY_RUN", None)
        client = KalshiClient()
    assert client.dry_run is True


def test_kwarg_overrides_env_var():
    """dry_run kwarg=False overrides KALSHI_DRY_RUN=true env."""
    env = {
        "KALSHI_API_KEY_ID": "test-key-id",
        "KALSHI_KEY_PATH": "/nonexistent.pem",
        "KALSHI_DRY_RUN": "true",
    }
    with patch.dict("os.environ", env, clear=False), \
         patch("kalshi_weather_bot.kalshi_client._load_private_key", return_value=object()):
        client = KalshiClient(dry_run=False)
    assert client.dry_run is False
