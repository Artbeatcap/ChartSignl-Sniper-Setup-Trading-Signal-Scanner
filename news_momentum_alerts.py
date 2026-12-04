#!/usr/bin/env python3
"""
news_momentum_alerts.py — Setup Sniper: News Momentum module
Posts to a DEDICATED Slack channel (separate from #alerts / #sniper-watch).

Tier 0  PM UNIVERSE DISCOVERY  full-market pre-market scan -> dynamic watchlist
Tier 1  MOMENTUM IGNITION       intraday 5m anomaly detector (news footprint)
Tier 1.5 NEWS ANCHOR RETEST     multi-day sweep/reclaim after news trend day
Tier 2  NEWS TREND DAY          16:10 ET classifier -> arms tier 3 for next session
Tier 3  DAY-2 RETEST            ETH 200EMA tag alert + 9EMA reclaim entry alert
Tier 3  [PAPER] SHORT           log-only mirror of day-2 for DOWN trend days

IMPORTANT: Tier 3 uses EXTENDED-HOURS bars (prepost=True). The ETH 5m 200EMA
is a different line than the RTH 200EMA your scanner computes today.

Cron (VPS, ET):
  0 7,8 * * 1-5      python news_momentum_alerts.py --mode premarket
  45 8 * * 1-5       python news_momentum_alerts.py --mode premarket
  15 9 * * 1-5       python news_momentum_alerts.py --mode premarket
  20 9 * * 1-5       python news_momentum_alerts.py --mode brief
  */5 9-15 * * 1-5   python news_momentum_alerts.py --mode intraday
  10 16 * * 1-5      python news_momentum_alerts.py --mode eod

Env: SLACK_BOT_TOKEN, NEWS_MOMO_CHANNEL, MASSIVE_API_KEY (optional; tier 0 full-market)
     CHARTSIGNL_URL, INTERNAL_API_KEY (optional; Atlas second opinion + Signals feed)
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
WATCHLIST = ["META", "MU", "NVDA", "AMD", "AVGO", "SMCI", "MRVL", "WDC", "STX",
             "QQQ", "SPY", "SMH", "SOXL", "TQQQ", "COIN", "HOOD", "PLTR"]

T1_VOL_MULT   = 3.0    # bar volume >= 3x same-slot median (v1.2: was 4x)
T1_RANGE_MULT = 2.0    # bar range  >= 2x trailing avg (v1.2: was 2.5x)
T1_CLOSE_POS  = 0.25   # close in top/bottom 25% of bar
T1_LOOKBACK   = 20

T2_ATR_MULT   = 1.0    # |O->C| > max(T2_ABS_FLOOR, 1.0x ATR20%)
T2_ABS_FLOOR  = 0.05   # 5% absolute floor; VOLUME IS NOT A GATE
T2_CLOSE_ZONE = 1/3    # close in top third (up) / bottom third (down) of range

T3_TAG_PCT    = 0.005  # low within 0.5% ABOVE the ETH 5m 200EMA
T3_TAG_FLOOR  = 0.010  # ...and no more than 1.0% BELOW it
T3_WINDOW_END = dtime(11, 0)   # tag must occur in first 90 min
T3_EXT_SCALE  = 0.01   # extension exit zone 1: price >= 1% above 5m 9EMA
T3_EXT_FULL   = 0.02   # extension exit zone 2: >= 2%

T0_MIN_GAP    = 0.04   # |PM change vs prev close| >= 4%
T0_MIN_PRICE  = 10.0   # hard low-float/low-price exclusion (CCTG lesson)
T0_MIN_DOLVOL = 15e6   # v1.8: was $3M — too permissive
T0_MIN_ADV    = 20e6   # 20-day avg dollar volume floor
T0_MAX_ALERTS = 8      # per run (was 15)
T0_EXCLUDE_LEVERAGED = True
T0_EXPIRE     = 5      # dynamic names stay watched for 5 sessions

# ETFs the trader actually trades — exempt from the derivative filter.
# NOTE: SOXL is deliberately NOT here (not traded; ATR/gap would dominate).
TRADED_ETFS = {"IBIT", "SLV", "UNG", "USO", "UCO"}
# Commodity/asset ETFs: proportional ATR gate instead of 5% absolute floor.
COMMODITY_ETFS = {"UNG", "UCO", "USO", "SLV", "IBIT"}
T2_ETF_ATR_MULT = 1.5

T15_MAX_SESSIONS = 10
T15_INVALID_PCT  = 0.01   # daily close 1% below pre-news close = news move failed

# ---- CONDITIONAL REGIME SETUPS (options premium selling) --------------------
# Manual switch only — module nominates, never self-arms.
#   python news_momentum_alerts.py --mode regime --set cold_snap=on
#   python news_momentum_alerts.py --mode regime --set war_premium=off
REGIME_INSTRUMENTS = {
    "cold_snap":   ["UNG", "EQT"],
    "war_premium": ["USO", "XOM"],
}
IV_RANK_SELL_MIN = 50
SHORT_STRIKE_SD  = 1.5

RISK_PER_TRADE = float(os.environ.get("RISK_PER_TRADE", 5000))
CHARTSIGNL_URL = os.environ.get("CHARTSIGNL_URL", "http://localhost:4000")
INTERNAL_KEY = os.environ.get("INTERNAL_API_KEY", "")
# -----------------------------------------------------------------------------

# Single-stock and leveraged/inverse ETF families (derivatives of an underlying).
LEVERAGED_TICKERS = {
    "MUU", "MUZ", "MULL", "SNDU", "SNDG", "WDCX", "SKHY", "SKHX", "SKHU", "SKUU", "SKDD",
    "ASMG", "ASMU", "PLTU", "PLTD", "CRDU", "CRDD", "MSTZ", "MSTU", "MSTX", "GDXU", "GDXD",
    "NVDL", "NVD", "NVDU", "NVDD", "TSLL", "TSLQ", "TSLS", "AMDL", "AMUU", "AMDD", "METU", "METD",
    "AAPU", "AAPD", "GGLL", "GGLS", "AMZU", "AMZD", "MSFU", "MSFD", "CONL", "CONI", "HOOX",
    "SOXL", "SOXS", "TQQQ", "SQQQ", "QLD", "QID", "SPXL", "SPXU", "SPXS", "UPRO", "TNA", "TZA",
    "TECL", "TECS", "LABU", "LABD", "FNGU", "FNGD", "BULZ", "BERZ", "KORU", "YINN", "YANG",
    "AGQ", "ZSL", "UCO", "SCO", "BOIL", "KOLD", "DRIP", "GUSH", "JNUG", "JDST", "NUGT", "DUST",
    "SPDN", "SPUU", "UDOW", "SDOW", "URTY", "SRTY", "CWEB", "EDC", "EDZ", "DRN", "DRV", "ERX", "ERY",
}
LEVERAGED_SUFFIX_HINT = ("2X", "3X")


def load_state():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(s):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(s, indent=1, default=str))


def post_slack(text: str):
    """Returns the Slack message ts (needed for reaction-based journal capture)."""
    tok, chan = os.environ.get("SLACK_BOT_TOKEN"), os.environ.get("NEWS_MOMO_CHANNEL")
    if not tok or not chan:
        print(f"[DRY-RUN no slack creds] {text}")
        return None
    r = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {tok}"},
        json={"channel": chan, "text": text},
        timeout=10,
    )
    j = r.json() if r.ok else {}
    if not j.get("ok"):
        print(f"slack error: {r.text}", file=sys.stderr)
        return None
    return j.get("ts")


def now_et():
    return datetime.now(ET)


def stamp():
    return now_et().strftime("%Y-%m-%d %H:%M:%S EDT")


def is_derivative(ticker: str) -> bool:
    if ticker in TRADED_ETFS:
        return False
    return (
        ticker in LEVERAGED_TICKERS
        or any(ticker.endswith(s) for s in LEVERAGED_SUFFIX_HINT)
    )


def adv_dollar(ticker: str) -> float:
    """20-day average dollar volume — the durable liquidity test."""
    try:
        d = yf.download(
            ticker, period="2mo", interval="1d",
            auto_adjust=False, progress=False,
        )
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        d = d.dropna()
        if len(d) < 10:
            return 0.0
        return float(d.Volume.tail(20).mean() * d.Close.iloc[-1])
    except Exception:
        return 0.0


def active_watchlist(state):
    """Static core + traded ETFs + tier-0 discovered names (auto-expiring)."""
    today = now_et().strftime("%Y-%m-%d")
    dyn = state.setdefault("dynamic_watch", {})
    for t in [t for t, meta in dyn.items() if meta["expires"] < today]:
        dyn.pop(t)
    live = [t for t, meta in dyn.items() if meta["expires"] >= today]
    return list(dict.fromkeys(WATCHLIST + sorted(TRADED_ETFS) + live))


def ema(s, n):
    return s.ewm(span=n, adjust=False).mean()


def size_line(entry: float, stop: float) -> str:
    risk = abs(entry - stop)
    if risk <= 0:
        return ""
    sh = int(RISK_PER_TRADE / risk)
    return (
        f" · SIZE {sh} sh (${sh * entry / 1000:.0f}K notional, ${RISK_PER_TRADE:.0f} risk, "
        f"{risk / entry * 100:.1f}% stop)"
    )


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


def _massive_base_url():
    return (
        os.environ.get("MASSIVE_BASE_URL")
        or os.environ.get("POLYGON_BASE_URL")
        or "https://api.massive.com"
    ).rstrip("/")


def fetch_market_snapshot(api_key: str) -> list[dict]:
    """Full US equities snapshot (paginated). One credential, ~13k tickers."""
    tickers: list[dict] = []
    url = f"{_massive_base_url()}/v2/snapshot/locale/us/markets/stocks/tickers"
    params: dict | None = {"apiKey": api_key}
    while url:
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        data = r.json()
        tickers.extend(data.get("tickers", []))
        url = data.get("next_url")
        params = None
    return tickers


# ===================== TIER 0: PRE-MARKET UNIVERSE DISCOVERY =================
def tier0(state):
    """Scan the market pre-market for abnormal movers; inject into dynamic watchlist."""
    today = now_et().strftime("%Y-%m-%d")
    fired = state.setdefault("t0_fired", {}).setdefault(today, [])
    dyn = state.setdefault("dynamic_watch", {})
    api_key = os.environ.get("MASSIVE_API_KEY") or os.environ.get("POLYGON_API_KEY")
    movers = []
    if api_key:
        try:
            for t in fetch_market_snapshot(api_key):
                pc = (t.get("prevDay") or {}).get("c") or 0
                lp = (t.get("lastTrade") or {}).get("p") or 0
                mn = t.get("min") or {}
                dv = (mn.get("av") or 0) * (mn.get("vw") or lp)
                if not pc or not lp or lp < T0_MIN_PRICE:
                    continue
                chg = lp / pc - 1
                if abs(chg) >= T0_MIN_GAP and dv >= T0_MIN_DOLVOL:
                    movers.append((t["ticker"], chg, lp, dv))
        except Exception as e:
            print(f"tier0 snapshot error: {e}", file=sys.stderr)
    else:
        for tk in WATCHLIST:
            df = get_5m(tk, prepost=True)
            if df is None or df.empty:
                continue
            d = yf.download(tk, period="5d", interval="1d", auto_adjust=False, progress=False)
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            if d.empty:
                continue
            pc, lp = float(d.Close.iloc[-1]), float(df.Close.iloc[-1])
            chg = lp / pc - 1
            if abs(chg) >= T0_MIN_GAP and lp >= T0_MIN_PRICE:
                movers.append((tk, chg, lp, float("nan")))
    if T0_EXCLUDE_LEVERAGED:
        movers = [m for m in movers if not is_derivative(m[0])]
    screened = []
    for tk, chg, lp, dv in sorted(movers, key=lambda x: -abs(x[1])):
        if len(screened) >= T0_MAX_ALERTS:
            break
        adv = adv_dollar(tk)
        if adv < T0_MIN_ADV:
            print(
                f"tier0 skip {tk}: ADV ${adv/1e6:.1f}M < ${T0_MIN_ADV/1e6:.0f}M",
                file=sys.stderr,
            )
            continue
        screened.append((tk, chg, lp, dv, adv))
    exp = (now_et() + pd.Timedelta(days=T0_EXPIRE + 2)).strftime("%Y-%m-%d")
    for tk, chg, lp, dv, adv in screened:
        if tk in fired:
            continue
        fired.append(tk)
        dyn[tk] = {"added": today, "expires": exp, "pm_chg": round(chg * 100, 1)}
        dvs = f" · PM $vol ${dv/1e6:.0f}M" if dv == dv else ""
        post_slack(
            f":satellite: {tk} PM MOVER {'UP' if chg > 0 else 'DOWN'} "
            f"{chg*100:+.1f}% vs prev close · ${lp:.2f}{dvs} · ADV ${adv/1e6:.0f}M "
            f"· added to dynamic watchlist ({T0_EXPIRE} sessions) [{stamp()}]"
        )


# ============================ TIER 1: IGNITION ================================
def tier1(state):
    t = now_et().time()
    if not (dtime(9, 35) <= t <= dtime(15, 45)):
        return
    today = now_et().strftime("%Y-%m-%d")
    fired = state.setdefault("t1_fired", {}).setdefault(today, [])
    pend = state.setdefault("t1_pending", {})
    for k in [k for k in pend if not k.startswith(f"{today}:")]:
        pend.pop(k, None)
    for tk in active_watchlist(state):
        df = get_5m(tk, prepost=False)
        if df is None:
            continue
        g = df[df.index.date == now_et().date()].between_time("09:30", "15:45")
        if len(g) < 3:
            continue
        bar = g.iloc[-1]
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
        anomaly = bar.Volume >= T1_VOL_MULT * med_vol and rng >= T1_RANGE_MULT * avg_rng
        pkey = f"{today}:{tk}"
        side = None
        if anomaly and (up or dn):
            side = "UP" if up else "DOWN"
        elif anomaly:
            pend[pkey] = {
                "hi": float(bar.High),
                "lo": float(bar.Low),
                "vm": round(float(bar.Volume / med_vol), 1),
                "rm": round(float(rng / avg_rng), 1),
            }
            continue
        elif pkey in pend:
            p = pend[pkey]
            if bar.Close > p["hi"]:
                side = "UP"
            elif bar.Close < p["lo"]:
                side = "DOWN"
            if side:
                pend.pop(pkey)
                key = f"{tk}:{side}"
                if key in fired:
                    continue
                fired.append(key)
                post_slack(
                    f":zap: {tk} MOMENTUM IGNITION {side} · NEWS FOOTPRINT (2-bar confirm) · "
                    f"[vol {p['vm']}x · range {p['rm']}x] · P ${bar.Close:.2f} [{stamp()}]"
                )
            continue
        if side is None:
            continue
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
    for tk in [k for k, v in flags.items() if v["date"] < today]:
        flags.pop(tk)
    for tk in active_watchlist(state):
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
        if not (atr_pct == atr_pct) or len(d) < 25:
            print(f"tier2 skip {tk}: insufficient history for ATR", file=sys.stderr)
            continue
        if is_derivative(tk):
            print(f"tier2 skip {tk}: leveraged derivative", file=sys.stderr)
            continue
        if tk in COMMODITY_ETFS:
            thr = T2_ETF_ATR_MULT * atr_pct
        else:
            thr = max(T2_ABS_FLOOR, T2_ATR_MULT * atr_pct)
        strong = abs(oc) > thr * 1.1
        if abs(oc) > thr:
            if oc > 0 and close_pos > 1 - T2_CLOSE_ZONE:
                side = "UP"
            elif oc < 0 and close_pos < T2_CLOSE_ZONE:
                side = "DOWN"
            else:
                continue
            akey = f"{today}:{tk}"
            already = state.setdefault("t2_alerted", [])
            if akey in already:
                continue
            already.append(akey)
            if strong:
                flags[tk] = {"date": today, "side": side, "close": round(float(c), 2)}
                if side == "UP" and len(d) >= 2:
                    state.setdefault("anchors", {})[tk] = {
                        "date": today,
                        "prenews": round(float(d.Close.iloc[-2]), 2),
                        "news_open": round(float(o), 2),
                        "sessions": 0,
                        "cons_low": None,
                        "swept": False,
                        "reclaimed": False,
                    }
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
        if (
            not st.get("gaphold")
            and not st["tag"]
            and now_et().time() >= dtime(10, 30)
            and g.Open.iloc[0] > flag["close"] * 1.02
            and g.Low.min() > g.e200.iloc[0] * (1 + T3_TAG_PCT)
        ):
            st["gaphold"] = True
            post_slack(
                f":mag: {tk} DAY-2 GAP-HOLD (observation) · gapped "
                f"{(g.Open.iloc[0]/flag['close']-1)*100:+.1f}% and holding above 200EMA — "
                f"no retest; logging alternate continuation mode [{stamp()}]"
            )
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
                window = df.loc[:rec.index[0]].tail(100)
                atlas = atlas_read(tk, window, "long", float(b.Close), stop)
                _ts = post_slack(
                    f":large_green_circle: {tk} DAY-2 RECLAIM LONG · ATTENTION ALERT "
                    f"(discretionary — not auto-entry) · E ${b.Close:.2f} / S ${stop:.2f}"
                    f"{size_line(float(b.Close), stop)} "
                    f"· prior session {flag['side']} trend day{atlas_line(atlas)} [{stamp()}]"
                )
                feed_alert(
                    ticker=tk,
                    tier="t3",
                    side="long",
                    alert_type="day2_reclaim",
                    entry=float(b.Close),
                    stop=stop,
                    atlas=atlas,
                    slack_ts=_ts,
                    levels={"e200": float(g.e200.iloc[-1])},
                )
                chart_card(
                    tk, g,
                    entry=(rec.index[0], float(b.Close)),
                    stop=stop,
                    levels={"5m 200EMA": float(g.e200.iloc[-1])},
                    title=f"{tk} DAY-2 RECLAIM",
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
                f":dart: [PAPER] {tk} DAY-2 RETEST SHORT · high ${b.High:.2f} into ETH 5m "
                f"200EMA ${b.e200:.2f} · log-only, collecting sample [{stamp()}]"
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
                    f":small_red_triangle_down: [PAPER] {tk} DAY-2 REJECT SHORT · E ${b.Close:.2f} "
                    f"/ S ${float(g.loc[:rec.index[0]].High.max()):.2f} · log-only [{stamp()}]"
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


# ====================== TIER 1.5: NEWS ANCHOR RETEST ========================
def tier15(state):
    """Multi-day sweep-and-reclaim after a news trend day (META 7/1->7/9 pattern)."""
    today = now_et().date()
    for tk, a in list(state.get("anchors", {}).items()):
        adate = pd.Timestamp(a["date"]).date()
        if adate == today:
            continue
        df = get_5m(tk, prepost=False)
        if df is None:
            continue
        df = df.between_time("09:30", "15:55")
        df["e9"] = ema(df.Close, 9)
        digestion = df[(df.index.date > adate) & (df.index.date < today)]
        sessions = len(set(digestion.index.date))
        a["sessions"] = sessions
        if sessions >= T15_MAX_SESSIONS:
            state["anchors"].pop(tk)
            continue
        dcl = digestion.groupby(digestion.index.date).Close.last()
        if len(dcl) and (dcl < a["prenews"] * (1 - T15_INVALID_PCT)).any():
            post_slack(
                f":x: {tk} NEWS ANCHOR invalidated · closed below pre-news "
                f"${a['prenews']:.2f} · tracking stopped [{stamp()}]"
            )
            state["anchors"].pop(tk)
            continue
        if sessions < 1:
            continue
        a["cons_low"] = round(float(digestion.Low.min()), 2)
        g = df[df.index.date == today]
        if g.empty:
            continue
        if not a["swept"]:
            sw = g[g.Low < a["cons_low"]]
            if not sw.empty and g.Low.min() > a["prenews"] * (1 - T15_INVALID_PCT):
                a["swept"] = True
                a["sweep_ts"] = str(sw.index[0])
                post_slack(
                    f":small_orange_diamond: {tk} NEWS ANCHOR SWEEP · undercut post-news "
                    f"consolidation low ${a['cons_low']:.2f} (session {sessions+1} after news, "
                    f"pre-news ${a['prenews']:.2f}) · watch reclaim [{stamp()}]"
                )
        if a["swept"] and not a["reclaimed"]:
            post = g[g.index > pd.Timestamp(a["sweep_ts"])]
            rec = post[(post.Close > post.e9) & (post.Close > a["cons_low"])]
            if not rec.empty:
                a["reclaimed"] = True
                b = rec.iloc[0]
                stop = float(g.Low.min())
                window = df.loc[:rec.index[0]].tail(100)
                atlas = atlas_read(tk, window, "long", float(b.Close), stop)
                _ts = post_slack(
                    f":large_green_circle: {tk} ANCHOR RECLAIM LONG · swing entry · "
                    f"E ${b.Close:.2f} / S ${stop:.2f} (sweep low)"
                    f"{size_line(float(b.Close), stop)} · scale out in thirds "
                    f"into extension · ATTENTION ALERT (discretionary){atlas_line(atlas)} [{stamp()}]"
                )
                feed_alert(
                    ticker=tk,
                    tier="t15",
                    side="long",
                    alert_type="anchor_reclaim",
                    entry=float(b.Close),
                    stop=stop,
                    atlas=atlas,
                    slack_ts=_ts,
                    levels={"prenews": a["prenews"], "cons_low": a["cons_low"]},
                )
                chart_card(
                    tk, g,
                    entry=(rec.index[0], float(b.Close)),
                    stop=stop,
                    levels={"pre-news": a["prenews"], "cons low": a["cons_low"]},
                    title=f"{tk} ANCHOR RECLAIM",
                )
                state["anchors"].pop(tk)


# ===================== CHARTSIGNL INTEGRATION (same VPS) =====================
def atlas_read(tk, bars, side, entry, stop):
    """Ask ChartSignl's Atlas pipeline for an independent read on the signal.
    Returns dict or None. Fire-and-forget philosophy: never block an alert."""
    if not INTERNAL_KEY:
        return None
    try:
        data = [
            dict(
                timestamp=int(pd.Timestamp(ts).timestamp() * 1000),
                date=pd.Timestamp(ts).isoformat(),
                open=float(r.Open),
                high=float(r.High),
                low=float(r.Low),
                close=float(r.Close),
                volume=float(r.Volume),
            )
            for ts, r in bars.iterrows()
        ]
        if len(data) < 20:
            return None
        r = requests.post(
            f"{CHARTSIGNL_URL}/api/internal/signal-analysis",
            headers={"X-Internal-Key": INTERNAL_KEY},
            json={
                "symbol": tk,
                "interval": "5m",
                "data": data,
                "signal": {"side": side, "entry": entry, "stop": stop},
            },
            timeout=25,
        )
        j = r.json()
        return j.get("atlas") if j.get("success") else None
    except Exception as e:
        print(f"atlas_read error: {e}", file=sys.stderr)
        return None


def atlas_line(a):
    if not a:
        return ""
    icons = {
        "supports": ":white_check_mark:",
        "neutral": ":heavy_minus_sign:",
        "contradicts": ":no_entry:",
    }
    return (
        f"\n{icons.get(a.get('verdict'), '')} Atlas {a.get('verdict', '?').upper()} "
        f"({a.get('confidence', '?')}%) · {a.get('headline', '')} · "
        f"invalidation: {a.get('invalidation', '—')}"
    )


def feed_alert(**kw):
    """Persist alert to Supabase (in-app Signals feed) via internal route."""
    if not INTERNAL_KEY:
        return
    try:
        requests.post(
            f"{CHARTSIGNL_URL}/api/internal/sniper-alert",
            headers={"X-Internal-Key": INTERNAL_KEY},
            json=kw,
            timeout=10,
        )
    except Exception as e:
        print(f"feed_alert error: {e}", file=sys.stderr)


# ========================== CHART CARDS (Slack PNG) ==========================
def chart_card(tk, g, entry=None, stop=None, levels=None, title=""):
    """Render an annotated 5m chart PNG and attach it to the channel. Fails silently."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(9, 4.5), dpi=110)
        x = range(len(g))
        for i, (_, r) in enumerate(g.iterrows()):
            clr = "#26a69a" if r.Close >= r.Open else "#ef5350"
            ax.plot([i, i], [r.Low, r.High], color=clr, lw=0.8)
            ax.plot([i, i], [min(r.Open, r.Close), max(r.Open, r.Close)], color=clr, lw=3.2)
        ax.plot(x, g.e9.values, lw=1.1, label="9EMA", color="#f0b90b")
        if "e200" in g.columns:
            ax.plot(x, g.e200.values, lw=1.1, label="ETH 200EMA", color="#9b59b6")
        for name, lv in (levels or {}).items():
            ax.axhline(lv, ls="--", lw=0.9, color="#888")
            ax.annotate(
                f" {name} {lv:.2f}", (len(g) * 0.99, lv),
                fontsize=8, color="#666", va="bottom", ha="right",
            )
        if entry:
            ei = g.index.get_loc(entry[0])
            if isinstance(ei, slice):
                ei = ei.start
            ax.scatter([ei], [entry[1]], marker="^", s=90, color="#2ecc71", zorder=5)
            ax.annotate(f" E {entry[1]:.2f}", (ei, entry[1]), fontsize=9, color="#2ecc71")
        if stop:
            ax.axhline(stop, ls=":", lw=1.2, color="#e74c3c")
            ax.annotate(f" stop {stop:.2f}", (0, stop), fontsize=8, color="#e74c3c", va="top")
        step = max(1, len(g) // 8)
        ax.set_xticks(list(x)[::step])
        ax.set_xticklabels([t.strftime("%H:%M") for t in g.index][::step], fontsize=8)
        ax.set_title(f"{title} · {now_et().strftime('%Y-%m-%d')}", fontsize=11, loc="left")
        ax.legend(fontsize=8, loc="upper left")
        ax.grid(alpha=0.15)
        fig.tight_layout()
        path = f"/tmp/{tk}_card.png"
        fig.savefig(path)
        plt.close(fig)
        _slack_upload(path, f"{title}")
    except Exception as e:
        print(f"chart_card error: {e}", file=sys.stderr)


def _slack_upload(path, title):
    tok, chan = os.environ.get("SLACK_BOT_TOKEN"), os.environ.get("NEWS_MOMO_CHANNEL")
    if not tok or not chan:
        print(f"[DRY-RUN chart] {path}")
        return
    size = os.path.getsize(path)
    r1 = requests.post(
        "https://slack.com/api/files.getUploadURLExternal",
        headers={"Authorization": f"Bearer {tok}"},
        data={"filename": os.path.basename(path), "length": size},
        timeout=10,
    ).json()
    if not r1.get("ok"):
        return
    with open(path, "rb") as f:
        requests.post(r1["upload_url"], files={"file": f}, timeout=30)
    requests.post(
        "https://slack.com/api/files.completeUploadExternal",
        headers={"Authorization": f"Bearer {tok}"},
        json={
            "files": [{"id": r1["file_id"], "title": title}],
            "channel_id": chan,
        },
        timeout=10,
    )


# ============ REGIME-GATED PREMIUM SELLING (options seller mode) =============
def _atm_iv(tk):
    """Median ATM implied vol from the ~30DTE chain."""
    try:
        t = yf.Ticker(tk)
        exps = t.options
        if not exps:
            return None
        today = pd.Timestamp.today().normalize()
        exp = next((e for e in exps if 20 <= (pd.Timestamp(e) - today).days <= 50), exps[0])
        ch = t.option_chain(exp)
        px = float(t.history(period="1d")["Close"].iloc[-1])
        near = ch.puts[(ch.puts.strike > px * 0.9) & (ch.puts.strike < px * 1.05)]
        if near.empty:
            return None
        return dict(
            iv=float(near.impliedVolatility.median()),
            exp=exp,
            px=px,
            dte=(pd.Timestamp(exp) - today).days,
            oi=int(near.openInterest.sum()),
        )
    except Exception:
        return None


def iv_rank(state, tk, iv):
    """IV rank from accumulated daily snapshots; RV percentile fallback until >=40 obs."""
    hist = state.setdefault("iv_hist", {}).setdefault(tk, [])
    today = now_et().strftime("%Y-%m-%d")
    if not hist or hist[-1][0] != today:
        hist.append([today, round(iv, 4)])
        del hist[:-260]
    vals = [v for _, v in hist]
    if len(vals) >= 40:
        return round(sum(1 for v in vals if v < iv) / len(vals) * 100), "IV"
    try:
        d = yf.download(tk, period="1y", interval="1d", auto_adjust=True, progress=False)
        if isinstance(d.columns, pd.MultiIndex):
            d.columns = d.columns.get_level_values(0)
        rv = d.Close.pct_change().rolling(20).std().dropna() * (252 ** 0.5)
        return round(float((rv < rv.iloc[-1]).mean() * 100)), "RV-proxy"
    except Exception:
        return None, "n/a"


def tier_premium(state):
    """Premium-sell alerts for instruments whose regime is manually switched ON."""
    regimes = state.setdefault("regimes", {})
    today = now_et().strftime("%Y-%m-%d")
    fired = state.setdefault("prem_fired", {}).setdefault(today, [])
    for regime, tickers in REGIME_INSTRUMENTS.items():
        if not regimes.get(regime, {}).get("on"):
            continue
        for tk in tickers:
            if tk in fired:
                continue
            snap = _atm_iv(tk)
            if not snap:
                continue
            rank, src_lbl = iv_rank(state, tk, snap["iv"])
            if rank is None or rank < IV_RANK_SELL_MIN:
                continue
            fired.append(tk)
            em = snap["px"] * snap["iv"] * (snap["dte"] / 365) ** 0.5
            put_k = snap["px"] - SHORT_STRIKE_SD * em
            call_k = snap["px"] + SHORT_STRIKE_SD * em
            warn = (
                ":warning: SHORT CALLS ARE THE TAIL RISK in this regime "
                "(escalation = unbounded upside). Put-side / spreads preferred."
            )
            post_slack(
                f":moneybag: {tk} PREMIUM SELL WINDOW · regime *{regime}* ON · "
                f"IV {snap['iv']*100:.0f}% · IV rank {rank} ({src_lbl}) · "
                f"{snap['dte']}DTE {snap['exp']} · spot ${snap['px']:.2f}\n"
                f"    1SD expected move ±${em:.2f} · {SHORT_STRIKE_SD}SD short strikes: "
                f"put ${put_k:.2f} / call ${call_k:.2f} · ATM put OI {snap['oi']:,}\n"
                f"    {warn} [{stamp()}]"
            )


def regime_nominate(state):
    """Detect candidate regime conditions and ask for confirmation. Never self-arms."""
    regimes = state.setdefault("regimes", {})
    today = now_et().strftime("%Y-%m-%d")
    nom = state.setdefault("regime_nom", {})
    checks = [
        ("cold_snap", "UNG", now_et().month in (11, 12, 1, 2, 3), 0.10, "winter + gas spike"),
        ("war_premium", "USO", True, 0.08, "oil shock"),
    ]
    for regime, proxy, season_ok, thresh, label in checks:
        if regimes.get(regime, {}).get("on") or not season_ok:
            continue
        if nom.get(regime) == today:
            continue
        try:
            d = yf.download(
                proxy, period="1mo", interval="1d",
                auto_adjust=True, progress=False,
            )
            if isinstance(d.columns, pd.MultiIndex):
                d.columns = d.columns.get_level_values(0)
            r5 = float(d.Close.iloc[-1] / d.Close.iloc[-6] - 1)
        except Exception:
            continue
        if r5 >= thresh:
            nom[regime] = today
            post_slack(
                f":grey_question: REGIME CANDIDATE · *{regime}* — {proxy} "
                f"{r5*100:+.1f}% over 5 sessions ({label}). Confirm with "
                f"`--mode regime --set {regime}=on` to enable premium-sell "
                f"alerts for {', '.join(REGIME_INSTRUMENTS[regime])}. "
                f"Not auto-armed. [{stamp()}]"
            )


def morning_brief(state):
    """09:20 ET one-screen battle plan: what's armed, what's watched, key levels."""
    lines = [f":clipboard: *MORNING BRIEF — {now_et().strftime('%a %b %d')}*"]
    dyn = state.get("dynamic_watch", {})
    if dyn:
        ms = ", ".join(
            f"{t} ({m['pm_chg']:+.1f}%)"
            for t, m in sorted(dyn.items(), key=lambda kv: -abs(kv[1].get("pm_chg", 0)))[:10]
        )
        lines.append(f"• PM movers on watch: {ms}")
    flags = state.get("trend_days", {})
    for tk, f in flags.items():
        tag = "[PAPER short]" if f["side"] == "DOWN" else "DAY-2 long watch"
        lines.append(
            f"• {tk} {tag} — trend day {f['date']} close ${f['close']}: "
            f"watch first-90-min ETH 200EMA retest"
        )
    anchors = state.get("anchors", {})
    for tk, a in anchors.items():
        lines.append(
            f"• {tk} ANCHOR (session {a['sessions']+1}/10) — cons low "
            f"${a.get('cons_low') or '—'} / pre-news ${a['prenews']} — "
            f"sweep-reclaim = swing entry"
        )
    for rg, meta in (state.get("regimes") or {}).items():
        if meta.get("on"):
            lines.append(
                f"• :moneybag: REGIME {rg} ON since {meta['since']} — "
                f"premium-sell watch: {', '.join(REGIME_INSTRUMENTS[rg])}"
            )
    wd = now_et().weekday()
    if wd == 2:
        lines.append("• :calendar: EIA crude inventories 10:30 ET — UCO catalyst window")
    if wd == 3:
        lines.append("• :calendar: EIA natural gas storage 10:30 ET — UNG catalyst window")
    if len(lines) == 1:
        lines.append("• Nothing armed. Core watchlist only. Stand down unless tier 1 fires.")
    post_slack("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--mode",
        choices=["intraday", "eod", "premarket", "brief", "regime"],
        required=True,
    )
    ap.add_argument(
        "--set",
        dest="regime_set",
        default=None,
        help="regime toggle, e.g. cold_snap=on / war_premium=off",
    )
    args = ap.parse_args()
    state = load_state()
    if args.mode == "intraday":
        tier1(state)
        tier3(state)
        tier3_paper_short(state)
        tier15(state)
        if now_et().time() >= dtime(10, 0):
            tier_premium(state)
            regime_nominate(state)
    elif args.mode == "premarket":
        tier0(state)
    elif args.mode == "brief":
        morning_brief(state)
    elif args.mode == "regime":
        regimes = state.setdefault("regimes", {})
        if args.regime_set:
            k, _, v = args.regime_set.partition("=")
            k = k.strip()
            on = v.strip().lower() in ("on", "true", "1", "yes")
            if k not in REGIME_INSTRUMENTS:
                print(f"unknown regime '{k}'; valid: {list(REGIME_INSTRUMENTS)}")
                return
            regimes[k] = {"on": on, "since": now_et().strftime("%Y-%m-%d")}
            post_slack(
                f":control_knobs: REGIME *{k}* switched "
                f"{'ON' if on else 'OFF'} — premium-sell alerts for "
                f"{', '.join(REGIME_INSTRUMENTS[k])} are now "
                f"{'ACTIVE' if on else 'suspended'} [{stamp()}]"
            )
        else:
            print("Current regimes:", json.dumps(regimes, indent=1))
    else:
        tier2(state)
    save_state(state)


if __name__ == "__main__":
    main()
