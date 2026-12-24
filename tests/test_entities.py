"""Sensors, buttons, the pinwall, diagnostics."""

from __future__ import annotations

import json
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.coordinator import HouseholdCoordinator
from custom_components.mitlist.diagnostics import async_get_config_entry_diagnostics

from .conftest import URL, start
from .fake import HOME, KIM, SAM, FakeServer


def shows(hass: HomeAssistant, entity_id: str) -> tuple[str, dict[str, Any]]:
    """Return a state and its attributes."""
    state = hass.states.get(entity_id)
    return state.state, dict(state.attributes)


async def test_whose_turn(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """A chore's sensor is the person, with the days around it."""
    state, about = shows(hass, "sensor.home_bins")
    assert state == "Sam Example"
    last_done = about.pop("last_done")
    assert last_done.isoformat() == "2026-12-09T19:00:00+00:00"
    assert {k: about[k] for k in ("due", "due_today", "late", "next", "last_done_by")} == {
        "due": "2026-12-16",
        "due_today": True,
        "late": False,
        "next": "Kim",
        "last_done_by": "Sam Example",
    }
    assert about["friendly_name"] == "Home Bins"
    state, about = shows(hass, "sensor.home_dishes")
    assert (state, about["due"], about["late"], about["last_done_by"]) == (
        "anyone",
        "2026-12-15",
        True,
        "Kim",
    )
    state, about = shows(hass, "sensor.home_attic")
    assert (state, about["due"], about["last_done"]) == ("unknown", None, None)
    assert hass.states.get("sensor.home_retired") is None


async def test_what_is_due(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """Late ones count, each person's their own."""
    state, about = shows(hass, "sensor.home_chores_due_today")
    assert state == "4"
    assert about["chores"] == [
        {"name": "Windows", "person": "Kim", "late": True},
        {"name": "Dishes", "person": None, "late": True},
        {"name": "Bins", "person": "Sam Example", "late": False},
        {"name": "Medicine", "person": "Kim", "late": False},
    ]
    assert shows(hass, "sensor.home_chores_due_today_kim")[0] == "2"


async def test_dinner(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """A recipe by its title, the rest in words."""
    state, about = shows(hass, "sensor.home_dinner_tonight")
    assert (state, about["cook"], about["servings"], about["note"]) == ("Lasagne", "Kim", 2, None)
    server.agenda = [server.meal("m1", "2026-12-16", "Out", kind="out")]
    server.say("meal_plan:updated")
    await later(1)
    assert shows(hass, "sensor.home_dinner_tonight")[0] == "eating_out"
    server.agenda = [
        server.meal("m1", "2026-12-16", "Lasagne", kind="leftovers", recipe="r1"),
        server.meal("m2", "2026-12-16", "Salad", recipe="r2"),
    ]
    server.say("meal_plan:updated")
    await later(1)
    assert shows(hass, "sensor.home_dinner_tonight")[0] == "Lasagne, Salad"
    server.agenda = []
    server.say("meal_plan:deleted")
    await later(1)
    assert shows(hass, "sensor.home_dinner_tonight")[0] == "nothing_planned"


async def test_money(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """Amounts carry the household's currency."""
    state, about = shows(hass, "sensor.home_balance_sam_example")
    assert (state, about["unit_of_measurement"]) == ("20.5", "EUR")
    assert about["friendly_name"] == "Home Balance: Sam Example"
    state, about = shows(hass, "sensor.home_spent_this_month")
    assert (state, about["last_reset"]) == ("40.0", "2026-12-01T00:00:00+01:00")
    state, about = shows(hass, "sensor.home_payments_to_confirm")
    assert (state, about["payments"]) == (
        "1",
        [{"payment_id": "s1", "from": "Kim", "to": "Sam Example", "amount": 10.0}],
    )


async def test_people_come_and_go(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """A new name is a new name, not a new sensor."""
    server.members[HOME] = [
        server.member(SAM, "Sam Example", "2026-01-01", False),
        server.member(KIM, "Kimberly", "2026-02-01", True),
        server.member("ash-id", "Ash", "2026-12-16", True),
    ]
    server.say("member:updated")
    await later(1)
    assert shows(hass, "sensor.home_balance_kim")[1]["friendly_name"] == "Home Balance: Kimberly"
    assert shows(hass, "sensor.home_balance_ash")[0] == "0.0"
    server.members[HOME].pop()
    server.say("member:left")
    await later(1)
    assert hass.states.get("sensor.home_balance_ash") is None


async def test_off_by_default(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """The date of every chore and tomorrow's dinner are there for who wants them."""
    registry = er.async_get(hass)
    off = {e.entity_id for e in registry.entities.values() if e.disabled_by}
    assert off == {
        "sensor.home_dinner_tomorrow",
        *(f"sensor.home_{c}_due" for c in ("bins", "dishes", "windows", "attic", "medicine")),
    }


async def test_switched_on(
    hass: HomeAssistant, entry: MockConfigEntry, home: HouseholdCoordinator
) -> None:
    """And they work once they are switched on."""
    registry = er.async_get(hass)
    for entity_id in ("sensor.home_dinner_tomorrow", "sensor.home_bins_due"):
        registry.async_update_entity(entity_id, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    state, about = shows(hass, "sensor.home_dinner_tomorrow")
    assert (state, about["note"]) == ("leftovers", "from today")
    state, about = shows(hass, "sensor.home_bins_due")
    assert (state, about["friendly_name"]) == ("2026-12-16", "Home Bins due")


async def press(hass: HomeAssistant, entity_id: str) -> None:
    """Press a button."""
    await hass.services.async_call(
        "button", "press", target={"entity_id": entity_id}, blocking=True
    )


async def test_the_button(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """It does the turn; a second press does not do next week's."""
    await press(hass, "button.home_bins_done")
    assert shows(hass, "sensor.home_bins")[0] == "Kim"
    with pytest.raises(ServiceValidationError, match="Bins was already done today"):
        await press(hass, "button.home_bins_done")
    await press(hass, "button.home_dishes_done")
    assert server.did("POST", "/chores/c2/complete")[0][3] == {}
    server.chores[HOME][0]["chore"]["name"] = "Recycling"
    server.say("chore:updated")
    await later(1)
    assert shows(hass, "button.home_bins_done")[1]["friendly_name"] == "Home Recycling done"


async def test_the_pinwall(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """A title is the first line."""
    for data in ({"message": "The dryer is done"}, {"message": "Done", "title": "Dryer"}):
        await hass.services.async_call(
            "notify",
            "send_message",
            data,
            target={"entity_id": "notify.home_pinwall"},
            blocking=True,
        )
    assert [call[2]["content"] for call in server.did("POST", "/pinwall/posts") if call[2]] == [
        "The dryer is done",
        "Dryer\nDone",
    ]


async def test_diagnostics(hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer) -> None:
    """They tell how things stand, and nothing about anyone."""
    home = await start(hass, entry)
    found = await async_get_config_entry_diagnostics(hass, entry)
    assert found["server"] == "https self-hosted"
    assert found["features"] == {"meal_plan_entries": True, "api_level": 4}
    one = found["households"][0]
    assert (one["live"], one["people"], one["may_write"]) == (True, 2, ["chores", "lists"])
    text = json.dumps(found)
    for secret in ("good", URL, HOME, "Home", "Sam", "Kim", "Groceries", "Butter", "Bins", "2050"):
        assert secret not in text
    home.async_set_update_error(ValueError("x"))
    found = await async_get_config_entry_diagnostics(hass, entry)
    assert found["households"][0]["last_error"] == "ValueError"
