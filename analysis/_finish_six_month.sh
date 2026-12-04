#!/usr/bin/env bash
set -euo pipefail
cd /root/setup-sniper
PY=.venv-audit/bin/python
export MASSIVE_BASE_URL="${MASSIVE_BASE_URL:-https://api.massive.com}"
export MASSIVE_API_KEY="${MASSIVE_API_KEY:-$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)}"

echo "=== SPY enrich (CachedPriceFetcher) ==="
$PY scripts/spy_regime_analysis.py \
  --source analysis/six_month_scored.csv \
  --bins=-0.75,-0.25,0.25,0.75,1.5 \
  --out analysis/six_month_with_spy.csv

for SETUP in EXHAUSTION_GAP_SHORT ORH_VWAP_9EMA_LONG ORL_VWAP_9EMA DAILY_9EMA_PULLBACK_LONG; do
  mkdir -p "analysis/six_month/$SETUP"
  $PY analysis/run_30day_lookback.py \
    --outcomes analysis/six_month_with_spy.csv \
    --alerts-log analysis/six_month_alerts.jsonl \
    --setup "$SETUP" --label 6-month \
    --out-dir "analysis/six_month/$SETUP" --skip-section9 || true
done

$PY analysis/build_six_month_master.py
echo "=== SECTION 10 ==="
sed -n '/^## 10\./,/^## /p' analysis/six_month/MASTER.md | head -80
