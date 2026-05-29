"""
Async Kalshi REST client with RSA-PSS authentication.
Handles market lookup, order placement, and order status polling.
"""

import asyncio
import base64
import os
import time
import uuid
from dataclasses import dataclass
from typing import Optional

import aiohttp
import structlog
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

log = structlog.get_logger()

API_BASE = "https://api.elections.kalshi.com/trade-api/v2"
RETRYABLE = {429, 500, 502, 503, 504}

# Cache loaded RSA private keys by PEM path so we don't re-read/parse the file
# on every KalshiClient instantiation (one client is created per job per city).
_key_cache: dict = {}


def _load_private_key(key_path: str):
    """Load and cache an RSA private key from a PEM file path."""
    cached = _key_cache.get(key_path)
    if cached is not None:
        return cached
    with open(key_path, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    _key_cache[key_path] = key
    return key


@dataclass
class KalshiMarket:
    ticker: str
    title: str
    strike_type: str              # "between", "less", or "greater"
    floor_strike: Optional[float]
    cap_strike: Optional[float]
    yes_ask_dollars: Optional[float]
    no_ask_dollars: Optional[float]
    yes_bid_dollars: Optional[float]
    close_time: str

    def contains(self, temp_f: float) -> bool:
        """True when temp_f (rounded to integer °F) falls inside this bracket."""
        t = round(temp_f)
        if self.strike_type == "less":
            return t < self.cap_strike  # type: ignore
        if self.strike_type == "greater":
            return t > self.floor_strike  # type: ignore
        return self.floor_strike <= t <= self.cap_strike  # type: ignore

    @property
    def yes_ask_cents(self) -> Optional[int]:
        return round(self.yes_ask_dollars * 100) if self.yes_ask_dollars is not None else None


@dataclass
class PlacedOrder:
    order_id: str
    client_order_id: str
    ticker: str
    side: str
    price_cents: int
    quantity: int
    status: str = "open"
    filled: int = 0


class KalshiClient:
    def __init__(self, paper_mode: bool = False, **kwargs) -> None:
        self._paper = paper_mode
        self._session: Optional[aiohttp.ClientSession] = None

        # DRY_RUN is enforced at the client layer, not by convention. When on,
        # the client reads production market data but blocks every mutating
        # call (order placement, cancellation, raw POST/DELETE). The kwarg
        # overrides the KALSHI_DRY_RUN env var (default "true").
        self.dry_run = kwargs.pop(
            'dry_run',
            os.environ.get("KALSHI_DRY_RUN", "true").lower() == "true",
        )
        log.info("kalshi_client_mode", dry_run=self.dry_run)

        key_id = os.environ["KALSHI_API_KEY_ID"]
        key_path = os.environ["KALSHI_KEY_PATH"]
        # Cached so repeated client construction doesn't re-read/parse the PEM.
        self._private_key = _load_private_key(key_path)
        self._key_id = key_id

    async def __aenter__(self) -> "KalshiClient":
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        return self

    async def __aexit__(self, *_) -> None:
        if self._session:
            await self._session.close()

    # ── Auth ────────────────────────────────────────────────────────────────

    def _signing_headers(self, method: str, path: str) -> dict:
        ts = str(int(time.time() * 1000))
        # Must sign the full path including /trade-api/v2 prefix
        full_path = f"/trade-api/v2{path}"
        msg = (ts + method.upper() + full_path).encode()
        sig = self._private_key.sign(
            msg,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH),
            hashes.SHA256(),
        )
        return {
            "KALSHI-ACCESS-KEY": self._key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": base64.b64encode(sig).decode(),
            "Content-Type": "application/json",
        }

    # ── HTTP helpers ────────────────────────────────────────────────────────

    async def _get(self, path: str, params: dict | None = None, auth: bool = False) -> dict:
        headers = self._signing_headers("GET", path) if auth else {}
        return await self._request("GET", f"{API_BASE}{path}", params=params, headers=headers)

    async def _post(self, path: str, body: dict) -> dict:
        if self.dry_run:
            raise RuntimeError(f"DRY_RUN: mutating call blocked")
        headers = self._signing_headers("POST", path)
        return await self._request("POST", f"{API_BASE}{path}", json=body, headers=headers)

    async def _delete(self, path: str) -> dict:
        if self.dry_run:
            raise RuntimeError(f"DRY_RUN: mutating call blocked")
        headers = self._signing_headers("DELETE", path)
        return await self._request("DELETE", f"{API_BASE}{path}", headers=headers)

    async def _request(self, method: str, url: str, **kwargs) -> dict:
        assert self._session, "Use as async context manager"
        for attempt in range(3):
            try:
                async with self._session.request(method, url, **kwargs) as r:
                    if r.status in RETRYABLE:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    r.raise_for_status()
                    return await r.json()
            except aiohttp.ClientError as exc:
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** attempt)
                log.warning("kalshi_retry", attempt=attempt, error=str(exc))
        return {}

    # ── Market data ─────────────────────────────────────────────────────────

    async def get_markets_for_series(self, series_ticker: str, date_suffix: str) -> list[KalshiMarket]:
        """
        Fetch open markets for a series on a specific date.
        date_suffix format: '26MAY24' (YYMMMDD, uppercase).
        """
        data = await self._get(
            "/markets",
            params={"series_ticker": series_ticker, "status": "open", "limit": 20},
        )
        markets = []
        for m in data.get("markets", []):
            if date_suffix not in m["ticker"]:
                continue
            strike_type = m.get("strike_type")
            if strike_type not in ("between", "less", "greater"):
                continue
            ya = m.get("yes_ask_dollars")
            na = m.get("no_ask_dollars")
            yb = m.get("yes_bid_dollars")
            yes_ask = float(ya) if ya is not None else None
            yes_bid = float(yb) if yb is not None else None
            # Kalshi often omits no_ask_dollars; derive it from yes_bid (NO ask = 1 - YES bid)
            if na is not None:
                no_ask = float(na)
            elif yes_bid is not None:
                no_ask = round(1.0 - yes_bid, 4)
            else:
                no_ask = None
            markets.append(KalshiMarket(
                ticker=m["ticker"],
                title=m.get("title", ""),
                strike_type=strike_type,
                floor_strike=m.get("floor_strike"),
                cap_strike=m.get("cap_strike"),
                yes_ask_dollars=yes_ask,
                no_ask_dollars=no_ask,
                yes_bid_dollars=yes_bid,
                close_time=m.get("close_time", ""),
            ))
        return markets

    async def get_balance_usd(self) -> float:
        if self._paper:
            return 10_000.0
        data = await self._get("/portfolio/balance", auth=True)
        return data.get("balance", 0) / 100

    # ── Order management ────────────────────────────────────────────────────

    async def place_limit_order(
        self,
        ticker: str,
        side: str,
        price_cents: int,
        quantity: int,
    ) -> PlacedOrder:
        client_id = str(uuid.uuid4())

        if self.dry_run:
            # DRY_RUN: never touch the network. Return a synthetic filled order
            # so callers (e.g. the Condition 4 shadow job) can log a decision
            # without any possibility of a real trade.
            log.warning(
                "dry_run_order_blocked",
                ticker=ticker,
                side=side,
                price_cents=price_cents,
                qty=quantity,
            )
            return PlacedOrder(
                order_id=f"dryrun-{uuid.uuid4().hex[:8]}",
                client_order_id=client_id,
                ticker=ticker,
                side=side,
                price_cents=price_cents,
                quantity=quantity,
                status="filled",
                filled=quantity,
            )

        if self._paper:
            log.info("paper_order", ticker=ticker, side=side, price_cents=price_cents, qty=quantity)
            return PlacedOrder(
                order_id=f"paper-{client_id[:8]}",
                client_order_id=client_id,
                ticker=ticker,
                side=side,
                price_cents=price_cents,
                quantity=quantity,
                status="filled",
                filled=quantity,
            )

        body = {
            "ticker": ticker,
            "client_order_id": client_id,
            "type": "limit",
            "action": "buy",
            "side": side,
            "count": quantity,
            "yes_price": price_cents,  # always send yes_price; Kalshi converts for no-side orders
        }
        data = await self._post("/portfolio/orders", body)
        o = data.get("order", {})
        return PlacedOrder(
            order_id=o.get("order_id", ""),
            client_order_id=client_id,
            ticker=ticker,
            side=side,
            price_cents=price_cents,
            quantity=quantity,
            status=o.get("status", "open"),
            filled=int(float(o.get("fill_count_fp", 0) or 0)),
        )

    async def get_order_status(self, order_id: str) -> PlacedOrder | None:
        if self._paper:
            return None
        data = await self._get(f"/portfolio/orders/{order_id}", auth=True)
        o = data.get("order", {})
        if not o:
            return None
        return PlacedOrder(
            order_id=order_id,
            client_order_id=o.get("client_order_id", ""),
            ticker=o.get("ticker", ""),
            side=o.get("side", ""),
            price_cents=o.get("yes_price", 0),
            quantity=o.get("count", 0),
            status=o.get("status", "open"),
            filled=int(float(o.get("fill_count_fp", 0) or 0)),
        )

    async def cancel_order(self, order_id: str) -> bool:
        if self.dry_run:
            log.info("dry_run_cancel_blocked", order_id=order_id)
            return True
        if self._paper:
            return True
        try:
            await self._delete(f"/portfolio/orders/{order_id}")
            return True
        except Exception as exc:
            log.warning("cancel_failed", order_id=order_id, error=str(exc))
            return False

    async def wait_for_fill(self, order: PlacedOrder, timeout_seconds: int = 300) -> PlacedOrder:
        """Poll order status until filled or timeout, then cancel."""
        if self._paper:
            return order

        # Order may have filled immediately but fill_count races the response — poll once to confirm
        if order.status == "filled":
            updated = await self.get_order_status(order.order_id)
            if updated and updated.filled > 0:
                return updated
            order.filled = order.quantity  # fallback: status=filled means all contracts filled
            return order

        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            await asyncio.sleep(10)
            updated = await self.get_order_status(order.order_id)
            if updated and updated.status in ("filled", "executed"):
                if updated.filled == 0:
                    updated.filled = order.quantity  # API race: fill_count_fp lags ~10s
                log.info("order_filled", order_id=order.order_id, filled=updated.filled)
                return updated
            if updated and updated.status == "canceled":
                log.info("order_canceled", order_id=order.order_id)
                return updated

        log.warning("order_timeout", order_id=order.order_id, ticker=order.ticker)
        await self.cancel_order(order.order_id)
        order.status = "canceled"
        return order
