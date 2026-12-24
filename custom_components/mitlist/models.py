"""What a household looks like to the entities."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, tzinfo
from enum import StrEnum

from homeassistant.util import dt as dt_util

from .api import Json
from .const import Area
from .schedule import next_due


def moment(text: str | None) -> datetime | None:
    """Read a time the server sent."""
    return datetime.fromisoformat(text) if text else None


@dataclass(frozen=True, slots=True)
class Household:
    """A household."""

    id: str
    name: str
    currency: str
    # The time zone the household lives in.
    zone: tzinfo

    @classmethod
    async def async_read(cls, raw: Json) -> Household:
        """Read the server's answer. Looking up a time zone can read a file."""
        zone = await dt_util.async_get_time_zone(raw.get("time_zone") or "UTC")
        return cls(raw["id"], raw["name"], raw.get("currency") or "EUR", zone or dt_util.UTC)


@dataclass(frozen=True, slots=True)
class Item:
    """A line on a list."""

    id: str
    name: str
    quantity: float
    unit: str
    note: str
    checked: bool

    @classmethod
    def read(cls, raw: Json) -> Item:
        """Read the server's answer."""
        return cls(
            raw["id"],
            raw["name"],
            raw.get("quantity") or 1,
            raw.get("unit") or "",
            raw.get("note") or "",
            bool(raw.get("checked")),
        )


@dataclass(frozen=True, slots=True)
class MitList:
    """A list, its lines in their order."""

    id: str
    name: str
    shopping: bool
    items: tuple[Item, ...] = ()


@dataclass(frozen=True, slots=True)
class Turn:
    """Somebody's turn at a chore, open or done."""

    id: str
    person_id: str | None
    due: datetime | None
    done_at: datetime | None

    @classmethod
    def read(cls, raw: Json | None) -> Turn | None:
        """Read the server's answer."""
        if not raw:
            return None
        done = raw.get("status") == "completed"
        return cls(
            raw["id"],
            (done and raw.get("completed_by")) or raw.get("user_id"),
            moment(raw.get("due_date")),
            moment(raw.get("completed_at")) if done else None,
        )


@dataclass(frozen=True, slots=True)
class Chore:
    """A chore, its open turn and its last one."""

    id: str
    name: str
    description: str
    hourly: bool
    anyone: bool
    turn: Turn | None
    last: Turn | None
    next_person_id: str | None
    # When it is due, in the household's zone.
    due: datetime | None

    @classmethod
    def read(cls, raw: Json, zone: tzinfo) -> Chore:
        """Read the server's answer."""
        chore = raw["chore"]
        turn = Turn.read(raw.get("pending_assignment"))
        last = Turn.read(raw.get("last_assignment"))
        anyone = chore.get("assignment_type") == "no-assignment"
        due = turn.due if turn else None
        if turn is None and anyone:
            due = _due_for_anyone(chore, last, zone)
        return cls(
            chore["id"],
            chore["name"],
            chore.get("description") or "",
            chore.get("frequency") == "hourly",
            anyone,
            turn,
            last,
            raw.get("next_assignee_user_id"),
            due.astimezone(zone) if due else None,
        )

    @property
    def due_day(self) -> date | None:
        """Return the household's day the chore is due on."""
        return self.due.date() if self.due else None

    def done_on(self, day: date, zone: tzinfo) -> bool:
        """Return whether its last turn was done on a day."""
        done_at = self.last.done_at if self.last else None
        return done_at is not None and done_at.astimezone(zone).date() == day

    def open_on(self, day: date, zone: tzinfo) -> bool:
        """Return whether there is something to do that a person should see.

        Once it is done, the next turn waits for the next day, unless it is
        due already.
        """
        if self.turn is None and not self.anyone:
            return False
        if self.due_day is not None and self.due_day <= day:
            return True
        return not self.done_on(day, zone)


def _due_for_anyone(chore: Json, last: Turn | None, zone: tzinfo) -> datetime | None:
    start = moment(chore.get("start_date"))
    start = start.astimezone(zone) if start else None
    after = [m.astimezone(zone) for m in (last and last.done_at, last and last.due) if m]
    if not after and start is None:
        return None
    return next_due(
        max(after) if after else start or datetime.max,
        chore.get("frequency") or "",
        chore.get("period_interval") or 1,
        chore.get("period_config") or (),
        start,
    )


class Kind(StrEnum):
    """What an entry of the agenda is."""

    MEAL = "meal"
    REMINDER = "reminder"
    BILL = "bill"


@dataclass(frozen=True, slots=True)
class Entry:
    """A meal, a reminder or a bill."""

    id: str
    kind: Kind
    title: str
    # A day of the household, or a moment.
    when: date | datetime
    slot: str = ""
    # For a meal: recipe, leftovers or out.
    meal: str = ""
    recipe_id: str | None = None
    note: str = ""
    servings: int = 0
    person_id: str | None = None
    amount: int = 0
    currency: str = ""

    @classmethod
    def read(cls, raw: Json, zone: tzinfo) -> Entry | None:
        """Read one event of the server's calendar; None for one not shown here."""
        when = datetime.fromisoformat(raw["date"])
        title = " ".join(raw.get("title", "").split())
        match raw["type"]:
            case "meal_plan":
                meal = raw.get("meal_plan") or {}
                return cls(
                    raw["id"],
                    Kind.MEAL,
                    title,
                    when.date(),
                    slot=meal.get("slot") or "dinner",
                    meal=meal.get("kind") or "recipe",
                    recipe_id=meal.get("recipe_id"),
                    note=meal.get("note") or "",
                    servings=meal.get("servings") or 0,
                    person_id=meal.get("cook_user_id"),
                )
            case "recurring_expense":
                bill = raw.get("recurring_expense") or {}
                return cls(
                    raw["id"],
                    Kind.BILL,
                    title,
                    when.astimezone(zone).date(),
                    person_id=bill.get("payer_id"),
                    amount=bill.get("amount") or 0,
                    currency=bill.get("currency") or "",
                )
            case "pinwall_reminder" | "list_reminder":
                return cls(raw["id"], Kind.REMINDER, title, when)
        return None


@dataclass(frozen=True, slots=True)
class Away:
    """Somebody's time away, both days included."""

    person_id: str
    first: date
    last: date


@dataclass(frozen=True, slots=True)
class Payment:
    """A payment that waits for the other side to confirm it."""

    id: str
    from_id: str
    to_id: str
    # Who recorded it; the other one confirms.
    by_id: str
    amount: int


@dataclass(frozen=True, slots=True)
class Expense:
    """An expense."""

    id: str
    amount: int
    currency: str
    # In the household's own currency.
    base_amount: int
    when: datetime


@dataclass(frozen=True, slots=True)
class Shopper:
    """Somebody who is shopping."""

    person_id: str
    list_ids: tuple[str, ...]


@dataclass(frozen=True)
class HouseholdData:
    """Everything the entities of a household show."""

    household: Household
    # The household's day this was read on.
    today: date
    people: Mapping[str, str] = field(default_factory=dict)
    # The person the token belongs to, when that can be told.
    me: str | None = None
    lists: Mapping[str, MitList] = field(default_factory=dict)
    chores: Mapping[str, Chore] = field(default_factory=dict)
    away: tuple[Away, ...] = ()
    agenda: tuple[Entry, ...] = ()
    balances: Mapping[str, int] = field(default_factory=dict)
    payments: tuple[Payment, ...] = ()
    expenses: Mapping[str, Expense] = field(default_factory=dict)
    shoppers: tuple[Shopper, ...] = ()
    # Parts the token may not read, and parts that could not be read just now.
    denied: frozenset[Area] = frozenset()
    failed: frozenset[Area] = frozenset()

    def person(self, person_id: str | None) -> str | None:
        """Return a person's name."""
        return self.people.get(person_id) if person_id else None

    def due_today(self, person_id: str | None = None) -> list[Chore]:
        """Return the open chores due today or earlier, the oldest first."""
        due = [
            chore
            for chore in self.chores.values()
            if chore.due_day is not None
            and chore.due_day <= self.today
            and (person_id is None or (chore.turn and chore.turn.person_id == person_id))
        ]
        return sorted(due, key=lambda chore: (chore.due_day or self.today, chore.name))

    def dinner(self, day: date) -> list[Entry]:
        """Return what is for dinner on a day."""
        return [
            e for e in self.agenda if e.kind is Kind.MEAL and e.slot == "dinner" and e.when == day
        ]

    @property
    def spent_this_month(self) -> int:
        """Return what was spent since the first of the month."""
        zone = self.household.zone
        first = self.today.replace(day=1)
        return sum(
            e.base_amount for e in self.expenses.values() if e.when.astimezone(zone).date() >= first
        )

    @property
    def payments_for_me(self) -> list[Payment]:
        """Return the payments the token's person can confirm."""
        return [p for p in self.payments if p.by_id != self.me and self.me in (p.from_id, p.to_id)]


def find_me(members: Sequence[Json]) -> str | None:
    """Tell whose token this is from what they may do about each member.

    There is no answer to "who am I" for a token. But a person can remove
    whoever moved in after them, and nobody can remove themselves: they are the
    last one, in the order of moving in, who cannot be removed.
    """
    if not all("can_remove" in m and "first_joined_at" in m for m in members):
        return None
    ordered = sorted(
        (datetime.fromisoformat(m["first_joined_at"]), m["user_id"])
        for m in members
        if not m["can_remove"]
    )
    return ordered[-1][1] if ordered else None


def next_midnight(now: datetime, zone: tzinfo) -> datetime:
    """Return the start of the household's next day."""
    tomorrow = now.astimezone(zone).date() + timedelta(days=1)
    return datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=zone)
