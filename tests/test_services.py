"""The actions."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
import voluptuous as vol

from custom_components.mitlist.const import CONF_HOUSEHOLDS, DOMAIN
from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import start
from .fake import CABIN, HOME, KIM, SAM, FakeServer, Refusal, lost

GROCERIES, BINS = "todo.home_groceries", "sensor.home_bins"


async def do(hass: HomeAssistant, action: str, on: str | None = None, **data: Any) -> Any:
    """Call an action."""
    return await hass.services.async_call(
        DOMAIN,
        action,
        data,
        target={"entity_id": on} if on else None,
        blocking=True,
        return_response=action == "get_recipes",
    )


@pytest.mark.parametrize(
    ("action", "on", "data", "sent"),
    [
        (
            "add_items",
            GROCERIES,
            {"items": "3 lemons"},
            ("POST", "/lists/l1/items/add", {"name": "lemons", "amount": 3}),
        ),
        (
            "add_items",
            GROCERIES,
            {"items": ["Tea", " "], "quantity": 2, "unit": "packs", "note": "green"},
            (
                "POST",
                "/lists/l1/items/add",
                {"name": "Tea", "amount": 2, "unit": "packs", "note": "green"},
            ),
        ),
        (
            "create_list",
            None,
            {"name": "Party"},
            ("POST", "/lists", {"group_id": HOME, "name": "Party", "type": "shopping"}),
        ),
        (
            "add_recipe_to_list",
            GROCERIES,
            {"recipe": "lasagne", "servings": 2},
            ("POST", "/recipes/r1/add-to-list", {"list_id": "l1", "servings": 2}),
        ),
        (
            "add_recipe_to_list",
            GROCERIES,
            {"recipe": "Lasagne"},
            ("POST", "/recipes/r1/add-to-list", {"list_id": "l1"}),
        ),
        (
            "add_recipe_to_list",
            GROCERIES,
            {"recipe": "pea", "only_missing": True},
            ("POST", "/recipes/r2/add-missing-to-list", {"list_id": "l1"}),
        ),
        (
            "shop_for_meals",
            GROCERIES,
            {},
            (
                "POST",
                "/meal-plans/generate-shopping-list",
                {"group_id": HOME, "from": "2026-12-16", "to": "2026-12-22", "list_id": "l1"},
            ),
        ),
        (
            "skip_chore",
            BINS,
            {"reason": "Holiday"},
            ("POST", "/chores/c1/skip", {"skip_reason": "Holiday"}),
        ),
        (
            "move_chore",
            BINS,
            {"person": "kim", "date": "2026-12-18"},
            (
                "PATCH",
                "/chores/c1/pending",
                {"due_date": "2026-12-18T19:00:00+01:00", "assignee_id": KIM},
            ),
        ),
        (
            "add_chore_supplies",
            BINS,
            {"list": GROCERIES},
            ("POST", "/chores/c1/add-supplies-to-list", {"list_id": "l1"}),
        ),
        (
            "plan_meal",
            None,
            {"recipe": "Lasagne", "cook": "Kim"},
            (
                "POST",
                "/meal-plans",
                {
                    "group_id": HOME,
                    "date": "2026-12-16",
                    "slot": "dinner",
                    "recipe_id": "r1",
                    "servings": 4,
                    "cook_user_id": KIM,
                },
            ),
        ),
        (
            "plan_meal",
            None,
            {"meal": "out", "date": "2026-12-18", "slot": "lunch", "servings": 3, "note": "Pizza"},
            (
                "POST",
                "/meal-plans",
                {
                    "group_id": HOME,
                    "date": "2026-12-18",
                    "slot": "lunch",
                    "servings": 3,
                    "kind": "out",
                    "note": "Pizza",
                },
            ),
        ),
        (
            "add_expense",
            None,
            {"description": "Cheese", "amount": "12.5"},
            (
                "POST",
                "/expenses",
                {
                    "group_id": HOME,
                    "payer_id": SAM,
                    "amount": 1250,
                    "base_amount": 1250,
                    "fx_rate": 1,
                    "currency": "EUR",
                    "description": "Cheese",
                    "category": "other",
                    "date": "2026-12-16T11:00:00+01:00",
                    "split_mode": "equal",
                    "split_user_ids": [SAM, KIM],
                },
            ),
        ),
        (
            "add_expense",
            None,
            {
                "description": "Gift",
                "amount": 20,
                "paid_by": "Kim",
                "split_between": ["Kim", "kim"],
                "category": "household",
                "date": "2026-12-14",
            },
            (
                "POST",
                "/expenses",
                {
                    "group_id": HOME,
                    "payer_id": KIM,
                    "amount": 2000,
                    "base_amount": 2000,
                    "fx_rate": 1,
                    "currency": "EUR",
                    "description": "Gift",
                    "category": "household",
                    "date": "2026-12-14T12:00:00+01:00",
                    "split_mode": "equal",
                    "split_user_ids": [KIM],
                },
            ),
        ),
        (
            "record_payment",
            None,
            {"amount": 5, "to": "Kim"},
            (
                "POST",
                "/finance/settlements",
                {"group_id": HOME, "from_user_id": SAM, "to_user_id": KIM, "amount": 500},
            ),
        ),
        (
            "pin_note",
            None,
            {"note": "Plumber", "remind_at": "2026-12-17 09:00:00"},
            (
                "POST",
                "/pinwall/posts",
                {
                    "group_id": HOME,
                    "content": "Plumber",
                    "remind_at": "2026-12-17T08:00:00+00:00",
                },
            ),
        ),
        (
            "set_away",
            None,
            {"until": "2026-12-20"},
            (
                "PUT",
                "/chores/away",
                {"group_id": HOME, "starts_on": "2026-12-16", "ends_on": "2026-12-20"},
            ),
        ),
    ],
)
async def test_what_is_sent(
    hass: HomeAssistant,
    home: HouseholdCoordinator,
    server: FakeServer,
    action: str,
    on: str | None,
    data: dict[str, Any],
    sent: tuple[str, str, dict[str, Any]],
) -> None:
    """Names, days and defaults become what the server wants."""
    await do(hass, action, on, **data)
    assert server.did()[-1][:3] == sent


async def test_without_a_body(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """Some things need nothing said."""
    server.feed = []
    await do(hass, "answer_payment", payment_id="s1", answer="decline")
    assert server.did("POST", "/finance/settlements/s1/decline")
    await do(hass, "end_away")
    assert server.did("DELETE", "/chores/away")[0][3] == {"group_id": HOME}
    await do(hass, "skip_chore", BINS)
    assert server.did("POST", "/chores/c1/skip")[0][3] == {"assignment_id": "t1"}


async def test_recipes(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """They come back as data."""
    assert await do(hass, "get_recipes", search="soup") == {
        "recipes": [
            {"title": "Pea soup", "servings": 4, "minutes": 25, "tags": [], "url": None},
            {
                "title": "Fish soup",
                "servings": None,
                "minutes": None,
                "tags": [],
                "url": "https://x.example",
            },
        ]
    }


@pytest.mark.parametrize(
    ("action", "on", "data", "says"),
    [
        ("plan_meal", None, {}, "Choose a recipe"),
        ("plan_meal", None, {"recipe": "Lasagne", "meal": "out"}, "Choose a recipe"),
        ("plan_meal", None, {"recipe": "Tiramisu"}, "no recipe called Tiramisu"),
        ("plan_meal", None, {"recipe": "soup"}, "could be: Fish soup, Pea soup"),
        ("plan_meal", None, {"recipe": "pea", "cook": "Bob"}, "There are: Sam Example, Kim"),
        ("set_away", None, {"from": "2026-12-20", "until": "2026-12-19"}, "before the first"),
        ("move_chore", BINS, {}, "Say which day"),
        ("move_chore", "sensor.home_dishes", {"person": "Kim"}, "nobody"),
        ("skip_chore", "sensor.home_dishes", {}, "nobody"),
        ("skip_chore", "sensor.home_dinner_tonight", {}, "sensor of a chore"),
        ("add_items", "todo.home_chores", {"items": "x"}, "mitlist list"),
        ("add_chore_supplies", BINS, {"list": "todo.home_chores"}, "mitlist list"),
        ("add_chore_supplies", BINS, {"list": "todo.nothing"}, "mitlist list"),
        (
            "add_recipe_to_list",
            GROCERIES,
            {"recipe": "pea", "only_missing": True, "servings": 2},
            "own servings",
        ),
        ("create_list", None, {"name": "x", "household": "nothing"}, "not a mitlist household"),
    ],
)
async def test_mistakes(
    hass: HomeAssistant,
    home: HouseholdCoordinator,
    server: FakeServer,
    action: str,
    on: str | None,
    data: dict[str, Any],
    says: str,
) -> None:
    """They are explained, and nothing is sent."""
    with pytest.raises(ServiceValidationError, match=says):
        await do(hass, action, on, **data)
    assert not server.did()


async def test_no_money(hass: HomeAssistant, home: HouseholdCoordinator) -> None:
    """Nothing is no amount."""
    with pytest.raises(vol.Invalid):
        await do(hass, "add_expense", description="x", amount=0)


async def test_an_old_server(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer
) -> None:
    """What it would refuse is not sent."""
    server.features = {}
    for member in server.members[HOME]:
        del member["can_remove"]
    server.chores[HOME] = []
    await start(hass, entry)
    with pytest.raises(ServiceValidationError, match="too old"):
        await do(hass, "plan_meal", meal="leftovers")
    with pytest.raises(ServiceValidationError, match="Name the person"):
        await do(hass, "add_expense", description="x", amount=1)
    await do(hass, "add_expense", description="x", amount=1, paid_by="Sam")
    assert server.did()[-1][2]["payer_id"] == SAM


async def test_which_household(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer
) -> None:
    """With two, one has to be named; its currency is used."""
    await async_setup_component(hass, DOMAIN, {})
    server.covered = [HOME, CABIN]
    await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ServiceValidationError, match="not connected"):
        await do(hass, "end_away")
    hass.config_entries.async_update_entry(entry, options={CONF_HOUSEHOLDS: [HOME, CABIN]})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError, match="more than one household"):
        await do(hass, "end_away")
    cabin = next(
        device
        for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
        if (DOMAIN, CABIN) in device.identifiers
    )
    await do(hass, "add_expense", household=cabin.id, description="Wood", amount=9)
    assert server.did()[-1][2]["currency"] == "USD"


async def test_nobody_answers(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """Looking something up can fail as well."""
    server.instead["GET /recipes"] = Refusal(400, "no")
    with pytest.raises(HomeAssistantError, match="said no"):
        await do(hass, "get_recipes")
    server.down = lost()
    with pytest.raises(HomeAssistantError, match="does not answer"):
        await do(hass, "add_recipe_to_list", GROCERIES, recipe="Lasagne")
