#!/bin/bash
set -e
cd /root/setup-sniper
mkdir -p analysis/setup7_prime
export MASSIVE_API_KEY=$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)
export POLYGON_API_KEY="$MASSIVE_API_KEY"
export MASSIVE_BASE_URL=$(grep '^MASSIVE_BASE_URL=' .env | cut -d= -f2-)
echo "API prefix: $(echo "$MASSIVE_API_KEY" | cut -c1-6)..."
.venv-audit/bin/python analysis/setup7_alpha_prime.py \
  --source alerts.log \
  --out-dir analysis/setup7_prime \
  2>&1 | tee analysis/setup7_prime/run.log
