"""Eastern clock, schedule guard, and premarket price resolver."""

from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace

from market_clock import (
    fmt_et,
    is_full_holiday,
    is_regular_hours,
    prior_trading_day,
    within_schedule,
)
from premarket_price import classify_open, index_quote, resolve_premarket_price
from scanner_intraday import IntradayEngine
from scanner_premarket_fresh import MIN_PRICE


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _spy_dec3() -> tuple[dict, datetime]:
    from market_clock import ET

    now = datetime(2026, 12, 3, 8, 56, tzinfo=ET)
    bar = datetime(2026, 12, 3, 8, 42, tzinfo=ET)
    ticker = {
        "day": {"o": 0, "h": 0, "l": 0, "c": 0, "v": 0},
        "min": {"c": 732.32, "h": 733.0, "l": 731.0, "v": 1000, "av": 2_500_000, "t": _ms(bar)},
        "prevDay": {"c": 738.86, "v": 80_000_000},
        "todaysChange": -6.469,
        "updated": int(now.timestamp() * 1_000_000_000),
    }
    return ticker, now


def test_fmt_et_labels_est_and_edt():
    assert "08:30 EST" in fmt_et(datetime(2026, 12, 7, 13, 30, tzinfo=timezone.utc))
    assert "08:30 EDT" in fmt_et(datetime(2026, 7, 10, 12, 30, tzinfo=timezone.utc))


def test_schedule_accepts_0830_est_and_edt_and_rejects_0730():
    assert within_schedule("morning-fresh", datetime(2026, 12, 7, 13, 30, tzinfo=timezone.utc))[0]
    assert within_schedule("morning-fresh", datetime(2026, 7, 10, 12, 30, tzinfo=timezone.utc))[0]
    ok, message = within_schedule("morning-fresh", datetime(2026, 12, 4, 12, 30, tzinfo=timezone.utc))
    assert ok is False
    assert message == "SCHEDULE DRIFT: morning-fresh fired at 07:30 ET, expected 08:30 ET"


def test_prior_trading_day_skips_thanksgiving():
    assert prior_trading_day(date(2026, 11, 30)) == date(2026, 11, 27)
    assert prior_trading_day(date(2026, 11, 27)) == date(2026, 11, 25)


def test_holiday_status_failure_does_not_skip():
    assert is_full_holiday(date(2026, 11, 26), None) is False
    assert is_full_holiday(date(2026, 11, 26), {date(2026, 11, 26)}) is True
    assert is_full_holiday(date(2026, 12, 4), set()) is False


def test_intraday_filter_uses_eastern_regular_hours():
    regular = datetime(2026, 12, 4, 14, 35, tzinfo=timezone.utc)
    early = datetime(2026, 12, 4, 13, 35, tzinfo=timezone.utc)
    assert is_regular_hours(regular) is True
    assert is_regular_hours(early) is False
    engine = object.__new__(IntradayEngine)
    kept = engine._filter_market_hours_bars([{"t": _ms(regular)}, {"t": _ms(early), "c": 1}])
    assert kept == [{"t": _ms(regular)}]


def test_dec3_spy_shape_is_neutral_and_missing_fields_are_unknown():
    ticker, now = _spy_dec3()
    price = resolve_premarket_price(ticker, now)
    assert price == 732.32
    spy = index_quote(ticker, now)
    assert spy["gap_pct"] == pytest_approx(-0.885)
    qqq = {
        "pm_price": 500.0,
        "prev_close": 501.0,
        "gap_pct": (500.0 / 501.0 - 1) * 100,
        "direction": "▼",
    }
    uvxy = {"pm_price": None, "prev_close": None, "gap_pct": None, "direction": "—"}
    bias = classify_open(spy, qqq, uvxy)
    assert bias["regime"] == "NEUTRAL OPEN"
    assert bias["index_data_missing"] is False

    stripped = dict(ticker)
    stripped.pop("min")
    stripped["todaysChange"] = None
    assert resolve_premarket_price(stripped, now) is None
    missing = index_quote(stripped, now)
    unknown = classify_open(missing, missing, uvxy)
    assert unknown["regime"] == "UNKNOWN (index data missing)"
    assert unknown["index_data_missing"] is True
    assert "SPY  price unavailable" in unknown["warning"]


def pytest_approx(value):
    import pytest
    return pytest.approx(value, abs=0.02)


def test_zero_day_with_valid_minute_passes_price_filter():
    from market_clock import ET

    now = datetime(2026, 12, 3, 8, 56, tzinfo=ET)
    bar = datetime(2026, 12, 3, 8, 50, tzinfo=ET)
    ticker = {
        "day": {"o": 0, "h": 0, "l": 0, "c": 0, "v": 0},
        "min": {"c": 12.40, "t": _ms(bar), "av": 80_000},
        "prevDay": {"c": 11.0},
        "updated": int(now.timestamp() * 1_000_000_000),
    }
    price = resolve_premarket_price(ticker, now)
    assert price is not None and price >= MIN_PRICE
    assert price == 12.40


def test_day_close_alone_is_not_a_premarket_price():
    from market_clock import ET

    now = datetime(2026, 12, 3, 8, 56, tzinfo=ET)
    ticker = {"day": {"c": 100.0, "v": 1}, "prevDay": {"c": 90.0}}
    assert resolve_premarket_price(ticker, now) is None


def test_morning_fresh_exits_2_when_index_data_is_missing(monkeypatch):
    from main import run_morning_fresh
    from premarket_price import classify_open

    empty = {"pm_price": None, "prev_close": None, "gap_pct": None, "direction": "—"}
    bias = classify_open(empty, empty, empty)

    class _Scanner:
        def run(self, nightly_tickers=None):
            return {
                "movers": [],
                "market_bias": bias,
                "earnings_cluster": {},
                "scan_time": "2026-12-07 08:30 EST",
            }

    monkeypatch.setattr("scanner_premarket_fresh.PremktFreshScanner", lambda config: _Scanner())
    config = SimpleNamespace(
        alerts=SimpleNamespace(
            console_output=False,
            discord_webhook_url="",
            slack_webhook_url="",
        ),
        watchlist_file="missing-watchlist.json",
        earnings_watchlist_file="missing-earnings.json",
        earnings_beat_watchlist_file="missing-beat.json",
        exhaustion_watchlist_file="missing-exhaustion.json",
    )
    assert run_morning_fresh(config) == 2
