"""
Setup 4: Major Stock Abnormal Gap Fade Scanner
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Two phases:
  1. NIGHTLY SCAN
     → Major earnings reporters (beat OR miss) + abnormal news/price gappers
     → Save to abnormal-gap fade watchlist with daily ATR context

  2. MORNING PREMARKET CHECK
     → Confirm persistent abnormal gap (>= N x daily ATR)
     → Alert on the SETUP (stock may still be holding PM highs — no 9 EMA gate)
     → Tiered entry: fade after open rejection or on confirmed rollover
"""
import json
import logging
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta

from live_gap import quote_premarket, read_rows, record_decision, rows_for_morning, upsert_rows
from market_clock import now_et, today_et
from pathlib import Path
from typing import Optional

import numpy as np

from config import ScannerConfig
from earnings_cluster import (
    MEGA_CAP_EARNINGS_TICKERS,
    fetch_earnings_cluster_context,
)
from polygon_client import PolygonClient
from indicators import ema, supertrend, atr, vwap

logger = logging.getLogger(__name__)


@dataclass
class EarningsBeatFadeCandidate:
    """A major stock on the abnormal-gap fade watchlist."""
    ticker: str
    company_name: str
    catalyst: str
    report_date: str
    report_time: str
    eps_surprise_percent: float
    revenue_surprise_percent: float
    close_price: float
    dollar_volume: float
    daily_atr: Optional[float]
    move_atr_multiple: Optional[float]
    gap_pct: Optional[float]
    near_ath: bool
    is_mega_cap: bool
    scan_date: str
    days_on_watch: int = 0
    first_seen_date: str = ""


@dataclass
class EarningsBeatFadeAlert:
    """Fully qualified alert for Setup 4."""
    ticker: str
    setup: str = "EARNINGS BEAT FADE"
    direction: str = "SHORT"
    prior_close: float = 0.0
    gap_open: float = 0.0
    gap_pct: float = 0.0
    gap_atr_multiple: float = 0.0
    pm_high: float = 0.0
    pm_low: float = 0.0
    ema_9_current: float = 0.0
    ema_65_current: Optional[float] = None
    supertrend_line: Optional[float] = None
    vwap_current: Optional[float] = None
    daily_atr: Optional[float] = None
    company_name: str = ""
    catalyst: str = ""
    report_date: str = ""
    report_time: str = ""
    eps_surprise_percent: float = 0.0
    revenue_surprise_percent: float = 0.0
    pm_price: float = 0.0
    supertrend_direction: str = ""
    below_9ema: bool = False
    near_ath: bool = False
    holding_pm_high: bool = False
    is_mega_cap: bool = False
    entry: str = ""
    exit_plan: str = ""
    confidence: str = ""
    scan_date: str = ""


class EarningsBeatFadeScanner:
    """Setup 4: Major Stock Abnormal Gap Fade (earnings beat/miss or news)."""

    def __init__(self, config: ScannerConfig):
        self.config = config
        self.bc = config.earnings_beat_fade
        self.client = PolygonClient(config.api)
        self.watchlist_path = Path(config.earnings_beat_watchlist_file)
        self.fmp = None
        if getattr(config, "fmp", None) and config.fmp.enabled:
            try:
                from fmp_client import FmpClient
                self.fmp = FmpClient(config.fmp.api_key, config.fmp.timeout_seconds)
                logger.info("Abnormal gap fade: FMP (primary) + Benzinga (fallback)")
            except Exception as e:
                logger.error(f"Failed to initialize FMP client, falling back to Benzinga only: {e}")
        else:
            logger.info("Abnormal gap fade: Benzinga only (set FMP_API_KEY for FMP support)")

    # ═══════════════════════════════════════════════════════════════════
    # PHASE 1: NIGHTLY SCAN
    # ═══════════════════════════════════════════════════════════════════

    def run_nightly_scan(self) -> list[EarningsBeatFadeCandidate]:
        """Find major abnormal-gap fade candidates (earnings reporters + news gappers)."""
        logger.info("═══ NIGHTLY SCAN: Major Abnormal Gap Fade ═══")
        today = now_et().date()
        start_date = (today - timedelta(days=self.bc.report_date_lookback_days)).strftime("%Y-%m-%d")
        end_date = today.strftime("%Y-%m-%d")
        scan_date = today.strftime("%Y-%m-%d")

        by_ticker: dict[str, EarningsBeatFadeCandidate] = {}

        # Path A: earnings reporters (beat OR miss) — AMC move confirmed in morning
        earnings_rows = self._fetch_earnings_rows(start_date, end_date)
        logger.info(f"  Earnings reporters in window: {len(earnings_rows)}")
        for e in earnings_rows:
            c = self._try_build_from_earnings(e, scan_date)
            if c:
                by_ticker[c.ticker] = c

        # Path B: news/price gappers — abnormal day move vs ATR, no earnings required
        gainers = self.client.get_gainers(include_otc=False)
        logger.info(f"  Gainers snapshot: {len(gainers)} tickers")
        earnings_tickers = {c.ticker for c in by_ticker.values()}
        for g in gainers:
            ticker = str(g.get("ticker", "")).upper()
            if not ticker or ticker in earnings_tickers:
                continue
            c = self._try_build_from_gainer(g, scan_date)
            if c:
                by_ticker[c.ticker] = c

        candidates = list(by_ticker.values())
        self._save_watchlist(candidates)
        logger.info(
            f"═══ NIGHTLY SCAN COMPLETE: {len(candidates)} abnormal-gap names on watchlist ═══"
        )
        return candidates

    def _fetch_earnings_rows(self, start_date: str, end_date: str) -> list[dict]:
        if self.fmp is not None:
            return self.fmp.get_recent_earnings_movers(
                lookback_days=self.bc.report_date_lookback_days,
            )
        raw = self.client.get_earnings({
            "date.gte": start_date,
            "date.lte": end_date,
            "limit": 5000,
        })
        rows = []
        for e in raw:
            ticker = e.get("ticker")
            if not ticker:
                continue
            eps_sp = e.get("eps_surprise_percent")
            rev_sp = e.get("revenue_surprise_percent")
            if eps_sp is None or rev_sp is None:
                continue
            rows.append({
                "ticker": ticker,
                "company_name": e.get("company_name", ""),
                "date": e.get("date", ""),
                "time": e.get("time", ""),
                "eps_surprise_percent": float(eps_sp),
                "revenue_surprise_percent": float(rev_sp),
            })
        return rows

    @staticmethod
    def _catalyst_tag(eps_sp: float, rev_sp: float) -> str:
        eps_beat = eps_sp >= 0
        rev_beat = rev_sp >= 0
        if eps_beat and rev_beat:
            return "earnings beat"
        if not eps_beat and not rev_beat:
            return "earnings miss"
        return "earnings"

    def _is_major(self, ticker: str, dollar_volume: float) -> tuple[bool, bool]:
        is_mega_cap = ticker in MEGA_CAP_EARNINGS_TICKERS
        if not self.bc.major_only:
            return True, is_mega_cap
        if is_mega_cap or dollar_volume >= self.bc.min_dollar_volume:
            return True, is_mega_cap
        return False, is_mega_cap

    def _daily_context(self, ticker: str, ref_price: float) -> tuple[Optional[float], Optional[float], bool]:
        """Return (daily_atr, move_atr_multiple vs ref_price, near_ath)."""
        daily_bars = self.client.get_daily_bars(ticker, days_back=260)
        if len(daily_bars) < 15:
            return None, None, False

        highs = np.array([b["h"] for b in daily_bars], dtype=float)
        lows = np.array([b["l"] for b in daily_bars], dtype=float)
        closes = np.array([b["c"] for b in daily_bars], dtype=float)

        atr_vals = atr(highs, lows, closes, period=14)
        last_atr = float(atr_vals[-1]) if not np.isnan(atr_vals[-1]) else None

        all_time_high = float(np.max(highs))
        near_ath = False
        if ref_price > 0 and all_time_high > 0:
            dist_pct = abs(all_time_high - ref_price) / ref_price * 100.0
            near_ath = dist_pct <= self.bc.near_ath_proximity_pct

        move_atr = None
        if last_atr and last_atr > 0 and len(closes) >= 2:
            prev_close = float(closes[-2])
            move_dollars = ref_price - prev_close
            if move_dollars > 0:
                move_atr = move_dollars / last_atr

        return last_atr, move_atr, near_ath

    def _try_build_from_earnings(self, e: dict, scan_date: str) -> Optional[EarningsBeatFadeCandidate]:
        ticker = str(e.get("ticker", "")).upper()
        if not ticker:
            return None

        eps_sp = float(e.get("eps_surprise_percent", 0.0) or 0.0)
        rev_sp = float(e.get("revenue_surprise_percent", 0.0) or 0.0)

        prev = self.client.get_previous_close(ticker)
        if not prev:
            return None

        close = float(prev.get("c", 0.0) or 0.0)
        volume = float(prev.get("v", 0.0) or 0.0)
        dollar_volume = close * volume

        if close < self.bc.min_price or close > self.bc.max_price:
            return None

        is_major, is_mega_cap = self._is_major(ticker, dollar_volume)
        if not is_major:
            return None

        daily_atr, move_atr, near_ath = self._daily_context(ticker, close)
        catalyst = self._catalyst_tag(eps_sp, rev_sp)

        candidate = EarningsBeatFadeCandidate(
            ticker=ticker,
            company_name=e.get("company_name", ""),
            catalyst=catalyst,
            report_date=e.get("date", ""),
            report_time=e.get("time", ""),
            eps_surprise_percent=round(eps_sp, 1),
            revenue_surprise_percent=round(rev_sp, 1),
            close_price=round(close, 2),
            dollar_volume=round(dollar_volume, 0),
            daily_atr=round(daily_atr, 2) if daily_atr else None,
            move_atr_multiple=round(move_atr, 2) if move_atr else None,
            gap_pct=None,
            near_ath=near_ath,
            is_mega_cap=is_mega_cap,
            scan_date=scan_date,
        )
        logger.info(
            f"  ✓ {ticker}: {catalyst}, EPS {eps_sp:+.1f}%, Rev {rev_sp:+.1f}%, "
            f"close ${close:.2f}{' [mega-cap]' if is_mega_cap else ''}"
            f"{' [near ATH]' if near_ath else ''}"
        )
        return candidate

    def _try_build_from_gainer(self, g: dict, scan_date: str) -> Optional[EarningsBeatFadeCandidate]:
        ticker = str(g.get("ticker", "")).upper()
        day_data = g.get("day", {})
        prev_day = g.get("prevDay", {})

        prev_close = float(prev_day.get("c", 0.0) or 0.0)
        open_price = float(day_data.get("o", 0.0) or 0.0)
        close_price = float(day_data.get("c", 0.0) or 0.0)
        volume = float(day_data.get("v", 0.0) or 0.0)

        if not ticker or prev_close <= 0 or open_price <= 0:
            return None

        gap_pct = ((open_price - prev_close) / prev_close) * 100.0
        if gap_pct < self.bc.min_gap_up_pct:
            return None

        dollar_volume = close_price * volume
        if close_price < self.bc.min_price or close_price > self.bc.max_price:
            return None

        is_major, is_mega_cap = self._is_major(ticker, dollar_volume)
        if not is_major:
            return None

        daily_atr, move_atr, near_ath = self._daily_context(ticker, close_price)
        if daily_atr is None or move_atr is None:
            return None
        if move_atr < self.bc.nightly_min_move_atr_multiple:
            return None

        candidate = EarningsBeatFadeCandidate(
            ticker=ticker,
            company_name="",
            catalyst="news",
            report_date="",
            report_time="",
            eps_surprise_percent=0.0,
            revenue_surprise_percent=0.0,
            close_price=round(prev_close, 2),
            dollar_volume=round(dollar_volume, 0),
            daily_atr=round(daily_atr, 2),
            move_atr_multiple=round(move_atr, 2),
            gap_pct=round(gap_pct, 1),
            near_ath=near_ath,
            is_mega_cap=is_mega_cap,
            scan_date=scan_date,
        )
        logger.info(
            f"  ✓ {ticker}: news gap +{gap_pct:.1f}% ({move_atr:.1f}x ATR), "
            f"close ${close_price:.2f}{' [mega-cap]' if is_mega_cap else ''}"
            f"{' [near ATH]' if near_ath else ''}"
        )
        return candidate

    # ═══════════════════════════════════════════════════════════════════
    # PHASE 2: MORNING PREMARKET CHECK
    # ═══════════════════════════════════════════════════════════════════

    def run_morning_check(self) -> list[EarningsBeatFadeAlert]:
        """Evaluate abnormal-gap watchlist — alert on setup, not rollover confirmation."""
        logger.info("═══ MORNING CHECK: Major Abnormal Gap Fade ═══")
        self.checked_count = 0
        self.stale_count = 0

        active, stale = rows_for_morning(self._read_rows(), today_et())
        self.stale_count = len(stale)
        self.checked_count = len(active)
        stale_closes = 0
        for row in stale:
            ticker = row.get("ticker") or "?"
            quote = quote_premarket(self.client, ticker, minutes=self.bc.ema_timeframe_minutes)
            prior = quote["prior"]
            decision = (
                f"suppress stale watchlist row {row.get('scan_date') or 'missing'}"
                if prior.ok
                else f"suppress stale_prev_close wanted {prior.day} got {prior.got}"
            )
            record_decision(
                ticker, prior.day, prior.close, quote["pm"], quote["gap"], quote["atr"],
                decision, suspect=quote["suspect"], target=quote["target"] if prior.ok else None,
            )
            if not prior.ok:
                stale_closes += 1
        if stale_closes:
            logger.info("stale_prev_close: skipped %d ticker(s)", stale_closes)
        watchlist = active
        if not watchlist and not stale:
            logger.info("Abnormal gap fade watchlist is empty.")
            return []

        cluster_ctx = None
        if self.fmp is not None:
            try:
                cluster_ctx = fetch_earnings_cluster_context(self.fmp, today_et())
            except Exception as e:
                logger.debug(f"Could not fetch earnings cluster context: {e}")

        alerts: list[EarningsBeatFadeAlert] = []
        for candidate in watchlist:
            ticker = candidate["ticker"]
            logger.info(f"  Checking {ticker}...")
            alert = self._evaluate_premarket(candidate, cluster_ctx)
            if alert:
                alerts.append(alert)
                logger.info(f"    🔴 ALERT: {ticker} — abnormal gap fade setup")
            else:
                logger.info(f"    ○ {ticker} — conditions not met")

        logger.info(f"═══ MORNING CHECK COMPLETE: {len(alerts)} alerts ═══")
        return alerts

    def _evaluate_premarket(
        self,
        candidate: dict,
        cluster_ctx=None,
    ) -> Optional[EarningsBeatFadeAlert]:
        ticker = candidate["ticker"]
        quote = quote_premarket(self.client, ticker, minutes=self.bc.ema_timeframe_minutes)
        prior = quote["prior"]
        if not prior.ok or not prior.close:
            record_decision(
                ticker, prior.day, None, quote["pm"], None, None,
                f"suppress stale_prev_close wanted {prior.day} got {prior.got}",
            )
            return None

        bars = quote["bars"]
        prior_close = float(prior.close)
        current_price = quote["pm"]
        gap_pct = quote["gap"]
        daily_atr_val = quote["atr"] if quote["atr"] else candidate.get("daily_atr")
        if not bars or current_price is None or gap_pct is None or len(bars) < self.bc.ema_period + 1:
            record_decision(
                ticker, prior.day, prior_close, current_price, gap_pct, quote["atr"],
                "suppress insufficient premarket bars", suspect=quote["suspect"],
            )
            return None
        if gap_pct < self.bc.min_gap_up_pct:
            record_decision(
                ticker, prior.day, prior_close, current_price, gap_pct, quote["atr"],
                f"suppress live gap {gap_pct:+.1f}% below min {self.bc.min_gap_up_pct:.1f}%",
                suspect=quote["suspect"], target=quote["target"],
            )
            return None

        closes = np.array([b["c"] for b in bars], dtype=float)
        highs = np.array([b["h"] for b in bars], dtype=float)
        lows = np.array([b["l"] for b in bars], dtype=float)
        volumes = np.array([b.get("v", b.get("volume", 0)) for b in bars], dtype=float)
        pm_high = float(np.max(highs))
        pm_low = float(np.min(lows))

        if not daily_atr_val or float(daily_atr_val) <= 0:
            record_decision(
                ticker, prior.day, prior_close, current_price, gap_pct, None,
                "suppress no daily ATR",
            )
            return None

        gap_dollars = current_price - prior_close
        gap_atr_multiple = gap_dollars / float(daily_atr_val)
        if gap_atr_multiple < self.bc.min_gap_atr_multiple:
            record_decision(
                ticker, prior.day, prior_close, current_price, gap_pct, daily_atr_val,
                f"suppress gap {gap_atr_multiple:.1f}x ATR below min {self.bc.min_gap_atr_multiple}x",
                suspect=quote["suspect"],
            )
            return None

        st_line_val = None
        if len(closes) >= self.bc.supertrend.period + 2:
            st_line, st_dir = supertrend(
                highs,
                lows,
                closes,
                period=self.bc.supertrend.period,
                multiplier=self.bc.supertrend.multiplier,
            )
            is_red = st_dir[-1] == -1
            st_line_val = float(st_line[-1]) if not np.isnan(st_line[-1]) else None
        else:
            is_red = False

        ema_9 = ema(closes, self.bc.ema_period)
        ema_9_current = float(ema_9[-1]) if not np.isnan(ema_9[-1]) else current_price
        below_9ema = current_price < ema_9_current

        ema_65_current = None
        if len(closes) >= self.bc.add_ema_period:
            ema_65 = ema(closes, self.bc.add_ema_period)
            ema_65_current = float(ema_65[-1]) if not np.isnan(ema_65[-1]) else None

        vwap_vals = vwap(highs, lows, closes, volumes)
        vwap_current = float(vwap_vals[-1]) if len(vwap_vals) and not np.isnan(vwap_vals[-1]) else None

        holding_pm_high = current_price >= pm_high * 0.995

        if self.bc.require_below_9ema and not (is_red and below_9ema):
            record_decision(
                ticker, prior.day, prior_close, current_price, gap_pct, daily_atr_val,
                "suppress PM low break not confirmed", suspect=quote["suspect"],
            )
            return None

        add_levels = []
        if ema_65_current:
            add_levels.append(f"65 EMA ${ema_65_current:.2f}")
        if st_line_val:
            add_levels.append(f"supertrend ${st_line_val:.2f}")
        if vwap_current:
            add_levels.append(f"VWAP ${vwap_current:.2f}")
        add_zone = " / ".join(add_levels) if add_levels else "65 EMA / supertrend resistance"
        prior_phrase = f" vs prior close ${prior_close:.2f} ({prior.day.isoformat()})"

        if is_red and below_9ema:
            entry = (
                f"Rejection confirmed — short break below PM low ${pm_low:.2f} after abnormal gap "
                f"(+{gap_pct:.1f}%, {gap_atr_multiple:.1f}x ATR){prior_phrase}; add into {add_zone}"
            )
        elif holding_pm_high:
            entry = (
                f"Holding PM high ${pm_high:.2f} — wait for first 1-5 min rejection candle after open, "
                f"then fade{prior_phrase}; add into {add_zone}"
            )
        else:
            entry = (
                f"Abnormal gap (+{gap_pct:.1f}%, {gap_atr_multiple:.1f}x ATR) — fade on break below "
                f"PM low ${pm_low:.2f}{prior_phrase}; add into {add_zone}"
            )

        exit_plan = (
            f"Cover when price extends far from 9 EMA (~{self.bc.exit_time}). "
            f"Stop: hold above PM high ${pm_high:.2f} on 5-min bar."
        )

        confidence_factors = []
        if gap_atr_multiple >= self.bc.min_gap_atr_multiple * 2:
            confidence_factors.append("extreme gap vs ATR")
        elif gap_atr_multiple >= self.bc.min_gap_atr_multiple:
            confidence_factors.append("abnormal gap vs ATR")
        if candidate.get("near_ath"):
            confidence_factors.append("near ATH")
        if candidate.get("is_mega_cap"):
            confidence_factors.append("mega-cap")
        if is_red and below_9ema:
            confidence_factors.append("showing weakness")
        if cluster_ctx and cluster_ctx.cluster_active_today:
            confidence_factors.append("earnings cluster day")
        report_time = str(candidate.get("report_time", "")).lower()
        if report_time in {"amc", "after market close", "after close", "post-market", "pm", "after-hours"}:
            confidence_factors.append("AH reporter")
        catalyst = candidate.get("catalyst", "")
        if catalyst:
            confidence_factors.append(catalyst)

        confidence = "HIGH" if len(confidence_factors) >= 3 else "MEDIUM"
        record_decision(
            ticker, prior.day, prior_close, current_price, gap_pct, float(daily_atr_val),
            "alert", suspect=quote["suspect"], target=quote["target"],
        )

        return EarningsBeatFadeAlert(
            ticker=ticker,
            prior_close=round(prior_close, 2),
            gap_open=round(current_price, 2),
            gap_pct=round(gap_pct, 1),
            gap_atr_multiple=round(gap_atr_multiple, 2),
            pm_high=round(pm_high, 2),
            pm_low=round(pm_low, 2),
            ema_9_current=round(ema_9_current, 2),
            ema_65_current=round(ema_65_current, 2) if ema_65_current else None,
            supertrend_line=round(st_line_val, 2) if st_line_val else None,
            vwap_current=round(vwap_current, 2) if vwap_current else None,
            daily_atr=daily_atr_val,
            company_name=candidate.get("company_name", ""),
            catalyst=catalyst,
            report_date=candidate.get("report_date", ""),
            report_time=candidate.get("report_time", ""),
            eps_surprise_percent=candidate.get("eps_surprise_percent", 0.0),
            revenue_surprise_percent=candidate.get("revenue_surprise_percent", 0.0),
            pm_price=round(current_price, 2),
            supertrend_direction="RED" if is_red else "GREEN",
            below_9ema=below_9ema,
            near_ath=bool(candidate.get("near_ath")),
            holding_pm_high=holding_pm_high,
            is_mega_cap=bool(candidate.get("is_mega_cap")),
            entry=entry,
            exit_plan=exit_plan,
            confidence=f"{confidence} ({', '.join(confidence_factors)})" if confidence_factors else confidence,
            scan_date=prior.day.isoformat(),
        )

    # ═══════════════════════════════════════════════════════════════════
    # PERSISTENCE
    # ═══════════════════════════════════════════════════════════════════

    def _save_watchlist(self, new_candidates: list[EarningsBeatFadeCandidate]):
        """Replace an existing ticker with the newer row. Keep first_seen_date."""
        incoming = []
        for candidate in new_candidates:
            row = asdict(candidate) if hasattr(candidate, "__dataclass_fields__") else dict(candidate)
            row.setdefault("first_seen_date", row.get("scan_date", ""))
            incoming.append(row)
        merged = upsert_rows(self._read_rows(), incoming)
        self.watchlist_path.write_text(json.dumps(merged, indent=2))
        logger.info(f"Abnormal gap fade watchlist: {len(merged)} total ({len(incoming)} from this scan)")

    def _read_rows(self) -> list[dict]:
        return read_rows(self.watchlist_path)

    def _load_watchlist(self) -> list[dict]:
        kept, _stale = rows_for_morning(self._read_rows(), today_et())
        return kept
