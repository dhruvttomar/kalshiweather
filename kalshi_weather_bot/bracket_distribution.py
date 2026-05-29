"""
Bracket probability distribution from empirical METAR-vs-CDR gap.

Given:
  - METAR observed daily integer max for a city (the "running high" once locked)
  - The empirical histogram of (METAR_int - CDR_int) for that city's station

Compute:
  - P(CDR_int = k) for every integer k in the plausible range
  - P(CDR_int in bracket [floor, cap]) for every Kalshi bracket on the ladder

Why empirical and not Gaussian: the gap distributions in metar_cdr_gap.csv have
heavy and asymmetric tails (San Antonio runs from -13 to +19 with mode at +2,
LA p95 = +17, Chicago p5 = -14). A N(mu, sigma) fit understates tail risk and
overstates symmetry. The histogram is what actually happened.

Usage:
    gap_table = load_gap_table("analysis/output/metar_cdr_gap.csv")
    dist = bracket_distribution(
        metar_int_max=99,
        city="Phoenix",
        gap_table=gap_table,
    )
    # dist is a list of (floor, cap, probability) tuples covering the ladder.
"""
from __future__ import annotations

import ast
import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class CityGap:
    city: str
    icao: str
    n_days: int
    mean: float
    std: float
    median: float
    p5: int
    p95: int
    # Histogram: gap_int -> count. Probabilities normalize on demand so callers
    # can subset (e.g. summer only) once we have a season-stratified file.
    histogram: dict[int, int]

    def total(self) -> int:
        return sum(self.histogram.values())

    def prob(self, gap_int: int) -> float:
        n = self.total()
        return self.histogram.get(gap_int, 0) / n if n else 0.0


def load_gap_table(csv_path: str | Path) -> dict[str, CityGap]:
    """Load the metar_cdr_gap.csv produced by analysis/metar_cdr_gap.py.

    The CSV's `dist_iem` column is a Python-literal dict of {gap_int: count}.
    Parsed with ast.literal_eval (NOT eval) for safety.
    """
    table: dict[str, CityGap] = {}
    with open(csv_path, "r") as f:
        for row in csv.DictReader(f):
            hist_raw = row["dist_iem"].strip()
            if not hist_raw:
                hist: dict[int, int] = {}
            else:
                hist = {int(k): int(v) for k, v in ast.literal_eval(hist_raw).items()}
            table[row["city"]] = CityGap(
                city=row["city"],
                icao=row["icao"],
                n_days=int(row["n_days_iem"]),
                mean=float(row["mean_gap_iem"]),
                std=float(row["std_gap_iem"]),
                median=float(row["median_gap_iem"]),
                p5=int(float(row["p5_gap_iem"])),
                p95=int(float(row["p95_gap_iem"])),
                histogram=hist,
            )
    return table


def bracket_probability(
    metar_int_max: int,
    bracket_floor: int,
    bracket_cap: int,
    gap: CityGap,
    smoothing: float = 0.5,
) -> float:
    """P(CDR_int in [bracket_floor, bracket_cap] inclusive) given METAR_int.

    CDR_int = METAR_int - gap_int. The bracket contains integers floor..cap
    inclusive (the standard Kalshi 2-wide bracket has cap = floor + 1).

    smoothing: optional Laplace-like additive count applied to every gap_int
        in [p5, p95]. Use this only if your histogram is sparse; the published
        5-year tables generally are not.
    """
    if not gap.histogram:
        return 0.0
    # gap_int range that puts CDR in bracket:
    #   floor <= metar - gap <= cap  ->  metar - cap <= gap <= metar - floor
    g_lo = metar_int_max - bracket_cap
    g_hi = metar_int_max - bracket_floor

    num = 0.0
    den = 0.0
    if smoothing > 0:
        # Apply smoothing across the city's observed gap range only.
        for g in range(gap.p5, gap.p95 + 1):
            c = gap.histogram.get(g, 0) + smoothing
            den += c
            if g_lo <= g <= g_hi:
                num += c
        # Tail mass beyond [p5, p95] still counts as observed.
        for g, c in gap.histogram.items():
            if g < gap.p5 or g > gap.p95:
                den += c
                if g_lo <= g <= g_hi:
                    num += c
    else:
        for g, c in gap.histogram.items():
            den += c
            if g_lo <= g <= g_hi:
                num += c

    return num / den if den else 0.0


def bracket_distribution(
    metar_int_max: int,
    city: str,
    gap_table: dict[str, CityGap],
    ladder: Iterable[tuple[int, int]],
    smoothing: float = 0.5,
) -> list[tuple[int, int, float]]:
    """Probability over a user-supplied ladder of brackets.

    `ladder` is an iterable of (floor, cap) integer pairs covering the
    listed Kalshi brackets for the day (typically 5-10 inclusive brackets
    plus a "less than" and "greater than" tail). Probabilities sum to 1.0
    only if the ladder partitions the support of P(CDR_int); for missing
    mass (no tail brackets supplied) the sum will be less than 1.

    Returns: [(floor, cap, prob)] in input order.
    """
    if city not in gap_table:
        raise KeyError(f"No gap data for city {city!r}; have {list(gap_table.keys())}")
    g = gap_table[city]
    return [
        (floor, cap, bracket_probability(metar_int_max, floor, cap, g, smoothing))
        for floor, cap in ladder
    ]


def tail_probabilities(
    metar_int_max: int,
    city: str,
    gap_table: dict[str, CityGap],
    lowest_floor: int,
    highest_cap: int,
    smoothing: float = 0.5,
) -> tuple[float, float]:
    """P(CDR_int < lowest_floor) and P(CDR_int > highest_cap) for tail markets."""
    g = gap_table[city]
    g_low_threshold = metar_int_max - lowest_floor + 1   # gap >= this => CDR < floor
    g_high_threshold = metar_int_max - highest_cap - 1   # gap <= this => CDR > cap
    p_low = 0.0
    p_high = 0.0
    den = 0.0
    for gv, c in g.histogram.items():
        den += c + smoothing if smoothing > 0 else c
        if gv >= g_low_threshold:
            p_low += c
        if gv <= g_high_threshold:
            p_high += c
    if not den:
        return 0.0, 0.0
    return p_low / den, p_high / den
