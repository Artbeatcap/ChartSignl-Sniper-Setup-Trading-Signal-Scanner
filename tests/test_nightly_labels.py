"""Nightly watchlist tables name the setup and the measure in each column.

Payloads are captured in-process. Nothing here posts to Slack, Discord, or email.
"""

from __future__ import annotations

import json
import logging
from datetime import date

import pytest

from alerts import AlertManager, render_nightly_table
from config import AlertConfig, ScannerConfig
from live_gap import rows_for_morning
from market_clock import now_et, prior_trading_day
from scanner_earnings_beat_fade import EarningsBeatFadeCandidate, EarningsBeatFadeScanner
from scanner_earnings_miss import EarningsMissCandidate
from scanner_exhaustion_gap import ExhaustionGapCandidate
from scanner_runner_fade import RunnerCandidate


def _manager() -> AlertManager:
    config = AlertConfig(
        slack_webhook_url="https://example.invalid/slack",
        discord_webhook_url="https://example.invalid/discord",
        email_from="ops@example.com",
        email_to="me@example.com",
        email_password="secret",
        log_file="alerts-test.log",
    )
    return AlertManager(config)


def _deliver(candidates, kind, capsys, caplog):
    manager = _manager()
    slack, discord, email = [], [], []
    manager._send_slack = slack.append
    manager._send_discord = discord.append
    manager._send_email = lambda subject, html: email.append({"subject": subject, "html": html})
    with caplog.at_level(logging.WARNING, logger="alerts"):
        if kind is None:
            manager.send_nightly_summary(candidates)
        else:
            manager.send_nightly_summary(candidates, kind=kind)
    console = capsys.readouterr().out
    return slack, discord, email, console


def _blob(slack, discord, email, console) -> str:
    parts = [console, json.dumps(slack), json.dumps(discord), json.dumps(email)]
    return "\n".join(parts)


def _slack_table(payload: dict) -> str:
    return payload["blocks"][1]["text"]["text"].split("```")[1].strip("\n")


def _cney_runner() -> RunnerCandidate:
    return RunnerCandidate(
        ticker="CNEY",
        close_price=2.17,
        pct_change=594.6,
        volume=1_000_000,
        relative_vol=4650.9,
        dollar_volume=2_170_000,
        yesterday_high=2.20,
        yesterday_low=0.80,
        daily_atr=0.23,
        scan_date="2026-12-10",
    )


def _cney_gap() -> ExhaustionGapCandidate:
    return ExhaustionGapCandidate(
        ticker="CNEY",
        gap_pct=161.8,
        close_price=2.17,
        open_price=0.8178,
        dollar_volume=2_170_000,
        relative_vol=4650.9,
        daily_atr=0.23,
        scan_date="2026-12-10",
    )


def test_dec10_runner_and_gap_tables_name_their_measures(capsys, caplog):
    slack_r, discord_r, email_r, console_r = _deliver([_cney_runner()], "runner_fade", capsys, caplog)
    slack_g, discord_g, email_g, console_g = _deliver([_cney_gap()], "exhaustion_gap", capsys, caplog)

    assert slack_r[0]["blocks"][0]["text"]["text"] == "Runner Fade Watchlist — 1 ticker(s)"
    assert slack_g[0]["blocks"][0]["text"]["text"] == "Exhaustion Gap Watchlist — 1 ticker(s)"

    runner_table = _slack_table(slack_r[0])
    gap_table = _slack_table(slack_g[0])
    assert runner_table.splitlines()[0].split()[1:3] == ["Day", "Chg"]
    assert "Day Chg" in runner_table.splitlines()[0]
    assert gap_table.splitlines()[0].split()[1] == "Gap"
    assert "+594.6%" in runner_table
    assert "+161.8%" in gap_table
    assert 44 <= len(runner_table.splitlines()[0]) <= 50
    assert 44 <= len(gap_table.splitlines()[0]) <= 50

    for payload, definition in (
        (slack_r[0], "Day Chg = today's close vs prior close."),
        (slack_g[0], "Gap = today's open vs prior close."),
    ):
        context = payload["blocks"][2]["elements"][0]["text"]
        assert context.startswith(definition)
        assert "Morning check at 8:00 AM ET." in context
        assert context.index(definition) < context.index("Morning check at 8:00 AM ET.")

    combined = "\n".join(
        [
            _blob(slack_r, discord_r, email_r, console_r),
            _blob(slack_g, discord_g, email_g, console_g),
        ]
    )
    assert "Change" not in combined
    assert "Runner Fade Watchlist — 1 ticker(s)" in console_r
    assert "Exhaustion Gap Watchlist — 1 ticker(s)" in console_g


def test_no_channel_uses_change_header(capsys, caplog):
    miss = EarningsMissCandidate(
        ticker="ABCD",
        company_name="Abcd Co",
        report_date="2026-12-10",
        report_time="16:05:00",
        eps_surprise_percent=-18.4,
        revenue_surprise_percent=-6.2,
        close_price=9.50,
        dollar_volume=80_000_000,
        daily_atr=0.80,
        scan_date="2026-12-10",
    )
    fade = EarningsBeatFadeCandidate(
        ticker="FADE",
        company_name="Fade Co",
        catalyst="earnings beat",
        report_date="2026-12-10",
        report_time="amc",
        eps_surprise_percent=12.0,
        revenue_surprise_percent=4.0,
        close_price=20.0,
        dollar_volume=90_000_000,
        daily_atr=1.50,
        move_atr_multiple=2.2,
        gap_pct=None,
        near_ath=False,
        is_mega_cap=False,
        scan_date="2026-12-10",
        last_close=20.0,
    )
    down = RunnerCandidate(
        ticker="DOWN",
        close_price=10.0,
        pct_change=-12.3,
        volume=100,
        relative_vol=1.5,
        dollar_volume=1_000,
        yesterday_high=11.0,
        yesterday_low=9.0,
        daily_atr=0.50,
        scan_date="2026-12-10",
    )

    batches = (
        ([_cney_runner()], "runner_fade"),
        ([_cney_gap()], "exhaustion_gap"),
        ([miss], "earnings_miss"),
        ([fade], "beat_fade"),
        ([down], "runner_fade"),
        ([], "runner_fade"),
    )
    for candidates, kind in batches:
        slack, discord, email, console = _deliver(candidates, kind, capsys, caplog)
        assert "Change" not in _blob(slack, discord, email, console)

    slack, discord, email, console = _deliver([miss], "earnings_miss", capsys, caplog)
    text = _blob(slack, discord, email, console)
    assert "Earnings Miss Watchlist — 1 ticker(s)" in text
    assert "-18.4%" in text
    assert "-6.2%" in text
    assert "0.0x" not in text
    assert "+0.0%" not in text
    assert email[0]["subject"] == "📋 Earnings Miss Watchlist — 1: ABCD"

    slack, discord, email, console = _deliver([fade], "beat_fade", capsys, caplog)
    table = _slack_table(slack[0])
    gap_cell = table.splitlines()[2].split()[1]
    assert gap_cell == "—"
    assert "Abnormal Gap Fade Watchlist — 1 ticker(s)" in slack[0]["blocks"][0]["text"]["text"]

    slack, discord, email, console = _deliver([down], "runner_fade", capsys, caplog)
    assert "-12.3%" in _slack_table(slack[0])
    assert "+-12.3%" not in _slack_table(slack[0])
    assert "-12.3%" in email[0]["html"]
    assert "+-12.3%" not in email[0]["html"]

    slack, _, email, console = _deliver([], "runner_fade", capsys, caplog)
    assert "No runners today" in slack[0]["blocks"][0]["text"]["text"]
    assert "No runners today" in email[0]["subject"]
    assert "No runners today" in console

    slack, discord, email, _console = _deliver([], "exhaustion_gap", capsys, caplog)
    assert slack == []
    assert discord == []
    assert email == []
    assert "No runners today" not in _console


def test_kind_is_inferred_or_falls_back_to_move(capsys, caplog):
    slack, _, _, _ = _deliver([_cney_runner()], None, capsys, caplog)
    assert slack[0]["blocks"][0]["text"]["text"] == "Runner Fade Watchlist — 1 ticker(s)"

    class Mystery:
        ticker = "QQQ"
        pct_change = 4.0
        close_price = 10.0
        daily_atr = 1.0

    slack, discord, email, console = _deliver([Mystery()], None, capsys, caplog)
    header = _slack_table(slack[0]).splitlines()[0]
    assert "Move" in header.split()
    assert "Change" not in _blob(slack, discord, email, console)
    assert any("generic Move table" in rec.message for rec in caplog.records)


def test_gainer_path_keeps_prior_close_and_shows_last_close(tmp_path, monkeypatch, capsys, caplog):
    monkeypatch.setenv("MASSIVE_API_KEY", "test-key")
    config = ScannerConfig()
    config.earnings_beat_watchlist_file = str(tmp_path / "beat.json")
    scanner = EarningsBeatFadeScanner(config)
    monkeypatch.setattr(scanner, "_daily_context", lambda _ticker, _ref: (1.2, 3.4, False))
    built = scanner._try_build_from_gainer(
        {
            "ticker": "XHG",
            "day": {"o": 4.0, "c": 8.43, "v": 6_000_000},
            "prevDay": {"c": 3.21},
        },
        "2026-12-09",
    )
    assert built is not None
    assert built.close_price == pytest.approx(3.21)
    assert built.last_close == pytest.approx(8.43)

    slack, discord, email, console = _deliver([built], "beat_fade", capsys, caplog)
    blob = _blob(slack, discord, email, console)
    assert "$8.43" in blob
    assert "Change" not in blob

    scanner._save_watchlist([built])
    saved = scanner._read_rows()
    assert saved[0]["close_price"] == pytest.approx(3.21)
    assert saved[0]["last_close"] == pytest.approx(8.43)
    session = date(2026, 12, 10)
    kept, stale = rows_for_morning(saved, session)
    assert kept and not stale
    assert kept[0]["last_close"] == pytest.approx(8.43)


def test_old_beat_fade_row_without_last_close_renders_close_price(tmp_path, monkeypatch, capsys, caplog):
    monkeypatch.setenv("MASSIVE_API_KEY", "test-key")
    session = date(2026, 12, 10)
    scan_date = prior_trading_day(session).isoformat()
    row = {
        "ticker": "XHG",
        "company_name": "Xchange",
        "catalyst": "news",
        "report_date": "",
        "report_time": "",
        "eps_surprise_percent": 1.0,
        "revenue_surprise_percent": 2.0,
        "close_price": 3.21,
        "dollar_volume": 60_000_000,
        "daily_atr": 0.40,
        "move_atr_multiple": 2.5,
        "gap_pct": 12.0,
        "near_ath": False,
        "is_mega_cap": False,
        "scan_date": scan_date,
        "days_on_watch": 0,
        "first_seen_date": scan_date,
    }
    assert "last_close" not in row

    config = ScannerConfig()
    config.earnings_beat_watchlist_file = str(tmp_path / "beat.json")
    scanner = EarningsBeatFadeScanner(config)
    scanner.watchlist_path.write_text(json.dumps([row]), encoding="utf-8")
    loaded = scanner._read_rows()
    assert "last_close" not in loaded[0]
    kept, stale = rows_for_morning(loaded, session)
    assert len(kept) == 1 and not stale

    candidate = EarningsBeatFadeCandidate(**kept[0])
    assert candidate.last_close is None
    assert candidate.close_price == pytest.approx(3.21)

    slack, discord, email, console = _deliver([candidate], "beat_fade", capsys, caplog)
    blob = _blob(slack, discord, email, console)
    assert "$3.21" in blob
    assert "$8.43" not in blob
    table = render_nightly_table([candidate], "beat_fade")
    assert "$3.21" in table


def test_catalyst_note_is_email_and_console_only(capsys, caplog):
    candidate = _cney_runner()
    candidate.catalyst = "Test catalyst"
    slack, _discord, email, console = _deliver([candidate], "runner_fade", capsys, caplog)
    assert "Test catalyst" in email[0]["html"]
    assert "📰 Test catalyst" in email[0]["html"]
    assert "Test catalyst" in console
    assert "📰 Test catalyst" in console
    assert "Test catalyst" not in json.dumps(slack)
    assert now_et().strftime("%Y-%m-%d") in email[0]["html"]
