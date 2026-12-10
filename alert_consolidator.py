"""Scanner alerts → score → AlertPipeline (dedup/cooldown/cap). regime: data/regime_today.json."""
from __future__ import annotations

import json
import logging
import os
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from alert_pipeline import Alert, AlertPipeline, PipelineConfig
from conviction_score import Direction, MarketRegime, SetupId, SetupResult

logger = logging.getLogger(__name__)

# Default setups routed to watch-only (silent shadow stream) pending re-validation
# from the 30-day audit. Override via env: SHADOW_ONLY_SETUP_IDS="ORL_VWAP_9EMA,DAILY_9EMA_PULLBACK_LONG"
_DEFAULT_SHADOW_ONLY = "ORL_VWAP_9EMA,DAILY_9EMA_PULLBACK_LONG"


def _load_shadow_only_setup_ids() -> frozenset[SetupId]:
    raw = os.getenv("SHADOW_ONLY_SETUP_IDS", _DEFAULT_SHADOW_ONLY)
    out: set[SetupId] = set()
    for name in (raw or "").split(","):
        name = name.strip().upper()
        if not name:
            continue
        try:
            out.add(SetupId[name])
        except KeyError:
            logger.warning(f"SHADOW_ONLY_SETUP_IDS: unknown SetupId '{name}' (ignored)")
    return frozenset(out)

_RB = {
    SetupId.VIX_SPIKE_MEAN_REVERSION: frozenset({MarketRegime.PANIC, MarketRegime.STRONG_BEAR}),
    SetupId.VIX_CRASH_REVERSAL: frozenset({MarketRegime.STRONG_BULL, MarketRegime.BULL}),
    SetupId.EARNINGS_MISS_SHORT: None,
    SetupId.EARNINGS_BEAT_FADE_ATH: None,
    SetupId.NEWS_GAP_UP_BEAR_MARKET: frozenset({MarketRegime.BEAR, MarketRegime.STRONG_BEAR, MarketRegime.PANIC}),
    SetupId.PRIOR_DAY_RUNNER_FADE: None,
    SetupId.EXHAUSTION_GAP_SHORT: None,
    SetupId.ORL_VWAP_9EMA: frozenset({MarketRegime.NEUTRAL, MarketRegime.BEAR, MarketRegime.STRONG_BEAR, MarketRegime.PANIC}),
    SetupId.ORH_VWAP_9EMA_LONG: frozenset({MarketRegime.NEUTRAL, MarketRegime.BULL, MarketRegime.STRONG_BULL}),
    SetupId.DEAD_CAT_BOUNCE: frozenset({MarketRegime.BEAR, MarketRegime.STRONG_BEAR, MarketRegime.PANIC}),
    SetupId.BLACK_SWAN_REVERSAL: frozenset({MarketRegime.PANIC, MarketRegime.STRONG_BEAR}),
    SetupId.DAILY_9EMA_PULLBACK_LONG: frozenset({MarketRegime.NEUTRAL, MarketRegime.BULL, MarketRegime.STRONG_BULL}),
    SetupId.DAY1_CATALYST_GAP_LONG: None,
}
_BEARS = frozenset({MarketRegime.BEAR, MarketRegime.STRONG_BEAR, MarketRegime.PANIC})
INVERSE_ETF_SET = frozenset({
    "NVD",
    "SQQQ",
    "SPXS",
    "SOXS",
    "TZA",
    "SDOW",
    "SH",
    "PSQ",
    "SDS",
    "QID",
    "TWM",
    "DOG",
    "DXD",
    "NVDS",
})

# Exact-match keys (uppercased) → SetupId. Includes the current literal strings
# in scanner_*.py plus the alternates the reference consolidator recognized, so
# this survives minor rewording without changing the canonical ID.
SETUP_NAME_TO_ID: dict[str, SetupId] = {
    "VIX SPIKE MEAN REVERSION":             SetupId.VIX_SPIKE_MEAN_REVERSION,
    "VIX CRASH REVERSAL":                   SetupId.VIX_CRASH_REVERSAL,
    "EARNINGS MISS SHORT":                  SetupId.EARNINGS_MISS_SHORT,
    "EARNINGS BEAT FADE":                   SetupId.EARNINGS_BEAT_FADE_ATH,
    "EARNINGS BEAT FADE AT ATH":            SetupId.EARNINGS_BEAT_FADE_ATH,
    "NEWS GAP UP REVERSAL":                 SetupId.NEWS_GAP_UP_BEAR_MARKET,
    "GAP UP REVERSAL (BEAR MARKET)":        SetupId.NEWS_GAP_UP_BEAR_MARKET,
    "GAP UP REVERSAL BEAR MARKET":          SetupId.NEWS_GAP_UP_BEAR_MARKET,
    "PRIOR DAY RUNNER FADE":                SetupId.PRIOR_DAY_RUNNER_FADE,
    "EXHAUSTION GAP SHORT":                 SetupId.EXHAUSTION_GAP_SHORT,
    "ORL + VWAP + 9EMA":                    SetupId.ORL_VWAP_9EMA,
    "ORL + VWAP REJECT + 9 EMA":            SetupId.ORL_VWAP_9EMA,
    "ORL VWAP 9EMA":                        SetupId.ORL_VWAP_9EMA,
    "ORH + VWAP + 9EMA":                    SetupId.ORH_VWAP_9EMA_LONG,
    "ORH BREAK + 9 EMA HOLD":               SetupId.ORH_VWAP_9EMA_LONG,
    "ORH VWAP 9EMA LONG":                   SetupId.ORH_VWAP_9EMA_LONG,
    "DEAD CAT BOUNCE":                      SetupId.DEAD_CAT_BOUNCE,
    "CATALYST BOUNCE":                      SetupId.DEAD_CAT_BOUNCE,
    "BLACK SWAN REVERSAL":                  SetupId.BLACK_SWAN_REVERSAL,
    "BLACK SWAN REVERSAL — LOAD THE BOAT":  SetupId.BLACK_SWAN_REVERSAL,
    "BLACK SWAN PANIC BUY":                 SetupId.BLACK_SWAN_REVERSAL,
    "DAILY 9 EMA PULLBACK LONG":            SetupId.DAILY_9EMA_PULLBACK_LONG,
    "DAILY 9EMA PULLBACK LONG":             SetupId.DAILY_9EMA_PULLBACK_LONG,
    "DAY-1 CATALYST GAP LONG":              SetupId.DAY1_CATALYST_GAP_LONG,
    "SETUP 11: DAY-1 CATALYST GAP LONG":    SetupId.DAY1_CATALYST_GAP_LONG,
    "CATALYST RE-RATING":                   SetupId.DAY1_CATALYST_GAP_LONG,
    "SETUP 11: CATALYST RE-RATING WATCH — DO NOT FADE": SetupId.DAY1_CATALYST_GAP_LONG,
}


def _load_regime() -> MarketRegime:
    p = Path(os.getenv("DATA_DIR", ".")) / "regime_today.json"
    if not p.exists():
        return MarketRegime.NEUTRAL
    try:
        return MarketRegime(json.loads(p.read_text(encoding="utf-8")).get("regime", "neutral"))
    except (json.JSONDecodeError, OSError, ValueError):
        return MarketRegime.NEUTRAL


def _parse_setup_id(setup: str) -> Optional[SetupId]:
    if not setup:
        return None
    u = setup.strip().upper()
    sid = SETUP_NAME_TO_ID.get(u)
    if sid is not None:
        return sid
    for key, ksid in SETUP_NAME_TO_ID.items():
        if key in u:
            return ksid
    for keys, kid in (
        (("PRIOR DAY RUNNER",), SetupId.PRIOR_DAY_RUNNER_FADE),
        (("RUNNER FADE",),      SetupId.PRIOR_DAY_RUNNER_FADE),
        (("EARNINGS MISS",),    SetupId.EARNINGS_MISS_SHORT),
        (("EXHAUSTION GAP",),   SetupId.EXHAUSTION_GAP_SHORT),
        (("ORH", "VWAP"),       SetupId.ORH_VWAP_9EMA_LONG),
        (("ORL", "VWAP"),       SetupId.ORL_VWAP_9EMA),
        (("DAILY", "9", "PULLBACK", "LONG"), SetupId.DAILY_9EMA_PULLBACK_LONG),
        (("VIX SPIKE",),        SetupId.VIX_SPIKE_MEAN_REVERSION),
        (("VIX CRASH",),        SetupId.VIX_CRASH_REVERSAL),
        (("CRASH REVERSAL",),   SetupId.VIX_CRASH_REVERSAL),
        (("BLACK SWAN",),       SetupId.BLACK_SWAN_REVERSAL),
        (("SETUP 11",),         SetupId.DAY1_CATALYST_GAP_LONG),
        (("CATALYST RE-RATING",), SetupId.DAY1_CATALYST_GAP_LONG),
        (("DAY-1 CATALYST",),   SetupId.DAY1_CATALYST_GAP_LONG),
        (("DEAD CAT",),         SetupId.DEAD_CAT_BOUNCE),
    ):
        if all(k in u for k in keys):
            return kid
    if "GAP" in u and ("REVERSAL" in u or "BEAR" in u):
        return SetupId.NEWS_GAP_UP_BEAR_MARKET
    if "BEAT" in u and "FADE" in u:
        return SetupId.EARNINGS_BEAT_FADE_ATH
    return None


def _dir(a: Any) -> Direction:
    d = str(getattr(a, "direction", "SHORT")).upper()
    return Direction.LONG if d.startswith("LONG") else Direction.SHORT


def _rvol(a: Any, ub: Any) -> float:
    v = getattr(a, "relative_vol", None) or getattr(a, "volume_ratio", None)
    if v is not None and float(v) > 0:
        return float(v)
    t = getattr(a, "ticker", "") or ""
    if ub and t:
        row = ub.get_ticker_data(t)
        if row and row.relative_volume > 0:
            return float(row.relative_volume)
    return 1.0


def _price(a: Any) -> float:
    for n in ("pm_price", "current_price", "close_price"):
        v = getattr(a, n, None)
        if v is not None and float(v) > 0:
            return float(v)
    return 0.0


def _as_float(a: Any, name: str) -> Optional[float]:
    v = getattr(a, name, None)
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _is_short_direction(value: Any) -> bool:
    if value == Direction.SHORT:
        return True
    if isinstance(value, (int, float)):
        return value < 0
    return str(value).strip().lower() in {"short", "red", "bear", "bearish", "-1"}


def _is_long_direction(value: Any) -> bool:
    if value == Direction.LONG:
        return True
    if isinstance(value, (int, float)):
        return value > 0
    return str(value).strip().lower() in {"long", "green", "bull", "bullish", "1"}


def _stock_short_gate(a: Any, reg: MarketRegime) -> tuple[bool, str]:
    """
    Setup 8 confluence gate.

    Regular equities: no shorts in STRONG_BULL; in BULL require the stock's
    own daily trend and 5-day relative strength to confirm weakness.
    Inverse ETFs invert the hard regime block because shorting them is a
    bullish-underlying expression.
    """
    ticker = str(getattr(a, "ticker", "") or "").upper()
    inverse = ticker in INVERSE_ETF_SET

    if inverse:
        if reg in {MarketRegime.STRONG_BEAR, MarketRegime.PANIC}:
            return False, f"inverse ETF regime={reg.value} - counter-trend short blocked"
        if reg in {MarketRegime.STRONG_BULL, MarketRegime.BULL, MarketRegime.NEUTRAL}:
            return True, "inverse ETF gate passed"
    else:
        if reg == MarketRegime.STRONG_BULL:
            return False, "regime=STRONG_BULL - counter-trend short blocked"
        if reg != MarketRegime.BULL:
            return True, "gate passed"

    price = _price(a)
    ema_9_daily = _as_float(a, "ema_9_daily")
    pct_change_5d = _as_float(a, "pct_change_5d")
    spy_pct_change_5d = _as_float(a, "spy_pct_change_5d")
    daily_supertrend = getattr(a, "daily_supertrend", None)

    missing = [
        name
        for name, value in (
            ("price", price if price > 0 else None),
            ("ema_9_daily", ema_9_daily),
            ("daily_supertrend", daily_supertrend),
            ("pct_change_5d", pct_change_5d),
            ("spy_pct_change_5d", spy_pct_change_5d),
        )
        if value is None
    ]
    if missing:
        return False, f"regime={reg.value} - missing stock gate fields: {', '.join(missing)}"

    daily_bearish = price < ema_9_daily and _is_short_direction(daily_supertrend)
    rs_weak = (pct_change_5d - spy_pct_change_5d) < -0.02

    if not (daily_bearish and rs_weak):
        return False, (
            f"regime={reg.value} - stock not confirming "
            f"(daily_bearish={daily_bearish}, rs_weak={rs_weak})"
        )
    return True, "gate passed"


def _stock_long_gate(a: Any, reg: MarketRegime) -> tuple[bool, str]:
    """
    Setup 11 confluence gate.

    Regular equities: no longs in STRONG_BEAR/PANIC; in BEAR require the
    stock's own daily trend and 5-day relative strength to confirm strength.
    Inverse ETFs invert the hard regime block because buying them is a
    bearish-underlying expression.
    """
    ticker = str(getattr(a, "ticker", "") or "").upper()
    inverse = ticker in INVERSE_ETF_SET

    if inverse:
        if reg in {MarketRegime.STRONG_BULL, MarketRegime.BULL}:
            return False, f"inverse ETF regime={reg.value} - counter-trend long blocked"
        return True, "inverse ETF gate passed"

    if reg in {MarketRegime.STRONG_BEAR, MarketRegime.PANIC}:
        return False, f"regime={reg.value} - counter-trend long blocked"
    if reg != MarketRegime.BEAR:
        return True, "gate passed"

    price = _price(a)
    ema_9_daily = _as_float(a, "ema_9_daily")
    pct_change_5d = _as_float(a, "pct_change_5d")
    spy_pct_change_5d = _as_float(a, "spy_pct_change_5d")
    daily_supertrend = getattr(a, "daily_supertrend", None)

    missing = [
        name
        for name, value in (
            ("price", price if price > 0 else None),
            ("ema_9_daily", ema_9_daily),
            ("daily_supertrend", daily_supertrend),
            ("pct_change_5d", pct_change_5d),
            ("spy_pct_change_5d", spy_pct_change_5d),
        )
        if value is None
    ]
    if missing:
        return False, f"regime={reg.value} - missing stock gate fields: {', '.join(missing)}"

    daily_bullish = price > ema_9_daily and _is_long_direction(daily_supertrend)
    rs_strong = (pct_change_5d - spy_pct_change_5d) > 0.02

    if not (daily_bullish and rs_strong):
        return False, (
            f"regime={reg.value} - stock not confirming "
            f"(daily_bullish={daily_bullish}, rs_strong={rs_strong})"
        )
    return True, "gate passed"


def _blocked_shadow_row(a: Any, sid: SetupId, reg: MarketRegime, now: datetime, reason: str) -> dict:
    return {
        "ts": now.isoformat(),
        "ticker": str(getattr(a, "ticker", "") or "").upper(),
        "outcome": "blocked",
        "note": reason,
        "block_reason": reason,
        "setup": str(getattr(a, "setup", "")),
        "primary_setup": str(getattr(a, "setup", "")),
        "setup_id": sid.name,
        "price": _price(a),
        "entry": getattr(a, "entry", None) or getattr(a, "entry_price", None),
        "stop": getattr(a, "stop_price", None),
        "target": getattr(a, "target_1r", None),
        "regime": reg.value,
    }


def _reg_adj(sid: SetupId, reg: MarketRegime) -> float:
    w = _RB.get(sid)
    if w is None:
        return 0.10 if sid == SetupId.PRIOR_DAY_RUNNER_FADE and reg in _BEARS else 0.0
    return 0.10 if reg in w else -0.10


def _score(sid: SetupId, reg: MarketRegime, rv: float, tb: bool, ta10: bool, multi: bool) -> float:
    x = 0.60 + (0.10 if rv > 3 else 0) + (0.10 if rv > 5 else 0) + (0.10 if tb or ta10 else 0) + _reg_adj(sid, reg) + (0.05 if multi else 0)
    return max(0.0, min(1.0, x))


def _sr(sid: SetupId, name: str, t: str, dr: Direction, sc: float, src: Any) -> SetupResult:
    p = max(1, min(100, int(round(sc * 100))))
    ex = getattr(src, "exit_plan", "") or ""
    return SetupResult(
        setup_id=sid, setup_name=name, direction=dr, ticker=t,
        base_conditions_met=True, time_window_valid=True, confluence_points=p, max_points=100,
        regime_penalty=0, reasons_fired=[getattr(src, "setup", name) or name], reasons_failed=[],
        entry_hint=str(getattr(src, "entry", "") or ""), exit_hint=str(ex),
    )


@dataclass
class ConsolidatedAlert:
    """Thin wrapper around a survivor scanner alert. Unknown attribute reads fall
    through to ``source`` so existing ``alerts.py`` formatting (``pm_high``,
    ``yesterday_high``, etc.) keeps working unchanged."""
    ticker: str
    setup: str
    direction: str
    grade: str
    score: float
    regime: str
    is_upgrade: bool
    previous_grade: Optional[str]
    supporting_setups: list[str]
    source: Any

    def __getattr__(self, name: str) -> Any:
        src = self.__dict__.get("source")
        if src is None:
            raise AttributeError(name)
        return getattr(src, name)


@dataclass
class ConsolidateBatchResult:
    delivery_order: list[Any]
    shadow_rows: list[dict]
    watch_order: list[Any] = field(default_factory=list)


class AlertConsolidator:
    def __init__(self, universe_builder: Any = None):
        self.universe_builder = universe_builder
        self._pipeline = AlertPipeline(PipelineConfig())
        self._directional_session_date: Optional[datetime.date] = None
        self._directional_state: dict[str, tuple[Direction, MarketRegime]] = {}
        self._shadow_only_ids: frozenset[SetupId] = _load_shadow_only_setup_ids()

    def _tiers(self) -> tuple[set[str], set[str]]:
        ta, tb = set(), set()
        ub = self.universe_builder
        if not ub:
            return ta, tb
        try:
            for x in ub.get_tier_b_candidates():
                tb.add(x.upper())
        except Exception:
            pass
        try:
            for u in getattr(ub, "_universe", [])[:10]:
                ta.add(u.ticker.upper())
        except Exception:
            pass
        return ta, tb

    def process_batch(self, alerts: list[Any], now: datetime) -> ConsolidateBatchResult:
        reg = _load_regime()
        if self._directional_session_date != now.date():
            self._directional_session_date = now.date()
            self._directional_state.clear()
        tier_a, tier_b = self._tiers()
        thru: list[Any] = []
        blocked_rows: list[dict] = []
        by: dict[str, list[tuple[Any, SetupId, float]]] = {}
        for a in alerts:
            sid = _parse_setup_id(getattr(a, "setup", ""))
            if sid is None:
                thru.append(a)
                continue
            if sid == SetupId.ORL_VWAP_9EMA:
                allow, reason = _stock_short_gate(a, reg)
                if not allow:
                    t = str(getattr(a, "ticker", "") or "").upper()
                    logger.info(f"BLOCKED {t} Setup 8 - {reason}")
                    blocked_rows.append(_blocked_shadow_row(a, sid, reg, now, reason))
                    continue
            if sid == SetupId.ORH_VWAP_9EMA_LONG:
                allow, reason = _stock_long_gate(a, reg)
                if not allow:
                    t = str(getattr(a, "ticker", "") or "").upper()
                    logger.info(f"BLOCKED {t} Setup 11 - {reason}")
                    blocked_rows.append(_blocked_shadow_row(a, sid, reg, now, reason))
                    continue
            t = str(getattr(a, "ticker", "") or "").upper()
            dr = _dir(a)
            directional_state = self._directional_state.get(t)
            if directional_state and directional_state[0] != dr and directional_state[1] == reg:
                reason = (
                    f"directional cooldown - already alerted {directional_state[0].value} "
                    f"today in regime={reg.value}"
                )
                logger.info(f"BLOCKED {t} {sid.name} - {reason}")
                blocked_rows.append(_blocked_shadow_row(a, sid, reg, now, reason))
                continue
            by.setdefault(t, []).append((a, sid, _rvol(a, self.universe_builder)))

        cands: dict[str, Alert] = {}
        prim: dict[str, Any] = {}
        prim_sid: dict[str, SetupId] = {}
        support: dict[str, list[str]] = {}
        for t, lst in by.items():
            multi = len(lst) > 1
            scored = [(a, sid, rv, _score(sid, reg, rv, t in tier_b, t in tier_a, multi)) for a, sid, rv in lst]
            scored.sort(key=lambda z: -z[3])
            pa, psid, prv, psc = scored[0]
            sup_srs = [_sr(sid, str(getattr(a, "setup", "")), t, _dir(a), sc, a) for a, sid, rv, sc in scored[1:]]
            ps = _sr(psid, str(getattr(pa, "setup", "")), t, _dir(pa), psc, pa)
            cands[t] = Alert(
                alert_id=str(uuid.uuid4())[:8], ticker=t, timestamp=now, primary_setup=ps,
                supporting_setups=sup_srs, price=_price(pa), rvol=prv, atr_daily=float(getattr(pa, "daily_atr", 0) or 0),
            )
            prim[t] = pa
            prim_sid[t] = psid
            support[t] = [str(getattr(a, "setup", "")) for a, _, _, _ in scored[1:]]

        # Partition candidates into shadow-only (watch channel only) vs live.
        # Shadow-only skips cooldown/cap entirely — by definition they don't
        # compete for user attention.
        shadow_tickers: set[str] = {
            t for t, sid in prim_sid.items() if sid in self._shadow_only_ids
        }
        live_cands = [ca for ca in cands.values() if ca.ticker not in shadow_tickers]
        shadow_cands = [ca for ca in cands.values() if ca.ticker in shadow_tickers]

        pip = self._pipeline
        pip._maybe_auto_reset(now)
        pip._prune_history(now)

        after: list[Alert] = []
        cooldown_tickers: set[str] = set()
        for ca in live_cands:
            ok, up, prev = pip._check_cooldown_and_upgrade(ca, now)
            if ok:
                ca.is_upgrade, ca.previous_grade = up, prev
                after.append(ca)
            else:
                cooldown_tickers.add(ca.ticker)
        after.sort(key=lambda x: (-x.score, -x.rvol if pip.config.use_rvol_tiebreak else 0, x.ticker))
        fin = pip._apply_hourly_cap(after, now)
        ft = {x.ticker for x in fin}
        capped_tickers = {x.ticker for x in after if x.ticker not in ft}
        for x in fin:
            pip._record_alert(x, now)
            self._directional_state[x.ticker] = (x.primary_setup.direction, reg)

        shadow_emitted_tickers = {ca.ticker for ca in shadow_cands}

        sh: list[dict] = blocked_rows[:]
        for ca in cands.values():
            t = ca.ticker
            if t in shadow_emitted_tickers:
                outcome = "shadow_only"
                note = f"setup {prim_sid[t].name} routed to watch channel"
            elif t in ft:
                outcome, note = "emitted", "upgrade" if ca.is_upgrade else ""
            elif t in cooldown_tickers:
                outcome, note = "cooldown", f"within {pip.config.per_ticker_cooldown_minutes}m cooldown"
            elif t in capped_tickers:
                outcome, note = "capped", f"hourly cap {pip.config.max_alerts_per_hour} reached"
            else:
                outcome, note = "suppressed", ""
            sh.append({
                "ts": now.isoformat(),
                "ticker": t,
                "outcome": outcome,
                "note": note,
                "grade": ca.grade,
                "score": round(ca.score, 3),
                "primary_setup": ca.primary_setup.setup_name,
                "supporting": support.get(t, []),
                "is_upgrade": ca.is_upgrade,
                "previous_grade": ca.previous_grade,
                "regime": reg.value,
            })
        sh += [{"ts": now.isoformat(), "ticker": getattr(a, "ticker", ""), "outcome": "passthrough",
                "note": "unknown setup string", "setup": getattr(a, "setup", "")} for a in thru]

        def _wrap(a: Any, ca: Alert) -> ConsolidatedAlert:
            # Replace the hardcoded "HIGH — full checklist confirmed" string
            # with the real conviction grade so console/Discord/Slack/email/log
            # all show meaningful confidence. Belt-and-suspenders: catch
            # frozen dataclasses where setattr would raise.
            try:
                setattr(a, "confidence", f"{ca.grade} ({round(ca.score, 2):.2f})")
            except (AttributeError, TypeError):
                pass
            return ConsolidatedAlert(
                ticker=ca.ticker,
                setup=str(getattr(a, "setup", "")),
                direction=str(getattr(a, "direction", "SHORT")),
                grade=ca.grade,
                score=round(ca.score, 3),
                regime=reg.value,
                is_upgrade=ca.is_upgrade,
                previous_grade=ca.previous_grade,
                supporting_setups=support.get(ca.ticker, []),
                source=a,
            )

        # Grade-based routing: only A+/A make the live channel; B/C land in
        # watch. This reflects the audit's volume-overload finding — every
        # alert that's not "drop everything" should be one click away, not in
        # your face.
        live_grades = frozenset({"A+", "A"})

        out, seen = [], set()
        watch_out: list[Any] = []
        for a in alerts:
            if a in thru:
                out.append(a)
                continue
            t = str(getattr(a, "ticker", "") or "").upper()
            if id(a) != id(prim.get(t)) or id(a) in seen:
                continue
            seen.add(id(a))
            ca = cands.get(t)
            if ca is None:
                continue
            if t in shadow_emitted_tickers:
                watch_out.append(_wrap(a, ca))
            elif t in ft:
                wrapped = _wrap(a, ca)
                if ca.grade in live_grades:
                    out.append(wrapped)
                else:
                    watch_out.append(wrapped)
        return ConsolidateBatchResult(
            delivery_order=out, shadow_rows=sh, watch_order=watch_out
        )

    def append_shadow(self, rows: list[dict]) -> None:
        if not rows:
            return
        d = Path(os.getenv("DATA_DIR", "."))
        d.mkdir(parents=True, exist_ok=True)
        with (d / "consolidator_shadow.jsonl").open("a", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, default=str) + "\n")
