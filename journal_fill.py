#!/usr/bin/env python3
"""
journal_fill.py — nightly auto-journal (cron: 30 16 * * 1-5 ET, after EOD run)

For every entry alert fired today (sniper_alerts where outcome_filled = false):
  1. MARKET LEG  — replay the signal on 5m bars: 9EMA-cross exit (grace 2),
     extension zone 1/2 fills, EOD, oracle, MAE, stop-hit, R multiple.
  2. DISCRETION LEG — read Slack reactions on the alert message:
     white_check_mark => taken = true, x => taken = false, none => null.
  3. Write back to Supabase (service role, PostgREST).
  4. Post a one-line journal digest to the channel.

Env: SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, SLACK_BOT_TOKEN, NEWS_MOMO_CHANNEL

Slack app must have reactions:read scope (reinstall after adding).
"""
from dotenv import load_dotenv

load_dotenv()

import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

ET = ZoneInfo("America/New_York")

SB_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SB_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
TOK = os.environ.get("SLACK_BOT_TOKEN")
CHAN = os.environ.get("NEWS_MOMO_CHANNEL")


def _require_env():
    missing = [k for k in ("SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY") if not os.environ.get(k)]
    if missing:
        print(f"ERROR: missing env: {', '.join(missing)}", file=sys.stderr)
        sys.exit(1)


def _sb_headers():
    return {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def today_alerts():
    day = datetime.now(ET).strftime("%Y-%m-%d")
    r = requests.get(
        f"{SB_URL}/rest/v1/sniper_alerts",
        params={
            "select": "*",
            "outcome_filled": "eq.false",
            "fired_at": f"gte.{day}T00:00:00",
            "alert_type": "in.(day2_reclaim,anchor_reclaim)",
        },
        headers=_sb_headers(),
        timeout=15,
    )
    if not r.ok:
        body = r.text[:500]
        print(f"sniper_alerts fetch error: {r.status_code} {body}", file=sys.stderr)
        if "outcome_filled" in body and "does not exist" in body:
            print(
                "ERROR: run ChartSignl/supabase/20260712_signal_journal.sql in Supabase SQL Editor",
                file=sys.stderr,
            )
        return []
    return r.json()


def reactions(slack_ts):
    if not (TOK and CHAN and slack_ts):
        return None
    r = requests.get(
        "https://slack.com/api/reactions.get",
        headers={"Authorization": f"Bearer {TOK}"},
        params={"channel": CHAN, "timestamp": slack_ts},
        timeout=10,
    ).json()
    if not r.get("ok"):
        print(
            f"reactions.get error (need reactions:read scope?): {r.get('error', r)}",
            file=sys.stderr,
        )
        return None
    names = [x["name"] for x in r.get("message", {}).get("reactions", [])]
    if "white_check_mark" in names:
        return True
    if "x" in names:
        return False
    return None


def replay(tk, entry, stop, fired_at):
    df = yf.download(
        tk, period="5d", interval="5m", prepost=False, auto_adjust=False, progress=False
    )
    if df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    df = df.dropna().tz_convert(ET)
    ts = pd.Timestamp(fired_at).tz_convert(ET)
    g = df[df.index.date == ts.date()].between_time("09:30", "15:55").copy()
    if g.empty:
        return None
    g["e9"] = ema(g.Close, 9)
    post = g[g.index > ts]
    if post.empty:
        return None
    out = dict(stop_hit=False)
    out["mae_pct"] = round((post.Low.min() / entry - 1) * 100, 2)
    out["oracle_pct"] = round((post.High.max() / entry - 1) * 100, 2)
    out["eod_pct"] = round((g.Close.iloc[-1] / entry - 1) * 100, 2)
    for z, k in [("exit_zone1_pct", 1.01), ("exit_zone2_pct", 1.02)]:
        hit = post[post.High >= post.e9 * k]
        out[z] = (
            round((float(hit.e9.iloc[0]) * k / entry - 1) * 100, 2) if len(hit) else None
        )
    exit_px = None
    for j, (_, row) in enumerate(post.iterrows()):
        if row.Low <= stop:
            exit_px = stop
            out["stop_hit"] = True
            break
        if j > 2 and row.Close < row.e9:
            exit_px = float(row.Close)
            break
    if exit_px is None:
        exit_px = float(g.Close.iloc[-1])
    out["exit_ema9"] = round(exit_px, 2)
    out["exit_ema9_pct"] = round((exit_px / entry - 1) * 100, 2)
    risk = entry - stop
    out["r_multiple"] = round((exit_px - entry) / risk, 2) if risk > 0 else None
    return out


def main():
    _require_env()
    alerts = today_alerts()
    if not alerts:
        print("no unfilled entry alerts today")
        return
    lines = [f":ledger: *JOURNAL — {datetime.now(ET).strftime('%a %b %d')}*"]
    for a in alerts:
        if not (a.get("entry") and a.get("stop")):
            continue
        try:
            out = replay(a["ticker"], float(a["entry"]), float(a["stop"]), a["fired_at"])
        except Exception as e:
            print(f"replay error {a.get('ticker')}: {e}", file=sys.stderr)
            continue
        if out is None:
            continue
        out["taken"] = reactions(a.get("slack_ts"))
        out["outcome_filled"] = True
        pr = requests.patch(
            f"{SB_URL}/rest/v1/sniper_alerts",
            params={"id": f"eq.{a['id']}"},
            headers=_sb_headers(),
            json=out,
            timeout=15,
        )
        if not pr.ok:
            print(f"patch error {a.get('id')}: {pr.status_code} {pr.text}", file=sys.stderr)
            continue
        tk_tag = {
            True: ":white_check_mark: taken",
            False: ":x: passed",
            None: ":grey_question: unmarked",
        }[out["taken"]]
        av = (a.get("atlas") or {}).get("verdict", "—")
        lines.append(
            f"• {a['ticker']} {a['alert_type']} · sys exit {out['exit_ema9_pct']:+.2f}% "
            f"({out['r_multiple']}R) · MAE {out['mae_pct']:+.2f}% · oracle {out['oracle_pct']:+.2f}% "
            f"· Atlas {av} · {tk_tag}"
        )
    if len(lines) > 1 and TOK and CHAN:
        requests.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {TOK}"},
            json={"channel": CHAN, "text": "\n".join(lines)},
            timeout=10,
        )
    print("\n".join(lines))


if __name__ == "__main__":
    main()
