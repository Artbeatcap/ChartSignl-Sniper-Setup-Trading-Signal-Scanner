#!/usr/bin/env bash
set -euo pipefail
cd /root/setup-sniper
export MASSIVE_BASE_URL="${MASSIVE_BASE_URL:-https://api.massive.com}"
export MASSIVE_API_KEY="${MASSIVE_API_KEY:-$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)}"
.venv-audit/bin/python analysis/build_six_month_master.py
echo "=== SECTION 10 ==="
sed -n '/^## §10/,/^## /p' analysis/six_month/MASTER.md
