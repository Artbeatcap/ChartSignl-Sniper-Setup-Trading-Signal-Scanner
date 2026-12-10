#!/bin/bash
# Runs the 30-day lookback audit on the VPS host using the .venv-audit venv.
# Reads MASSIVE_API_KEY from /root/setup-sniper/.env.
set -e
cd /root/setup-sniper

export MASSIVE_API_KEY=$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)
PY=/root/setup-sniper/.venv-audit/bin/python

echo "API key prefix: $(echo "$MASSIVE_API_KEY" | cut -c1-6)..."
echo "Python: $($PY --version)"
echo "alerts.log: $(wc -l < alerts.log) lines"
echo ""

echo "=== Step 1: score_alerts ==="
$PY -m scripts.score_alerts --source alerts.log --out alert_outcomes.csv 2>&1 | tail -60
echo ""

echo "=== Step 2: spy_regime_analysis ==="
$PY scripts/spy_regime_analysis.py --source alert_outcomes.csv --out outcomes_with_spy.csv 2>&1 | tail -40
echo ""

echo "=== Step 3: run_30day_lookback ==="
$PY analysis/run_30day_lookback.py --outcomes outcomes_with_spy.csv --alerts-log alerts.log --out-dir analysis 2>&1 | tail -60
echo ""

echo "=== Report file: ==="
ls -la analysis/30day_lookback_*.md
