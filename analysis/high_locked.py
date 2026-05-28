"""
1c. high_locked.py
For each historical day, scans hour by hour and records (running_high_so_far,
hours_since_running_high_set, temp_below_high_by_F) and whether a NEW running
high prints later that day.

This produces the empirical survival-probability table:
  P(no further new high | local_hour, hours_since_high, temp_below_high_bin)

Input: data/*.csv (columns: year, month, day, hour, temp_f, date)
Output:
  analysis/output/high_locked.csv   — binned survival table
  analysis/output/high_locked.md    — markdown summary
"""
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).parent.parent / "data"
OUT_DIR  = Path(__file__).parent / "output"

CITY_FILES = sorted(DATA_DIR.glob("*.csv"))

# Bin edges for discretizing the continuous signals
HOURS_SINCE_BINS = [0, 1, 2, 3, 4, 99]          # hours since the running high was set
TEMP_BELOW_BINS  = [0, 0.5, 1.0, 2.0, 3.0, 99]  # °F below the running high


def compute_survival(df: pd.DataFrame, summer_only: bool = True) -> pd.DataFrame:
    """
    Returns a DataFrame with columns:
      local_hour, hours_since_high_bin, temp_below_bin,
      n_obs, n_locked, p_locked
    where p_locked = P(no new running high from this hour onward).
    """
    if "month" not in df.columns:
        df = df.copy()
        df["month"] = pd.to_datetime(df["date"]).dt.month
    if summer_only:
        df = df[df["month"].isin([5, 6, 7, 8])].copy()
    if df.empty:
        return pd.DataFrame()

    records = []
    for date, day_df in df.groupby("date"):
        day_df = day_df.sort_values("hour").reset_index(drop=True)
        hours = day_df["hour"].values
        temps = day_df["temp_f"].values

        if len(hours) < 4:
            continue

        # Find the true daily max (known in hindsight)
        true_max = temps.max()
        true_max_hour = hours[temps.argmax()]

        # Scan from hour 10 onwards
        for i, h in enumerate(hours):
            if h < 10:
                continue
            running_max = temps[:i+1].max()
            running_max_idx = temps[:i+1].argmax()
            running_max_hour = hours[running_max_idx]

            hours_since = h - running_max_hour
            temp_below = running_max - temps[i]

            # Was this the final high? (no new high after hour h)
            locked = (running_max >= true_max)  # running max = true daily max

            records.append({
                "local_hour": h,
                "hours_since_high": hours_since,
                "temp_below_f": round(temp_below, 2),
                "locked": locked,
            })

    raw = pd.DataFrame(records)
    if raw.empty:
        return pd.DataFrame()

    raw["hours_since_bin"] = pd.cut(
        raw["hours_since_high"],
        bins=HOURS_SINCE_BINS,
        right=False,
        labels=[f"{HOURS_SINCE_BINS[i]}–{HOURS_SINCE_BINS[i+1]-1}h"
                for i in range(len(HOURS_SINCE_BINS)-1)],
    )
    raw["temp_below_bin"] = pd.cut(
        raw["temp_below_f"],
        bins=TEMP_BELOW_BINS,
        right=False,
        labels=[f"{TEMP_BELOW_BINS[i]}–{TEMP_BELOW_BINS[i+1]}°F"
                for i in range(len(TEMP_BELOW_BINS)-1)],
    )

    grp = raw.groupby(["local_hour", "hours_since_bin", "temp_below_bin"], observed=True)
    result = grp["locked"].agg(n_obs="count", n_locked="sum").reset_index()
    result["p_locked"] = (result["n_locked"] / result["n_obs"]).round(3)
    return result


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    all_records = []
    md_lines = [
        "# High-Locked Survival Analysis (Summer May–Aug, all cities)",
        "",
        "P(no further new daily high | local_hour, hours_since_high, temp_below_high)",
        "",
        "## Key findings",
        "",
    ]

    all_raw = []
    for fp in CITY_FILES:
        df = pd.read_csv(fp)
        city = fp.stem.replace("_", " ")
        surv = compute_survival(df, summer_only=True)
        if surv.empty:
            continue
        surv.insert(0, "city", city)
        all_records.append(surv)

        # Accumulate raw records for aggregate table
        df2 = df.copy()
        if "month" not in df2.columns:
            df2["month"] = pd.to_datetime(df2["date"]).dt.month
        all_raw.append(df2[df2["month"].isin([5,6,7,8])].copy())

    # Aggregate across all cities
    all_df = pd.concat(all_raw, ignore_index=True)
    aggregate = compute_survival(all_df, summer_only=False)  # already filtered
    aggregate.insert(0, "city", "ALL")
    all_records.insert(0, aggregate)

    result = pd.concat(all_records, ignore_index=True)
    result.to_csv(OUT_DIR / "high_locked.csv", index=False)

    # Markdown summary — aggregate table, pivoted by hours_since_bin
    md_lines.append("### Aggregate P(locked) by local_hour × hours_since_high (temp_below any)")
    md_lines.append("")
    agg_pivot = aggregate[aggregate["temp_below_bin"].notna()].groupby(
        ["local_hour", "hours_since_bin"], observed=True
    ).apply(
        lambda g: round(g["n_locked"].sum() / g["n_obs"].sum(), 3) if g["n_obs"].sum() > 0 else None,
        include_groups=False,
    ).unstack("hours_since_bin")

    md_lines.append("| Hour | " + " | ".join(str(c) for c in agg_pivot.columns) + " |")
    md_lines.append("|------|" + "|".join(["-------"] * len(agg_pivot.columns)) + "|")
    for h, row in agg_pivot.iterrows():
        vals = " | ".join(f"{v:.3f}" if pd.notna(v) else "  —  " for v in row)
        md_lines.append(f"| {h:>4} | {vals} |")

    md_lines.extend([
        "",
        "### Aggregate P(locked) by temp_below_high_bin (all hours ≥14, hours_since ≥2)",
        "",
    ])
    deep = aggregate[
        (aggregate["local_hour"] >= 14) &
        (aggregate["hours_since_bin"].astype(str).str.startswith(("2", "3", "4")))
    ].groupby("temp_below_bin", observed=True).apply(
        lambda g: round(g["n_locked"].sum() / g["n_obs"].sum(), 3) if g["n_obs"].sum() > 0 else None,
        include_groups=False,
    )
    md_lines.append("| temp_below_bin | P(locked) | n_obs |")
    md_lines.append("|----------------|-----------|-------|")
    for bin_label, p in deep.items():
        n = aggregate[
            (aggregate["local_hour"] >= 14) &
            (aggregate["hours_since_bin"].astype(str).str.startswith(("2", "3", "4"))) &
            (aggregate["temp_below_bin"] == bin_label)
        ]["n_obs"].sum()
        md_lines.append(f"| {bin_label} | {p if p is not None else '—'} | {n} |")

    md = "\n".join(md_lines)
    (OUT_DIR / "high_locked.md").write_text(md)
    print(md)
    print(f"\nSaved high_locked.csv and high_locked.md to {OUT_DIR}")


if __name__ == "__main__":
    main()
