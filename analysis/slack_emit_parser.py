"""
slack_emit_parser.py — Parse Setup Sniper emits from Slack messages (blocks or text).

Supports four setups:
  EXHAUSTION_GAP_SHORT, ORH_VWAP_9EMA_LONG, ORL_VWAP_9EMA, DAILY_9EMA_PULLBACK_LONG
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

ET = "America/New_York"

LEVEL_LINE_RE = re.compile(
    r"^([A-Za-z0-9'() ]+?)\s+\$?([-+]?\d+\.?\d*)%?$",
)
ENTRY_SIGNAL_HDR_RE = re.compile(
    r"ENTRY SIGNAL\s*[—\-]\s*([A-Z0-9.]+)(?:\s*\((LONG|SHORT)\))?",
    re.I,
)
SETUP7_HDR_RE = re.compile(
    r"EXHAUSTION\s+GAP\s+SHORT\s*[—\-]\s*([A-Z0-9.]+)",
    re.I,
)
SETUP12_HDR_RE = re.compile(
    r"DAILY\s+9\s+EMA\s+PULLBACK\s+LONG\s*[—\-]\s*([A-Z0-9.]+)",
    re.I,
)
TRIGGER_PRICE_RE = re.compile(r"at \$([\d.]+)", re.I)


@dataclass
class ParsedAlert:
    fire_ts: pd.Timestamp
    ticker: str
    setup_id: str
    direction: str
    entry_price: float
    stop_price: float
    target_price: float
    levels: dict = field(default_factory=dict)
    slack_ts: str = ""
    raw_text: str = ""


@dataclass
class RejectRecord:
    slack_ts: str
    reason: str
    preview: str = ""


def flatten_slack_message(msg: dict) -> str:
    """Join blocks and fallback text into one parseable string."""
    parts: list[str] = []
    if msg.get("text"):
        parts.append(msg["text"])
    for block in msg.get("blocks") or []:
        btype = block.get("type")
        if btype == "header":
            t = block.get("text") or {}
            parts.append(t.get("text", ""))
        elif btype == "section":
            t = block.get("text") or {}
            parts.append(t.get("text", ""))
        elif btype == "context":
            for el in block.get("elements") or []:
                parts.append(el.get("text", ""))
    return "\n".join(p for p in parts if p)


def _parse_levels_table(text: str) -> dict[str, float]:
    """Parse ``` fenced or plain key-value level lines."""
    levels: dict[str, float] = {}
    in_fence = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if not line or line.startswith("*"):
            continue
        # Normalize common labels
        m = LEVEL_LINE_RE.match(line)
        if not m:
            continue
        key = m.group(1).strip().lower()
        val = float(m.group(2))
        key = key.replace("(entry)", "").strip()
        if "pm low" in key:
            levels["pm_low"] = val
        elif "pm high" in key:
            levels["pm_high"] = val
        elif "pm price" in key or key == "pm price":
            levels["pm_price"] = val
        elif key == "entry":
            levels["entry"] = val
        elif key == "stop":
            levels["stop"] = val
        elif "target" in key:
            levels["target"] = val
        elif key == "gap":
            levels["gap_pct"] = val
        elif key == "orh":
            levels["orh"] = val
        elif key == "orl":
            levels["orl"] = val
        elif "today" in key and "low" in key:
            levels["today_low"] = val
        elif "daily 9 ema" in key:
            levels["ema_9_daily"] = val
        elif "daily atr" in key:
            levels["daily_atr"] = val
        elif "daily close" in key:
            levels["close_price"] = val
    return levels


def trade_plan_setup7(levels: dict) -> dict | None:
    """Mirror setup7_alpha_prime trade_plan_from_levels."""
    pm_low = levels.get("pm_low")
    pm_high = levels.get("pm_high")
    pm_price = levels.get("pm_price") or levels.get("close_price")
    daily_atr = levels.get("daily_atr")
    if pm_low is None or pm_high is None or pm_price is None or daily_atr is None:
        return None
    if pm_high <= pm_low or daily_atr <= 0:
        return None
    entry_price = round(pm_low, 4)
    stop_price = round(pm_high, 4)
    target_price = round(pm_price - daily_atr, 2)
    if target_price >= entry_price:
        return None
    return {
        "entry_price": entry_price,
        "stop_price": stop_price,
        "target_price": target_price,
        "gap_pct": levels.get("gap_pct"),
    }


def trade_plan_setup12(levels: dict) -> dict | None:
    entry = levels.get("today_low") or levels.get("entry")
    stop = levels.get("stop")
    target = levels.get("target")
    if entry is None or stop is None or target is None:
        return None
    if not (stop < entry < target):
        return None
    return {"entry_price": entry, "stop_price": stop, "target_price": target}


def _msg_ts(msg: dict) -> pd.Timestamp:
    ts = float(msg.get("ts", 0))
    return pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(ET)


def parse_message(msg: dict) -> tuple[list[ParsedAlert], list[RejectRecord]]:
    """Extract zero or more alerts from one Slack message."""
    text = flatten_slack_message(msg)
    if not text.strip():
        return [], []

    slack_ts = str(msg.get("ts", ""))
    fire_ts = _msg_ts(msg)
    out: list[ParsedAlert] = []
    rejects: list[RejectRecord] = []

    text_upper = text.upper()
    m8 = ENTRY_SIGNAL_HDR_RE.search(text)
    is_orh = "ORH + VWAP + 9EMA" in text_upper or "ORH+VWAP" in text_upper.replace(" ", "")
    is_orl = "ORL + VWAP + 9EMA" in text_upper or "ORL+VWAP" in text_upper.replace(" ", "")

    if m8 and (is_orh or is_orl):
        ticker = m8.group(1).upper()
        dir_hint = (m8.group(2) or "").upper()
        is_long = is_orh or dir_hint == "LONG"
        is_short = is_orl and not is_orh or dir_hint == "SHORT"
        if is_long and not is_short:
            setup_id, direction = "ORH_VWAP_9EMA_LONG", "LONG"
            geom_ok = lambda e, s, t: s < e < t
            miss_reason, geom_reason = "s8_long_missing_levels", "s8_long_bad_geometry"
        else:
            setup_id, direction = "ORL_VWAP_9EMA", "SHORT"
            geom_ok = lambda e, s, t: s > e > t
            miss_reason, geom_reason = "s8_short_missing_levels", "s8_short_bad_geometry"

        levels = _parse_levels_table(text)
        entry = levels.get("entry")
        stop = levels.get("stop")
        target = levels.get("target")
        if entry is None or stop is None or target is None:
            rejects.append(RejectRecord(slack_ts, miss_reason, text[:200]))
        elif not geom_ok(entry, stop, target):
            rejects.append(RejectRecord(slack_ts, geom_reason, text[:200]))
        else:
            out.append(
                ParsedAlert(
                    fire_ts=fire_ts,
                    ticker=ticker,
                    setup_id=setup_id,
                    direction=direction,
                    entry_price=entry,
                    stop_price=stop,
                    target_price=target,
                    levels={k: v for k, v in levels.items() if k in ("orh", "orl")},
                    slack_ts=slack_ts,
                    raw_text=text[:500],
                )
            )
        return out, rejects

    # Setup 7
    m7 = SETUP7_HDR_RE.search(text)
    if m7 or "EXHAUSTION GAP SHORT" in text.upper():
        ticker = (m7.group(1) if m7 else "").upper()
        if not ticker:
            # header may be "EXHAUSTION GAP SHORT — TICKER" in first line
            for line in text.splitlines():
                m = SETUP7_HDR_RE.search(line)
                if m:
                    ticker = m.group(1).upper()
                    break
        if not ticker:
            rejects.append(RejectRecord(slack_ts, "s7_no_ticker", text[:200]))
            return out, rejects
        levels = _parse_levels_table(text)
        plan = trade_plan_setup7(levels)
        if plan is None:
            rejects.append(RejectRecord(slack_ts, "s7_incomplete_levels", text[:200]))
        else:
            out.append(
                ParsedAlert(
                    fire_ts=fire_ts,
                    ticker=ticker,
                    setup_id="EXHAUSTION_GAP_SHORT",
                    direction="SHORT",
                    entry_price=plan["entry_price"],
                    stop_price=plan["stop_price"],
                    target_price=plan["target_price"],
                    levels={
                        k: v
                        for k, v in {
                            "gap_pct": plan.get("gap_pct"),
                            "pm_low": levels.get("pm_low"),
                            "pm_high": levels.get("pm_high"),
                        }.items()
                        if v is not None
                    },
                    slack_ts=slack_ts,
                    raw_text=text[:500],
                )
            )
        return out, rejects

    # Setup 12
    m12 = SETUP12_HDR_RE.search(text)
    if m12 or "DAILY 9 EMA PULLBACK" in text.upper():
        ticker = (m12.group(1) if m12 else "").upper()
        if not ticker:
            for line in text.splitlines():
                m = SETUP12_HDR_RE.search(line)
                if m:
                    ticker = m.group(1).upper()
                    break
        if not ticker:
            rejects.append(RejectRecord(slack_ts, "s12_no_ticker", text[:200]))
            return out, rejects
        levels = _parse_levels_table(text)
        plan = trade_plan_setup12(levels)
        if plan is None:
            rejects.append(RejectRecord(slack_ts, "s12_incomplete_levels", text[:200]))
        else:
            out.append(
                ParsedAlert(
                    fire_ts=fire_ts,
                    ticker=ticker,
                    setup_id="DAILY_9EMA_PULLBACK_LONG",
                    direction="LONG",
                    entry_price=plan["entry_price"],
                    stop_price=plan["stop_price"],
                    target_price=plan["target_price"],
                    levels={},
                    slack_ts=slack_ts,
                    raw_text=text[:500],
                )
            )
        return out, rejects

    return out, rejects


def dedupe_key(a: ParsedAlert) -> tuple:
    minute = a.fire_ts.floor("min").isoformat()
    return (a.setup_id, a.ticker, minute, a.direction)


def to_jsonl_record(a: ParsedAlert) -> dict[str, Any]:
    return {
        "timestamp": a.fire_ts.isoformat(),
        "ticker": a.ticker,
        "setup_id": a.setup_id,
        "direction": a.direction,
        "entry_price": a.entry_price,
        "stop_price": a.stop_price,
        "target_price": a.target_price,
        "levels": a.levels,
        "source": "slack",
        "slack_ts": a.slack_ts,
    }
