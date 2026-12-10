"""
setup7_alpha_prime.py — Score Setup 7 (Exhaustion Gap Short) from old-schema alerts.log

Trade plan is taken from scanner_exhaustion_gap.ExhaustionGapScanner._evaluate_premarket
(lines 208-242 in the May 1 production container image — same as local repo):

    entry_price  = pm_low          # "Short on break below PM low"
    stop_price   = pm_high         # PM range ceiling (logged on every alert; structural
                                   # invalidation for the short — not in exit_plan text)
    target_price = round(pm_price - daily_atr, 2)  # "1 ATR below current" at fire time
                                   # pm_price == current_price at evaluation

Alerts without pm_low, pm_high, pm_price, or daily_atr are skipped.
Duplicate (date, ticker) rows from 8:00 + 8:45 morning crons: keep last fire time.

Usage (on VPS):
    export MASSIVE_API_KEY=$(grep '^MASSIVE_API_KEY=' .env | cut -d= -f2-)
    .venv-audit/bin/python analysis/setup7_alpha_prime.py \\
        --source alerts.log \\
        --out-dir analysis/setup7_prime
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
from pathlib import Path

import pandas as pd

# Reuse scorer from scripts/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from score_alerts import ET, PriceFetcher, score_one, Alert  # noqa: E402


class PatchedPriceFetcher(PriceFetcher):
    """PriceFetcher with pandas 3-safe index + Massive API base URL support."""

    def __init__(self):
        super().__init__()
        self._base = (
            os.environ.get("MASSIVE_BASE_URL")
            or os.environ.get("POLYGON_BASE_URL")
            or "https://api.polygon.io"
        ).rstrip("/")

    def _polygon(self, ticker: str, date: pd.Timestamp, days_ahead: int = 0) -> pd.DataFrame | None:
        import requests

        if not self.polygon_key:
            return None
        end = (date + pd.Timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        start = date.strftime("%Y-%m-%d")
        url = (
            f"{self._base}/v2/aggs/ticker/{ticker}/range/1/minute/"
            f"{start}/{end}?adjusted=true&sort=asc&limit=50000&apiKey={self.polygon_key}"
        )
        try:
            r = requests.get(url, timeout=15)
            r.raise_for_status()
            data = r.json()
            if data.get("resultsCount", 0) == 0:
                return None
            df = pd.DataFrame(data["results"])
            ts = pd.to_datetime(df["t"], unit="ms", utc=True)
            if isinstance(ts, pd.Series):
                ts = pd.DatetimeIndex(ts).tz_convert(ET)
            else:
                ts = ts.tz_convert(ET)
            df.index = ts
            df = df.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
            return df[["open", "high", "low", "close", "volume"]]
        except Exception as e:
            print(f"  polygon x {ticker} {start}: {e}", file=sys.stderr)
            return None

SETUP7_NAME = "EXHAUSTION GAP SHORT"
WIN_THRESHOLD_R = 0.05


def trade_plan_from_levels(levels: dict) -> dict | None:
    """Mirror production _evaluate_premarket numerics from logged levels."""
    pm_low = levels.get("pm_low")
    pm_high = levels.get("pm_high")
    pm_price = levels.get("pm_price")
    daily_atr = levels.get("daily_atr")
    gap_pct = levels.get("gap_pct")

    if pm_low is None or pm_high is None or pm_price is None or daily_atr is None:
        return None

    try:
        pm_low = float(pm_low)
        pm_high = float(pm_high)
        pm_price = float(pm_price)
        daily_atr = float(daily_atr)
    except (TypeError, ValueError):
        return None

    if pm_high <= pm_low or daily_atr <= 0:
        return None

    entry_price = round(pm_low, 4)
    stop_price = round(pm_high, 4)
    target_price = round(pm_price - daily_atr, 2)

    # Short: target must be below entry for a coherent 1R-down trade
    if target_price >= entry_price:
        return None

    return {
        "entry_price": entry_price,
        "stop_price": stop_price,
        "target_price": target_price,
        "gap_pct": float(gap_pct) if gap_pct is not None else None,
        "pm_price": pm_price,
    }


def load_setup7_records(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            setup = (obj.get("setup") or "").upper()
            if SETUP7_NAME not in setup:
                continue
            levels = obj.get("levels") or {}
            plan = trade_plan_from_levels(levels)
            if plan is None:
                continue
            ts_raw = obj.get("timestamp")
            if not ts_raw:
                continue
            ts = pd.Timestamp(ts_raw)
            fire_ts = ts.tz_convert(ET) if ts.tz else ts.tz_localize(ET)
            rows.append({
                "fire_ts": fire_ts,
                "date_et": fire_ts.strftime("%Y-%m-%d"),
                "ticker": (obj.get("ticker") or "").upper(),
                "direction": "SHORT",
                "setup_id": "EXHAUSTION_GAP_SHORT",
                "setup": obj.get("setup"),
                "stream": obj.get("stream"),
                "gap_pct": plan["gap_pct"],
                "entry_price": plan["entry_price"],
                "stop_price": plan["stop_price"],
                "target_price": plan["target_price"],
                "raw": obj,
            })
    return rows


def dedupe_last_per_day_ticker(rows: list[dict]) -> list[dict]:
    """Keep last fire per (date, ticker) — 8:45 pass over 8:00 pass."""
    by_key: dict[tuple[str, str], dict] = {}
    for r in sorted(rows, key=lambda x: x["fire_ts"]):
        by_key[(r["date_et"], r["ticker"])] = r
    return sorted(by_key.values(), key=lambda x: x["fire_ts"])


def gap_bucket_label(gap_abs: float) -> str:
    if gap_abs <= 5:
        return "<=5%"
    if gap_abs <= 10:
        return "5-10%"
    if gap_abs <= 20:
        return "10-20%"
    return ">20%"


def r_stats(rs: list[float]) -> dict:
    rs = [r for r in rs if r is not None and not math.isnan(r)]
    if not rs:
        return {"n": 0, "win_rate": None, "mean_R": None, "median_R": None}
    n = len(rs)
    wins = sum(1 for r in rs if r > WIN_THRESHOLD_R)
    return {
        "n": n,
        "win_rate": wins / n,
        "mean_R": statistics.mean(rs),
        "median_R": statistics.median(rs),
    }


def verdict_overall(mean_r: float | None, n: int) -> str:
    if mean_r is None or n == 0:
        return "INSUFFICIENT_DATA"
    if mean_r >= 0.30:
        return "SHIP_CANDIDATE"
    if mean_r >= -0.10:
        return "RESEARCH_ONLY"
    return "AUDIT_READ_WRONG"


def main():
    p = argparse.ArgumentParser(description="Setup 7 alpha-prime scorer from alerts.log")
    p.add_argument("--source", default="alerts.log", help="Path to alerts.log JSONL")
    p.add_argument("--out-dir", default="analysis/setup7_prime", help="Output directory")
    p.add_argument("--no-dedupe", action="store_true", help="Score all rows (no day/ticker dedupe)")
    args = p.parse_args()

    src = Path(args.source)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_rows = load_setup7_records(src)
    rows = raw_rows if args.no_dedupe else dedupe_last_per_day_ticker(raw_rows)

    print(f"Setup 7 rows in log (adaptable): {len(raw_rows)}", file=sys.stderr)
    print(f"After dedupe (date,ticker)->last: {len(rows)}", file=sys.stderr)

    if not rows:
        print("ERROR: no scoreable Setup 7 rows", file=sys.stderr)
        sys.exit(1)

    fetcher = PatchedPriceFetcher()
    print(f"Price API base: {fetcher._base}", file=sys.stderr)
    scored: list[dict] = []
    for i, r in enumerate(rows, 1):
        alert = Alert(
            fire_ts=r["fire_ts"],
            ticker=r["ticker"],
            setup_id=r["setup_id"],
            direction="SHORT",
            entry=r["entry_price"],
            stop=r["stop_price"],
            target=r["target_price"],
            raw=r["raw"],
        )
        row = score_one(alert, fetcher)
        row["gap_pct"] = r["gap_pct"]
        row["gap_bucket"] = gap_bucket_label(abs(r["gap_pct"]) if r["gap_pct"] is not None else 0)
        scored.append(row)
        if i % 25 == 0:
            print(f"  scored {i}/{len(rows)}", file=sys.stderr)

    csv_path = out_dir / "setup7_scored.csv"
    pd.DataFrame(scored).to_csv(csv_path, index=False)
    print(f"Wrote {csv_path}", file=sys.stderr)

    resolved = [r for r in scored if r.get("realized_r_final") is not None]
    rs = [r["realized_r_final"] for r in resolved]
    overall = r_stats(rs)

    # Bucket table
    buckets = ["<=5%", "5-10%", "10-20%", ">20%"]
    bucket_rows: dict[str, list[float]] = {b: [] for b in buckets}
    for r in resolved:
        bucket_rows[r["gap_bucket"]].append(r["realized_r_final"])

    lines = []
    lines.append("=" * 72)
    lines.append("SETUP 7 ALPHA-PRIME — Exhaustion Gap Short (alerts.log, production trade plan)")
    lines.append("=" * 72)
    lines.append("")
    lines.append("Trade plan (scanner_exhaustion_gap._evaluate_premarket):")
    lines.append("  entry  = pm_low  |  stop = pm_high  |  target = pm_price - 1*ATR at fire")
    lines.append(f"  Source: {src}  |  Deduped n={len(rows)} (from {len(raw_rows)} raw log lines)")
    lines.append(f"  Resolved for R: {len(resolved)} / {len(rows)}")
    lines.append("")
    lines.append(
        f"OVERALL: n={overall['n']}  win%={overall['win_rate']*100:.0f}%  "
        f"mean_R={overall['mean_R']:+.2f}  median_R={overall['median_R']:+.2f}"
        if overall["n"]
        else "OVERALL: no resolved outcomes"
    )
    lines.append(f"VERDICT (overall): {verdict_overall(overall.get('mean_R'), overall['n'])}")
    lines.append("")
    lines.append("| gap_pct | n | win% | mean_R | median_R | notes |")
    lines.append("|---|---:|---:|---:|---:|---|")

    ship_bucket = None
    for b in buckets:
        st = r_stats(bucket_rows[b])
        notes = ""
        if st["n"] < 15:
            notes = "thin"
        if st["n"] >= 30 and st["mean_R"] is not None and st["mean_R"] >= 0.50:
            ship_bucket = b
            notes = (notes + "; " if notes else "") + "meets ship bucket threshold"
        wr = f"{st['win_rate']*100:.0f}%" if st["win_rate"] is not None else "-"
        lines.append(
            f"| {b} | {st['n']} | {wr} | "
            f"{st['mean_R']:+.2f} | {st['median_R']:+.2f} | {notes} |"
            if st["n"]
            else f"| {b} | 0 | - | - | - | (empty) |"
        )

    lines.append("")
    lines.append("Acceptance thresholds:")
    lines.append("  SHIP: overall mean_R >= +0.30 AND one bucket mean_R >= +0.50 with n>=30")
    lines.append("  RESEARCH: mean_R in [-0.10, +0.30)")
    lines.append("  AUDIT_WRONG: mean_R < -0.10")
    if ship_bucket:
        lines.append(f"  -> Bucket '{ship_bucket}' meets per-bucket ship threshold.")
    lines.append("=" * 72)

    report = "\n".join(lines)
    report_path = out_dir / "setup7_bucket_report.txt"
    report_path.write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
