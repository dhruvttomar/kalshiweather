"""
Analyze when the daily high/low temperature occurs across major US cities.
Uses NASA POWER hourly API (free, no key needed, data back to 2001).
Outputs a summary table + CSV + heatmap PNG.

Note: NASA POWER returns data in Local Solar Time (LST), which is tied to
solar position rather than civil timezone. For understanding heating patterns
driven by solar radiation, LST is the ideal reference frame.
"""

import os
import time
from pathlib import Path

import requests
import pandas as pd
from tabulate import tabulate

try:
    import matplotlib.pyplot as plt
    import seaborn as sns
    HAS_CHARTS = True
except ImportError:
    HAS_CHARTS = False

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CITIES = {
    "Austin":        (30.27, -97.74),
    "San Francisco": (37.77, -122.42),
    "San Antonio":   (29.42, -98.49),
    "Dallas":        (32.78, -96.80),
    "Seattle":       (47.61, -122.33),
    "Phoenix":       (33.45, -112.07),
    "Los Angeles":   (34.05, -118.24),
    "Las Vegas":     (36.17, -115.14),
    "Atlanta":       (33.75, -84.39),
    "NYC":           (40.71, -74.01),
    "Miami":         (25.77, -80.19),
    "Chicago":       (41.88, -87.63),
    "Houston":       (29.76, -95.37),
    "Boston":        (42.36, -71.06),
    "New Orleans":   (29.95, -90.07),
    "Denver":        (39.74, -104.98),
    "Philadelphia":  (39.95, -75.17),
    "Minneapolis":   (44.98, -93.27),
}

START_DATE = "20210101"
END_DATE   = "20251231"

DATA_DIR    = Path("data")
RESULTS_DIR = Path("results")

SEASON_MAP = {12: "DJF", 1: "DJF", 2: "DJF",
              3: "MAM", 4: "MAM", 5: "MAM",
              6: "JJA", 7: "JJA", 8: "JJA",
              9: "SON", 10: "SON", 11: "SON"}

NASA_URL = "https://power.larc.nasa.gov/api/temporal/hourly/point"

# ---------------------------------------------------------------------------
# Data fetch & cache
# ---------------------------------------------------------------------------

def fetch_city(city: str, lat: float, lon: float) -> pd.DataFrame:
    cache = DATA_DIR / f"{city.replace(' ', '_')}.csv"
    if cache.exists():
        print(f"  [cache] {city}")
        return pd.read_csv(cache)

    print(f"  [fetch] {city} ...", end="", flush=True)
    params = {
        "parameters":    "T2M",
        "community":     "RE",
        "longitude":     lon,
        "latitude":      lat,
        "start":         START_DATE,
        "end":           END_DATE,
        "format":        "JSON",
        "time-standard": "LST",
    }
    r = requests.get(NASA_URL, params=params, timeout=120)
    r.raise_for_status()
    raw = r.json()["properties"]["parameter"]["T2M"]

    # raw keys are 'YYYYMMDDHH' strings
    records = []
    for key, temp_c in raw.items():
        year  = int(key[0:4])
        month = int(key[4:6])
        day   = int(key[6:8])
        hour  = int(key[8:10])
        temp_f = temp_c * 9 / 5 + 32 if temp_c != -999 else None
        records.append((year, month, day, hour, temp_f))

    df = pd.DataFrame(records, columns=["year", "month", "day", "hour", "temp_f"])
    df["date"] = pd.to_datetime(df[["year", "month", "day"]])
    df.dropna(subset=["temp_f"], inplace=True)

    DATA_DIR.mkdir(exist_ok=True)
    df.to_csv(cache, index=False)
    print(f" {len(df)} rows saved.")
    time.sleep(1.0)
    return df


# ---------------------------------------------------------------------------
# Per-day peak extraction
# ---------------------------------------------------------------------------

def extract_daily_peaks(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    if "date" not in df.columns:
        df["date"] = pd.to_datetime(df[["year", "month", "day"]])
    df["season"] = df["month"].map(SEASON_MAP)

    idx_high = df.groupby("date")["temp_f"].idxmax()
    idx_low  = df.groupby("date")["temp_f"].idxmin()

    peaks = pd.DataFrame({
        "date":      df.loc[idx_high, "date"].values,
        "high_hour": df.loc[idx_high, "hour"].values,
        "high_temp": df.loc[idx_high, "temp_f"].values,
        "low_hour":  df.loc[idx_low,  "hour"].values,
        "low_temp":  df.loc[idx_low,  "temp_f"].values,
        "month":     df.loc[idx_high, "month"].values,
        "season":    df.loc[idx_high, "season"].values,
    })
    return peaks


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def pct_window(series: pd.Series, pct: float) -> str:
    """Return the tightest 'HH:00–HH:00' window covering `pct`% of observations."""
    counts = series.value_counts().sort_index()
    total  = len(series)
    target = pct * total

    best_start, best_end, best_size = 0, 23, 24
    for start in range(24):
        cumulative = 0
        for width in range(1, 25):
            hour = (start + width - 1) % 24
            cumulative += counts.get(hour, 0)
            if cumulative >= target:
                if width < best_size:
                    best_size  = width
                    best_start = start
                    best_end   = hour
                break

    return f"{best_start:02d}:00–{best_end:02d}:00"


def summarise(peaks: pd.DataFrame) -> dict:
    h = peaks["high_hour"]
    l = peaks["low_hour"]
    by_season = peaks.groupby("season")["high_hour"].median().round(1).to_dict()
    return {
        "days":             len(peaks),
        "median_high_hour": int(h.median()),
        "mode_high_hour":   int(h.mode()[0]),
        "80pct_window":     pct_window(h, 0.80),
        "median_low_hour":  int(l.median()),
        "season_DJF":       by_season.get("DJF", "–"),
        "season_MAM":       by_season.get("MAM", "–"),
        "season_JJA":       by_season.get("JJA", "–"),
        "season_SON":       by_season.get("SON", "–"),
    }


# ---------------------------------------------------------------------------
# Charts
# ---------------------------------------------------------------------------

def make_heatmap(hour_dists: dict) -> None:
    cities = list(hour_dists.keys())
    matrix = pd.DataFrame(
        {c: hour_dists[c].reindex(range(24), fill_value=0) for c in cities}
    ).T

    fig, ax = plt.subplots(figsize=(20, 9))
    sns.heatmap(
        matrix,
        ax=ax,
        cmap="YlOrRd",
        linewidths=0.3,
        linecolor="white",
        cbar_kws={"label": "% of days"},
    )
    ax.set_title(
        "Distribution of Daily High-Temperature Hour by City\n"
        f"(% of days, {START_DATE[:4]}–{END_DATE[:4]}, Local Solar Time)",
        fontsize=14,
    )
    ax.set_xlabel("Hour of day (Local Solar Time)")
    ax.set_ylabel("")
    ax.set_xticks(range(24))
    ax.set_xticklabels([f"{h:02d}:00" for h in range(24)], rotation=45, ha="right", fontsize=8)
    plt.tight_layout()
    out = RESULTS_DIR / "peak_hour_heatmap.png"
    fig.savefig(out, dpi=150)
    plt.close(fig)
    print(f"  Heatmap → {out}")


def make_season_chart(all_peaks: dict) -> None:
    seasons = ["DJF", "MAM", "JJA", "SON"]
    season_labels = {"DJF": "Winter", "MAM": "Spring", "JJA": "Summer", "SON": "Fall"}
    cities = list(all_peaks.keys())

    fig, axes = plt.subplots(1, 4, figsize=(24, 8), sharey=True)
    for ax, season in zip(axes, seasons):
        medians = []
        for city in cities:
            sub = all_peaks[city][all_peaks[city]["season"] == season]["high_hour"]
            medians.append(sub.median() if len(sub) else float("nan"))
        bars = ax.barh(cities, medians, color="steelblue", edgecolor="white")
        ax.set_title(season_labels[season], fontsize=12)
        ax.set_xlim(8, 22)
        ax.axvline(14, color="red", linestyle="--", linewidth=0.8, alpha=0.5, label="14:00")
        ax.set_xlabel("Median peak hour (LST)")
        for spine in ["top", "right"]:
            ax.spines[spine].set_visible(False)
        for bar, val in zip(bars, medians):
            if not pd.isna(val):
                ax.text(val + 0.1, bar.get_y() + bar.get_height() / 2,
                        f"{val:.0f}h", va="center", fontsize=7)

    fig.suptitle(
        f"Median Daily-High Hour by City & Season ({START_DATE[:4]}–{END_DATE[:4]})",
        fontsize=14, y=1.01,
    )
    plt.tight_layout()
    out = RESULTS_DIR / "peak_hour_by_season.png"
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"  Season chart → {out}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    RESULTS_DIR.mkdir(exist_ok=True)
    DATA_DIR.mkdir(exist_ok=True)

    start_yr = START_DATE[:4]
    end_yr   = END_DATE[:4]
    print(f"Fetching hourly data for {len(CITIES)} cities ({start_yr}–{end_yr}) via NASA POWER\n")

    all_peaks: dict  = {}
    hour_dists: dict = {}
    summary_rows     = []

    for city, (lat, lon) in CITIES.items():
        raw   = fetch_city(city, lat, lon)
        peaks = extract_daily_peaks(raw)
        stats = summarise(peaks)

        all_peaks[city]  = peaks
        dist = peaks["high_hour"].value_counts(normalize=True).mul(100).round(1)
        hour_dists[city] = dist

        summary_rows.append({"city": city, **stats})

    # --- Console table ---
    table_cols = ["city", "days", "median_high_hour", "mode_high_hour",
                  "80pct_window", "median_low_hour",
                  "season_DJF", "season_MAM", "season_JJA", "season_SON"]
    headers = ["City", "Days", "Median\nHigh Hr", "Mode\nHigh Hr",
               "80% Window", "Median\nLow Hr",
               "Winter\nHigh Hr", "Spring\nHigh Hr", "Summer\nHigh Hr", "Fall\nHigh Hr"]

    print("\n" + "=" * 110)
    print(tabulate(
        [[r[c] for c in table_cols] for r in summary_rows],
        headers=headers,
        tablefmt="rounded_outline",
        stralign="center",
        numalign="center",
    ))

    # --- CSV ---
    df_summary = pd.DataFrame(summary_rows)
    csv_path = RESULTS_DIR / "peak_hour_summary.csv"
    df_summary.to_csv(csv_path, index=False)
    print(f"\nSummary CSV → {csv_path}")

    all_daily = []
    for city, peaks in all_peaks.items():
        p = peaks.copy()
        p.insert(0, "city", city)
        all_daily.append(p)
    daily_path = RESULTS_DIR / "daily_peaks_all_cities.csv"
    pd.concat(all_daily).to_csv(daily_path, index=False)
    print(f"Full daily data → {daily_path}")

    # --- Charts ---
    if HAS_CHARTS:
        print("\nGenerating charts...")
        make_heatmap(hour_dists)
        make_season_chart(all_peaks)
    else:
        print("\n(matplotlib/seaborn not installed — skipping charts)")

    # --- Strategy notes ---
    print("\n" + "=" * 110)
    print("KALSHI STRATEGY NOTES  (hours in Local Solar Time ≈ civil time ± 30 min)")
    print("=" * 110)
    for row in sorted(summary_rows, key=lambda r: r["mode_high_hour"]):
        city   = row["city"]
        mode   = row["mode_high_hour"]
        median = row["median_high_hour"]
        window = row["80pct_window"]
        summer = row["season_JJA"]
        winter = row["season_DJF"]
        print(
            f"  {city:<16}  mode={mode:02d}:00  median={median:02d}:00"
            f"  80%-window={window}  summer={summer}h  winter={winter}h"
        )

    print("\nTip: Cities with a narrow 80%-window are the most predictable for late-day betting.")


if __name__ == "__main__":
    main()
