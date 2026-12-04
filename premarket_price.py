"""Premarket snapshot price. Never uses day.c before the open and never defaults to 0."""

from __future__ import annotations

import logging
from datetime import datetime

from market_clock import ET, epoch_to_et, now_et

logger = logging.getLogger(__name__)

_FRESH_SECONDS = 20 * 60
_ABSURD_GAP = 15.0


def _positive(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return number


def _stamp_today(ts, today) -> datetime | None:
    stamp = epoch_to_et(ts)
    if stamp is None or stamp.date() != today:
        return None
    return stamp


def _fresh(ts, now: datetime) -> bool:
    stamp = _stamp_today(ts, now.date())
    if stamp is None:
        return False
    return abs((now - stamp).total_seconds()) <= _FRESH_SECONDS


def resolve_premarket_price(ticker: dict | None, now: datetime | None = None) -> float | None:
    """lastTrade.p if it printed today, else a fresh min.c, else prevDay.c + todaysChange."""
    if not ticker:
        return None
    current = now or now_et()
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    else:
        current = current.astimezone(ET)

    last = ticker.get("lastTrade") or {}
    last_px = _positive(last.get("p"))
    if last_px is not None and _stamp_today(last.get("t"), current.date()) is not None:
        return last_px

    minute = ticker.get("min") or {}
    minute_px = _positive(minute.get("c"))
    if minute_px is not None and _fresh(minute.get("t"), current):
        return minute_px

    prev = _positive((ticker.get("prevDay") or {}).get("c"))
    change = ticker.get("todaysChange")
    if prev is not None and change is not None and _fresh(ticker.get("updated"), current):
        try:
            price = prev + float(change)
        except (TypeError, ValueError):
            return None
        if price > 0:
            return price
    return None


def premarket_volume(ticker: dict | None) -> int | None:
    """Accumulated premarket volume from the latest minute bar (min.av)."""
    if not ticker:
        return None
    raw = (ticker.get("min") or {}).get("av")
    if raw is None:
        return None
    try:
        volume = int(float(raw))
    except (TypeError, ValueError):
        return None
    if volume < 0:
        return None
    return volume


def quote_fields(ticker: dict | None) -> dict:
    """Price-related snapshot fields for the ERROR line. No secrets."""
    ticker = ticker or {}
    minute = ticker.get("min") or {}
    last = ticker.get("lastTrade") or {}
    prev = ticker.get("prevDay") or {}
    day = ticker.get("day") or {}
    return {
        "lastTrade.p": last.get("p"),
        "lastTrade.t": last.get("t"),
        "min.c": minute.get("c"),
        "min.t": minute.get("t"),
        "min.av": minute.get("av"),
        "prevDay.c": prev.get("c"),
        "todaysChange": ticker.get("todaysChange"),
        "updated": ticker.get("updated"),
        "day.c": day.get("c"),
        "day.v": day.get("v"),
    }


def index_quote(ticker: dict | None, now: datetime | None = None) -> dict:
    price = resolve_premarket_price(ticker, now)
    prev = _positive((ticker or {}).get("prevDay", {}).get("c")) if ticker else None
    gap = None
    if price is not None and prev is not None:
        gap = (price / prev - 1.0) * 100.0
    direction = "—"
    if gap is not None:
        direction = "▲" if gap > 0 else "▼" if gap < 0 else "—"
    return {
        "pm_price": price,
        "prev_close": prev,
        "gap_pct": gap,
        "direction": direction,
        "fields": quote_fields(ticker),
    }


def classify_open(spy: dict, qqq: dict, uvxy: dict) -> dict:
    """SPY or QQQ missing, or a gap beyond 15%, is UNKNOWN. Missing UVXY is not VOLATILE."""
    bias = {"SPY": spy, "QQQ": qqq, "UVXY": uvxy}
    reasons: list[str] = []

    def _absurd(name: str, quote: dict) -> bool:
        gap = quote.get("gap_pct")
        return gap is not None and abs(gap) > _ABSURD_GAP

    if spy.get("pm_price") is None or spy.get("gap_pct") is None:
        reasons.append("SPY  price unavailable")
    elif _absurd("SPY", spy):
        reasons.append("SPY  gap exceeds 15%")
    if qqq.get("pm_price") is None or qqq.get("gap_pct") is None:
        reasons.append("QQQ  price unavailable")
    elif _absurd("QQQ", qqq):
        reasons.append("QQQ  gap exceeds 15%")

    if reasons:
        bias["regime"] = "UNKNOWN (index data missing)"
        bias["index_data_missing"] = True
        bias["warning"] = "UNKNOWN (index data missing): " + "; ".join(reasons)
        return bias

    bias["index_data_missing"] = False
    bias["warning"] = ""
    uvxy_gap = uvxy.get("gap_pct")
    if uvxy.get("pm_price") is not None and uvxy_gap is not None and uvxy_gap > 5.0:
        bias["regime"] = "VOLATILE OPEN"
        return bias

    spy_gap = float(spy["gap_pct"])
    if spy_gap <= -1.5:
        bias["regime"] = "BEARISH OPEN"
    elif spy_gap >= 1.5:
        bias["regime"] = "BULLISH OPEN"
    else:
        bias["regime"] = "NEUTRAL OPEN"
    return bias
