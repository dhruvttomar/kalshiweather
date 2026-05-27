"""
Condition 4 backtest: buy a bracket contract early, sell it later same day.

Logic:
  At buy_hour, observe the running daily high. Find which 2F bracket it sits in.
  The contract price at any hour H = P(final high stays in that bracket | observed
  high so far at hour H). We estimate this from 5 years of historical hourly data.

  Simulate: buy at buy_hour for price P_buy, sell at sell_hour for price P_sell.
  Expected profit per trade = P_sell - P_buy (on a $1 face contract).
  We only enter if P_buy < entry_max (market hasn't already priced it in).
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

START = date(2021, 1, 1)
END   = date(2025, 12, 31)

BUY_HOUR  = 14   # buy at 2pm local
SELL_HOUR = 17   # sell at 5pm local
MONTHS    = (5, 6, 7, 8)  # summer only

async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()

def bracket_floor(temp_f: float) -> int:
    """Return the lower bound of the 2F bracket containing round(temp_f)."""
    t = round(temp_f)
    return t if t % 2 == 0 else t - 1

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

    # Group hourly readings by date, summer months only
    daily = defaultdict(dict)  # date -> {hour: temp}
    for t, v in zip(times, temps):
        if v is None:
            continue
        month = int(t[5:7])
        if month not in MONTHS:
            continue
        daily[t[:10]][int(t[11:13])] = v

    if not daily:
        return

    results = []

    for dt, hours in daily.items():
        if BUY_HOUR not in hours or SELL_HOUR not in hours:
            continue

        # Running high at buy hour and sell hour
        buy_high  = max(v for h, v in hours.items() if h <= BUY_HOUR)
        sell_high = max(v for h, v in hours.items() if h <= SELL_HOUR)
        final_high = max(hours.values())

        buy_bracket  = bracket_floor(buy_high)
        final_bracket = bracket_floor(final_high)

        # Skip if buy bracket is already at the boundary (near a rounding edge)
        frac = buy_high - round(buy_high)  # decimal portion
        if abs(frac) > 0.4:  # within 0.1F of rounding boundary
            continue

        # P_buy  = fraction of days where final high stays in same bracket as buy_high
        # P_sell = fraction of days where final high stays in same bracket as sell_high
        # We calculate these across all days then report averages

        stayed_to_sell  = (bracket_floor(sell_high) == buy_bracket)
        stayed_to_final = (final_bracket == buy_bracket)

        results.append({
            "buy_bracket":    buy_bracket,
            "buy_high":       buy_high,
            "sell_high":      sell_high,
            "final_high":     final_high,
            "stayed_to_sell": stayed_to_sell,
            "stayed_final":   stayed_to_final,
        })

    if not results:
        return

    n = len(results)
    p_sell  = sum(r["stayed_to_sell"]  for r in results) / n
    p_final = sum(r["stayed_final"]    for r in results) / n

    # Theoretical market prices (what the contract should trade at)
    # P_buy_price  ≈ P(final in bracket | observed at buy_hour)  = p_final
    # P_sell_price ≈ P(final in bracket | observed at sell_hour) = p_sell weighted by sell_high

    # But more precisely: at sell_hour the price reflects remaining uncertainty
    # Estimate sell price from sub-sample: days where we were still in bracket at sell_hour
    still_in = [r for r in results if r["stayed_to_sell"]]
    p_sell_given_still_in = sum(r["stayed_final"] for r in still_in) / len(still_in) if still_in else 0

    # Expected P&L per $1 contract:
    # With probability p_sell we're still in bracket at sell_hour, sell at p_sell_given_still_in
    # With probability (1-p_sell) bracket already broken at sell_hour, sell at ~0.02 (near zero)
    expected_sell_price = p_sell * p_sell_given_still_in + (1 - p_sell) * 0.02
    expected_profit = expected_sell_price - p_final  # sell - buy price

    # Win rate: days we bought and sold profitably (sell > buy price, i.e. still in bracket)
    win_rate = p_sell  # proxy: still in bracket at sell = selling higher than buy

    print(f"\n{name} ({n} summer days, buy@{BUY_HOUR}:00 sell@{SELL_HOUR}:00):")
    print(f"  P(in bracket at buy)    = {p_final*100:.1f}%  → theoretical buy price")
    print(f"  P(still in at sell)     = {p_sell*100:.1f}%  → still winning at sell time")
    print(f"  P(win | still in)       = {p_sell_given_still_in*100:.1f}%  → sell price if still in")
    print(f"  Expected sell price     = {expected_sell_price*100:.1f}¢")
    print(f"  Expected buy price      = {p_final*100:.1f}¢")
    print(f"  Expected profit/trade   = {expected_profit*100:+.1f}¢")
    print(f"  Trades that stay in     = {p_sell*100:.1f}% (sell at high price)")
    print(f"  Trades that break out   = {(1-p_sell)*100:.1f}% (sell near zero)")

async def main():
    print(f"Condition 4 backtest — summer months (May-Aug) 2021-2025")
    print(f"Buy at {BUY_HOUR}:00 local, sell at {SELL_HOUR}:00 local")
    print("=" * 60)
    async with aiohttp.ClientSession() as s:
        for name, lat, lon, tz in CITIES:
            await backtest_city(s, name, lat, lon, tz)

asyncio.run(main())
