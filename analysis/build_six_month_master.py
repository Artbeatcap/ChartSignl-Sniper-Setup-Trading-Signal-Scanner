"""
build_six_month_master.py — Synthesize 6-month MASTER.md (§1–§10).

Usage:
    python analysis/build_six_month_master.py \\
        --spy-csv analysis/six_month_with_spy.csv \\
        --feasibility analysis/six_month/feasibility.json
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import defaultdict
from pathlib import Path

import pandas as pd

ET = "America/New_York"
SPY_EDGES = [-0.75, -0.25, 0.25, 0.75, 1.5]
SETUPS = [
    "EXHAUSTION_GAP_SHORT",
    "ORH_VWAP_9EMA_LONG",
    "ORL_VWAP_9EMA",
    "DAILY_9EMA_PULLBACK_LONG",
]
BASELINE_30D = {
    "EXHAUSTION_GAP_SHORT": {"mean_R": -0.14, "note": "n=149 production"},
    "ORH_VWAP_9EMA_LONG": {"mean_R": 0.08, "note": "median +0.08R, n=673 intraday"},
    "ORL_VWAP_9EMA": {"mean_R": -0.18, "note": "n=114"},
    "DAILY_9EMA_PULLBACK_LONG": {"mean_R": -0.09, "note": "n=56"},
}
WIN_R = 0.05
MIN_RISK = 0.05
MAX_ABS_R = 5.0


def bucket_idx(pct: float) -> int:
    for i, e in enumerate(SPY_EDGES):
        if pct <= e:
            return i
    return len(SPY_EDGES)


def fmt_r(v: float | None) -> str:
    return f"{v:+.2f}" if v is not None else "-"


def bucket_label(i: int) -> str:
    if i == 0:
        return f"<= {SPY_EDGES[0]:+.2f}%"
    if i == len(SPY_EDGES):
        return f"> {SPY_EDGES[-1]:+.2f}%"
    return f"{SPY_EDGES[i-1]:+.2f}% to {SPY_EDGES[i]:+.2f}%"


def r_stats(rs: list[float]) -> dict:
    rs = [r for r in rs if r is not None and not math.isnan(r)]
    if not rs:
        return {"n": 0, "mean": None, "median": None, "win_rate": None}
    return {
        "n": len(rs),
        "mean": statistics.mean(rs),
        "median": statistics.median(rs),
        "win_rate": sum(1 for r in rs if r > WIN_R) / len(rs),
    }


def verdict_filter(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    sub = df.copy()
    sub["risk"] = (sub["entry"].astype(float) - sub["stop"].astype(float)).abs()
    excl = sub[
        (sub["risk"] < MIN_RISK)
        | (sub["realized_r_final"].abs() > MAX_ABS_R)
    ]
    kept = sub[~sub.index.isin(excl.index)]
    return kept, len(excl)


def load_df(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["fire_ts"] = pd.to_datetime(
        df["fire_ts"], format="ISO8601", utc=True, errors="coerce"
    )
    df = df[df["fire_ts"].notna()].copy()
    df["fire_ts"] = df["fire_ts"].dt.tz_convert(ET)
    df["date_et"] = df["fire_ts"].dt.strftime("%Y-%m-%d")
    df["setup_id_canonical"] = df["setup_id"].astype(str).str.upper()
    df["spy_pct"] = df["spy_change_today_at_fire"].astype(float) * 100
    return df


def train_val_dates(dates: list[str]) -> tuple[list[str], list[str]]:
    u = sorted(set(dates))
    cut = len(u) // 2
    return u[:cut], u[cut:]


def regime_holds_ship(train_rs: list[float], val_rs: list[float]) -> bool:
    st_tr, st_va = r_stats(train_rs), r_stats(val_rs)
    return (
        st_tr["n"] >= 100
        and st_va["n"] >= 100
        and st_tr["mean"] is not None
        and st_va["mean"] is not None
        and st_tr["median"] is not None
        and st_va["median"] is not None
        and st_tr["mean"] >= 0.10
        and st_va["mean"] >= 0.10
        and st_tr["median"] >= 0.05
        and st_va["median"] >= 0.05
    )


def per_setup_verdict(sub: pd.DataFrame) -> str:
    rs = sub["realized_r_final"].dropna().tolist()
    st = r_stats(rs)
    if st["n"] == 0:
        return "NO_DATA"
    if st["mean"] is not None and st["mean"] < -0.10:
        return "NEGATIVE"
    if (
        st["mean"] is not None
        and st["mean"] >= 0.15
        and st["median"] is not None
        and st["median"] >= 0.05
    ):
        dates = sub["date_et"].unique().tolist()
        tr_d, va_d = train_val_dates(dates)
        for b in range(len(SPY_EDGES) + 1):
            tr_rs = sub[
                (sub["date_et"].isin(tr_d))
                & (sub["spy_pct"].map(bucket_idx) == b)
            ]["realized_r_final"].tolist()
            va_rs = sub[
                (sub["date_et"].isin(va_d))
                & (sub["spy_pct"].map(bucket_idx) == b)
            ]["realized_r_final"].tolist()
            if regime_holds_ship(tr_rs, va_rs):
                return "SHIP"
    # PARTIAL: exactly one bucket passes train+val n>=100 mean>=0.10
    dates = sub["date_et"].unique().tolist()
    tr_d, va_d = train_val_dates(dates)
    passing = []
    for b in range(len(SPY_EDGES) + 1):
        tr_rs = sub[
            (sub["date_et"].isin(tr_d)) & (sub["spy_pct"].map(bucket_idx) == b)
        ]["realized_r_final"].tolist()
        va_rs = sub[
            (sub["date_et"].isin(va_d)) & (sub["spy_pct"].map(bucket_idx) == b)
        ]["realized_r_final"].tolist()
        st_tr, st_va = r_stats(tr_rs), r_stats(va_rs)
        if (
            st_tr["n"] >= 100
            and st_va["n"] >= 100
            and st_tr["mean"] is not None
            and st_va["mean"] is not None
            and st_tr["mean"] >= 0.10
            and st_va["mean"] >= 0.10
        ):
            passing.append(b)
    if len(passing) == 1 and st["mean"] is not None and st["mean"] < 0.15:
        return "PARTIAL_REGIME"
    if st["mean"] is not None and -0.05 <= st["mean"] < 0.15:
        return "NO_EDGE"
    if st["mean"] is not None and st["mean"] >= 0.15:
        return "NO_EDGE"  # mean ok but no regime hold
    return "NO_EDGE"


def gap_bucket(gap: float) -> str:
    g = abs(gap)
    if g <= 5:
        return "<=5%"
    if g <= 10:
        return "5-10%"
    if g <= 20:
        return "10-20%"
    return ">20%"


def tod_bucket(hour: float) -> str:
    if hour < 11.5:
        return "09:30-11:30"
    if hour < 13.5:
        return "11:30-13:30"
    return "13:30-16:00"


def section8_search(df: pd.DataFrame, alerts_path: Path) -> list[dict]:
    """setup × regime × gap (S7) × 30m TOD — any cell meeting SHIP thresholds."""
    hits: list[dict] = []
    gap_idx: dict[tuple[str, str], float] = {}
    if alerts_path.exists():
        with alerts_path.open(encoding="utf-8") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except json.JSONDecodeError:
                    continue
                ts = o.get("timestamp", "")[:16]
                gap_idx[(o.get("ticker", "").upper(), ts)] = (
                    (o.get("levels") or {}).get("gap_pct")
                )

    resolved = df[df["realized_r_final"].notna() & df["spy_change_today_at_fire"].notna()].copy()
    resolved, _ = verdict_filter(resolved)
    dates = resolved["date_et"].unique().tolist()
    tr_d, va_d = train_val_dates(dates)

    for sid in SETUPS:
        base = resolved[resolved["setup_id_canonical"] == sid]
        if base.empty:
            continue
        for b in range(len(SPY_EDGES) + 1):
            for gb in ["<=5%", "5-10%", "10-20%", ">20%"]:
                for tod in ["09:30-11:30", "11:30-13:30", "13:30-16:00"]:
                    cell = base[base["spy_pct"].map(bucket_idx) == b].copy()
                    if cell.empty:
                        continue
                    if sid == "EXHAUSTION_GAP_SHORT":
                        cell["gap_pct"] = cell.apply(
                            lambda r: gap_idx.get(
                                (
                                    r["ticker"],
                                    pd.Timestamp(r["fire_ts"]).strftime("%Y-%m-%dT%H:%M"),
                                )
                            ),
                            axis=1,
                        )
                        cell = cell[cell["gap_pct"].notna()]
                        cell = cell[cell["gap_pct"].map(lambda g: gap_bucket(float(g)) == gb)]
                    else:
                        if gb != "<=5%":
                            continue
                    cell["hod"] = cell["fire_ts"].dt.hour + cell["fire_ts"].dt.minute / 60
                    cell = cell[cell["hod"].map(tod_bucket) == tod]
                    if len(cell) < 30:
                        continue
                    tr_rs = cell[cell["date_et"].isin(tr_d)]["realized_r_final"].tolist()
                    va_rs = cell[cell["date_et"].isin(va_d)]["realized_r_final"].tolist()
                    st = r_stats(cell["realized_r_final"].tolist())
                    if (
                        st["mean"] is not None
                        and st["mean"] >= 0.15
                        and st["median"] is not None
                        and st["median"] >= 0.05
                        and regime_holds_ship(tr_rs, va_rs)
                    ):
                        hits.append({
                            "setup": sid,
                            "spy_bucket": bucket_label(b),
                            "gap": gb if sid == "EXHAUSTION_GAP_SHORT" else "n/a",
                            "tod": tod,
                            "n": st["n"],
                            "mean_R": st["mean"],
                            "median_R": st["median"],
                        })
    return hits


def load_data_source(feas: dict, df: pd.DataFrame, path: Path | None) -> dict:
    ds: dict = {}
    if path and path.exists():
        ds = json.loads(path.read_text(encoding="utf-8"))
    elif feas.get("data_source"):
        ds = feas["data_source"]
    dates = sorted(df["date_et"].unique()) if "date_et" in df.columns else []
    ds.setdefault("trading_days", len(dates))
    if dates:
        ds.setdefault("date_from", dates[0])
        ds.setdefault("date_to", dates[-1])
    ds.setdefault("source", "unknown")
    ds.setdefault("calendar_days_requested", 180)
    return ds


def is_slack_six_month(ds: dict) -> bool:
    return ds.get("source") == "slack"


def master_title(ds: dict) -> str:
    if is_slack_six_month(ds):
        return "# 6-Month Setup Sniper Backtest — MASTER"
    td = ds.get("trading_days", "?")
    return f"# Setup Sniper Audit — MASTER (~{td}d VPS log replay, NOT 6-month)"


def scale_phrase(ds: dict) -> str:
    if is_slack_six_month(ds):
        return "at 6-month scale"
    td = ds.get("trading_days", "?")
    return f"on this ~{td}-trading-day VPS log sample (not a 6-month Slack audit)"


def global_recommendation(verdicts: dict[str, str], ds: dict) -> str:
    ship = [s for s, v in verdicts.items() if v == "SHIP"]
    partial = [s for s, v in verdicts.items() if v == "PARTIAL_REGIME"]
    neg = sum(1 for v in verdicts.values() if v == "NEGATIVE")
    scale = scale_phrase(ds)

    if ship:
        s = ship[0]
        return (
            f'Recommendation: SHIP {s}, regime gate per §3 bucket table, '
            f"10% sizing, 200-trade live confirmation horizon ({scale})."
        )
    if partial:
        s = partial[0]
        return (
            f"Recommendation: PARTIAL_REGIME SHIP — {s} in regime per §3 only. "
            f"5% sizing. Drop if 100 live trades come back <0R ({scale})."
        )
    if neg >= 2:
        return (
            "Recommendation: NEGATIVE_DEFINITIVE. The current scanner set has "
            f"measurable negative expectancy ({scale}). Archive and rebuild."
        )
    proviso = ""
    if not is_slack_six_month(ds):
        proviso = (
            " Provisional on VPS log replay — consistent with prior ~30d rounds; "
            "run Slack Track 1 (180d) for definitive 6-month closure."
        )
    return (
        "Recommendation: NO_EDGE_DEFINITIVE. The current scanner set has no "
        f"tradeable edge {scale}. Setup R&D from scratch is the next move."
        f"{proviso}"
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--spy-csv", default="analysis/six_month_with_spy.csv")
    p.add_argument("--alerts", default="analysis/six_month_alerts.jsonl")
    p.add_argument("--feasibility", default="analysis/six_month/feasibility.json")
    p.add_argument("--parse-rejects", default="analysis/six_month_parse_rejects.jsonl")
    p.add_argument("--out", default="analysis/six_month/MASTER.md")
    p.add_argument(
        "--data-source",
        default="analysis/six_month/data_source.json",
        help="Pipeline data provenance (slack vs vps_logs)",
    )
    args = p.parse_args()

    spy_path = Path(args.spy_csv)
    if not spy_path.exists():
        print(f"ERROR: {spy_path} missing. Run run_six_month_score.py first.", file=sys.stderr)
        sys.exit(1)

    df = load_df(spy_path)
    resolved = df[df["realized_r_final"].notna() & df["spy_change_today_at_fire"].notna()]
    verdict_df, n_excl = verdict_filter(resolved)

    feas = {}
    fpath = Path(args.feasibility)
    if fpath.exists():
        feas = json.loads(fpath.read_text(encoding="utf-8"))

    ds = load_data_source(feas, df, Path(args.data_source))

    reject_n = 0
    rpath = Path(args.parse_rejects)
    if rpath.exists():
        reject_n = sum(1 for _ in rpath.open(encoding="utf-8") if _.strip())

    lines: list[str] = []
    lines.append(master_title(ds))
    lines.append("")
    if is_slack_six_month(ds):
        lines.append("_Definitive go/no-go. Pre-committed thresholds. No round 7._")
    else:
        lines.append(
            "_Provisional replay: same ~30d VPS logs scored through the 6-month pipeline. "
            "Verdict thresholds unchanged; scope is NOT 180-day Slack._"
        )
    lines.append("")
    lines.append("---")
    lines.append("")

    # §1
    lines.append("## §1 — Data window")
    lines.append("")
    lines.append(f"- **Data source:** `{ds.get('source', 'unknown')}` — {ds.get('note', ds.get('label', ''))}")
    slack = feas.get("slack", {})
    lines.append(f"- **Requested window:** {ds.get('calendar_days_requested', 180)} calendar days")
    if ds.get("date_from") and ds.get("date_to"):
        lines.append(
            f"- **Actual sample:** {ds['date_from']} → {ds['date_to']} "
            f"({ds.get('trading_days', '?')} trading days, {len(df)} alerts)"
        )
    if slack:
        lines.append(f"- **Slack oldest message:** {slack.get('oldest_utc', 'unknown')}")
        lines.append(f"- **Effective retention:** {slack.get('retention_days', '?')} days")
    lines.append(f"- **Total scored rows:** {len(df)}")
    lines.append(f"- **Resolved with SPY:** {len(resolved)}")
    lines.append(f"- **Verdict sample (excl. |R|>5 or risk<$0.05):** {len(verdict_df)} ({n_excl} excluded)")
    lines.append(f"- **Parse rejects logged:** {reject_n}")
    lines.append("")
    lines.append("| setup_id | n (verdict sample) |")
    lines.append("|---|---:|")
    for sid in SETUPS:
        n = len(verdict_df[verdict_df["setup_id_canonical"] == sid])
        lines.append(f"| {sid} | {n} |")
    lines.append("")

    # §2
    lines.append("## §2 — Per-setup headline")
    lines.append("")
    lines.append("| setup | n | win% | mean_R | median_R | best SPY bucket (mean_R) |")
    lines.append("|---|---:|---:|---:|---:|---|")
    verdicts: dict[str, str] = {}
    for sid in SETUPS:
        sub = verdict_df[verdict_df["setup_id_canonical"] == sid]
        st = r_stats(sub["realized_r_final"].tolist())
        best_b, best_m = "-", None
        for b in range(len(SPY_EDGES) + 1):
            rs = sub[sub["spy_pct"].map(bucket_idx) == b]["realized_r_final"].tolist()
            bst = r_stats(rs)
            if bst["mean"] is not None and (best_m is None or bst["mean"] > best_m):
                best_m = bst["mean"]
                best_b = f"{bucket_label(b)} ({fmt_r(bst['mean'])}R, n={bst['n']})"
        wr = f"{st['win_rate']*100:.0f}%" if st["win_rate"] is not None else "-"
        if st["n"]:
            lines.append(
                f"| {sid} | {st['n']} | {wr} | {fmt_r(st['mean'])} | {fmt_r(st['median'])} | {best_b} |"
            )
        else:
            lines.append(f"| {sid} | 0 | - | - | - | - |")
        verdicts[sid] = per_setup_verdict(sub)
    lines.append("")

    # §3
    lines.append("## §3 — Train/validate SPY buckets (per setup)")
    lines.append("")
    dates = verdict_df["date_et"].unique().tolist()
    tr_d, va_d = train_val_dates(dates)
    lines.append(f"Train: {tr_d[0] if tr_d else '-'} .. {tr_d[-1] if tr_d else '-'} ({len(tr_d)} dates)")
    lines.append(f"Validate: {va_d[0] if va_d else '-'} .. {va_d[-1] if va_d else '-'} ({len(va_d)} dates)")
    lines.append("")
    for sid in SETUPS:
        sub = verdict_df[verdict_df["setup_id_canonical"] == sid]
        if sub.empty:
            continue
        lines.append(f"### {sid}")
        lines.append("")
        lines.append("| SPY bucket | n | mean_R | median_R | train_n | train_mean | val_n | val_mean |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for b in range(len(SPY_EDGES) + 1):
            cell = sub[sub["spy_pct"].map(bucket_idx) == b]
            tr = cell[cell["date_et"].isin(tr_d)]
            va = cell[cell["date_et"].isin(va_d)]
            st, st_tr, st_va = r_stats(cell["realized_r_final"].tolist()), r_stats(
                tr["realized_r_final"].tolist()
            ), r_stats(va["realized_r_final"].tolist())
            if st["n"]:
                lines.append(
                    f"| {bucket_label(b)} | {st['n']} | {fmt_r(st['mean'])} | {fmt_r(st['median'])} | "
                    f"{st_tr['n']} | {fmt_r(st_tr['mean'])} | {st_va['n']} | {fmt_r(st_va['mean'])} |"
                )
            else:
                lines.append(f"| {bucket_label(b)} | 0 | - | - | - | - | - | - |")
        lines.append("")

    # §4
    lines.append("## §4 — Pre-committed verdict per setup")
    lines.append("")
    lines.append("| setup | verdict |")
    lines.append("|---|---|")
    for sid in SETUPS:
        lines.append(f"| {sid} | **{verdicts[sid]}** |")
    lines.append("")

    # §5
    lines.append("## §5 — Cross-check vs 30-day audit")
    lines.append("")
    lines.append("| setup | 6m mean_R | 30d reference | Δmean | flag (>0.10R) |")
    lines.append("|---|---:|---:|---:|---|")
    for sid in SETUPS:
        sub = verdict_df[verdict_df["setup_id_canonical"] == sid]
        st = r_stats(sub["realized_r_final"].tolist())
        base = BASELINE_30D.get(sid, {}).get("mean_R")
        delta = (st["mean"] - base) if st["mean"] is not None and base is not None else None
        flag = "YES" if delta is not None and abs(delta) > 0.10 else ""
        lines.append(
            f"| {sid} | {fmt_r(st['mean'])} | {base:+.2f} ({BASELINE_30D[sid]['note']}) | "
            f"{delta:+.2f} | {flag} |"
            if st["n"] and delta is not None else f"| {sid} | - | - | - | |"
        )
    lines.append("")

    # §6 Setup 7 gaps
    lines.append("## §6 — Setup 7 gap buckets (big gaps worst?)")
    lines.append("")
    s7 = verdict_df[verdict_df["setup_id_canonical"] == "EXHAUSTION_GAP_SHORT"]
    gap_idx = {}
    with Path(args.alerts).open(encoding="utf-8") as f:
        for line in f:
            try:
                o = json.loads(line)
            except json.JSONDecodeError:
                continue
            if o.get("setup_id") != "EXHAUSTION_GAP_SHORT":
                continue
            g = (o.get("levels") or {}).get("gap_pct")
            if g is not None:
                gap_idx[(o["ticker"], o["timestamp"][:16])] = float(g)
    if s7.empty:
        lines.append("_No Setup 7 rows._")
    else:
        s7 = s7.copy()
        s7["gap_pct"] = s7.apply(
            lambda r: gap_idx.get(
                (r["ticker"], pd.Timestamp(r["fire_ts"]).strftime("%Y-%m-%dT%H:%M")),
            ),
            axis=1,
        )
        lines.append("| gap | n | mean_R | median_R |")
        lines.append("|---|---:|---:|---:|")
        for gb in ["<=5%", "5-10%", "10-20%", ">20%"]:
            cell = s7[s7["gap_pct"].notna() & s7["gap_pct"].map(lambda g: gap_bucket(g) == gb)]
            st = r_stats(cell["realized_r_final"].tolist())
            lines.append(
                f"| {gb} | {st['n']} | {fmt_r(st['mean'])} | {fmt_r(st['median'])} |"
                if st["n"] else f"| {gb} | 0 | - | - |"
            )
    lines.append("")

    # §7 TOD for ship/partial candidates
    lines.append("## §7 — Time-of-day (30-min buckets)")
    lines.append("")
    candidates = [s for s, v in verdicts.items() if v in ("SHIP", "PARTIAL_REGIME")]
    if not candidates:
        lines.append("_No setup cleared SHIP/PARTIAL bar._")
    else:
        for sid in candidates:
            sub = verdict_df[verdict_df["setup_id_canonical"] == sid].copy()
            sub["hod"] = sub["fire_ts"].dt.hour + sub["fire_ts"].dt.minute / 60
            lines.append(f"### {sid}")
            lines.append("| slice | n | mean_R |")
            lines.append("|---|---:|---:|")
            for label, lo, hi in [
                ("09:30-11:30", 9.5, 11.5),
                ("11:30-13:30", 11.5, 13.5),
                ("13:30-16:00", 13.5, 24),
            ]:
                cell = sub[(sub["hod"] >= lo) & (sub["hod"] < hi)]
                st = r_stats(cell["realized_r_final"].tolist())
                lines.append(f"| {label} | {st['n']} | {fmt_r(st['mean'])} |")
            lines.append("")

    # §8
    lines.append("## §8 — Any slice clearing SHIP threshold?")
    lines.append("")
    hits = section8_search(df, Path(args.alerts))
    if not hits:
        lines.append(
            "**None.** No combination of (setup × regime × gap × time-of-day) "
            f"met SHIP thresholds {scale_phrase(ds)}."
        )
    else:
        lines.append(
            "_Research notes only — sub-segments do not ship unless the full setup "
            "met SHIP on canonical setup_id._"
        )
        lines.append("")
        for h in hits:
            lines.append(
                f"- {h['setup']} | SPY {h['spy_bucket']} | gap {h['gap']} | "
                f"{h['tod']} | n={h['n']} mean={h['mean_R']:+.2f}R med={h['median_R']:+.2f}R"
            )
    lines.append("")

    # §9
    lines.append("## §9 — Open questions")
    lines.append("")
    lines.append("- Slack block format changes over 6 months may add parse rejects; monitor reject log.")
    lines.append("- 30d vs 6m divergence flagged in §5 warrants regime/universe investigation before any ship.")
    lines.append("")

    # §10
    lines.append("## §10 — Binary recommendation")
    lines.append("")
    rec = global_recommendation(verdicts, ds)
    lines.append(f"> **{rec}**")
    lines.append("")

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(lines)
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"\nWrote {out}")


if __name__ == "__main__":
    main()
