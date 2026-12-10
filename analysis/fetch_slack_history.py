"""
fetch_slack_history.py — Paginate Slack channel history with checkpoints.

Requires SLACK_BOT_TOKEN (or SLACK_USER_TOKEN) with channels:history.

Usage:
    python analysis/fetch_slack_history.py --channel C0ALY91PCAY --days 180
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_CHANNEL = "C0ALY91PCAY"


def main():
    p = argparse.ArgumentParser(description="Fetch Slack channel history")
    p.add_argument("--channel", default=DEFAULT_CHANNEL)
    p.add_argument("--days", type=int, default=180)
    p.add_argument("--out-dir", default="analysis/slack_raw")
    p.add_argument("--limit", type=int, default=100)
    args = p.parse_args()

    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError
    except ImportError:
        print("ERROR: pip install slack_sdk", file=sys.stderr)
        sys.exit(1)

    token = os.environ.get("SLACK_BOT_TOKEN") or os.environ.get("SLACK_USER_TOKEN")
    if not token:
        print("ERROR: SLACK_BOT_TOKEN not set", file=sys.stderr)
        sys.exit(1)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cursor_file = out_dir / "_cursor.json"
    merged_path = out_dir / "all_messages.jsonl"

    oldest = (datetime.now(timezone.utc) - timedelta(days=args.days)).timestamp()
    client = WebClient(token=token)

    cursor = None
    if cursor_file.exists():
        meta = json.loads(cursor_file.read_text(encoding="utf-8"))
        cursor = meta.get("next_cursor")
        oldest = meta.get("oldest", oldest)
        print(f"Resuming from cursor (oldest bound {oldest})", file=sys.stderr)

    total = 0
    page = 0
    seen_ts: set[str] = set()
    if merged_path.exists():
        with merged_path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    try:
                        seen_ts.add(json.loads(line)["ts"])
                    except (json.JSONDecodeError, KeyError):
                        pass
        print(f"  {len(seen_ts)} messages already in {merged_path.name}", file=sys.stderr)

    while True:
        kwargs = {
            "channel": args.channel,
            "limit": args.limit,
            "oldest": str(oldest),
            "inclusive": True,
        }
        if cursor:
            kwargs["cursor"] = cursor

        for attempt in range(5):
            try:
                resp = client.conversations_history(**kwargs)
                break
            except SlackApiError as e:
                if e.response.get("error") == "ratelimited":
                    wait = int(e.response.headers.get("Retry-After", 30))
                    print(f"  rate limited, sleep {wait}s", file=sys.stderr)
                    time.sleep(wait)
                    continue
                print(f"ERROR: {e.response['error']}", file=sys.stderr)
                sys.exit(1)
        else:
            print("ERROR: max retries exceeded", file=sys.stderr)
            sys.exit(1)

        messages = resp.get("messages") or []
        if not messages:
            break

        page_oldest = min(float(m["ts"]) for m in messages)
        ckpt = out_dir / f"{page_oldest:.6f}.json"
        ckpt.write_text(json.dumps({"messages": messages}, indent=0), encoding="utf-8")

        with merged_path.open("a", encoding="utf-8") as mf:
            for m in messages:
                ts = m.get("ts")
                if ts and ts not in seen_ts:
                    seen_ts.add(ts)
                    mf.write(json.dumps(m, ensure_ascii=False) + "\n")
                    total += 1

        page += 1
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        cursor_file.write_text(
            json.dumps({"next_cursor": cursor, "oldest": oldest, "page": page}),
            encoding="utf-8",
        )

        if page % 20 == 0:
            print(f"  page {page}, +{total} new messages", file=sys.stderr)

        if not cursor:
            break
        time.sleep(0.35)

    if cursor_file.exists():
        cursor_file.unlink()

    print(f"Done. {total} new messages appended. Total unique: {len(seen_ts)}")
    print(f"Merged: {merged_path}")


if __name__ == "__main__":
    main()
