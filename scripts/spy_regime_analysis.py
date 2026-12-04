"""spy_regime_analysis.py — bucket alert outcomes by SPY change at fire-time.

Reads an ``alert_outcomes.csv`` produced by ``scripts/score_alerts.py``, joins
per-alert SPY % change vs the prior session close (``spy_change_today_at_fire``),
and prints two reports:

    1. Setup 8 LONG (``ORH_VWAP_9EMA_LONG``) bucketed by SPY change.
    2. Setup 7 (``EXHAUSTION_GAP_SHORT``) per-alert table + aggregate.

The goal is to answer two pre-code-change questions:

  - Does Setup 8 LONG have a SPY-tape regime where it wins, and one where it
    loses? Clear separation -> design a ``spy_change_today`` gate. Flat across
    buckets -> Setup 8 LONG doesn't have edge from SPY tape.
  - Does Setup 7 hold up across the full log, or was the 4-for-4 in-sample a
    small-N fluke?

Usage:
    python scripts/spy_regime_analysis.py --source alert_outcomes.csv
    python scripts/spy_regime_analysis.py --source alert_outcomes.csv \
        --bins "-1.5,-0.5,0.5,1.5" --out outcomes_with_spy.csv

SPY data is fetched the same way the scorer fetches price data (Polygon via
``POLYGON_API_KEY`` / ``MASSIVE_API_KEY``; yfinance fallback). Bars are cached
per (ticker, date) so repeat dates only hit the API once.
"""
from __future__ import annotations

import argparse
import csv
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Optional

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))

from score_alerts import ET, PriceFetcher  # noqa: E402

# Reuse the auditor->canonical alias map so this script works against either
# the new repo log schema or the audit's parsed_alerts.jsonl outcomes.
_AUDITOR_ALIASES = {
    "setup_8_orl_vwap_9ema":         "ORL_VWAP_9EMA",
    "setup_8_orh_vwap_9ema":         "ORH_VWAP_9EMA_LONG",
    "setup_new_daily_9ema_pullback": "DAILY_9EMA_PULLBACK_LONG",
    "setup_7_exhaustion_gap":        "EXHAUSTION_GAP_SHORT",
}

SETUP8_LONG = "ORH_VWAP_9EMA_LONG"
SETUP7 = "EXHAUSTION_GAP_SHORT"

DEFAULT_BIN_EDGES_PCT = [-1.5, -0.5, 0.5, 1.5]
WIN_THRESHOLD_R = 0.05  # match score_alerts.py


def canonical_sid(sid: str | None) -> str:
    if not sid:
        return ""
    s = str(sid).strip()
    return _AUDITOR_ALIASES.get(s, s.upper())


# ---------- IO ----------

def _to_float(v) -> Optional[float]:
    if v in (None, "", "None"):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def load_outcomes(path: Path) -> list[dict]:
    if path.suffix == ".csv":
        rows = list(csv.DictReader(path.open()))
    else:
        import json
        rows = [json.loads(l) for l in path.open()]

    cleaned: list[dict] = []
    for r in rows:
        ts_raw = r.get("fire_ts")
        if not ts_raw:
            continue
        try:
            ts = pd.Timestamp(ts_raw)
            fire_ts = ts.tz_convert(ET) if ts.tz else ts.tz_localize(ET)
        except Exception:
            continue

        for k in ("entry", "stop", "target", "realized_r_final", "mfe_r", "mae_r"):
            if k in r:
                r[k] = _to_float(r.get(k))

        r["fire_ts"] = fire_ts
        r["setup_id_canonical"] = canonical_sid(r.get("setup_id"))
        cleaned.append(r)
    return cleaned


# ---------- SPY context ----------

def _last_rth_close(bars: pd.DataFrame) -> Optional[float]:
    """Last 1m close at or before 16:00 ET for the date in ``bars``."""
    if bars is None or bars.empty:
        return None
    day = bars.index[0].normalize()
    cutoff = pd.Timestamp(day.strftime("%Y-%m-%d") + " 16:00", tz=ET)
    in_session = bars[bars.index <= cutoff]
    if in_session.empty:
        # Fallback: extended-hours-only frame (rare); take final available close.
        return float(bars["close"].iloc[-1])
    return float(in_session["close"].iloc[-1])


def _rth_open(bars: pd.DataFrame) -> Optional[float]:
    """First 1m open at or after 09:30 ET for the date in ``bars``."""
    if bars is None or bars.empty:
        return None
    day = bars.index[0].normalize()
    open_ts = pd.Timestamp(day.strftime("%Y-%m-%d") + " 09:30", tz=ET)
    rth = bars[bars.index >= open_ts]
    if rth.empty:
        return None
    return float(rth["open"].iloc[0])


def _spy_price_at_or_before(bars: pd.DataFrame, ts: pd.Timestamp) -> Optional[float]:
    """1m close at the largest index <= ``ts``. Returns None if no such bar."""
    if bars is None or bars.empty:
        return None
    snap = bars[bars.index <= ts]
    if snap.empty:
        return None
    return float(snap["close"].iloc[-1])


def fetch_spy_prior_close(fetcher: PriceFetcher, fire_date: pd.Timestamp) -> Optional[float]:
    """Walk back up to 5 calendar days to find the prior session's last RTH close."""
    for offset in range(1, 6):
        d = fire_date - pd.Timedelta(days=offset)
        bars = fetcher.get_bars("SPY", d)
        if bars is not None and not bars.empty:
            close = _last_rth_close(bars)
            if close is not None:
                return close
    return None


def fetch_spy_at_fire(fetcher: PriceFetcher, fire_ts: pd.Timestamp) -> Optional[float]:
    """SPY close at or just before ``fire_ts``.

    Pre-market fires fall back to the 09:30 RTH open of the same day.
    Post-close fires use the day's last RTH close.
    """
    fire_date = fire_ts.normalize()
    bars = fetcher.get_bars("SPY", fire_date)
    if bars is None or bars.empty:
        return None

    rth_open_ts = pd.Timestamp(fire_date.strftime("%Y-%m-%d") + " 09:30", tz=ET)
    rth_close_ts = pd.Timestamp(fire_date.strftime("%Y-%m-%d") + " 16:00", tz=ET)

    if fire_ts >= rth_close_ts:
        return _last_rth_close(bars)
    if fire_ts < rth_open_ts:
        snap = _spy_price_at_or_before(bars, fire_ts)
        if snap is not None:
            return snap
        return _rth_open(bars)
    return _spy_price_at_or_before(bars, fire_ts)


def annotate_with_spy(rows: list[dict], fetcher: PriceFetcher) -> None:
    """Add ``spy_prior_close``, ``spy_at_fire``, ``spy_change_today_at_fire`` to each row."""
    unique_dates = sorted({r["fire_ts"].normalize() for r in rows})
    print(f"Fetching SPY bars for {len(unique_dates)} unique fire dates...", file=sys.stderr)

    for i, r in enumerate(rows, 1):
        fire_ts: pd.Timestamp = r["fire_ts"]
        prior = fetch_spy_prior_close(fetcher, fire_ts.normalize())
        at_fire = fetch_spy_at_fire(fetcher, fire_ts)
        change = None
        if prior and at_fire and prior > 0:
            change = (at_fire - prior) / prior
        r["spy_prior_close"] = prior
        r["spy_at_fire"] = at_fire
        r["spy_change_today_at_fire"] = change
        if i % 50 == 0:
            print(f"  annotated {i}/{len(rows)}", file=sys.stderr)


# ---------- Reporting helpers ----------

def safe_mean(xs):
    xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return statistics.mean(xs) if xs else None


def parse_bin_edges(s: str | None) -> list[float]:
    if not s:
        return list(DEFAULT_BIN_EDGES_PCT)
    edges = [float(x.strip()) for x in s.split(",") if x.strip()]
    if not edges:
        return list(DEFAULT_BIN_EDGES_PCT)
    edges.sort()
    return edges


def bucket_label(edges_pct: list[float], idx: int) -> str:
    if idx == 0:
        return f"<= {edges_pct[0]:+.1f}%"
    if idx == len(edges_pct):
        return f">  {edges_pct[-1]:+.1f}%"
    lo = edges_pct[idx - 1]
    hi = edges_pct[idx]
    return f"{lo:+.1f}% to {hi:+.1f}%"


def assign_bucket(change_pct: float, edges_pct: list[float]) -> int:
    """Return bucket index 0..len(edges). Lower-edge inclusive, upper-edge exclusive
    (except the last bucket which is unbounded above)."""
    for i, edge in enumerate(edges_pct):
        if change_pct <= edge:
            return i
    return len(edges_pct)


# ---------- Setup 8 LONG report ----------

def report_setup8_long(rows: list[dict], edges_pct: list[float]) -> None:
    s8 = [r for r in rows if r["setup_id_canonical"] == SETUP8_LONG]
    print()
    print("=" * 78)
    print(f"SETUP 8 LONG ({SETUP8_LONG}) — bucketed by SPY % change vs prior close")
    print("=" * 78)
    print(f"Total Setup 8 LONG alerts: {len(s8)}")

    resolved = [r for r in s8 if r.get("realized_r_final") is not None
                and r.get("spy_change_today_at_fire") is not None]
    print(f"Resolved with SPY context:  {len(resolved)}")

    missing_spy = sum(1 for r in s8 if r.get("spy_change_today_at_fire") is None)
    missing_outcome = sum(1 for r in s8 if r.get("realized_r_final") is None)
    if missing_spy or missing_outcome:
        print(f"  (missing SPY: {missing_spy}, missing outcome: {missing_outcome})")

    if not resolved:
        print("\nNo resolved Setup 8 LONG alerts with SPY context — nothing to bucket.")
        return

    n_buckets = len(edges_pct) + 1
    bucket_rows: list[list[dict]] = [[] for _ in range(n_buckets)]
    for r in resolved:
        change_pct = r["spy_change_today_at_fire"] * 100.0
        bucket_rows[assign_bucket(change_pct, edges_pct)].append(r)

    print()
    print(f"{'Bucket':<22}{'N':>6}{'Win%':>8}{'Exp R':>9}{'Median R':>11}{'MFE R':>9}{'MAE R':>9}")
    print("-" * 74)
    bucket_summaries = []
    for i in range(n_buckets):
        recs = bucket_rows[i]
        label = bucket_label(edges_pct, i)
        if not recs:
            print(f"{label:<22}{0:>6}{'-':>8}{'-':>9}{'-':>11}{'-':>9}{'-':>9}")
            bucket_summaries.append((label, 0, None, None))
            continue
        rs = [r["realized_r_final"] for r in recs]
        wr = sum(1 for r in rs if r > WIN_THRESHOLD_R) / len(rs)
        exp = safe_mean(rs)
        med = statistics.median(rs)
        mfe = safe_mean([r.get("mfe_r") for r in recs])
        mae = safe_mean([r.get("mae_r") for r in recs])
        mfe_str = f"{mfe:+.2f}" if mfe is not None else "-"
        mae_str = f"{mae:+.2f}" if mae is not None else "-"
        print(f"{label:<22}{len(recs):>6}{wr*100:>7.0f}%{exp:>+9.2f}{med:>+11.2f}{mfe_str:>9}{mae_str:>9}")
        bucket_summaries.append((label, len(recs), exp, wr))

    rs_all = [r["realized_r_final"] for r in resolved]
    wr_all = sum(1 for r in rs_all if r > WIN_THRESHOLD_R) / len(rs_all)
    print("-" * 74)
    print(f"{'(all buckets)':<22}{len(resolved):>6}{wr_all*100:>7.0f}%{safe_mean(rs_all):>+9.2f}"
          f"{statistics.median(rs_all):>+11.2f}")

    # Best/worst spread with N >= 10
    eligible = [(label, n, exp, wr) for (label, n, exp, wr) in bucket_summaries
                if exp is not None and n >= 10]
    print()
    if len(eligible) >= 2:
        eligible_sorted = sorted(eligible, key=lambda x: x[2])
        worst = eligible_sorted[0]
        best = eligible_sorted[-1]
        spread = best[2] - worst[2]
        print(f"HEADLINE: best bucket {best[0]} ({best[2]:+.2f}R, n={best[1]}) "
              f"vs worst {worst[0]} ({worst[2]:+.2f}R, n={worst[1]}) — spread {spread:+.2f}R")
        if spread >= 0.20:
            print("          -> material separation; a spy_change_today gate is worth designing.")
        else:
            print("          -> spread is small; SPY tape alone does not separate Setup 8 LONG outcomes.")
    else:
        print("HEADLINE: not enough buckets with n>=10 to call a spread.")


# ---------- Setup 7 report ----------

def report_setup7(rows: list[dict]) -> None:
    s7 = [r for r in rows if r["setup_id_canonical"] == SETUP7]
    print()
    print("=" * 78)
    print(f"SETUP 7 ({SETUP7}) — per-alert table + aggregate")
    print("=" * 78)
    print(f"Total Setup 7 alerts: {len(s7)}")

    if not s7:
        print("No Setup 7 alerts in this outcomes file.")
        return

    s7_sorted = sorted(s7, key=lambda r: r["fire_ts"])
    print()
    header = (
        f"{'Fire (ET)':<19} {'Ticker':<7} {'Entry':>8} {'Stop':>8} {'Target':>8} "
        f"{'Outcome':<14} {'Real R':>7} {'SPY chg':>8}"
    )
    print(header)
    print("-" * len(header))
    for r in s7_sorted:
        ts_str = r["fire_ts"].strftime("%Y-%m-%d %H:%M")
        ticker = (r.get("ticker") or "")[:6]
        entry = r.get("entry")
        stop = r.get("stop")
        target = r.get("target")
        outcome = (r.get("outcome") or "")[:14]
        real_r = r.get("realized_r_final")
        spy = r.get("spy_change_today_at_fire")
        entry_s = f"{entry:.2f}" if isinstance(entry, (int, float)) else "-"
        stop_s = f"{stop:.2f}" if isinstance(stop, (int, float)) else "-"
        target_s = f"{target:.2f}" if isinstance(target, (int, float)) else "-"
        real_s = f"{real_r:+.2f}" if real_r is not None else "-"
        spy_s = f"{spy*100:+.2f}%" if spy is not None else "-"
        print(f"{ts_str:<19} {ticker:<7} {entry_s:>8} {stop_s:>8} {target_s:>8} "
              f"{outcome:<14} {real_s:>7} {spy_s:>8}")

    resolved = [r for r in s7 if r.get("realized_r_final") is not None]
    print()
    if resolved:
        rs = [r["realized_r_final"] for r in resolved]
        wr = sum(1 for r in rs if r > WIN_THRESHOLD_R) / len(rs)
        print(f"Aggregate: n={len(resolved)}  Win%={wr*100:.0f}%  "
              f"Exp R={safe_mean(rs):+.2f}  Median R={statistics.median(rs):+.2f}")
    else:
        print("Aggregate: no resolved Setup 7 alerts.")

    # Sanity: how many fired on SPY-down days (<= -0.5%)?
    spy_down = [r for r in s7 if r.get("spy_change_today_at_fire") is not None
                and r["spy_change_today_at_fire"] <= -0.005]
    spy_known = [r for r in s7 if r.get("spy_change_today_at_fire") is not None]
    if spy_known:
        print(f"Tape context: {len(spy_down)}/{len(spy_known)} Setup 7 alerts fired with "
              f"SPY <= -0.5% from prior close (heavy-gap-up + broad weakness).")
    else:
        print("Tape context: SPY change unavailable for all Setup 7 alerts.")


# ---------- CSV out ----------

def write_enriched_csv(rows: list[dict], src_path: Path, out_path: Path) -> None:
    """Re-dump the source CSV with three new SPY columns appended."""
    src_fieldnames: list[str] = []
    with src_path.open() as f:
        reader = csv.DictReader(f)
        src_fieldnames = list(reader.fieldnames or [])

    extra = ["spy_prior_close", "spy_at_fire", "spy_change_today_at_fire"]
    fieldnames = src_fieldnames + [c for c in extra if c not in src_fieldnames]

    with out_path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            out_row = {k: r.get(k) for k in fieldnames}
            if isinstance(out_row.get("fire_ts"), pd.Timestamp):
                out_row["fire_ts"] = out_row["fire_ts"].isoformat()
            writer.writerow(out_row)
    print(f"\nWrote {out_path} ({len(rows)} rows, +{len(extra)} SPY columns)", file=sys.stderr)


# ---------- Main ----------

def main():
    p = argparse.ArgumentParser(description="Bucket alert outcomes by SPY change at fire-time")
    p.add_argument("--source", required=True, help="Path to alert_outcomes.csv (or .jsonl)")
    p.add_argument(
        "--bins",
        default=None,
        help='Comma-separated SPY %% change edges (e.g. "-1.5,-0.5,0.5,1.5"). '
             "Default: -1.5,-0.5,0.5,1.5 (5 buckets).",
    )
    p.add_argument("--out", default=None, help="Optional path to write SPY-enriched CSV")
    args = p.parse_args()

    src = Path(args.source)
    if not src.exists():
        print(f"ERROR: {src} not found", file=sys.stderr)
        sys.exit(1)

    rows = load_outcomes(src)
    print(f"Loaded {len(rows)} outcome rows from {src}", file=sys.stderr)

    edges_pct = parse_bin_edges(args.bins)
    print(f"SPY bucket edges (%): {edges_pct}", file=sys.stderr)

    fetcher: PriceFetcher
    try:
        analysis_dir = Path(__file__).resolve().parent.parent / "analysis"
        sys.path.insert(0, str(analysis_dir))
        from cached_price_fetcher import CachedPriceFetcher  # noqa: E402

        fetcher = CachedPriceFetcher()
        print("Using CachedPriceFetcher (MASSIVE_BASE_URL + disk cache)", file=sys.stderr)
    except Exception as exc:
        print(f"CachedPriceFetcher unavailable ({exc}); using PriceFetcher", file=sys.stderr)
        fetcher = PriceFetcher()
    annotate_with_spy(rows, fetcher)

    sid_counts: dict[str, int] = defaultdict(int)
    for r in rows:
        sid_counts[r["setup_id_canonical"]] += 1
    print(f"\nSetup mix: {dict(sid_counts)}", file=sys.stderr)

    report_setup8_long(rows, edges_pct)
    report_setup7(rows)

    if args.out:
        write_enriched_csv(rows, src, Path(args.out))


if __name__ == "__main__":
    main()
