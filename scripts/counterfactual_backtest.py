"""
counterfactual_backtest.py — replay scored alerts through the new filter logic

Reads a scored-alerts file (the output of score_alerts.py OR the audit's
alert_outcomes.jsonl) and routes each alert to one of three buckets:

    skip   — would not have fired under new rules (R:R, geometry, $100 cap)
    shadow — would have routed to watch_order (Setup 8 SHORT, Setup 12)
    emit   — would have reached delivery_order

Then reports per-bucket expectancy and what each filter killed.

Usage:
    python counterfactual_backtest.py --source outcomes/alert_outcomes.jsonl
    python counterfactual_backtest.py --source alerts_full_history_outcomes.csv

Env knobs (mirror the repo defaults):
    RANGE_MIN_RR_RATIO=1.0
    RANGE_MAX_RR_RATIO=5.0
    SETUP8_SHORT_MAX_PRICE=100
    SHADOW_ONLY_SETUP_IDS=ORL_VWAP_9EMA,DAILY_9EMA_PULLBACK_LONG

The SHADOW_ONLY_SETUP_IDS knob also accepts the auditor's lowercase IDs
(e.g. ``setup_8_orl_vwap_9ema``) so the same env contract works against
both the new repo log schema and the original audit's parsed_alerts.jsonl.
"""
from __future__ import annotations
import argparse, json, math, os, statistics, sys
from collections import Counter, defaultdict
from pathlib import Path

MIN_RR = float(os.environ.get("RANGE_MIN_RR_RATIO", "1.0"))
MAX_RR = float(os.environ.get("RANGE_MAX_RR_RATIO", "5.0"))
SHORT_MAX_PRICE = float(os.environ.get("SETUP8_SHORT_MAX_PRICE", "100"))

# Map auditor's lowercase IDs to canonical uppercase SetupId names so the
# script handles either log source unchanged.
_AUDITOR_ALIASES = {
    "setup_8_orl_vwap_9ema":         "ORL_VWAP_9EMA",
    "setup_8_orh_vwap_9ema":         "ORH_VWAP_9EMA_LONG",
    "setup_new_daily_9ema_pullback": "DAILY_9EMA_PULLBACK_LONG",
    "setup_7_exhaustion_gap":        "EXHAUSTION_GAP_SHORT",
}


def _canonical_sid(sid: str) -> str:
    if not sid:
        return ""
    s = str(sid).strip()
    if s in _AUDITOR_ALIASES:
        return _AUDITOR_ALIASES[s]
    return s.upper()


SHADOW_SET = {
    _canonical_sid(s)
    for s in os.environ.get(
        "SHADOW_ONLY_SETUP_IDS",
        "ORL_VWAP_9EMA,DAILY_9EMA_PULLBACK_LONG",
    ).split(",")
    if s.strip()
}

# Canonical setup_id for the Setup 8 SHORT price-tier filter.
_SETUP8_SHORT = "ORL_VWAP_9EMA"


def classify(a: dict) -> tuple[str, str]:
    """Return (bucket, reason)."""
    entry = a.get("entry")
    stop = a.get("stop")
    target = a.get("target")
    sid = _canonical_sid(a.get("setup_id", ""))
    direction = (a.get("direction") or "").upper()
    orh = a.get("orh")
    orl = a.get("orl")

    # 1. R:R bounds — config.py + range_floors.compute_levels
    if entry and stop and target and entry != stop:
        rr = abs(target - entry) / abs(entry - stop)
        if rr < MIN_RR:
            return "skip", f"rr_below_floor({rr:.2f})"
        if rr > MAX_RR:
            return "skip", f"rr_above_ceiling({rr:.2f})"

    # 2. Geometry guards — scanner_orh_vwap_9ema_long / scanner_orl_vwap
    if direction == "LONG" and orh is not None and entry is not None and entry < orh:
        return "skip", "long_entry_below_orh"
    if direction == "SHORT" and orl is not None and entry is not None and entry > orl:
        return "skip", "short_entry_above_orl"

    # 3. Setup 8 SHORT price ceiling — scanner_orl_vwap
    if sid == _SETUP8_SHORT and entry and SHORT_MAX_PRICE > 0 and entry > SHORT_MAX_PRICE:
        return "skip", f"setup8_short_max_price(>${SHORT_MAX_PRICE:.0f})"

    # 4. Shadow stream — alert_consolidator
    if sid in SHADOW_SET:
        return "shadow", "shadow_only_setup"

    return "emit", "clean"


def safe_mean(xs):
    xs = [x for x in xs if x is not None and not (isinstance(x, float) and math.isnan(x))]
    return statistics.mean(xs) if xs else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source", required=True)
    args = p.parse_args()

    src = Path(args.source)
    if src.suffix == ".csv":
        import csv
        rows = list(csv.DictReader(src.open()))
        for r in rows:
            for k in ("entry", "stop", "target", "orh", "orl", "realized_r_final"):
                v = r.get(k)
                if v not in (None, "", "None"):
                    try: r[k] = float(v)
                    except: r[k] = None
                else:
                    r[k] = None
    else:
        rows = [json.loads(l) for l in src.open()]

    print(f"\nLoaded {len(rows)} scored alerts from {src}")
    print(f"Filter config: RR={MIN_RR}-{MAX_RR}, short_max=${SHORT_MAX_PRICE:.0f}, shadow={SHADOW_SET}\n")

    buckets = defaultdict(list)
    reasons = Counter()
    for r in rows:
        bucket, reason = classify(r)
        buckets[bucket].append(r)
        reasons[(bucket, reason)] += 1

    # Bucket-level summary
    print(f"{'Bucket':<10}{'N':>6}{'Resolved':>10}{'Win%':>7}{'Exp R':>9}{'Median R':>11}")
    print("-" * 53)
    for bucket in ("emit", "shadow", "skip"):
        recs = buckets[bucket]
        resolved = [r for r in recs if r.get("realized_r_final") is not None]
        if not resolved:
            print(f"{bucket:<10}{len(recs):>6}{0:>10}{'-':>7}{'-':>9}{'-':>11}")
            continue
        rs = [r["realized_r_final"] for r in resolved]
        wr = sum(1 for r in rs if r > 0.05) / len(rs)
        print(f"{bucket:<10}{len(recs):>6}{len(resolved):>10}{wr*100:>6.0f}%{safe_mean(rs):>+9.2f}{statistics.median(rs):>+11.2f}")

    # Baseline (pre-filter)
    resolved_all = [r for r in rows if r.get("realized_r_final") is not None]
    rs_all = [r["realized_r_final"] for r in resolved_all]
    if resolved_all:
        wr_all = sum(1 for r in rs_all if r > 0.05) / len(rs_all)
        print("-" * 53)
        print(f"{'(baseline)':<10}{len(rows):>6}{len(resolved_all):>10}{wr_all*100:>6.0f}%{safe_mean(rs_all):>+9.2f}{statistics.median(rs_all):>+11.2f}")

    # Reason-level breakdown for skips
    print(f"\n{'Skip reasons':<45}{'N':>6}{'Mean R if resolved':>20}")
    print("-" * 71)
    skip_reasons = sorted([(r, c) for (b, r), c in reasons.items() if b == "skip"], key=lambda x: -x[1])
    for reason, count in skip_reasons:
        matched = [r for r in buckets["skip"] if classify(r)[1] == reason]
        resolved = [r for r in matched if r.get("realized_r_final") is not None]
        if resolved:
            mean_r = safe_mean([r["realized_r_final"] for r in resolved])
            print(f"{reason:<45}{count:>6}{mean_r:>+20.2f}")
        else:
            print(f"{reason:<45}{count:>6}{'-':>20}")

    # Per-setup x bucket
    print(f"\n{'Setup x bucket':<40}{'emit':>7}{'shadow':>8}{'skip':>7}")
    print("-" * 62)
    setups = sorted(set(_canonical_sid(r.get("setup_id", "")) for r in rows))
    for sid in setups:
        sid_rows = [r for r in rows if _canonical_sid(r.get("setup_id", "")) == sid]
        counts = Counter(classify(r)[0] for r in sid_rows)
        print(f"{sid[:40]:<40}{counts['emit']:>7}{counts['shadow']:>8}{counts['skip']:>7}")

    # The headline number
    emit_resolved = [r["realized_r_final"] for r in buckets["emit"] if r.get("realized_r_final") is not None]
    if emit_resolved and resolved_all:
        exp_old = safe_mean(rs_all)
        exp_new = safe_mean(emit_resolved)
        print(f"\n{'='*53}")
        print(f"HEADLINE: emit-stream expectancy {exp_old:+.2f}R -> {exp_new:+.2f}R")
        print(f"          (n={len(rs_all)} -> n={len(emit_resolved)}, kept {100*len(emit_resolved)/len(rs_all):.0f}% of volume)")
        print(f"{'='*53}\n")


if __name__ == "__main__":
    main()
