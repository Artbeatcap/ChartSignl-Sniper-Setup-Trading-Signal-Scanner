#!/usr/bin/env bash
set -euo pipefail
cd /root/setup-sniper
export MASSIVE_API_KEY
export MASSIVE_BASE_URL="${MASSIVE_BASE_URL:-https://api.massive.com}"
if [[ -z "${MASSIVE_API_KEY:-}" ]]; then
  MASSIVE_API_KEY=$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)
  export MASSIVE_API_KEY
fi
LOG="${1:-/app/logs/intraday.log}"
if [[ ! -f "$LOG" ]]; then
  docker cp setup-sniper:"$LOG" /root/setup-sniper/intraday.log
  LOG=/root/setup-sniper/intraday.log
fi
.venv-audit/bin/python analysis/setup8_long_intraday_prime.py \
  --source "$LOG" \
  --out-dir analysis/setup8_long_prime \
  2>&1 | tee analysis/setup8_long_prime/run.log
