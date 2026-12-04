from __future__ import annotations

from datetime import datetime, time

from market_clock import ET, now_et, today_et

__all__ = [
    "ET",
    "now_et",
    "et_date_str",
    "et_time_str",
    "is_market_hours_et",
]


def et_date_str(dt: datetime | None = None) -> str:
    """YYYY-MM-DD in US/Eastern."""
    if dt is None:
        return today_et().isoformat()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    return dt.astimezone(ET).date().isoformat()


def et_time_str(dt: datetime | None = None) -> str:
    """HH:MM in US/Eastern."""
    current = dt or now_et()
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    else:
        current = current.astimezone(ET)
    return current.strftime("%H:%M")


def is_market_hours_et(
    dt: datetime | None = None,
    open_time: str = "09:30",
    close_time: str = "16:00",
) -> bool:
    """True when dt (ET) is within [open_time, close_time]."""
    current = dt or now_et()
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    else:
        current = current.astimezone(ET)
    hh_o, mm_o = (int(x) for x in open_time.split(":"))
    hh_c, mm_c = (int(x) for x in close_time.split(":"))
    t = current.timetz().replace(tzinfo=None)
    return time(hh_o, mm_o) <= t <= time(hh_c, mm_c)
