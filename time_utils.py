from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

ET = ZoneInfo("US/Eastern")


def now_et() -> datetime:
    """Timezone-aware 'now' in US/Eastern."""
    return datetime.now(tz=ET)


def et_date_str(dt: datetime | None = None) -> str:
    """YYYY-MM-DD in US/Eastern."""
    return (dt or now_et()).strftime("%Y-%m-%d")


def et_time_str(dt: datetime | None = None) -> str:
    """HH:MM in US/Eastern."""
    return (dt or now_et()).strftime("%H:%M")


def is_market_hours_et(
    dt: datetime | None = None,
    open_time: str = "09:30",
    close_time: str = "16:00",
) -> bool:
    """True when dt (ET) is within [open_time, close_time]."""
    d = dt or now_et()
    hh_o, mm_o = (int(x) for x in open_time.split(":"))
    hh_c, mm_c = (int(x) for x in close_time.split(":"))
    t = d.timetz().replace(tzinfo=None)
    return time(hh_o, mm_o) <= t <= time(hh_c, mm_c)

