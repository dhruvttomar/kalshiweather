"""
1b. peak_hours.py
For each city and month, computes the distribution of the hour the daily max
temperature was observed in METAR data.

Input: data/*.csv (columns: year, month, day, hour, temp_f, date)
Output:
  analysis/output/peak_hours.csv   — per-city per-month stats
  analysis/output/peak_hours.md    — markdown summary table
"""
from pathlib import Path
import pandas as pd
import numpy as np

DATA_DIR = Path(__file__).parent.parent / "data"
OUT_DIR  = Path(__file__).parent / "output"

CITIES = {
    "San_Antonio": "KSAT", "Houston": "KHOU", "Las_Vegas": "Las_Vegas",
    "Atlanta": "Atlanta", "Denver": "Denver", "Phoenix": "Phoenix",
    "Austin": "Austin", "Seattle": "Seattle", "Miami": "Miami",
    "Boston": "Boston", "Dallas": "Dallas", "Minneapolis": "Minneapolis",
    "Los_Angeles": "Los_Angeles", "San_Francisco": "San_Francisco",
    "New_Orleans": "New_Orleans", "Oklahoma_City": "Oklahoma_City",
    "Philadelphia": "Philadelphia", "Chicago": "Chicago",
    "NYC": "NYC", "Washington_DC": "Washington_DC",
}


def load_city(name: str) -> pd.DataFrame | None:
    path = DATA_DIR / f"{name}.csv"
    if not path.exists():
        return None
    df = pd.read_csv(path)
    return df


def peak_hour_stats(df: pd.DataFrame) -> pd.DataFrame:
    """Return one row per date with the hour the daily max was reached."""
    # Ensure month column exists (derive from date if needed)
    if "month" not in df.columns:
        df = df.copy()
        df["month"] = pd.to_datetime(df["date"]).dt.month
    idx = df.groupby("date")["temp_f"].idxmax()
    peaks = df.loc[idx, ["date", "month", "hour", "temp_f"]].copy()
    peaks.rename(columns={"hour": "peak_hour", "temp_f": "daily_max_f"}, inplace=True)
    return peaks


def summarize(peaks: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (month,), grp in peaks.groupby(["month"]):
        h = grp["peak_hour"]
        rows.append({
            "month": month,
            "n_days": len(grp),
            "median_peak_hour": h.median(),
            "p25_peak_hour": h.quantile(0.25),
            "p75_peak_hour": h.quantile(0.75),
            **{f"p_by_h{hr:02d}": round((h <= hr).mean(), 3) for hr in range(12, 22)},
        })
    return pd.DataFrame(rows)


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    all_city_rows = []
    summary_lines = ["# Peak Hour Analysis", "",
                     "P(daily high set by hour H) — summer months (May–Aug)",
                     "",
                     "| City | Median | p25 | p75 | ≤14h | ≤15h | ≤16h | ≤17h | ≤18h | ≤19h | ≤20h |",
                     "|------|--------|-----|-----|------|------|------|------|------|------|------|"]

    for city_name in CITIES:
        df = load_city(city_name)
        if df is None:
            print(f"  SKIP {city_name}: file not found")
            continue

        peaks = peak_hour_stats(df)
        # Summer months
        summer = peaks[peaks["month"].isin([5, 6, 7, 8])].copy()
        if summer.empty:
            continue

        h = summer["peak_hour"]
        stats = {
            "city": city_name.replace("_", " "),
            "median": h.median(),
            "p25": h.quantile(0.25),
            "p75": h.quantile(0.75),
        }
        for hr in range(12, 22):
            stats[f"p_le_{hr:02d}h"] = round((h <= hr).mean(), 3)

        all_city_rows.append(stats)
        summary_lines.append(
            f"| {stats['city']:<20} | {stats['median']:>6.1f} | {stats['p25']:>3.1f} | {stats['p75']:>3.1f} "
            f"| {stats['p_le_14h']:>4.2f} | {stats['p_le_15h']:>4.2f} | {stats['p_le_16h']:>4.2f} "
            f"| {stats['p_le_17h']:>4.2f} | {stats['p_le_18h']:>4.2f} | {stats['p_le_19h']:>4.2f} "
            f"| {stats['p_le_20h']:>4.2f} |"
        )

        # (per-month detail not needed for output CSV)

    result_df = pd.DataFrame(all_city_rows)
    result_df.to_csv(OUT_DIR / "peak_hours.csv", index=False)

    md = "\n".join(summary_lines)
    (OUT_DIR / "peak_hours.md").write_text(md)
    print(md)
    print(f"\nSaved peak_hours.csv and peak_hours.md to {OUT_DIR}")


if __name__ == "__main__":
    main()
