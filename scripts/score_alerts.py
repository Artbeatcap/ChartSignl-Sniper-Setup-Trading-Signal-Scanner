"""
score_alerts.py — Setup Sniper outcome tracker

Reads ``alerts.log`` (JSONL) and computes realized R outcomes against price
data. Prefers the new top-level numeric schema written by
``AlertManager._log_alert()`` (``entry_price``/``stop_price``/``target_price``/
``orh``/``orl``/``setup_id``/``grade``/``score``/``stream``); falls back to
the audit's compatibility schema (``entry``/``stop``/``target``) so historical
``parsed_alerts.jsonl`` files re-score unchanged.

Usage:
    python -m scripts.score_alerts --source alerts.log --out alert_outcomes.csv
    python -m scripts.score_alerts --source alerts.log --since 30d --out alert_outcomes.csv
    python -m scripts.score_alerts --source data/consolidator_shadow.jsonl --out shadow_outcomes.csv

Data source priority (free → paid):
    1. Polygon (if POLYGON_API_KEY env var set) — preferred, includes pre-market
    2. yfinance (free, ~30-day limit on 1-min bars, RTH only)

Outputs a CSV with one row per alert (entry, stop, target, outcome,
realized_r_final, MFE/MAE, time-to-MFE/stop/target, structural_issues, etc.)
and prints a per-setup summary table to stdout.

Authored from the initial 30-day audit; adapted to the live repo schema.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import pandas as pd

ET = "America/New_York"

# ---------- Data ingestion ----------

@dataclass
class Alert:
    """Normalized alert record."""
    fire_ts: pd.Timestamp           # tz-aware ET
    ticker: str
    setup_id: str
    direction: str                  # LONG or SHORT
    entry: float
    stop: float | None
    target: float | None
    grade: str | None = None
    score: float | None = None
    regime: str | None = None
    stream: str | None = None       # "emitted" or "watch"
    supporting_setups: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)


def _pick(obj: dict, *names: str) -> Any:
    for n in names:
        if n in obj and obj[n] is not None:
            return obj[n]
    return None


def _as_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _infer_direction(obj: dict) -> str:
    raw_dir = obj.get("direction") or ""
    if isinstance(raw_dir, str) and raw_dir.strip():
        d = raw_dir.strip().upper()
        if d.startswith("LONG"):
            return "LONG"
        if d.startswith("SHORT"):
            return "SHORT"
    setup_blob = (obj.get("setup") or obj.get("setup_id") or "").upper()
    if "ORL" in setup_blob or "SHORT" in setup_blob or "EXHAUSTION" in setup_blob:
        return "SHORT"
    return "LONG"


def parse_alerts_log(path: Path) -> list[Alert]:
    """Parse a JSONL alerts log. Accepts both the new repo schema and the
    auditor's compatibility schema."""
    out: list[Alert] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue

            # Timestamp — accept several flavors
            ts_raw = (
                obj.get("timestamp")
                or obj.get("ts")
                or obj.get("fire_time")
                or (
                    f"{obj.get('date_et', '')}T{obj.get('time_et', '')}"
                    if obj.get("date_et") and obj.get("time_et")
                    else None
                )
            )
            if ts_raw is None:
                continue
            if isinstance(ts_raw, (int, float)):
                fire = pd.Timestamp(ts_raw, unit="s", tz="UTC").tz_convert(ET)
            else:
                ts = pd.Timestamp(ts_raw)
                fire = ts.tz_convert(ET) if ts.tz else ts.tz_localize(ET)

            ticker = (obj.get("ticker") or "").upper()
            if not ticker:
                continue

            # Prefer new top-level numeric fields; fall back to the auditor's
            # compat fields (``entry`` / ``stop`` / ``target``).
            entry = _as_float(_pick(obj, "entry_price", "entry"))
            stop = _as_float(_pick(obj, "stop_price", "stop"))
            target = _as_float(_pick(obj, "target_price", "target_1r", "target"))

            # Skip records with no numeric entry — they can't be scored.
            if entry is None:
                continue

            setup_id = (
                obj.get("setup_id")
                or obj.get("setup")
                or "unknown"
            )

            out.append(Alert(
                fire_ts=fire,
                ticker=ticker,
                setup_id=str(setup_id),
                direction=_infer_direction(obj),
                entry=entry,
                stop=stop,
                target=target,
                grade=obj.get("grade"),
                score=_as_float(obj.get("score")),
                regime=obj.get("regime") or obj.get("regime_at_fire"),
                stream=obj.get("stream"),
                supporting_setups=obj.get("supporting_setups", []) or [],
                raw=obj,
            ))
    return out


# ---------- Price fetch ----------

class PriceFetcher:
    """Abstracts price source. Caches per (ticker, date)."""

    def __init__(self):
        self.cache: dict[tuple[str, str], pd.DataFrame | None] = {}
        self.polygon_key = os.environ.get("POLYGON_API_KEY") or os.environ.get("MASSIVE_API_KEY")
        self._use_polygon = bool(self.polygon_key)
        self._use_yf = False
        if not self._use_polygon:
            try:
                import yfinance as yf  # noqa: F401
                self._use_yf = True
            except ImportError:
                print(
                    "WARNING: no POLYGON_API_KEY / MASSIVE_API_KEY and no yfinance installed",
                    file=sys.stderr,
                )

    def get_bars(self, ticker: str, date: pd.Timestamp, days_ahead: int = 0) -> pd.DataFrame | None:
        date_str = date.strftime("%Y-%m-%d")
        key = (ticker, date_str)
        if key in self.cache:
            return self.cache[key]
        bars = self._fetch(ticker, date, days_ahead)
        self.cache[key] = bars
        time.sleep(0.15)
        return bars

    def _fetch(self, ticker: str, date: pd.Timestamp, days_ahead: int) -> pd.DataFrame | None:
        if self._use_polygon:
            return self._polygon(ticker, date, days_ahead)
        if self._use_yf:
            return self._yfinance(ticker, date, days_ahead)
        return None

    def _polygon(self, ticker: str, date: pd.Timestamp, days_ahead: int) -> pd.DataFrame | None:
        import requests
        end = (date + pd.Timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        start = date.strftime("%Y-%m-%d")
        url = (f"https://api.polygon.io/v2/aggs/ticker/{ticker}/range/1/minute/"
               f"{start}/{end}?adjusted=true&sort=asc&limit=50000&apiKey={self.polygon_key}")
        try:
            r = requests.get(url, timeout=15)
            r.raise_for_status()
            data = r.json()
            if data.get("resultsCount", 0) == 0:
                return None
            df = pd.DataFrame(data["results"])
            df.index = pd.to_datetime(df["t"], unit="ms", utc=True).tz_convert(ET)
            df = df.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
            return df[["open", "high", "low", "close", "volume"]]
        except Exception as e:
            print(f"  polygon x {ticker} {start}: {e}", file=sys.stderr)
            return None

    def _yfinance(self, ticker: str, date: pd.Timestamp, days_ahead: int) -> pd.DataFrame | None:
        import yfinance as yf
        import warnings
        warnings.filterwarnings("ignore")
        try:
            df = yf.download(
                ticker,
                start=date.strftime("%Y-%m-%d"),
                end=(date + pd.Timedelta(days=days_ahead + 1)).strftime("%Y-%m-%d"),
                interval="1m", progress=False, auto_adjust=False, prepost=True,
            )
            if df.empty:
                return None
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            df.index = df.index.tz_convert(ET) if df.index.tz else df.index.tz_localize("UTC").tz_convert(ET)
            df = df.rename(columns=str.lower)
            return df[["open", "high", "low", "close", "volume"]]
        except Exception as e:
            print(f"  yf x {ticker}: {e}", file=sys.stderr)
            return None


# ---------- Outcome computation ----------

def detect_structural_issues(alert: Alert) -> list[str]:
    issues: list[str] = []
    if alert.stop is not None and alert.target is not None:
        risk = abs(alert.entry - alert.stop)
        reward = abs(alert.target - alert.entry)
        rr = reward / risk if risk else None
        if rr is not None:
            if rr < 1.0:
                issues.append(f"planned_rr={rr:.2f}<1 (target before 1R)")
            elif rr > 5.0:
                issues.append(f"planned_rr={rr:.2f}>5 (target unrealistically far)")
    orh = alert.raw.get("orh")
    orl = alert.raw.get("orl")
    if alert.direction == "LONG" and orh and alert.entry < orh - 0.001:
        issues.append("long_entry_below_orh")
    if alert.direction == "SHORT" and orl and alert.entry > orl + 0.001:
        issues.append("short_entry_above_orl")
    return issues


def score_one(alert: Alert, fetcher: PriceFetcher) -> dict:
    fire_date = alert.fire_ts.normalize()
    is_postclose = alert.fire_ts.hour >= 16
    is_premarket = alert.fire_ts.hour < 9 or (alert.fire_ts.hour == 9 and alert.fire_ts.minute < 30)

    if is_postclose:
        bars = None
        for offset in range(1, 5):
            d = fire_date + pd.Timedelta(days=offset)
            bars = fetcher.get_bars(alert.ticker, d)
            if bars is not None and not bars.empty:
                break
    else:
        bars = fetcher.get_bars(alert.ticker, fire_date)

    planned_rr = None
    if alert.stop and alert.target and alert.entry != alert.stop:
        planned_rr = abs(alert.target - alert.entry) / abs(alert.entry - alert.stop)

    base = {
        "fire_ts": alert.fire_ts.isoformat(),
        "ticker": alert.ticker,
        "setup_id": alert.setup_id,
        "direction": alert.direction,
        "grade": alert.grade,
        "score": alert.score,
        "regime": alert.regime,
        "stream": alert.stream,
        "entry": alert.entry,
        "stop": alert.stop,
        "target": alert.target,
        "planned_rr": planned_rr,
        "structural_issues": ",".join(detect_structural_issues(alert)),
        "supporting_setups": ",".join(alert.supporting_setups),
    }
    if bars is None or bars.empty:
        return {**base, "outcome": "no_data", "triggered": False}

    return {**base, **_forward_outcome(alert, bars, is_postclose, is_premarket)}


def _forward_outcome(alert: Alert, bars: pd.DataFrame, is_postclose: bool, is_premarket: bool) -> dict:
    fire = alert.fire_ts
    entry, stop, target = alert.entry, alert.stop, alert.target
    risk = abs(entry - stop) if stop else None
    direction = alert.direction

    if is_postclose:
        next_day = bars.index[0].normalize()
        window_start = pd.Timestamp(next_day.strftime("%Y-%m-%d") + " 09:30", tz=ET)
        window_end = pd.Timestamp(next_day.strftime("%Y-%m-%d") + " 16:00", tz=ET)
        forward = bars[(bars.index >= window_start) & (bars.index <= window_end)]
        if forward.empty:
            return {"outcome": "no_data", "triggered": False}
        entry_fill = forward["open"].iloc[0]
    elif is_premarket:
        day = fire.normalize()
        window_start = pd.Timestamp(day.strftime("%Y-%m-%d") + " 09:30", tz=ET)
        window_end = pd.Timestamp(day.strftime("%Y-%m-%d") + " 10:00", tz=ET)
        open_window = bars[(bars.index >= window_start) & (bars.index <= window_end)]
        if open_window.empty:
            return {"outcome": "no_data", "triggered": False}
        if direction == "SHORT":
            trig = open_window[open_window["low"] < entry]
        else:
            trig = open_window[open_window["high"] > entry]
        if trig.empty:
            return {"outcome": "no_trigger", "triggered": False}
        entry_fill = entry
        forward = open_window[open_window.index >= trig.index.min()]
    else:
        session_close = pd.Timestamp(fire.strftime("%Y-%m-%d") + " 16:00", tz=ET)
        forward = bars[(bars.index >= fire) & (bars.index <= session_close)]
        if forward.empty:
            return {"outcome": "no_data_post_fire", "triggered": False}
        entry_fill = entry

    if direction == "LONG":
        target_hit = (forward["high"] >= target).any() if target else False
        stop_hit = (forward["low"] <= stop).any() if stop else False
        target_idx = forward[forward["high"] >= target].index.min() if target_hit else None
        stop_idx = forward[forward["low"] <= stop].index.min() if stop_hit else None
        mfe = forward["high"].max() - entry_fill
        mae = entry_fill - forward["low"].min()
        mfe_idx = forward["high"].idxmax()
    else:
        target_hit = (forward["low"] <= target).any() if target else False
        stop_hit = (forward["high"] >= stop).any() if stop else False
        target_idx = forward[forward["low"] <= target].index.min() if target_hit else None
        stop_idx = forward[forward["high"] >= stop].index.min() if stop_hit else None
        mfe = entry_fill - forward["low"].min()
        mae = forward["high"].max() - entry_fill
        mfe_idx = forward["low"].idxmin()

    if stop_hit and (not target_hit or stop_idx < target_idx):
        outcome = "stopped"
        realized = -1.0 if risk else None
    elif target_hit:
        outcome = "target_hit"
        realized = abs(target - entry_fill) / risk if risk else None
    else:
        eod = forward["close"].iloc[-1]
        pnl = (eod - entry_fill) if direction == "LONG" else (entry_fill - eod)
        outcome = "open_at_eod"
        realized = pnl / risk if risk else None

    r_at: dict[str, Optional[float]] = {}
    for m in [15, 30, 60, 120]:
        t = fire + pd.Timedelta(minutes=m) if not is_postclose else forward.index[0] + pd.Timedelta(minutes=m)
        snap = forward[forward.index <= t]
        if not snap.empty:
            cl = snap["close"].iloc[-1]
            pnl = (cl - entry_fill) if direction == "LONG" else (entry_fill - cl)
            r_at[f"r_at_{m}m"] = (pnl / risk) if risk else None
        else:
            r_at[f"r_at_{m}m"] = None

    return {
        "outcome": outcome,
        "triggered": True,
        "entry_fill": entry_fill,
        "realized_r_final": realized,
        "stop_hit_first": stop_hit and (not target_hit or stop_idx < target_idx),
        "target_hit_first": target_hit and (not stop_hit or target_idx < stop_idx),
        "mfe": mfe,
        "mae": mae,
        "mfe_r": mfe / risk if risk else None,
        "mae_r": mae / risk if risk else None,
        "time_to_mfe_min": (mfe_idx - fire).total_seconds() / 60 if mfe_idx is not None else None,
        "time_to_stop_min": (stop_idx - fire).total_seconds() / 60 if stop_idx is not None else None,
        "time_to_target_min": (target_idx - fire).total_seconds() / 60 if target_idx is not None else None,
        **r_at,
    }


# ---------- Summary printer ----------

def print_summary(rows: list[dict]):
    print(f"\n{'=' * 78}")
    print(f"SCORED {len(rows)} ALERTS")
    print("=" * 78)

    def safe_mean(xs):
        xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
        return statistics.mean(xs) if xs else None

    setups = sorted({r["setup_id"] for r in rows})
    print(f"\n{'Setup':<40} {'N':>5} {'Win%':>6} {'Exp R':>7} {'Med R':>7} {'MFE':>6} {'MAE':>6}")
    print("-" * 78)
    for s in setups:
        recs = [r for r in rows if r["setup_id"] == s and r.get("realized_r_final") is not None]
        if not recs:
            continue
        rs = [r["realized_r_final"] for r in recs]
        win = sum(1 for r in rs if r > 0.05) / len(rs)
        exp = safe_mean(rs)
        med = statistics.median(rs)
        mfe = safe_mean([r.get("mfe_r") for r in recs])
        mae = safe_mean([r.get("mae_r") for r in recs])
        print(f"{s[:40]:<40} {len(recs):>5} {win * 100:>5.0f}% {exp:>+7.2f} {med:>+7.2f} {mfe or 0:>+6.2f} {mae or 0:>+6.2f}")

    n_issues = sum(1 for r in rows if r.get("structural_issues"))
    print(f"\nStructural issues: {n_issues}/{len(rows)} alerts ({100 * n_issues / max(len(rows), 1):.0f}%)")

    # Stream split (emitted vs watch) — only useful once the watch channel
    # has accumulated history.
    streams = {r.get("stream") for r in rows if r.get("stream")}
    if streams:
        print("\nBy stream:")
        for s in sorted(x for x in streams if x):
            recs = [r for r in rows if r.get("stream") == s and r.get("realized_r_final") is not None]
            if not recs:
                continue
            rs = [r["realized_r_final"] for r in recs]
            win = sum(1 for r in rs if r > 0.05) / len(rs)
            exp = safe_mean(rs)
            print(f"  {s:<10} n={len(recs):>4}  win {win * 100:>3.0f}%  exp {exp:+.2f}R")
    print("=" * 78)


def main():
    p = argparse.ArgumentParser(description="Setup Sniper alert outcome tracker")
    p.add_argument("--source", required=True, help="Path to alerts.log JSONL")
    p.add_argument("--out", default="alert_outcomes.csv", help="Output CSV path")
    p.add_argument("--since", default=None, help="Only score alerts from last N days (e.g. '30d', '7d')")
    args = p.parse_args()

    src = Path(args.source)
    if not src.exists():
        print(f"ERROR: {src} not found", file=sys.stderr)
        sys.exit(1)

    alerts = parse_alerts_log(src)
    if args.since:
        days = int(args.since.rstrip("d"))
        cutoff = pd.Timestamp.now(tz=ET) - pd.Timedelta(days=days)
        alerts = [a for a in alerts if a.fire_ts >= cutoff]
    print(f"Loaded {len(alerts)} alerts")

    fetcher = PriceFetcher()
    rows: list[dict] = []
    for i, a in enumerate(alerts, 1):
        row = score_one(a, fetcher)
        rows.append(row)
        if i % 25 == 0:
            print(f"  {i}/{len(alerts)} scored", file=sys.stderr)

    df = pd.DataFrame(rows)
    df.to_csv(args.out, index=False)
    print(f"\nWrote {args.out}")
    print_summary(rows)


if __name__ == "__main__":
    main()
