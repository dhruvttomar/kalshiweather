# Kalshi Weather Bot — Reference

## What It Does

Bets on Kalshi daily high-temperature prediction markets for 20 US cities. Each day Kalshi lists a ladder of 2°F-wide binary brackets (e.g. 87–88°F, 89–90°F) plus tail markets (<X°F and >X°F). Exactly one bracket resolves YES. Settlement uses the **official NWS Climatological Daily Report** (integer °F) — this is NOT the same as raw METAR readings and can differ by 1–2°F.

The edge: a multi-model ensemble (ECMWF, GFS, NBM) combined with intraday METAR observations and market-implied prices gives a reliable bracket confidence score. Bets are sized and timed based on that score throughout the day.

---

## Infrastructure

Deployment credentials MUST be supplied via environment variables — never inline
them in this file or any committed source. Set the following in your shell (or a
local, gitignored `deploy.env` that you `source` before deploying):

```bash
export DEPLOY_HOST=...   # droplet IP / hostname
export DEPLOY_USER=root  # ssh user
# Prefer SSH keys over passwords. If you must use a password, export DEPLOY_PASS
# and rely on it interactively — do NOT commit it anywhere.
```

- **Droplet:** `$DEPLOY_USER@$DEPLOY_HOST` (credentials set as env vars; see above)
- **Code path:** `/root/weatherkalshi/`
- **Virtualenv:** `/root/weatherkalshi/venv/`
- **Entry point:** `python run.py` (live mode only — paper mode removed)
- **Logs:** `/root/weatherkalshi/bot.log` (JSON lines via structlog)
- **Price data logs:** `/root/weatherkalshi/price_log/{date}.jsonl` (every 15 min)
- **GitHub:** github.com/dhruvttomar/kalshiweather
- **Deployment:** Manual — copy files with `scp`, restart `python run.py` in nohup
- **No systemd service** — bot must be manually restarted each day (it shuts down at 02:00 UTC next day)
- **Env vars:** `/root/weatherkalshi/.env` — `KALSHI_API_KEY_ID`, `KALSHI_KEY_PATH`

---

## How to Deploy a Change

```bash
# Requires $DEPLOY_HOST and $DEPLOY_USER set in your environment (see Infrastructure).

# 1. Copy changed files
scp kalshi_weather_bot/bot.py $DEPLOY_USER@$DEPLOY_HOST:/root/weatherkalshi/kalshi_weather_bot/

# 2. Kill old bot (exit 1 is fine — means it wasn't running)
ssh $DEPLOY_USER@$DEPLOY_HOST 'pkill -f "python run.py"'

# 3. Start fresh
ssh $DEPLOY_USER@$DEPLOY_HOST \
  'cd /root/weatherkalshi && nohup /root/weatherkalshi/venv/bin/python run.py >> /root/weatherkalshi/bot.log 2>&1 &'

# 4. Verify
ssh $DEPLOY_USER@$DEPLOY_HOST 'tail -20 /root/weatherkalshi/bot.log'
```

---

## File Structure

```
kalshi_weather_bot/
  config.py         — city configs (tickers, stations, tiers, confidence thresholds)
  bot.py            — scheduler, all strategy functions, condition 3 sweep, price logger
  confidence.py     — multi-model bracket confidence scorer (0.0–1.0)
  strategy.py       — decide() YES bet, decide_no_bets() NO bets
  kalshi_client.py  — RSA-PSS auth, market fetch, order placement, fill polling
  weather_client.py — NWS METAR observed high, trend, snapshot; ECMWF/GFS/NBM forecasts
run.py              — entry point (live only)
condition4_backtest_v5.py  — best backtest for Condition 4 strategy (bracket-specific model)
summer_backtest.py  — original Tier 1/2 win-rate backtest
```

---

## City Configuration

| City          | Tier | Series Ticker | NOAA Station | Timezone          |
| ------------- | ---- | ------------- | ------------ | ----------------- |
| San Antonio   | 1    | KXHIGHTSATX   | KSAT         | America/Chicago   |
| Houston       | 1    | KXHIGHTHOU    | KHOU         | America/Chicago   |
| Las Vegas     | 1    | KXHIGHTLV     | KLAS         | America/Los_Angeles |
| Atlanta       | 1    | KXHIGHTATL    | KATL         | America/New_York  |
| Denver        | 1    | KXHIGHTEMPDEN | KDEN         | America/Denver    |
| Phoenix       | 1    | KXHIGHTPHX    | KPHX         | America/Phoenix   |
| Austin        | 1    | KXHIGHAUS     | KAUS         | America/Chicago   |
| Seattle       | 2    | KXHIGHTSEA    | KSEA         | America/Los_Angeles |
| Miami         | 2    | KXHIGHMIA     | KMIA         | America/New_York  |
| Boston        | 2    | KXHIGHTBOS    | KBOS         | America/New_York  |
| Dallas        | 2    | KXHIGHTDAL    | KDFW         | America/Chicago   |
| Minneapolis   | 2    | KXHIGHTMIN    | KMSP         | America/Chicago   |
| LA            | 2    | KXHIGHLAX     | KLAX         | America/Los_Angeles |
| San Francisco | 2    | KXHIGHTSFO    | KSFO         | America/Los_Angeles |
| New Orleans   | 2    | KXHIGHTNOLA   | KMSY         | America/Chicago   |
| Oklahoma City | 2    | KXHIGHTOKC    | KOKC         | America/Chicago   |
| Philadelphia  | 2    | KXHIGHPHIL    | KPHL         | America/New_York  |
| Chicago       | 2    | KXHIGHCHI     | KORD         | America/Chicago   |
| NYC           | 2    | KXHIGHNY      | KJFK         | America/New_York  |
| Washington DC | 2    | KXHIGHTDC     | KDCA         | America/New_York  |

Note: `bet_hour_local` field removed — timing is now handled by the strategy schedule, not per-city config.

---

## How the Confidence Score Works

Module: `kalshi_weather_bot/confidence.py` — `compute_bracket_confidence()`

Each bracket gets a score from 0.0 to 1.0 combining five signals:

| Signal       | Weight | Notes                                                                 |
| ------------ | ------ | --------------------------------------------------------------------- |
| ECMWF IFS    | 0.30   | ECMWF global model from Open-Meteo (most accurate globally)           |
| NBM          | 0.25   | NWS National Blend of Models (US-optimized, hourly)                   |
| METAR high   | 0.20   | Running observed high from NOAA station (zeroed before 12:00 local)   |
| GFS          | 0.15   | GFS seamless from Open-Meteo (fast updates)                           |
| Market-implied | 0.10 | YES ask price as fraction (e.g. 45¢ → 0.45)                         |

**Decay function:** each model's contribution = `exp(-(dist²) / (2 × 1.5²))` where dist is the distance (°F) from the bracket center. A forecast exactly at bracket center scores 1.0; 1.5°F away scores ~0.61; 3°F away scores ~0.14.

**METAR weight:** zeroed before 12:00 local (no meaningful running high yet). Its weight is redistributed proportionally to the other four signals.

**Bet sizing from confidence:**
- ≥ 0.95 → $5 bet
- ≥ 0.90 → $2 bet
- ≥ 0.85 → $1 bet
- < 0.85 → no bet

---

## Conditions / Strategies

### Morning Convergence (09:00 local, all cities)

- Fetches ECMWF, GFS, and NBM forecasts in parallel
- Computes spread = max(forecasts) − min(forecasts) among available models
- If fewer than 2 models available: skip
- If spread > 1.5°F: skip (models disagree too much for a morning bet)
- Finds the bracket containing the consensus (mean of available forecasts)
- If YES ask > 50¢: skip (market is uncertain, no edge)
- Bet size: $5 if spread ≤ 1.0°F, else $2
- Does NOT place NO bets (morning uncertainty too high for NO positions)

### Continuous Monitor (every 30 min, 13:00–20:00 local, all cities)

- Fetches METAR snapshot + multi-model forecasts (cached up to 6 hours)
- Scores every bracket using `compute_bracket_confidence()`
- If best bracket confidence < 0.85: no bet
- If already positioned in that bracket: skip
- If YES ask > 99¢: skip
- Places YES bet sized by confidence tier
- Places NO bets on brackets with confidence ≤ 0.05
- After fill: triggers Post-Fill Rotation as a background task

### Post-Fill Rotation (event-triggered, up to 10 min after YES fill)

- Polls every 60 seconds for up to 10 minutes
- If YES bid on held bracket drops by > 30¢ from fill price:
  - If another bracket has confidence ≥ 0.85: rotate (exit + enter new bracket)
  - Else if held bracket confidence < 0.50: exit position (take the loss)
- After 10 minutes: hold the position regardless

### Late Day NO Sweep (19:00 local, all cities)

- Checks if running high appears locked in (high_set_hour ≥ 2 hours before 19:00)
- If not locked: skip
- Scores all brackets via confidence scorer
- Places NO bets on every bracket except the highest-confidence one
- Uses `decide_no_bets()` pricing logic

### Condition 3 (21:00 local, per timezone, unchanged)

- Scans all cities in the firing timezone
- Buys YES on whichever bracket the market has priced ≥ 85¢ (market confidence signal)
- Max YES price: 99¢
- Bet size: BASE_BET_SIZE_USD ($1)

### Condition 4 (research/logging only, unchanged)

- Price logger runs every 15 min to `/root/weatherkalshi/price_log/`
- Logs METAR running high + all Kalshi bracket prices for every city in the 10:00–20:59 window
- Purpose: validate the ~1-hour pricing lag assumption before deploying live Condition 4 trades
- Backtest (v5): ~$3,100–3,320/summer across 20 cities at 10¢ gap threshold

---

## Config Parameters

| Parameter                    | Value  | Meaning                                            |
| ---------------------------- | ------ | -------------------------------------------------- |
| BASE_BET_SIZE_USD            | $1.00  | Base bet (Condition 3, NO bets)                    |
| CONFIDENCE_THRESHOLD_HIGH    | 0.95   | Confidence needed for $5 YES bet                   |
| CONFIDENCE_THRESHOLD_MED     | 0.90   | Confidence needed for $2 YES bet                   |
| CONFIDENCE_THRESHOLD_LOW     | 0.85   | Minimum confidence to bet at all ($1)              |
| MORNING_CONVERGENCE_SPREAD_F | 1.5°F  | Max model spread for morning bet                   |
| MORNING_MAX_YES_CENTS        | 50¢    | Max YES ask for morning convergence bet            |
| POST_FILL_ROTATION_DROP_CENTS | 30¢   | YES bid drop (from fill) that triggers rotation    |
| POST_FILL_MIN_CONFIDENCE     | 0.50   | Exit position if held bracket falls below this     |
| MIN_YES_BUY_CENTS            | 10¢    | Skip if market prices YES below this               |
| MAX_YES_BUY_CENTS            | 99¢    | Ceiling when crossing NO asks with no YES ask      |
| MAX_NO_BUY_CENTS             | 97¢    | Won't pay more than this for NO                    |
| CONDITION3_MIN_YES_CENTS     | 85¢    | Condition 3 confidence threshold                   |
| FILL_TIMEOUT_SECONDS         | 300    | Cancel unfilled orders after 5 min                 |
| FORECAST_CACHE_TTL_SECONDS   | 21600  | 6-hour forecast cache TTL                          |

Note: `BET_SIZE_USD`, `MORNING_BET_SIZE_USD`, and `MORNING_BET_CITIES` have been removed. `bet_hour_local` removed from CityConfig.

---

## Kalshi API Notes

- **Base URL:** `https://api.elections.kalshi.com/trade-api/v2`
- **Auth:** RSA-PSS, sign `(timestamp_ms + METHOD + /trade-api/v2/path)`
- **Headers:** `KALSHI-ACCESS-KEY`, `KALSHI-ACCESS-TIMESTAMP`, `KALSHI-ACCESS-SIGNATURE`
- **Order side:** always send `yes_price` in cents; for NO orders use `yes_price = 100 - no_price_cents`
- **fill_count_fp:** string float (e.g. `"11.00"`), NOT an integer field
- **Race condition:** single-order GET at `/portfolio/orders/{id}` returns `fill_count_fp: "0.00"` for ~10 seconds after execution. Fix: when `status=executed/filled` but `filled==0`, fall back to `order.quantity`
- **Status values:** `"executed"` and `"filled"` both mean the order filled — handle both
- **no_ask_dollars:** often omitted from market list response; derive as `1.0 - yes_bid_dollars`
- **Date suffix format:** `26MAY26` (2-digit year + 3-letter month uppercase + 2-digit day)

---

## Settlement

- Kalshi uses the **official NWS Climatological Daily Report** for each city
- This is **not** the same as raw METAR readings — can differ by 1–2°F
- Settlement is integer °F
- Do NOT infer settlement outcome from METAR data — check Kalshi directly via `/portfolio/settlements`

---

## Known Issues / History

| Issue                                                                                 | Status | Fix                                                               |
| ------------------------------------------------------------------------------------- | ------ | ----------------------------------------------------------------- |
| SA/HOU bet_hour was 14:00 CDT (too early, temp still rising)                          | Fixed  | Moved to 18:00 CDT (now handled by Continuous Monitor timing)     |
| Seattle/LA/SF bet at 16:00 PDT (coastal heating peaks 4–6pm)                         | Fixed  | Now handled by Continuous Monitor running 13:00–20:00             |
| Forecast skip only triggered when trend=="rising" — missed "flat but still rising"   | Fixed  | Always apply forecast check                                       |
| `no_ask_dollars` was None for most markets → nearly all NO bets skipped            | Fixed  | Derive from `1.0 - yes_bid_dollars`                             |
| Float comparison `ask > MAX_NO_BUY_CENTS / 100` fired incorrectly at exact boundary | Fixed  | Use integer `ask_cents > MAX_NO_BUY_CENTS`                      |
| `fill_count_fp` race condition → all orders logged as 0 contracts filled           | Fixed  | Fallback to `order.quantity` when status=executed but filled==0 |
| Denver `no_markets_found`                                                           | Open   | Ticker KXHIGHTEMPDEN may be wrong — verify                       |
| Condition 4 not live yet                                                              | Open   | Needs price_log data collection for several weeks first           |

---

## Backtest Files

| File                          | Description                                                                                                                                                                             |
| ----------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `summer_backtest.py`        | Original Tier 1/2 win-rate validation, 2021–2025 summer                                                                                                                                |
| `condition4_backtest_v5.py` | **Best** Condition 4 backtest — bracket-specific conditional probability model. ~$3,100/summer across 20 cities at 10¢ gap threshold. Earlier versions (v1–v4) had model bugs. |
| `condition4_trajectory.py`  | Fair-price curve per city, steepest 1-hour rises                                                                                                                                        |
| `analyze_peak_temps.py`     | When does each city's daily high typically set                                                                                                                                          |

---

## Monitoring

Check today's bets:

```bash
ssh $DEPLOY_USER@$DEPLOY_HOST \
  "grep -E 'order_placed|bet_done|no_order_placed|condition3_order|morning_order|monitor_order|late_day_no' /root/weatherkalshi/bot.log | tail -40"
```

Check for errors:

```bash
ssh $DEPLOY_USER@$DEPLOY_HOST \
  "grep 'error\|warning\|skip' /root/weatherkalshi/bot.log | tail -30"
```

Check if bot is running:

```bash
ssh $DEPLOY_USER@$DEPLOY_HOST 'ps aux | grep run.py | grep -v grep'
```

Check actual settlement outcomes (not METAR — use this for P&L):

```bash
# Query Kalshi settlements API: GET /portfolio/settlements
```
