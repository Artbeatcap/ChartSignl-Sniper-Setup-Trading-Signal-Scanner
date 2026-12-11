"""
Alert Delivery System
Handles: pretty console output, Discord webhook, email (SMTP), and file logging.
Designed to be dead simple so you actually read the alerts.
"""
import json
import logging
import os
from delivery import dry_run, post_webhook
from market_clock import fmt_et, now_et
from pathlib import Path
from typing import Any, Optional

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from config import AlertConfig

logger = logging.getLogger(__name__)

# ─── ANSI colors for terminal ─────────────────────────────────────────
RED = "\033[91m"
GREEN = "\033[92m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"


def _exit_plan_with_floor(alert) -> str:
    text = getattr(alert, "exit_plan", "") or ""
    if getattr(alert, "stop_was_widened", False) and getattr(alert, "floor_source", ""):
        return f"{text} — {alert.floor_source}"
    return text


def _first_float(alert: Any, *names: str) -> Optional[float]:
    """Return the first attribute on ``alert`` that coerces to a float, else None."""
    for name in names:
        val = getattr(alert, name, None)
        if val is None:
            continue
        try:
            return float(val)
        except (TypeError, ValueError):
            continue
    return None


def format_alert_console(alert) -> str:
    """
    Format a setup alert for terminal display.
    Designed for quick pattern recognition at 8 AM when you're scanning.
    """
    direction = str(getattr(alert, "direction", "SHORT")).upper()
    is_long = direction == "LONG"
    color = GREEN if is_long else RED
    emoji = "🟡" if is_long else "🔴"
    lines = [
        "",
        f"{color}{BOLD}{'━' * 60}{RESET}",
        f"{color}{BOLD}  {emoji} {getattr(alert, 'setup', 'SETUP')} — {alert.ticker}{RESET}",
        f"{color}{BOLD}{'━' * 60}{RESET}",
        f"  {BOLD}Direction:{RESET}  {color}{direction}{RESET}",
        f"  {BOLD}Confidence:{RESET} {getattr(alert, 'confidence', '')}",
        "",
        f"  {CYAN}{BOLD}KEY LEVELS{RESET}",
    ]

    # Per-setup key levels (duck-typed)
    if hasattr(alert, "yesterday_high"):
        lines.extend([
            f"  Yesterday High:  ${alert.yesterday_high:.2f}  {DIM}(must stay below){RESET}",
            f"  PM High:         ${alert.pm_high:.2f}",
            f"  PM Low:          ${alert.pm_low:.2f}  {YELLOW}← break = entry{RESET}",
        ])
    if getattr(alert, "setup", "").upper().startswith("EARNINGS"):
        lines.extend([
            f"  PM High:         ${getattr(alert, 'pm_high', 0.0):.2f}",
            f"  PM Low:          ${getattr(alert, 'pm_low', 0.0):.2f}  {YELLOW}← break = entry{RESET}",
        ])
    if getattr(alert, "setup", "").upper().startswith("EXHAUSTION GAP"):
        lines.extend([
            f"  Prior Close:     ${getattr(alert, 'prior_close', 0.0):.2f}",
            f"  Gap Open:        ${getattr(alert, 'gap_open', 0.0):.2f}",
            f"  PM High:         ${getattr(alert, 'pm_high', 0.0):.2f}",
            f"  PM Low:          ${getattr(alert, 'pm_low', 0.0):.2f}  {YELLOW}← break = entry{RESET}",
        ])
    if getattr(alert, "setup", "").upper().startswith("DAILY 9 EMA"):
        lines.extend([
            f"  Daily Close:     ${getattr(alert, 'close_price', 0.0):.2f}",
            f"  Today's Low:     ${getattr(alert, 'today_low', 0.0):.2f}",
            f"  Daily 9 EMA:     ${getattr(alert, 'ema_9_daily', 0.0):.2f}",
            f"  20d Change:      {getattr(alert, 'pct_change_20d', 0.0):+.1f}%",
            f"  Swing High:      ${getattr(alert, 'prior_swing_high', 0.0):.2f}",
        ])

    if hasattr(alert, "pm_price"):
        lines.append(f"  Current (PM):    ${alert.pm_price:.2f}")
    if hasattr(alert, "ema_9_current"):
        lines.append(f"  9 EMA (5m):      ${alert.ema_9_current:.2f}  {DIM}(price below ✓){RESET}")
    if getattr(alert, "ema_200_daily", None):
        lines.append(f"  200 EMA (daily):  ${alert.ema_200_daily:.2f}  {DIM}(alt entry level){RESET}")
    if getattr(alert, "daily_atr", None):
        lines.append(f"  Daily ATR:        ${alert.daily_atr:.2f}  {DIM}(expected range){RESET}")
    if getattr(alert, "stop_price", None) is not None:
        lines.append(f"  Stop:             ${alert.stop_price:.2f}")
    if getattr(alert, "target_price", None) is not None:
        lines.append(f"  Target:           ${alert.target_price:.2f}")

    universe_ctx = getattr(alert, "universe_context", "")
    if universe_ctx:
        lines.append(f"  {DIM}Universe:{RESET} {universe_ctx}")

    # Optional AI catalyst briefing
    catalyst = getattr(alert, "catalyst", "")
    if catalyst:
        lines.extend([
            "",
            f"  {DIM}📰 Catalyst: {catalyst}{RESET}",
        ])

    lines.extend(["", f"  {CYAN}{BOLD}STATUS{RESET}"])
    if hasattr(alert, "below_9ema"):
        lines.append(f"  Below 9 EMA:     {'✓' if getattr(alert, 'below_9ema', False) else '✗'}")
    if hasattr(alert, "supertrend_direction"):
        lines.append(f"  Supertrend:      {color}{getattr(alert, 'supertrend_direction', '')}{RESET}")

    lines.extend([
        "",
        f"  {YELLOW}{BOLD}ENTRY:{RESET}  {getattr(alert, 'entry', '')}",
        f"  {YELLOW}{BOLD}EXIT:{RESET}   {_exit_plan_with_floor(alert)}",
        "",
        f"  {DIM}\"Be patient for setups like this. This is your bread and butter trades.\"{RESET}",
        f"{color}{BOLD}{'━' * 60}{RESET}",
        "",
    ])
    return "\n".join(lines)


def format_alert_watch_compact(alert) -> str:
    """One-line compact format for the watch channel (shadow stream)."""
    direction = str(getattr(alert, "direction", "SHORT")).upper()
    emoji = "🟡" if direction == "LONG" else "🔴"
    ticker = getattr(alert, "ticker", "?")
    setup = getattr(alert, "setup", "?")
    grade = getattr(alert, "grade", "") or getattr(alert, "confidence", "")
    score = getattr(alert, "score", None)
    score_str = f" {score:.2f}" if isinstance(score, (int, float)) else ""

    entry_price = (
        getattr(alert, "entry_price", None)
        or getattr(alert, "pm_low", None)
        or getattr(alert, "current_price", None)
    )
    stop = getattr(alert, "stop_price", None)
    target = getattr(alert, "target_1r", None) or getattr(alert, "target_price", None)

    parts = [f"{emoji} {ticker} {direction} · {setup}"]
    if grade or score_str:
        parts.append(f"[{grade}{score_str}]")
    if entry_price is not None and stop is not None and target is not None:
        risk = abs(float(entry_price) - float(stop))
        reward = abs(float(target) - float(entry_price))
        rr = (reward / risk) if risk > 0 else 0
        parts.append(
            f"E ${float(entry_price):.2f} / S ${float(stop):.2f} / T ${float(target):.2f} "
            f"(R:R {rr:.2f})"
        )
    elif entry_price is not None:
        parts.append(f"E ${float(entry_price):.2f}")
    return " · ".join(parts)


def format_alert_discord(alert) -> dict:
    """Format as Discord embed for webhook delivery."""
    fields = [
        {"name": "Direction", "value": "🔴 SHORT", "inline": True},
        {"name": "Setup", "value": getattr(alert, "setup", "UNKNOWN"), "inline": True},
        {"name": "Confidence", "value": getattr(alert, "confidence", ""), "inline": True},
    ]
    if hasattr(alert, "pm_price"):
        fields.append({"name": "PM Price", "value": f"${alert.pm_price:.2f}", "inline": True})
    if hasattr(alert, "yesterday_high"):
        fields.append({"name": "Yesterday High", "value": f"${alert.yesterday_high:.2f}", "inline": True})
    if hasattr(alert, "pm_low"):
        fields.append({"name": "PM Low (entry)", "value": f"${alert.pm_low:.2f}", "inline": True})
    if hasattr(alert, "ema_9_current"):
        fields.append({"name": "9 EMA", "value": f"${alert.ema_9_current:.2f}", "inline": True})
    if getattr(alert, "daily_atr", None):
        fields.append({"name": "Daily ATR", "value": f"${alert.daily_atr:.2f}", "inline": True})
    if getattr(alert, "stop_price", None) is not None:
        fields.append({"name": "Stop", "value": f"${alert.stop_price:.2f}", "inline": True})
    if getattr(alert, "target_price", None) is not None:
        fields.append({"name": "Target", "value": f"${alert.target_price:.2f}", "inline": True})
    if getattr(alert, "gap_pct", None) is not None:
        fields.append({"name": "Gap %", "value": f"{alert.gap_pct:.1f}%", "inline": True})
    if getattr(alert, "eps_surprise_percent", None) is not None:
        fields.append({"name": "EPS Surprise %", "value": f"{alert.eps_surprise_percent:.1f}%", "inline": True})
    if getattr(alert, "revenue_surprise_percent", None) is not None:
        fields.append({"name": "Revenue Surprise %", "value": f"{alert.revenue_surprise_percent:.1f}%", "inline": True})
    if getattr(alert, "universe_context", ""):
        fields.append(
            {
                "name": "Universe",
                "value": getattr(alert, "universe_context", ""),
                "inline": False,
            }
        )

    fields.append({"name": "Entry", "value": getattr(alert, "entry", ""), "inline": False})
    fields.append({"name": "Exit", "value": _exit_plan_with_floor(alert), "inline": False})

    setup_name = getattr(alert, "setup", "SETUP")

    return {
        "embeds": [{
            "title": f"🔴 {setup_name} — {alert.ticker}",
            "color": 0xFF0000,
            "fields": fields,
            "footer": {"text": "Setup Sniper | \"Be patient. Bread and butter.\""},
            "timestamp": now_et().isoformat(),
        }]
    }


# ─── EMAIL TEMPLATES ───────────────────────────────────────────────────

def format_alert_email_html(alert) -> str:
    """HTML email for a single morning alert. Designed to scan in 5 seconds on your phone."""
    direction = str(getattr(alert, "direction", "SHORT")).upper()
    is_long = direction == "LONG"
    emoji = "🟡" if is_long else "🔴"
    header_bg = "#2e1a00" if is_long else "#1a1a2e"
    direction_color = "#66dd66" if is_long else "#ff4444"

    key_rows = ""
    if hasattr(alert, "pm_high"):
        key_rows += f'<tr style="background:rgba(255,255,255,0.05);"><td style="padding:4px 12px;color:#888;">PM High</td><td style="padding:4px 12px;font-weight:600;">${alert.pm_high:.2f}</td></tr>'
    if hasattr(alert, "pm_low"):
        key_rows += f'<tr><td style="padding:4px 12px;color:#ff4;">PM Low (ENTRY)</td><td style="padding:4px 12px;font-weight:700;color:#ffcc00;">${alert.pm_low:.2f}</td></tr>'
    if hasattr(alert, "pm_price"):
        key_rows += f'<tr style="background:rgba(255,255,255,0.05);"><td style="padding:4px 12px;color:#888;">Current PM Price</td><td style="padding:4px 12px;font-weight:600;">${alert.pm_price:.2f}</td></tr>'
    if hasattr(alert, "ema_9_current"):
        key_rows += f'<tr><td style="padding:4px 12px;color:#888;">9 EMA (5m)</td><td style="padding:4px 12px;font-weight:600;">${alert.ema_9_current:.2f} ✓</td></tr>'
    if hasattr(alert, "close_price"):
        key_rows += f'<tr style="background:rgba(255,255,255,0.05);"><td style="padding:4px 12px;color:#888;">Daily Close</td><td style="padding:4px 12px;font-weight:600;">${alert.close_price:.2f}</td></tr>'
    if hasattr(alert, "today_low"):
        key_rows += f'<tr><td style="padding:4px 12px;color:#888;">Today Low</td><td style="padding:4px 12px;font-weight:600;">${alert.today_low:.2f}</td></tr>'
    if hasattr(alert, "ema_9_daily"):
        key_rows += f'<tr style="background:rgba(255,255,255,0.05);"><td style="padding:4px 12px;color:#888;">Daily 9 EMA</td><td style="padding:4px 12px;font-weight:600;">${alert.ema_9_daily:.2f}</td></tr>'
    if hasattr(alert, "pct_change_20d"):
        key_rows += f'<tr><td style="padding:4px 12px;color:#888;">20d Change</td><td style="padding:4px 12px;font-weight:600;">{alert.pct_change_20d:+.1f}%</td></tr>'
    if hasattr(alert, "prior_swing_high"):
        key_rows += f'<tr style="background:rgba(255,255,255,0.05);"><td style="padding:4px 12px;color:#888;">Swing High</td><td style="padding:4px 12px;font-weight:600;">${alert.prior_swing_high:.2f}</td></tr>'

    atr_row = ""
    if getattr(alert, "daily_atr", None):
        atr_row = f'<tr><td style="padding:4px 12px;color:#888;">Daily ATR</td><td style="padding:4px 12px;font-weight:600;">${alert.daily_atr:.2f}</td></tr>'

    ema200_row = ""
    if getattr(alert, "ema_200_daily", None):
        ema200_row = f'<tr><td style="padding:4px 12px;color:#888;">200 EMA (daily)</td><td style="padding:4px 12px;font-weight:600;">${alert.ema_200_daily:.2f}</td></tr>'

    extra_rows = ""
    if getattr(alert, "gap_pct", None) is not None:
        extra_rows += f'<tr><td style="padding:4px 12px;color:#888;">Gap %</td><td style="padding:4px 12px;font-weight:600;">{alert.gap_pct:.1f}%</td></tr>'
    if getattr(alert, "eps_surprise_percent", None) is not None:
        extra_rows += f'<tr><td style="padding:4px 12px;color:#888;">EPS Surprise %</td><td style="padding:4px 12px;font-weight:600;">{alert.eps_surprise_percent:.1f}%</td></tr>'
    if getattr(alert, "revenue_surprise_percent", None) is not None:
        extra_rows += f'<tr><td style="padding:4px 12px;color:#888;">Revenue Surprise %</td><td style="padding:4px 12px;font-weight:600;">{alert.revenue_surprise_percent:.1f}%</td></tr>'

    catalyst = getattr(alert, "catalyst", "")

    catalyst_row = ""
    if catalyst:
        catalyst_row = (
            "<tr><td colspan='2' style=\"padding:8px 12px;color:#aaa;font-size:13px;\">"
            f"📰 {catalyst}"
            "</td></tr>"
        )

    universe_row = ""
    if getattr(alert, "universe_context", ""):
        universe_row = (
            f"<tr><td colspan='2' style=\"padding:8px 12px;color:#88c;font-size:13px;\">"
            f"Universe: {getattr(alert, 'universe_context', '')}</td></tr>"
        )

    stop_target_rows = ""
    if getattr(alert, "stop_price", None) is not None:
        stop_target_rows += (
            f'<tr><td style="padding:4px 12px;color:#888;">Stop</td>'
            f'<td style="padding:4px 12px;font-weight:600;">${alert.stop_price:.2f}</td></tr>'
        )
    if getattr(alert, "target_price", None) is not None:
        stop_target_rows += (
            f'<tr style="background:rgba(255,255,255,0.05);">'
            f'<td style="padding:4px 12px;color:#888;">Target</td>'
            f'<td style="padding:4px 12px;font-weight:600;">${alert.target_price:.2f}</td></tr>'
        )

    exit_html = _exit_plan_with_floor(alert)

    return f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:500px;margin:0 auto;">
      <div style="background:{header_bg};color:#fff;padding:16px 20px;border-radius:8px 8px 0 0;">
        <h2 style="margin:0;font-size:18px;">{emoji} {alert.setup}</h2>
        <h1 style="margin:4px 0 0;font-size:28px;color:{direction_color};">{alert.ticker}</h1>
      </div>

      <div style="background:#16213e;color:#eee;padding:16px 20px;">
        <div style="display:flex;gap:20px;margin-bottom:12px;">
          <div><span style="color:#888;font-size:12px;">DIRECTION</span><br><strong style="color:{direction_color};">{direction}</strong></div>
          <div><span style="color:#888;font-size:12px;">CONFIDENCE</span><br><strong>{alert.confidence}</strong></div>
        </div>

        <table style="width:100%;border-collapse:collapse;font-size:14px;">
          {key_rows}
          {ema200_row}
          {atr_row}
          {stop_target_rows}
          {extra_rows}
          <tr style="background:rgba(255,255,255,0.05);"><td style="padding:4px 12px;color:#888;">Supertrend</td><td style="padding:4px 12px;font-weight:600;color:{direction_color};">{getattr(alert, 'supertrend_direction', '')}</td></tr>
          {universe_row}
          {catalyst_row}
        </table>
      </div>

      <div style="background:#0f3460;color:#eee;padding:16px 20px;">
        <p style="margin:0 0 8px;"><strong style="color:#ffcc00;">ENTRY:</strong> {alert.entry}</p>
        <p style="margin:0;"><strong style="color:#ffcc00;">EXIT:</strong> {exit_html}</p>
      </div>

      <div style="background:#1a1a2e;color:#666;padding:12px 20px;border-radius:0 0 8px 8px;font-size:12px;text-align:center;">
        "Be patient for setups like this. This is your bread and butter trades."<br>
        Setup Sniper &mdash; {fmt_et(now_et())}
      </div>
    </div>
    """


# One spec for Slack, Discord, email, and the console. "Change" is not a header:
# each kind names the measure its percent column actually is.
_NIGHTLY_COL_W = 8
_NIGHTLY_MISSING = "\u2014"
_NIGHTLY_MORNING = "Morning check at 8:00 AM ET."

# columns: (header, field, style). field "display_close" prefers last_close on beat_fade.
NIGHTLY_SPECS: dict[str, dict[str, Any]] = {
    "runner_fade": {
        "title": "Runner Fade Watchlist",
        "definition": "Day Chg = today's close vs prior close.",
        "columns": (
            ("Ticker", "ticker", "ticker"),
            ("Day Chg", "pct_change", "pct"),
            ("RelVol", "relative_vol", "rvol"),
            ("Close", "close_price", "price"),
            ("ATR", "daily_atr", "price"),
        ),
    },
    "exhaustion_gap": {
        "title": "Exhaustion Gap Watchlist",
        "definition": "Gap = today's open vs prior close.",
        "columns": (
            ("Ticker", "ticker", "ticker"),
            ("Gap", "gap_pct", "pct"),
            ("RelVol", "relative_vol", "rvol"),
            ("Close", "close_price", "price"),
            ("ATR", "daily_atr", "price"),
        ),
    },
    "beat_fade": {
        "title": "Abnormal Gap Fade Watchlist",
        "definition": "Gap = today's open vs prior close. Move/ATR = today's move in daily ATRs.",
        "columns": (
            ("Ticker", "ticker", "ticker"),
            ("Gap", "gap_pct", "pct"),
            ("Move/ATR", "move_atr_multiple", "multiple"),
            ("Close", "display_close", "price"),
            ("ATR", "daily_atr", "price"),
        ),
    },
    "earnings_miss": {
        "title": "Earnings Miss Watchlist",
        "definition": "EPS Surp and Rev Surp = reported vs estimate.",
        "columns": (
            ("Ticker", "ticker", "ticker"),
            ("EPS Surp", "eps_surprise_percent", "pct"),
            ("Rev Surp", "revenue_surprise_percent", "pct"),
            ("Close", "close_price", "price"),
            ("ATR", "daily_atr", "price"),
        ),
    },
    "generic": {
        "title": "Watchlist",
        "definition": "",
        "columns": (
            ("Ticker", "ticker", "ticker"),
            ("Move", "move", "pct"),
            ("Close", "close_price", "price"),
            ("ATR", "daily_atr", "price"),
        ),
    },
}

_NIGHTLY_KIND_BY_CLASS = {
    "RunnerCandidate": "runner_fade",
    "EarningsMissCandidate": "earnings_miss",
    "ExhaustionGapCandidate": "exhaustion_gap",
    "EarningsBeatFadeCandidate": "beat_fade",
}


def resolve_nightly_kind(candidates: list, kind: Optional[str]) -> str:
    """Use an explicit kind, else the candidate class. Unknown input becomes generic."""
    if kind == "generic":
        return "generic"
    if kind in NIGHTLY_SPECS:
        return kind
    if kind is not None:
        logger.warning(
            "Unknown nightly watchlist kind %r; using a generic Move table", kind
        )
        return "generic"
    names = {type(c).__name__ for c in candidates}
    if len(names) == 1:
        inferred = _NIGHTLY_KIND_BY_CLASS.get(next(iter(names)))
        if inferred:
            return inferred
    logger.warning(
        "Could not infer nightly watchlist kind from %s; using a generic Move table",
        ", ".join(sorted(names)) or "empty list",
    )
    return "generic"


def _nightly_spec(kind: str) -> dict[str, Any]:
    return NIGHTLY_SPECS.get(kind) or NIGHTLY_SPECS["generic"]


def nightly_heading(kind: str, count: int) -> str:
    return f"{_nightly_spec(kind)['title']} \u2014 {count} ticker(s)"


def nightly_context(kind: str) -> str:
    definition = _nightly_spec(kind)["definition"]
    if definition:
        return f"{definition}\n{_NIGHTLY_MORNING}"
    return _NIGHTLY_MORNING


def nightly_email_subject(kind: str, candidates: list) -> str:
    title = _nightly_spec(kind)["title"]
    if not candidates:
        if kind == "runner_fade":
            return f"\U0001f4cb {title} \u2014 No runners today"
        return f"\U0001f4cb {title}"
    tickers = ", ".join(str(_nightly_lookup(c, "ticker") or "?") for c in candidates)
    return f"\U0001f4cb {title} \u2014 {len(candidates)}: {tickers}"


def _nightly_catalyst(candidate: Any) -> str:
    """Non-empty AI note. Slack and Discord tables do not print this."""
    raw = _nightly_lookup(candidate, "catalyst")
    if raw is None:
        return ""
    return str(raw).strip()


def _nightly_lookup(candidate: Any, field: str) -> Any:
    if isinstance(candidate, dict):
        return candidate.get(field)
    return getattr(candidate, field, None)


def _nightly_value(candidate: Any, kind: str, field: str) -> Any:
    """Missing attributes stay None so they render as an em dash, not zero."""
    if field == "display_close":
        if kind == "beat_fade":
            last = _nightly_lookup(candidate, "last_close")
            if last is not None:
                return last
        return _nightly_lookup(candidate, "close_price")
    if field == "move":
        pct = _nightly_lookup(candidate, "pct_change")
        if pct is not None:
            return pct
        return _nightly_lookup(candidate, "gap_pct")
    return _nightly_lookup(candidate, field)


def _nightly_token(value: Any, style: str) -> str:
    if style != "ticker" and value is None:
        return _NIGHTLY_MISSING
    if style == "ticker":
        return str(value) if value not in (None, "") else "?"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return _NIGHTLY_MISSING
    if style == "pct":
        return f"{number:+.1f}%"
    if style in {"rvol", "multiple"}:
        return f"{number:.1f}x"
    if style == "price":
        return f"${number:.2f}"
    return _NIGHTLY_MISSING


def _nightly_cell(token: str, style: str) -> str:
    if style == "ticker":
        return f"{token:<{_NIGHTLY_COL_W}}"
    return f"{token:>{_NIGHTLY_COL_W}}"


def render_nightly_table(candidates: list, kind: str) -> str:
    """Monospace table shared by Slack, Discord, and the console. Width stays near 44."""
    columns = _nightly_spec(kind)["columns"]
    header = " ".join(_nightly_cell(label, style) for label, _field, style in columns)
    rule = "\u2500" * len(header)
    rows = []
    for candidate in candidates:
        cells = []
        for _label, field, style in columns:
            token = _nightly_token(_nightly_value(candidate, kind, field), style)
            cells.append(_nightly_cell(token, style))
        rows.append(" ".join(cells))
    return "\n".join([header, rule, *rows])


def format_nightly_email_html(candidates: list, kind: Optional[str] = None) -> str:
    """HTML email for one nightly watchlist. Same columns as Slack."""
    kind = resolve_nightly_kind(candidates, kind)
    if not candidates:
        if kind == "runner_fade":
            return "<p>No runners today.</p>"
        return "<p>No tickers today.</p>"

    spec = _nightly_spec(kind)
    columns = spec["columns"]
    head = ""
    for label, _field, style in columns:
        align = "left" if style == "ticker" else "right"
        head += f'<th style="padding:8px 12px;text-align:{align};">{label}</th>'

    body = ""
    span = len(columns)
    for candidate in candidates:
        body += '<tr style="border-bottom:1px solid #2a2a3e;">'
        for _label, field, style in columns:
            token = _nightly_token(_nightly_value(candidate, kind, field), style)
            if style == "ticker":
                body += (
                    f'<td style="padding:8px 12px;font-weight:700;color:#00ff88;">{token}</td>'
                )
            else:
                body += f'<td style="padding:8px 12px;text-align:right;">{token}</td>'
        body += "</tr>"
        catalyst = _nightly_catalyst(candidate)
        if catalyst:
            body += (
                f'<tr><td colspan="{span}" style="padding:4px 12px 10px 12px;'
                f'color:#aaa;font-size:12px;">\U0001f4f0 {catalyst}</td></tr>'
            )

    heading = nightly_heading(kind, len(candidates))
    dated = f"{heading} \u2014 {now_et().strftime('%Y-%m-%d')}"
    return f"""
    <div style="font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;max-width:600px;margin:0 auto;">
      <div style="background:#1a1a2e;color:#fff;padding:16px 20px;border-radius:8px 8px 0 0;">
        <h2 style="margin:0;font-size:18px;">\U0001f4cb {dated}</h2>
        <p style="margin:4px 0 0;color:#888;font-size:13px;">{nightly_context(kind).replace(chr(10), "<br>")}</p>
      </div>

      <div style="background:#16213e;color:#eee;padding:0;">
        <table style="width:100%;border-collapse:collapse;font-size:13px;">
          <thead>
            <tr style="background:#0f3460;">{head}</tr>
          </thead>
          <tbody>{body}</tbody>
        </table>
      </div>

      <div style="background:#1a1a2e;color:#666;padding:12px 20px;border-radius:0 0 8px 8px;font-size:12px;text-align:center;">
        Setup Sniper &mdash; Nightly Scan
      </div>
    </div>
    """


def format_nightly_summary_console(candidates: list, kind: Optional[str] = None) -> str:
    """Terminal nightly table. Same title and columns as Slack."""
    kind = resolve_nightly_kind(candidates, kind)
    heading = nightly_heading(kind, len(candidates))
    bar = f"{CYAN}{BOLD}{'━' * 60}{RESET}"
    if not candidates:
        note = "No runners today." if kind == "runner_fade" else "No tickers today."
        return "\n".join([
            "",
            bar,
            f"{CYAN}{BOLD}  \U0001f4cb {heading}{RESET}",
            bar,
            "",
            f"  {DIM}{note}{RESET}",
            "",
        ])

    rendered = render_nightly_table(candidates, kind).splitlines()
    block = [f"  {rendered[0]}", f"  {rendered[1]}"]
    for candidate, row in zip(candidates, rendered[2:]):
        block.append(f"  {row}")
        catalyst = _nightly_catalyst(candidate)
        if catalyst:
            block.append(f"    {DIM}\U0001f4f0 {catalyst}{RESET}")
    table = "\n".join(block)
    definition = _nightly_spec(kind)["definition"]
    lines = [
        "",
        bar,
        f"{CYAN}{BOLD}  \U0001f4cb {heading}{RESET}",
        bar,
        "",
        table,
        "",
    ]
    if definition:
        lines.append(f"  {DIM}{definition}{RESET}")
    lines.append(f"  {DIM}{_NIGHTLY_MORNING}{RESET}")
    lines.extend([bar, ""])
    return "\n".join(lines)


# ─── ALERT MANAGER ─────────────────────────────────────────────────────

class AlertManager:
    """Dispatch alerts to all configured channels: console, Discord, email, log."""

    def __init__(
        self,
        config: AlertConfig,
        briefing=None,
        universe_builder=None,
        universe_top_n: int = 500,
        consolidator=None,
    ):
        self.config = config
        self.log_path = Path(config.log_file)
        self.briefing = briefing
        self.universe_builder = universe_builder
        self.universe_top_n = universe_top_n
        self.consolidator = consolidator

        # Log which channels are active on init
        channels = ["console"] if config.console_output else []
        if config.discord_webhook_url:
            channels.append("discord")
        if getattr(config, "slack_webhook_url", None):
            channels.append("slack")
        if config.email_enabled:
            channels.append(f"email ({config.email_to})")
        channels.append("logfile")
        logger.info(f"Alert channels: {', '.join(channels)}")

    # ─── Catalyst enrichment helpers ─────────────────────────────────────

    def enrich_alert(self, alert):
        """Attach AI catalyst text to a single alert, if briefing is available."""
        if self.universe_builder:
            try:
                ud = self.universe_builder.get_ticker_data(
                    getattr(alert, "ticker", "") or ""
                )
                if ud:
                    parts = [f"Rank #{ud.rank}/{self.universe_top_n}"]
                    if ud.relative_volume >= 1.5:
                        parts.append(f"{ud.relative_volume:.1f}x rel vol")
                    if abs(ud.gap_pct) > 1:
                        parts.append(f"Gap {ud.gap_pct:+.1f}%")
                    setattr(alert, "universe_context", " | ".join(parts))
            except Exception as e:
                logger.debug(f"Universe context skipped: {e}")

        if not self.briefing:
            return
        try:
            text = self.briefing.brief_alert(alert)
            if text:
                setattr(alert, "catalyst", text.strip())
        except Exception as e:
            logger.error(f"Failed to enrich alert with catalyst: {e}")

    def enrich_candidates(self, candidates: list):
        """Attach AI catalyst text to nightly candidates in-place."""
        if not self.briefing or not candidates:
            return
        try:
            self.briefing.brief_candidates(candidates)
        except Exception as e:
            logger.error(f"Failed to enrich nightly candidates with catalyst: {e}")

    def send_alerts_batch(self, alerts: list, deliver_fn=None):
        """
        Optional consolidation + shadow mode. deliver_fn defaults to send_morning_alert.
        USE_CONSOLIDATOR / SHADOW_MODE read from environment each call.
        """
        if not alerts:
            return
        deliver = deliver_fn or self.send_morning_alert
        use_c = os.getenv("USE_CONSOLIDATOR", "false").lower() == "true"
        shadow = os.getenv("SHADOW_MODE", "false").lower() == "true"
        if self.consolidator and (use_c or shadow):
            r = self.consolidator.process_batch(alerts, now_et())
            if shadow:
                self.consolidator.append_shadow(r.shadow_rows)
            if use_c:
                for a in r.delivery_order:
                    deliver(a)
                for a in getattr(r, "watch_order", []) or []:
                    self.send_watch_alert(a)
                return
        for a in alerts:
            deliver(a)

    def send_watch_alert(self, alert):
        """Send a shadow-only alert to the watch channel(s) and persist it.

        Compact one-liner — no email, no console fanfare. Used for setups in
        SHADOW_ONLY_SETUP_IDS (e.g. Setup 8 SHORT) and lower-grade alerts.
        """
        self.enrich_alert(alert)
        line = format_alert_watch_compact(alert)
        logger.info(f"[watch] {line}")

        if self.config.discord_watch_webhook_url:
            post_webhook(
                self.config.discord_watch_webhook_url,
                {"content": f"```\n{line}\n```"},
                "discord-watch",
            )

        if self.config.slack_watch_webhook_url:
            post_webhook(
                self.config.slack_watch_webhook_url,
                {"text": line},
                "slack-watch",
            )

        self._log_alert(alert, stream="watch")

    def send_morning_alert(self, alert):
        """Send a setup alert to all configured channels."""
        # Optionally attach catalyst context before formatting
        self.enrich_alert(alert)
        if self.config.console_output:
            print(format_alert_console(alert))

        # Build levels table used by both Discord and Slack
        levels = []
        if hasattr(alert, "pm_low"):
            levels.append(f"{'PM Low (entry)':<18} ${alert.pm_low:.2f}")
        if hasattr(alert, "pm_high"):
            levels.append(f"{'PM High':<18} ${alert.pm_high:.2f}")
        if hasattr(alert, "pm_price"):
            levels.append(f"{'PM Price':<18} ${alert.pm_price:.2f}")
        if hasattr(alert, "ema_9_current"):
            levels.append(f"{'9 EMA':<18} ${alert.ema_9_current:.2f}")
        if hasattr(alert, "close_price"):
            levels.append(f"{'Daily Close':<18} ${alert.close_price:.2f}")
        if hasattr(alert, "today_low"):
            levels.append(f"{'Today Low':<18} ${alert.today_low:.2f}")
        if hasattr(alert, "ema_9_daily"):
            levels.append(f"{'Daily 9 EMA':<18} ${alert.ema_9_daily:.2f}")
        if hasattr(alert, "pct_change_20d"):
            levels.append(f"{'20d Change':<18} {alert.pct_change_20d:+.1f}%")
        if hasattr(alert, "prior_swing_high"):
            levels.append(f"{'Swing High':<18} ${alert.prior_swing_high:.2f}")
        if getattr(alert, "daily_atr", None):
            levels.append(f"{'Daily ATR':<18} ${alert.daily_atr:.2f}")
        if getattr(alert, "stop_price", None) is not None:
            levels.append(f"{'Stop':<18} ${alert.stop_price:.2f}")
        if getattr(alert, "target_price", None) is not None:
            levels.append(f"{'Target':<18} ${alert.target_price:.2f}")
        if getattr(alert, "gap_pct", None) is not None:
            levels.append(f"{'Gap':<18} {alert.gap_pct:+.1f}%")
        if getattr(alert, "eps_surprise_percent", None) is not None:
            levels.append(f"{'EPS Surprise':<18} {alert.eps_surprise_percent:+.1f}%")
        if getattr(alert, "universe_context", ""):
            levels.append(f"{'Universe':<18} {alert.universe_context}")
        levels_table = "\n".join(levels) if levels else ""
        setup_name = getattr(alert, "setup", "SETUP")
        direction = str(getattr(alert, "direction", "SHORT")).upper()
        emoji = "🟡" if direction == "LONG" else "🔴"
        entry = getattr(alert, "entry", "")
        exit_plan = getattr(alert, "exit_plan", "")

        if self.config.discord_webhook_url:
            content = (
                f"{emoji} **{setup_name} — {alert.ticker} ({direction})**\n"
                f"```\n{levels_table}\n```\n"
                f"**Entry:** {entry}\n"
                f"**Exit:** {exit_plan}"
            )
            self._send_discord({"content": content})

        if self.config.slack_webhook_url:
            self._send_slack(
                {
                    "blocks": [
                        {
                            "type": "header",
                            "text": {
                                "type": "plain_text",
                                "text": f"{emoji} {setup_name} — {alert.ticker}",
                                "emoji": True,
                            },
                        },
                        {
                            "type": "section",
                            "text": {
                                "type": "mrkdwn",
                                "text": f"```\n{levels_table}\n```",
                            },
                        },
                        {
                            "type": "context",
                            "elements": [
                                {
                                    "type": "mrkdwn",
                                    "text": f"*Entry:* {entry}   *Exit:* {exit_plan}",
                                }
                            ],
                        },
                    ]
                }
            )

        if self.config.email_enabled:
            self._send_email(
                subject=f"{emoji} {getattr(alert, 'setup', 'SETUP')} — {alert.ticker} ({direction})",
                html=format_alert_email_html(alert),
            )

        self._log_alert(alert, stream="emitted")

    def send_nightly_summary(self, candidates: list, kind: Optional[str] = None):
        """Send one nightly watchlist. ``kind`` selects the title and column meanings."""
        self.enrich_candidates(candidates)
        kind = resolve_nightly_kind(candidates, kind)
        if self.config.console_output:
            print(format_nightly_summary_console(candidates, kind))

        if not candidates:
            # Only the runner table is posted when empty. The other three are skipped
            # by the caller, and must not borrow the "No runners today" line.
            if kind != "runner_fade":
                return
            if self.config.slack_webhook_url:
                self._send_slack(
                    {
                        "blocks": [
                            {
                                "type": "section",
                                "text": {
                                    "type": "mrkdwn",
                                    "text": "\U0001f4cb *Runner Fade Watchlist* \u2014 No runners today.",
                                },
                            }
                        ]
                    }
                )
            if self.config.email_enabled:
                self._send_email(
                    subject=nightly_email_subject(kind, candidates),
                    html=format_nightly_email_html(candidates, kind),
                )
            return

        table = render_nightly_table(candidates, kind)
        heading = nightly_heading(kind, len(candidates))
        context = nightly_context(kind)

        if self.config.discord_webhook_url:
            self._send_discord(
                {"content": f"\U0001f4cb **{heading}**\n```\n{table}\n```\n{context}"}
            )

        if self.config.slack_webhook_url:
            self._send_slack(
                {
                    "blocks": [
                        {
                            "type": "header",
                            "text": {
                                "type": "plain_text",
                                "text": heading,
                                "emoji": True,
                            },
                        },
                        {
                            "type": "section",
                            "text": {"type": "mrkdwn", "text": f"```\n{table}\n```"},
                        },
                        {
                            "type": "context",
                            "elements": [{"type": "mrkdwn", "text": context}],
                        },
                    ]
                }
            )

        if self.config.email_enabled:
            self._send_email(
                subject=nightly_email_subject(kind, candidates),
                html=format_nightly_email_html(candidates, kind),
            )

    # ─── Discord ──────────────────────────────────────────────────────

    def _send_discord(self, payload: dict):
        """POST to Discord webhook."""
        post_webhook(self.config.discord_webhook_url, payload, "discord")

    def _send_slack(self, payload: dict):
        """POST to Slack incoming webhook."""
        post_webhook(self.config.slack_webhook_url, payload, "slack")

    def _send_email(self, subject: str, html: str):
        """Send HTML email via SMTP (Gmail-friendly)."""
        if dry_run():
            print(json.dumps({"channel": "email", "payload": {"subject": subject}}))
            return
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = f"{self.config.email_sender_name} <{self.config.email_from}>"
        msg["To"] = self.config.email_to
        msg.attach(MIMEText(html, "html"))

        try:
            with smtplib.SMTP(self.config.smtp_server, self.config.smtp_port, timeout=10) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(self.config.email_login, self.config.email_password)
                server.sendmail(self.config.email_from, [self.config.email_to], msg.as_string())
                logger.debug(f"Email sent to {self.config.email_to}")
        except smtplib.SMTPAuthenticationError as e:
            logger.error(
                "SMTP authentication failed when sending email. "
                "If you're using Gmail, create an App Password and set ALERT_EMAIL_PASSWORD to that value. "
                f"Details: {e}"
            )
        except Exception as e:
            logger.error(f"Email delivery failed: {e}")

    # ─── Log File ─────────────────────────────────────────────────────

    def _log_alert(self, alert, stream: str = "emitted"):
        """Append alert to log file for journaling. Duck-typed for all setup types.

        Adds top-level numeric fields (entry_price, stop_price, target_price,
        orh, orl) so ``scripts/score_alerts.py`` can re-score the log directly
        without external reconstruction. Keeps the ``levels`` dict and string
        ``entry``/``exit`` for backward compatibility with anything that reads
        the old schema.
        """
        level_fields = [
            "pm_price",
            "pm_high",
            "pm_low",
            "yesterday_high",
            "ema_9_current",
            "ema_200_daily",
            "daily_atr",
            "gap_pct",
            "eps_surprise_percent",
            "revenue_surprise_percent",
            "five_day_pct_change",
            "volume_ratio",
            "universe_context",
        ]
        levels = {}
        for field in level_fields:
            val = getattr(alert, field, None)
            if val is not None:
                levels[field] = val

        # Numeric entry/stop/target — duck-typed across setup dataclasses.
        # Setup 8 uses entry_price/stop_price/target_1r, Setup 12 uses
        # stop_price/target_price, Setup 7 has no stop (PM-low break + cover-by-10am).
        entry_price = _first_float(alert, "entry_price")
        stop_price = _first_float(alert, "stop_price")
        target_price = _first_float(alert, "target_price", "target_1r")

        # Setup 8 geometry context (None for setups that don't expose it).
        orh = _first_float(alert, "orh")
        orl = _first_float(alert, "orl")

        # Stable setup_id derived from setup name — survives wording tweaks.
        setup_name = getattr(alert, "setup", "UNKNOWN")
        setup_id_name: Optional[str] = None
        try:
            from alert_consolidator import _parse_setup_id  # lazy: avoid cycles
            sid = _parse_setup_id(setup_name)
            if sid is not None:
                setup_id_name = sid.name
        except Exception as e:  # noqa: BLE001
            logger.debug(f"setup_id parse failed for {setup_name}: {e}")

        rr = None
        if entry_price is not None and stop_price is not None and target_price is not None:
            risk = abs(entry_price - stop_price)
            if risk > 0:
                rr = round(abs(target_price - entry_price) / risk, 3)

        entry = {
            "timestamp": now_et().isoformat(),
            "ticker": getattr(alert, "ticker", "UNKNOWN"),
            "setup": setup_name,
            "setup_id": setup_id_name,
            "direction": str(getattr(alert, "direction", "") or ""),
            "stream": stream,                      # "emitted" or "watch"
            "grade": getattr(alert, "grade", None),
            "score": getattr(alert, "score", None),
            "regime": getattr(alert, "regime", None),
            # Numeric trade plan — primary source of truth for score_alerts.py
            "entry_price": entry_price,
            "stop_price": stop_price,
            "target_price": target_price,
            "planned_rr": rr,
            # Setup 8 breakout-pullback geometry
            "orh": orh,
            "orl": orl,
            # Back-compat: old string fields and levels dict
            "levels": levels,
            "entry": getattr(alert, "entry", ""),
            "exit": getattr(alert, "exit_plan", ""),
            "confidence": getattr(alert, "confidence", ""),
        }
        try:
            with open(self.log_path, "a") as f:
                f.write(json.dumps(entry, default=str) + "\n")
        except Exception as e:
            logger.error(f"Failed to write alert log: {e}")
