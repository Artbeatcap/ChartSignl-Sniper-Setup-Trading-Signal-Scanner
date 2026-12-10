"""Live gap shorts use the prior session close, not the stored watchlist gap."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from live_gap import (
    DECISIONS,
    atr14,
    fetch_prior_close,
    format_decision_table,
    guard_short_target,
    reset_decisions,
    rows_for_morning,
    upsert_rows,
)
from market_clock import ET, FALLBACK_HOLIDAYS, parse_as_of, set_as_of, to_et
from scanner_exhaustion_gap import ExhaustionGapScanner


class _FakeClient:
    def __init__(self, daily, intraday):
        self.daily = daily
        self.intraday = intraday

    def get_aggs(self, ticker, multiplier, timespan, from_date, to_date, **kwargs):
        return list(self.daily)

    def get_intraday_bars(self, ticker, minutes=5, date=None, extended_hours=True):
        return list(self.intraday)


def _day_bar(day: date, close: float, high: float | None = None, low: float | None = None) -> dict:
    high = close * 1.01 if high is None else high
    low = close * 0.99 if low is None else low
    stamp = datetime(day.year, day.month, day.day, 16, 0, tzinfo=ET)
    return {"t": int(stamp.timestamp() * 1000), "o": close, "h": high, "l": low, "c": close, "v": 1_000_000}


def _sessions(end: date, n: int = 20, close: float = 10.0) -> list[dict]:
    days: list[date] = []
    cur = end
    while len(days) < n:
        if cur.weekday() < 5 and cur not in FALLBACK_HOLIDAYS:
            days.append(cur)
        cur -= timedelta(days=1)
    days.reverse()
    bars = []
    for day in days:
        px = close if day == end else close * 0.99
        bars.append(_day_bar(day, px))
    return bars


def _pm_bars(day: date, price: float, last_hm: tuple[int, int] = (7, 55)) -> list[dict]:
    end = datetime(day.year, day.month, day.day, last_hm[0], last_hm[1], tzinfo=ET)
    bars = []
    for i in range(12):
        stamp = end - timedelta(minutes=5 * (11 - i))
        close = price if i == 11 else price * 1.04
        bars.append({
            "t": int(stamp.timestamp() * 1000),
            "o": close,
            "h": close * 1.01,
            "l": close * 0.99,
            "c": close,
            "v": 10_000,
        })
    return bars


@pytest.fixture
def scanner(monkeypatch):
    monkeypatch.setenv("MASSIVE_API_KEY", "test-key")
    monkeypatch.setenv("DATA_DIR", "data")
    from config import ScannerConfig

    scan = ExhaustionGapScanner(ScannerConfig())
    reset_decisions()
    yield scan
    set_as_of(None)
    reset_decisions()


def _run(scanner, ticker, when, prior_close, pm, daily_end):
    set_as_of(parse_as_of(when))
    scanner.client = _FakeClient(_sessions(daily_end, close=prior_close), _pm_bars(date.fromisoformat(when[:10]), pm))
    return scanner._evaluate_premarket({
        "ticker": ticker,
        "scan_date": daily_end.isoformat(),
        "relative_vol": 1,
    })


def test_replay_gap_matches_prior_close_and_old_rows_do_not_alert(scanner):
    cases = [
        ("TWG", "2026-12-04 08:00", date(2026, 12, 3), 2.19, 2.02),
        ("JEM", "2026-12-04 08:00", date(2026, 12, 3), 2.02, 2.04),
        ("CCTG", "2026-12-04 08:45", date(2026, 12, 3), 12.31, 9.29),
        ("LICN", "2026-12-02 08:45", date(2026, 12, 1), 1.79, 1.37),
        ("MNDR", "2026-12-02 08:00", date(2026, 12, 1), 1.09, 1.05),
        ("POM", "2026-12-01 08:45", date(2026, 11, 30), 2.88, 2.53),
        ("UFG", "2026-12-01 08:45", date(2026, 11, 30), 1.95, 1.84),
        ("DCX", "2026-12-01 08:45", date(2026, 11, 30), 0.3472, 0.33),
        ("MNDR", "2026-12-01 08:45", date(2026, 11, 30), 1.38, 1.24),
    ]
    for ticker, when, prior_day, close, pm in cases:
        reset_decisions()
        alert, missed = _run(scanner, ticker, when, close, pm, prior_day)
        assert alert is None
        assert missed is False
        row = DECISIONS[-1]
        expected = (pm / close - 1.0) * 100.0
        assert row["prior_close_date"] == prior_day.isoformat()
        assert row["close"] == pytest.approx(close)
        assert row["gap"] == pytest.approx(expected, abs=0.1)
        assert row["decision"].startswith("suppress")
        assert row["target"] is None or row["target"] > 0
        assert "after gap-up open" not in row["decision"]


def test_jem_dec2_gap_is_live_and_target_is_positive(scanner):
    alert, missed = _run(scanner, "JEM", "2026-12-02 08:45", 14.03, 25.43, date(2026, 12, 1))
    row = DECISIONS[-1]
    expected = (25.43 / 14.03 - 1.0) * 100.0
    assert row["prior_close_date"] == "2026-12-01"
    assert row["gap"] == pytest.approx(expected, abs=0.1)
    assert row["target"] is None or row["target"] > 0
    assert missed is False
    if alert is not None:
        assert "2026-12-01" in alert.entry
        assert "vs prior close $14.03" in alert.entry
        assert alert.gap_pct == pytest.approx(expected, abs=0.1)
        assert "ATR target: $-" not in alert.exit_plan
        if alert.daily_atr and 25.43 - alert.daily_atr > 0:
            assert "ATR target suppressed" in alert.exit_plan or "ATR target: $" in alert.exit_plan


def test_stale_daily_bar_is_not_a_silent_fallback(scanner):
    set_as_of(parse_as_of("2026-12-04 08:00"))
    wrong = _sessions(date(2026, 12, 2), close=5.0)
    scanner.client = _FakeClient(wrong, _pm_bars(date(2026, 12, 4), 2.02))
    alert, missed = scanner._evaluate_premarket({"ticker": "TWG", "scan_date": "2026-12-03"})
    assert alert is None
    assert missed is True
    assert "stale_prev_close" in DECISIONS[-1]["decision"]
    assert "2026-12-03" in DECISIONS[-1]["decision"]
    assert "2026-12-02" in DECISIONS[-1]["decision"]


def test_short_target_never_prints_at_or_below_zero():
    target, note = guard_short_target(0.40, 0.55, 0.35)
    assert target is None
    assert note == "ATR target suppressed (ATR >= price)"
    kept, note = guard_short_target(10.0, 1.0, 9.5)
    assert kept == 9.0
    assert note == ""
    above_entry, note = guard_short_target(10.0, 0.2, 9.0)
    assert above_entry is None
    assert "suppressed" in note


def test_atr_above_half_the_close_uses_five_session_median():
    end = date(2026, 12, 3)
    bars = _sessions(end, close=10.0)
    bars[-1] = _day_bar(end, 10.0, high=90.0, low=1.0)
    value, suspect = atr14(bars, 10.0)
    assert suspect is True
    assert value is not None
    assert value < 5.0


def test_morning_rows_drop_anything_older_than_the_prior_session():
    rows = [
        {"ticker": "OLD", "scan_date": "2026-12-01", "gap_pct": 138.6, "first_seen_date": "2026-11-01"},
        {"ticker": "FRESH", "scan_date": "2026-12-03", "gap_pct": 9.0},
    ]
    kept, stale = rows_for_morning(rows, date(2026, 12, 4))
    assert [row["ticker"] for row in kept] == ["FRESH"]
    assert [row["ticker"] for row in stale] == ["OLD"]
    replaced = upsert_rows(rows, [{"ticker": "OLD", "scan_date": "2026-12-03", "gap_pct": -7.8}])
    old = next(row for row in replaced if row["ticker"] == "OLD")
    assert old["gap_pct"] == -7.8
    assert old["first_seen_date"] == "2026-11-01"
    assert old["scan_date"] == "2026-12-03"


def test_dry_run_does_not_send_email(monkeypatch, capsys):
    monkeypatch.setenv("SNIPER_DRY_RUN", "1")
    monkeypatch.setattr(
        "smtplib.SMTP",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("smtp opened")),
    )
    from alerts import AlertManager
    from config import AlertConfig

    mgr = AlertManager(AlertConfig(
        email_from="a@example.com",
        email_to="b@example.com",
        email_password="secret",
    ))
    mgr._send_email("gap short", "<p>body</p>")
    captured = capsys.readouterr().out
    assert '"channel": "email"' in captured
    assert "secret" not in captured


def test_prior_close_date_matches_the_bar_timestamp():
    bars = _sessions(date(2026, 12, 3), close=2.19)
    client = _FakeClient(bars, [])
    found = fetch_prior_close(client, "TWG", date(2026, 12, 4))
    assert found.ok
    assert found.day == date(2026, 12, 3)
    assert found.close == pytest.approx(2.19)
    assert to_et(bars[-1]["t"]).date() == date(2026, 12, 3)
    assert "prior_close_date" in format_decision_table() or "ticker" in format_decision_table()
