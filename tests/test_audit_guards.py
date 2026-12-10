"""Tests for the post-audit alert guards.

Covers:
- range_floors min/max R:R clamps
- Setup 8 LONG / SHORT geometry guard (entry vs ORH/ORL)
- Setup 8 SHORT $100 price-tier filter
- Setup 12 R:R clamp via range_floors (QCOM-style mega-stop repro)
- AlertConsolidator wires real grade into `source.confidence`
- AlertConsolidator routes shadow-only setups to `watch_order` not
  `delivery_order`, and `_log_alert` stamps `stream` correctly
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np
import pytest

from config import AlertConfig, RangeConfig
from range_floors import compute_levels


# ─── range_floors R:R clamps ──────────────────────────────────────────


def test_min_rr_ratio_default_is_10():
    cfg = RangeConfig()
    assert cfg.min_rr_ratio == pytest.approx(1.0)
    assert cfg.max_rr_ratio == pytest.approx(5.0)


def test_compute_levels_blocks_below_min_rr():
    """Structurally broken alert: target much closer than stop (raw R:R 0.17).
    Uses SPY (index ETF) so the floor is a flat 0.5% of price — that lets us
    construct a R:R the floors can't rescue to 1.0+.
    """
    cfg = RangeConfig(atr_stop_fraction=0.0, atr_target_fraction=0.0)
    lv = compute_levels(
        entry_price=100.0,
        structural_stop_price=103.0,    # risk 3.0 (well above 0.5% floor of 0.50)
        structural_target_price=99.999, # reward ~0 → widened to 0.50 index floor
        price=100.0,
        daily_atr=2.0,
        ticker="SPY",
        direction="short",
        config=cfg,
    )
    # 0.50 / 3.0 = 0.167 — well below the 1.0 default floor.
    assert lv["risk_reward"] < cfg.min_rr_ratio
    assert lv["skip"] is True
    assert "below minimum" in lv["skip_reason"]


def test_compute_levels_blocks_above_max_rr():
    # Long setup with target very far from entry → R:R > 5.
    # Bypass the smart target floor by giving a tiny ATR.
    cfg = RangeConfig(atr_stop_fraction=0.5, atr_target_fraction=0.5)
    lv = compute_levels(
        entry_price=100.0,
        structural_stop_price=99.0,
        structural_target_price=110.0,  # +10R if stop is 1
        price=100.0,
        daily_atr=2.0,
        ticker="TEST",
        direction="long",
        config=cfg,
    )
    assert lv["risk_reward"] > cfg.max_rr_ratio
    assert lv["skip"] is True
    assert "above maximum" in lv["skip_reason"]


def test_compute_levels_passes_at_rr_2():
    # Use numbers large enough to bypass the price-tier and ATR floors at $100
    # (tier floor for stop = $1.50, target = $2.00 at the 100-tier).
    cfg = RangeConfig(atr_stop_fraction=0.0, atr_target_fraction=0.0)
    lv = compute_levels(
        entry_price=100.0,
        structural_stop_price=97.0,    # risk 3.0 (above tier floor)
        structural_target_price=106.0, # reward 6.0 → R:R 2.0
        price=100.0,
        daily_atr=2.0,
        ticker="TEST",
        direction="long",
        config=cfg,
    )
    assert lv["skip"] is False, f"expected pass at R:R 2.0 but skipped: {lv.get('skip_reason')}"
    assert lv["risk_reward"] >= cfg.min_rr_ratio


# ─── Setup 12 routed through range_floors (QCOM repro) ───────────────


def test_setup12_qcom_repro_either_clamps_or_skips():
    """The audit's QCOM-style alert had entry 238.16 / today_low 214.17 →
    raw R:R 0.41. With the new wiring through compute_levels, the structural
    stop must be either clamped (giving R:R >= 1.5) or the alert skipped."""
    from scanner_daily_9ema_pullback import Daily9EmaPullbackScanner

    # Force the conditions inline rather than mock all of polygon
    daily_atr = 15.0
    today_low = 214.17
    today_close = 238.16
    raw_stop = today_low - 0.02
    raw_target = 247.90  # the audit's QCOM target

    cfg = RangeConfig()
    cfg.max_stop_atr_multiple = Daily9EmaPullbackScanner.DAILY_STOP_ATR_MULTIPLE
    lv = compute_levels(
        entry_price=today_close,
        structural_stop_price=raw_stop,
        structural_target_price=raw_target,
        price=today_close,
        daily_atr=daily_atr,
        ticker="QCOM",
        direction="long",
        config=cfg,
    )

    # The raw R:R was 0.41; after clamping the structural stop to ~2.5*ATR
    # we expect a much smaller risk and a much higher R:R, OR a skip.
    if not lv["skip"]:
        assert lv["risk_reward"] >= cfg.min_rr_ratio
        # And the stop should have been clamped (not the original $24 risk)
        assert lv["stop_distance"] < 24.0


# ─── Geometry guard — Setup 8 LONG ───────────────────────────────────


def test_setup8_long_geometry_guard_suppresses_below_orh():
    """An ORH-broken trend that pulls back below ORH should NOT alert."""
    from scanner_orh_vwap_9ema_long import OrhVwapLongScanner, Stage

    scanner = OrhVwapLongScanner(opening_range_bars=3, ema_period=3, slope_lookback=2)
    ticker = "TST"

    # Bars: establish OR (10..12), break above (13), trend confirms,
    # then pull back to 11.5 (below ORH=12)
    bars = [
        (10.0, 10.5, 9.5, 10.0, 1000.0),
        (10.0, 11.0, 9.8, 10.8, 1000.0),
        (10.8, 12.0, 10.5, 12.0, 1000.0),   # OR set: ORH=12
        (12.0, 13.0, 11.9, 13.0, 2000.0),   # ORH break, close 13
        (13.0, 13.5, 12.5, 13.2, 2000.0),   # ema climbs
        (13.2, 13.6, 12.8, 13.5, 1500.0),
        (13.5, 13.7, 11.5, 11.6, 2500.0),   # deep pullback: low touches old VWAP/EMA area
    ]
    alerts = []
    for o, h, l, c, v in bars:
        a = scanner.process_bar(ticker, o, h, l, c, v)
        if a is not None:
            alerts.append(a)

    # We do NOT want an ENTRY_SIGNAL (stage 4) with close 11.6 (below ORH 12.0).
    entry_alerts = [a for a in alerts if a.stage_number == 4]
    if entry_alerts:
        # If somehow we did fire an entry, it must be at/above ORH
        for a in entry_alerts:
            assert a.entry_price is not None
            assert a.entry_price >= a.orh - 0.001


# ─── Geometry guard — Setup 8 SHORT ──────────────────────────────────


def test_setup8_short_geometry_guard_suppresses_above_orl():
    from scanner_orl_vwap import OrlVwapScanner

    scanner = OrlVwapScanner(opening_range_bars=3, ema_period=3, slope_lookback=2)
    ticker = "TST"

    # Setup: build OR with ORL ~10, break below, then "deep bounce" above ORL.
    bars = [
        (12.0, 12.5, 11.5, 12.0, 1000.0),
        (12.0, 12.2, 10.5, 11.0, 1000.0),
        (11.0, 11.5, 10.0, 10.0, 1000.0),   # OR set: ORL=10
        (10.0, 10.2,  9.0,  9.1, 2000.0),   # ORL break
        (9.1,  9.3,  8.8,  8.9, 2000.0),    # trend confirm
        (8.9,  9.4,  8.7,  9.2, 1500.0),
        (9.2, 10.8,  9.1, 10.7, 2500.0),    # deep bounce: high touches old levels, close 10.7 > ORL 10
    ]
    alerts = []
    for o, h, l, c, v in bars:
        a = scanner.process_bar(ticker, o, h, l, c, v)
        if a is not None:
            alerts.append(a)

    entry_alerts = [a for a in alerts if a.stage_number == 4]
    if entry_alerts:
        for a in entry_alerts:
            assert a.entry_price is not None
            assert a.entry_price <= a.orl + 0.001


# ─── $100 price-tier short filter ────────────────────────────────────


def test_short_price_tier_filter_suppresses_expensive_shorts():
    """A Setup 8 SHORT trigger at entry >= $100 should be suppressed."""
    from scanner_orl_vwap import OrlVwapScanner

    scanner = OrlVwapScanner(opening_range_bars=3, ema_period=3, slope_lookback=2)
    ticker = "EXPENSIVE"

    # ORL well above 100; entry will land >100 but <= orl (geometry-ok)
    bars = [
        (200.0, 201.0, 199.0, 200.0, 1000.0),
        (200.0, 200.5, 198.0, 199.0, 1000.0),
        (199.0, 199.5, 197.0, 197.0, 1000.0),   # OR: ORL=197
        (197.0, 197.5, 195.0, 195.5, 2000.0),   # ORL break
        (195.5, 195.8, 194.5, 195.0, 2000.0),   # trend confirm
        (195.0, 196.0, 194.7, 195.5, 1500.0),
        (195.5, 196.5, 194.0, 194.5, 2500.0),   # short trigger at ~194.5 (>= 100)
    ]
    alerts = []
    for o, h, l, c, v in bars:
        a = scanner.process_bar(ticker, o, h, l, c, v)
        if a is not None:
            alerts.append(a)

    # No ENTRY_SIGNAL should fire because price >= $100 ceiling
    entry_alerts = [a for a in alerts if a.stage_number == 4]
    assert not entry_alerts, (
        f"Expected zero entry alerts on $100+ short, got {len(entry_alerts)}"
    )


def test_short_price_tier_filter_respects_env_override(monkeypatch):
    """Setting SETUP8_SHORT_MAX_PRICE=0 disables the filter."""
    monkeypatch.setenv("SETUP8_SHORT_MAX_PRICE", "0")
    from scanner_orl_vwap import _short_price_tier_ceiling
    assert _short_price_tier_ceiling() == 0.0


# ─── Confidence flag wired to real grade ─────────────────────────────


@dataclass
class _FakeAlert:
    ticker: str
    setup: str
    direction: str = "SHORT"
    entry_price: float = 50.0
    stop_price: float = 51.0
    target_1r: float = 49.0
    orl: float = 50.5
    orh: float = 0.0
    pm_price: float = 50.0
    current_price: float = 50.0
    daily_atr: float = 1.0
    entry: str = ""
    exit_plan: str = ""
    confidence: str = "HIGH - full checklist confirmed"  # hardcoded scanner default


def test_consolidator_overwrites_confidence_with_grade(tmp_path, monkeypatch):
    """A ConsolidatedAlert mutates source.confidence to f'{grade} ({score:.2f})'."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    # Disable the shadow filter so this Setup 8 SHORT is in scope for live grading
    monkeypatch.setenv("SHADOW_ONLY_SETUP_IDS", "")

    from alert_consolidator import AlertConsolidator

    consol = AlertConsolidator(universe_builder=None)
    a = _FakeAlert(ticker="ABC", setup="ORL + VWAP + 9EMA", direction="SHORT")
    res = consol.process_batch([a], datetime(2026, 5, 22, 10, 30))

    # The source should have its confidence mutated regardless of which
    # channel (live vs watch) it lands in.
    assert a.confidence != "HIGH - full checklist confirmed"
    assert a.confidence.startswith(("A+", "A ", "B", "C"))
    # Wrapping happened — either to live or watch (B-grade goes to watch).
    total_wrapped = len(res.delivery_order) + len(res.watch_order)
    assert total_wrapped == 1


# ─── Shadow routing to watch_order ───────────────────────────────────


def test_setup8_short_routes_to_watch_order_by_default(tmp_path, monkeypatch):
    """Default config: Setup 8 SHORT → watch_order, not delivery_order."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    # Explicit default (do not clear it)
    monkeypatch.delenv("SHADOW_ONLY_SETUP_IDS", raising=False)

    from alert_consolidator import AlertConsolidator

    consol = AlertConsolidator(universe_builder=None)
    a = _FakeAlert(ticker="XYZ", setup="ORL + VWAP + 9EMA", direction="SHORT")
    res = consol.process_batch([a], datetime(2026, 5, 22, 10, 30))

    assert res.delivery_order == [], "Setup 8 SHORT should not hit live channel"
    assert len(res.watch_order) == 1, "Setup 8 SHORT should land in watch_order"
    assert any(r.get("outcome") == "shadow_only" for r in res.shadow_rows)


def test_setup12_routes_to_watch_order_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SHADOW_ONLY_SETUP_IDS", raising=False)

    from alert_consolidator import AlertConsolidator

    consol = AlertConsolidator(universe_builder=None)
    # Setup 12 is a LONG; we need fields that pass the long gate too.
    a = _FakeAlert(
        ticker="LONG12",
        setup="Daily 9 EMA Pullback Long",
        direction="LONG",
        entry_price=100.0, stop_price=99.0, target_1r=103.0,
        orl=0.0, orh=0.0,
    )
    res = consol.process_batch([a], datetime(2026, 5, 22, 10, 30))

    # Setup 12 in NEUTRAL regime defaults to allowed; in BULL it needs daily
    # confluence we didn't fill. Either way, it should NEVER reach delivery.
    assert res.delivery_order == [], "Setup 12 should not hit live channel"


# ─── _log_alert stream tagging ───────────────────────────────────────


def test_log_alert_stream_field_tagged(tmp_path, monkeypatch):
    """_log_alert must write `stream` so score_alerts.py can split emitted/watch."""
    from alerts import AlertManager

    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    cfg = AlertConfig()
    mgr = AlertManager(cfg)

    a = _FakeAlert(ticker="STREAMTEST", setup="ORL + VWAP + 9EMA", direction="SHORT")
    mgr._log_alert(a, stream="watch")
    mgr._log_alert(a, stream="emitted")

    lines = Path(cfg.log_file).read_text(encoding="utf-8").strip().splitlines()
    parsed = [json.loads(line) for line in lines]
    assert any(p.get("stream") == "watch" for p in parsed)
    assert any(p.get("stream") == "emitted" for p in parsed)
    # New numeric fields are present
    sample = parsed[0]
    assert sample["entry_price"] == 50.0
    assert sample["stop_price"] == 51.0
    assert sample["target_price"] == 49.0
    assert sample["orl"] == 50.5
    assert sample["planned_rr"] is not None
