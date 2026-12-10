# Setup Sniper — Phase 1: Prior Day Runner Fade

> *"Be patient for setups like this. This is your bread and butter trades."*

## What This Does

Two automated scans that find **yesterday's 80%+ runners** and evaluate them in **premarket** for your A+ short setup:

```
4:30 PM ET → NIGHTLY SCAN → finds runners → saves watchlist
8:00 AM ET → MORNING CHECK → evaluates PM data → fires alerts
8:30 AM ET → MORNING-FRESH → finds earnings/news movers not on watchlists
```

## Quick Start

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Set your API key
cp .env.template .env
# Edit .env → add your Polygon.io API key

# 3. Source your env (or use python-dotenv)
export MASSIVE_API_KEY=your_key

# 4. Test connectivity
python main.py test

# 5. Run scans
python main.py nightly    # After market close
python main.py morning    # Premarket 8:00-9:15 AM ET
python main.py morning-fresh # 8:30 AM ET fresh earnings/news discovery
```

## Architecture

```
setup-sniper/
├── main.py                  # CLI entry point (nightly / morning / test)
├── config.py                # All thresholds and settings — no magic numbers
├── polygon_client.py        # Polygon.io API client (rate-limited)
├── indicators.py            # EMA, ATR, Supertrend — pure numpy
├── scanner_runner_fade.py   # Setup 6 logic: nightly scan + morning check
├── alerts.py                # Console + Discord + log file alerts
├── requirements.txt
├── .env.template
└── watchlist.json           # Auto-generated: nightly scan → morning check
```

## Scan Logic (from your journal)

### Nightly Scan
- Stock moved **80%+** in a single day
- Volume was **5x** the 20-day average
- Minimum **$5M dollar volume** (ensures shortability)
- Price between $1–$500

### Morning Premarket Check
For each nightly watchlist ticker:
1. ✅ PM price **below yesterday's high** (Day 2 NOT reclaiming)
2. ✅ Supertrend is **RED** in premarket
3. ✅ Price **below 9 EMA** (5-min)

If all three pass → **ALERT fires** with entry/exit levels.

### Alert Includes (Rule 3: ATR in every alert)
- PM high/low (entry levels)
- Yesterday's high (invalidation level)
- 9 EMA + 200 EMA daily (confluence levels)
- Daily ATR (position sizing + target)
- Entry: "Short on break below PM low or 200 EMA"
- Exit: "Cover by 10:00 AM ET"

### Setup 4: Earnings Beat Fade

`python main.py morning-fresh` includes Setup 4 detection for mega-cap earnings beats that gap up into a major wall and begin fading premarket. The scanner now treats all-time highs, 20-day highs, 6-month highs, round numbers, and per-ticker psychological levels from `data/psych_levels.json` as valid walls.

When 2+ mega-caps reported yesterday after hours or today before market open, the scan marks an earnings cluster day and surfaces that context in Discord, Slack, and console alerts. Threshold-lowering for cluster days is intentionally deferred until the edge is backtested.

## Scheduling (Cron / Task Scheduler)

### Mac/Linux (crontab)
```bash
crontab -e

# Nightly scan: 4:35 PM ET Mon-Fri
35 16 * * 1-5 cd /path/to/setup-sniper && /usr/bin/python3 main.py nightly >> scan.log 2>&1

# Morning check: 8:00 AM ET Mon-Fri
0 8 * * 1-5 cd /path/to/setup-sniper && /usr/bin/python3 main.py morning >> scan.log 2>&1
```

### Windows (Task Scheduler)
Create two tasks pointing to `python main.py nightly` and `python main.py morning` with appropriate triggers.

## Config You Need to Confirm

Open `config.py` and verify:

1. **Supertrend settings** — currently `period=10, multiplier=3.0`. What do you run on your charts?
2. **Rate limit** — set to 5/min (Polygon free tier). If you have a paid plan, increase `rate_limit_per_min`.
3. **Min pct change** — set to 80%. Your notes say 100%+ for the best setups but spec says 80%. Adjust as needed.

## Next: Phase 1 Expansion

After this is running, the next two scanners plug into the same framework:
- **Setup 3: Earnings Miss Short** (earnings calendar + PM 9 EMA check)
- **Setup 7: Exhaustion Gap Short** (multi-day parabolic tracking)

## Data paths (Docker)

This repo now uses a **bind mount** for scanner artifacts:

- `./data:/app/data` for `DATA_DIR`
- `sniper-logs:/app/logs` for logs

That makes `/app/data` files visible directly on the VPS at
`/root/setup-sniper/data`, which is safer for shadow-log retention.

Important behavior:

- **The host path `/root/setup-sniper/data` is now the source of truth** for
  scanner artifacts (after first container start creates the directory).
- **`docker compose down -v` no longer deletes `/app/data` artifacts**, because
  they are on host disk. (It still removes named volumes like `sniper-logs`.)

If you are migrating from the old named-volume layout, copy existing data once
before switching:

```bash
docker cp setup-sniper:/app/data /root/setup-sniper/data
```

For periodic backups, export the shadow log as:

```bash
docker cp setup-sniper:/app/data/consolidator_shadow.jsonl \
  /root/backups/consolidator_shadow_$(date +%F).jsonl
```

## Auditing alerts

`scripts/score_alerts.py` re-scores any `alerts.log` (JSONL) against price
data and prints per-setup expectancy, win rate, MFE/MAE, and structural
issues. Pairs with the new top-level numeric schema written by
`AlertManager._log_alert()` (entry/stop/target/orh/orl/grade/score/stream).

```bash
# Preferred: Polygon (includes pre-market for Setup 7)
export POLYGON_API_KEY=your_key   # or MASSIVE_API_KEY — both work
python -m scripts.score_alerts --source alerts.log --out alert_outcomes.csv --since 30d

# Fallback: free Yahoo Finance (RTH only, ~30-day intraday limit)
pip install yfinance
python -m scripts.score_alerts --source alerts.log --out alert_outcomes.csv
```

The script accepts both the new repo schema and the historical compatibility
schema (`entry`/`stop`/`target` at top level) used by the original audit's
`parsed_alerts.jsonl`. Stream-aware: it splits `emitted` vs `watch` (shadow)
alerts in the summary, so the watch channel's data accumulates the evidence
needed before re-enabling shadowed setups.

### Shadow-only setups

By default, two setups are routed to the watch channel only (no live alerts):

- **Setup 8 SHORT (`ORL_VWAP_9EMA`)** — audit showed -0.26R expectancy with
  the $150+ price-tier bucket bleeding -0.90R. A `SETUP8_SHORT_MAX_PRICE=100`
  filter blocks the worst bucket entirely; the rest accumulates in the watch
  channel pending re-validation.
- **Setup 12 (`DAILY_9EMA_PULLBACK_LONG`)** — sample was too thin (n=9
  resolved) with structural R:R issues. Now routed through `range_floors`
  with a 1.0 R:R floor and a 2.5×ATR stop cap. (The post-audit
  counterfactual showed that an initially-shipped 1.5 floor killed ~87% of
  normal 1R-target alerts; 1.0 catches only the structurally broken ones —
  raise via `RANGE_MIN_RR_RATIO` once full-30d data warrants it.)

Override the routing with `SHADOW_ONLY_SETUP_IDS="ORL_VWAP_9EMA"` (or set to
empty string to disable shadowing entirely). Both setups still get written
to `alerts.log` with `stream="watch"` so `score_alerts.py` can analyze them.

Watch-channel delivery uses dedicated webhooks:

```bash
export DISCORD_WATCH_WEBHOOK_URL=...   # optional
export SLACK_WATCH_WEBHOOK_URL=...     # optional
```

### OOS validation workflow

Before changing any filter knob (R:R floor, price ceiling, shadow set), run
the two-step pattern against scored history. `score_alerts.py` produces the
outcomes file; `counterfactual_backtest.py` replays it through the new
filter logic and tells you the volume/expectancy cost before it ships:

```bash
python -m scripts.score_alerts --source alerts.log --since 30d --out outcomes.csv
python scripts/counterfactual_backtest.py --source outcomes.csv
RANGE_MIN_RR_RATIO=1.2 python scripts/counterfactual_backtest.py --source outcomes.csv
SETUP8_SHORT_MAX_PRICE=80 python scripts/counterfactual_backtest.py --source outcomes.csv
```

The harness honors the same env vars as the live pipeline
(`RANGE_MIN_RR_RATIO`, `RANGE_MAX_RR_RATIO`, `SETUP8_SHORT_MAX_PRICE`,
`SHADOW_ONLY_SETUP_IDS`) and accepts both the auditor's lowercase setup IDs
(`setup_8_orl_vwap_9ema`) and the repo's canonical SetupId names
(`ORL_VWAP_9EMA`) — same script works against either log source.

**In-sample vs OOS.** Replaying against the audit's 153 alerts is a smoke
test (the rules were derived from that data — it will always look good).
The real validation is replaying against the remaining ~1,300+ alerts in
the full 30-day `alerts.log` that wasn't part of the audit. Run that
before promoting any new shadow setup back to live or tightening any
filter past its current default.

## Feed watchdogs (intraday)

The intraday engine runs two watchdogs once per poll cycle. Both post to
Discord (via `DISCORD_WEBHOOK_URL`) and only fire during **regular US cash
hours** (weekday, 09:30–16:00 ET):

- **Staleness watchdog** — fetches SPY **1-minute** bars and alerts if the
  last bar is >120s old. 1-minute bars avoid the 5-minute boundary
  false-positive where a fresh 5-min bar is legitimately "2 min old" at
  10:02 AM.
- **Empty-bars watchdog** — fetches SPY **5-minute** bars and alerts if the
  response is empty (the silent-failure mode that let the 3-day outage slip
  through). Rate-limited to one alert per 15 minutes. It intentionally skips
  `09:30:00-09:34:59 ET` because no completed 5-minute bar exists yet.

Both watchdogs catch `PolygonHTTPError` and fire an **immediate** alert on
401/403/429 (actionable within seconds, not minutes), bypassing the 15-minute
rate limit but self-limited to once per 60s.
