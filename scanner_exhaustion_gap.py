"""
Setup 7: Exhaustion Gap Short Scanner
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Two phases:
  1. NIGHTLY SCAN
     → Use gainers snapshot + previous close to find gap-up names
     → Filter by gap %, liquidity, and relative volume
     → Save to exhaustion-gap watchlist

  2. MORNING PREMARKET CHECK
     → For each watchlist ticker, check:
       - Price below 9 EMA on 5-min chart
       - Supertrend RED
     → Fire alert with levels
"""
import json
import logging
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np

from config import ScannerConfig
from polygon_client import PolygonClient
from indicators import ema, supertrend, atr, relative_volume
from live_gap import (
    guard_short_target,
    quote_premarket,
    read_rows,
    record_decision,
    rows_for_morning,
    upsert_rows,
)
from market_clock import now_et, today_et

logger = logging.getLogger(__name__)


@dataclass
class ExhaustionGapCandidate:
    """A stock that qualified from the exhaustion gap nightly scan."""
    ticker: str
    gap_pct: float
    close_price: float
    open_price: float
    dollar_volume: float
    relative_vol: Optional[float]
    daily_atr: Optional[float]
    scan_date: str
    days_on_watch: int = 0        # Incremented each nightly scan
    first_seen_date: str = ""     # Date first added to watchlist (YYYY-MM-DD)


@dataclass
class ExhaustionGapAlert:
    """Fully qualified alert for Setup 7."""
    ticker: str
    setup: str = "EXHAUSTION GAP SHORT"
    direction: str = "SHORT"
    # Key levels
    prior_close: float = 0.0
    gap_open: float = 0.0
    pm_high: float = 0.0
    pm_low: float = 0.0
    ema_9_current: float = 0.0
    daily_atr: Optional[float] = None
    gap_pct: float = 0.0
    # State
    pm_price: float = 0.0
    supertrend_direction: str = ""
    below_9ema: bool = False
    # Meta
    entry: str = ""
    exit_plan: str = ""
    confidence: str = ""
    scan_date: str = ""


class ExhaustionGapScanner:
    """Setup 7: Exhaustion Gap Short."""

    def __init__(self, config: ScannerConfig):
        self.config = config
        self.gc = config.exhaustion_gap
        self.client = PolygonClient(config.api)
        self.watchlist_path = Path(config.exhaustion_watchlist_file)

    # ═══════════════════════════════════════════════════════════════════
    # PHASE 1: NIGHTLY SCAN
    # ═══════════════════════════════════════════════════════════════════

    def run_nightly_scan(self) -> list[ExhaustionGapCandidate]:
        """
        Find gap-up runners using gainers + previous close and session open.
        """
        logger.info("═══ NIGHTLY SCAN: Exhaustion Gap Short ═══")
        today = now_et().strftime("%Y-%m-%d")

        gainers = self.client.get_gainers(include_otc=False)
        logger.info(f"  → {len(gainers)} tickers from gainers endpoint")

        candidates: list[ExhaustionGapCandidate] = []

        for g in gainers:
            c = self.try_build_from_snapshot_gainer(g, today)
            if c:
                candidates.append(c)
                logger.info(
                    f"  ✓ {c.ticker}: gap +{c.gap_pct}%, "
                    f"{c.relative_vol}x vol, "
                    f"${c.close_price:.2f} close"
                )

        self._save_watchlist(candidates)
        logger.info(f"═══ NIGHTLY SCAN COMPLETE: {len(candidates)} exhaustion gaps on watchlist ═══")
        return candidates

    def try_build_from_snapshot_gainer(
        self, g: dict, scan_date: Optional[str] = None
    ) -> Optional[ExhaustionGapCandidate]:
        """
        Build one ExhaustionGapCandidate from a Polygon snapshot/gainers row (day + prevDay).
        Returns None if thresholds are not met.
        """
        today = scan_date or now_et().strftime("%Y-%m-%d")
        ticker = g.get("ticker", "")
        day_data = g.get("day", {})
        prev_day = g.get("prevDay", {})

        prev_close = float(prev_day.get("c", 0.0) or 0.0)
        open_price = float(day_data.get("o", 0.0) or 0.0)
        close_price = float(day_data.get("c", 0.0) or 0.0)
        volume = float(day_data.get("v", 0.0) or 0.0)

        if not ticker or prev_close <= 0 or open_price <= 0:
            return None

        gap_pct = ((open_price - prev_close) / prev_close) * 100.0
        if gap_pct < self.gc.min_gap_up_pct:
            return None

        dollar_volume = close_price * volume
        if close_price < self.gc.min_price or close_price > self.gc.max_price:
            return None
        if dollar_volume < self.gc.min_dollar_volume:
            return None

        daily_bars = self.client.get_daily_bars(ticker, days_back=self.gc.volume_lookback_days + 10)
        if len(daily_bars) < self.gc.volume_lookback_days:
            return None

        volumes = np.array([b["v"] for b in daily_bars], dtype=float)
        highs = np.array([b["h"] for b in daily_bars], dtype=float)
        lows = np.array([b["l"] for b in daily_bars], dtype=float)
        closes = np.array([b["c"] for b in daily_bars], dtype=float)

        rel_vol = relative_volume(volumes, self.gc.volume_lookback_days)
        if rel_vol is None or rel_vol < self.gc.min_volume_multiplier:
            return None

        atr_vals = atr(highs, lows, closes, period=14)
        last_atr = float(atr_vals[-1]) if not np.isnan(atr_vals[-1]) else None

        return ExhaustionGapCandidate(
            ticker=ticker,
            gap_pct=round(gap_pct, 1),
            close_price=round(close_price, 2),
            open_price=round(open_price, 2),
            dollar_volume=round(dollar_volume, 0),
            relative_vol=round(rel_vol, 1) if rel_vol else None,
            daily_atr=round(last_atr, 2) if last_atr else None,
            scan_date=today,
        )

    # ═══════════════════════════════════════════════════════════════════
    # PHASE 2: MORNING PREMARKET CHECK
    # ═══════════════════════════════════════════════════════════════════

    def run_morning_check(self) -> list[ExhaustionGapAlert]:
        """Evaluate exhaustion gap watchlist versus premarket price action."""
        logger.info("═══ MORNING CHECK: Exhaustion Gap Short ═══")
        self.checked_count = 0
        self.stale_count = 0

        active, stale = rows_for_morning(self._read_rows(), today_et())
        self.stale_count = len(stale)
        self.checked_count = len(active)
        stale_closes = 0
        for row in stale:
            if self._quote_only(row, f"suppress stale watchlist row {row.get('scan_date') or 'missing'}"):
                stale_closes += 1
        if not active and not stale:
            logger.info("Exhaustion gap watchlist is empty.")
            return []

        alerts: list[ExhaustionGapAlert] = []
        for candidate in active:
            ticker = candidate["ticker"]
            logger.info(f"  Checking {ticker}...")
            alert, missed_close = self._evaluate_premarket(candidate)
            if missed_close:
                stale_closes += 1
            if alert:
                alerts.append(alert)
                logger.info(f"    🔴 ALERT: {ticker} — exhaustion gap short setup")
            else:
                logger.info(f"    ○ {ticker} — conditions not met")

        if stale_closes:
            logger.info("stale_prev_close: skipped %d ticker(s)", stale_closes)
        logger.info(f"═══ MORNING CHECK COMPLETE: {len(alerts)} alerts ═══")
        return alerts

    def _quote_only(self, candidate: dict, decision: str) -> bool:
        """Record a live gap for a row that will not be alerted. Returns True when the daily bar was stale."""
        ticker = candidate.get("ticker") or "?"
        quote = quote_premarket(self.client, ticker, minutes=self.gc.ema_timeframe_minutes)
        prior = quote["prior"]
        record_decision(
            ticker,
            prior.day,
            prior.close,
            quote["pm"],
            quote["gap"],
            quote["atr"],
            decision if prior.ok else f"suppress stale_prev_close wanted {prior.day} got {prior.got}",
            suspect=quote["suspect"],
            target=quote["target"] if prior.ok else None,
        )
        return not prior.ok

    def _evaluate_premarket(self, candidate: dict) -> tuple[Optional[ExhaustionGapAlert], bool]:
        ticker = candidate["ticker"]
        quote = quote_premarket(self.client, ticker, minutes=self.gc.ema_timeframe_minutes)
        prior = quote["prior"]
        if not prior.ok or prior.close is None:
            record_decision(
                ticker, prior.day, None, quote["pm"], None, None,
                f"suppress stale_prev_close wanted {prior.day} got {prior.got}",
            )
            return None, True

        bars = quote["bars"]
        gap_pct = quote["gap"]
        current_price = quote["pm"]
        if not bars or current_price is None or gap_pct is None or len(bars) < self.gc.ema_period + 1:
            record_decision(
                ticker, prior.day, prior.close, current_price, gap_pct, quote["atr"],
                "suppress insufficient premarket bars",
                suspect=quote["suspect"],
            )
            return None, False

        if gap_pct < self.gc.min_gap_up_pct:
            record_decision(
                ticker, prior.day, prior.close, current_price, gap_pct, quote["atr"],
                f"suppress live gap {gap_pct:+.1f}% below min {self.gc.min_gap_up_pct:.1f}%",
                suspect=quote["suspect"],
                target=quote["target"],
            )
            return None, False

        closes = np.array([b["c"] for b in bars], dtype=float)
        highs = np.array([b["h"] for b in bars], dtype=float)
        lows = np.array([b["l"] for b in bars], dtype=float)
        pm_high = float(np.max(highs))
        pm_low = float(np.min(lows))

        if len(closes) >= self.gc.supertrend.period + 2:
            _, st_dir = supertrend(
                highs, lows, closes,
                period=self.gc.supertrend.period,
                multiplier=self.gc.supertrend.multiplier,
            )
            is_red = st_dir[-1] == -1
        else:
            is_red = True

        ema_9 = ema(closes, self.gc.ema_period)
        ema_9_current = float(ema_9[-1]) if not np.isnan(ema_9[-1]) else current_price
        below_9ema = current_price < ema_9_current
        if not (is_red and below_9ema):
            record_decision(
                ticker, prior.day, prior.close, current_price, gap_pct, quote["atr"],
                "suppress PM low break not confirmed",
                suspect=quote["suspect"],
                target=quote["target"],
            )
            return None, False

        daily_atr_val = quote["atr"]
        target, target_note = guard_short_target(current_price, daily_atr_val, pm_low)
        prior_label = f"{prior.close:.2f} ({prior.day.isoformat()})"
        entry = f"Short on break below PM low ${pm_low:.2f} vs prior close ${prior_label}"
        if target is not None:
            exit_plan = f"Cover by 10:00 AM ET. ATR target: ${target:.2f} (1 ATR below current)"
        elif target_note:
            exit_plan = f"Cover by 10:00 AM ET. {target_note}"
        else:
            exit_plan = "Cover by 10:00 AM ET."
        if quote["suspect"] and daily_atr_val is not None:
            exit_plan += " ATR suspect, using median true range of the last 5 sessions."

        confidence_factors = []
        if gap_pct >= self.gc.min_gap_up_pct + 5:
            confidence_factors.append("large gap")
        if candidate.get("relative_vol", 0) and candidate["relative_vol"] >= self.gc.min_volume_multiplier * 2:
            confidence_factors.append("extreme volume")
        if is_red and below_9ema:
            confidence_factors.append("trend aligned")
        confidence = "HIGH" if len(confidence_factors) >= 2 else "MEDIUM"

        record_decision(
            ticker, prior.day, prior.close, current_price, gap_pct, daily_atr_val,
            "alert",
            suspect=quote["suspect"],
            target=target,
        )
        return ExhaustionGapAlert(
            ticker=ticker,
            prior_close=round(prior.close, 2),
            gap_open=0.0,
            pm_high=pm_high,
            pm_low=pm_low,
            ema_9_current=round(ema_9_current, 2),
            daily_atr=round(daily_atr_val, 2) if daily_atr_val is not None else None,
            gap_pct=round(gap_pct, 1),
            pm_price=round(current_price, 2),
            supertrend_direction="RED" if is_red else "GREEN",
            below_9ema=below_9ema,
            entry=entry,
            exit_plan=exit_plan,
            confidence=f"{confidence} ({', '.join(confidence_factors)})" if confidence_factors else confidence,
            scan_date=prior.day.isoformat(),
        ), False

    # ═══════════════════════════════════════════════════════════════════
    # PERSISTENCE
    # ═══════════════════════════════════════════════════════════════════

    def _save_watchlist(self, new_candidates: list[ExhaustionGapCandidate]):
        """Replace an existing ticker with the newer row. Keep first_seen_date."""
        existing = self._read_rows()
        incoming = []
        for candidate in new_candidates:
            row = asdict(candidate) if hasattr(candidate, "__dataclass_fields__") else dict(candidate)
            row.setdefault("first_seen_date", row.get("scan_date", ""))
            incoming.append(row)
        merged = upsert_rows(existing, incoming)
        self.watchlist_path.write_text(json.dumps(merged, indent=2))
        logger.info(f"Exhaustion watchlist: {len(merged)} total ({len(incoming)} from this scan)")

    def _read_rows(self) -> list[dict]:
        return read_rows(self.watchlist_path)

    def _load_watchlist(self) -> list[dict]:
        """Morning view: only the prior trading day's rows."""
        kept, _stale = rows_for_morning(self._read_rows(), today_et())
        return kept

