from datetime import date

from earnings_cluster import detect_earnings_cluster_from_rows
from scanner_premarket_fresh import PremktMover, proximity_to_psych_level


def test_psych_level_proximity_matches_nearest_level():
    distance, level = proximity_to_psych_level(
        "AMZN",
        237.0,
        {"AMZN": [200, 220, 235, 250]},
    )

    assert level == 235.0
    assert distance < 0.01


def test_major_level_reasons_include_recent_high_and_psych_level():
    mover = PremktMover(
        ticker="GOOG",
        pm_price=185.50,
        prev_close=180.0,
        gap_pct=3.05,
        pm_high=186.0,
        pm_low=184.0,
        pm_volume=1_000_000,
        avg_daily_volume=20_000_000,
        all_time_high=220.0,
        high_20d=187.0,
        high_6mo=190.0,
    )

    reasons = mover.major_level_reasons({"GOOG": [150, 175, 185, 200]})

    assert any("20d high" in reason for reason in reasons)
    assert any("6mo high" in reason for reason in reasons)
    assert any("psych level" in reason for reason in reasons)


def test_detect_earnings_cluster_from_fmp_rows():
    rows = [
        {"symbol": "AMZN", "date": "2026-04-30", "time": "amc"},
        {"symbol": "GOOGL", "date": "2026-04-30", "time": "amc"},
        {"symbol": "SMALL", "date": "2026-04-30", "time": "amc"},
        {"symbol": "AAPL", "date": "2026-05-01", "time": "bmo"},
    ]

    context = detect_earnings_cluster_from_rows(rows, date(2026, 5, 1))

    assert context.cluster_active_today is True
    assert context.cluster_size == 3
    assert context.cluster_tickers == ["AAPL", "AMZN", "GOOGL"]
