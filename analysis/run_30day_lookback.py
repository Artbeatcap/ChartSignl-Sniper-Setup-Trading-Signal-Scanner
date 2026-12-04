"""run_30day_lookback.py — 30-day full-month audit on outcomes_with_spy.csv.

Read-only audit script. Consumes the output of:

    python -m scripts.score_alerts --source alerts.log --out alert_outcomes.csv
    python scripts/spy_regime_analysis.py --source alert_outcomes.csv \
        --out outcomes_with_spy.csv

and produces a decision-grade markdown report at
``analysis/30day_lookback_<YYYY-MM-DD>.md`` answering:

    1. Does Setup 8 LONG show separation by SPY tape regime that holds on
       a chronological train/validate split?
    2. Does Setup 7 generalize beyond the audit's 4-for-4 small-N sample?

No live-code paths are modified. alerts.log is read only to enrich the
Setup 7 table with gap_pct / daily_atr which the scorer does not propagate.

Usage:
    python analysis/run_30day_lookback.py \
        --outcomes outcomes_with_spy.csv \
        --alerts-log alerts.log \
        --out-dir analysis
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

# ---------- Constants ----------

ET = "America/New_York"

# Bucket edges (percent SPY change from prior session close to alert fire time).
# Matches the spec: [-inf, -0.75, -0.25, 0.25, 0.75, 1.5, +inf] -> 6 buckets, 1-indexed.
SPY_EDGES_PCT: list[float] = [-0.75, -0.25, 0.25, 0.75, 1.5]
BAD_ZONE_BUCKETS_1IDX: tuple[int, int] = (2, 3)  # SPY in [-0.75%, +0.25%]
NARROW_BAD_ZONE_PCT: tuple[float, float] = (-0.5, 0.0)  # for Option B

WIN_THRESHOLD_R = 0.05

# Auditor lowercase -> canonical SetupId names (subset of
# scripts/counterfactual_backtest.py _AUDITOR_ALIASES).
_AUDITOR_ALIASES = {
    "setup_8_orl_vwap_9ema":         "ORL_VWAP_9EMA",
    "setup_8_orh_vwap_9ema":         "ORH_VWAP_9EMA_LONG",
    "setup_new_daily_9ema_pullback": "DAILY_9EMA_PULLBACK_LONG",
    "setup_7_exhaustion_gap":        "EXHAUSTION_GAP_SHORT",
}

SETUP8_LONG = "ORH_VWAP_9EMA_LONG"
SETUP8_SHORT = "ORL_VWAP_9EMA"
SETUP7 = "EXHAUSTION_GAP_SHORT"
SETUP12 = "DAILY_9EMA_PULLBACK_LONG"

# Set by CLI for per-setup 6-month runs
ACTIVE_SETUP: str | None = None
SKIP_SECTION9: bool = False
REPORT_LABEL: str = "30day"

# 7 dates already analyzed in the prior chat-sample work.
CROSS_CHECK_DATES = [
    "2026-04-27", "2026-05-01", "2026-05-08", "2026-05-14",
    "2026-05-15", "2026-05-19", "2026-05-22",
]

REQUIRED_COLUMNS = [
    "setup_id", "ticker", "direction", "fire_ts", "realized_r_final",
    "spy_prior_close", "spy_at_fire", "spy_change_today_at_fire",
]


# ---------- Helpers ----------

def canonical_sid(sid) -> str:
    if sid is None:
        return ""
    s = str(sid).strip()
    if not s:
        return ""
    return _AUDITOR_ALIASES.get(s, s.upper())


def _to_float(v) -> Optional[float]:
    if v in (None, "", "None"):
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def bucket_index_0(change_pct: float, edges: list[float] = SPY_EDGES_PCT) -> int:
    """0-indexed bucket assignment; lower-edge inclusive, upper-edge exclusive,
    last bucket unbounded above. Mirrors scripts/spy_regime_analysis.py."""
    for i, edge in enumerate(edges):
        if change_pct <= edge:
            return i
    return len(edges)


def bucket_label_1idx(b1: int, edges: list[float] = SPY_EDGES_PCT) -> str:
    """1-indexed bucket label (b1 in 1..len(edges)+1)."""
    if b1 == 1:
        return f"<= {edges[0]:+.2f}%"
    if b1 == len(edges) + 1:
        return f"> {edges[-1]:+.2f}%"
    lo = edges[b1 - 2]
    hi = edges[b1 - 1]
    return f"{lo:+.2f}% to {hi:+.2f}%"


def n_buckets() -> int:
    return len(SPY_EDGES_PCT) + 1


def r_stats(rs: list[float]) -> dict:
    """Standard R-distribution summary."""
    rs = [r for r in rs if r is not None and not (isinstance(r, float) and math.isnan(r))]
    if not rs:
        return {"n": 0, "win_rate": None, "mean_R": None, "median_R": None,
                "p25_R": None, "p75_R": None, "std_R": None, "total_R": 0.0}
    n = len(rs)
    wins = sum(1 for r in rs if r > WIN_THRESHOLD_R)
    s = pd.Series(rs)
    return {
        "n": n,
        "win_rate": wins / n,
        "mean_R": float(s.mean()),
        "median_R": float(s.median()),
        "p25_R": float(s.quantile(0.25)),
        "p75_R": float(s.quantile(0.75)),
        "std_R": float(s.std(ddof=0)) if n > 0 else None,
        "total_R": float(s.sum()),
    }


def fmt_r(v: Optional[float], width: int = 0, sign: bool = True) -> str:
    if v is None:
        return "-" if width == 0 else "-".rjust(width)
    s = f"{v:+.2f}" if sign else f"{v:.2f}"
    return s if width == 0 else s.rjust(width)


def fmt_pct(v: Optional[float], width: int = 0) -> str:
    if v is None:
        return "-" if width == 0 else "-".rjust(width)
    s = f"{v*100:.0f}%"
    return s if width == 0 else s.rjust(width)


# ---------- IO ----------

def load_outcomes(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise SystemExit(f"ERROR: outcomes file not found: {path}")

    if path.suffix == ".csv":
        df = pd.read_csv(path)
    elif path.suffix == ".jsonl":
        df = pd.read_json(path, lines=True)
    else:
        raise SystemExit(f"ERROR: unsupported outcomes file suffix: {path.suffix}")

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise SystemExit(
            f"ERROR: outcomes file is missing required columns: {missing}\n"
            f"       got: {list(df.columns)}"
        )

    df["fire_ts"] = pd.to_datetime(
        df["fire_ts"], format="ISO8601", utc=True, errors="coerce"
    )
    df = df[df["fire_ts"].notna()].copy()
    df["fire_ts"] = df["fire_ts"].dt.tz_convert(ET)
    df["date_et"] = df["fire_ts"].dt.strftime("%Y-%m-%d")
    df["time_et"] = df["fire_ts"].dt.strftime("%H:%M:%S")

    df["setup_id_canonical"] = df["setup_id"].apply(canonical_sid)

    for col in ("realized_r_final", "spy_prior_close", "spy_at_fire",
                "spy_change_today_at_fire", "mfe_r", "mae_r",
                "entry", "stop", "target"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    return df


def assert_scoring_completeness(df: pd.DataFrame, threshold: float = 0.30) -> None:
    """Stop with a clear error if more than ``threshold`` of any setup's rows
    have null realized_r_final."""
    for sid, sub in df.groupby("setup_id_canonical"):
        n = len(sub)
        if n == 0:
            continue
        n_null = int(sub["realized_r_final"].isna().sum())
        pct_null = n_null / n
        if pct_null > threshold:
            raise SystemExit(
                f"ERROR: scoring incomplete for {sid}: "
                f"{n_null}/{n} ({pct_null*100:.1f}%) null realized_r_final, "
                f"refusing to produce report (threshold {threshold*100:.0f}%)."
            )


# ---------- alerts.log enrichment for Setup 7 ----------

def build_alerts_log_index(path: Path) -> dict[tuple[str, str], dict]:
    """Index alerts.log records by (ticker, ISO minute) -> {gap_pct, daily_atr}.

    The ``_log_alert`` writer stores these inside the ``levels`` sub-dict
    (see alerts.py L833-852). We pick the most recent record per key.
    """
    if not path.exists():
        return {}
    idx: dict[tuple[str, str], dict] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            ticker = (obj.get("ticker") or "").upper()
            ts_raw = obj.get("timestamp")
            if not ticker or not ts_raw:
                continue
            try:
                ts = pd.Timestamp(ts_raw)
                ts = ts.tz_convert(ET) if ts.tz else ts.tz_localize(ET)
            except Exception:
                continue
            minute_key = ts.strftime("%Y-%m-%dT%H:%M")
            levels = obj.get("levels") or {}
            entry = {
                "gap_pct": _to_float(levels.get("gap_pct")),
                "daily_atr": _to_float(levels.get("daily_atr")),
                "setup_id": obj.get("setup_id"),
            }
            idx[(ticker, minute_key)] = entry
    return idx


def lookup_alert_extras(idx: dict, ticker: str, fire_ts: pd.Timestamp) -> dict:
    """Look up gap_pct + daily_atr for an outcome row. Try the exact fire-minute
    first; if missing, scan +/- 1 minute (clocks can drift by a tick between
    scanner emit and _log_alert write)."""
    if not idx:
        return {"gap_pct": None, "daily_atr": None}
    ticker_u = (ticker or "").upper()
    for delta in (0, -1, 1):
        ts = fire_ts + pd.Timedelta(minutes=delta)
        key = (ticker_u, ts.strftime("%Y-%m-%dT%H:%M"))
        if key in idx:
            return idx[key]
    return {"gap_pct": None, "daily_atr": None}


# ---------- Section 1 — Sample summary ----------

def section_1(df: pd.DataFrame) -> tuple[str, dict]:
    n_total = len(df)
    n_resolved = int(df["realized_r_final"].notna().sum())
    n_with_spy = int(df["spy_change_today_at_fire"].notna().sum())
    unique_dates = sorted(df["date_et"].unique().tolist())
    n_dates = len(unique_dates)
    setup_counts = (
        df["setup_id_canonical"].value_counts().sort_index().to_dict()
    )

    by_date_spy = df.groupby("date_et")["spy_change_today_at_fire"].apply(
        lambda s: int(s.notna().sum())
    )
    excluded_dates = sorted([d for d, n in by_date_spy.items() if n == 0])

    lines = ["## Section 1 — Sample summary", ""]
    lines.append(f"- Total alerts: **{n_total}**")
    lines.append(f"- Resolved (realized_r_final not null): **{n_resolved}**")
    lines.append(f"- With SPY context: **{n_with_spy}**")
    lines.append(f"- Unique trading days: **{n_dates}**")
    if unique_dates:
        lines.append(f"- Date range: **{unique_dates[0]} -> {unique_dates[-1]}**")
    lines.append("")
    lines.append("**Alerts per setup (canonical):**")
    lines.append("")
    lines.append("| setup_id | n |")
    lines.append("|---|---:|")
    for sid in sorted(setup_counts):
        lines.append(f"| `{sid or '(blank)'}` | {setup_counts[sid]} |")
    lines.append("")
    if excluded_dates:
        lines.append("**Excluded dates (no SPY data for any alert that day):**")
        lines.append("")
        for d in excluded_dates:
            lines.append(f"- {d}")
        lines.append("")
    else:
        lines.append("Excluded dates (no SPY data): none.")
        lines.append("")

    summary = {
        "n_total": n_total,
        "n_resolved": n_resolved,
        "n_with_spy": n_with_spy,
        "n_dates": n_dates,
        "date_range": (unique_dates[0], unique_dates[-1]) if unique_dates else (None, None),
        "setup_counts": setup_counts,
        "excluded_dates": excluded_dates,
    }
    return "\n".join(lines), summary


# ---------- Section 2 — Per-setup expectancy ----------

def section_2(df: pd.DataFrame) -> tuple[str, dict]:
    resolved = df[df["realized_r_final"].notna()].copy()
    lines = ["## Section 2 — Per-setup expectancy (full month, no filters)", ""]
    lines.append("| setup_id | n | win% | mean_R | median_R | p25_R | p75_R |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    per_setup: dict[str, dict] = {}
    for sid in sorted(resolved["setup_id_canonical"].unique()):
        sub = resolved[resolved["setup_id_canonical"] == sid]
        st = r_stats(sub["realized_r_final"].tolist())
        per_setup[sid] = st
        lines.append(
            f"| `{sid or '(blank)'}` | {st['n']} | {fmt_pct(st['win_rate'])} | "
            f"{fmt_r(st['mean_R'])} | {fmt_r(st['median_R'])} | "
            f"{fmt_r(st['p25_R'])} | {fmt_r(st['p75_R'])} |"
        )
    lines.append("")
    lines.append(f"_Win threshold: realized_r > {WIN_THRESHOLD_R}R._")
    lines.append("")
    return "\n".join(lines), per_setup


# ---------- Section 3 — Setup 8 LONG bucketed (full sample) ----------

def _bucket_table(rs_by_bucket: dict[int, list[float]]) -> str:
    """Render a markdown table with rows for each 1-indexed bucket."""
    lines = ["| bucket | range | n | win% | mean_R | median_R | std_R | notes |"]
    lines.append("|---:|---|---:|---:|---:|---:|---:|---|")
    for b1 in range(1, n_buckets() + 1):
        rs = rs_by_bucket.get(b1, [])
        if not rs:
            lines.append(f"| {b1} | {bucket_label_1idx(b1)} | 0 | - | - | - | - | (empty) |")
            continue
        st = r_stats(rs)
        notes = "thin (n<15)" if st["n"] < 15 else ""
        lines.append(
            f"| {b1} | {bucket_label_1idx(b1)} | {st['n']} | {fmt_pct(st['win_rate'])} | "
            f"{fmt_r(st['mean_R'])} | {fmt_r(st['median_R'])} | "
            f"{fmt_r(st['std_R'])} | {notes} |"
        )
    return "\n".join(lines)


def _active_setup_id() -> str:
    return ACTIVE_SETUP or SETUP8_LONG


def _setup_resolved_with_spy(
    df: pd.DataFrame, setup_id: str | None = None,
) -> pd.DataFrame:
    sid = setup_id or _active_setup_id()
    mask = (
        (df["setup_id_canonical"] == sid)
        & df["realized_r_final"].notna()
        & df["spy_change_today_at_fire"].notna()
    )
    return df[mask].copy()


def _setup8_long_resolved_with_spy(df: pd.DataFrame) -> pd.DataFrame:
    return _setup_resolved_with_spy(df, SETUP8_LONG)


def _bucketize(sub: pd.DataFrame) -> dict[int, list[float]]:
    out: dict[int, list[float]] = defaultdict(list)
    for _, row in sub.iterrows():
        change_pct = float(row["spy_change_today_at_fire"]) * 100.0
        b0 = bucket_index_0(change_pct)
        out[b0 + 1].append(float(row["realized_r_final"]))
    return out


def section_3(df: pd.DataFrame) -> tuple[str, dict]:
    sid = _active_setup_id()
    sub = _setup_resolved_with_spy(df, sid)
    by_bucket = _bucketize(sub)

    lines = [f"## Section 3 — {sid} by SPY regime (FULL sample)", ""]
    lines.append(f"Filter: `setup_id_canonical == {sid}`, resolved, SPY context present.")
    lines.append(f"Sample: n = **{len(sub)}**")
    lines.append("")
    lines.append(_bucket_table(by_bucket))
    lines.append("")

    # Bad zone (buckets 2 + 3) summary
    bad_lo, bad_hi = BAD_ZONE_BUCKETS_1IDX
    bad_rs = by_bucket.get(bad_lo, []) + by_bucket.get(bad_hi, [])
    rest_rs: list[float] = []
    for b1, rs in by_bucket.items():
        if b1 not in (bad_lo, bad_hi):
            rest_rs.extend(rs)
    bad_st = r_stats(bad_rs)
    rest_st = r_stats(rest_rs)
    lines.append(
        f"**Bad zone (buckets {bad_lo}+{bad_hi}, SPY in [-0.75%, +0.25%]):** "
        f"n={bad_st['n']}, mean_R={fmt_r(bad_st['mean_R'])}"
    )
    lines.append(
        f"**Rest (all other buckets):** "
        f"n={rest_st['n']}, mean_R={fmt_r(rest_st['mean_R'])}"
    )
    lines.append("")

    return "\n".join(lines), {
        "n_total": len(sub),
        "by_bucket": {b1: r_stats(rs) for b1, rs in by_bucket.items()},
        "bad_zone": bad_st,
        "rest": rest_st,
        "bad_rs": bad_rs,
        "rest_rs": rest_rs,
    }


# ---------- Section 4 — Train/Validate split ----------

@dataclass
class SideVerdict:
    name: str
    n_bad: int
    n_rest: int
    mean_bad: Optional[float]
    mean_rest: Optional[float]
    diff: Optional[float]
    holds: bool
    reason: str = ""


def _verdict_for_split(sub: pd.DataFrame, name: str) -> tuple[SideVerdict, dict[int, list[float]]]:
    by_bucket = _bucketize(sub)
    bad_lo, bad_hi = BAD_ZONE_BUCKETS_1IDX
    bad_rs = by_bucket.get(bad_lo, []) + by_bucket.get(bad_hi, [])
    rest_rs = [r for b1, rs in by_bucket.items() for r in rs if b1 not in (bad_lo, bad_hi)]
    bad_st = r_stats(bad_rs)
    rest_st = r_stats(rest_rs)
    diff = None
    holds = False
    reason = ""
    if bad_st["mean_R"] is not None and rest_st["mean_R"] is not None:
        diff = bad_st["mean_R"] - rest_st["mean_R"]
        cond_diff = diff < -0.10
        cond_n_bad = bad_st["n"] >= 20
        cond_n_rest = rest_st["n"] >= 20
        holds = cond_diff and cond_n_bad and cond_n_rest
        if not holds:
            failed = []
            if not cond_diff:
                failed.append(f"diff {diff:+.2f}R not < -0.10R")
            if not cond_n_bad:
                failed.append(f"n_bad={bad_st['n']} < 20")
            if not cond_n_rest:
                failed.append(f"n_rest={rest_st['n']} < 20")
            reason = "; ".join(failed)
    else:
        reason = "insufficient data (no mean computable on bad or rest)"
    return (
        SideVerdict(
            name=name,
            n_bad=bad_st["n"],
            n_rest=rest_st["n"],
            mean_bad=bad_st["mean_R"],
            mean_rest=rest_st["mean_R"],
            diff=diff,
            holds=holds,
            reason=reason,
        ),
        by_bucket,
    )


def _chronological_split(sub: pd.DataFrame) -> tuple[list[str], list[str]]:
    dates = sorted(sub["date_et"].unique().tolist())
    n = len(dates)
    cut = n // 2  # first half = train, validate gets the larger half on odd n
    return dates[:cut], dates[cut:]


def section_4(df: pd.DataFrame) -> tuple[str, dict]:
    sid = _active_setup_id()
    sub = _setup_resolved_with_spy(df, sid)
    train_dates, validate_dates = _chronological_split(sub)

    train = sub[sub["date_et"].isin(train_dates)]
    validate = sub[sub["date_et"].isin(validate_dates)]

    train_verdict, train_buckets = _verdict_for_split(train, "Train")
    val_verdict, val_buckets = _verdict_for_split(validate, "Validate")

    lines = ["## Section 4 — Train/Validate split (the honest test)", ""]
    lines.append(
        f"Chronological date split. Train = first {len(train_dates)} days "
        f"({train_dates[0] if train_dates else '-'} -> "
        f"{train_dates[-1] if train_dates else '-'}). "
        f"Validate = last {len(validate_dates)} days "
        f"({validate_dates[0] if validate_dates else '-'} -> "
        f"{validate_dates[-1] if validate_dates else '-'})."
    )
    lines.append("")
    lines.append(f"### Train (n={len(train)})")
    lines.append("")
    lines.append(_bucket_table(train_buckets))
    lines.append("")
    lines.append(f"### Validate (n={len(validate)})")
    lines.append("")
    lines.append(_bucket_table(val_buckets))
    lines.append("")

    lines.append("### Avoidance-rule verdict (bad zone = buckets 2+3, SPY in [-0.75%, +0.25%])")
    lines.append("")
    lines.append(
        f"- **Train**:    mean_R(bad)={fmt_r(train_verdict.mean_bad)} (n={train_verdict.n_bad})   "
        f"mean_R(rest)={fmt_r(train_verdict.mean_rest)} (n={train_verdict.n_rest})   "
        f"diff={fmt_r(train_verdict.diff)}"
    )
    lines.append(
        f"- **Validate**: mean_R(bad)={fmt_r(val_verdict.mean_bad)} (n={val_verdict.n_bad})   "
        f"mean_R(rest)={fmt_r(val_verdict.mean_rest)} (n={val_verdict.n_rest})   "
        f"diff={fmt_r(val_verdict.diff)}"
    )
    lines.append("")
    overall_holds = train_verdict.holds and val_verdict.holds
    if overall_holds:
        lines.append("**Verdict: HOLDS** (diff < -0.10R AND n>=20 on BOTH sides).")
    else:
        why = []
        if not train_verdict.holds:
            why.append(f"Train fails: {train_verdict.reason or 'unknown'}")
        if not val_verdict.holds:
            why.append(f"Validate fails: {val_verdict.reason or 'unknown'}")
        lines.append(f"**Verdict: DOES NOT HOLD.** " + " | ".join(why))
    lines.append("")
    return "\n".join(lines), {
        "train": train_verdict,
        "validate": val_verdict,
        "overall_holds": overall_holds,
    }


# ---------- Section 5 — Projected impact ----------

def _apply_rule(sub: pd.DataFrame, predicate) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Returns (kept, killed) on rows of ``sub`` where ``predicate(row)`` is True ->
    killed (i.e. avoid trading)."""
    is_killed = sub.apply(predicate, axis=1)
    return sub[~is_killed].copy(), sub[is_killed].copy()


def _bad_zone_predicate_buckets(row) -> bool:
    bad_lo, bad_hi = BAD_ZONE_BUCKETS_1IDX
    change_pct = float(row["spy_change_today_at_fire"]) * 100.0
    b1 = bucket_index_0(change_pct) + 1
    return b1 in (bad_lo, bad_hi)


def _bad_zone_predicate_narrow(row) -> bool:
    change_pct = float(row["spy_change_today_at_fire"]) * 100.0
    lo, hi = NARROW_BAD_ZONE_PCT
    return lo <= change_pct <= hi


def _impact_block(sub: pd.DataFrame, predicate, label: str) -> tuple[str, dict]:
    if sub.empty or "realized_r_final" not in sub.columns:
        stub = (
            f"### {label}\n\n"
            "_No rows with SPY context — impact block skipped._\n"
        )
        return stub, {}
    pre_rs = sub["realized_r_final"].tolist()
    pre_st = r_stats(pre_rs)
    kept, killed = _apply_rule(sub, predicate)
    post_st = r_stats(kept["realized_r_final"].tolist())
    killed_st = r_stats(killed["realized_r_final"].tolist())

    lift = None
    if pre_st["mean_R"] is not None and post_st["mean_R"] is not None:
        lift = post_st["mean_R"] - pre_st["mean_R"]
    vol_cut = (killed_st["n"] / pre_st["n"]) if pre_st["n"] else 0.0
    r_saved = -killed_st["total_R"]

    delta_n = post_st["n"] - pre_st["n"]
    delta_total = (post_st["total_R"] - pre_st["total_R"]) if post_st["total_R"] is not None else None
    delta_winpct = None
    if pre_st["win_rate"] is not None and post_st["win_rate"] is not None:
        delta_winpct = (post_st["win_rate"] - pre_st["win_rate"]) * 100

    lines = [f"### {label}", ""]
    lines.append("| Metric | Pre-rule | Post-rule | Delta |")
    lines.append("|---|---:|---:|---:|")
    lines.append(f"| n | {pre_st['n']} | {post_st['n']} | {delta_n:+d} |")
    lines.append(
        f"| total_R | {fmt_r(pre_st['total_R'])} | {fmt_r(post_st['total_R'])} | "
        f"{fmt_r(delta_total)} |"
    )
    lines.append(
        f"| mean_R  | {fmt_r(pre_st['mean_R'])}  | {fmt_r(post_st['mean_R'])}  | "
        f"{fmt_r(lift)} (lift) |"
    )
    lines.append(
        f"| win%    | {fmt_pct(pre_st['win_rate'])} | {fmt_pct(post_st['win_rate'])} | "
        f"{f'{delta_winpct:+.0f} pp' if delta_winpct is not None else '-'} |"
    )
    lines.append(f"| volume cut | - | - | -{vol_cut*100:.1f}% |")
    lines.append("")
    lines.append(
        f"Killed: n={killed_st['n']}, total_R={fmt_r(killed_st['total_R'])}, "
        f"mean_R={fmt_r(killed_st['mean_R'])}."
    )
    lines.append(
        f"**Cumulative R you avoid losing by skipping the bad zone: "
        f"{r_saved:+.2f}R** (= -sum(R) of killed alerts)."
    )
    lines.append("")
    return "\n".join(lines), {
        "pre": pre_st, "post": post_st, "killed": killed_st,
        "lift": lift, "vol_cut": vol_cut, "r_saved": r_saved,
    }


def section_5(df: pd.DataFrame) -> tuple[str, dict]:
    if ACTIVE_SETUP and ACTIVE_SETUP != SETUP8_LONG:
        stub = (
            "## Section 5 — Projected impact of avoidance rule\n\n"
            "_Skipped: avoidance rule applies to Setup 8 LONG only._\n"
        )
        return stub, {}
    sub = _setup8_long_resolved_with_spy(df)
    lines = ["## Section 5 — Projected impact of avoidance rule", ""]
    block_md, block_data = _impact_block(
        sub, _bad_zone_predicate_buckets,
        f"Bucket rule (SPY in [-0.75%, +0.25%], i.e. buckets {BAD_ZONE_BUCKETS_1IDX[0]}+{BAD_ZONE_BUCKETS_1IDX[1]})"
    )
    lines.append(block_md)
    return "\n".join(lines), block_data


# ---------- Section 6 — Setup 7 per-alert table + CSV ----------

def section_6(df: pd.DataFrame, log_index: dict, out_csv: Path) -> tuple[str, dict]:
    sub = df[df["setup_id_canonical"] == SETUP7].copy()
    sub = sub.sort_values("fire_ts")

    rows: list[dict] = []
    for _, r in sub.iterrows():
        extras = lookup_alert_extras(log_index, r["ticker"], r["fire_ts"])
        rows.append({
            "date": r["date_et"],
            "time": r["time_et"],
            "ticker": r["ticker"],
            "entry": _to_float(r.get("entry")),
            "realized_R": _to_float(r.get("realized_r_final")),
            "gap_pct": extras.get("gap_pct"),
            "atr_daily": extras.get("daily_atr"),
            "mfe_R": _to_float(r.get("mfe_r")),
            "mae_R": _to_float(r.get("mae_r")),
        })

    # Write CSV (machine-readable; matches the markdown table column order).
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["date", "time", "ticker", "entry", "realized_R",
                        "gap_pct", "atr_daily", "mfe_R", "mae_R"],
        )
        w.writeheader()
        for row in rows:
            w.writerow(row)

    lines = ["## Section 6 — Setup 7 (Exhaustion Gap Short) per-alert table", ""]
    lines.append(f"Total Setup 7 alerts: **{len(rows)}**.")
    lines.append("")
    if not rows:
        lines.append("_No Setup 7 alerts in the sample._")
        lines.append("")
        return "\n".join(lines), {"n": 0, "stats": r_stats([]), "by_gap_bucket": {}}

    lines.append("| date | time | ticker | entry | realized_R | gap_pct | atr_daily | mfe_R | mae_R |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|")
    for row in rows:
        gap_s = f"{row['gap_pct']:+.1f}%" if row["gap_pct"] is not None else "-"
        atr_s = f"{row['atr_daily']:.2f}" if row["atr_daily"] is not None else "-"
        entry_s = f"{row['entry']:.2f}" if row["entry"] is not None else "-"
        lines.append(
            f"| {row['date']} | {row['time']} | {row['ticker']} | {entry_s} | "
            f"{fmt_r(row['realized_R'])} | {gap_s} | {atr_s} | "
            f"{fmt_r(row['mfe_R'])} | {fmt_r(row['mae_R'])} |"
        )
    lines.append("")

    rs = [r["realized_R"] for r in rows if r["realized_R"] is not None]
    st = r_stats(rs)
    lines.append(
        f"**Aggregate:** n={st['n']}, win%={fmt_pct(st['win_rate'])}, "
        f"mean_R={fmt_r(st['mean_R'])}, median_R={fmt_r(st['median_R'])}."
    )
    lines.append("")

    by_gap_bucket: dict[str, dict] = {}
    if st["n"] >= 10:
        edges = [(None, 5.0, "<=5%"), (5.0, 10.0, "5-10%"),
                 (10.0, 20.0, "10-20%"), (20.0, None, ">20%")]
        lines.append("**By gap_pct bucket (n>=10 only):**")
        lines.append("")
        lines.append("| gap_pct | n | mean_R | median_R |")
        lines.append("|---|---:|---:|---:|")
        for lo, hi, label in edges:
            bucket_rs = []
            for row in rows:
                gp = row["gap_pct"]
                if gp is None or row["realized_R"] is None:
                    continue
                gp_abs = abs(gp)
                if lo is not None and gp_abs <= lo:
                    continue
                if hi is not None and gp_abs > hi:
                    continue
                bucket_rs.append(row["realized_R"])
            bst = r_stats(bucket_rs)
            by_gap_bucket[label] = bst
            lines.append(
                f"| {label} | {bst['n']} | {fmt_r(bst['mean_R'])} | "
                f"{fmt_r(bst['median_R'])} |"
            )
        lines.append("")
    else:
        lines.append("_n<10, skipping gap_pct sub-buckets._")
        lines.append("")
    lines.append(f"_Per-alert CSV: `{out_csv.as_posix()}`._")
    lines.append("")
    return "\n".join(lines), {"n": st["n"], "stats": st, "by_gap_bucket": by_gap_bucket}


# ---------- Section 7 — Cross-check vs 7-day chat sample ----------

def section_7(df: pd.DataFrame) -> tuple[str, dict]:
    if ACTIVE_SETUP and ACTIVE_SETUP != SETUP8_LONG:
        return (
            "## Section 7 — Cross-check vs 7-day chat sample\n\n"
            "_Skipped: 7-day cross-check is Setup 8 LONG only._\n",
            {},
        )
    sub = _setup8_long_resolved_with_spy(df)
    sub = sub[sub["date_et"].isin(CROSS_CHECK_DATES)]
    by_bucket = _bucketize(sub)

    lines = ["## Section 7 — Cross-check vs 7-day chat sample", ""]
    lines.append("Restricted to the 7 dates already analyzed in the prior chat thread:")
    lines.append("")
    for d in CROSS_CHECK_DATES:
        lines.append(f"- {d}")
    lines.append("")
    lines.append(f"7-day-subset Setup 8 LONG sample: n = **{len(sub)}**.")
    lines.append("")
    lines.append(_bucket_table(by_bucket))
    lines.append("")
    lines.append(
        "_Note: prior chat-sample bucket numbers are not persisted as a "
        "reference file. Compare visually against the prior chat thread; "
        "flag any bucket whose mean_R differs by more than 0.15R as either "
        "a chat-sample parsing error or a yfinance/Polygon SPY-data disagreement._"
    )
    lines.append("")
    return "\n".join(lines), {"n": len(sub), "by_bucket": {b1: r_stats(rs) for b1, rs in by_bucket.items()}}


# ---------- Section 8 — Open questions surfaced ----------

def section_8(df: pd.DataFrame) -> tuple[str, dict]:
    lines = ["## Section 8 — Open questions surfaced", ""]
    sid = _active_setup_id()
    sub = _setup_resolved_with_spy(df, sid)
    bad_lo, bad_hi = BAD_ZONE_BUCKETS_1IDX

    # 1. Time-of-day patterns in bad zone
    def _bucket_b1(row) -> int:
        return bucket_index_0(float(row["spy_change_today_at_fire"]) * 100.0) + 1

    sub2 = sub.copy()
    sub2["__b1"] = sub2.apply(_bucket_b1, axis=1)
    bad = sub2[sub2["__b1"].isin([bad_lo, bad_hi])].copy()
    bad["__hour"] = bad["fire_ts"].dt.hour + bad["fire_ts"].dt.minute / 60.0

    tod_slices = [
        ("before 11:30 ET", bad[bad["__hour"] < 11.5]),
        ("11:30 - 13:30 ET", bad[(bad["__hour"] >= 11.5) & (bad["__hour"] < 13.5)]),
        ("after 13:30 ET", bad[bad["__hour"] >= 13.5]),
    ]
    lines.append("**1. Time-of-day pattern within the bad zone:**")
    lines.append("")
    lines.append("| slice | n | mean_R |")
    lines.append("|---|---:|---:|")
    tod_results = {}
    for label, slc in tod_slices:
        st = r_stats(slc["realized_r_final"].tolist())
        tod_results[label] = st
        lines.append(f"| {label} | {st['n']} | {fmt_r(st['mean_R'])} |")
    lines.append("")

    # 2. Single-date dominance: top 3 dates by sum of negative R in bad zone.
    lines.append("**2. Single-date dominance in bad-zone losses (top 3 by sum of negative R):**")
    lines.append("")
    bad_losses = bad[bad["realized_r_final"] < 0]
    by_date_neg = bad_losses.groupby("date_et")["realized_r_final"].agg(["sum", "count"])
    top3 = by_date_neg.sort_values("sum").head(3)
    date_dom = []
    if top3.empty:
        lines.append("_No losing bad-zone alerts in the sample._")
    else:
        lines.append("| date | sum_neg_R | n_neg |")
        lines.append("|---|---:|---:|")
        for d, row in top3.iterrows():
            lines.append(f"| {d} | {row['sum']:+.2f}R | {int(row['count'])} |")
            date_dom.append({"date": d, "sum_neg_R": float(row["sum"]), "n_neg": int(row["count"])})
    lines.append("")

    # 3. Bucket 5 standalone (+0.75..+1.5%) — full / train / validate
    train_dates, validate_dates = _chronological_split(sub)
    bucket5 = sub[sub.apply(_bucket_b1, axis=1) == 5]
    bucket5_train = bucket5[bucket5["date_et"].isin(train_dates)]
    bucket5_val = bucket5[bucket5["date_et"].isin(validate_dates)]
    st_full = r_stats(bucket5["realized_r_final"].tolist())
    st_train = r_stats(bucket5_train["realized_r_final"].tolist())
    st_val = r_stats(bucket5_val["realized_r_final"].tolist())
    lines.append("**3. Setup 8 LONG bucket 5 (+0.75%..+1.5%) — still the high-edge regime?**")
    lines.append("")
    lines.append("| slice | n | mean_R |")
    lines.append("|---|---:|---:|")
    lines.append(f"| full   | {st_full['n']} | {fmt_r(st_full['mean_R'])} |")
    lines.append(f"| train  | {st_train['n']} | {fmt_r(st_train['mean_R'])} |")
    lines.append(f"| validate | {st_val['n']} | {fmt_r(st_val['mean_R'])} |")
    lines.append("")

    # 4. Setup 12 by SPY regime
    s12 = df[
        (df["setup_id_canonical"] == SETUP12)
        & df["realized_r_final"].notna()
        & df["spy_change_today_at_fire"].notna()
    ]
    lines.append(f"**4. Setup 12 ({SETUP12}) by SPY regime (n_total={len(s12)}):**")
    lines.append("")
    s12_alive = False
    if len(s12) >= 10:
        s12_buckets = _bucketize(s12)
        lines.append(_bucket_table(s12_buckets))
        lines.append("")
        for b1, rs in s12_buckets.items():
            st = r_stats(rs)
            if st["n"] >= 10 and st["mean_R"] is not None and st["mean_R"] >= 0.10:
                s12_alive = True
                break
        verdict = ("still has a regime worth investigating"
                   if s12_alive else "no regime, likely dead")
        lines.append(f"_Verdict: {verdict} (rule: any bucket with n>=10 AND mean_R>=+0.10R = alive)._")
    else:
        lines.append("_n_total < 10, skipping the regime breakdown for Setup 12._")
    lines.append("")

    return "\n".join(lines), {
        "tod": tod_results,
        "date_dominance": date_dom,
        "bucket5": {"full": st_full, "train": st_train, "validate": st_val},
        "setup12_alive": s12_alive,
        "setup12_n": len(s12),
    }


# ---------- Section 9 — Recommendation ----------

def section_9(df: pd.DataFrame, s3: dict, s4: dict, s5: dict, s2: dict) -> tuple[str, dict]:
    sub = _setup8_long_resolved_with_spy(df)

    # Option A: original [-0.75, +0.25] bucket-based rule.
    bad_n = s3["bad_zone"]["n"]
    lift_a = s5["lift"]
    holds_a = s4["overall_holds"]
    rec_a = bool(holds_a) and (lift_a is not None and lift_a >= 0.05) and (bad_n >= 30)

    # Option B: narrower [-0.5, 0.0].
    def narrow_verdict(side_sub: pd.DataFrame) -> SideVerdict:
        bad = side_sub[side_sub.apply(_bad_zone_predicate_narrow, axis=1)]
        rest = side_sub[~side_sub.apply(_bad_zone_predicate_narrow, axis=1)]
        bad_st = r_stats(bad["realized_r_final"].tolist())
        rest_st = r_stats(rest["realized_r_final"].tolist())
        diff = None
        holds = False
        reason = ""
        if bad_st["mean_R"] is not None and rest_st["mean_R"] is not None:
            diff = bad_st["mean_R"] - rest_st["mean_R"]
            cond_diff = diff < -0.10
            cond_n_bad = bad_st["n"] >= 20
            cond_n_rest = rest_st["n"] >= 20
            holds = cond_diff and cond_n_bad and cond_n_rest
            if not holds:
                failed = []
                if not cond_diff:
                    failed.append(f"diff {diff:+.2f}R not < -0.10R")
                if not cond_n_bad:
                    failed.append(f"n_bad={bad_st['n']} < 20")
                if not cond_n_rest:
                    failed.append(f"n_rest={rest_st['n']} < 20")
                reason = "; ".join(failed)
        else:
            reason = "insufficient data"
        return SideVerdict(
            name="narrow",
            n_bad=bad_st["n"], n_rest=rest_st["n"],
            mean_bad=bad_st["mean_R"], mean_rest=rest_st["mean_R"],
            diff=diff, holds=holds, reason=reason,
        )

    train_dates_n, validate_dates_n = _chronological_split(sub)
    nv_train = narrow_verdict(sub[sub["date_et"].isin(train_dates_n)])
    nv_val = narrow_verdict(sub[sub["date_et"].isin(validate_dates_n)])
    holds_b = nv_train.holds and nv_val.holds

    narrow_full = sub[sub.apply(_bad_zone_predicate_narrow, axis=1)]
    narrow_n = len(narrow_full)
    _, impact_b = _impact_block(sub, _bad_zone_predicate_narrow, "(internal)")
    lift_b = impact_b["lift"]
    rec_b = bool(holds_b) and (lift_b is not None and lift_b >= 0.05) and (narrow_n >= 30)

    setup8_overall = s2.get(SETUP8_LONG, {})
    full_mean_r = setup8_overall.get("mean_R")

    # Recommendation logic
    if rec_a:
        rec = "A"
    elif rec_b:
        rec = "B"
    else:
        rec = "C"

    lines = ["## Section 9 — Recommendation", ""]
    paragraph_parts: list[str] = []

    if rec == "A":
        paragraph_parts.append(
            f"Verdict held on both train and validate "
            f"(train diff {fmt_r(s4['train'].diff)}, validate diff {fmt_r(s4['validate'].diff)}); "
            f"lift on the full sample is {fmt_r(lift_a)}; bad-zone n = {bad_n}."
        )
        paragraph_parts.append(
            "All three gates are met: skip Setup 8 LONG when SPY change at fire is in "
            "[-0.75%, +0.25%] relative to prior session close."
        )
        diff_sketch = (
            "Diff sketch (NOT applied — read-only analysis):\n"
            "- alert_consolidator.py: in the Setup 8 LONG admit path, compute "
            "  spy_change_today_at_fire = (spy_close_at_fire - spy_prior_close) / spy_prior_close\n"
            "- if -0.0075 <= spy_change_today_at_fire <= 0.0025: route to watch / drop\n"
            "- requires the live system to expose intraday SPY context to the consolidator "
            "  (regime_classifier already tracks spy_intraday_pct_change)."
        )
    elif rec == "B":
        paragraph_parts.append(
            f"Original range [-0.75%, +0.25%] did NOT clear all three gates "
            f"(train holds={s4['train'].holds}, validate holds={s4['validate'].holds}, "
            f"lift={fmt_r(lift_a)}, n={bad_n}). "
            f"The narrower range [-0.5%, 0.0%] does: "
            f"train diff {fmt_r(nv_train.diff)}, validate diff {fmt_r(nv_val.diff)}, "
            f"lift {fmt_r(lift_b)}, n={narrow_n}."
        )
        paragraph_parts.append(
            "Ship the avoidance rule with the narrower window. "
            "Note: temptation to fine-tune further is the overfit cycle — do not."
        )
        diff_sketch = (
            "Diff sketch (NOT applied — read-only analysis):\n"
            "- as Option A, but with threshold range -0.0050 <= spy_change <= 0.0000."
        )
    else:
        reasons: list[str] = []
        if not s4["overall_holds"]:
            reasons.append(
                f"Train/Validate split does NOT hold for the original range "
                f"(train holds={s4['train'].holds}: {s4['train'].reason}; "
                f"validate holds={s4['validate'].holds}: {s4['validate'].reason})."
            )
        if lift_a is None or lift_a < 0.05:
            reasons.append(f"Lift on full sample is {fmt_r(lift_a)} (< +0.05R required).")
        if bad_n < 30:
            reasons.append(f"Bad-zone n = {bad_n} (< 30 required).")
        if not rec_b:
            reasons.append(
                f"Narrower [-0.5%, 0.0%] range also fails "
                f"(train holds={nv_train.holds}, validate holds={nv_val.holds}, "
                f"lift={fmt_r(lift_b)}, n={narrow_n})."
            )
        paragraph_parts.append(" ".join(reasons))
        paragraph_parts.append(
            f"Setup 8 LONG full-month mean_R = {fmt_r(full_mean_r)}. "
            "More data or a different feature is required. Specifically: "
            "(a) more trading days under varied SPY regimes, "
            "(b) try a sector-momentum feature (XLE/XLK relative strength) instead of broad SPY, "
            "(c) revisit whether Setup 7 should be the priority and Setup 8 LONG is dead."
        )
        diff_sketch = "no diff needed — analysis only, do not ship."

    lines.append(f"**Recommendation: {rec}.** "
                 + ("Ship the avoidance rule." if rec in ("A", "B") else "Do not ship the avoidance rule yet."))
    lines.append("")
    lines.append(" ".join(paragraph_parts))
    lines.append("")
    lines.append("```")
    lines.append(diff_sketch)
    lines.append("```")
    lines.append("")

    return "\n".join(lines), {
        "rec": rec,
        "rec_a_eligible": rec_a,
        "rec_b_eligible": rec_b,
        "narrow_train": nv_train,
        "narrow_val": nv_val,
        "narrow_lift": lift_b,
        "narrow_n": narrow_n,
    }


# ---------- Orchestrator ----------

def main():
    global ACTIVE_SETUP, SKIP_SECTION9, REPORT_LABEL

    p = argparse.ArgumentParser(description="30-day full-month Setup Sniper audit")
    p.add_argument("--outcomes", default="outcomes_with_spy.csv",
                   help="Path to outcomes_with_spy.csv (from scripts/spy_regime_analysis.py --out)")
    p.add_argument("--alerts-log", default="alerts.log",
                   help="Path to alerts.log or six_month_alerts.jsonl (Setup 7 enrichment)")
    p.add_argument("--out-dir", default="analysis",
                   help="Directory for the markdown report + setup7_alerts.csv")
    p.add_argument(
        "--setup",
        default=None,
        help="Canonical setup_id filter (e.g. ORH_VWAP_9EMA_LONG)",
    )
    p.add_argument(
        "--label",
        default="30day",
        help="Report label prefix (e.g. 6-month)",
    )
    p.add_argument(
        "--skip-section9",
        action="store_true",
        help="Omit Section 9 avoidance-rule recommendation",
    )
    args = p.parse_args()

    if args.setup:
        ACTIVE_SETUP = canonical_sid(args.setup)
    REPORT_LABEL = args.label
    SKIP_SECTION9 = args.skip_section9 or ("6-month" in args.label.lower())

    outcomes_path = Path(args.outcomes)
    alerts_log_path = Path(args.alerts_log)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"Loading outcomes from {outcomes_path}...", file=sys.stderr)
    df = load_outcomes(outcomes_path)
    print(f"  loaded {len(df)} rows", file=sys.stderr)

    if ACTIVE_SETUP:
        df = df[df["setup_id_canonical"] == ACTIVE_SETUP].copy()
        print(f"  filtered to {ACTIVE_SETUP}: {len(df)} rows", file=sys.stderr)

    assert_scoring_completeness(df)

    print(f"Indexing alerts.log from {alerts_log_path}...", file=sys.stderr)
    log_index = build_alerts_log_index(alerts_log_path)
    print(f"  indexed {len(log_index)} alerts.log records", file=sys.stderr)

    setup7_csv = out_dir / "setup7_alerts.csv"

    s1_md, s1 = section_1(df)
    s2_md, s2 = section_2(df)
    s3_md, s3 = section_3(df)
    s4_md, s4 = section_4(df)
    s5_md, s5 = section_5(df)
    if ACTIVE_SETUP == SETUP7 or ACTIVE_SETUP is None:
        s6_md, s6 = section_6(df, log_index, setup7_csv)
    else:
        s6_md, s6 = "_Setup 7 section skipped (not active setup)._\n", {}
    s7_md, s7 = section_7(df)
    s8_md, s8 = section_8(df)
    if SKIP_SECTION9:
        s9_md = (
            "## Section 9 — Recommendation\n\n"
            "_Skipped for 6-month audit: avoidance rule not re-derived "
            "(audit discipline — see MASTER.md §10)._\n"
        )
        s9 = {"rec": "skipped"}
    else:
        s9_md, s9 = section_9(df, s3, s4, s5, s2)

    today = dt.date.today().isoformat()
    setup_suffix = f"_{ACTIVE_SETUP}" if ACTIVE_SETUP else ""
    md_path = out_dir / f"{REPORT_LABEL}_lookback{setup_suffix}_{today}.md"
    title = f"{REPORT_LABEL} Setup Sniper Lookback — {ACTIVE_SETUP or 'all setups'} — {today}"
    header = (
        f"# {title}\n\n"
        f"_Generated by `analysis/run_30day_lookback.py` from "
        f"`{outcomes_path.as_posix()}` + `{alerts_log_path.as_posix()}`._\n\n"
        f"---\n\n"
    )
    body = "\n".join([s1_md, s2_md, s3_md, s4_md, s5_md, s6_md, s7_md, s8_md, s9_md])
    md_path.write_text(header + body, encoding="utf-8")

    print("\n=== Section 1 summary ===\n")
    print(s1_md)
    if not SKIP_SECTION9:
        one_liner = {
            "A": "Recommendation A — ship the avoidance rule (SPY in [-0.75%, +0.25%]).",
            "B": "Recommendation B — ship with narrower SPY window [-0.5%, 0.0%].",
            "C": "Recommendation C — do not ship; need more data or a different feature.",
        }[s9["rec"]]
        print("\n=== Section 9 recommendation ===\n")
        print(s9_md)
        print(one_liner)
    print(f"\nReport written to {md_path.as_posix()}")
    if ACTIVE_SETUP in (None, SETUP7):
        print(f"Setup 7 CSV written to {setup7_csv.as_posix()}")


if __name__ == "__main__":
    main()
