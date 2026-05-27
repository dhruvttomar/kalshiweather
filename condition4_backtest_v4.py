"""
Condition 4 backtest v4 — information-advantage model.

Mechanism:
  METAR observations publish every hour. Kalshi market prices lag by roughly
  30-60 min after each new reading. We check every 15 min; in practice our
  earliest actionable read on a new METAR is ~5 min after the hour.

  In this backtest (hourly data), we model the lag as:
    market_price_at_H  = fair_price_at_(H - LAG_HOURS)

  Where fair_price_at_H = P(final bracket == running_high bracket | hour H)
  estimated cross-sectionally from 5 years of historical summer data.

Entry rule:
  At hour H:
    - Compute our fair price estimate: fair_H
    - Compute market price (lagged):   mkt_H = fair_{H - lag}
    - If mkt_H is in the tradeable range (MIN_BUY .. MAX_BUY) AND
      (fair_H - mkt_H) >= entry_gap  →  BUY at mkt_H

Exit:
  At hour H+1 (next observation):
    - If bracket still intact: SELL at fair_H (market has now caught up to our info)
    - If bracket broken (running_high > bracket_cap): SELL at STOP_LOSS (2¢)

  This models the 1-hour hold: buy before market updates, sell after it updates.

Sweeps:
  - lag_hours:   [1]   (we test 1-hour lag; could extend to 0.5 with sub-hourly data)
  - entry_gap:   [5, 8, 10, 12, 15]¢  minimum fair-mkt spread to enter
  - buy_hours:   10:00 – 18:00 local

Output:
  Per-city and aggregate stats.
  Key: avg PnL per trade, trades per summer, estimated annual profit per city.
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

LAG_HOURS   = 1           # market lags fair price by this many hours
STOP_LOSS   = 0.02        # sell at 2¢ when bracket broken
MIN_BUY     = 0.20        # don't buy below 20¢ (too uncertain)
MAX_BUY     = 0.75        # don't buy above 75¢ (too little upside)
ENTRY_GAPS  = [5, 8, 10, 12, 15]   # minimum edge in cents to enter
BET_USD     = 5.0         # dollars wagered per trade
BUY_HOURS   = list(range(10, 19))
YEARS_DATA  = 5


def bracket_floor(temp_f: float) -> int:
    t = round(temp_f)
    return t if t % 2 == 0 else t - 1


async def fetch(session, url, params):
    async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
        r.raise_for_status()
        return await r.json()


def running_high_at(hours: dict, h: int) -> float:
    return max(v for hh, v in hours.items() if hh <= h)


def build_fair_curve(all_days: list[dict]) -> dict[int, float]:
    """
    For each hour H, compute P(final_bracket == running_bracket_at_H)
    across all days. This is the fair market price at hour H.
    Returned as {hour: probability}.
    """
    curve = {}
    for h in range(6, 23):
        total = matches = 0
        for hours in all_days:
            if h not in hours:
                continue
            rh = running_high_at(hours, h)
            final = max(hours.values())
            if bracket_floor(rh) == bracket_floor(final):
                matches += 1
            total += 1
        if total >= 20:
            curve[h] = matches / total
    return curve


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

    # Build the cross-sectional fair price curve (all-bracket aggregate)
    fair_curve = build_fair_curve(all_days)

    city_results = {}

    for entry_gap_c in ENTRY_GAPS:
        entry_gap = entry_gap_c / 100.0

        total_pnl_cents  = 0.0
        n_trades         = 0
        n_wins           = 0
        n_stops          = 0
        n_held           = 0

        for hours in all_days:
            # Simulate each day — at most one entry per day (first qualifying signal)
            for buy_h in BUY_HOURS:
                if buy_h not in hours:
                    continue
                sell_h = buy_h + 1
                if sell_h not in hours:
                    continue

                lag_h = buy_h - LAG_HOURS
                fair_now = fair_curve.get(buy_h)
                fair_lag = fair_curve.get(lag_h)
                if fair_now is None or fair_lag is None:
                    continue

                # Market price = lagged fair
                mkt_price = fair_lag
                if not (MIN_BUY <= mkt_price <= MAX_BUY):
                    continue
                if (fair_now - mkt_price) < entry_gap:
                    continue

                # We enter — buy at mkt_price (lagged fair)
                buy_price   = mkt_price
                sell_fair   = fair_now  # market catches up to this by sell_h

                # Check if bracket broke during [buy_h, sell_h]
                rh_at_buy   = running_high_at(hours, buy_h)
                rh_at_sell  = running_high_at(hours, sell_h)
                bracket_buy = bracket_floor(rh_at_buy)

                if bracket_floor(rh_at_sell) != bracket_buy:
                    # Bracket broke — stop loss
                    contracts   = max(1, int(BET_USD / buy_price))
                    pnl_cents   = (STOP_LOSS - buy_price) * contracts * 100
                    n_stops    += 1
                else:
                    # Sell at the fair price the market now reflects
                    contracts   = max(1, int(BET_USD / buy_price))
                    pnl_cents   = (sell_fair - buy_price) * contracts * 100
                    n_wins     += 1

                total_pnl_cents += pnl_cents
                n_trades        += 1
                break  # one trade per day

        if n_trades == 0:
            continue

        trades_per_summer = n_trades / YEARS_DATA
        avg_pnl_c         = total_pnl_cents / n_trades
        annual_profit     = (total_pnl_cents / YEARS_DATA)  # already scaled by contracts

        city_results[entry_gap_c] = {
            "n_trades":            n_trades,
            "trades_per_summer":   round(trades_per_summer, 1),
            "avg_pnl_c":           round(avg_pnl_c, 2),
            "win_pct":             round(n_wins  / n_trades * 100, 1),
            "stop_pct":            round(n_stops / n_trades * 100, 1),
            "annual_profit_usd":   round(annual_profit / 100, 2),
        }

    return name, n_days, fair_curve, city_results


async def main():
    print("Condition 4 backtest v4 — information-advantage model")
    print(f"Summer (May–Aug) 2021–2025, {LAG_HOURS}-hour market lag assumption")
    print(f"Bet size: ${BET_USD} per trade")
    print(f"Entry gaps tested: {ENTRY_GAPS}¢")
    print("=" * 78)

    grand_totals = {g: {"pnl": 0.0, "trades": 0, "wins": 0, "stops": 0} for g in ENTRY_GAPS}

    async with aiohttp.ClientSession() as s:
        for city_args in CITIES:
            result = await backtest_city(s, *city_args)
            if result is None:
                continue
            name, n_days, fair_curve, city_results = result

            # Print fair curve summary
            curve_str = "  ".join(
                f"{h:02d}:{fair_curve[h]*100:.0f}%" for h in sorted(fair_curve)
                if 10 <= h <= 19
            )
            print(f"\n{name}  ({n_days} summer days)")
            print(f"  Fair curve: {curve_str}")
            print(f"  {'Gap':>5}  {'Trades/yr':>10}  {'AvgPnL':>8}  {'Win%':>6}  {'SL%':>5}  {'Est$/yr':>9}")

            for gap_c in ENTRY_GAPS:
                r = city_results.get(gap_c)
                if r is None:
                    print(f"  {gap_c:>3}¢    — no qualifying days —")
                    continue

                star = " ◄" if r["annual_profit_usd"] >= 20 else ""
                print(f"  {gap_c:>3}¢   {r['trades_per_summer']:>9.1f}  "
                      f"{r['avg_pnl_c']:>+7.2f}¢  {r['win_pct']:>5.1f}%  "
                      f"{r['stop_pct']:>4.1f}%  ${r['annual_profit_usd']:>8.2f}{star}")

                grand_totals[gap_c]["pnl"]    += r["annual_profit_usd"]
                grand_totals[gap_c]["trades"] += r["trades_per_summer"]

            await asyncio.sleep(1)

    print("\n" + "=" * 78)
    print("AGGREGATE ACROSS ALL 20 CITIES (per summer)")
    print(f"  {'Gap':>5}  {'Trades/yr':>10}  {'Total$/yr':>11}")
    for gap_c in ENTRY_GAPS:
        g = grand_totals[gap_c]
        print(f"  {gap_c:>3}¢   {g['trades']:>9.1f}  ${g['pnl']:>10.2f}")


asyncio.run(main())
