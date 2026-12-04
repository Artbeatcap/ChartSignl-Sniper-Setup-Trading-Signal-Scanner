#!/usr/bin/env bash
# Install SLACK_BOT_TOKEN into VPS .env and run smoke test.
# Usage (from your machine — token stays off disk locally):
#   ssh root@167.88.43.61 'bash -s' < analysis/install_slack_token_on_vps.sh
#   # script reads token from stdin on first line
#
# Or on VPS:
#   bash analysis/install_slack_token_on_vps.sh 'xoxb-...'
set -euo pipefail
cd /root/setup-sniper
ENV_FILE=".env"
CHANNEL="${SLACK_CHANNEL:-C0ALY91PCAY}"

TOKEN="${1:-}"
if [[ -z "$TOKEN" ]]; then
  read -r TOKEN
fi
TOKEN="$(echo "$TOKEN" | tr -d '\r\n' | xargs)"
if [[ -z "$TOKEN" ]]; then
  echo "ERROR: empty token" >&2
  exit 1
fi
if [[ "$TOKEN" != xoxb-* ]] && [[ "$TOKEN" != xoxp-* ]]; then
  echo "WARNING: expected xoxb-... bot token" >&2
fi

touch "$ENV_FILE"
if grep -q '^SLACK_BOT_TOKEN=' "$ENV_FILE"; then
  sed -i "s|^SLACK_BOT_TOKEN=.*|SLACK_BOT_TOKEN=${TOKEN}|" "$ENV_FILE"
else
  echo "SLACK_BOT_TOKEN=${TOKEN}" >> "$ENV_FILE"
fi
if ! grep -q '^SLACK_CHANNEL=' "$ENV_FILE"; then
  echo "SLACK_CHANNEL=${CHANNEL}" >> "$ENV_FILE"
fi
chmod 600 "$ENV_FILE"
echo "Wrote SLACK_BOT_TOKEN to ${ENV_FILE} ($(wc -c < "$ENV_FILE") bytes file)"

export SLACK_BOT_TOKEN="$TOKEN"
export SLACK_CHANNEL="$CHANNEL"
export MASSIVE_API_KEY="${MASSIVE_API_KEY:-$(grep '^MASSIVE_API_KEY=' "$ENV_FILE" | cut -d= -f2-)}"
export MASSIVE_BASE_URL="${MASSIVE_BASE_URL:-https://api.massive.com}"

echo "=== Slack smoke test ==="
.venv-audit/bin/python analysis/six_month_feasibility.py --slack-smoke-only
echo "OK — ready for: bash analysis/_start_vps_pipeline.sh"
