"""When a chore that is nobody's in particular is due next.

The server only makes turns for chores that belong to somebody. For the others
it sends the rule and the last time they were done, and the app works out the
next day, by the server's own rule. So does this.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Sequence
from datetime import date, datetime, timedelta

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def next_due(
    after: datetime,
    frequency: str,
    interval: int = 1,
    weekdays: Sequence[str] = (),
    start: datetime | None = None,
) -> datetime | None:
    """Return when a chore is due after a moment, both in the household's zone.

    None for a chore without a rhythm.
    """
    interval = max(interval, 1)
    base = max(after, start) if start else after
    match frequency:
        case "hourly":
            return base + timedelta(hours=interval)
        case "daily":
            return base + timedelta(days=interval)
        case "weekly":
            return base + timedelta(days=_days_to_weekday(base, interval, weekdays))
        case "monthly":
            return _on(base, _add_months(base, interval, _anchor(base, start)))
        case "yearly":
            return _on(base, _add_months(base, 12 * interval, _anchor(base, start)))
    return None


def _on(moment: datetime, day: date) -> datetime:
    return moment.replace(year=day.year, month=day.month, day=day.day)


def _days_to_weekday(base: datetime, interval: int, weekdays: Sequence[str]) -> int:
    """Count the days to the next chosen weekday.

    A later one this week (it starts on Monday), else the first one in the week
    that lies the interval ahead.
    """
    chosen = {WEEKDAYS.index(day) for day in weekdays if day in WEEKDAYS}
    if not chosen:
        return 7 * interval
    today = base.weekday()
    later = [day - today for day in chosen if day > today]
    return min(later) if later else 7 * interval - today + min(chosen)


def _add_months(base: datetime, months: int, day: int) -> date:
    years, month = divmod(base.month - 1 + months, 12)
    year, month = base.year + years, month + 1
    return date(year, month, min(day, monthrange(year, month)[1]))


def _anchor(base: datetime, start: datetime | None) -> int:
    """Return the day of the month: the 31st stays the 31st after a short month."""
    if start and start.day > base.day == monthrange(base.year, base.month)[1]:
        return start.day
    return base.day
