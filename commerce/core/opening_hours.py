"""Opening hours of a shop (M9 / WP-C9, F-18): "open now" and "next change", timezone-aware.

Pure functions — no database, no clock of their own (the instant is an argument). The rules (also the contract:
docs/commerce/shop-operations.md §4.7):

  1. The instant is converted to the shop's timezone (an IANA name; DST-aware through ``zoneinfo``).
  2. An interval belongs to the LOCAL DATE it starts on. The intervals of a date are its EXCEPTION when one exists
     (closed → none; otherwise the exception's one interval), else the weekly intervals of its weekday.
  3. An interval whose close is not after its open runs OVERNIGHT: it ends at ``closes`` on the next day
     (``opens == closes`` is 24 hours). The shop is open at an instant when an interval of that date contains it or an
     overnight interval of the previous date still runs.
  4. A shop with neither a weekly schedule nor any exception is ``unknown`` — not "closed".
  5. ``next_change``: the next instant at which "open" flips, searched ``HORIZON_DAYS`` ahead over the merged
     intervals; None when it does not flip in that window.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

HORIZON_DAYS = 14
STATE_OPEN, STATE_CLOSED, STATE_UNKNOWN = "open", "closed", "unknown"
MAX_INTERVALS_PER_DAY = 3


class HoursError(ValueError):
    """A schedule the API refuses (422). ``code`` is a fixed word."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def valid_timezone(name: str) -> bool:
    if not isinstance(name, str) or not name or len(name) > 64:
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def parse_hhmm(value: str) -> int:
    """``HH:MM`` (24 h) → minutes after midnight, 0 … 1439."""
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":" or not (value[:2] + value[3:]).isdigit():
        raise HoursError("time-invalid")
    hours, minutes = int(value[:2]), int(value[3:])
    if hours > 23 or minutes > 59:
        raise HoursError("time-invalid")
    return hours * 60 + minutes


def format_hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def is_overnight(opens_minute: int, closes_minute: int) -> bool:
    return closes_minute <= opens_minute


def _length(opens_minute: int, closes_minute: int) -> int:
    return closes_minute - opens_minute + (1440 if is_overnight(opens_minute, closes_minute) else 0)


def validate_weekly(intervals: Iterable[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    """[(weekday, opens_minute, closes_minute)] → the same, sorted; HoursError when a weekday is out of range, has
    more than three intervals, or two intervals that START on the same weekday overlap."""
    by_day: dict[int, list[tuple[int, int]]] = {}
    for weekday, opens, closes in intervals:
        if not isinstance(weekday, int) or not 0 <= weekday <= 6:
            raise HoursError("weekday-invalid")
        if not (0 <= opens <= 1439 and 0 <= closes <= 1439):
            raise HoursError("time-invalid")
        by_day.setdefault(weekday, []).append((opens, closes))
    out: list[tuple[int, int, int]] = []
    for weekday, day in sorted(by_day.items()):
        if len(day) > MAX_INTERVALS_PER_DAY:
            raise HoursError("hours-too-many-intervals")
        day.sort()
        for (opens, closes), (next_opens, _next_closes) in zip(day, day[1:]):
            if opens + _length(opens, closes) > next_opens:
                raise HoursError("hours-overlap")
        out += [(weekday, opens, closes) for opens, closes in day]
    return out


@dataclass(frozen=True)
class DayException:
    on_date: date
    is_closed: bool
    opens_minute: Optional[int] = None
    closes_minute: Optional[int] = None


@dataclass(frozen=True)
class Status:
    state: str                              # open | closed | unknown
    open_now: Optional[bool]                # None when unknown
    next_change_at: Optional[datetime]      # UTC
    next_change_local: Optional[datetime]   # the same instant, in the shop's timezone
    evaluated_at: datetime                  # UTC
    timezone: str


def _local(day: date, minute: int, tz: ZoneInfo) -> datetime:
    """Local wall-clock ``day`` + ``minute`` (may be ≥ 1440: the next day) as an aware UTC datetime."""
    wall = datetime.combine(day, time(0, 0)) + timedelta(minutes=minute)
    return wall.replace(tzinfo=tz).astimezone(timezone.utc)


def _spans(weekly: Sequence[tuple[int, int, int]], exceptions: Mapping[date, DayException], tz: ZoneInfo,
           first: date, days: int) -> list[tuple[datetime, datetime]]:
    """The open spans (UTC, merged, sorted) of the intervals that START on ``first`` … ``first + days - 1``."""
    by_weekday: dict[int, list[tuple[int, int]]] = {}
    for weekday, opens, closes in weekly:
        by_weekday.setdefault(weekday, []).append((opens, closes))
    raw: list[tuple[datetime, datetime]] = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        exception = exceptions.get(day)
        if exception is not None:
            intervals = [] if exception.is_closed else [(exception.opens_minute, exception.closes_minute)]
        else:
            intervals = by_weekday.get(day.weekday(), [])
        for opens, closes in intervals:
            raw.append((_local(day, opens, tz), _local(day, opens + _length(opens, closes), tz)))
    raw.sort()
    merged: list[tuple[datetime, datetime]] = []
    for start, end in raw:
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def evaluate(weekly: Sequence[tuple[int, int, int]], exceptions: Iterable[DayException], timezone_name: str,
             at: datetime) -> Status:
    """The status of a shop at the instant ``at`` (aware; a naive value is taken as UTC)."""
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    at = at.astimezone(timezone.utc)
    tz = ZoneInfo(timezone_name)
    by_date = {e.on_date: e for e in exceptions}
    if not weekly and not by_date:
        return Status(STATE_UNKNOWN, None, None, None, at, timezone_name)
    today = at.astimezone(tz).date()
    # from yesterday (an overnight interval may still run) to the horizon
    spans = _spans(weekly, by_date, tz, today - timedelta(days=1), HORIZON_DAYS + 2)
    limit = at + timedelta(days=HORIZON_DAYS)
    open_now, change = False, None
    for start, end in spans:
        if start <= at < end:
            open_now, change = True, end
            break
        if start > at:
            change = start
            break
    if change is not None and change > limit:
        change = None
    return Status(STATE_OPEN if open_now else STATE_CLOSED, open_now, change,
                  change.astimezone(tz) if change is not None else None, at, timezone_name)
