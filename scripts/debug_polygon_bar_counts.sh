#!/usr/bin/bash
set -euo pipefail
docker exec setup-sniper python -c "
from polygon_client import PolygonClient
from config import APIConfig
c = PolygonClient(APIConfig())
for d in ['2026-04-22', '2026-04-23', '2026-04-24']:
    b = c.get_intraday_bars('SPY', minutes=5, date=d, extended_hours=True)
    print(d, len(b))
"
