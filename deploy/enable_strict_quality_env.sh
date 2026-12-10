#!/bin/bash
# Append audit-default consolidator env to VPS .env (idempotent).
set -euo pipefail
ENV_FILE="${1:-/root/setup-sniper/.env}"
MARKER="# --- strict quality (audit default) ---"

if grep -q "^USE_CONSOLIDATOR=" "$ENV_FILE" 2>/dev/null; then
  echo "USE_CONSOLIDATOR already present — skipping block append"
  exit 0
fi

cat >> "$ENV_FILE" <<'EOF'

# --- strict quality (audit default) ---
USE_CONSOLIDATOR=true
SHADOW_MODE=true
SHADOW_ONLY_SETUP_IDS=ORL_VWAP_9EMA,DAILY_9EMA_PULLBACK_LONG
SETUP8_SHORT_MAX_PRICE=100
# Optional: separate watch-channel webhooks (B/C grades + shadow setups)
# DISCORD_WATCH_WEBHOOK_URL=
# SLACK_WATCH_WEBHOOK_URL=
EOF

echo "Appended strict-quality env block to $ENV_FILE"
