#!/usr/bin/bash
set -euo pipefail
cd /root/setup-sniper

ls -la /root/setup-sniper > /dev/null
mkdir -p /root/setup-sniper/data

docker exec setup-sniper ls -la /app/data > /tmp/pre_migration_data.txt

docker cp setup-sniper:/app/data/. /root/setup-sniper/data/

ls -la /root/setup-sniper/data

diff /tmp/pre_migration_data.txt <(ls -la /root/setup-sniper/data) || true

if docker compose version > /dev/null 2>&1; then
  DC="docker compose"
else
  DC="docker-compose"
fi

$DC down
$DC up -d --build

docker ps --filter name=setup-sniper --format '{{.Names}} {{.Status}}'
docker inspect setup-sniper --format '{{range .Mounts}}{{println .Type .Source "->" .Destination}}{{end}}'

docker exec setup-sniper python main.py regime
python - <<'PY'
from pathlib import Path
p = Path('/root/setup-sniper/data/regime_today.json')
print('exists=', p.exists())
print(p.read_text() if p.exists() else 'missing file')
PY