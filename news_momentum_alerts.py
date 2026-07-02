#!/usr/bin/env python3
"""
news_momentum_alerts.py — Setup Sniper: News Momentum module (3 tiers)
Posts to a DEDICATED Slack channel (separate from #alerts / #sniper-watch).

Tier 1  MOMENTUM IGNITION   intraday 5m anomaly detector (news footprint)
Tier 2  NEWS TREND DAY      16:10 ET classifier -> arms tier 3 for next session
Tier 3  DAY-2 RETEST        ETH 200EMA tag alert + 9EMA reclaim trigger alert
Tier 3  [PAPER] SHORT       log-only mirror of day-2 for DOWN trend days

IMPORTANT: Tier 3 uses EXTENDED-HOURS bars (prepost=True). The ETH 5m 200EMA
is a different line than the RTH 200EMA your scanner computes today.

Cron (VPS, ET):
  */5 9-15 * * 1-5   python news_momentum_alerts.py --mode intraday  # tier1 guarded 09:35-15:45
  10 16 * * 1-5      python news_momentum_alerts.py --mode eod       # 16:10 settled close

Env: SLACK_BOT_TOKEN, NEWS_MOMO_CHANNEL (channel ID of the new channel)
"""
from dotenv import load_dotenv

load_dotenv()

import argparse
import json
import os
import sys
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yfinance as yf

ET = ZoneInfo("America/New_York")
STATE = Path(os.getenv("DATA_DIR", "data")) / "news_momo_state.json"

# ----------------------------- CONFIG ---------------------------------------
WATCHLIST = ["MU", "NVDA", "AMD", "AVGO", "SMCI", "MRVL", "WDC", "STX",
             "QQQ", "SPY", "SMH", "SOXL", "TQQQ", "COIN", "HOOD", "PLTR"]

T1_VOL_MULT   = 4.0    # bar volume >= 4x same-slot median across prior days
T1_RANGE_MULT = 2.5    # bar range  >= 2.5x trailing 20-bar avg range
T1_CLOSE_POS  = 0.25   # close in top/bottom 25% of bar
T1_LOOKBACK   = 20

T2_ATR_MULT   = 1.0    # |O->C| > max(T2_ABS_FLOOR, 1.0x ATR20%) — calibrated on MU 2y
T2_ABS_FLOOR  = 0.05   # 5% absolute floor; VOLUME IS NOT A GATE (saturates in parabolas)
T2_CLOSE_ZONE = 1/3    # close in top third (up) / bottom third (down) of range

T3_TAG_PCT    = 0.005  # low within 0.5% ABOVE the ETH 5m 200EMA
T3_TAG_FLOOR  = 0.010  # ...and no more than 1.0% BELOW it (a -2% pierce is a
                       # breakdown, not a retest — AMD 2026-07-01 lesson)
T3_WINDOW_END = dtime(11, 0)   # tag must occur in first 90 min
T3_EXT_SCALE  = 0.01   # extension exit zone 1: price >= 1% above 5m 9EMA (scale out)
T3_EXT_FULL   = 0.02   # extension exit zone 2: >= 2% (median day-2 max stretch — pullback likely)
# -----------------------------------------------------------------------------


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(s):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1, default=str))


def post_slack(text: str):
    tok, chan = os.environ.get("SLACK_BOT_TOKEN"), os.environ.get("NEWS_MOMO_CHANNEL")
    if not tok or not chan:
        print(f"[DRY-RUN no slack creds] {text}")
        return
    r = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {tok}"},
        json={"channel": chan, "text": text},
        timeout=10,
    )
    ok = r.ok and r.json().get("ok")
    if not ok:
        print(f"slack error: {r.text}", file=sys.stderr)


def now_et():
    return datetime.now(ET)


def stamp():
    return now_et().strftime("%Y-%m-%d %H:%M:%S EDT")


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def get_5m(ticker, prepost):
    df = yf.download(
        ticker, period="5d", interval="5m", prepost=prepost,
        auto_adjust=False, progress=False,
    )
    if df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna().tz_convert(ET)


# ============================ TIER 1: IGNITION ================================
def tier1(state):
    # Guard: only evaluate 09:35-15:45 ET. Closing-auction bars (15:50+) and
    # after-hours cron runs produce guaranteed false volume anomalies.
    t = now_et().time()
    if not (dtime(9, 35) <= t <= dtime(15, 45)):
        return
    today = now_et().strftime("%Y-%m-%d")
    fired = state.setdefault("t1_fired", {}).setdefault(today, [])
    for tk in WATCHLIST:
        df = get_5m(tk, prepost=False)
        if df is None:
            continue
        g = df[df.index.date == now_et().date()].between_time("09:30", "15:45")
        if len(g) < 3:
            continue
        bar = g.iloc[-1]
        # Volume smile normalization: compare vs the SAME 5-min slot on prior
        # days, not the trailing median. Intraday volume is U-shaped; trailing
        # medians make every open/close bar look anomalous.
        slot = bar.name.time()
        prior = df[(df.index.time == slot) & (df.index.date < now_et().date())]
        hist = df.between_time("09:30", "15:45").tail(T1_LOOKBACK + 1).iloc[:-1]
        if len(hist) < T1_LOOKBACK // 2 or len(prior) < 2:
            continue
        med_vol = prior.Volume.median()
        avg_rng = (hist.High - hist.Low).mean()
        rng = bar.High - bar.Low
        if rng <= 0 or med_vol <= 0:
            continue
        pos = (bar.Close - bar.Low) / rng
        tp = (g.High + g.Low + g.Close) / 3
        vwap = float(((tp * g.Volume).cumsum() / g.Volume.cumsum()).iloc[-1])
        up = (
            (pos >= 1 - T1_CLOSE_POS)
            and (bar.Close >= g.High.iloc[:-1].max() or bar.Close > vwap >= g.Open.iloc[-1])
        )
        dn = (
            (pos <= T1_CLOSE_POS)
            and (bar.Close <= g.Low.iloc[:-1].min() or bar.Close < vwap <= g.Open.iloc[-1])
        )
        if not (bar.Volume >= T1_VOL_MULT * med_vol and rng >= T1_RANGE_MULT * avg_rng and (up or dn)):
            continue
        side = "UP" if up else "DOWN"
        key = f"{tk}:{side}"
        if key in fired:
            continue
        fired.append(key)
        post_slack(
            f":zap: {tk} MOMENTUM IGNITION {side} · NEWS FOOTPRINT · "
            f"[vol {bar.Volume/med_vol:.1f}x · range {rng/avg_rng:.1f}x] · "
            f"P ${bar.Close:.2f} [{stamp()}]"
        )


# ============================ TIER 2: TREND DAY ===============================
def tier2(state):
    today = now_et().strftime("%Y-%m-%d")
    flags = state.setdefault("trend_days", {})
    for tk in WATCHLIST:
        d = yf.download(tk, period="60d", interval="1d", auto_adjust=False, progress=False)
        if d.empty:
            continue
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        d = d.dropna()
        o, h, l, c, v = [d[x].iloc[-1] for x in ["Open", "High", "Low", "Close", "Volume"]]
        tr = pd.concat(
            [d.High - d.Low, (d.High - d.Close.shift()).abs(), (d.Low - d.Close.shift()).abs()],
            axis=1,
        ).max(axis=1)
        atr_pct = float((tr.rolling(20).mean().iloc[-1]) / c)
        vol20 = float(d.Volume.tail(21).iloc[:-1].mean())
        oc = (c - o) / o
        rng = h - l
        if rng <= 0:
            continue
        close_pos = (c - l) / rng
        thr = max(T2_ABS_FLOOR, T2_ATR_MULT * atr_pct)
        strong = abs(oc) > thr * 1.1
        if abs(oc) > thr:
            if oc > 0 and close_pos > 1 - T2_CLOSE_ZONE:
                side = "UP"
            elif oc < 0 and close_pos < T2_CLOSE_ZONE:
                side = "DOWN"
            else:
                continue
            if strong:
                flags[tk] = {"date": today, "side": side, "close": round(float(c), 2)}
            post_slack(
                f":rotating_light: {tk} NEWS TREND DAY {side} · O->C {oc*100:+.1f}% "
                f"({abs(oc)/atr_pct:.1f}x ATR · vol {v/vol20:.1f}x info) · C ${c:.2f} · "
                f"{'DAY-2 RETEST armed for next session' if strong else 'marginal signal — NOT armed'} "
                f"[{stamp()}]"
            )


# ============================ TIER 3: DAY-2 RETEST (LONG) =====================
def tier3(state):
    today = now_et().strftime("%Y-%m-%d")
    t3 = state.setdefault("t3_fired", {}).setdefault(today, {})
    for tk, flag in list(state.get("trend_days", {}).items()):
        if flag["date"] == today or flag["side"] != "UP":
            continue
        df = get_5m(tk, prepost=True)
        if df is None:
            continue
        df["e200"], df["e9"] = ema(df.Close, 200), ema(df.Close, 9)
        g = df[df.index.date == now_et().date()].between_time("09:30", "15:55")
        if g.empty:
            continue
        st = t3.setdefault(tk, {"tag": False, "reclaim": False, "tag_time": None})
        first90 = g[g.index.time <= T3_WINDOW_END]
        tagbars = first90[
            (first90.Low <= first90.e200 * (1 + T3_TAG_PCT))
            & (first90.Low >= first90.e200 * (1 - T3_TAG_FLOOR))
        ]
        if not tagbars.empty and not st["tag"]:
            st["tag"] = True
            st["tag_time"] = tagbars.index[0].isoformat()
            b = tagbars.iloc[0]
            post_slack(
                f":dart: {tk} DAY-2 RETEST · low ${b.Low:.2f} tagged ETH 5m 200EMA "
                f"${b.e200:.2f} · watch 9EMA reclaim [{stamp()}]"
            )
        if st["tag"] and not st["reclaim"]:
            t0 = pd.Timestamp(st["tag_time"]) if st.get("tag_time") else (
                tagbars.index[0] if not tagbars.empty else None
            )
            if t0 is None:
                continue
            after = g[g.index > t0]
            rec = after[after.Close > after.e9]
            if not rec.empty:
                st["reclaim"] = True
                st["reclaim_ts"] = str(rec.index[0])
                b = rec.iloc[0]
                stop = float(g.loc[:rec.index[0]].Low.min())
                post_slack(
                    f":large_green_circle: {tk} DAY-2 RECLAIM LONG · ATTENTION ALERT "
                    f"(discretionary — not auto-entry) · E ${b.Close:.2f} / S ${stop:.2f} "
                    f"· prior session {flag['side']} trend day [{stamp()}]"
                )
        if st.get("reclaim") and st.get("reclaim_ts"):
            post = g[g.index > pd.Timestamp(st["reclaim_ts"])]
            if not post.empty:
                bar = post.iloc[-1]
                stretch = bar.High / bar.e9 - 1
                if stretch >= T3_EXT_FULL and not st.get("ext2"):
                    st["ext2"] = True
                    post_slack(
                        f":octagonal_sign: {tk} EXTENSION ZONE 2 · price {stretch*100:.1f}% above 5m 9EMA "
                        f"(median day-2 max stretch) · pullback likely — final scale "
                        f"${bar.Close:.2f} [{stamp()}]"
                    )
                elif stretch >= T3_EXT_SCALE and not st.get("ext1"):
                    st["ext1"] = True
                    post_slack(
                        f":warning: {tk} EXTENSION ZONE 1 · price {stretch*100:.1f}% above 5m 9EMA · "
                        f"begin scaling out ${bar.Close:.2f} [{stamp()}]"
                    )
        if flag["date"] < today and (st["reclaim"] or now_et().time() > dtime(11, 30)):
            if now_et().time() > dtime(15, 50):
                state["trend_days"].pop(tk, None)


# ============================ TIER 3: [PAPER] SHORT ===========================
def tier3_paper_short(state):
    today = now_et().strftime("%Y-%m-%d")
    t3 = state.setdefault("t3_paper_fired", {}).setdefault(today, {})
    for tk, flag in list(state.get("trend_days", {}).items()):
        if flag["date"] == today or flag["side"] != "DOWN":
            continue
        df = get_5m(tk, prepost=True)
        if df is None:
            continue
        df["e200"], df["e9"] = ema(df.Close, 200), ema(df.Close, 9)
        g = df[df.index.date == now_et().date()].between_time("09:30", "15:55")
        if g.empty:
            continue
        st = t3.setdefault(tk, {"tag": False, "reclaim": False, "tag_time": None})
        first90 = g[g.index.time <= T3_WINDOW_END]
        tagbars = first90[
            (first90.High >= first90.e200 * (1 - T3_TAG_PCT))
            & (first90.High <= first90.e200 * (1 + T3_TAG_FLOOR))
        ]
        if not tagbars.empty and not st["tag"]:
            st["tag"] = True
            st["tag_time"] = tagbars.index[0].isoformat()
            b = tagbars.iloc[0]
            post_slack(
                f":test_tube: [PAPER] {tk} DAY-2 RETEST SHORT · high ${b.High:.2f} tagged ETH 5m 200EMA "
                f"${b.e200:.2f} · watch 9EMA reclaim below [{stamp()}]"
            )
        if st["tag"] and not st["reclaim"]:
            t0 = pd.Timestamp(st["tag_time"]) if st.get("tag_time") else (
                tagbars.index[0] if not tagbars.empty else None
            )
            if t0 is None:
                continue
            after = g[g.index > t0]
            rec = after[after.Close < after.e9]
            if not rec.empty:
                st["reclaim"] = True
                st["reclaim_ts"] = str(rec.index[0])
                b = rec.iloc[0]
                post_slack(
                    f":test_tube: [PAPER] {tk} DAY-2 RECLAIM SHORT · observe only · "
                    f"P ${b.Close:.2f} · prior session {flag['side']} trend day [{stamp()}]"
                )
        if st.get("reclaim") and st.get("reclaim_ts"):
            post = g[g.index > pd.Timestamp(st["reclaim_ts"])]
            if not post.empty:
                bar = post.iloc[-1]
                stretch = 1 - bar.Low / bar.e9
                if stretch >= T3_EXT_FULL and not st.get("ext2"):
                    st["ext2"] = True
                    post_slack(
                        f":test_tube: [PAPER] {tk} EXTENSION ZONE 2 SHORT · price {stretch*100:.1f}% below 5m 9EMA "
                        f"· bounce likely — observe ${bar.Close:.2f} [{stamp()}]"
                    )
                elif stretch >= T3_EXT_SCALE and not st.get("ext1"):
                    st["ext1"] = True
                    post_slack(
                        f":test_tube: [PAPER] {tk} EXTENSION ZONE 1 SHORT · price {stretch*100:.1f}% below 5m 9EMA "
                        f"· observe ${bar.Close:.2f} [{stamp()}]"
                    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["intraday", "eod"], required=True)
    args = ap.parse_args()
    state = load_state()
    if args.mode == "intraday":
        tier1(state)
        tier3(state)
        tier3_paper_short(state)
    else:
        tier2(state)
    save_state(state)


if __name__ == "__main__":
    main()
