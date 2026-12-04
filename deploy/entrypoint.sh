#!/bin/bash
set -e

# Create log + data directories (bind mount overlays /app/data when present)
mkdir -p /app/logs "${DATA_DIR:-/app/data}"

# Cron and every sourced job use Eastern time. Do not set CRON_TZ.
export TZ=America/New_York
ln -sfn /usr/share/zoneinfo/America/New_York /etc/localtime
echo America/New_York > /etc/timezone

# ─── CRITICAL: Cron doesn't inherit Docker env vars ───
# Dump all env vars to a file that cron jobs source before running.
printenv | grep -v "no_proxy" > /etc/environment
grep -q '^TZ=' /etc/environment || echo 'TZ=America/New_York' >> /etc/environment

# If first arg is "cron", start cron daemon in foreground
if [ "$1" = "cron" ]; then
    echo "$(date) | Setup Sniper starting in scheduled mode"
    echo "$(date) | Nightly scan: 4:35 PM ET (Mon-Fri)"
    echo "$(date) | Morning check: 8:00 AM + 8:30 fresh + 8:45 AM ET (Mon-Fri)"
    echo "$(date) | Massive API key: $([ -n "$MASSIVE_API_KEY" ] && echo 'configured' || echo 'not set')"
    echo "$(date) | Discord: $([ -n "$DISCORD_WEBHOOK_URL" ] && echo 'configured' || echo 'not set')"
    echo "$(date) | Alpaca news: $([ -n "$APCA_API_KEY_ID" ] && [ -n "$APCA_API_SECRET_KEY" ] && echo 'configured' || echo 'not set')"

    # After rebuild, root crontab is empty unless we load from the baked-in file.
    # Ensures rsync + docker-compose up --build is enough (no manual docker exec crontab).
    if [ -f /app/deploy/crontab ]; then
        sed -i 's/\r$//' /app/deploy/crontab
        crontab /app/deploy/crontab
        echo "$(date) | Crontab installed from /app/deploy/crontab"
    fi

    # Run cron in foreground so Docker stays alive
    exec cron -f
fi

# Otherwise, pass through to python (for manual runs: docker exec ... python main.py nightly)
exec python "$@"
