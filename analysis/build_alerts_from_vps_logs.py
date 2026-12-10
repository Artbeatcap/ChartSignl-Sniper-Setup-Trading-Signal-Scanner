"""
build_alerts_from_vps_logs.py — Fallback JSONL from intraday.log + alerts.log (~30d).

Use when Slack read token is unavailable. Documents limited window in MASTER §1.

Usage:
    python analysis/build_alerts_from_vps_logs.py \\
        --intraday /root/setup-sniper/intraday.log \\
        --alerts /root/setup-sniper/alerts.log \\
        --out analysis/six_month_alerts.jsonl
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from setup7_alpha_prime import load_setup7_records, trade_plan_from_levels  # noqa: E402
from setup8_long_intraday_prime import parse_intraday_log  # noqa: E402
from slack_emit_parser import to_jsonl_record, dedupe_key  # noqa: E402
from slack_emit_parser import ParsedAlert  # noqa: E402


def setup7_to_parsed(rows: list[dict]) -> list[ParsedAlert]:
    out: list[ParsedAlert] = []
    for r in rows:
        out.append(
            ParsedAlert(
                fire_ts=r["fire_ts"],
                ticker=r["ticker"],
                setup_id="EXHAUSTION_GAP_SHORT",
                direction="SHORT",
                entry_price=r["entry_price"],
                stop_price=r["stop_price"],
                target_price=r["target_price"],
                levels={"gap_pct": r.get("gap_pct")},
                slack_ts="",
                raw_text="",
            )
        )
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--intraday", default="intraday.log")
    p.add_argument("--alerts", default="alerts.log")
    p.add_argument("--out", default="analysis/six_month_alerts.jsonl")
    args = p.parse_args()

    all_a: list[ParsedAlert] = []

    intra = Path(args.intraday)
    if intra.exists():
        for pe in parse_intraday_log(intra):
            all_a.append(
                ParsedAlert(
                    fire_ts=pe.fire_ts,
                    ticker=pe.ticker,
                    setup_id="ORH_VWAP_9EMA_LONG",
                    direction="LONG",
                    entry_price=pe.entry,
                    stop_price=pe.stop,
                    target_price=pe.target,
                    levels={"orh": pe.orh, "orl": pe.orl},
                    slack_ts="",
                    raw_text="vps_intraday",
                )
            )
        print(f"  intraday Setup 8 LONG: {len(list(parse_intraday_log(intra)))}", file=sys.stderr)

    al = Path(args.alerts)
    if al.exists():
        s7 = load_setup7_records(al)
        all_a.extend(setup7_to_parsed(s7))
        print(f"  alerts Setup 7: {len(s7)}", file=sys.stderr)

    by_key: dict = {}
    for a in sorted(all_a, key=lambda x: x.fire_ts):
        by_key[dedupe_key(a)] = a
    deduped = sorted(by_key.values(), key=lambda x: x.fire_ts)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for a in deduped:
            rec = to_jsonl_record(a)
            rec["source"] = "vps_logs_fallback"
            f.write(json.dumps(rec) + "\n")

    print(f"Wrote {len(deduped)} alerts to {out}")


if __name__ == "__main__":
    main()
