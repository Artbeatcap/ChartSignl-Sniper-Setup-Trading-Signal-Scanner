"""
run_six_month_score.py — Score six_month_alerts.jsonl with disk cache + SPY enrich.

Usage:
    python analysis/run_six_month_score.py \\
        --source analysis/six_month_alerts.jsonl \\
        --out analysis/six_month_scored.csv \\
        --spy-out analysis/six_month_with_spy.csv
"""
from __future__ import annotations

import argparse
import csv
import subprocess
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from score_alerts import Alert, ET, parse_alerts_log, score_one, print_summary  # noqa: E402
from cached_price_fetcher import CachedPriceFetcher  # noqa: E402


def load_existing_keys(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    df = pd.read_csv(path)
    keys = set()
    for _, r in df.iterrows():
        keys.add((str(r.get("ticker", "")), str(r.get("fire_ts", ""))))
    return keys


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source", default="analysis/six_month_alerts.jsonl")
    p.add_argument("--out", default="analysis/six_month_scored.csv")
    p.add_argument("--spy-out", default="analysis/six_month_with_spy.csv")
    p.add_argument("--cache-dir", default="analysis/cache")
    p.add_argument("--resume", action="store_true", default=True)
    p.add_argument("--max-fail-rate", type=float, default=0.05)
    args = p.parse_args()

    src = Path(args.source)
    out = Path(args.out)
    if not src.exists():
        print(f"ERROR: {src} not found", file=sys.stderr)
        sys.exit(1)

    alerts = parse_alerts_log(src)
    print(f"Loaded {len(alerts)} alerts from {src}", file=sys.stderr)

    existing_keys: set[tuple[str, str]] = set()
    rows: list[dict] = []
    if args.resume and out.exists():
        existing_keys = load_existing_keys(out)
        rows = pd.read_csv(out).to_dict("records")
        print(f"  Resuming: {len(existing_keys)} already scored", file=sys.stderr)

    fetcher = CachedPriceFetcher(cache_dir=args.cache_dir)
    print(f"Price API: {fetcher._base}", file=sys.stderr)

    for i, a in enumerate(alerts, 1):
        key = (a.ticker, a.fire_ts.isoformat())
        if key in existing_keys:
            continue
        row = score_one(a, fetcher)
        rows.append(row)
        existing_keys.add(key)
        if i % 25 == 0:
            print(f"  scored {i}/{len(alerts)}", file=sys.stderr)

    df = pd.DataFrame(rows)
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"Wrote {out} ({len(df)} rows)")
    print_summary(rows)

    # Gate: unscorable rate
    if len(df):
        bad = df[
            df["realized_r_final"].isna()
            | df["outcome"].isin(["no_data", "no_data_post_fire", "no_trigger"])
        ]
        rate = len(bad) / len(df)
        if rate > args.max_fail_rate:
            print(
                f"ERROR: {rate:.1%} unscorable > {args.max_fail_rate:.0%}",
                file=sys.stderr,
            )
            sys.exit(1)

    # SPY enrich via spy_regime_analysis
    spy_script = Path(__file__).resolve().parent.parent / "scripts" / "spy_regime_analysis.py"
    cmd = [
        sys.executable,
        str(spy_script),
        "--source",
        str(out),
        "--bins=-0.75,-0.25,0.25,0.75,1.5",
        "--out",
        str(args.spy_out),
    ]
    print("Running SPY regime analysis...", file=sys.stderr)
    subprocess.run(cmd, check=True)
    print(f"Wrote {args.spy_out}")


if __name__ == "__main__":
    main()
