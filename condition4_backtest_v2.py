"""
Condition 4 backtest v2: sweep buy hours (10-17), target-price sell, stop-loss.

Strategy:
  At buy_hour, observe running daily high → determine bracket.
  Buy at fair price = P(final in bracket | running_high_at_buy in bracket).
  Each subsequent hour:
    - If bracket breaks (running_high > bracket cap) → sell at STOP_LOSS (2¢)
    - If estimated sell probability >= target → sell at target price
    - If end of day → settle at 1.0 or 0.0

Fair price at each hour = P(final in B | still in B at H), computed cross-sectionally
from 5 years of historical hourly data.  Market pricing lag means we may buy below
fair value early in the day and sell closer to fair value later.
"""

import asyncio
import aiohttp
from datetime import date
from collections import defaultdict

CITIES = [
    ("San Antonio",  29.53, -98.47,  "America/Chicago"),
    ("Houston",      29.65, -95.28,  "America/Chicago"),
    ("Las Vegas",    36.08, -115.15, "America/Los_Angeles"),
    ("Atlanta",      33.64, -84.43,  "America/New_York"),
    ("Denver",       39.86, -104.67, "America/Denver"),
    ("Phoenix",      33.43, -112.01, "America/Phoenix"),
    ("Austin",       30.19, -97.67,  "America/Chicago"),
    ("Dallas",       32.90, -97.04,  "America/Chicago"),
    ("Minneapolis",  44.88, -93.22,  "America/Chicago"),
    ("Oklahoma City",35.39, -97.60,  "America/Chicago"),
    ("Miami",        25.80, -80.29,  "America/New_York"),
    ("Boston",       42.36, -71.01,  "America/New_York"),
    ("Philadelphia", 39.87, -75.24,  "America/New_York"),
    ("Chicago",      41.98, -87.91,  "America/Chicago"),
    ("NYC",          40.64, -73.78,  "America/New_York"),
    ("Washington DC",38.85, -77.04,  "America/New_York"),
    ("Seattle",      47.45, -122.31, "America/Los_Angeles"),
    ("LA",           33.94, -118.41, "America/Los_Angeles"),
    ("San Francisco",37.62, -122.38, "America/Los_Angeles"),
    ("New Orleans",  29.99, -90.26,  "America/Chicago"),
]

START  = date(2021, 1, 1)
END    = date(2025, 12, 31)
MONTHS = (5, 6, 7, 8)

BUY_HOURS    = list(range(10, 18))   # 10am – 5pm local
MAX_SELL_H   = 21                    # don't simulate past 9pm
STOP_LOSS    = 0.02                  # sell at 2¢ when bracket broken
TARGETS      = [0.70, 0.75, 0.80, 0.85, 0.90]
MIN_BUY_PRICE = 0.25                 # skip if already almost-certain-loss
MAX_BUY_PRICE = 0.82                 # skip if already near-certain-win (no edge)
MIN_DAYS      = 20                   # skip bracket/hour combos with too few samples


def bracket_floor(temp_f: float) -> int:
    t = round(temp_f)
    return t if t % 2 == 0 else t - 1


async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()


def running_high_at(hours: dict, h: int) -> float:
    return max(v for hh, v in hours.items() if hh <= h)


def precompute_cond_probs(days: list[dict], bracket: int, buy_hour: int) -> dict[int, float]:
    """
    For days where running_high_at_buy is in `bracket`, compute
    P(final in bracket | still in bracket at sell_h) for each sell_h.
    Returns {sell_h: probability}.
    """
    probs = {}
    for sell_h in range(buy_hour + 1, MAX_SELL_H + 1):
        still_in = []
        for d in days:
            if sell_h not in d:
                continue
            rh = running_high_at(d, sell_h)
            if bracket_floor(rh) == bracket:
                still_in.append(d)
        if len(still_in) < 5:
            continue
        p = sum(1 for d in still_in if bracket_floor(max(d.values())) == bracket) / len(still_in)
        probs[sell_h] = p
    return probs


async def backtest_city(session, name, lat, lon, tz):
    data = await fetch(session, "https://archive-api.open-meteo.com/v1/archive", {
        "latitude": lat, "longitude": lon,
        "hourly": "temperature_2m",
        "temperature_unit": "fahrenheit",
        "timezone": tz,
        "start_date": START.isoformat(),
        "end_date": END.isoformat(),
    })

    times = data["hourly"]["time"]
    temps = data["hourly"]["temperature_2m"]

    daily: dict[str, dict[int, float]] = defaultdict(dict)
    for t, v in zip(times, temps):
        if v is None:
            continue
        if int(t[5:7]) not in MONTHS:
            continue
        daily[t[:10]][int(t[11:13])] = v

    if not daily:
        return

    all_days = list(daily.values())
    best_results: list[dict] = []

    for buy_hour in BUY_HOURS:
        # Group qualifying days by bracket
        bracket_days: dict[int, list[dict]] = defaultdict(list)
        for hours in all_days:
            if buy_hour not in hours:
                continue
            rh = running_high_at(hours, buy_hour)
            bracket_days[bracket_floor(rh)].append(hours)

        for bracket, days in bracket_days.items():
            if len(days) < MIN_DAYS:
                continue

            buy_price = sum(
                1 for d in days if bracket_floor(max(d.values())) == bracket
            ) / len(days)

            if not (MIN_BUY_PRICE <= buy_price <= MAX_BUY_PRICE):
                continue

            # Precompute conditional probabilities for all sell hours
            cond_probs = precompute_cond_probs(days, bracket, buy_hour)
            if not cond_probs:
                continue

            for target in TARGETS:
                if target <= buy_price + 0.05:
                    continue  # target must be meaningfully above buy price

                total_pnl = 0.0
                wins = 0
                stop_losses = 0

                for hours in days:
                    pnl = None

                    for sell_h in range(buy_hour + 1, MAX_SELL_H + 1):
                        if sell_h not in hours:
                            continue

                        rh_sell = running_high_at(hours, sell_h)

                        # Bracket broken → stop-loss
                        if bracket_floor(rh_sell) != bracket:
                            pnl = STOP_LOSS - buy_price
                            stop_losses += 1
                            break

                        # Check if estimated sell price hits target
                        p = cond_probs.get(sell_h)
                        if p is not None and p >= target:
                            pnl = target - buy_price
                            wins += 1
                            break

                    if pnl is None:
                        # Held to settlement
                        won = bracket_floor(max(hours.values())) == bracket
                        pnl = (1.0 if won else 0.0) - buy_price
                        if won:
                            wins += 1
                        else:
                            stop_losses += 1

                    total_pnl += pnl

                n = len(days)
                avg_pnl_c = total_pnl / n * 100

                best_results.append({
                    "buy_hour":      buy_hour,
                    "target_c":      int(target * 100),
                    "n":             n,
                    "buy_price_c":   round(buy_price * 100, 1),
                    "avg_pnl_c":     round(avg_pnl_c, 2),
                    "win_pct":       round(wins / n * 100, 1),
                    "stop_pct":      round(stop_losses / n * 100, 1),
                    "bracket":       bracket,
                })

    if not best_results:
        print(f"\n{name}: no qualifying combos")
        return

    best_results.sort(key=lambda x: x["avg_pnl_c"], reverse=True)
    top = best_results[:8]

    total_trades = sum(r["n"] for r in best_results)
    avg_all = sum(r["avg_pnl_c"] * r["n"] for r in best_results) / total_trades if total_trades else 0

    print(f"\n{name}  (summer days evaluated: ~{best_results[0]['n']})")
    print(f"  {'Buy':>5}  {'Target':>7}  {'N':>5}  {'Buy¢':>6}  {'AvgPnL':>8}  {'Win%':>6}  {'SL%':>5}")
    for r in top:
        marker = " ◄" if r["avg_pnl_c"] >= 5.0 else ""
        print(f"  {r['buy_hour']:02d}:00  {r['target_c']:>5}¢  {r['n']:>5}  {r['buy_price_c']:>5.1f}¢"
              f"  {r['avg_pnl_c']:>+7.2f}¢  {r['win_pct']:>5.1f}%  {r['stop_pct']:>4.1f}%{marker}")


async def main():
    print("Condition 4 backtest v2 — summer (May–Aug) 2021–2025")
    print(f"Buy sweep: {BUY_HOURS[0]}:00–{BUY_HOURS[-1]}:00 local")
    print(f"Targets: {[f'{int(t*100)}¢' for t in TARGETS]}")
    print(f"Stop-loss: {int(STOP_LOSS*100)}¢ on bracket break")
    print("=" * 70)
    async with aiohttp.ClientSession() as s:
        for name, lat, lon, tz in CITIES:
            await backtest_city(s, name, lat, lon, tz)
            await asyncio.sleep(1)  # avoid rate limit


asyncio.run(main())
