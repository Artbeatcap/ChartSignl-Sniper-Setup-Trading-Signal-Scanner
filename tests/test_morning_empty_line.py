"""Tests for the empty morning check Slack line."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

import main
import tests.conftest as test_conftest
from config import ScannerConfig
from market_clock import ET, set_as_of
from scanner_earnings_beat_fade import EarningsBeatFadeScanner
from scanner_earnings_miss import EarningsMissScanner
from scanner_exhaustion_gap import ExhaustionGapScanner
from scanner_runner_fade import RunnerFadeScanner


def _make_config(monkeypatch, slack_url: str = "https://hooks.slack.test/services/T/B/X") -> ScannerConfig:
    monkeypatch.setenv("MASSIVE_API_KEY", "test-key")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", slack_url)
    return ScannerConfig()


def _stub_morning_deps(monkeypatch, *, runner_alerts=None):
    class FakePolygonClient:
        def __init__(self, *args, **kwargs):
            pass

    class FakeUniverseBuilder:
        def __init__(self, *args, **kwargs):
            pass

        def build_universe(self, force=False):
            return []

        def get_tier2_candidates(self, refresh=False):
            return []

    class FakeAlertManager:
        def __init__(self, *args, **kwargs):
            self.batches = []

        def send_alerts_batch(self, alerts):
            self.batches.append(alerts)

    def _make_scanner(checked: int, stale: int, alerts: list):
        class FakeScanner:
            def __init__(self, config):
                self.checked_count = 0
                self.stale_count = 0

            def run_morning_check(self):
                self.checked_count = checked
                self.stale_count = stale
                return list(alerts)

        return FakeScanner

    monkeypatch.setattr(main, "PolygonClient", FakePolygonClient)
    monkeypatch.setattr(main, "UniverseBuilder", FakeUniverseBuilder)
    monkeypatch.setattr(main, "AlertManager", FakeAlertManager)
    monkeypatch.setattr(main, "RunnerFadeScanner", _make_scanner(2, 0, runner_alerts or []))
    monkeypatch.setattr(main, "EarningsMissScanner", _make_scanner(0, 0, []))
    monkeypatch.setattr(main, "ExhaustionGapScanner", _make_scanner(3, 1, []))
    monkeypatch.setattr(main, "EarningsBeatFadeScanner", _make_scanner(1, 0, []))


def test_format_empty_morning_line_nonzero_no_stale():
    run_at = datetime(2026, 12, 14, 8, 0, tzinfo=ET)
    counts = {
        "Runner Fade": 2,
        "Earnings Miss": 0,
        "Exhaustion Gap": 3,
        "Abnormal Gap Fade": 1,
    }
    got = main.format_empty_morning_line(run_at, counts, stale=0)
    assert got == (
        "8:00 AM ET Morning Check: no setups triggered. "
        "Checked 6 tickers (Runner Fade 2, Earnings Miss 0, Exhaustion Gap 3, Abnormal Gap Fade 1)."
    )


def test_format_empty_morning_line_0845_with_stale():
    run_at = datetime(2026, 12, 14, 8, 45, tzinfo=ET)
    counts = {
        "Runner Fade": 2,
        "Earnings Miss": 0,
        "Exhaustion Gap": 3,
        "Abnormal Gap Fade": 1,
    }
    got = main.format_empty_morning_line(run_at, counts, stale=2)
    assert got.startswith("8:45 AM ET")
    assert got.endswith("Skipped 2 stale rows.")


def test_format_empty_morning_line_singular_ticker():
    run_at = datetime(2026, 12, 14, 8, 0, tzinfo=ET)
    counts = {
        "Runner Fade": 1,
        "Earnings Miss": 0,
        "Exhaustion Gap": 0,
        "Abnormal Gap Fade": 0,
    }
    got = main.format_empty_morning_line(run_at, counts, stale=0)
    assert "Checked 1 ticker (" in got


def test_format_empty_morning_line_all_zero_no_stale():
    run_at = datetime(2026, 12, 14, 8, 0, tzinfo=ET)
    counts = {
        "Runner Fade": 0,
        "Earnings Miss": 0,
        "Exhaustion Gap": 0,
        "Abnormal Gap Fade": 0,
    }
    got = main.format_empty_morning_line(run_at, counts, stale=0)
    assert got == (
        "8:00 AM ET Morning Check: nothing to check. "
        "All four watchlists were empty, so the 4:35 PM nightly scan may not have saved one."
    )


def test_format_empty_morning_line_all_zero_with_stale():
    run_at = datetime(2026, 12, 14, 8, 0, tzinfo=ET)
    counts = {
        "Runner Fade": 0,
        "Earnings Miss": 0,
        "Exhaustion Gap": 0,
        "Abnormal Gap Fade": 0,
    }
    got = main.format_empty_morning_line(run_at, counts, stale=3)
    assert got.startswith("8:00 AM ET Morning Check: nothing to check.")
    assert got.endswith("Skipped 3 stale rows.")
    assert "4:35 PM" not in got


def test_format_empty_morning_line_converts_utc_to_et():
    run_at_utc = datetime(2026, 12, 14, 13, 0, tzinfo=timezone.utc)
    counts = {
        "Runner Fade": 0,
        "Earnings Miss": 0,
        "Exhaustion Gap": 0,
        "Abnormal Gap Fade": 0,
    }
    got = main.format_empty_morning_line(run_at_utc, counts, stale=0)
    assert got.startswith("8:00 AM ET")


def test_run_morning_posts_one_line_when_empty(monkeypatch):
    cfg = _make_config(monkeypatch)
    _stub_morning_deps(monkeypatch)
    posted = []
    monkeypatch.setattr(
        main,
        "post_webhook",
        lambda url, payload, label: posted.append((url, payload, label)) or True,
    )
    set_as_of(datetime(2026, 12, 14, 8, 0, tzinfo=ET))
    try:
        alerts = main.run_morning(cfg)
    finally:
        set_as_of(None)

    assert alerts == []
    assert len(posted) == 1
    url, payload, label = posted[0]
    assert url == cfg.alerts.slack_webhook_url
    assert label == "slack"
    assert payload["text"].startswith("8:00 AM ET")
    assert "Morning Check" in payload["text"]


def test_run_morning_posts_nothing_extra_when_alerts_fire(monkeypatch):
    cfg = _make_config(monkeypatch)
    fake_alert = SimpleNamespace(ticker="AAPL")
    _stub_morning_deps(monkeypatch, runner_alerts=[fake_alert])
    posted = []
    monkeypatch.setattr(
        main,
        "post_webhook",
        lambda url, payload, label: posted.append((url, payload, label)) or True,
    )
    set_as_of(datetime(2026, 12, 14, 8, 0, tzinfo=ET))
    try:
        alerts = main.run_morning(cfg)
    finally:
        set_as_of(None)

    assert len(alerts) == 1
    assert posted == []


def test_run_morning_warns_when_slack_webhook_unset(monkeypatch, caplog):
    cfg = _make_config(monkeypatch, slack_url="")
    _stub_morning_deps(monkeypatch)
    posted = []
    monkeypatch.setattr(
        main,
        "post_webhook",
        lambda url, payload, label: posted.append((url, payload, label)) or True,
    )
    set_as_of(datetime(2026, 12, 14, 8, 0, tzinfo=ET))
    try:
        with caplog.at_level(logging.WARNING):
            alerts = main.run_morning(cfg)
    finally:
        set_as_of(None)

    assert alerts == []
    assert posted == []
    assert any(
        "empty-run line not posted: SLACK_WEBHOOK_URL is not set" in rec.getMessage()
        for rec in caplog.records
    )


def test_run_morning_dry_run_prints_payload_without_network(monkeypatch, capsys):
    cfg = _make_config(monkeypatch, slack_url="https://hooks.slack.test/services/FAKE")
    _stub_morning_deps(monkeypatch)
    monkeypatch.setenv("SNIPER_DRY_RUN", "1")
    before = len(test_conftest.TOUCHED)

    set_as_of(datetime(2026, 12, 14, 8, 45, tzinfo=ET))
    try:
        main.run_morning(cfg)
    finally:
        set_as_of(None)

    out = capsys.readouterr().out
    json_lines = [line for line in out.splitlines() if line.startswith("{")]
    assert len(json_lines) == 1
    record = json.loads(json_lines[0])
    assert record["channel"] == "slack"
    assert record["payload"]["text"].startswith("8:45 AM ET Morning Check:")
    assert len(test_conftest.TOUCHED) == before


@pytest.mark.parametrize(
    "scanner_cls",
    [
        RunnerFadeScanner,
        EarningsMissScanner,
        ExhaustionGapScanner,
        EarningsBeatFadeScanner,
    ],
)
def test_scanners_empty_watchlist_sets_zero_counts(monkeypatch, tmp_path, scanner_cls):
    cfg = _make_config(monkeypatch)
    cfg.watchlist_file = str(tmp_path / "watchlist.json")
    cfg.earnings_watchlist_file = str(tmp_path / "watchlist_earnings.json")
    cfg.exhaustion_watchlist_file = str(tmp_path / "watchlist_exhaustion_gap.json")
    cfg.earnings_beat_watchlist_file = str(tmp_path / "watchlist_earnings_beat.json")

    scanner = scanner_cls(cfg)
    alerts = scanner.run_morning_check()

    assert alerts == []
    assert scanner.checked_count == 0
    assert scanner.stale_count == 0
