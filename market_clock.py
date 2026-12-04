"""US equity clock. Cron and jobs run with TZ=America/New_York.

Full-day NYSE closures below were checked against
https://www.nyse.com/markets/hours-calendars on 2026-12-04 (the 2026-2028
table). Early closes (the day after Thanksgiving, Christmas Eve 2026) are
trading days and are not listed. 2025 dates are the standard full-day
closures plus 2025-01-09, the National Day of Mourning, when the NYSE was
closed.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

ET = ZoneInfo("America/New_York")

# Regular session: 9:30 inclusive, 16:00 exclusive (last 1-minute bar starts 15:59).
_OPEN_MIN = 9 * 60 + 30
_CLOSE_MIN = 16 * 60

# (command, expected ET wall times). Morning runs at both 8:00 and 8:45.
SCHEDULES: dict[str, tuple[time, ...]] = {
    "nightly": (time(16, 35),),
    "regime": (time(7, 45),),
    "morning": (time(8, 0), time(8, 45)),
    "morning-fresh": (time(8, 30),),
    "intraday": (time(9, 20),),
}
SCHEDULE_TOLERANCE = timedelta(minutes=10)

# Verified 2026-12-04 against https://www.nyse.com/markets/hours-calendars
FALLBACK_HOLIDAYS: frozenset[date] = frozenset(
    {
        date(2025, 1, 1),
        date(2025, 1, 9),
        date(2025, 1, 20),
        date(2025, 2, 17),
        date(2025, 4, 18),
        date(2025, 5, 26),
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
        date(2028, 1, 17),
        date(2028, 2, 21),
        date(2028, 4, 14),
        date(2028, 5, 29),
        date(2028, 6, 19),
        date(2028, 7, 4),
        date(2028, 9, 4),
        date(2028, 11, 23),
        date(2028, 12, 25),
    }
)

_as_of: datetime | None = None


def set_as_of(dt: datetime | None) -> None:
    """Pin now_et() for replays. Naive values are ET wall time."""
    global _as_of
    if dt is None:
        _as_of = None
        return
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    else:
        dt = dt.astimezone(ET)
    _as_of = dt


def parse_as_of(text: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' as Eastern wall time."""
    parsed = datetime.strptime(text.strip(), "%Y-%m-%d %H:%M")
    return parsed.replace(tzinfo=ET)


def now_et() -> datetime:
    if _as_of is not None:
        return _as_of
    return datetime.now(ET)


def today_et() -> date:
    return now_et().date()


def to_et(ts_ms: int | float) -> datetime:
    """Convert a Unix timestamp in milliseconds to Eastern time."""
    return datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc).astimezone(ET)


def epoch_to_et(ts: int | float | None) -> datetime | None:
    """Polygon mixes nanoseconds (lastTrade, updated) and milliseconds (min.t, aggs)."""
    if ts is None:
        return None
    try:
        value = float(ts)
    except (TypeError, ValueError):
        return None
    if value > 1e17:
        value = value / 1e6
    elif value > 1e14:
        value = value / 1e3
    elif value < 1e11:
        value = value * 1000.0
    return to_et(value)


def fmt_et(dt: datetime) -> str:
    """Example: 2026-12-07 08:30 EST. Naive values are ET wall time."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    else:
        dt = dt.astimezone(ET)
    return dt.strftime("%Y-%m-%d %H:%M %Z")


def is_regular_hours(dt: datetime) -> bool:
    """True during the weekday cash session, 09:30 inclusive to 16:00 exclusive."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    else:
        dt = dt.astimezone(ET)
    if dt.weekday() >= 5 or dt.date() in closed_dates():
        return False
    minutes = dt.hour * 60 + dt.minute
    return _OPEN_MIN <= minutes < _CLOSE_MIN


def _cache_path() -> Path:
    return Path(os.getenv("DATA_DIR", "data")) / "nyse_holidays.json"


def _read_cache() -> set[date]:
    path = _cache_path()
    if not path.exists():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    out: set[date] = set()
    for raw in payload.get("dates") or []:
        try:
            out.add(date.fromisoformat(str(raw)[:10]))
        except ValueError:
            continue
    return out


def _write_cache(dates: set[date]) -> None:
    path = _cache_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"dates": sorted(d.isoformat() for d in dates)}, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        logger.warning("could not cache NYSE holidays: %s", exc)


def holidays_from_payload(payload: object) -> set[date]:
    """Full closures from Massive/Polygon /v1/marketstatus/upcoming. Early closes are ignored."""
    rows: list = []
    if isinstance(payload, dict):
        rows = payload.get("results") or payload.get("holidays") or []
    elif isinstance(payload, list):
        rows = payload
    found: set[date] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        exchange = str(row.get("exchange") or "NYSE").upper()
        if exchange not in ("NYSE", "NASDAQ", "NASDAQ_OMX"):
            continue
        status = str(row.get("status") or "closed").lower().replace("_", "-")
        if status not in ("closed", "close"):
            continue
        raw = row.get("date")
        if not raw:
            continue
        try:
            found.add(date.fromisoformat(str(raw)[:10]))
        except ValueError:
            continue
    return found


def closed_dates() -> set[date]:
    """Fallback list plus any holidays cached from a successful status call."""
    return set(FALLBACK_HOLIDAYS) | _read_cache()


def prior_trading_day(d: date) -> date:
    """Previous NYSE session, skipping weekends and full-day holidays."""
    closed = closed_dates()
    cur = d - timedelta(days=1)
    while cur.weekday() >= 5 or cur in closed:
        cur -= timedelta(days=1)
    return cur


def refresh_holidays(fetch) -> set[date] | None:
    """Fetch upcoming closures. None means the call failed (caller should run)."""
    try:
        payload = fetch()
    except Exception as exc:
        logger.warning("NYSE market status unavailable (%s); running anyway", exc)
        return None
    found = holidays_from_payload(payload)
    if found:
        _write_cache(closed_dates() | found)
    return found


def is_full_holiday(day: date, live: set[date] | None) -> bool:
    """True only when a status call succeeded and the date is a full closure."""
    if live is None:
        return False
    return day in live or day in FALLBACK_HOLIDAYS


def within_schedule(command: str, now: datetime | None = None) -> tuple[bool, str]:
    """Return (ok, drift_line). drift_line is empty when the fire time is inside +/- 10 minutes."""
    expected = SCHEDULES.get(command)
    if not expected:
        return True, ""
    current = now or now_et()
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    else:
        current = current.astimezone(ET)
    for slot in expected:
        slot_dt = current.replace(hour=slot.hour, minute=slot.minute, second=0, microsecond=0)
        if abs(current - slot_dt) <= SCHEDULE_TOLERANCE:
            return True, ""
    nearest = min(
        expected,
        key=lambda slot: abs(
            current
            - current.replace(hour=slot.hour, minute=slot.minute, second=0, microsecond=0)
        ),
    )
    fired = current.strftime("%H:%M")
    exp = nearest.strftime("%H:%M")
    return False, f"SCHEDULE DRIFT: {command} fired at {fired} ET, expected {exp} ET"


def clip_bars(bars: list[dict], now: datetime | None = None) -> list[dict]:
    """Keep aggregate bars whose start is at or before now (ET)."""
    current = now or now_et()
    if current.tzinfo is None:
        current = current.replace(tzinfo=ET)
    else:
        current = current.astimezone(ET)
    kept: list[dict] = []
    for bar in bars or []:
        ts = bar.get("t")
        if ts is None:
            continue
        stamp = epoch_to_et(ts)
        if stamp is not None and stamp <= current:
            kept.append(bar)
    return kept
