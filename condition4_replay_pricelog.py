"""
Condition 4 replay against real price_log JSONL.

Walks each day's logged Kalshi prices in 15-minute steps, calls decide_condition4
at each step using the REAL yes_ask values that were on the book at that moment,
and reports outcomes two ways:
  - against the final METAR running high in the log (best case, assumes
    Kalshi settles where METAR ends up)
  - against an empirical CDR sample drawn from metar_cdr_gap.csv (realistic)

Run:
    python condition4_replay_pricelog.py --pricelog path/to/2026-05-29.jsonl
    python condition4_replay_pricelog.py --pricelog logs/*.jsonl --slow_cities_only

Schema expected per JSONL line (matches your bot's run_price_snapshot):
    ts, city, local_hour, local_minute, current_f, running_high_f,
    high_set_hour, ticker, strike_type, floor_strike, cap_strike,
    yes_ask_c, yes_bid_c, no_ask_c, running_high_in_bracket
"""
from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from kalshi_weather_bot.bracket_distribution import load_gap_table
from kalshi_weather_bot.condition4 import (
    C4Snapshot,
    Condition4Tuning,
    MarketBracket,
    decide_condition4,
)
from kalshi_weather_bot.fees import fee_cents_total

# Cities where the lag analysis showed >60 min repricing window worth trading
SLOW_CITIES = {"San Antonio", "Chicago", "Boston", "LA", "NYC", "Minneapolis"}

MONTH_MAP = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
             "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}


def parse_ticker_date(ticker: str) -> str | None:
    """Extract the trading date from a ticker like 'KXHIGHNY-26MAY28-T76'."""
    parts = ticker.split("-")
    if len(parts) >= 2 and len(parts[1]) >= 7:
        return parts[1]
    return None


def date_from_ticker_date(date_str: str) -> datetime | None:
    """26MAY28 -> datetime(2026, 5, 28)."""
    try:
        yy, mon, dd = date_str[:2], date_str[2:5], date_str[5:]
        return datetime(2000 + int(yy), MONTH_MAP[mon], int(dd))
    except (KeyError, ValueError):
        return None


def load_logs(paths: list[Path]) -> list[dict]:
    out: list[dict] = []
    for p in paths:
        with open(p) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return out


def index_by_city_date(records: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """Group records into (city, trading_date) buckets."""
    out: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in records:
        d = parse_ticker_date(r.get("ticker", ""))
        if d is None:
            continue
        out[(r["city"], d)].append(r)
    return out


def markets_at_ts(records_at_ts: list[dict]) -> list[MarketBracket]:
    """Build the MarketBracket ladder for one timestamp from raw records."""
    out: list[MarketBracket] = []
    seen: set[tuple] = set()
    for r in records_at_ts:
        if r.get("strike_type") != "between":
            continue
        f, c = r.get("floor_strike"), r.get("cap_strike")
        if f is None or c is None:
            continue
        key = (f, c)
        if key in seen:
            continue
        seen.add(key)
        ask = r.get("yes_ask_c")
        out.append(MarketBracket(
            ticker=r["ticker"],
            floor=int(f),
            cap=int(c),
            yes_ask_cents=int(ask) if ask not in (None, 0) else None,
        ))
    return out


def replay_one_day(
    city: str,
    date_str: str,
    day_records: list[dict],
    gap,
    tuning: Condition4Tuning,
):
    """Walk timestamps in order; return first decision (if any) plus the
    final METAR running high observed in the log."""
    by_ts: dict[str, list[dict]] = defaultdict(list)
    for r in day_records:
        by_ts[r["ts"]].append(r)
    if not by_ts:
        return None, None

    final_running_high = max(r["running_high_f"] for r in day_records)
    trading_day = date_from_ticker_date(date_str)
    if trading_day is None:
        return None, final_running_high

    for ts in sorted(by_ts.keys()):
        bucket = by_ts[ts]
        sample = bucket[0]
        snap = C4Snapshot(
            running_high_f=sample["running_high_f"],
            current_f=sample["current_f"],
            high_set_hour=sample["high_set_hour"],
        )
        now_local = trading_day.replace(
            hour=int(sample["local_hour"]),
            minute=int(sample["local_minute"]),
        )
        markets = markets_at_ts(bucket)
        dec = decide_condition4(city, snap, markets, now_local, tuning, gap)
        if dec is not None:
            return (ts, dec), final_running_high
    return None, final_running_high


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--pricelog", nargs="+", required=True)
    p.add_argument("--gap_csv", default="analysis/metar_cdr_gap.csv")
    p.add_argument("--max_yes_ask_c", type=int, default=60)
    p.add_argument("--min_edge_cents", type=int, default=8)
    p.add_argument("--min_p_model", type=float, default=0.35)
    p.add_argument("--slow_cities_only", action="store_true")
    p.add_argument("--show_skips", action="store_true",
                   help="print one line per (city, day) even when no bet fires")
    args = p.parse_args()

    tuning = Condition4Tuning(
        max_yes_ask_c=args.max_yes_ask_c,
        min_edge_cents=args.min_edge_cents,
        min_p_model=args.min_p_model,
    )
    gap_table = load_gap_table(args.gap_csv)
    records = load_logs([Path(x) for x in args.pricelog])
    print(f"loaded {len(records)} records from {len(args.pricelog)} files")

    by_city_date = index_by_city_date(records)
    print(f"covering {len(by_city_date)} (city, day) pairs\n")

    rng = random.Random(0)
    per_city = defaultdict(lambda: {
        "bets": 0, "wins_metar": 0, "wins_cdr": 0,
        "gross_metar_c": 0, "gross_cdr_c": 0, "fees_c": 0,
    })
    detail_rows = []

    for (city, date_str), recs in sorted(by_city_date.items()):
        if args.slow_cities_only and city not in SLOW_CITIES:
            continue
        if city not in gap_table:
            if args.show_skips:
                print(f"  {city:18s} {date_str}  skip: no gap data")
            continue
        gap = gap_table[city]
        result, final_metar = replay_one_day(city, date_str, recs, gap, tuning)
        if result is None:
            if args.show_skips:
                final = f"{final_metar:.1f}F" if final_metar else "?"
                print(f"  {city:18s} {date_str}  no bet  (final METAR {final})")
            continue

        ts, dec = result
        metar_int = int(round(final_metar))
        win_metar = dec.floor <= metar_int <= dec.cap

        # Empirical CDR sample
        pool = []
        for k, c in gap.histogram.items():
            pool.extend([k] * c)
        sampled_gap = rng.choice(pool)
        cdr_int = metar_int - sampled_gap
        win_cdr = dec.floor <= cdr_int <= dec.cap

        cost_c = dec.contracts * dec.yes_ask_cents
        fee_c = fee_cents_total(dec.yes_ask_cents, dec.contracts)
        payout_metar_c = dec.contracts * 100 if win_metar else 0
        payout_cdr_c = dec.contracts * 100 if win_cdr else 0

        per_city[city]["bets"] += 1
        per_city[city]["wins_metar"] += 1 if win_metar else 0
        per_city[city]["wins_cdr"] += 1 if win_cdr else 0
        per_city[city]["gross_metar_c"] += payout_metar_c - cost_c
        per_city[city]["gross_cdr_c"] += payout_cdr_c - cost_c
        per_city[city]["fees_c"] += fee_c

        detail_rows.append({
            "city": city, "date": date_str, "ts": ts,
            "bracket": f"{dec.floor}-{dec.cap}",
            "ask": dec.yes_ask_cents, "p": dec.p_model, "edge": dec.edge_cents,
            "contracts": dec.contracts,
            "metar_int": metar_int, "cdr_int": cdr_int,
            "win_metar": win_metar, "win_cdr": win_cdr,
        })

    # Detail
    print(f"{'City':18s} {'Date':10s} {'Time':6s} {'Bkt':>8s} "
          f"{'Ask':>4s} {'P':>5s} {'Edge':>5s} {'Met':>4s} {'WinM':>5s} {'CDR':>4s} {'WinC':>5s}")
    print("-" * 96)
    for r in detail_rows:
        print(f"{r['city']:18s} {r['date']:10s} {r['ts'][11:16]:6s} "
              f"{r['bracket']:>8s} {r['ask']:>3d}c {r['p']:5.2f} {r['edge']:>4d}c "
              f"{r['metar_int']:>3d}F {('Y' if r['win_metar'] else 'N'):>5s} "
              f"{r['cdr_int']:>3d}F {('Y' if r['win_cdr'] else 'N'):>5s}")

    # Per-city summary
    print()
    print(f"{'City':18s} {'Bets':>5s} {'Win%M':>7s} {'Net$ M':>10s} "
          f"{'Win%C':>7s} {'Net$ C':>10s}")
    print("-" * 65)
    tot = {"bets": 0, "wins_metar": 0, "wins_cdr": 0,
           "gross_metar_c": 0, "gross_cdr_c": 0, "fees_c": 0}
    for city in sorted(per_city.keys()):
        d = per_city[city]
        wm = 100 * d["wins_metar"] / d["bets"] if d["bets"] else 0
        wc = 100 * d["wins_cdr"] / d["bets"] if d["bets"] else 0
        nm = (d["gross_metar_c"] - d["fees_c"]) / 100
        nc = (d["gross_cdr_c"] - d["fees_c"]) / 100
        print(f"{city:18s} {d['bets']:>5d} {wm:>6.1f}% ${nm:>+8.2f} {wc:>6.1f}% ${nc:>+8.2f}")
        for k in tot:
            tot[k] += d[k]
    if tot["bets"]:
        wm = 100 * tot["wins_metar"] / tot["bets"]
        wc = 100 * tot["wins_cdr"] / tot["bets"]
        nm = (tot["gross_metar_c"] - tot["fees_c"]) / 100
        nc = (tot["gross_cdr_c"] - tot["fees_c"]) / 100
        print(f"{'TOTAL':18s} {tot['bets']:>5d} {wm:>6.1f}% ${nm:>+8.2f} {wc:>6.1f}% ${nc:>+8.2f}")
    else:
        print("\nNo bets fired in this run.")
        print("Either the entry gates excluded everything, or the log doesn't cover")
        print("the right hours (Condition 4 wants snapshots from min_hour_local onward")
        print("when the running high is locked and brackets are mid-priced).")


if __name__ == "__main__":
    main()
