"""
setup8_long_intraday_prime.py — Score Setup 8 LONG from intraday.log ENTRY SIGNAL blocks.

Parses console-formatted emit blocks in intraday.log:
  ENTRY SIGNAL — TICKER (LONG)
  ORH + VWAP + 9EMA
  Entry / Stop / Target (1R) table lines

Trade plan is taken from the logged table (production emit), not reconstructed.

Pre-committed verdict thresholds (fixed before run):
  SHIP:     overall mean_R >= +0.15 AND one SPY bucket with train n>=50,
            validate n>=50, train mean_R>=+0.10, validate mean_R>=+0.10
  NO_EDGE:  overall mean_R in [-0.05, +0.15) OR no qualifying regime bucket
  NEGATIVE: overall mean_R < -0.05

Usage:
    python analysis/setup8_long_intraday_prime.py --source /app/logs/intraday.log
"""
from __future__ import annotations

import argparse
import math
import os
import re
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from score_alerts import ET, score_one, Alert  # noqa: E402

# PatchedPriceFetcher lives in setup7 module (same analysis/ folder)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from setup7_alpha_prime import PatchedPriceFetcher  # noqa: E402

SPY_EDGES_PCT = [-0.75, -0.25, 0.25, 0.75, 1.5]
WIN_THRESHOLD_R = 0.05
NUM_BUCKETS = len(SPY_EDGES_PCT) + 1

SESSION_RE = re.compile(r"NEW SESSION:\s*(\d{4}-\d{2}-\d{2})")
TIME_RE = re.compile(r"^(\d{2}:\d{2}:\d{2})\s*│")
ENTRY_HEADER_RE = re.compile(
    r"ENTRY SIGNAL\s*[—\-]\s*([A-Z0-9.]+)\s*\(LONG\)", re.I
)
LEVEL_RE = re.compile(r"^(Entry|Stop|Target \(1R\)|ORH|ORL)\s+\$?([\d.]+)", re.I)
TRIGGER_PRICE_RE = re.compile(r"ENTRY SIGNAL\s*[-—]\s*.+at \$([\d.]+)", re.I)


@dataclass
class ParsedEmit:
    fire_ts: pd.Timestamp
    date_et: str
    ticker: str
    entry: float
    stop: float
    target: float
    orh: float | None
    orl: float | None


def bucket_index_0(change_pct: float) -> int:
    for i, edge in enumerate(SPY_EDGES_PCT):
        if change_pct <= edge:
            return i
    return len(SPY_EDGES_PCT)


def bucket_label_1idx(b1: int) -> str:
    if b1 == 1:
        return f"<= {SPY_EDGES_PCT[0]:+.2f}%"
    if b1 == NUM_BUCKETS:
        return f"> {SPY_EDGES_PCT[-1]:+.2f}%"
    lo, hi = SPY_EDGES_PCT[b1 - 2], SPY_EDGES_PCT[b1 - 1]
    return f"{lo:+.2f}% to {hi:+.2f}%"


POLL_CYCLE_RE = re.compile(r"Poll cycle at (\d{2}:\d{2}:\d{2}) EDT")
LONG_LOGGER_RE = re.compile(
    r"^(\d{2}:\d{2}:\d{2})\s*│.*\bLONG\s+([A-Z0-9.]+):\s+ENTRY SIGNAL\b.*at \$([\d.]+)",
    re.I,
)


def _fire_clock_for_block(lines: list[str], block_start: int, ticker: str, entry: float) -> str | None:
    """Match logger LONG line price to table entry; else nearest poll-cycle EDT time."""
    indices = list(range(block_start, max(block_start - 250, -1), -1))
    indices += list(range(block_start + 1, min(block_start + 300, len(lines))))
    for k in indices:
        if k < 0 or k >= len(lines):
            continue
        m = LONG_LOGGER_RE.match(lines[k].strip())
        if m and m.group(2).upper() == ticker:
            logged = float(m.group(3))
            if abs(logged - entry) < 0.02:
                return m.group(1)
    for k in indices:
        if k < 0 or k >= len(lines):
            continue
        m = LONG_LOGGER_RE.match(lines[k].strip())
        if m and m.group(2).upper() == ticker:
            return m.group(1)
    for k in indices:
        m = POLL_CYCLE_RE.search(lines[k])
        if m:
            return m.group(1)
    return None


def parse_intraday_log(path: Path) -> list[ParsedEmit]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    current_date: str | None = None
    out: list[ParsedEmit] = []

    i = 0
    while i < len(lines):
        line = lines[i]
        m_sess = SESSION_RE.search(line)
        if m_sess:
            current_date = m_sess.group(1)

        m_hdr = ENTRY_HEADER_RE.search(line)
        if m_hdr and current_date:
            window = "\n".join(lines[i : min(i + 8, len(lines))])
            if "ORH + VWAP + 9EMA" not in window:
                i += 1
                continue

            ticker = m_hdr.group(1).upper()
            levels: dict[str, float] = {}
            j = i + 1
            while j < min(i + 35, len(lines)):
                lm = LEVEL_RE.match(lines[j].strip())
                if lm:
                    key = lm.group(1).lower().replace(" (1r)", "")
                    levels[key] = float(lm.group(2))
                elif ENTRY_HEADER_RE.search(lines[j]) and j > i + 3:
                    break
                j += 1

            entry = levels.get("entry")
            stop = levels.get("stop")
            target = levels.get("target")
            if entry is None or stop is None or target is None:
                i += 1
                continue
            # Reject mis-parsed blocks (wrong table stitched to header).
            block_text = "\n".join(lines[i:j])
            tm = TRIGGER_PRICE_RE.search(block_text)
            if tm and abs(float(tm.group(1)) - entry) > 0.02:
                i += 1
                continue
            if not (stop < entry < target):
                i += 1
                continue

            clock = _fire_clock_for_block(lines, i, ticker, entry)
            if clock is None:
                i += 1
                continue

            fire_ts = pd.Timestamp(f"{current_date}T{clock}", tz=ET)
            out.append(
                ParsedEmit(
                    fire_ts=fire_ts,
                    date_et=current_date,
                    ticker=ticker,
                    entry=entry,
                    stop=stop,
                    target=target,
                    orh=levels.get("orh"),
                    orl=levels.get("orl"),
                )
            )
            i = j
            continue
        i += 1

    return out


def r_stats(rs: list[float]) -> dict:
    rs = [r for r in rs if r is not None and not (isinstance(r, float) and math.isnan(r))]
    if not rs:
        return {"n": 0, "win_rate": None, "mean_R": None, "median_R": None}
    n = len(rs)
    return {
        "n": n,
        "win_rate": sum(1 for r in rs if r > WIN_THRESHOLD_R) / n,
        "mean_R": statistics.mean(rs),
        "median_R": statistics.median(rs),
    }


def fetch_spy_prior_close(fetcher: PatchedPriceFetcher, fire_date: pd.Timestamp) -> float | None:
    for offset in range(1, 6):
        d = fire_date - pd.Timedelta(days=offset)
        bars = fetcher.get_bars("SPY", d)
        if bars is not None and not bars.empty:
            day = bars.index[0].normalize()
            cutoff = pd.Timestamp(day.strftime("%Y-%m-%d") + " 16:00", tz=ET)
            snap = bars[bars.index <= cutoff]
            if not snap.empty:
                return float(snap["close"].iloc[-1])
    return None


def fetch_spy_at_fire(fetcher: PatchedPriceFetcher, fire_ts: pd.Timestamp) -> float | None:
    bars = fetcher.get_bars("SPY", fire_ts.normalize())
    if bars is None or bars.empty:
        return None
    snap = bars[bars.index <= fire_ts]
    if snap.empty:
        rth_open = pd.Timestamp(fire_ts.strftime("%Y-%m-%d") + " 09:30", tz=ET)
        rth = bars[bars.index >= rth_open]
        return float(rth["open"].iloc[0]) if not rth.empty else None
    return float(snap["close"].iloc[-1])


def chronological_split(dates: list[str]) -> tuple[list[str], list[str]]:
    u = sorted(set(dates))
    cut = len(u) // 2
    return u[:cut], u[cut:]


def spy_bucket_1idx(spy_chg_frac: float) -> int:
    return bucket_index_0(spy_chg_frac * 100) + 1


def precommit_verdict(overall_mean: float | None, bucket_tv: list[dict]) -> str:
    if overall_mean is None:
        return "INSUFFICIENT_DATA"
    regime_ship = any(
        b["train_n"] >= 50
        and b["val_n"] >= 50
        and b["train_mean"] is not None
        and b["val_mean"] is not None
        and b["train_mean"] >= 0.10
        and b["val_mean"] >= 0.10
        for b in bucket_tv
    )
    if overall_mean >= 0.15 and regime_ship:
        return "SHIP_CANDIDATE"
    if overall_mean < -0.05:
        return "NEGATIVE_AT_SCALE"
    return "NO_EDGE_REARRANGING_NOISE"


def fmt_stats(st: dict) -> str:
    if not st["n"]:
        return "n=0"
    return (
        f"n={st['n']} win%={st['win_rate']*100:.0f}% "
        f"mean={st['mean_R']:+.2f}R med={st['median_R']:+.2f}R"
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source", default="/app/logs/intraday.log")
    p.add_argument("--out-dir", default="analysis/setup8_long_prime")
    args = p.parse_args()

    src = Path(args.source)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not os.environ.get("MASSIVE_API_KEY") and not os.environ.get("POLYGON_API_KEY"):
        print("ERROR: set MASSIVE_API_KEY or POLYGON_API_KEY", file=sys.stderr)
        sys.exit(1)

    print(f"Parsing {src}...", file=sys.stderr)
    parsed = parse_intraday_log(src)
    print(
        f"Parsed {len(parsed)} Setup 8 LONG blocks (ORH+VWAP+9EMA + Entry/Stop/Target)",
        file=sys.stderr,
    )
    if not parsed:
        print("ERROR: no emits parsed", file=sys.stderr)
        sys.exit(1)

    fetcher = PatchedPriceFetcher()
    print(f"Price API: {fetcher._base}", file=sys.stderr)

    scored: list[dict] = []
    for i, pe in enumerate(parsed, 1):
        prior = fetch_spy_prior_close(fetcher, pe.fire_ts.normalize())
        at_fire = fetch_spy_at_fire(fetcher, pe.fire_ts)
        spy_chg = None
        if prior and at_fire and prior > 0:
            spy_chg = (at_fire - prior) / prior

        alert = Alert(
            fire_ts=pe.fire_ts,
            ticker=pe.ticker,
            setup_id="ORH_VWAP_9EMA_LONG",
            direction="LONG",
            entry=pe.entry,
            stop=pe.stop,
            target=pe.target,
            raw={"orh": pe.orh, "orl": pe.orl},
        )
        row = score_one(alert, fetcher)
        row["date_et"] = pe.date_et
        row["spy_change_today_at_fire"] = spy_chg
        row["spy_bucket"] = bucket_label_1idx(spy_bucket_1idx(spy_chg)) if spy_chg is not None else None
        scored.append(row)
        if i % 50 == 0:
            print(f"  scored {i}/{len(parsed)}", file=sys.stderr)

    df = pd.DataFrame(scored)
    df.to_csv(out_dir / "setup8_long_scored.csv", index=False)

    resolved = [
        r
        for r in scored
        if r.get("realized_r_final") is not None and r.get("spy_change_today_at_fire") is not None
    ]
    rs = [r["realized_r_final"] for r in resolved]
    overall = r_stats(rs)

    train_dates, val_dates = chronological_split([r["date_et"] for r in resolved])
    train_rs = [r["realized_r_final"] for r in resolved if r["date_et"] in train_dates]
    val_rs = [r["realized_r_final"] for r in resolved if r["date_et"] in val_dates]
    train_overall = r_stats(train_rs)
    val_overall = r_stats(val_rs)

    bucket_tv: list[dict] = []
    for b1 in range(1, NUM_BUCKETS + 1):
        full_rs = [
            r["realized_r_final"]
            for r in resolved
            if spy_bucket_1idx(float(r["spy_change_today_at_fire"])) == b1
        ]
        tr_rs = [
            r["realized_r_final"]
            for r in resolved
            if r["date_et"] in train_dates and spy_bucket_1idx(float(r["spy_change_today_at_fire"])) == b1
        ]
        va_rs = [
            r["realized_r_final"]
            for r in resolved
            if r["date_et"] in val_dates and spy_bucket_1idx(float(r["spy_change_today_at_fire"])) == b1
        ]
        st_tr, st_va = r_stats(tr_rs), r_stats(va_rs)
        bucket_tv.append({
            "bucket": bucket_label_1idx(b1),
            "full": r_stats(full_rs),
            "train_n": st_tr["n"],
            "train_mean": st_tr["mean_R"],
            "val_n": st_va["n"],
            "val_mean": st_va["mean_R"],
        })

    verdict = precommit_verdict(overall.get("mean_R"), bucket_tv)

    lines: list[str] = []
    lines.append("=" * 78)
    lines.append("SETUP 8 LONG INTRADAY PRIME — ORH+VWAP+9EMA from intraday.log")
    lines.append("=" * 78)
    lines.append("")
    lines.append("PRE-COMMITTED VERDICT CRITERIA (fixed before this run):")
    lines.append("  SHIP:     overall mean_R >= +0.15 AND one SPY bucket with train/validate n>=50,")
    lines.append("            each side mean_R >= +0.10")
    lines.append("  NO_EDGE:  mean_R in [-0.05, +0.15) OR no qualifying regime bucket")
    lines.append("  NEGATIVE: mean_R < -0.05")
    lines.append("")
    lines.append(f"Parsed emits: {len(parsed)}  |  Scored with R+SPY: {len(resolved)}")
    if overall["n"]:
        lines.append(
            f"OVERALL: {fmt_stats(overall)}"
        )
    else:
        lines.append("OVERALL: no scored rows")
    lines.append(
        f"TRAIN ({len(train_dates)} dates): {fmt_stats(train_overall)}"
    )
    lines.append(
        f"VALIDATE ({len(val_dates)} dates): {fmt_stats(val_overall)}"
    )
    lines.append("")
    lines.append("| SPY bucket | n | win% | mean_R | median_R | train_n | train_mean | val_n | val_mean |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for b in bucket_tv:
        st = b["full"]
        wr = f"{st['win_rate']*100:.0f}%" if st["n"] else "-"
        mean_s = f"{st['mean_R']:+.2f}" if st["n"] else "-"
        med_s = f"{st['median_R']:+.2f}" if st["n"] else "-"
        tr_m = f"{b['train_mean']:+.2f}" if b["train_n"] else "-"
        va_m = f"{b['val_mean']:+.2f}" if b["val_n"] else "-"
        lines.append(
            f"| {b['bucket']} | {st['n']} | {wr} | {mean_s} | {med_s} | "
            f"{b['train_n']} | {tr_m} | {b['val_n']} | {va_m} |"
        )
    lines.append("")
    lines.append(f"VERDICT: {verdict}")
    if verdict == "SHIP_CANDIDATE":
        lines.append("  -> Scaleable edge: ship SPY/regime gate, start small live.")
    elif verdict == "NEGATIVE_AT_SCALE":
        lines.append("  -> Setup 8 LONG negative at scale; chat +0.04R was lucky/noise.")
    else:
        lines.append("  -> No edge in current form; stop filter-tuning; setup R&D from scratch.")

    report = "\n".join(lines)
    (out_dir / "setup8_long_report.txt").write_text(report, encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
