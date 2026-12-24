"""Focused contracts against the installed Home Assistant entity APIs."""

# ruff: noqa: I001

from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("homeassistant")

from homeassistant.components.sensor import SensorEntity
from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
)

from custom_components.mitlist import (
    _action_payload,
    _find_group_id,
    _service_path,
)
from custom_components.mitlist.sensor import (
    MitlistConnectionSensor,
    MitlistCountSensor,
)
from custom_components.mitlist.config_flow import MitlistConfigFlow
from custom_components.mitlist.todo import (
    MitlistChoresTodo,
    _item_changes,
    _list_item_description,
)


class _Coordinator(SimpleNamespace):
    last_update_success = True


def _coordinator() -> _Coordinator:
    group_id = "group-1"
    return _Coordinator(
        entry=SimpleNamespace(entry_id="entry-1"),
        group_ids=[group_id],
        connection_state="connected",
        data={
            group_id: {
                "group": {"id": group_id, "name": "Home"},
                "lists": [{"id": "list-1", "items": []}],
                "chores": [
                    {
                        "chore": {"id": "chore-1", "name": "Kitchen"},
                        "pending_assignment": {"due_date": "2026-08-17T08:00:00Z"},
                        "due_status": "due_today",
                    },
                    {
                        "chore": {"id": "chore-future", "name": "Windows"},
                        "pending_assignment": None,
                        "due_status": "not_due",
                    },
                ],
            }
        },
    )


def test_entities_use_native_home_assistant_platform_bases() -> None:
    assert issubclass(MitlistConnectionSensor, SensorEntity)
    assert issubclass(MitlistCountSensor, SensorEntity)
    assert issubclass(MitlistChoresTodo, TodoListEntity)


def test_nested_current_chore_is_resolved_and_only_pending_is_exposed() -> None:
    coordinator = _coordinator()
    assert _find_group_id(coordinator, "chore-1") == "group-1"
    entity = MitlistChoresTodo(coordinator, "group-1")
    assert [item.uid for item in entity.todo_items] == ["chore-1"]
    assert entity.todo_items[0].status is TodoItemStatus.NEEDS_ACTION


def test_service_dates_are_normalized_for_go_time_fields() -> None:
    coordinator = _coordinator()
    assert _action_payload(
        "reschedule_chore",
        {"chore_id": "chore-1", "due_date": "2026-08-17"},
        coordinator,
    ) == {"due_date": "2026-08-17T00:00:00Z"}


OAT = {
    "id": "i",
    "name": "Oat drink",
    "quantity": 2,
    "unit": "l",
    "note": "the blue one",
    "checked": False,
}


def _as_shown(**changed) -> TodoItem:
    shown = {
        "uid": "i",
        "summary": OAT["name"],
        "status": TodoItemStatus.NEEDS_ACTION,
        "description": _list_item_description(OAT),
    }
    return TodoItem(**{**shown, **changed})


def test_ticking_an_item_leaves_its_note_alone() -> None:
    assert _as_shown().description == "2 l · the blue one"
    assert _item_changes(OAT, _as_shown()) == {}
    assert _item_changes(OAT, _as_shown(status=TodoItemStatus.COMPLETED)) == {
        "checked": True
    }


@pytest.mark.parametrize(
    ("typed", "note"),
    [
        ("2 l · the red one", "the red one"),
        ("the red one", "the red one"),
        ("2 l", ""),
        (None, ""),
    ],
)
def test_an_edited_note_is_saved_without_the_amount(typed, note) -> None:
    assert _item_changes(OAT, _as_shown(description=typed)) == {"note": note}


@pytest.mark.parametrize(
    "key", ["pinwall", "finance_reimbursements", "groceries_known", "lists"]
)
@pytest.mark.parametrize("nothing", [None, [], {}])
def test_counts_are_zero_where_the_server_has_nothing(key, nothing) -> None:
    coordinator = _coordinator()
    source = key.split("_", maxsplit=1)[0]
    coordinator.data["group-1"][source] = nothing
    assert MitlistCountSensor(coordinator, "group-1", key).native_value == 0


def test_the_options_page_opens() -> None:
    assert MitlistConfigFlow.async_get_options_flow(SimpleNamespace()) is not None


@pytest.mark.parametrize(
    ("service", "data", "path"),
    [
        ("reschedule_chore", {"chore_id": "c"}, "chores/c/pending"),
        ("add_recipe_to_list", {"recipe_id": "r"}, "recipes/r/add-to-list"),
        ("create_expense", {}, "expenses"),
        ("confirm_settlement", {"settlement_id": "s"}, "finance/settlements/s/confirm"),
        ("mark_all_notifications_read", {}, "notifications/read-all"),
    ],
)
def test_an_action_needs_only_its_own_fields(service, data, path) -> None:
    assert _service_path(service, data) == path
