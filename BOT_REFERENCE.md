# Kalshi Weather Bot — Reference

## What It Does

Bets on Kalshi daily high-temperature prediction markets for 20 US cities. Each day Kalshi lists a ladder of 2°F-wide binary brackets (e.g. 87–88°F, 89–90°F) plus tail markets (<X°F and >X°F). Exactly one bracket resolves YES. Settlement uses the **official NWS Climatological Daily Report** (integer °F) — this is NOT the same as raw METAR readings and can differ by 1–2°F.

The edge: by the city's bet time the daily high is already locked in with high confidence. We observe the NOAA running high, find its bracket, and buy YES at ~30–90¢ for a near-certain $1 payout. We simultaneously bet NO on all other brackets.

---

## Infrastructure

- **Droplet:** 157.245.87.253 (root / ht4com@CRYPTO)
- **Code path:** `/root/weatherkalshi/`
- **Virtualenv:** `/root/weatherkalshi/venv/`
- **Entry point:** `python run.py` (live) or `python run.py --paper`
- **Logs:** `/root/weatherkalshi/bot.log` (JSON lines via structlog)
- **Price data logs:** `/root/weatherkalshi/price_log/{date}.jsonl` (every 15 min)
- **GitHub:** github.com/dhruvttomar/kalshiweather
- **Deployment:** Manual — copy files with `scp`, restart `python run.py` in nohup
- **No systemd service** — bot must be manually restarted each day (it shuts down at 23:59 UTC)
- **Env vars:** `/root/weatherkalshi/.env` — `KALSHI_API_KEY_ID`, `KALSHI_KEY_PATH`

---

## How to Deploy a Change

```bash
# 1. Copy changed files
sshpass -p 'ht4com@CRYPTO' scp kalshi_weather_bot/bot.py root@157.245.87.253:/root/weatherkalshi/kalshi_weather_bot/

# 2. Kill old bot (exit 1 is fine — means it wasn't running)
sshpass -p 'ht4com@CRYPTO' ssh root@157.245.87.253 'pkill -f "python run.py"'

# 3. Start fresh
sshpass -p 'ht4com@CRYPTO' ssh root@157.245.87.253 \
  'cd /root/weatherkalshi && nohup /root/weatherkalshi/venv/bin/python run.py >> /root/weatherkalshi/bot.log 2>&1 &'

# 4. Verify
sshpass -p 'ht4com@CRYPTO' ssh root@157.245.87.253 'tail -20 /root/weatherkalshi/bot.log'
```

---

## File Structure

```
kalshi_weather_bot/
  config.py         — city configs (tickers, stations, bet hours, tiers)
  bot.py            — scheduler, bet flow, condition 3 sweep, price logger
  strategy.py       — decide() YES bet, decide_no_bets() NO bets
  kalshi_client.py  — RSA-PSS auth, market fetch, order placement, fill polling
  weather_client.py — NWS METAR observed high, trend, snapshot; GFS/NWS forecast
run.py              — entry point, --paper and --test flags
condition4_backtest_v5.py  — best backtest for Condition 4 strategy (bracket-specific model)
summer_backtest.py  — original Tier 1/2 win-rate backtest
```

---

## City Configuration

| City          | Tier | Bet Time (local) | Series Ticker | NOAA Station |
| ------------- | ---- | ---------------- | ------------- | ------------ |
| San Antonio   | 1    | 18:00 CDT        | KXHIGHTSATX   | KSAT         |
| Houston       | 1    | 18:00 CDT        | KXHIGHTHOU    | KHOU         |
| Las Vegas     | 1    | 14:00 PDT        | KXHIGHTLV     | KLAS         |
| Atlanta       | 1    | 14:00 EDT        | KXHIGHTATL    | KATL         |
| Denver        | 1    | 14:00 MDT        | KXHIGHTEMPDEN | KDEN         |
| Phoenix       | 1    | 15:00 MST        | KXHIGHTPHX    | KPHX         |
| Austin        | 1    | 15:00 CDT        | KXHIGHAUS     | KAUS         |
| Seattle       | 2    | 18:00 PDT        | KXHIGHTSEA    | KSEA         |
| Miami         | 2    | 16:00 EDT        | KXHIGHMIA     | KMIA         |
| Boston        | 2    | 16:00 EDT        | KXHIGHTBOS    | KBOS         |
| Dallas        | 2    | 16:00 CDT        | KXHIGHTDAL    | KDFW         |
| Minneapolis   | 2    | 16:00 CDT        | KXHIGHTMIN    | KMSP         |
| LA            | 2    | 18:00 PDT        | KXHIGHLAX     | KLAX         |
| San Francisco | 2    | 18:00 PDT        | KXHIGHTSFO    | KSFO         |
| New Orleans   | 2    | 16:00 CDT        | KXHIGHTNOLA   | KMSY         |
| Oklahoma City | 2    | 17:00 CDT        | KXHIGHTOKC    | KOKC         |
| Philadelphia  | 2    | 16:00 EDT        | KXHIGHPHIL    | KPHL         |
| Chicago       | 2    | 17:00 CDT        | KXHIGHCHI     | KORD         |
| NYC           | 2    | 17:00 EDT        | KXHIGHNY      | KJFK         |
| Washington DC | 2    | 17:00 EDT        | KXHIGHTDC     | KDCA         |

**Seattle, LA, San Francisco bet at 18:00 local** — coastal marine heating peaks 4–6pm; 16:00 fires before the daily high is set.

**Morning bets (09:00 local):** Austin, Oklahoma City, Las Vegas, LA — use NWS hourly forecast (GFS fallback), `MORNING_BET_SIZE_USD = $5`.

---

## Betting Logic (config.py)

| Parameter                | Value  | Meaning                                        |
| ------------------------ | ------ | ---------------------------------------------- |
| BET_SIZE_USD             | $2.00  | Per city per day                               |
| MORNING_BET_SIZE_USD     | $5.00  | Morning GFS forecast bets                      |
| MIN_YES_BUY_CENTS        | 10¢   | Skip if market prices YES below this           |
| MAX_YES_BUY_CENTS        | 94¢   | Won't pay more than this for YES               |
| MAX_NO_BUY_CENTS         | 97¢   | Won't pay more than this for NO                |
| PASSIVE_LIMIT_CENTS      | 90¢   | Post limit when no live ask exists             |
| CONDITION3_MIN_YES_CENTS | 85¢   | Condition 3 confidence threshold               |
| FILL_TIMEOUT_SECONDS     | 300    | Cancel unfilled orders after 5 min             |
| BOUNDARY_BUFFER_F        | 0.6°F | Skip bet if temp within 0.6°F of bracket edge |

---

## Conditions / Strategies

### Condition 1 & 2 (Main Bets)

- Fires at each city's `bet_hour_local`
- Fetches NOAA running high for the day
- **Forecast skip:** always checks NWS hourly forecast; if `forecast_high > observed_high + 2.0°F`, skips the bet (temp hasn't peaked yet) regardless of trend
- Finds the bracket containing the running high, bets YES
- Simultaneously bets NO on every other bracket (`decide_no_bets`)
- Skips if within 0.6°F of a bracket boundary

### NO Bets

- Placed on all brackets except the YES bracket
- `no_ask_dollars` is derived as `1.0 - yes_bid_dollars` when the API omits it (common)
- Skip conditions: ask < 10¢ (too cheap, near-certain loser), ask > 97¢ (near-certain winner, no edge)
- Threshold comparison uses **integer cents** to avoid float precision bugs (e.g. `1.0 - 0.03` can produce `0.97000001`)

### Condition 3 (Evening Sweep)

- Runs at **21:00 local** for each timezone
- Scans all cities in that timezone
- Buys YES on whichever bracket the market has already priced ≥85¢ (market confidence signal)
- Max price 94¢

### Condition 4 (Future / Research Phase)

- Intraday buy-low/sell-high exploiting Kalshi market pricing lag (~1 hour behind METAR)
- When temp makes a new hourly high, market hasn't priced the new running high yet
- Entry: `fair_price[bracket, H] - market_price[bracket, H-1] >= gap_threshold`
- Exit: sell 1 hour later when market catches up, or stop-loss at 2¢ if bracket breaks
- Backtest (v5, bracket-specific model): ~$3,100–3,320/summer across 20 cities at 10¢ gap
- Price logger runs every 15 min to `/root/weatherkalshi/price_log/` to validate the lag assumption in production before deploying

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
| SA/HOU bet_hour was 14:00 CDT (too early, temp still rising)                          | Fixed  | Moved to 18:00 CDT                                                |
| Seattle/LA/SF bet at 16:00 PDT (coastal heating peaks 4–6pm)                         | Fixed  | Moved to 18:00 PDT                                                |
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
sshpass -p 'ht4com@CRYPTO' ssh root@157.245.87.253 \
  "grep -E 'order_placed|city_bet_done|no_order_placed|condition3_order' /root/weatherkalshi/bot.log | tail -40"
```

Check for errors:

```bash
sshpass -p 'ht4com@CRYPTO' ssh root@157.245.87.253 \
  "grep 'error\|warning\|skip' /root/weatherkalshi/bot.log | tail -30"
```

Check if bot is running:

```bash
sshpass -p 'ht4com@CRYPTO' ssh root@157.245.87.253 'ps aux | grep run.py | grep -v grep'
```

Check actual settlement outcomes (not METAR — use this for P&L):

```bash
# Query Kalshi settlements API: GET /portfolio/settlements
```
