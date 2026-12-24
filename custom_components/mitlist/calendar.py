"""Calendars: meals, chores, reminders, bills and time away."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import MitlistError
from .const import Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .entity import MitlistEntity, async_add_fixed
from .models import Entry, HouseholdData, Kind
from .words import SLOTS, async_load_words, word

PARALLEL_UPDATES = 0

DAY = timedelta(days=1)
REMINDER_LENGTH = timedelta(minutes=30)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the calendars."""
    await async_load_words(hass)
    for coordinator in entry.runtime_data.households.values():
        async_add_fixed(
            coordinator,
            async_add_entities,
            [
                AgendaCalendar(coordinator, "meals", Kind.MEAL),
                AgendaCalendar(coordinator, "reminders", Kind.REMINDER),
                AgendaCalendar(coordinator, "bills", Kind.BILL),
                ChoresCalendar(coordinator),
                AwayCalendar(coordinator),
            ],
        )


def _starts(event: CalendarEvent) -> datetime:
    return event.start_datetime_local


class MitlistCalendar(MitlistEntity, CalendarEntity):
    """A calendar of a household."""

    def __init__(self, coordinator: HouseholdCoordinator, key: str) -> None:
        """Name it."""
        super().__init__(coordinator, f"calendar_{key}")
        self._attr_translation_key = key

    @property
    def event(self) -> CalendarEvent | None:
        """Return what is on now or comes next."""
        now = dt_util.now()
        coming = [e for e in self._events(self.data) if e.end_datetime_local > now]
        return min(coming, key=_starts, default=None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """Return the events of any range."""
        return sorted(
            (
                event
                for event in await self._async_events(start_date, end_date)
                if event.start_datetime_local < end_date and event.end_datetime_local > start_date
            ),
            key=_starts,
        )

    async def _async_events(self, start: datetime, end: datetime) -> Iterable[CalendarEvent]:
        return self._events(self.data)

    @abstractmethod
    def _events(self, data: HouseholdData) -> list[CalendarEvent]:
        """Return the events that are known without asking."""

    def _person(self, person_id: str | None) -> str | None:
        return self.data.person(person_id)


class AgendaCalendar(MitlistCalendar):
    """Meals, reminders or bills."""

    area = Area.AGENDA

    def __init__(self, coordinator: HouseholdCoordinator, key: str, kind: Kind) -> None:
        """Remember which."""
        super().__init__(coordinator, key)
        self._kind = kind
        if kind is Kind.BILL and Area.MONEY in coordinator.data.denied:
            # The server sends bills to a token that may not see money. We do not.
            self.area = Area.MONEY

    def _events(self, data: HouseholdData) -> list[CalendarEvent]:
        return self._read(data.agenda)

    async def _async_events(self, start: datetime, end: datetime) -> Iterable[CalendarEvent]:
        """Ask the server: the range can lie anywhere.

        A day of the household can begin before the same day of whoever looks.
        """
        try:
            found = await self.coordinator.async_get_agenda(start.date() - DAY, end.date() + DAY)
        except MitlistError as err:
            raise self.coordinator.explain(err) from err
        return self._read(found)

    def _read(self, entries: Iterable[Entry]) -> list[CalendarEvent]:
        return [self._event(entry) for entry in entries if entry.kind is self._kind]

    def _event(self, entry: Entry) -> CalendarEvent:
        if isinstance(entry.when, datetime):
            start = dt_util.as_local(entry.when)
            return CalendarEvent(start, start + REMINDER_LENGTH, entry.title, uid=entry.id)
        title, about = entry.title, [self._person(entry.person_id)]
        if entry.kind is Kind.MEAL:
            slot = word(self.hass, "slot", entry.slot) if entry.slot in SLOTS else entry.slot
            title = f"{slot}: {dish(self.hass, entry)}"
            about.append(entry.note)
        else:
            about.append(f"{entry.amount / 100:.2f} {entry.currency}")
        return CalendarEvent(
            entry.when,
            entry.when + DAY,
            title,
            description="\n".join(line for line in about if line) or None,
            uid=entry.id,
        )


def dish(hass: HomeAssistant, entry: Entry) -> str:
    """Return what is eaten, in Home Assistant's language."""
    if entry.meal == "recipe" or (entry.meal == "leftovers" and entry.recipe_id):
        return entry.title
    return word(hass, "meal", entry.meal)


class ChoresCalendar(MitlistCalendar):
    """The open turns, each on its day."""

    area = Area.CHORES

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        """Name it."""
        super().__init__(coordinator, "chores")

    def _events(self, data: HouseholdData) -> list[CalendarEvent]:
        found = []
        for chore in data.chores.values():
            if chore.due is None:
                continue
            start: date = chore.due.date()
            end: date = start + DAY
            if chore.hourly:
                start = dt_util.as_local(chore.due)
                end = start + REMINDER_LENGTH
            person = self._person(chore.turn.person_id) if chore.turn else None
            found.append(
                CalendarEvent(
                    start,
                    end,
                    f"{chore.name} · {person}" if person else chore.name,
                    description=chore.description or None,
                    uid=chore.turn.id if chore.turn else chore.id,
                )
            )
        return found


class AwayCalendar(MitlistCalendar):
    """Who is away, and when."""

    area = Area.CHORES

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        """Name it."""
        super().__init__(coordinator, "away")

    def _events(self, data: HouseholdData) -> list[CalendarEvent]:
        return [
            CalendarEvent(
                away.first,
                away.last + DAY,
                self._person(away.person_id) or "?",
                uid=f"{away.person_id}_{away.first}",
            )
            for away in data.away
        ]
