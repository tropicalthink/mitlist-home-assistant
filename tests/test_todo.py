"""To-do lists."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import start
from .fake import FakeServer, Refusal, lost

GROCERIES, CHORES = "todo.home_groceries", "todo.home_chores"


async def lines(hass: HomeAssistant, entity_id: str) -> list[dict[str, Any]]:
    """Return what a list shows."""
    answer = await hass.services.async_call(
        "todo",
        "get_items",
        {"status": ["needs_action", "completed"]},
        target={"entity_id": entity_id},
        blocking=True,
        return_response=True,
    )
    return answer[entity_id]["items"]


async def do(hass: HomeAssistant, action: str, entity_id: str, **data: Any) -> None:
    """Do something to a list."""
    await hass.services.async_call(
        "todo", action, data, target={"entity_id": entity_id}, blocking=True
    )


async def move(hass: HomeAssistant, entity_id: str, uid: str, after: str | None) -> None:
    """Drag a line."""
    await (
        hass.data["entity_components"]["todo"]
        .get_entity(entity_id)
        .async_move_todo_item(uid, after)
    )


async def test_a_list(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """The lines stand in order with their amounts."""
    assert hass.states.get(GROCERIES).state == "2"
    assert hass.states.get("todo.home_old") is None
    assert [
        (i["summary"], i["status"], i.get("description")) for i in await lines(hass, GROCERIES)
    ] == [
        ("Butter", "needs_action", None),
        ("Oats", "needs_action", "1.5 kg\nthe big ones"),
        ("Tea", "completed", None),
    ]
    hass.config.language = "de"
    assert (await lines(hass, GROCERIES))[1]["description"].startswith("1,5 kg")


async def test_adding(hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer) -> None:
    """An amount in the words, or below them, is an amount on a shopping list."""
    await do(hass, "add_item", GROCERIES, item="2 l milk")
    assert server.did()[-1][:3] == (
        "POST",
        "/lists/l1/items/add",
        {"name": "milk", "amount": 2, "unit": "l"},
    )
    await do(hass, "add_item", GROCERIES, item="Cheese", description="200 g\nmild")
    assert server.did()[-1][2] == {"name": "Cheese", "amount": 200, "unit": "g", "note": "mild"}
    await do(hass, "add_item", "todo.home_repairs", item="2 l paint")
    assert server.did()[-1][:3] == (
        "POST",
        "/lists/l2/items",
        {"name": "2 l paint", "quantity": 1},
    )
    assert hass.states.get("todo.home_repairs").state == "1"


async def test_changing(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """Only what is different is sent."""

    async def change(item: str, **data: Any) -> dict[str, Any] | None:
        await do(hass, "update_item", GROCERIES, item=item, **data)
        return server.did()[-1][2]

    assert await change("Butter", status="completed") == {"checked": True}
    assert await change("Butter", status="needs_action") == {"checked": False}
    assert await change("Butter", rename="3 margarines") == {
        "name": "margarines",
        "quantity": 3,
        "unit": "",
    }
    assert await change("margarines", rename="Butter") == {"name": "Butter"}
    assert await change("Oats", description="1.5 kg\nany") == {"note": "any"}
    assert await change("Oats", description="2 kg\nany") == {"quantity": 2, "unit": "kg"}
    assert await change("Oats", description="") == {"note": "", "quantity": 1, "unit": ""}
    before = len(server.did())
    await do(hass, "update_item", GROCERIES, item="Butter", rename="Butter")
    assert len(server.did()) == before


async def test_a_line_that_is_gone(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """A dialog left open does not bring a line back."""
    todo = hass.data["entity_components"]["todo"].get_entity(GROCERIES)
    line = todo.todo_items[0]
    line.uid = "gone"
    with pytest.raises(ServiceValidationError, match="no longer on the list"):
        await todo.async_update_todo_item(line)


async def test_removing(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """Somebody else may have been faster; a refusal is told."""
    server.items["l1"].pop(0)
    await do(hass, "remove_item", GROCERIES, item=["Butter", "Oats"])
    assert [i["summary"] for i in await lines(hass, GROCERIES)] == ["Tea"]
    server.instead["DELETE /lists"] = Refusal(400, "no")
    with pytest.raises(HomeAssistantError, match="mitlist said no: no"):
        await do(hass, "remove_item", GROCERIES, item="Tea")


async def test_moving(hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer) -> None:
    """The whole order is sent."""
    await move(hass, GROCERIES, "l1-1", "l1-2")
    assert server.did()[-1][2] == {"item_ids": ["l1-2", "l1-1", "l1-3"]}
    await move(hass, GROCERIES, "l1-3", None)
    assert [i["summary"] for i in await lines(hass, GROCERIES)] == ["Tea", "Oats", "Butter"]


async def test_renamed_and_deleted_lists(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """The entity follows, by its name and by the name Assist knows."""
    registry = er.async_get(hass)
    assert "Groceries" in registry.async_get(GROCERIES).aliases
    server.lists[0]["name"] = "Food"
    server.say("list:updated", {"list_id": "l1"})
    await later(1)
    assert hass.states.get(GROCERIES).attributes["friendly_name"] == "Home Food"
    known = registry.async_get(GROCERIES)
    assert (known.original_name, "Food" in known.aliases, "Groceries" in known.aliases) == (
        "Food",
        True,
        False,
    )
    # Somebody who took the name away does not get it back.
    registry.async_update_entity(GROCERIES, aliases=type(known.aliases)([]))
    server.lists[0]["name"] = "Shopping"
    server.say("list:updated", {"list_id": "l1"})
    await later(1)
    assert not registry.async_get(GROCERIES).aliases
    del server.lists[0]
    server.say("list:deleted", {"list_id": "l1"})
    await later(1)
    assert registry.async_get(GROCERIES) is None


async def test_a_list_gone_between_two_reads(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """Reading a list's lines can find that there is no list."""
    del server.items["l2"]
    server.say("list:item_created", {"list_id": "l2"})
    await later(1)
    assert hass.states.get("todo.home_repairs") is None
    server.say("list:updated", {"list_id": "l2"})
    await later(1)
    assert hass.states.get("todo.home_repairs") is None
    todo = hass.data["entity_components"]["todo"].get_entity(GROCERIES)
    todo.thing_id = "l2"
    assert todo.todo_items is None


async def test_chores(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """Every open turn by its day, with its person; an hourly one by its hour."""
    shown = [(i["summary"], i.get("due"), i.get("description")) for i in await lines(hass, CHORES)]
    assert shown == [
        ("Windows", "2026-12-01", "Kim"),
        ("Dishes", "2026-12-15", None),
        ("Medicine", "2026-12-16T16:30:00+01:00", "Kim"),
        ("Bins", "2026-12-16", "Sam Example\nThe brown one"),
    ]


async def test_doing_a_chore(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """It stays ticked for the day, and can be taken back."""
    await do(hass, "update_item", CHORES, item="Bins", status="completed")
    assert server.calls[-3][:2] == ("POST", "/chores/c1/complete")
    assert server.calls[-3][3] == {"assignment_id": "t1"}
    bins = [i for i in await lines(hass, CHORES) if i["summary"] == "Bins"]
    assert [(i["uid"], i["status"]) for i in bins] == [("t1", "completed")]
    await do(hass, "update_item", CHORES, item="Bins", status="needs_action")
    assert ("POST", "/chores/c1/undo") in [c[:2] for c in server.calls]
    # Somebody was faster: that is no error. Anything else is.
    server.instead["POST /chores/c3/complete"] = Refusal(409, "not pending")
    await do(hass, "update_item", CHORES, item="Windows", status="completed")
    server.instead["POST /chores/c3/complete"] = Refusal(400, "no")
    with pytest.raises(HomeAssistantError, match="said no"):
        await do(hass, "update_item", CHORES, item="Windows", status="completed")
    server.down = lost()
    with pytest.raises(HomeAssistantError, match="does not answer"):
        await do(hass, "update_item", CHORES, item="Windows", status="completed")


async def test_moving_a_chore(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """A turn keeps its time of day; today it is due by the end when that has passed."""
    await do(hass, "update_item", CHORES, item="Bins", due_date="2026-12-18")
    assert server.did()[-1][:3] == (
        "PATCH",
        "/chores/c1/pending",
        {"due_date": "2026-12-18T19:00:00+01:00"},
    )
    await do(hass, "update_item", CHORES, item="Windows", due_date="2026-12-16")
    assert server.did()[-1][2] == {"due_date": "2026-12-16T23:59:59+01:00"}
    await do(hass, "update_item", CHORES, item="Medicine", due_date="2026-12-17")
    assert server.did()[-1][2] == {"due_date": "2026-12-17T16:30:00+01:00"}
    before = len(server.did())
    await do(hass, "update_item", CHORES, item="Medicine", due_date="2026-12-16")
    assert len(server.did()) == before
    with pytest.raises(ServiceValidationError, match="a day that is over"):
        await do(hass, "update_item", CHORES, item="Bins", due_date="2026-12-15")
    with pytest.raises(ServiceValidationError, match="nobody"):
        await do(hass, "update_item", CHORES, item="Dishes", due_date="2026-12-18")
    for change in ({"rename": "Bin"}, {"description": "Sam Example"}):
        with pytest.raises(ServiceValidationError, match="name and notes in mitlist"):
            await do(hass, "update_item", CHORES, item="Bins", **change)
    todo = hass.data["entity_components"]["todo"].get_entity(CHORES)
    line = todo.todo_items[0]
    line.uid = "gone"
    with pytest.raises(ServiceValidationError, match="turn is over"):
        await todo.async_update_todo_item(line)


async def test_a_chore_in_the_dialog(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """Home Assistant's dialog sends every field back, changed or not."""
    bins = {"item": "t1", "rename": "Bins", "description": "Sam Example\nThe brown one"}
    await do(hass, "update_item", CHORES, **bins, due_date="2026-12-16", status="needs_action")
    pills = {"item": "Medicine", "rename": "Medicine", "description": "Kim"}
    await do(hass, "update_item", CHORES, **pills, due_datetime="2026-12-16T15:30:00Z")
    assert not server.did()
    await do(hass, "update_item", CHORES, **bins, due_date="2026-12-18")
    assert server.did()[-1][2] == {"due_date": "2026-12-18T19:00:00+01:00"}
    await do(hass, "update_item", CHORES, **pills, due_datetime="2026-12-16T18:00:00Z")
    assert server.did()[-1][2] == {"due_date": "2026-12-16T19:00:00+01:00"}


async def test_a_token_that_only_reads(
    hass: HomeAssistant, server: FakeServer, entry: MockConfigEntry
) -> None:
    """What is not allowed is not offered."""
    server.scopes -= {"lists:write", "chores:write", "pinwall:write"}
    await start(hass, entry)
    for entity_id in (GROCERIES, CHORES):
        assert hass.states.get(entity_id).attributes.get("supported_features", 0) == 0
    assert not hass.states.async_all(("button", "notify"))
    assert hass.states.get("sensor.home_bins").state == "Sam Example"
