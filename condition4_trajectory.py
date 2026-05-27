"""
Condition 4 trajectory analysis.

For each city in summer months, compute at each hour:
  - P(final high in same bracket as running_high_at_H | running_high_at_H defines bracket)
  - This is the FAIR MARKET PRICE at hour H

Identifies:
  1. The "steepness window" — hours where P rises fastest (e.g., 3pm→6pm: 30%→90%)
  2. The "price gap" — max profit possible if you buy at H and sell at H+N
  3. Best cities for Condition 4 (steepest curve, largest gap, most consistent)

The real edge: market prices lag 30-60 min after each METAR update.
Buying just after a new running_high observation, before market updates = buy below fair.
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
HOURS  = list(range(10, 21))  # 10am to 8pm


def bracket_floor(temp_f: float) -> int:
    t = round(temp_f)
    return t if t % 2 == 0 else t - 1


async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()


async def analyze_city(session, name, lat, lon, tz):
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
    n_days = len(all_days)

    # For each hour, compute P(final_bracket == running_bracket_at_H)
    # i.e., the fair market price at hour H
    hour_prob: dict[int, float] = {}
    for h in HOURS:
        matches = 0
        total = 0
        for hours in all_days:
            if h not in hours:
                continue
            rh = max(v for hh, v in hours.items() if hh <= h)
            final = max(hours.values())
            if bracket_floor(rh) == bracket_floor(final):
                matches += 1
            total += 1
        if total > 0:
            hour_prob[h] = matches / total

    # Find best "buy window": largest P gain per hour pair
    gaps = []
    for buy_h in HOURS:
        for sell_h in HOURS:
            if sell_h <= buy_h + 1:
                continue
            p_buy = hour_prob.get(buy_h, 0)
            p_sell = hour_prob.get(sell_h, 0)
            if p_buy < 0.25 or p_buy > 0.75:
                continue  # too cheap/expensive to be interesting
            gap = p_sell - p_buy
            if gap > 0:
                gaps.append((gap, buy_h, sell_h, p_buy, p_sell))

    gaps.sort(reverse=True)

    # Steepest 1-hour rises
    rises = []
    hs = sorted(hour_prob.keys())
    for i in range(len(hs) - 1):
        h1, h2 = hs[i], hs[i + 1]
        if h2 != h1 + 1:
            continue
        rise = hour_prob[h2] - hour_prob[h1]
        rises.append((rise, h1, h2, hour_prob[h1], hour_prob[h2]))
    rises.sort(reverse=True)

    # Output
    print(f"\n{name}  ({n_days} summer days)")
    print(f"  Hour probability curve:")
    row = "  "
    for h in HOURS:
        p = hour_prob.get(h)
        if p is not None:
            row += f"  {h:02d}:{p*100:4.0f}%"
    print(row)

    if rises:
        print(f"  Steepest 1-hour rises:")
        for rise, h1, h2, p1, p2 in rises[:3]:
            print(f"    {h1:02d}→{h2:02d}: {p1*100:.0f}%→{p2*100:.0f}%  (+{rise*100:.0f}pp)")

    if gaps:
        print(f"  Best buy/sell windows (buy 25-75¢ range):")
        for gap, buy_h, sell_h, p_buy, p_sell in gaps[:3]:
            naive_pnl_cents = (p_sell - p_buy) * 100
            print(f"    Buy {buy_h:02d}:00 @ {p_buy*100:.0f}¢  →  Sell {sell_h:02d}:00 @ {p_sell*100:.0f}¢  "
                  f"= +{naive_pnl_cents:.0f}¢ naive (no stop-loss)")


async def main():
    print("Condition 4 trajectory — fair-price curve per city")
    print("Summer (May–Aug) 2021–2025")
    print("P(H) = P(final bracket == running_high bracket at hour H)")
    print("=" * 70)
    async with aiohttp.ClientSession() as s:
        for name, lat, lon, tz in CITIES:
            await analyze_city(s, name, lat, lon, tz)
            await asyncio.sleep(1)


asyncio.run(main())
