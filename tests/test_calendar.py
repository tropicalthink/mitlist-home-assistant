"""Calendars."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import start
from .fake import HOME, SAM, FakeServer, lost


async def events(
    hass: HomeAssistant, name: str, first: str = "2026-12-10", last: str = "2027-01-10"
) -> list[tuple[Any, ...]]:
    """Return a calendar's events."""
    entity_id = f"calendar.home_{name}"
    answer = await hass.services.async_call(
        "calendar",
        "get_events",
        {"start_date_time": f"{first} 00:00:00", "end_date_time": f"{last} 00:00:00"},
        target={"entity_id": entity_id},
        blocking=True,
        return_response=True,
    )
    return [
        (e["summary"], e["start"], e["end"], e.get("description"))
        for e in answer[entity_id]["events"]
    ]


async def test_meals(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """Whole days that say which meal it is."""
    found = await events(hass, "meals")
    assert sorted(found) == [
        ("Breakfast: Porridge", "2026-12-16", "2026-12-17", None),
        ("Dinner: Eating out", "2026-12-18", "2026-12-19", None),
        ("Dinner: Lasagne", "2026-12-16", "2026-12-17", "Kim"),
        ("Dinner: Leftovers", "2026-12-17", "2026-12-18", "from today"),
    ]
    state = hass.states.get("calendar.home_meals")
    assert (state.state, state.attributes["all_day"]) == ("on", True)


async def test_in_german(hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer) -> None:
    """In Home Assistant's language, not the server's."""
    hass.config.language = "de"
    await start(hass, entry)
    found = [name for name, *_ in await events(hass, "mahlzeiten", "2026-12-17", "2026-12-19")]
    assert found == ["Abendessen: Reste", "Abendessen: Auswärts essen"]


async def test_any_range(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """A range is asked for in parts the server takes, wherever it lies."""
    server.agenda.append(server.meal("far", "2028-05-05", "Soup", recipe="r2"))
    server.calls.clear()
    found = await events(hass, "meals", "2027-01-01", "2028-06-01")
    assert [name for name, *_ in found] == ["Dinner: Soup"]
    asked = [params for _, path, _, params in server.calls if path == "/calendar"]
    assert [(a["from"], a["to"]) for a in asked] == [
        ("2026-12-31", "2027-12-26"),
        ("2027-12-27", "2028-06-02"),
    ]


async def test_reminders_and_bills(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """A reminder has its time, a bill the household's day."""
    assert await events(hass, "reminders") == [
        ("Plumber comes", "2026-12-17T09:30:00+01:00", "2026-12-17T10:00:00+01:00", None)
    ]
    assert await events(hass, "bills") == [
        ("Rent", "2027-01-01", "2027-01-02", "Sam Example\n1200.00 EUR")
    ]


async def test_chores(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """Each on its day with its person, an hourly one at its hour."""
    found = await events(hass, "chores", "2026-11-01")
    assert sorted(found) == [
        ("Bins · Sam Example", "2026-12-16", "2026-12-17", "The brown one"),
        ("Dishes", "2026-12-15", "2026-12-16", None),
        ("Medicine · Kim", "2026-12-16T16:30:00+01:00", "2026-12-16T17:00:00+01:00", None),
        ("Windows · Kim", "2026-12-01", "2026-12-02", None),
    ]


async def test_time_away(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """Both days included."""
    assert await events(hass, "time_away") == [("Kim", "2026-12-20", "2026-12-25", None)]
    assert hass.states.get("calendar.home_time_away").attributes["message"] == "Kim"


async def test_nobody_answers(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """The calendar says so."""
    server.down = lost()
    with pytest.raises(HomeAssistantError, match="does not answer"):
        await events(hass, "meals")


async def test_a_day_is_the_households(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer
) -> None:
    """Seen from elsewhere, a day stays the day it is there."""
    server.households[HOME]["time_zone"] = "Pacific/Auckland"
    server.chores[HOME] = [
        server.chore("c1", "Bins", pending=server.turn("t1", SAM, "2026-12-16T12:00"))
    ]
    home = await start(hass, entry)
    assert home.data.today.isoformat() == "2026-12-16"
    assert (await events(hass, "chores"))[0][1] == "2026-12-17"
