"""
Condition 4 backtest v3: plateau-entry filter.

Key new filter vs v2:
  Only enter when the running_high_at_buy_hour has NOT increased vs
  running_high_at_(buy_hour - 1). This means temperature is no longer
  making new highs — a plateau/peak signal. Should dramatically cut
  stop-loss rate because temp is no longer rising.

Also tests: require flat for 2 consecutive hours (buy_hour-1 AND buy_hour-2).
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

BUY_HOURS    = list(range(11, 19))
MAX_SELL_H   = 21
STOP_LOSS    = 0.02
TARGETS      = [0.70, 0.75, 0.80, 0.85, 0.90]
MIN_BUY_PRICE = 0.25
MAX_BUY_PRICE = 0.82
MIN_DAYS      = 10


def bracket_floor(temp_f: float) -> int:
    t = round(temp_f)
    return t if t % 2 == 0 else t - 1


async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()


def running_high_at(hours: dict, h: int) -> float:
    return max(v for hh, v in hours.items() if hh <= h)


def precompute_cond_probs(days, bracket, buy_hour):
    probs = {}
    for sell_h in range(buy_hour + 1, MAX_SELL_H + 1):
        still_in = []
        for d in days:
            if sell_h not in d:
                continue
            if bracket_floor(running_high_at(d, sell_h)) == bracket:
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
    best_results = []

    # Test two filter modes
    for flat_hours_required in [1, 2]:  # 1 = flat last 1hr, 2 = flat last 2hrs
        for buy_hour in BUY_HOURS:
            # Filter: only days where running_high hasn't increased in `flat_hours_required` hours
            bracket_days: dict[int, list[dict]] = defaultdict(list)
            for hours in all_days:
                if buy_hour not in hours:
                    continue
                # Check plateau condition
                rh_now = running_high_at(hours, buy_hour)
                plateau = True
                for look_back in range(1, flat_hours_required + 1):
                    prev_h = buy_hour - look_back
                    if prev_h not in hours:
                        plateau = False
                        break
                    rh_prev = running_high_at(hours, prev_h)
                    if rh_prev < rh_now:  # still rising → not plateau
                        plateau = False
                        break
                if not plateau:
                    continue
                bracket_days[bracket_floor(rh_now)].append(hours)

            for bracket, days in bracket_days.items():
                if len(days) < MIN_DAYS:
                    continue

                buy_price = sum(
                    1 for d in days if bracket_floor(max(d.values())) == bracket
                ) / len(days)

                if not (MIN_BUY_PRICE <= buy_price <= MAX_BUY_PRICE):
                    continue

                cond_probs = precompute_cond_probs(days, bracket, buy_hour)
                if not cond_probs:
                    continue

                for target in TARGETS:
                    if target <= buy_price + 0.05:
                        continue

                    total_pnl = 0.0
                    wins = stops = 0

                    for hours in days:
                        pnl = None
                        for sell_h in range(buy_hour + 1, MAX_SELL_H + 1):
                            if sell_h not in hours:
                                continue
                            rh_sell = running_high_at(hours, sell_h)
                            if bracket_floor(rh_sell) != bracket:
                                pnl = STOP_LOSS - buy_price
                                stops += 1
                                break
                            p = cond_probs.get(sell_h)
                            if p is not None and p >= target:
                                pnl = target - buy_price
                                wins += 1
                                break
                        if pnl is None:
                            won = bracket_floor(max(hours.values())) == bracket
                            pnl = (1.0 if won else 0.0) - buy_price
                            (wins if won else stops).__class__  # dummy
                            if won:
                                wins += 1
                            else:
                                stops += 1
                        total_pnl += pnl

                    n = len(days)
                    best_results.append({
                        "flat_req":    flat_hours_required,
                        "buy_hour":    buy_hour,
                        "target_c":    int(target * 100),
                        "n":           n,
                        "buy_price_c": round(buy_price * 100, 1),
                        "avg_pnl_c":   round(total_pnl / n * 100, 2),
                        "win_pct":     round(wins / n * 100, 1),
                        "stop_pct":    round(stops / n * 100, 1),
                    })

    if not best_results:
        print(f"\n{name}: no qualifying combos")
        return

    best_results.sort(key=lambda x: x["avg_pnl_c"], reverse=True)
    top = best_results[:8]

    print(f"\n{name}")
    print(f"  {'Flat':>5}  {'Buy':>5}  {'Tgt':>5}  {'N':>5}  {'Buy¢':>6}  {'PnL':>8}  {'Win%':>6}  {'SL%':>5}")
    for r in top:
        marker = " ◄" if r["avg_pnl_c"] >= 5.0 else ("  *" if r["avg_pnl_c"] >= 2.0 else "")
        print(f"  {r['flat_req']:>3}hr  {r['buy_hour']:02d}:00  {r['target_c']:>3}¢  {r['n']:>5}"
              f"  {r['buy_price_c']:>5.1f}¢  {r['avg_pnl_c']:>+7.2f}¢  {r['win_pct']:>5.1f}%  {r['stop_pct']:>4.1f}%{marker}")


async def main():
    print("Condition 4 backtest v3 — plateau-entry filter")
    print("Summer (May–Aug) 2021–2025")
    print("Entry only when running_high flat for N hours (no new peak)")
    print("=" * 72)
    async with aiohttp.ClientSession() as s:
        for name, lat, lon, tz in CITIES:
            await backtest_city(s, name, lat, lon, tz)
            await asyncio.sleep(1)


asyncio.run(main())
