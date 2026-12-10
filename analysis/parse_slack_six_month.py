"""
parse_slack_six_month.py — Parse Slack history into six_month_alerts.jsonl.

Usage:
    python analysis/parse_slack_six_month.py \\
        --source analysis/slack_raw/all_messages.jsonl \\
        --out analysis/six_month_alerts.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from slack_emit_parser import (  # noqa: E402
    ParsedAlert,
    RejectRecord,
    dedupe_key,
    flatten_slack_message,
    parse_message,
    to_jsonl_record,
)

CANDIDATE_MARKERS = (
    "ENTRY SIGNAL",
    "EXHAUSTION GAP",
    "DAILY 9 EMA PULLBACK",
    "DAILY 9 EMA",
)


def is_alert_candidate(msg: dict) -> bool:
    text = flatten_slack_message(msg).upper()
    return any(m in text for m in CANDIDATE_MARKERS)


def load_messages(path: Path) -> list[dict]:
    if path.is_dir():
        msgs: list[dict] = []
        for f in sorted(path.glob("*.json")):
            if f.name.startswith("_"):
                continue
            data = json.loads(f.read_text(encoding="utf-8"))
            msgs.extend(data.get("messages") or [])
        return msgs
    msgs = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                msgs.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return msgs


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--source", default="analysis/slack_raw/all_messages.jsonl")
    p.add_argument("--out", default="analysis/six_month_alerts.jsonl")
    p.add_argument("--rejects", default="analysis/six_month_parse_rejects.jsonl")
    p.add_argument("--max-reject-rate", type=float, default=0.03)
    p.add_argument(
        "--early-gate",
        type=int,
        default=0,
        metavar="N",
        help="After N alert-candidate messages, exit 1 if reject rate > --early-gate-rate",
    )
    p.add_argument("--early-gate-rate", type=float, default=0.05)
    args = p.parse_args()

    src = Path(args.source)
    if not src.exists():
        print(f"ERROR: {src} not found. Run fetch_slack_history.py first.", file=sys.stderr)
        sys.exit(1)

    messages = load_messages(src)
    print(f"Loaded {len(messages)} Slack messages", file=sys.stderr)

    all_alerts: list[ParsedAlert] = []
    all_rejects: list[RejectRecord] = []
    candidates_seen = 0
    early_gate_tripped = False

    for msg in messages:
        if msg.get("subtype") in ("channel_join", "channel_leave"):
            continue
        if msg.get("subtype") == "bot_message" and not msg.get("blocks"):
            continue

        if args.early_gate and is_alert_candidate(msg):
            candidates_seen += 1

        alerts, rejects = parse_message(msg)
        all_alerts.extend(alerts)
        all_rejects.extend(rejects)

        if args.early_gate and candidates_seen >= args.early_gate and not early_gate_tripped:
            early_gate_tripped = True
            attempts = len(all_alerts) + len(all_rejects)
            rate = len(all_rejects) / max(attempts, 1)
            top = Counter(r.reason for r in all_rejects).most_common(5)
            print(
                f"\n=== Early gate @ {candidates_seen} candidates ===",
                file=sys.stderr,
            )
            print(
                f"  parsed={len(all_alerts)} rejects={len(all_rejects)} "
                f"rate={rate*100:.1f}%",
                file=sys.stderr,
            )
            print(f"  top reasons: {top}", file=sys.stderr)
            if rate > args.early_gate_rate:
                print(
                    f"ERROR: early reject rate {rate:.1%} > {args.early_gate_rate:.0%}",
                    file=sys.stderr,
                )
                sys.exit(1)
            print("  Early gate passed.", file=sys.stderr)
            sys.exit(0)

    # Dedupe: same setup/ticker/minute/direction — keep last
    by_key: dict[tuple, ParsedAlert] = {}
    for a in sorted(all_alerts, key=lambda x: x.fire_ts):
        by_key[dedupe_key(a)] = a
    deduped = sorted(by_key.values(), key=lambda x: x.fire_ts)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for a in deduped:
            f.write(json.dumps(to_jsonl_record(a), ensure_ascii=False) + "\n")

    reject_path = Path(args.rejects)
    with reject_path.open("w", encoding="utf-8") as f:
        for r in all_rejects:
            f.write(
                json.dumps(
                    {"slack_ts": r.slack_ts, "reason": r.reason, "preview": r.preview},
                    ensure_ascii=False,
                )
                + "\n"
            )

    parsed_attempts = len(all_alerts)
    reject_n = len(all_rejects)
    rate = reject_n / max(parsed_attempts + reject_n, 1)

    counts = Counter(a.setup_id for a in deduped)
    print(f"Parsed alerts (pre-dedupe): {parsed_attempts}")
    print(f"After dedupe: {len(deduped)}")
    print(f"Rejects: {reject_n} ({rate*100:.1f}%)")
    print("Per setup:", dict(counts))
    print(f"Wrote {out_path}")

    if rate > args.max_reject_rate and reject_n > 50:
        print(
            f"ERROR: reject rate {rate:.1%} > {args.max_reject_rate:.0%} — parser bug likely",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
