#!/usr/bin/env python3
"""
Query Kalshi /portfolio/settlements and /portfolio/fills,
reconcile fills to settlements, and output per-city per-day realized P&L.

Usage: python reconcile_pnl.py [--days N] [--csv output.csv]

TODO: verify settlement/fills endpoint pagination if volume is high.
"""
import argparse
import asyncio
import csv
import sys
from collections import defaultdict
from datetime import datetime, timezone, timedelta

from dotenv import load_dotenv

from kalshi_weather_bot.config import CITIES
from kalshi_weather_bot.fees import calc_fee_cents
from kalshi_weather_bot.kalshi_client import KalshiClient

# Map Kalshi series ticker -> city name for grouping.
_SERIES_TO_CITY = {c.kalshi_series: c.name for c in CITIES}


def _city_for_ticker(ticker: str) -> str:
    """Best-effort city lookup: longest matching series prefix wins."""
    best = None
    for series, city in _SERIES_TO_CITY.items():
        if ticker.startswith(series) and (best is None or len(series) > len(best[0])):
            best = (series, city)
    return best[1] if best else "UNKNOWN"


async def _fetch_all(kalshi: KalshiClient, path: str, key: str, params: dict) -> list[dict]:
    """Fetch a portfolio collection, following cursor pagination."""
    out: list[dict] = []
    cursor = None
    for _ in range(100):  # hard cap to avoid infinite loops
        p = dict(params)
        if cursor:
            p["cursor"] = cursor
        data = await kalshi._get(path, params=p, auth=True)
        out.extend(data.get(key, []) or [])
        cursor = data.get("cursor")
        if not cursor:
            break
    return out


async def reconcile(days: int) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff_ts = int(cutoff.timestamp())

    async with KalshiClient(paper_mode=False) as kalshi:
        settlements = await _fetch_all(
            kalshi, "/portfolio/settlements", "settlements",
            {"limit": 200, "min_ts": cutoff_ts},
        )
        fills = await _fetch_all(
            kalshi, "/portfolio/fills", "fills",
            {"limit": 200, "min_ts": cutoff_ts},
        )

    # Aggregate fill cost and fees by ticker.
    fill_cost_c: dict[str, float] = defaultdict(float)
    fill_fees_c: dict[str, float] = defaultdict(float)
    for f in fills:
        ticker = f.get("ticker", "")
        count = int(f.get("count", 0) or 0)
        # Kalshi fill price is in cents on the side that was bought.
        price = int(f.get("yes_price", f.get("price", 0)) or 0)
        fill_cost_c[ticker] += count * price
        fill_fees_c[ticker] += calc_fee_cents(count, price)

    # Aggregate settlement value by ticker.
    settle_value_c: dict[str, float] = defaultdict(float)
    settle_day: dict[str, str] = {}
    for s in settlements:
        ticker = s.get("ticker", "")
        # revenue is the payout received at settlement, in cents.
        revenue = float(s.get("revenue", s.get("settled_value", 0)) or 0)
        settle_value_c[ticker] += revenue
        ts = s.get("settled_time") or s.get("ts")
        if ts:
            try:
                settle_day[ticker] = datetime.fromisoformat(
                    str(ts).replace("Z", "+00:00")
                ).date().isoformat()
            except Exception:
                pass

    # Build per-(city, day) realized P&L rows.
    rows_by_key: dict[tuple[str, str], dict] = {}
    all_tickers = set(fill_cost_c) | set(settle_value_c)
    for ticker in all_tickers:
        city = _city_for_ticker(ticker)
        day = settle_day.get(ticker, "unsettled")
        key = (city, day)
        row = rows_by_key.setdefault(
            key, {"city": city, "day": day, "fill_cost_c": 0.0,
                  "fees_c": 0.0, "settle_value_c": 0.0}
        )
        row["fill_cost_c"] += fill_cost_c.get(ticker, 0.0)
        row["fees_c"] += fill_fees_c.get(ticker, 0.0)
        row["settle_value_c"] += settle_value_c.get(ticker, 0.0)

    rows = []
    for row in rows_by_key.values():
        pnl_c = row["settle_value_c"] - row["fill_cost_c"] - row["fees_c"]
        row["realized_pnl_usd"] = round(pnl_c / 100.0, 2)
        row["fill_cost_usd"] = round(row["fill_cost_c"] / 100.0, 2)
        row["fees_usd"] = round(row["fees_c"] / 100.0, 2)
        row["settle_value_usd"] = round(row["settle_value_c"] / 100.0, 2)
        rows.append(row)

    rows.sort(key=lambda r: (r["day"], r["city"]))
    return rows


def _print_table(rows: list[dict]) -> None:
    print(f"{'Day':<12} {'City':<16} {'FillCost':>10} {'Fees':>8} {'Settled':>10} {'P&L':>10}")
    print("-" * 70)
    total = 0.0
    for r in rows:
        total += r["realized_pnl_usd"]
        print(f"{r['day']:<12} {r['city']:<16} {r['fill_cost_usd']:>10.2f} "
              f"{r['fees_usd']:>8.2f} {r['settle_value_usd']:>10.2f} "
              f"{r['realized_pnl_usd']:>+10.2f}")
    print("-" * 70)
    print(f"{'TOTAL':<28} {'':>10} {'':>8} {'':>10} {total:>+10.2f}")


def _write_csv(rows: list[dict], path: str) -> None:
    fields = ["day", "city", "fill_cost_usd", "fees_usd",
              "settle_value_usd", "realized_pnl_usd"]
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"Wrote {len(rows)} rows to {path}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Reconcile Kalshi realized P&L.")
    ap.add_argument("--days", type=int, default=30, help="lookback window in days")
    ap.add_argument("--csv", help="optional CSV output path")
    args = ap.parse_args()

    load_dotenv()
    rows = asyncio.run(reconcile(args.days))
    if not rows:
        print("No settlements/fills found in the lookback window.")
        sys.exit(0)
    _print_table(rows)
    if args.csv:
        _write_csv(rows, args.csv)


if __name__ == "__main__":
    main()
