"""
Setup 12: Daily 9 EMA Pullback Long.

End-of-day scan for stocks in healthy daily uptrends that touched the daily
9 EMA and closed with a bullish reversal candle.
"""
import json
import logging
import os
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Optional

import numpy as np

from config import ScannerConfig
from conviction_score import MarketRegime
from indicators import atr, ema, supertrend
from polygon_client import PolygonClient
from range_floors import compute_levels, log_floor_decision

logger = logging.getLogger(__name__)


@dataclass
class Daily9EmaPullbackAlert:
    """Fully qualified alert for Setup 12."""

    ticker: str
    setup: str = "Daily 9 EMA Pullback Long"
    direction: str = "LONG"
    close_price: float = 0.0
    today_low: float = 0.0
    today_open: float = 0.0
    ema_9_daily: float = 0.0
    daily_atr: Optional[float] = None
    pct_change_20d: float = 0.0
    prior_swing_high: float = 0.0
    stop_price: Optional[float] = None
    target_price: Optional[float] = None
    entry: str = "Buy at open next day, or on first 5-min strength"
    exit_plan: str = ""
    confidence: str = ""
    scan_date: str = ""


def _load_regime() -> MarketRegime:
    path = Path(os.getenv("DATA_DIR", ".")) / "regime_today.json"
    if not path.exists():
        return MarketRegime.NEUTRAL
    try:
        return MarketRegime(json.loads(path.read_text(encoding="utf-8")).get("regime", "neutral"))
    except (json.JSONDecodeError, OSError, ValueError):
        return MarketRegime.NEUTRAL


class Daily9EmaPullbackScanner:
    """Setup 12: Daily 9 EMA Pullback Long."""

    # Daily-timeframe stop cap (× daily ATR). Looser than the 1.5x intraday
    # default because daily candle bodies are larger; tighter than no cap so
    # we don't ship QCOM-style 10%-of-price stops with sub-1 R:R.
    DAILY_STOP_ATR_MULTIPLE: float = 2.5

    _ALLOWED_REGIMES = frozenset({
        MarketRegime.NEUTRAL,
        MarketRegime.BULL,
        MarketRegime.STRONG_BULL,
    })

    def __init__(self, config: ScannerConfig):
        self.config = config
        self.dc = config.daily_9ema_pullback
        self.client = PolygonClient(config.api)
        # Per-scanner RangeConfig with a looser stop cap suited to the daily
        # timeframe. Inherits min/max R:R floors from the master config.
        self.range_config = replace(
            config.range_floor,
            max_stop_atr_multiple=self.DAILY_STOP_ATR_MULTIPLE,
        )

    def run_nightly_scan(self, tickers: list[str]) -> list[Daily9EmaPullbackAlert]:
        """Scan the supplied liquid universe for daily 9 EMA pullback longs."""
        regime = _load_regime()
        if regime not in self._ALLOWED_REGIMES:
            logger.info(f"Setup 12 skipped: regime={regime.value} does not allow daily pullback longs")
            return []

        logger.info("═══ NIGHTLY SCAN: Daily 9 EMA Pullback Long ═══")
        alerts: list[Daily9EmaPullbackAlert] = []
        scan_universe = tickers[: self.dc.max_candidates]

        for ticker in scan_universe:
            alert = self._scan_ticker(ticker)
            if alert:
                alerts.append(alert)
                logger.info(
                    f"  ✓ {ticker}: touched daily 9 EMA ${alert.ema_9_daily:.2f}, "
                    f"20d {alert.pct_change_20d:+.1f}%"
                )

        logger.info(f"═══ NIGHTLY SCAN COMPLETE: {len(alerts)} daily pullback longs ═══")
        return alerts

    def _scan_ticker(self, ticker: str) -> Optional[Daily9EmaPullbackAlert]:
        try:
            bars = self.client.get_daily_bars(ticker, days_back=45)
        except Exception as e:
            logger.debug(f"{ticker}: daily bars unavailable for Setup 12: {e}")
            return None

        min_bars = max(25, self.dc.supertrend.period + 2, self.dc.atr_period + 2)
        if len(bars) < min_bars:
            return None

        opens = np.array([b["o"] for b in bars], dtype=float)
        highs = np.array([b["h"] for b in bars], dtype=float)
        lows = np.array([b["l"] for b in bars], dtype=float)
        closes = np.array([b["c"] for b in bars], dtype=float)

        today_open = float(opens[-1])
        today_low = float(lows[-1])
        today_close = float(closes[-1])

        ema_vals = ema(closes, self.dc.ema_period)
        ema_9 = float(ema_vals[-1]) if not np.isnan(ema_vals[-1]) else 0.0
        if ema_9 <= 0:
            return None

        atr_vals = atr(highs, lows, closes, self.dc.atr_period)
        daily_atr = float(atr_vals[-1]) if not np.isnan(atr_vals[-1]) else None
        if daily_atr is None or daily_atr <= 0:
            return None

        _, st_dir = supertrend(
            highs,
            lows,
            closes,
            period=self.dc.supertrend.period,
            multiplier=self.dc.supertrend.multiplier,
        )
        if st_dir[-1] != 1:
            return None

        base = closes[-21]
        if base <= 0:
            return None
        pct_change_20d = float((today_close - base) / base * 100)
        if pct_change_20d <= self.dc.min_20d_pct_change:
            return None

        touch_distance = abs(today_low - ema_9)
        if touch_distance > daily_atr * self.dc.ema_touch_atr_fraction:
            return None

        if today_close <= today_open:
            return None

        prior_swing_high = float(np.max(highs[-21:-1])) if len(highs) >= 21 else float(np.max(highs[:-1]))
        atr_target = today_close + daily_atr * self.dc.target_atr_multiple
        raw_target = prior_swing_high if prior_swing_high > today_close else atr_target
        raw_stop = today_low - 0.02

        # Route through range_floors so Setup 12 inherits the same R:R floor,
        # smart target floor, and structural stop cap as the intraday setups.
        # This is the post-audit fix that prevents QCOM-style alerts shipping
        # at R:R 0.41 (entry $238 / stop at the day's low $214 / target $247).
        lv = compute_levels(
            entry_price=today_close,
            structural_stop_price=raw_stop,
            structural_target_price=raw_target,
            price=today_close,
            daily_atr=daily_atr,
            ticker=ticker,
            direction="long",
            config=self.range_config,
        )
        log_floor_decision(lv["log_entry"])
        if lv["skip"]:
            logger.info(f"  Suppressed {ticker}: {lv['skip_reason']}")
            return None

        stop = lv["stop"]
        target = lv["target"]

        exit_plan = (
            f"Stop below today's low ${stop:.2f}. "
            f"Target prior swing high / +{self.dc.target_atr_multiple:.0f} ATR near ${target:.2f}."
        )
        if lv["stop_was_widened"] or lv["floor_source"] != "structural":
            exit_plan += f" — {lv['floor_source']}"

        scan_date = ""
        if bars[-1].get("t"):
            scan_date = str(bars[-1]["t"])

        return Daily9EmaPullbackAlert(
            ticker=ticker,
            close_price=round(today_close, 2),
            today_low=round(today_low, 2),
            today_open=round(today_open, 2),
            ema_9_daily=round(ema_9, 2),
            daily_atr=round(daily_atr, 2),
            pct_change_20d=round(pct_change_20d, 1),
            prior_swing_high=round(prior_swing_high, 2),
            stop_price=stop,
            target_price=target,
            exit_plan=exit_plan,
            confidence="HIGH - daily uptrend, 9 EMA touch, bullish reversal",
            scan_date=scan_date,
        )
