#!/usr/bin/env bash
set -euo pipefail
cd /root/setup-sniper
mkdir -p analysis/six_month analysis/cache analysis/slack_raw
export MASSIVE_BASE_URL="${MASSIVE_BASE_URL:-https://api.massive.com}"
export MASSIVE_API_KEY="${MASSIVE_API_KEY:-$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)}"
export SLACK_BOT_TOKEN="${SLACK_BOT_TOKEN:-$(grep '^SLACK_BOT_TOKEN=' .env 2>/dev/null | cut -d= -f2- | tr -d '\r')}"
export SLACK_CHANNEL="${SLACK_CHANNEL:-$(grep '^SLACK_CHANNEL=' .env 2>/dev/null | cut -d= -f2- | tr -d '\r')}"
export SLACK_CHANNEL="${SLACK_CHANNEL:-C0ALY91PCAY}"
# Avoid duplicate runs
if pgrep -f 'analysis/_run_six_month_vps.sh' >/dev/null 2>&1; then
  echo "Pipeline already running"
  pgrep -af 'six_month'
  exit 0
fi
nohup bash analysis/_run_six_month_vps.sh > analysis/six_month/pipeline.log 2>&1 &
echo "Started PID $!"
sleep 5
head -40 analysis/six_month/pipeline.log
