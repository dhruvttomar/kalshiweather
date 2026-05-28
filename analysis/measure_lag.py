"""
1a. measure_lag.py
Measures how long after the running high enters a bracket (and starts cooling) it
takes for the YES ask to cross 80c, 90c, and 95c price thresholds.

Requires JSONL price_log files in PRICE_LOG_DIR (default: ../price_log/).
Set PRICE_LOG_DIR env var or pass --price-log-dir on the CLI.

Schema per line:
  ts, city, local_hour, local_minute, current_f, running_high_f, high_set_hour,
  ticker, strike_type, floor_strike, cap_strike, yes_ask_c, yes_bid_c, no_ask_c,
  running_high_in_bracket

Output:
  analysis/output/lag_per_city.csv
  analysis/output/lag_summary.txt (median / p25 / p75 lag by city and by T0 local-hour bucket)
"""
import argparse
import json
import os
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

PRICE_LOG_DIR = Path(os.environ.get("PRICE_LOG_DIR", "../price_log"))
OUT_DIR = Path(__file__).parent / "output"
THRESHOLDS = [80, 90, 95]


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--price-log-dir", type=Path, default=PRICE_LOG_DIR)
    return p.parse_args()


def load_price_log(log_dir: Path) -> pd.DataFrame:
    rows = []
    files = sorted(log_dir.glob("*.jsonl"))
    if not files:
        print(f"ERROR: no .jsonl files found in {log_dir}", file=sys.stderr)
        print("       Run the bot with price logging enabled to generate data.", file=sys.stderr)
        sys.exit(1)
    for f in files:
        with open(f) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
    df = pd.DataFrame(rows)
    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    df["date"] = df["ts"].dt.date
    return df


def analyze_lag(df: pd.DataFrame) -> pd.DataFrame:
    """
    For each (city, date, ticker), find:
      T0   = first ts where running_high_in_bracket AND current_f < running_high_f
      T_threshold = first ts after T0 where yes_ask_c >= threshold
    """
    records = []
    for (city, date, ticker), grp in df.groupby(["city", "date", "ticker"]):
        grp = grp.sort_values("ts")
        # Find T0: high is in bracket AND temp is cooling (current < running_high)
        cooling = grp[grp["running_high_in_bracket"] & (grp["current_f"] < grp["running_high_f"])]
        if cooling.empty:
            continue
        t0_row = cooling.iloc[0]
        t0 = t0_row["ts"]
        t0_hour = t0_row["local_hour"]
        after_t0 = grp[grp["ts"] >= t0].copy()
        if after_t0.empty:
            continue

        row = {
            "city": city,
            "date": str(date),
            "ticker": ticker,
            "t0_hour": t0_hour,
            "running_high_f": t0_row["running_high_f"],
            "yes_ask_at_t0": t0_row["yes_ask_c"],
            "spread_at_t0": (t0_row["yes_ask_c"] or 0) - (t0_row["yes_bid_c"] or 0),
        }
        for thr in THRESHOLDS:
            crossed = after_t0[after_t0["yes_ask_c"] >= thr]
            if crossed.empty:
                row[f"lag_to_{thr}c_min"] = None
            else:
                t_cross = crossed.iloc[0]["ts"]
                lag_min = (t_cross - t0).total_seconds() / 60
                row[f"lag_to_{thr}c_min"] = round(lag_min, 1)
        records.append(row)

    return pd.DataFrame(records)


def print_summary(lag_df: pd.DataFrame) -> str:
    lines = ["=" * 72, "LAG ANALYSIS SUMMARY", "=" * 72, ""]
    for thr in THRESHOLDS:
        col = f"lag_to_{thr}c_min"
        valid = lag_df[col].dropna()
        if valid.empty:
            lines.append(f"Threshold {thr}¢: no data")
            continue
        lines.append(f"Time to YES ask >= {thr}¢ after cooling starts (minutes):")
        lines.append(f"  Global  median={valid.median():.0f}  p25={valid.quantile(.25):.0f}  p75={valid.quantile(.75):.0f}  n={len(valid)}")
        for city, cgrp in lag_df.groupby("city"):
            cv = cgrp[col].dropna()
            if cv.empty:
                continue
            lines.append(f"  {city:<20} median={cv.median():.0f}  p25={cv.quantile(.25):.0f}  p75={cv.quantile(.75):.0f}  n={len(cv)}")
        lines.append("")

    # By T0 local-hour bucket
    lines.append("Lag to 90¢ by T0 local hour bucket:")
    col = "lag_to_90c_min"
    for hour_bucket in range(12, 22):
        sub = lag_df[lag_df["t0_hour"] == hour_bucket][col].dropna()
        if sub.empty:
            continue
        lines.append(f"  hour {hour_bucket:02d}  median={sub.median():.0f}  p25={sub.quantile(.25):.0f}  p75={sub.quantile(.75):.0f}  n={len(sub)}")

    return "\n".join(lines)


def main():
    args = parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    print(f"Loading price log from {args.price_log_dir} ...")
    df = load_price_log(args.price_log_dir)
    print(f"  {len(df):,} rows across {df['date'].nunique()} dates, {df['city'].nunique()} cities")

    print("Computing lag ...")
    lag_df = analyze_lag(df)
    print(f"  {len(lag_df):,} (city, date, ticker) lag records")

    out_csv = OUT_DIR / "lag_per_city.csv"
    lag_df.to_csv(out_csv, index=False)
    print(f"  Saved {out_csv}")

    summary = print_summary(lag_df)
    print(summary)
    out_txt = OUT_DIR / "lag_summary.txt"
    out_txt.write_text(summary)
    print(f"  Saved {out_txt}")


if __name__ == "__main__":
    main()
