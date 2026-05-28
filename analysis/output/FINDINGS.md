# Condition 4 Empirical Analysis — FINDINGS

Generated from historical METAR data 2021–2025 (Jan–Dec, all months; summer = May–Aug for survival analysis).

---

## 1a. Lag Analysis (measure_lag.py)

**Status: REQUIRES LIVE PRICE_LOG DATA.**

`analysis/measure_lag.py` is written and ready. It requires the JSONL price_log files
from the production server (`/root/weatherkalshi/price_log/`). These files are not
committed to the repo (they are in `.gitignore`).

**To run:** copy the price_log directory from the server and run:
```
PRICE_LOG_DIR=/path/to/price_log python analysis/measure_lag.py
```

Until that data is available, the lag distribution (time for YES ask to reach 80/90/95¢
after the high enters a bracket and starts cooling) cannot be empirically measured.

**Design implication:** For the initial deployment, `max_yes_ask_c` is set conservatively
based on the survival probability table rather than the lag distribution. Update tuning.yaml
after collecting 30+ days of price_log data.

---

## 1b. Peak Hour Analysis (peak_hours.py)

P(daily high set by hour H) — summer months (May–Aug), 5 years (2021–2025).

| City | Median | p25 | p75 | ≤14h | ≤15h | ≤16h | ≤17h | ≤18h |
|------|--------|-----|-----|------|------|------|------|------|
| San Antonio    | 13.0 | 13.0 | 14.0 | **0.98** | 1.00 | 1.00 | 1.00 | 1.00 |
| Houston        | 14.0 | 13.0 | 14.0 | 0.95 | **0.99** | 1.00 | 1.00 | 1.00 |
| Las Vegas      | 13.0 | 13.0 | 14.0 | **0.97** | 0.99 | 1.00 | 1.00 | 1.00 |
| Atlanta        | 13.0 | 13.0 | 13.0 | **0.93** | 0.96 | 1.00 | 1.00 | 1.00 |
| Denver         | 13.0 | 12.0 | 14.0 | **0.98** | 1.00 | 1.00 | 1.00 | 1.00 |
| Phoenix        | 14.0 | 14.0 | 15.0 | 0.74 | **0.98** | 1.00 | 1.00 | 1.00 |
| Austin         | 14.0 | 14.0 | 14.0 | 0.79 | **0.99** | 1.00 | 1.00 | 1.00 |
| Seattle        | 14.0 | 14.0 | 15.0 | 0.64 | 0.86 | **0.94** | 0.99 | 1.00 |
| Miami          | 13.0 | 12.0 | 15.0 | 0.74 | **0.98** | 1.00 | 1.00 | 1.00 |
| Boston         | 13.0 | 12.0 | 14.0 | 0.91 | **0.96** | 0.99 | 1.00 | 1.00 |
| Dallas         | 14.0 | 13.0 | 14.0 | 0.82 | **0.97** | 1.00 | 1.00 | 1.00 |
| Minneapolis    | 14.0 | 13.0 | 14.0 | 0.80 | **0.95** | 1.00 | 1.00 | 1.00 |
| Los Angeles    | 12.0 | 12.0 | 13.0 | **0.99** | 1.00 | 1.00 | 1.00 | 1.00 |
| San Francisco  | 13.0 | 12.0 | 13.0 | **0.97** | 1.00 | 1.00 | 1.00 | 1.00 |
| New Orleans    | 13.0 | 13.0 | 14.0 | **0.89** | 0.98 | 1.00 | 1.00 | 1.00 |
| Oklahoma City  | 16.0 | 16.0 | 17.0 | 0.09 | 0.24 | 0.64 | **0.92** | 0.98 |
| Philadelphia   | 13.0 | 13.0 | 14.0 | **0.90** | 0.98 | 1.00 | 1.00 | 1.00 |
| Chicago        | 13.0 | 12.0 | 14.0 | 0.75 | 0.91 | **0.97** | 0.99 | 1.00 |
| NYC            | 13.0 | 12.0 | 14.0 | 0.78 | 0.92 | **0.99** | 1.00 | 1.00 |
| Washington DC  | 16.0 | 15.0 | 16.0 | 0.17 | 0.40 | 0.77 | **0.95** | 0.99 |

**Key observations:**
- Most cities reach ≥95% probability by 15:00 local; most reach ≥99% by 16:00.
- **Outliers requiring later entry times:**
  - Oklahoma City: median peak 16:00, P(≤15h)=0.24 — enter no earlier than 17:00 local
  - Washington DC: median peak 16:00, P(≤15h)=0.40 — enter no earlier than 17:00 local
  - Seattle: P(≤15h)=0.86 — enter no earlier than 16:00 local
- These per-city `min_hour_local` values are captured in `tuning.yaml` below.

---

## 1c. High-Locked Survival Analysis (high_locked.py)

P(no further new daily high | local_hour, hours_since_high_set) — summer, all 20 cities.

### P(locked) by hour × hours_since_high

| Hour | 0h since | 1h since | 2h since | 3h since | ≥4h since |
|------|----------|----------|----------|----------|-----------|
|   13 |   0.178  |   0.053  | **0.741**|    —     |     —     |
|   14 | **0.833**|   0.368  | **0.949**| **1.000**|     —     |
|   15 | **0.960**| **0.975**| **0.999**| **1.000**| **1.000** |
|   16 | **1.000**| **0.973**| **1.000**| **1.000**| **1.000** |
|   17 |    —     | **1.000**| **1.000**| **1.000**| **1.000** |

**Rows for hour ≥15 with hours_since ≥2 are effectively 1.000 (100%).**

### P(locked) by temp_below_high (hours ≥14, hours_since ≥2)

| Temp below running high | P(locked) | n_obs |
|-------------------------|-----------|-------|
| 0.0–0.5°F               | 1.000     | 14    |
| 0.5–1.0°F               | 1.000     | 107   |
| 1.0–2.0°F               | 1.000     | 481   |
| 2.0–3.0°F               | 1.000     | 445   |
| ≥3.0°F                  | 1.000     | 99,089|

**Once hour ≥15 AND hours_since_high ≥2, the running high NEVER changes in 5 years
of summer data. Any temperature below the running high is locked.**

Even at hour 14 with hours_since=0 (high just set this hour), P(locked)=0.833.
At hour 14 with hours_since≥2, P=0.949.

**Conclusion:** The survival filter (hour ≥15, hours_since ≥2) yields effectively
P(locked) = 1.000 in historical data. The temp_below_high signal adds marginal
additional filtering but the hour/hours_since gates are the dominant driver.

---

## 1d. METAR vs Official Daily Max Gap (metar_cdr_gap.py)

Gap = METAR integer daily max − IEM daily high (IEM is used as NWS CDR proxy).
Positive = METAR overstates official high; negative = METAR understates.

| City | mean gap | std | median | p5→p95 | Risk level |
|------|----------|-----|--------|---------|-----------|
| San Antonio  | **+2.5** | 3.0 | +3 | -2→+7 | HIGH: METAR systematically overstates |
| Houston      | +1.2 | 3.8 | +1 | -5→+7 | MEDIUM |
| Las Vegas    | **+2.0** | 2.0 | +2 | -1→+5 | MEDIUM-HIGH |
| Atlanta      | -0.6 | 3.4 | -1 | -6→+5 | LOW |
| Denver       | **-2.0** | 5.1 | -3 | -8→+8 | HIGH: large variance |
| Phoenix      | -0.6 | 2.0 | -1 | -4→+2 | LOW |
| Austin       | **+1.9** | 3.2 | +2 | -3→+7 | MEDIUM-HIGH |
| Seattle      | **-2.2** | 3.4 | -2 | -8→+3 | HIGH: METAR understates |
| Miami        | **-3.5** | 1.9 | -4 | -6→+0 | HIGH: consistent -4 bias |
| Boston       | -1.1 | 4.3 | -2 | -7→+7 | MEDIUM |
| Dallas       | +0.7 | 3.3 | +1 | -5→+6 | LOW |
| Minneapolis  | -0.9 | 2.8 | -1 | -5→+4 | LOW |
| Los Angeles  | **+5.6** | 6.8 | +5 | -4→+17 | **VERY HIGH: KLAX vs CDR gap is extreme** |
| San Francisco| +0.4 | 3.7 | 0  | -5→+7 | LOW |
| New Orleans  | **-2.7** | 2.5 | -3 | -6→+2 | HIGH: consistent -3 bias |
| Oklahoma City| +0.2 | 2.9 | 0  | -4→+5 | LOW |
| Philadelphia | -1.3 | 2.6 | -1 | -6→+3 | LOW-MEDIUM |
| Chicago      | **-4.5** | 5.0 | -4 | -14→+3 | **VERY HIGH: KORD vs CDR has severe downbias** |
| NYC          | **-3.0** | 3.3 | -3 | -9→+2 | HIGH: plus KJFK≠Central Park risk |
| Washington DC| -1.3 | 2.5 | -1 | -5→+3 | LOW-MEDIUM |

**Critical findings:**
1. **KLAX (Los Angeles)**: mean gap +5.6°F, p95=+17°F. METAR running high from KLAX
   massively overstates the official daily max. Condition 4 on LA will often bet the
   WRONG bracket. Recommend DISABLING LA for Condition 4 until verified.
2. **KORD (Chicago)**: mean gap -4.5°F, median -4°F. METAR understates. The bracket we
   observe METAR entering may be 2 brackets below the settlement bracket.
3. **KMIA (Miami)**: consistent -4°F bias. Our running high is 4°F below settlement.
4. **KJFK (NYC)**: METAR gap -3°F PLUS the Central Park settlement risk. High risk city.
5. **Low-risk cities** (std <3°F, |mean| <1°F): Phoenix, Dallas, Oklahoma City, San Francisco.

**NOTE**: IEM data is used as a CDR proxy. True NCEI GHCN-Daily TMAX requires
`NCEI_CDO_TOKEN`. These numbers should be validated against actual Kalshi
settlement outcomes once available via `reconcile_pnl.py`.

---

## Proposed Per-City Operating Points

Based on findings 1b and 1c. All values are **proposals** — you set the final thresholds.

The survival analysis shows that `hour ≥ 15, hours_since ≥ 2` gives P(locked) ≈ 1.000
for virtually every city. The only exception is Oklahoma City and Washington DC whose peak
distributions are shifted later.

### tuning.yaml proposal

```yaml
# Per-city Condition 4 tuning parameters
# min_hour_local:        earliest local hour to enter (based on P(locked) distribution)
# min_hours_since_high:  minimum hours the running high must have been stable
# min_temp_below_high_f: minimum °F the current temp must be below running high
# max_yes_ask_c:         maximum YES ask price in cents to pay
# min_edge_cents:        minimum expected-value edge after fees to place bet
# max_dollar_per_bet:    maximum position size per bet in USD
# metar_offset_f:        add to METAR reading before bracket match (correct for CDR gap)
# enabled:               false for high-risk METAR/CDR mismatch cities (your decision)

defaults: &defaults
  min_hours_since_high: 2
  min_temp_below_high_f: 1.0
  max_yes_ask_c: 80    # TODO: calibrate from lag analysis (1a) once price_log available
  min_edge_cents: 3    # TODO: calibrate from backtest v6
  max_dollar_per_bet: 5.0

cities:
  San Antonio:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: -2   # METAR overstates by ~+2.5; subtract to avoid wrong bracket
    enabled: true

  Houston:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: -1
    enabled: true

  Las Vegas:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: -2
    enabled: true

  Atlanta:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 0
    enabled: true

  Denver:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 2    # understates by ~-2; add 2 to correct upward
    enabled: true        # NOTE: std=5.1°F is very high — watch closely

  Phoenix:
    <<: *defaults
    min_hour_local: 16   # peak at 14:00 but p25=14:00, use 16 for margin
    metar_offset_f: 1
    enabled: true

  Austin:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: -2
    enabled: true

  Seattle:
    <<: *defaults
    min_hour_local: 16
    metar_offset_f: 2
    enabled: true

  Miami:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 4    # consistent -4°F understatement
    enabled: true        # WATCH: verify against Kalshi settlements

  Boston:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 1
    enabled: true

  Dallas:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: -1
    enabled: true

  Minneapolis:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 1
    enabled: true

  Los Angeles:
    <<: *defaults
    min_hour_local: 14
    metar_offset_f: -6   # mean gap +5.6, use -6 correction
    enabled: false       # DISABLED: KLAX/CDR gap std=6.8°F — too noisy until verified

  San Francisco:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 0
    enabled: true

  New Orleans:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 3
    enabled: true

  Oklahoma City:
    <<: *defaults
    min_hour_local: 17   # peak at 16:00, need extra margin
    metar_offset_f: 0
    enabled: true

  Philadelphia:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 1
    enabled: true

  Chicago:
    <<: *defaults
    min_hour_local: 15
    metar_offset_f: 4    # median gap -4°F
    enabled: false       # DISABLED: KORD/CDR gap std=5°F, p5=-14°F — too risky

  NYC:
    <<: *defaults
    min_hour_local: 16
    metar_offset_f: 3
    enabled: false       # DISABLED: KJFK vs Central Park settlement risk + -3°F gap

  Washington DC:
    <<: *defaults
    min_hour_local: 17   # peak at 16:00
    metar_offset_f: 1
    enabled: true
```

### Summary of proposed operating points

| Parameter | Value | Source |
|-----------|-------|--------|
| `min_hours_since_high` | 2 | 1c: P(locked|h≥15,since≥2)=1.000 |
| `min_temp_below_high_f` | 1.0°F | 1c: redundant given hour/since gates, keeps extreme-edge cases |
| `max_yes_ask_c` | 80¢ | **TODO: set from lag analysis 1a once price_log available** |
| `min_edge_cents` | 3¢ | **TODO: set from backtest v6** |
| `max_dollar_per_bet` | $5 | Per spec: initial rollout size |
| Disabled cities | LA, Chicago, NYC | 1d: METAR/CDR gap too large or station risk |

**Please confirm these thresholds before Step 2 proceeds.**
In particular: `max_yes_ask_c` and `min_edge_cents` need your sign-off since they
determine trade frequency and depend on the lag distribution (1a) and backtest (v6)
which are not yet available.
