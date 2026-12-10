"""
preflight_polygon.py — Polygon/Massive tier timing + wall-clock estimate.

Usage:
    python analysis/preflight_polygon.py
    python analysis/preflight_polygon.py --alerts analysis/six_month_alerts.jsonl --rpm 5
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cached_price_fetcher import CachedPriceFetcher  # noqa: E402
from six_month_feasibility import estimate_polygon_quota, POLYGON_BUDGET  # noqa: E402

ET = "America/New_York"
WARN_HOURS = 12
STOP_HOURS = 48


def main():
    p = argparse.ArgumentParser(description="Polygon API preflight")
    p.add_argument("--alerts", default="analysis/six_month_alerts.jsonl")
    p.add_argument("--rpm", type=float, default=5.0, help="Assumed requests per minute")
    p.add_argument("--budget", type=int, default=POLYGON_BUDGET)
    p.add_argument("--cache-dir", default="analysis/cache")
    args = p.parse_args()

    api_key = os.environ.get("MASSIVE_API_KEY") or os.environ.get("POLYGON_API_KEY")
    if not api_key:
        print("ERROR: MASSIVE_API_KEY or POLYGON_API_KEY not set", file=sys.stderr)
        sys.exit(1)

    print("=== Polygon smoke test (one SPY day) ===")
    fetcher = CachedPriceFetcher(cache_dir=args.cache_dir)
    print(f"  API base: {fetcher._base}")

    test_date = pd.Timestamp.now(tz=ET).normalize() - pd.Timedelta(days=5)
    t0 = time.perf_counter()
    bars = fetcher.get_bars("SPY", test_date)
    elapsed = time.perf_counter() - t0

    if bars is None or bars.empty:
        print("ERROR: SPY fetch returned no data — check API key and base URL", file=sys.stderr)
        sys.exit(1)

    print(f"  SPY {test_date.strftime('%Y-%m-%d')}: {len(bars)} bars in {elapsed:.2f}s")

    alerts_path = Path(args.alerts)
    quota = estimate_polygon_quota(alerts_path if alerts_path.exists() else None)
    n_req = quota.get("estimated_total_requests", 0)
    if n_req == 0 and alerts_path.exists():
        print("  WARNING: 0 requests estimated — check alerts JSONL", file=sys.stderr)
    elif n_req == 0:
        print("  No alerts JSONL yet — using conservative 50k estimate for timing")
        n_req = 50_000

    est_minutes = n_req / max(args.rpm, 0.1)
    est_hours = est_minutes / 60

    print("\n=== Quota estimate ===")
    print(f"  Alerts: {quota.get('alerts_n', 0)}")
    print(f"  Unique (ticker, day): {quota.get('unique_ticker_days', 0)}")
    print(f"  Estimated requests (cached): {n_req}")
    print(f"  Budget (config): {args.budget}")
    print(f"  Assumed RPM: {args.rpm}")
    print(f"  Est. wall clock (cold, no cache): {est_hours:.1f} hours ({est_minutes:.0f} min)")

    fail = False
    if n_req > args.budget and quota.get("alerts_n", 0) > 0:
        print(f"\nWARNING: requests {n_req} > budget {args.budget}", file=sys.stderr)
    if est_hours > WARN_HOURS:
        print(f"\nWARNING: estimated {est_hours:.1f}h > {WARN_HOURS}h at {args.rpm} RPM", file=sys.stderr)
    if est_hours > STOP_HOURS:
        print(
            f"\nERROR: estimated {est_hours:.1f}h > {STOP_HOURS}h — upgrade tier or raise RPM, "
            "or run SPY warmup + resume in chunks",
            file=sys.stderr,
        )
        fail = True

    out = Path("analysis/six_month/preflight_polygon.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "spy_smoke_seconds": elapsed,
                "quota": quota,
                "est_hours": est_hours,
                "rpm_assumed": args.rpm,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nWrote {out}")

    if fail:
        sys.exit(1)
    print("\nPolygon preflight OK (warnings may apply).")


if __name__ == "__main__":
    main()
