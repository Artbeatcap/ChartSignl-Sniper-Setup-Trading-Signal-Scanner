#!/usr/bin/bash
# One-shot: verbose premarket fresh scan inside the running container.
set -euo pipefail
docker exec setup-sniper bash -c 'cd /app && python -c "
import logging
logging.basicConfig(level=logging.DEBUG)
from scanner_premarket_fresh import PremktFreshScanner
from config import ScannerConfig
cfg = ScannerConfig()
scanner = PremktFreshScanner(cfg)
result = scanner.run(nightly_tickers=[])
print(\"Movers found:\", len(result.get(\"movers\", [])))
print(\"Market bias:\", result.get(\"market_bias\", {}))
"'
