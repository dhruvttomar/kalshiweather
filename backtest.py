"""
Backtest the weather high-temperature bracket betting strategy.

For each city/day (2021-2025):
  1. Observe the running max temp at the configured bet hour
  2. Determine the 2-integer Kalshi bracket it falls into
  3. Check if the actual daily high settles in the same bracket
  4. Apply 0.6°F boundary buffer (skip near real rounding boundaries X.5)
  5. Calculate P&L assuming BET_COST_CENTS per contract, $1 payout on win

Bracket structure: Kalshi uses 2-integer-wide brackets [N, N+1].
The real rounding boundaries are at N-0.5 (lower) and N+1.5 (upper).
Since historical bracket alignment (even vs odd) varies per day, we run
with BOTH alignments and average — this matches the bot's real behavior
because it always reads the live market and uses the actual alignment.
"""

import os
import pandas as pd
import numpy as np
from tabulate import tabulate

BOUNDARY_BUFFER_F = 0.6
BET_COST_CENTS    = 35
BET_SIZE_USD      = 10.0
DATA_DIR          = "data"

CITIES = {
    "San Antonio": ("San_Antonio", 14),
    "Houston":     ("Houston",     14),
    "Las Vegas":   ("Las_Vegas",   14),
    "Atlanta":     ("Atlanta",     14),
    "Denver":      ("Denver",      14),
    "Phoenix":     ("Phoenix",     15),
    "Austin":      ("Austin",      15),
    "Seattle":     ("Seattle",     16),
    "Miami":       ("Miami",       16),
    "Boston":      ("Boston",      16),
    "Dallas":      ("Dallas",      16),
    "Minneapolis": ("Minneapolis", 16),
    "Chicago":     ("Chicago",     17),
    "NYC":         ("NYC",         17),
}


def bracket_floor(n: int, offset: int) -> int:
    return n - ((n - offset) % 2)


def classify_single(obs_f: float, act_f: float, offset: int, buffer: float) -> str:
    t_obs = round(obs_f)
    lo = bracket_floor(t_obs, offset)
    hi = lo + 1
    # Real bracket rounding boundaries: lo-0.5 (lower) and hi+0.5 (upper)
    if abs(obs_f - (lo - 0.5)) < buffer or abs(obs_f - (hi + 0.5)) < buffer:
        return "skip"
    t_act = round(act_f)
    if bracket_floor(t_act, offset) == lo:
        return "win"
    return "loss"


def backtest_city(name: str, csv_stem: str, bet_hour: int) -> dict:
    path = os.path.join(DATA_DIR, f"{csv_stem}.csv")
    df = pd.read_csv(path, parse_dates=["date"])

    # Accumulate fractional counts across both bracket alignments
    wins = losses = skips = bets = 0.0

    for date, day_df in df.groupby("date"):
        day_df = day_df.sort_values("hour")
        at_bet = day_df[day_df["hour"] <= bet_hour]["temp_f"]
        if at_bet.empty:
            continue
        obs_f = at_bet.max()
        act_f = day_df["temp_f"].max()

        # Average across both bracket alignments (0=even floor, 1=odd floor)
        for offset in [0, 1]:
            result = classify_single(obs_f, act_f, offset, BOUNDARY_BUFFER_F)
            if result == "win":
                wins   += 0.5
                bets   += 0.5
            elif result == "loss":
                losses += 0.5
                bets   += 0.5
            else:
                skips  += 0.5

    total = wins + losses + skips
    win_rate = wins / bets * 100 if bets > 0 else 0
    contracts = int(BET_SIZE_USD / (BET_COST_CENTS / 100))
    # fees now modeled via kalshi_weather_bot.fees (calc_fee_cents); this gross
    # P&L does not yet subtract per-contract trading fees.
    pnl = wins * contracts * 1.00 - bets * contracts * (BET_COST_CENTS / 100)

    return {
        "city":         name,
        "days":         int(total),
        "bets":         round(bets),
        "wins":         round(wins),
        "losses":       round(losses),
        "skips":        round(skips),
        "win_rate":     round(win_rate, 1),
        "pnl_usd":      round(pnl, 0),
    }


def main():
    rows = []
    for name, (stem, hour) in CITIES.items():
        r = backtest_city(name, stem, hour)
        rows.append(r)
        print(f"  {name:12s}  win={r['win_rate']:5.1f}%  bets={r['bets']:5.0f}  skips={r['skips']:5.0f}  P&L=${r['pnl_usd']:+,.0f}")

    df = pd.DataFrame(rows).sort_values("win_rate", ascending=False)

    print("\n" + "="*78)
    print("BACKTEST  |  2021–2025  |  35¢ cost · $1 payout · $10/city/day")
    print("="*78)
    print(tabulate(
        df[["city","days","bets","wins","losses","skips","win_rate","pnl_usd"]],
        headers=["City","Days","Bets","Wins","Losses","Skips","Win%","P&L ($)"],
        tablefmt="rounded_outline",
        showindex=False,
        floatfmt=".0f",
    ))

    total_pnl  = df["pnl_usd"].sum()
    total_bets = df["bets"].sum()
    total_wins = df["wins"].sum()
    overall_wr = total_wins / total_bets * 100 if total_bets > 0 else 0

    print(f"\nOverall win rate  : {overall_wr:.1f}%")
    print(f"Total P&L         : ${total_pnl:+,.0f}  over 5 years, {len(CITIES)} cities")
    print(f"Total bets placed : {total_bets:,.0f}  out of {df['days'].sum():,} city-days")
    print(f"Skip rate         : {(df['skips'].sum() / df['days'].sum() * 100):.1f}%")
    print(f"Avg P&L/day       : ${total_pnl / df['days'].max():+.2f}  per calendar day")

    df.to_csv("results/backtest_summary.csv", index=False)
    print("\nSaved → results/backtest_summary.csv")


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    main()
