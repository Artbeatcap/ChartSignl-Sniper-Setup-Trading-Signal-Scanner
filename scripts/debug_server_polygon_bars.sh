#!/usr/bin/bash
set -euo pipefail
docker exec setup-sniper bash -c 'cd /app && python -c "
from polygon_client import PolygonClient
from config import APIConfig
from time_utils import et_date_str

c = PolygonClient(APIConfig())
today = et_date_str()
print(f\"Requesting 5-min bars for SPY on {today}\")
bars = c.get_intraday_bars(\"SPY\", minutes=5, date=today, extended_hours=True)
print(f\"Total bars: {len(bars)}\")
if bars:
    print(f\"First bar: {bars[0]}\")
    print(f\"Last bar: {bars[-1]}\")
else:
    print(\"EMPTY RESULT — this is the bug\")
"'
