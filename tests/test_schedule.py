"""When a chore that is nobody's is due next."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.mitlist.models import find_me, next_midnight
from custom_components.mitlist.schedule import next_due

from .fake import FakeServer

ZONE = ZoneInfo("Europe/Berlin")


def on(text: str) -> datetime:
    """Return a moment in Berlin."""
    return datetime.fromisoformat(text).replace(tzinfo=ZONE)


@pytest.mark.parametrize(
    ("after", "rule", "start", "due"),
    [
        ("2026-12-16T09:00", ("hourly", 6), None, "2026-12-16T15:00"),
        ("2026-12-16T09:00", ("daily", 2), None, "2026-12-18T09:00"),
        ("2026-12-16T09:00", ("daily", 0), None, "2026-12-17T09:00"),
        ("2026-12-16T09:00", ("weekly", 2), None, "2026-12-30T09:00"),
        # A Wednesday, for Mondays and Fridays.
        ("2026-12-16T09:00", ("weekly", 1, ("monday", "friday")), None, "2026-12-18T09:00"),
        ("2026-12-19T09:00", ("weekly", 2, ("monday", "friday")), None, "2026-12-28T09:00"),
        ("2027-01-31T09:00", ("monthly", 1), None, "2027-02-28T09:00"),
        ("2027-02-28T09:00", ("monthly", 1), "2027-01-31T09:00", "2027-03-31T09:00"),
        ("2026-12-16T09:00", ("monthly", 3), None, "2027-03-16T09:00"),
        ("2028-02-29T09:00", ("yearly", 1), None, "2029-02-28T09:00"),
        # Not before it starts.
        ("2026-12-01T09:00", ("daily", 1), "2026-12-20T09:00", "2026-12-21T09:00"),
        # Summer time begins on the 28th: the hour stays.
        ("2027-03-27T09:00", ("daily", 1), None, "2027-03-28T09:00"),
        ("2026-12-16T09:00", ("none", 1), None, None),
    ],
)
def test_next(after: str, rule: tuple[Any, ...], start: str | None, due: str | None) -> None:
    """By the server's own rule."""
    found = next_due(on(after), *rule, start=on(start) if start else None)
    assert found == (on(due) if due else None)


def test_never_done(server: FakeServer) -> None:
    """A chore nobody ever did is due when it starts to be."""
    from custom_components.mitlist.models import Chore

    raw = server.chore("c", "x", assignment_type="no-assignment", frequency="daily")
    assert Chore.read(raw, ZONE).due == datetime.fromisoformat("2026-12-02T08:00:00+00:00")
    del raw["chore"]["start_date"]
    assert Chore.read(raw, ZONE).due is None


def test_midnight() -> None:
    """The next one, wherever that is."""
    now = datetime.fromisoformat("2026-12-16T23:30:00+00:00")
    assert next_midnight(now, ZONE).isoformat() == "2026-12-18T00:00:00+01:00"


def test_whose_token(server: FakeServer) -> None:
    """The last one, in the order of moving in, who cannot be removed."""
    people = [
        server.member("a", "A", "2026-01-01", False),
        server.member("c", "C", "2026-03-01", True),
        server.member("b", "B", "2026-02-01", False),
    ]
    assert find_me(people) == "b"
    assert find_me([server.member("a", "A", "2026-01-01", True)]) is None
    assert find_me([{"user_id": "a"}]) is None
