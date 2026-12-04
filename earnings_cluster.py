"""
Earnings cluster-day detection for Setup #4 and related gap-fade context.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any


MEGA_CAP_EARNINGS_TICKERS = frozenset({
    "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "GOOG", "META", "TSLA",
    "AVGO", "BRK.B", "BRK.A", "LLY", "JPM", "V", "MA", "NFLX", "ORCL",
    "COST", "HD", "PG", "UNH", "AMD", "ADBE", "CRM", "NOW",
})


@dataclass
class EarningsClusterContext:
    cluster_active_today: bool = False
    cluster_tickers: list[str] = field(default_factory=list)
    cluster_size: int = 0
    yesterday_ah: list[dict[str, Any]] = field(default_factory=list)
    today_bmo: list[dict[str, Any]] = field(default_factory=list)
    source: str = "none"

    def as_dict(self) -> dict[str, Any]:
        return {
            "cluster_active_today": self.cluster_active_today,
            "cluster_tickers": self.cluster_tickers,
            "cluster_size": self.cluster_size,
            "yesterday_ah": self.yesterday_ah,
            "today_bmo": self.today_bmo,
            "source": self.source,
        }


def _row_symbol(row: dict[str, Any]) -> str:
    return str(row.get("symbol") or row.get("ticker") or "").upper()


def _row_time(row: dict[str, Any]) -> str:
    return str(row.get("time") or row.get("period") or "").lower()


def _row_date(row: dict[str, Any]) -> str:
    return str(row.get("date") or "").split(" ")[0]


def _is_after_hours(row: dict[str, Any]) -> bool:
    value = _row_time(row)
    return value in {"amc", "after market close", "after close", "post-market", "pm", "after-hours"}


def _is_before_open(row: dict[str, Any]) -> bool:
    value = _row_time(row)
    return value in {"bmo", "before market open", "before open", "pre-market", "am"}


def detect_earnings_cluster_from_rows(
    rows: list[dict[str, Any]],
    today: date,
    mega_cap_tickers: set[str] | frozenset[str] = MEGA_CAP_EARNINGS_TICKERS,
) -> EarningsClusterContext:
    """Detect 2+ mega-cap reporters from yesterday AH or today BMO."""
    yesterday = (today - timedelta(days=1)).isoformat()
    today_s = today.isoformat()

    yesterday_ah = [
        row for row in rows
        if _row_date(row) == yesterday and _is_after_hours(row) and _row_symbol(row) in mega_cap_tickers
    ]
    today_bmo = [
        row for row in rows
        if _row_date(row) == today_s and _is_before_open(row) and _row_symbol(row) in mega_cap_tickers
    ]

    tickers = sorted({
        _row_symbol(row)
        for row in yesterday_ah + today_bmo
        if _row_symbol(row)
    })
    return EarningsClusterContext(
        cluster_active_today=len(tickers) >= 2,
        cluster_tickers=tickers,
        cluster_size=len(tickers),
        yesterday_ah=yesterday_ah,
        today_bmo=today_bmo,
        source="fmp",
    )


def fetch_earnings_cluster_context(fmp_client: Any, today: date) -> EarningsClusterContext:
    start = (today - timedelta(days=1)).isoformat()
    rows = fmp_client.get_earnings_rows(start, today.isoformat())
    return detect_earnings_cluster_from_rows(rows, today)
