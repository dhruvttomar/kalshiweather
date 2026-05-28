"""
Condition 4 backtest v5 — correct information-advantage model.

The v4 model was broken: it used an aggregate fair curve (averaging all brackets),
so the entry_gap filter never actually filtered because the aggregate curve always
jumped by ≥15¢ at SOME hour every day.

Correct model:
  Market prices are BRACKET-SPECIFIC. For a given day:
    - The bracket in play is determined by the running_high_at_buy_hour
    - Market price for that bracket = P(final in bracket | running_high at H-1 in bracket)
      (market is 1 hour behind — uses yesterday's latest observation)
    - Our price = P(final in bracket | running_high at H in bracket)
    - Edge arises ONLY when rh at H > rh at H-1 (temperature made a new high at H,
      so running_high_at_H gives us genuinely new information)

Entry rule:
  - Temperature must have made a new hourly high at H (rh_H > rh_{H-1})
  - bracket_floor(rh_H) must be in range (not already settled near 100%)
  - market_price[bracket, H-1] must be in tradeable range [MIN_BUY .. MAX_BUY]
  - (fair_price[bracket, H] - market_price[bracket, H-1]) >= entry_gap

Exit (next hour H+1):
  - Bracket breaks (rh_{H+1} > bracket_cap) → stop-loss at 2¢
  - Bracket holds → sell at fair_price[bracket, H] (market has now seen H's observation)

For each (city, bracket, buy_hour): precompute
  bracket_prob[H][bracket] = P(final in bracket | running_high_at_H in bracket)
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

STOP_LOSS    = 0.02
MIN_BUY      = 0.25   # don't enter if mkt_price < 25¢
MAX_BUY      = 0.78   # don't enter if mkt_price > 78¢ (little upside left)
ENTRY_GAPS   = [5, 8, 10, 12, 15]   # cents
BET_USD      = 5.0
BUY_HOURS    = list(range(10, 19))
YEARS_DATA   = 5
MIN_SAMPLES  = 15     # min days per (bracket, hour) cell for reliable estimate


def bracket_floor(temp_f: float) -> int:
    t = round(temp_f)
    return t if t % 2 == 0 else t - 1


async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()


def running_high_at(hours: dict, h: int) -> float:
    return max(v for hh, v in hours.items() if hh <= h)


def build_bracket_curves(all_days: list[dict]) -> dict[tuple, float]:
    """
    Compute P(final in bracket B | running_high_at_H in bracket B) for all (H, B).
    Returns {(H, B): probability}.
    Requires at least MIN_SAMPLES days per cell.
    """
    cell_data: dict[tuple, list[bool]] = defaultdict(list)
    for hours in all_days:
        final = max(hours.values())
        final_b = bracket_floor(final)
        for h in range(8, 22):
            if h not in hours:
                continue
            rh = running_high_at(hours, h)
            b = bracket_floor(rh)
            cell_data[(h, b)].append(b == final_b)

    return {
        k: sum(v) / len(v)
        for k, v in cell_data.items()
        if len(v) >= MIN_SAMPLES
    }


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
        return None

    all_days = list(daily.values())
    n_days   = len(all_days)
    bc       = build_bracket_curves(all_days)

    # Simulate each city for each entry_gap threshold
    results = {}
    for gap_c in ENTRY_GAPS:
        entry_gap   = gap_c / 100.0
        total_pnl_c = 0.0
        n_trades = n_wins = n_stops = 0
        trades_by_hour = defaultdict(int)
        pnl_by_hour    = defaultdict(float)

        for hours in all_days:
            for buy_h in BUY_HOURS:
                if buy_h not in hours:
                    continue
                prev_h = buy_h - 1
                if prev_h not in hours:
                    continue
                next_h = buy_h + 1
                if next_h not in hours:
                    continue

                rh_buy  = running_high_at(hours, buy_h)
                rh_prev = running_high_at(hours, prev_h)

                # New high must have been made at buy_h (our information edge)
                if rh_buy <= rh_prev:
                    continue

                bracket = bracket_floor(rh_buy)

                # Our price: P(final in bracket | rh at buy_h in bracket)
                our_price = bc.get((buy_h, bracket))
                if our_price is None:
                    continue

                # Market price: lagging by 1hr, knows rh at prev_h
                # If rh_prev is in SAME bracket as rh_buy, use that bracket's H-1 prob
                # If rh_prev is in a DIFFERENT (lower) bracket, market hasn't priced
                # the new bracket at all — use previous bracket's H-1 prob as market's view
                prev_bracket = bracket_floor(rh_prev)
                mkt_price = bc.get((prev_h, prev_bracket))
                if mkt_price is None:
                    continue

                # Tradeable range and edge check
                if not (MIN_BUY <= mkt_price <= MAX_BUY):
                    continue
                if (our_price - mkt_price) < entry_gap:
                    continue

                # Execute trade
                rh_next = running_high_at(hours, next_h)
                contracts = max(1, int(BET_USD / mkt_price))

                if bracket_floor(rh_next) != bracket:
                    # Bracket broke between buy and sell — stop loss
                    pnl_c = (STOP_LOSS - mkt_price) * contracts * 100
                    n_stops += 1
                else:
                    # Sell at our_price (market has now caught up to buy_h's observation)
                    pnl_c = (our_price - mkt_price) * contracts * 100
                    n_wins += 1

                # fees now modeled via kalshi_weather_bot.fees (calc_fee_cents);
                # this gross P&L does not yet subtract per-contract trading fees.
                total_pnl_c += pnl_c
                n_trades    += 1
                trades_by_hour[buy_h] += 1
                pnl_by_hour[buy_h]    += pnl_c
                break  # one trade per day

        if n_trades == 0:
            results[gap_c] = None
            continue

        # Best single buy hour
        best_h = max(trades_by_hour, key=lambda h: pnl_by_hour[h]) if trades_by_hour else None

        results[gap_c] = {
            "n_trades":          n_trades,
            "trades_per_summer": round(n_trades / YEARS_DATA, 1),
            "avg_pnl_c":         round(total_pnl_c / n_trades, 2),
            "win_pct":           round(n_wins  / n_trades * 100, 1),
            "stop_pct":          round(n_stops / n_trades * 100, 1),
            "annual_profit_usd": round(total_pnl_c / YEARS_DATA / 100, 2),
            "best_hour":         best_h,
        }

    return name, n_days, results


async def main():
    print("Condition 4 backtest v5 — bracket-specific information-advantage model")
    print(f"Summer (May–Aug) 2021–2025 | 1-hour market lag | Bet ${BET_USD}/trade")
    print(f"Entry: new hourly high made + (fair_price - mkt_price) >= gap_threshold")
    print("=" * 80)

    grand = {g: {"pnl": 0.0, "trades": 0.0} for g in ENTRY_GAPS}

    city_rows = []
    async with aiohttp.ClientSession() as s:
        for city_args in CITIES:
            result = await backtest_city(s, *city_args)
            if result is None:
                continue
            name, n_days, results = result
            city_rows.append((name, n_days, results))
            await asyncio.sleep(1)

    # Print per-city
    for name, n_days, results in city_rows:
        print(f"\n{name}  ({n_days} summer days)")
        print(f"  {'Gap':>5}  {'Trades/yr':>10}  {'AvgPnL':>9}  {'Win%':>6}  {'SL%':>5}  {'$/yr':>9}  {'BestHr':>7}")
        for gap_c in ENTRY_GAPS:
            r = results.get(gap_c)
            if r is None:
                print(f"  {gap_c:>3}¢    — no qualifying days —")
                continue
            star = " ◄" if r["annual_profit_usd"] >= 15 else ("  *" if r["annual_profit_usd"] >= 8 else "")
            hr_str = f"{r['best_hour']:02d}:00" if r["best_hour"] else "—"
            print(f"  {gap_c:>3}¢   {r['trades_per_summer']:>9.1f}  {r['avg_pnl_c']:>+8.2f}¢"
                  f"  {r['win_pct']:>5.1f}%  {r['stop_pct']:>4.1f}%  ${r['annual_profit_usd']:>8.2f}{star}  {hr_str}")
            grand[gap_c]["pnl"]    += r["annual_profit_usd"]
            grand[gap_c]["trades"] += r["trades_per_summer"]

    print("\n" + "=" * 80)
    print("TOTAL — ALL 20 CITIES (per summer season)")
    print(f"  {'Gap':>5}  {'Trades/yr':>10}  {'Total$/yr':>11}")
    for gap_c in ENTRY_GAPS:
        g = grand[gap_c]
        print(f"  {gap_c:>3}¢   {g['trades']:>9.1f}  ${g['pnl']:>10.2f}")


asyncio.run(main())
