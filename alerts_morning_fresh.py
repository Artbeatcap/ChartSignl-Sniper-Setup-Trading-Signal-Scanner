"""
alerts_morning_fresh.py
─────────────────────────────────────────────────────────────────────────
Discord / Slack / console formatters for the 8:30 AM premarket fresh scan.

Kept in a separate file so it doesn't pollute alerts.py, which is already
large and handles the nightly + morning (runner fade) formats.
"""

from typing import Any, Dict, List

from scanner_premarket_fresh import PremktMover


# ─── DIRECTION EMOJI MAP ──────────────────────────────────────────────
_DIR_EMOJI = {
    "SHORT":               "🔴",
    "SHORT (conditional)": "🟡",
    "LONG (Day Trade Only)":"🟢",
    "LONG":                "🟢",
    "WATCH":               "⚪",
}

_CONF_EMOJI = {"HIGH": "🔥", "MEDIUM": "⚡", "LOW": "💡"}


def _quote_line(
    symbol: str,
    row: Dict[str, Any] | None,
    *,
    with_dot: bool = False,
    ascii_only: bool = False,
) -> str:
    """Index line. A missing price is never printed as $0.00."""
    if not row or row.get("pm_price") is None or row.get("gap_pct") is None:
        return f"{symbol}  price unavailable"
    gap = float(row["gap_pct"])
    price = float(row["pm_price"])
    direction = row.get("direction") or "—"
    if ascii_only:
        direction = _dir_ascii(direction)
    sep = "  •  " if with_dot else "   "
    return f"{symbol}  {direction} {gap:+.2f}%{sep}${price:.2f}"


def _uvxy_line(row: Dict[str, Any] | None) -> str:
    if not row or row.get("pm_price") is None:
        return "UVXY  price unavailable"
    return f"UVXY  ${float(row['pm_price']):.2f} (VIX proxy)"


def _warning_suffix(bias: Dict[str, Any]) -> str:
    warning = (bias or {}).get("warning") or ""
    return f"\n{warning}" if warning else ""


def _cluster_line(cluster: Dict[str, Any], ascii_only: bool = False) -> str:
    if not cluster.get("cluster_active_today"):
        return ""
    tickers = ", ".join(cluster.get("cluster_tickers", []))
    size = cluster.get("cluster_size", len(cluster.get("cluster_tickers", [])))
    prefix = "Earnings Cluster Day Active" if ascii_only else "⚡ Earnings Cluster Day Active"
    sep = "--" if ascii_only else "—"
    return f"{prefix} {sep} {size} mega-cap reports: {tickers}"


def _wall_lines(mover: PremktMover) -> List[str]:
    lines = []
    for reason in getattr(mover, "wall_reasons", []) or []:
        lines.append(f"{'⚠ Wall':<18} {reason}")
    return lines


# ─── DISCORD ─────────────────────────────────────────────────────────

def build_discord_morning_fresh(result: Dict[str, Any]) -> List[dict]:
    """
    Returns a list of Discord webhook payloads — one per batch of movers.
    Discord embeds cap at 25 fields per message, so we chunk if needed.
    """
    movers: List[PremktMover] = result.get("movers", [])
    bias: Dict[str, Any] = result.get("market_bias", {})
    cluster: Dict[str, Any] = result.get("earnings_cluster", {})
    scan_time: str = result.get("scan_time", "")

    payloads = []

    # ── Header message (market bias) ─────────────────────────────────
    spy = bias.get("SPY", {})
    qqq = bias.get("QQQ", {})
    uvxy = bias.get("UVXY", {})
    regime = bias.get("regime", "UNKNOWN")

    regime_color = {
        "BEARISH OPEN": 0xE74C3C,
        "BULLISH OPEN": 0x2ECC71,
        "NEUTRAL OPEN": 0xF39C12,
        "VOLATILE OPEN": 0x9B59B6,
    }.get(regime, 0x95A5A6)

    spy_line = _quote_line("SPY", spy, with_dot=True)
    qqq_line = _quote_line("QQQ", qqq, with_dot=True)
    uvxy_line = _uvxy_line(uvxy)
    warning = _warning_suffix(bias)

    cluster_line = _cluster_line(cluster)
    cluster_desc = f"\n\n**{cluster_line}**" if cluster_line else ""

    if not movers:
        payloads.append({
            "embeds": [{
                "title": f"📋 8:30 AM Premarket Fresh Scan — No New Setups",
                "description": (
                    f"```\n{spy_line}\n{qqq_line}\n{uvxy_line}\n```\n"
                    f"All significant premarket movers are already on tonight's watchlist, "
                    f"or no movers qualified above the gap/volume thresholds."
                    f"{cluster_desc}{warning}"
                ),
                "color": regime_color,
                "footer": {"text": scan_time},
            }]
        })
        return payloads

    # ── Per-mover embeds ─────────────────────────────────────────────
    header_embed = {
        "title": f"📋 8:30 AM Premarket Fresh Scan — {len(movers)} New Mover(s)",
        "description": (
            f"**{regime}**\n"
            f"```\n{spy_line}\n{qqq_line}\n{uvxy_line}\n```"
            f"{cluster_desc}{warning}"
        ),
        "color": regime_color,
        "footer": {"text": scan_time},
    }
    payloads.append({"embeds": [header_embed]})

    for mover in movers:
        dir_emoji = _DIR_EMOJI.get(mover.direction, "⚪")
        conf_emoji = _CONF_EMOJI.get(mover.confidence, "")
        tag_str = " | ".join(mover.setup_tags)

        levels_lines = [
            f"{'PM Price':<18} ${mover.pm_price:.2f}  ({mover.gap_pct:+.1f}% gap)",
            f"{'PM High':<18} ${mover.pm_high:.2f}",
            f"{'PM Low':<18} ${mover.pm_low:.2f}",
            f"{'Prev Close':<18} ${mover.prev_close:.2f}",
        ]
        if mover.ema_9_pm:
            below = "✓ below" if mover.pm_price < mover.ema_9_pm else "✗ ABOVE"
            levels_lines.append(f"{'9 EMA (PM)':<18} ${mover.ema_9_pm:.2f}  ({below})")
        if mover.ema_200_daily:
            levels_lines.append(f"{'200 EMA (daily)':<18} ${mover.ema_200_daily:.2f}")
        if mover.daily_atr:
            levels_lines.append(f"{'Daily ATR':<18} ${mover.daily_atr:.2f}")
        if mover.near_ath:
            levels_lines.append(f"{'⚠ NEAR ATH':<18} ${mover.all_time_high:.2f}")
        rn = mover.near_round_number
        if rn:
            levels_lines.append(f"{'⚠ Near $' + str(int(rn)):<18} Round number wall")
        levels_lines.extend(_wall_lines(mover))
        pm_vol_pct = mover.relative_pm_volume * 100
        levels_lines.append(f"{'PM Volume':<18} {mover.pm_volume:,}  ({pm_vol_pct:.0f}% of avg day)")

        levels_block = "\n".join(levels_lines)

        embed: Dict[str, Any] = {
            "title": f"{dir_emoji} {mover.ticker}  {conf_emoji} {mover.confidence}",
            "description": (
                f"**{tag_str}**\n\n"
                f"```\n{levels_block}\n```\n"
                f"**Entry:** {mover.entry_note}\n"
                f"**Exit:**  {mover.exit_note}"
            ),
            "color": {
                "SHORT":               0xE74C3C,
                "SHORT (conditional)": 0xF39C12,
                "LONG (Day Trade Only)":0x2ECC71,
                "WATCH":               0x95A5A6,
            }.get(mover.direction, 0x95A5A6),
        }

        if mover.warning:
            embed["fields"] = [{
                "name": "⚠ Guardrails",
                "value": mover.warning,
                "inline": False,
            }]

        payloads.append({"embeds": [embed]})

    return payloads


# ─── SLACK ────────────────────────────────────────────────────────────

def build_slack_morning_fresh(result: Dict[str, Any]) -> dict:
    """
    Returns a single Slack Block Kit payload for the full morning fresh scan.
    All movers in one message to keep the channel clean.
    """
    movers: List[PremktMover] = result.get("movers", [])
    bias: Dict[str, Any] = result.get("market_bias", {})
    cluster: Dict[str, Any] = result.get("earnings_cluster", {})
    scan_time: str = result.get("scan_time", "")

    spy = bias.get("SPY", {})
    qqq = bias.get("QQQ", {})
    uvxy = bias.get("UVXY", {})
    regime = bias.get("regime", "UNKNOWN")

    spy_line = _quote_line("SPY", spy)
    qqq_line = _quote_line("QQQ", qqq)
    uvxy_line = _uvxy_line(uvxy)
    warning = (bias.get("warning") or "").strip()

    cluster_line = _cluster_line(cluster, ascii_only=True)
    header_context = f"*{regime}*"
    if warning:
        header_context += f"\n{warning}"
    if cluster_line:
        header_context += f"\n*{cluster_line}*"

    blocks = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"📋 8:30 AM Premarket Fresh Scan — {len(movers)} New Mover(s)",
                "emoji": True,
            }
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"{header_context}\n```{spy_line}\n{qqq_line}\n{uvxy_line}```"
            }
        },
        {"type": "divider"},
    ]

    if not movers:
        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": "No new setups — all qualified movers already on the nightly watchlist, or nothing passed gap/volume filters."
            }
        })
    else:
        for mover in movers:
            dir_emoji = _DIR_EMOJI.get(mover.direction, "⚪")
            conf_emoji = _CONF_EMOJI.get(mover.confidence, "")
            tag_str = " | ".join(mover.setup_tags)

            row = lambda label, val: f"{label:<18} {val}"
            rows = [
                row("PM Price", f"${mover.pm_price:.2f}  ({mover.gap_pct:+.1f}% gap)"),
                row("PM High/Low", f"${mover.pm_high:.2f} / ${mover.pm_low:.2f}"),
                row("Prev Close", f"${mover.prev_close:.2f}"),
            ]
            if mover.ema_9_pm:
                below = "below ✓" if mover.pm_price < mover.ema_9_pm else "ABOVE ✗"
                rows.append(row("9 EMA (PM)", f"${mover.ema_9_pm:.2f}  ({below})"))
            if mover.daily_atr:
                rows.append(row("Daily ATR", f"${mover.daily_atr:.2f}"))
            if mover.near_ath:
                rows.append(row("⚠ NEAR ATH", f"${mover.all_time_high:.2f}"))
            for reason in getattr(mover, "wall_reasons", []) or []:
                rows.append(row("Wall", reason))
            pm_vol_pct = mover.relative_pm_volume * 100
            rows.append(row("PM Volume", f"{mover.pm_volume:,}  ({pm_vol_pct:.0f}% of avg day)"))

            table = "\n".join(rows)

            body = (
                f"*{tag_str}*\n"
                f"```{table}```\n"
                f"*Entry:* {mover.entry_note}\n"
                f"*Exit:*  {mover.exit_note}"
            )
            if mover.warning:
                body += f"\n⚠ _{mover.warning}_"

            blocks.append({
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"{dir_emoji} *{mover.ticker}*  {conf_emoji} {mover.confidence}\n{body}"
                }
            })
            blocks.append({"type": "divider"})

    blocks.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"Scan time: {scan_time}"}]
    })

    return {"blocks": blocks}


def _dir_ascii(d: str) -> str:
    """Bias direction for terminals that cannot render Unicode arrows."""
    return {"▲": "up", "▼": "dn", "—": "flat"}.get(d, d if d else "?")


# ─── CONSOLE ─────────────────────────────────────────────────────────

def build_console_morning_fresh(result: Dict[str, Any]) -> str:
    """Terminal output for local testing / log review (ASCII-safe for Windows consoles)."""
    movers: List[PremktMover] = result.get("movers", [])
    bias: Dict[str, Any] = result.get("market_bias", {})
    cluster: Dict[str, Any] = result.get("earnings_cluster", {})
    scan_time: str = result.get("scan_time", "")

    lines = [
        "",
        "+" + "-" * 58 + "+",
        "|     8:30 AM PREMARKET FRESH SCAN                      |",
        "+" + "-" * 58 + "+",
        "",
    ]

    spy = bias.get("SPY", {})
    qqq = bias.get("QQQ", {})
    uvxy = bias.get("UVXY", {})
    regime = bias.get("regime", "?")

    lines += [
        f"  MARKET BIAS: {regime}",
        f"  {_quote_line('SPY', spy, ascii_only=True)}",
        f"  {_quote_line('QQQ', qqq, ascii_only=True)}",
        f"  {_uvxy_line(uvxy)}",
    ]
    if bias.get("warning"):
        lines.append(f"  {bias['warning']}")
    cluster_line = _cluster_line(cluster, ascii_only=True)
    if cluster_line:
        lines.append(f"  {cluster_line}")
    lines += [
        "",
        f"  {len(movers)} NEW MOVER(S) -- {scan_time}",
        "  " + "-" * 56,
    ]

    dir_mark = {
        "SHORT": "[S]",
        "SHORT (conditional)": "[S?]",
        "LONG (Day Trade Only)": "[L]",
        "LONG": "[L]",
        "WATCH": "[W]",
    }

    if not movers:
        lines.append("  No new setups this morning.")
    else:
        for m in movers:
            mark = dir_mark.get(m.direction, "[?]")
            lines += [
                "",
                f"  {mark}  {m.ticker}  [{m.confidence}]  {m.gap_pct:+.1f}% gap",
                f"     {' | '.join(m.setup_tags)}",
                f"     PM: ${m.pm_price:.2f}  H: ${m.pm_high:.2f}  L: ${m.pm_low:.2f}",
            ]
            if m.ema_9_pm:
                flag = "below 9EMA" if m.pm_price < m.ema_9_pm else "ABOVE 9EMA"
                lines.append(f"     9 EMA: ${m.ema_9_pm:.2f}  {flag}")
            if m.daily_atr:
                lines.append(f"     ATR: ${m.daily_atr:.2f}")
            for reason in getattr(m, "wall_reasons", []) or []:
                lines.append(f"     Wall: {reason}")
            lines.append(f"     Entry: {m.entry_note}")
            lines.append(f"     Exit:  {m.exit_note}")
            if m.warning:
                lines.append(f"     ! {m.warning}")
            lines.append("     " + "-" * 52)

    lines.append("")
    return "\n".join(lines)
