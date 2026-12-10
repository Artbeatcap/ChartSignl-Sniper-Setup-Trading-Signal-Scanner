"""
six_month_feasibility.py — Step 0 gates before 6-month backtest.

1. Slack channel retention (requires SLACK_BOT_TOKEN + channels:history).
2. Polygon/Massive API quota estimate from optional alerts JSONL.

Exit 0 = proceed; exit 1 = stop (retention/quota/token failure).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CHANNEL_ID = "C0ALY91PCAY"
TARGET_DAYS = 180
POLYGON_BUDGET = 25_000


def _slack_client():
    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError
    except ImportError:
        print("ERROR: slack_sdk not installed. pip install slack_sdk", file=sys.stderr)
        sys.exit(1)

    token = os.environ.get("SLACK_BOT_TOKEN") or os.environ.get("SLACK_USER_TOKEN")
    if not token:
        print(
            "ERROR: set SLACK_BOT_TOKEN or SLACK_USER_TOKEN with channels:history",
            file=sys.stderr,
        )
        sys.exit(1)
    return WebClient(token=token), SlackApiError


FATAL_SLACK_ERRORS = frozenset({
    "not_in_channel",
    "missing_scope",
    "channel_not_found",
    "invalid_auth",
    "account_inactive",
})


def check_slack_access(channel: str) -> dict:
    """One-day smoke test: auth + conversations.history must return messages."""
    client, SlackApiError = _slack_client()
    result: dict = {"channel": channel, "ok": False}

    try:
        auth = client.auth_test()
        result["team"] = auth.get("team")
        result["user"] = auth.get("user")
        result["user_id"] = auth.get("user_id")
    except SlackApiError as e:
        err = e.response.get("error", "unknown")
        print(f"ERROR: auth.test failed: {err}", file=sys.stderr)
        sys.exit(1)

    now = datetime.now(timezone.utc)
    yesterday = (now - timedelta(days=1)).timestamp()
    try:
        resp = client.conversations_history(
            channel=channel,
            oldest=str(yesterday),
            limit=10,
            inclusive=True,
        )
    except SlackApiError as e:
        err = e.response.get("error", "unknown")
        print(f"ERROR: conversations.history failed: {err}", file=sys.stderr)
        if err in FATAL_SLACK_ERRORS:
            if err == "not_in_channel":
                print(
                    "  Fix: invite the bot to the channel, or use a token with "
                    "channels:history (public) / groups:history (private).",
                    file=sys.stderr,
                )
            elif err == "missing_scope":
                print(
                    "  Fix: add channels:history and groups:history to the bot scopes.",
                    file=sys.stderr,
                )
        sys.exit(1)

    messages = resp.get("messages") or []
    result["smoke_messages"] = len(messages)
    result["ok"] = len(messages) > 0
    if not result["ok"]:
        print(
            "ERROR: conversations.history returned 0 messages for last 24h. "
            "Channel may be wrong or bot lacks access.",
            file=sys.stderr,
        )
        sys.exit(1)

    # Try conversations.info for channel type
    try:
        info = client.conversations_info(channel=channel)
        ch = info.get("channel") or {}
        result["is_private"] = ch.get("is_private", False)
        result["channel_name"] = ch.get("name")
        if result["is_private"]:
            print(
                "  Note: private channel — ensure token has groups:history",
                file=sys.stderr,
            )
    except SlackApiError:
        pass

    return result


def check_slack_retention(channel: str, target_days: int) -> dict:
    client, SlackApiError = _slack_client()
    now = datetime.now(timezone.utc)
    oldest_target = (now - timedelta(days=target_days)).timestamp()

    try:
        resp = client.conversations_history(
            channel=channel,
            limit=1,
            oldest=str(oldest_target),
            inclusive=True,
        )
    except SlackApiError as e:
        print(f"ERROR: Slack API failed: {e.response['error']}", file=sys.stderr)
        sys.exit(1)

    messages = resp.get("messages") or []
    if not messages:
        print("ERROR: No messages returned for retention probe.", file=sys.stderr)
        sys.exit(1)

    # Walk backward with pagination to find true oldest in window
    cursor = None
    oldest_ts = float(messages[0]["ts"])
    page = 0
    while True:
        kwargs = {
            "channel": channel,
            "limit": 200,
            "oldest": str(oldest_target),
            "inclusive": True,
        }
        if cursor:
            kwargs["cursor"] = cursor
        try:
            resp = client.conversations_history(**kwargs)
        except SlackApiError as e:
            if e.response.get("error") == "ratelimited":
                time.sleep(int(e.response.headers.get("Retry-After", 30)))
                continue
            raise
        batch = resp.get("messages") or []
        if batch:
            oldest_ts = min(oldest_ts, min(float(m["ts"]) for m in batch))
        page += 1
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            break
        if page % 10 == 0:
            print(f"  retention probe page {page}...", file=sys.stderr)
        time.sleep(0.3)

    oldest_dt = datetime.fromtimestamp(oldest_ts, tz=timezone.utc)
    retention_days = (now - oldest_dt).days
    estimated_messages = page * 200  # rough lower bound

    return {
        "channel": channel,
        "oldest_ts": oldest_ts,
        "oldest_utc": oldest_dt.isoformat(),
        "retention_days": retention_days,
        "target_days": target_days,
        "estimated_messages_lower": estimated_messages,
        "meets_180d": retention_days >= target_days,
    }


def estimate_polygon_quota(alerts_path: Path | None) -> dict:
    if alerts_path is None or not alerts_path.exists():
        return {
            "alerts_n": 0,
            "unique_ticker_days": 0,
            "unique_spy_days": 0,
            "estimated_total_requests": 0,
            "note": "No alerts JSONL yet — run parse first for precise estimate.",
        }

    ticker_days: set[tuple[str, str]] = set()
    spy_days: set[str] = set()
    n = 0
    with alerts_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            n += 1
            ts = obj.get("timestamp") or obj.get("ts")
            ticker = (obj.get("ticker") or "").upper()
            if ts and ticker:
                date_et = str(ts)[:10]
                ticker_days.add((ticker, date_et))
                spy_days.add(date_et)

    # Prior-close walkback: up to 5 extra SPY days per unique fire date (cached in practice)
    est_spy = len(spy_days) * 2
    est_ticker = len(ticker_days)
    est_total = est_ticker + est_spy

    return {
        "alerts_n": n,
        "unique_ticker_days": len(ticker_days),
        "unique_spy_days": len(spy_days),
        "estimated_ticker_day_requests": est_ticker,
        "estimated_spy_requests": est_spy,
        "estimated_total_requests": est_total,
    }


def main():
    p = argparse.ArgumentParser(description="6-month backtest feasibility gates")
    p.add_argument("--channel", default=CHANNEL_ID)
    p.add_argument("--target-days", type=int, default=TARGET_DAYS)
    p.add_argument(
        "--alerts",
        default="analysis/six_month_alerts.jsonl",
        help="Optional parsed alerts for quota estimate",
    )
    p.add_argument("--polygon-budget", type=int, default=POLYGON_BUDGET)
    p.add_argument("--json-out", default="analysis/six_month/feasibility.json")
    p.add_argument(
        "--slack-smoke-only",
        action="store_true",
        help="Only run Slack auth + 1-day history smoke test (~10s)",
    )
    p.add_argument(
        "--skip-retention",
        action="store_true",
        help="Skip full retention walk (use with --slack-smoke-only or post-parse quota only)",
    )
    args = p.parse_args()

    print("=== Step 0: Slack access smoke test ===")
    access = check_slack_access(args.channel)
    print(f"  auth.test OK — user={access.get('user')} team={access.get('team')}")
    print(f"  1-day history: {access['smoke_messages']} messages")
    if access.get("channel_name"):
        print(f"  Channel: #{access['channel_name']} private={access.get('is_private')}")

    if args.slack_smoke_only:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"slack_access": access}, indent=2), encoding="utf-8")
        print(f"\nSlack smoke passed. Wrote {out}")
        return

    slack = {}
    if not args.skip_retention:
        print("\n=== Step 0a: Slack retention ===")
        slack = check_slack_retention(args.channel, args.target_days)
        print(f"  Channel: {slack['channel']}")
        print(f"  Oldest message (UTC): {slack['oldest_utc']}")
        print(f"  Retention: {slack['retention_days']} calendar days (target {slack['target_days']})")
        print(f"  Estimated messages (lower bound): {slack['estimated_messages_lower']}")

        if not slack["meets_180d"]:
            print(
                f"\nWARNING: Retention {slack['retention_days']}d < {args.target_days}d. "
                "Scope the backtest to available history; note in MASTER §1.",
                file=sys.stderr,
            )

    print("\n=== Step 0b: Polygon quota estimate ===")
    alerts_path = Path(args.alerts)
    quota = estimate_polygon_quota(alerts_path if alerts_path.exists() else None)
    print(f"  Alerts in JSONL: {quota['alerts_n']}")
    print(f"  Unique (ticker, day): {quota.get('unique_ticker_days', 0)}")
    print(f"  Unique SPY fire days: {quota.get('unique_spy_days', 0)}")
    print(f"  Estimated API requests: {quota['estimated_total_requests']}")
    print(f"  Budget: {args.polygon_budget}")

    api_key = os.environ.get("MASSIVE_API_KEY") or os.environ.get("POLYGON_API_KEY")
    if not api_key:
        print("ERROR: MASSIVE_API_KEY or POLYGON_API_KEY not set", file=sys.stderr)
        sys.exit(1)

    fail = False
    if quota["estimated_total_requests"] > args.polygon_budget and quota["alerts_n"] > 0:
        print(
            f"\nERROR: Estimated requests {quota['estimated_total_requests']} "
            f"exceed budget {args.polygon_budget}.",
            file=sys.stderr,
        )
        fail = True

    out = Path(args.json_out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps({"slack_access": access, "slack": slack, "quota": quota}, indent=2),
        encoding="utf-8",
    )
    print(f"\nWrote {out}")

    if fail:
        sys.exit(1)
    print("\nGates passed (or warnings only). Proceed with fetch + parse.")


if __name__ == "__main__":
    main()
