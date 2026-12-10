#!/usr/bin/bash
# After deploy: confirms PremktFreshScanner source in the image includes CRITICAL logging.
set -euo pipefail
docker exec setup-sniper python -c "
import inspect
from scanner_premarket_fresh import PremktFreshScanner
src = inspect.getsource(PremktFreshScanner)
print('CRITICAL' in src)
"
