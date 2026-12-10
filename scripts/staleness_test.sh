#!/usr/bin/bash
# Run during market hours to confirm "live" data.
set -euo pipefail

docker exec setup-sniper python -c "
from datetime import datetime, timezone
from polygon_client import PolygonClient
from config import APIConfig
from time_utils import now_et, et_date_str

c = PolygonClient(APIConfig())
today = et_date_str()
bars = c.get_intraday_bars('SPY', minutes=5, date=today)
if not bars:
    print('No bars returned for', today)
    raise SystemExit(1)

last_t = bars[-1].get('t')
last_dt = datetime.fromtimestamp(last_t/1000, tz=timezone.utc)
age_s = (now_et().astimezone(timezone.utc) - last_dt).total_seconds()
print('ET now:', now_et().strftime('%Y-%m-%d %H:%M:%S %Z'))
print('Last bar UTC:', last_dt.isoformat())
print('Staleness seconds:', int(age_s))
"

