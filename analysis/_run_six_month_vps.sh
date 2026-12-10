#!/usr/bin/env bash
# VPS runner: Slack path if SLACK_BOT_TOKEN set, else intraday.log + alerts.log fallback.
set -euo pipefail
cd /root/setup-sniper

PY=".venv-audit/bin/python"
export MASSIVE_BASE_URL="${MASSIVE_BASE_URL:-https://api.massive.com}"
if [[ -z "${MASSIVE_API_KEY:-}" ]]; then
  export MASSIVE_API_KEY="$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)"
fi
if [[ -z "${SLACK_BOT_TOKEN:-}" ]] && [[ -f .env ]]; then
  export SLACK_BOT_TOKEN="$(grep '^SLACK_BOT_TOKEN=' .env | cut -d= -f2- | tr -d '\r')"
fi
if [[ -z "${SLACK_CHANNEL:-}" ]] && [[ -f .env ]]; then
  export SLACK_CHANNEL="$(grep '^SLACK_CHANNEL=' .env | cut -d= -f2- | tr -d '\r')"
fi
export SLACK_CHANNEL="${SLACK_CHANNEL:-C0ALY91PCAY}"

mkdir -p analysis/six_month analysis/cache analysis/slack_raw

LOOKBACK_LABEL="6-month"
DATA_SOURCE="slack"

echo "=== Pre-flight: Polygon ==="
$PY analysis/preflight_polygon.py || true

if [[ -n "${SLACK_BOT_TOKEN:-}" ]] || [[ -n "${SLACK_USER_TOKEN:-}" ]]; then
  echo "=== Slack path (Track 1 — real 6-month) ==="
  $PY analysis/six_month_feasibility.py --slack-smoke-only
  $PY analysis/fetch_slack_history.py --channel "${SLACK_CHANNEL:-C0ALY91PCAY}" --days 180
  $PY analysis/parse_slack_six_month.py --early-gate 500 --out analysis/six_month_alerts.jsonl.earlycheck
  $PY analysis/parse_slack_six_month.py
  cat > analysis/six_month/data_source.json <<'EOF'
{
  "source": "slack",
  "label": "180-day Slack channel history",
  "calendar_days_requested": 180,
  "note": "Definitive 6-month audit sample"
}
EOF
else
  echo "WARNING: No SLACK_BOT_TOKEN — using intraday.log + alerts.log fallback (~30d)" >&2
  LOOKBACK_LABEL="30d-vps-replay"
  DATA_SOURCE="vps_logs"
  docker cp setup-sniper:/app/logs/intraday.log ./intraday.log 2>/dev/null || true
  docker cp setup-sniper:/app/logs/alerts.log ./alerts.log 2>/dev/null || true
  $PY analysis/build_alerts_from_vps_logs.py \
    --intraday ./intraday.log \
    --alerts ./alerts.log \
    --out analysis/six_month_alerts.jsonl
  cat > analysis/six_month/data_source.json <<'EOF'
{
  "source": "vps_logs",
  "label": "~30d VPS log replay (NOT 6-month)",
  "calendar_days_requested": 180,
  "note": "Same intraday.log + alerts.log window as prior 30d audits; cosmetic 6-month label removed from lookbacks"
}
EOF
fi

echo "=== Quota post-parse ==="
$PY analysis/preflight_polygon.py --alerts analysis/six_month_alerts.jsonl
$PY analysis/six_month_feasibility.py --skip-retention \
  --alerts analysis/six_month_alerts.jsonl \
  --json-out analysis/six_month/feasibility.json || true

echo "=== SPY warmup ==="
$PY analysis/warm_spy_cache.py --alerts analysis/six_month_alerts.jsonl

echo "=== Score ==="
$PY analysis/run_six_month_score.py

echo "=== Lookback x4 ==="
for SETUP in EXHAUSTION_GAP_SHORT ORH_VWAP_9EMA_LONG ORL_VWAP_9EMA DAILY_9EMA_PULLBACK_LONG; do
  mkdir -p "analysis/six_month/$SETUP"
  $PY analysis/run_30day_lookback.py \
    --outcomes analysis/six_month_with_spy.csv \
    --alerts-log analysis/six_month_alerts.jsonl \
    --setup "$SETUP" --label "$LOOKBACK_LABEL" \
    --out-dir "analysis/six_month/$SETUP" --skip-section9 || true
done

echo "=== MASTER ==="
$PY analysis/build_six_month_master.py

echo "=== SECTION 10 ==="
grep -A5 "## .10" analysis/six_month/MASTER.md || tail -15 analysis/six_month/MASTER.md
