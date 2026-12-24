"""What just happened."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant, callback
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import start
from .fake import KIM, SAM, FakeServer, Refusal

NOW = "2026-12-16T10:00:01"


@pytest.fixture
def fired(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Collect what event entities say."""
    found: list[dict[str, Any]] = []

    @callback
    def changed(event: Any) -> None:
        state, before = event.data["new_state"], event.data["old_state"]
        if state and state.domain == "event" and before and state.state != "unknown":
            about = dict(state.attributes)
            for key in ("event_types", "friendly_name"):
                about.pop(key)
            about["at"] = state.entity_id.removeprefix("event.home_")
            found.append(about)

    hass.bus.async_listen("state_changed", changed)
    return found


@pytest.mark.parametrize(
    ("kind", "more", "about"),
    [
        (
            "list_item_added",
            {"title": "Milk", "context": "Groceries", "entity": "l1"},
            {"at": "list_activity", "event_type": "item_added", "item": "Milk", "list_id": "l1"},
        ),
        (
            "chore_completed",
            {"title": "Bins", "entity": "c1"},
            {"at": "chore_activity", "event_type": "done", "chore": "Bins", "person": "Kim"},
        ),
        (
            "chore_rescheduled",
            {"title": "Bins", "entity": "c1", "due_at": "2026-12-17T23:30:00Z"},
            {"event_type": "moved", "due": "2026-12-18"},
        ),
        (
            "chore_handed_on",
            {"title": "Bins", "entity": "c1", "target_user_id": SAM},
            {"event_type": "handed_on", "to": "Sam Example"},
        ),
        (
            "meal_plan_created",
            {"entity": "m1", "context": "dinner"},
            {
                "at": "meal_activity",
                "event_type": "meal_planned",
                "meal": "Lasagne",
                "date": "2026-12-16",
                "slot": "dinner",
            },
        ),
        ("meal_plan_created", {"entity": "far"}, {"meal": None, "date": None}),
        ("recipe_added", {"title": "Soup"}, {"event_type": "recipe_added", "recipe": "Soup"}),
        (
            "expense_created",
            {"title": "Cheese", "entity": "e2", "entity_type": "expense"},
            {
                "at": "money_activity",
                "event_type": "expense_added",
                "description": "Cheese",
                "amount": 40.0,
                "currency": "EUR",
            },
        ),
        (
            "expense_edited",
            {
                "title": "Old",
                "entity": "e0",
                "entity_type": "expense",
                "change": {"changed": ["amount"], "amount_after": 500, "currency": "USD"},
            },
            {"amount": 5.0, "currency": "USD", "changed": ["amount"]},
        ),
        (
            "expense_deleted",
            {"title": "x", "entity": "e0", "entity_type": "expense", "amount": 0},
            {"event_type": "expense_deleted", "amount": None},
        ),
        (
            "settlement_sent",
            {
                "entity": "s1",
                "entity_type": "settlement",
                "amount": 1000,
                "currency": "EUR",
                "context": "to",
                "target_user_id": SAM,
            },
            {
                "event_type": "payment_sent",
                "from": "Kim",
                "to": "Sam Example",
                "amount": 10.0,
                "payment_id": "s1",
            },
        ),
        (
            "settlement_confirmed",
            {
                "entity": "s1",
                "entity_type": "settlement",
                "context": "from",
                "target_user_id": SAM,
            },
            {"from": "Sam Example", "to": "Kim"},
        ),
        (
            "pinwall_post_created",
            {"title": "Plumber"},
            {"at": "pinwall_activity", "note": "Plumber"},
        ),
        ("member_joined", {}, {"at": "household_activity", "event_type": "joined"}),
        ("member_left", {"who": "ash-id"}, {"event_type": "left", "person": "Ash"}),
        (
            "member_removed",
            {"target_user_id": "ash-id", "target_user_name": "Ash"},
            {"event_type": "removed", "person": "Ash", "by": "Kim"},
        ),
        (
            "member_away",
            {"context": "2026-12-20", "due_at": "2026-12-24T00:00:00Z"},
            {"event_type": "away", "from": "2026-12-20", "until": "2026-12-24"},
        ),
    ],
)
async def test_every_kind(
    hass: HomeAssistant,
    home: HouseholdCoordinator,
    server: FakeServer,
    later: Any,
    fired: list[dict[str, Any]],
    kind: str,
    more: dict[str, Any],
    about: dict[str, Any],
) -> None:
    """An automation learns who did what to what."""
    server.feed.append(server.news(kind, "n1", NOW, **more))
    server.feed.append(server.news("something_new", "n2", NOW))
    server.say("notification:created")
    server.say("list:updated")
    await later(1)
    assert len(fired) == 1
    assert about.items() <= fired[0].items()


async def test_once_and_in_order(
    hass: HomeAssistant,
    home: HouseholdCoordinator,
    server: FakeServer,
    later: Any,
    fired: list[dict[str, Any]],
) -> None:
    """Over several pages, each one once, the oldest first, nothing old."""
    for number in range(55):
        when = f"2026-12-16T09:{58 + number // 60}:{number % 60:02}"
        server.feed.append(
            server.news("list_item_added", f"n{number}", when, title=str(number), entity="l1")
        )
    server.feed.append(server.news("list_item_added", "history", "2026-12-16T08:00", entity="l1"))
    server.say("list:updated")
    await later(1, 400)
    assert [about["item"] for about in fired] == [str(number) for number in range(55)]
    server.say("list:updated")
    await later(1)
    assert len(fired) == 55


async def test_without_money(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    server: FakeServer,
    later: Any,
    fired: list[dict[str, Any]],
) -> None:
    """The feed names expenses to any token. An event does not."""
    server.scopes -= {"finance", "finance:write"}
    await start(hass, entry)
    server.feed.append(server.news("expense_created", "n1", NOW, title="Gift", entity="e2"))
    server.say("list:updated")
    await later(1)
    assert not fired
    assert hass.states.get("event.home_money_activity") is None


async def test_a_feed_that_fails(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """It takes nothing else down."""
    server.instead["GET /activity"] = Refusal(500, "oops")
    server.say("list:updated")
    await later(1)
    assert hass.states.get("event.home_list_activity").state == "unknown"
    assert hass.states.get("todo.home_groceries").state == "2"
    assert home.data.person(KIM) == "Kim"
