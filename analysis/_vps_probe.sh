#!/usr/bin/env bash
set -euo pipefail
cd /root/setup-sniper
if [[ ! -f intraday.log ]]; then
  docker cp setup-sniper:/app/logs/intraday.log intraday.log
fi
echo "log_bytes=$(wc -c < intraday.log)"
grep -m1 'ENTRY SIGNAL' intraday.log | od -An -tx1 | head -3
grep -c 'ORH + VWAP + 9EMA' intraday.log || true
grep -c 'ENTRY SIGNAL' intraday.log || true
grep -m1 -B8 'ORH + VWAP + 9EMA' intraday.log | head -20
echo '==='
grep -m1 -A12 'ORH + VWAP + 9EMA' intraday.log | head -20
grep -m2 'ENTRY SIGNAL' intraday.log | head -c 300
echo '---'
grep -m1 $'ENTRY SIGNAL \xe2\x80\x94' intraday.log | head -c 200 || true
.venv-audit/bin/python analysis/_parse_count_setup8.py intraday.log
