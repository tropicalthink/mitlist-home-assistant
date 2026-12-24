"""The actions."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DATE, ATTR_NAME
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .amounts import Line
from .api import Json, MitlistError
from .chores import async_move_chore, shown_turn
from .const import DOMAIN, Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .models import Chore
from .notify import async_pin
from .sensor import ChoreSensor
from .todo import ListTodo
from .words import SLOTS

HOUSEHOLD = "household"
MEALS = ("leftovers", "out")
CATEGORIES = (
    "groceries",
    "dining",
    "transport",
    "utilities",
    "household",
    "entertainment",
    "health",
    "other",
)

type Handler = Callable[[HouseholdCoordinator, ServiceCall], Coroutine[Any, Any, ServiceResponse]]


def _amount(value: Any) -> int:
    """Read an amount of money as cents."""
    cents = round(float(vol.Coerce(float)(value)) * 100)
    if cents <= 0:
        raise vol.Invalid("an amount is more than nothing")
    return cents


HOUSEHOLD_ACTIONS: dict[str, tuple[dict[Any, Any], SupportsResponse]] = {
    "create_list": (
        {
            vol.Required(ATTR_NAME): cv.string,
            vol.Optional("type", default="shopping"): vol.In(("shopping", "todo", "custom")),
        },
        SupportsResponse.NONE,
    ),
    "plan_meal": (
        {
            vol.Optional("recipe"): cv.string,
            vol.Optional("meal"): vol.In(MEALS),
            vol.Optional(ATTR_DATE): cv.date,
            vol.Optional("slot", default="dinner"): vol.In(SLOTS),
            vol.Optional("servings"): cv.positive_int,
            vol.Optional("cook"): cv.string,
            vol.Optional("note"): cv.string,
        },
        SupportsResponse.NONE,
    ),
    "get_recipes": ({vol.Optional("search"): cv.string}, SupportsResponse.ONLY),
    "add_expense": (
        {
            vol.Required("description"): cv.string,
            vol.Required("amount"): _amount,
            vol.Optional("paid_by"): cv.string,
            vol.Optional("split_between"): vol.All(cv.ensure_list, [cv.string]),
            vol.Optional("category", default="other"): vol.In(CATEGORIES),
            vol.Optional(ATTR_DATE): cv.date,
        },
        SupportsResponse.NONE,
    ),
    "record_payment": (
        {
            vol.Required("amount"): _amount,
            vol.Required("to"): cv.string,
            vol.Optional("from"): cv.string,
        },
        SupportsResponse.NONE,
    ),
    "answer_payment": (
        {
            vol.Required("payment_id"): cv.string,
            vol.Required("answer"): vol.In(("confirm", "decline")),
        },
        SupportsResponse.NONE,
    ),
    "pin_note": (
        {vol.Required("note"): cv.string, vol.Optional("remind_at"): cv.datetime},
        SupportsResponse.NONE,
    ),
    "set_away": (
        {vol.Optional("from"): cv.date, vol.Required("until"): cv.date},
        SupportsResponse.NONE,
    ),
    "end_away": ({}, SupportsResponse.NONE),
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    for name, (fields, response) in HOUSEHOLD_ACTIONS.items():
        hass.services.async_register(
            DOMAIN,
            name,
            _for_household(hass, HANDLERS[name]),
            schema=vol.Schema({vol.Optional(HOUSEHOLD): cv.string, **fields}),
            supports_response=response,
        )
    for name, domain, handler, schema in ENTITY_ACTIONS:
        async_register_platform_entity_service(
            hass, DOMAIN, name, entity_domain=domain, func=handler, schema=schema
        )


def _for_household(
    hass: HomeAssistant, handler: Handler
) -> Callable[[ServiceCall], Coroutine[Any, Any, ServiceResponse]]:
    async def handle(call: ServiceCall) -> ServiceResponse:
        coordinator = _household(hass, call.data.get(HOUSEHOLD))
        try:
            return await handler(coordinator, call)
        except MitlistError as err:
            raise coordinator.explain(err) from err

    return handle


def _household(hass: HomeAssistant, asked: str | None) -> HouseholdCoordinator:
    """Return the household of a device; the only one when none is named."""
    entries: list[MitlistConfigEntry] = hass.config_entries.async_entries(DOMAIN)
    households = {
        coordinator.household_id: coordinator
        for entry in entries
        if entry.state is ConfigEntryState.LOADED
        for coordinator in entry.runtime_data.households.values()
    }
    if asked is None:
        if len(households) == 1:
            return next(iter(households.values()))
        raise _invalid("which_household" if households else "not_loaded")
    device = dr.async_get(hass).async_get(asked)
    for domain, household_id in device.identifiers if device else ():
        if domain == DOMAIN and household_id in households:
            return households[household_id]
    raise _invalid("unknown_household")


def _invalid(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders=placeholders or None,
    )


def _person(coordinator: HouseholdCoordinator, name: str) -> str:
    """Find a person by their name, or by a first name only one of them has."""
    people = coordinator.data.people
    wanted = name.strip().casefold()
    for match in (str.casefold, lambda full: full.casefold().split(" ")[0]):
        found = [person for person, full in people.items() if match(full) == wanted]
        if len(found) == 1:
            return found[0]
    raise _invalid("unknown_person", name=name, people=", ".join(people.values()))


def _person_or_me(coordinator: HouseholdCoordinator, name: str | None) -> str:
    if name:
        return _person(coordinator, name)
    if coordinator.data.me is None:
        raise _invalid("who_are_you")
    return coordinator.data.me


async def _recipe(coordinator: HouseholdCoordinator, name: str) -> Json:
    """Find a recipe by its title, or by a part only one title has."""
    wanted = " ".join(name.split()).casefold()
    recipes = await coordinator.client.async_get_recipes(coordinator.household_id)
    exact = [r for r in recipes if r["title"].strip().casefold() == wanted]
    found = exact[:1] or [r for r in recipes if wanted in r["title"].casefold()]
    if len(found) == 1:
        return found[0]
    if not found:
        raise _invalid("unknown_recipe", name=name)
    raise _invalid(
        "which_recipe", name=name, recipes=", ".join(sorted(r["title"] for r in found)[:10])
    )


# What a household does


async def _create_list(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    await coordinator.async_do(
        "POST",
        "/lists",
        {
            "group_id": coordinator.household_id,
            "name": call.data[ATTR_NAME],
            "type": call.data["type"],
        },
        touches=[Area.LISTS],
    )


async def _plan_meal(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    name, meal = call.data.get("recipe"), call.data.get("meal")
    if (not name and not meal) or (name and meal == "out"):
        raise _invalid("which_meal")
    day: date = call.data.get(ATTR_DATE) or coordinator.data.today
    body: Json = {
        "group_id": coordinator.household_id,
        "date": day.isoformat(),
        "slot": call.data["slot"],
    }
    if name:
        recipe = await _recipe(coordinator, name)
        body["recipe_id"] = recipe["id"]
        body["servings"] = call.data.get("servings") or recipe.get("servings") or 1
    elif servings := call.data.get("servings"):
        body["servings"] = servings
    if cook := call.data.get("cook"):
        body["cook_user_id"] = _person(coordinator, cook)
    if meal or call.data.get("note"):
        if not coordinator.features.get("meal_plan_entries"):
            raise _invalid("old_server")
        body["kind"] = meal or "recipe"
        if note := call.data.get("note"):
            body["note"] = note
    await coordinator.async_do("POST", "/meal-plans", body, touches=[Area.AGENDA])


async def _get_recipes(coordinator: HouseholdCoordinator, call: ServiceCall) -> ServiceResponse:
    recipes = await coordinator.client.async_get_recipes(
        coordinator.household_id, call.data.get("search")
    )
    return {
        "recipes": [
            {
                "title": recipe["title"],
                "servings": recipe.get("servings") or None,
                "minutes": recipe.get("total_time")
                or (recipe.get("prep_time") or 0) + (recipe.get("cook_time") or 0)
                or None,
                "tags": recipe.get("tags") or [],
                "url": recipe.get("source_url") or None,
            }
            for recipe in recipes
        ]
    }


def _moment(coordinator: HouseholdCoordinator, day: date | None) -> str:
    """Return now, or noon of another day, as the household sees it."""
    now = dt_util.now(coordinator.household.zone)
    if day and day != now.date():
        now = datetime(day.year, day.month, day.day, 12, tzinfo=now.tzinfo)
    return now.isoformat()


async def _add_expense(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    amount: int = call.data["amount"]
    between = [_person(coordinator, name) for name in call.data.get("split_between") or ()]
    await coordinator.async_do(
        "POST",
        "/expenses",
        {
            "group_id": coordinator.household_id,
            "payer_id": _person_or_me(coordinator, call.data.get("paid_by")),
            "amount": amount,
            "base_amount": amount,
            "fx_rate": 1,
            "currency": coordinator.household.currency,
            "description": call.data["description"],
            "category": call.data["category"],
            "date": _moment(coordinator, call.data.get(ATTR_DATE)),
            "split_mode": "equal",
            "split_user_ids": list(dict.fromkeys(between)) or list(coordinator.data.people),
        },
        touches=[Area.MONEY],
    )


async def _record_payment(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    await coordinator.async_do(
        "POST",
        "/finance/settlements",
        {
            "group_id": coordinator.household_id,
            "from_user_id": _person_or_me(coordinator, call.data.get("from")),
            "to_user_id": _person(coordinator, call.data["to"]),
            "amount": call.data["amount"],
        },
        touches=[Area.MONEY],
    )


async def _answer_payment(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    await coordinator.async_do(
        "POST",
        f"/finance/settlements/{call.data['payment_id']}/{call.data['answer']}",
        {},
        touches=[Area.MONEY],
    )


async def _pin_note(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    remind_at: datetime | None = call.data.get("remind_at")
    await async_pin(
        coordinator, call.data["note"], dt_util.as_utc(remind_at).isoformat() if remind_at else None
    )


async def _set_away(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    first: date = call.data.get("from") or coordinator.data.today
    until: date = call.data["until"]
    if until < first:
        raise _invalid("away_backwards")
    await coordinator.async_do(
        "PUT",
        "/chores/away",
        {
            "group_id": coordinator.household_id,
            "starts_on": first.isoformat(),
            "ends_on": until.isoformat(),
        },
        # The stream says nothing about time away, so the feed is read here.
        touches=[Area.CHORES, Area.NEWS],
    )


async def _end_away(coordinator: HouseholdCoordinator, call: ServiceCall) -> None:
    await coordinator.async_do(
        "DELETE",
        "/chores/away",
        params={"group_id": coordinator.household_id},
        touches=[Area.CHORES],
    )


HANDLERS: dict[str, Handler] = {
    "create_list": _create_list,
    "plan_meal": _plan_meal,
    "get_recipes": _get_recipes,
    "add_expense": _add_expense,
    "record_payment": _record_payment,
    "answer_payment": _answer_payment,
    "pin_note": _pin_note,
    "set_away": _set_away,
    "end_away": _end_away,
}


# What is done to a list


def _a_list(entity: Entity) -> ListTodo:
    if not isinstance(entity, ListTodo):
        raise _invalid("not_a_list")
    return entity


async def _add_items(entity: Entity, call: ServiceCall) -> None:
    todo = _a_list(entity)
    lines = [todo.read_line(text) for text in call.data["items"] if text.strip()]
    if (quantity := call.data.get("quantity")) or call.data.get("unit"):
        lines = [Line(line.name, quantity or 1, call.data.get("unit", "")) for line in lines]
    await todo.async_add_lines(lines, call.data.get("note", ""))


async def _add_recipe_to_list(entity: Entity, call: ServiceCall) -> None:
    todo = _a_list(entity)
    coordinator = todo.coordinator
    try:
        recipe = await _recipe(coordinator, call.data["recipe"])
    except MitlistError as err:
        raise coordinator.explain(err) from err
    body: Json = {"list_id": todo.thing_id}
    path = "add-missing-to-list"
    if not call.data["only_missing"]:
        path = "add-to-list"
        if servings := call.data.get("servings"):
            body["servings"] = servings
    elif call.data.get("servings"):
        raise _invalid("missing_or_servings")
    await coordinator.async_do(
        "POST", f"/recipes/{recipe['id']}/{path}", body, lists=[todo.thing_id]
    )


async def _shop_for_meals(entity: Entity, call: ServiceCall) -> None:
    todo = _a_list(entity)
    coordinator = todo.coordinator
    first: date = call.data.get("from") or coordinator.data.today
    until = first + timedelta(days=call.data["days"] - 1)
    await coordinator.async_do(
        "POST",
        "/meal-plans/generate-shopping-list",
        {
            "group_id": coordinator.household_id,
            "from": first.isoformat(),
            "to": until.isoformat(),
            "list_id": todo.thing_id,
        },
        lists=[todo.thing_id],
    )


# What is done with a chore


def _a_chore(entity: Entity) -> tuple[HouseholdCoordinator, Chore]:
    if not isinstance(entity, ChoreSensor):
        raise _invalid("not_a_chore")
    return entity.coordinator, entity.chore


async def _skip_chore(entity: Entity, call: ServiceCall) -> None:
    coordinator, chore = _a_chore(entity)
    body = {"skip_reason": call.data["reason"]} if call.data.get("reason") else {}
    await coordinator.async_do(
        "POST",
        f"/chores/{chore.id}/skip",
        body,
        params={"assignment_id": shown_turn(chore).id},
        touches=[Area.CHORES],
    )


async def _move_chore(entity: Entity, call: ServiceCall) -> None:
    coordinator, chore = _a_chore(entity)
    name = call.data.get("person")
    if not name and ATTR_DATE not in call.data:
        raise _invalid("move_where")
    await async_move_chore(
        coordinator,
        chore,
        day=call.data.get(ATTR_DATE),
        person_id=_person(coordinator, name) if name else None,
    )


async def _add_chore_supplies(entity: Entity, call: ServiceCall) -> None:
    coordinator, chore = _a_chore(entity)
    target = er.async_get(coordinator.hass).async_get(call.data["list"])
    prefix = f"{coordinator.household_id}_{ListTodo.kind}_"
    if target is None or target.platform != DOMAIN or not target.unique_id.startswith(prefix):
        raise _invalid("not_a_list")
    list_id = target.unique_id.removeprefix(prefix)
    await coordinator.async_do(
        "POST", f"/chores/{chore.id}/add-supplies-to-list", {"list_id": list_id}, lists=[list_id]
    )


ENTITY_ACTIONS: tuple[tuple[str, str, Callable[..., Any], Any], ...] = (
    (
        "add_items",
        TODO_DOMAIN,
        _add_items,
        {
            vol.Required("items"): vol.All(cv.ensure_list, [cv.string]),
            vol.Optional("quantity"): vol.All(
                vol.Coerce(float), vol.Range(min=0, min_included=False)
            ),
            vol.Optional("unit"): cv.string,
            vol.Optional("note"): cv.string,
        },
    ),
    (
        "add_recipe_to_list",
        TODO_DOMAIN,
        _add_recipe_to_list,
        {
            vol.Required("recipe"): cv.string,
            vol.Optional("servings"): cv.positive_int,
            vol.Optional("only_missing", default=False): cv.boolean,
        },
    ),
    (
        "shop_for_meals",
        TODO_DOMAIN,
        _shop_for_meals,
        {
            vol.Optional("from"): cv.date,
            vol.Optional("days", default=7): vol.All(vol.Coerce(int), vol.Range(min=1, max=31)),
        },
    ),
    ("skip_chore", SENSOR_DOMAIN, _skip_chore, {vol.Optional("reason"): cv.string}),
    (
        "move_chore",
        SENSOR_DOMAIN,
        _move_chore,
        {vol.Optional(ATTR_DATE): cv.date, vol.Optional("person"): cv.string},
    ),
    (
        "add_chore_supplies",
        SENSOR_DOMAIN,
        _add_chore_supplies,
        {vol.Required("list"): cv.entity_id},
    ),
)
