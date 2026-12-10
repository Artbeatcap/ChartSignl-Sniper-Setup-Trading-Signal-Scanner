"""
warm_spy_cache.py — Pre-fetch SPY 1-min bars for all unique alert dates.

Run before full scoring so spy_regime_analysis hits disk cache.

Usage:
    python analysis/warm_spy_cache.py --alerts analysis/six_month_alerts.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cached_price_fetcher import CachedPriceFetcher  # noqa: E402

ET = "America/New_York"


def unique_dates(alerts_path: Path) -> list[pd.Timestamp]:
    dates: set[str] = set()
    with alerts_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = obj.get("timestamp") or obj.get("ts")
            if ts:
                dates.add(str(ts)[:10])
    out = sorted(dates)
    return [pd.Timestamp(d, tz=ET) for d in out]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--alerts", default="analysis/six_month_alerts.jsonl")
    p.add_argument("--cache-dir", default="analysis/cache")
    args = p.parse_args()

    path = Path(args.alerts)
    if not path.exists():
        print(f"ERROR: {path} not found", file=sys.stderr)
        sys.exit(1)

    dates = unique_dates(path)
    print(f"Warming SPY cache for {len(dates)} unique dates...", file=sys.stderr)

    fetcher = CachedPriceFetcher(cache_dir=args.cache_dir)
    ok = 0
    for i, d in enumerate(dates, 1):
        bars = fetcher.get_bars("SPY", d)
        if bars is not None and not bars.empty:
            ok += 1
        if i % 20 == 0 or i == len(dates):
            print(f"  {i}/{len(dates)} ({ok} ok)", file=sys.stderr)

    print(f"Done. {ok}/{len(dates)} SPY days cached under {args.cache_dir}")


if __name__ == "__main__":
    main()
