#!/usr/bin/env bash
# Full 6-month backtest pipeline (run from repo root on VPS or locally with tokens set).
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PY:-python}"
CHANNEL="${SLACK_CHANNEL:-C0ALY91PCAY}"
DAYS="${SLACK_DAYS:-180}"

echo "=== Pre-flight: Slack smoke (~10s) ==="
$PY analysis/six_month_feasibility.py --slack-smoke-only

echo "=== Pre-flight: Polygon timing ==="
$PY analysis/preflight_polygon.py || true

echo "=== Step 1: Fetch Slack ==="
$PY analysis/fetch_slack_history.py --channel "$CHANNEL" --days "$DAYS"

echo "=== Step 2a: Parse early gate (500 candidates) ==="
$PY analysis/parse_slack_six_month.py --early-gate 500 --out analysis/six_month_alerts.jsonl.earlycheck

echo "=== Step 2b: Parse full ==="
$PY analysis/parse_slack_six_month.py

echo "=== Step 0b: Quota (post-parse) ==="
$PY analysis/preflight_polygon.py --alerts analysis/six_month_alerts.jsonl
$PY analysis/six_month_feasibility.py \
  --alerts analysis/six_month_alerts.jsonl \
  --skip-retention \
  --json-out analysis/six_month/feasibility.json

echo "=== Step 3a: SPY cache warmup ==="
$PY analysis/warm_spy_cache.py --alerts analysis/six_month_alerts.jsonl

echo "=== Step 3b: Score + SPY ==="
$PY analysis/run_six_month_score.py

echo "=== Step 4: Per-setup lookback ==="
for SETUP in EXHAUSTION_GAP_SHORT ORH_VWAP_9EMA_LONG ORL_VWAP_9EMA DAILY_9EMA_PULLBACK_LONG; do
  mkdir -p "analysis/six_month/$SETUP"
  $PY analysis/run_30day_lookback.py \
    --outcomes analysis/six_month_with_spy.csv \
    --alerts-log analysis/six_month_alerts.jsonl \
    --setup "$SETUP" \
    --label 6-month \
    --out-dir "analysis/six_month/$SETUP" \
    --skip-section9
done

echo "=== Step 5: MASTER ==="
$PY analysis/build_six_month_master.py

echo "Done. See analysis/six_month/MASTER.md section 10"
