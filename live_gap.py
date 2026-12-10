"""Live gap versus the prior regular session. Watchlist rows do not supply the gap."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np

from indicators import atr
from market_clock import clip_bars, now_et, prior_trading_day, to_et

logger = logging.getLogger(__name__)

DECISIONS: list[dict] = []


def reset_decisions() -> None:
    DECISIONS.clear()


@dataclass
class PriorClose:
    ok: bool
    day: date
    close: float | None
    bars: list = field(default_factory=list)
    got: str = "none"


def fetch_prior_close(client, ticker: str, session_day: date) -> PriorClose:
    """Close of prior_trading_day(session_day). A missing or wrong bar is not a fallback."""
    want = prior_trading_day(session_day)
    start = (want - timedelta(days=45)).isoformat()
    try:
        bars = client.get_aggs(ticker, 1, "day", start, want.isoformat()) or []
    except Exception as exc:
        logger.warning(
            "stale_prev_close: wanted %s got none (%s %s)",
            want.isoformat(),
            ticker,
            type(exc).__name__,
        )
        return PriorClose(False, want, None, [], "none")

    parsed: list[tuple[date, dict]] = []
    for bar in bars:
        ts = bar.get("t")
        if ts is None:
            continue
        parsed.append((to_et(ts).date(), bar))
    parsed.sort(key=lambda item: item[0])
    series = [bar for day, bar in parsed if day <= want]
    match = [bar for day, bar in parsed if day == want]
    if not match or not series:
        got = parsed[-1][0].isoformat() if parsed else "none"
        logger.warning("stale_prev_close: wanted %s got %s (%s)", want.isoformat(), got, ticker)
        return PriorClose(False, want, None, series, got)
    return PriorClose(True, want, float(match[-1]["c"]), series, want.isoformat())


def atr14(bars: list[dict], prev_close: float) -> tuple[float | None, bool]:
    """Wilder ATR(14). An ATR above half the prior close is replaced by the median 5-session true range."""
    if prev_close <= 0 or len(bars) < 15:
        return None, False
    highs = np.array([bar["h"] for bar in bars], dtype=float)
    lows = np.array([bar["l"] for bar in bars], dtype=float)
    closes = np.array([bar["c"] for bar in bars], dtype=float)
    values = atr(highs, lows, closes, 14)
    last = float(values[-1])
    if np.isnan(last):
        return None, False
    if last > 0.5 * prev_close:
        ranges: list[float] = []
        for i in range(1, len(bars)):
            ranges.append(
                max(
                    highs[i] - lows[i],
                    abs(highs[i] - closes[i - 1]),
                    abs(lows[i] - closes[i - 1]),
                )
            )
        median = float(np.median(ranges[-5:])) if ranges else last
        return median, True
    return last, False


def guard_short_target(
    pm_price: float,
    atr_value: float | None,
    entry: float,
) -> tuple[float | None, str]:
    """No short target at or below zero, and none at or above the entry."""
    if atr_value is None:
        return None, ""
    target = pm_price - atr_value
    if target <= 0 or target >= entry:
        return None, "ATR target suppressed (ATR >= price)"
    return round(target, 2), ""


def record_decision(
    ticker: str,
    prior_day: date | None,
    close: float | None,
    pm: float | None,
    gap: float | None,
    atr_value: float | None,
    decision: str,
    *,
    suspect: bool = False,
    target: float | None = None,
) -> None:
    row = {
        "ticker": ticker,
        "prior_close_date": prior_day.isoformat() if prior_day else "",
        "close": close,
        "pm": pm,
        "gap": gap,
        "atr": atr_value,
        "atr_suspect": suspect,
        "target": target,
        "decision": decision,
    }
    DECISIONS.append(row)
    logger.info(
        "GAP %s prior=%s close=%s pm=%s gap=%s atr=%s target=%s decision=%s",
        ticker,
        row["prior_close_date"] or "-",
        f"{close:.4f}" if close is not None else "-",
        f"{pm:.4f}" if pm is not None else "-",
        f"{gap:+.1f}%" if gap is not None else "-",
        f"{atr_value:.4f}" if atr_value is not None else "-",
        f"{target:.4f}" if target is not None else "-",
        decision,
    )


def format_decision_table() -> str:
    header = (
        f"{'ticker':<8} {'prior_close_date':<18} {'close':>10} {'pm':>10} "
        f"{'live_gap':>10} {'atr':>10} {'target':>10} decision"
    )
    lines = [header, "-" * len(header)]
    for row in DECISIONS:
        close = f"{row['close']:.4f}" if row["close"] is not None else "-"
        pm = f"{row['pm']:.4f}" if row["pm"] is not None else "-"
        gap = f"{row['gap']:+.1f}%" if row["gap"] is not None else "-"
        atr_v = f"{row['atr']:.4f}" if row["atr"] is not None else "-"
        if row["atr_suspect"] and row["atr"] is not None:
            atr_v += "*"
        target = f"{row['target']:.4f}" if row["target"] is not None else "-"
        lines.append(
            f"{row['ticker']:<8} {row['prior_close_date']:<18} {close:>10} {pm:>10} "
            f"{gap:>10} {atr_v:>10} {target:>10} {row['decision']}"
        )
    if len(lines) == 2:
        lines.append("(no gap-short or fade rows this run)")
    return "\n".join(lines)


def quote_premarket(client, ticker: str, minutes: int = 5) -> dict:
    """Prior close plus premarket bars clipped to now_et()."""
    now = now_et()
    prior = fetch_prior_close(client, ticker, now.date())
    try:
        raw = client.get_intraday_bars(
            ticker, minutes=minutes, date=now.date().isoformat(), extended_hours=True
        )
    except Exception:
        raw = []
    bars = clip_bars(raw or [], now)
    pm = float(bars[-1]["c"]) if bars else None
    pm_high = float(max(bar["h"] for bar in bars)) if bars else None
    pm_low = float(min(bar["l"] for bar in bars)) if bars else None
    gap = None
    if prior.ok and prior.close and pm:
        gap = (pm / prior.close - 1.0) * 100.0
    atr_value, suspect = (None, False)
    if prior.ok and prior.close:
        atr_value, suspect = atr14(prior.bars, prior.close)
    target, target_note = (None, "")
    if pm is not None and pm_low is not None:
        target, target_note = guard_short_target(pm, atr_value, pm_low)
    return {
        "prior": prior,
        "bars": bars,
        "pm": pm,
        "pm_high": pm_high,
        "pm_low": pm_low,
        "gap": gap,
        "atr": atr_value,
        "suspect": suspect,
        "target": target,
        "target_note": target_note,
    }


def read_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("watchlist %s unreadable: %s", path, exc)
        return []
    return data if isinstance(data, list) else []


def upsert_rows(existing: list[dict], new_rows: list[dict]) -> list[dict]:
    """Newer row for a ticker replaces the old one. first_seen_date is kept."""
    order: list[str] = []
    by: dict[str, dict] = {}
    for row in existing:
        ticker = row.get("ticker")
        if not ticker:
            continue
        if ticker not in by:
            order.append(ticker)
        by[ticker] = row
    for row in new_rows:
        ticker = row.get("ticker")
        if not ticker:
            continue
        previous = by.get(ticker) or {}
        replacement = dict(row)
        replacement["first_seen_date"] = (
            previous.get("first_seen_date")
            or replacement.get("first_seen_date")
            or replacement.get("scan_date")
            or ""
        )
        if ticker not in by:
            order.append(ticker)
        by[ticker] = replacement
    return [by[ticker] for ticker in order]


def rows_for_morning(rows: list[dict], session_day: date) -> tuple[list[dict], list[dict]]:
    """Morning checks use only rows scanned on the prior trading day."""
    prior = prior_trading_day(session_day).isoformat()
    kept: list[dict] = []
    stale: list[dict] = []
    for row in rows:
        if str(row.get("scan_date") or "") == prior:
            kept.append(row)
        else:
            stale.append(row)
    return kept, stale
