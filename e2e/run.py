"""Run the integration in a real Home Assistant core against a real mitlist server.

    uv run --with-requirements requirements_test.txt python -m e2e.run

It needs Docker, makes a server, a database and two households of its own, and
takes all of it away again. It ends with 1 when something was not as expected.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
import json
import logging
from pathlib import Path
import re
import sys
import tempfile
import time
import traceback
from typing import Any
from zoneinfo import ZoneInfo

from homeassistant import loader
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    frame,
    issue_registry as ir,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import parse_yaml
from pytest_homeassistant_custom_component.common import async_test_home_assistant

from . import server
from .server import MONEY_SCOPES, READ_SCOPES, WRITE_SCOPES, Person

ROOT = Path(__file__).parent.parent
EAST = "Pacific/Auckland"
WEST = "America/Los_Angeles"

failures: list[str] = []


def check(what: str, holds: object, seen: object = "") -> None:
    """Say whether something is as it should be."""
    print(
        f"  {'ok  ' if holds else 'FAIL'} {what}{'' if holds else f'   saw: {seen!r}'}", flush=True
    )
    if not holds:
        failures.append(what)


async def soon(what: str, holds: Callable[[], Any], seconds: float = 10) -> float:
    """Check that something comes true, and return how long it took."""
    start = time.monotonic()
    value: Any = None
    while (took := time.monotonic() - start) < seconds:
        value = holds()
        if isinstance(value, Awaitable):
            value = await value
        if value:
            check(f"{what} ({took:.1f} s)", True)
            return took
        await asyncio.sleep(0.1)
    check(what, False, value)
    return seconds


def title(text: str) -> None:
    """Start a chapter."""
    print(f"\n{text}", flush=True)


class House:
    """A Home Assistant with mitlist in it, and the people outside."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Remember what happens."""
        self.hass = hass
        self.requests: Counter[str] = Counter()
        self.events: list[tuple[str, dict[str, Any]]] = []
        hass.bus.async_listen("state_changed", self._changed)

    def _changed(self, event: Event[Any]) -> None:
        new, old = event.data["new_state"], event.data["old_state"]
        if (
            new
            and new.domain == "event"
            and new.state not in ("unknown", "unavailable")
            and old
            and old.state not in ("unavailable", new.state)
        ):
            self.events.append((new.entity_id, dict(new.attributes)))

    def happened(self, entity: str, kind: str, **about: Any) -> bool:
        """Return whether an event entity fired like this."""
        return any(
            entity_id == f"event.{entity}"
            and seen["event_type"] == kind
            and all(seen.get(key) == value for key, value in about.items())
            for entity_id, seen in self.events
        )

    def state(self, entity_id: str) -> str | None:
        """Return a state."""
        found = self.hass.states.get(entity_id)
        return found.state if found else None

    def attribute(self, entity_id: str, name: str) -> Any:
        """Return an attribute."""
        found = self.hass.states.get(entity_id)
        return found.attributes.get(name) if found else None

    async def do(self, action: str, target: str | None = None, **data: Any) -> Any:
        """Call an action, with its answer when it has one."""
        domain, name = action.split(".")
        answers = self.hass.services.supports_response(domain, name) != "none"
        return await self.hass.services.async_call(
            domain,
            name,
            data,
            blocking=True,
            target={"entity_id": target} if target else None,
            return_response=answers,
        )

    async def refused(
        self, what: str, key: str, action: str, target: str | None = None, **data: Any
    ) -> None:
        """Check that an action is refused with the right words."""
        try:
            await self.do(action, target, **data)
        except HomeAssistantError as err:
            check(f"{what}: “{err}”", err.translation_key == key, err.translation_key)
        else:
            check(what, False, "it was accepted")

    async def lines(self, entity_id: str) -> list[dict[str, Any]]:
        """Return a to-do list's lines."""
        answer = await self.do("todo.get_items", entity_id, status=["needs_action", "completed"])
        return answer[entity_id]["items"]

    async def names(self, entity_id: str) -> list[str]:
        """Return the open lines."""
        return [i["summary"] for i in await self.lines(entity_id) if i["status"] == "needs_action"]

    async def calendar(
        self, entity_id: str, first: datetime, last: datetime
    ) -> list[dict[str, Any]]:
        """Return a calendar's events."""
        answer = await self.do(
            "calendar.get_events",
            entity_id,
            start_date_time=first.isoformat(),
            end_date_time=last.isoformat(),
        )
        return answer[entity_id]["events"]


@asynccontextmanager
async def home_assistant() -> AsyncIterator[HomeAssistant]:
    """A core that loads the integration of this repository."""
    with tempfile.TemporaryDirectory() as config:
        (Path(config) / "custom_components").symlink_to(ROOT / "custom_components")
        async with async_test_home_assistant(config_dir=config) as hass:
            hass.data.pop(loader.DATA_CUSTOM_COMPONENTS, None)
            await hass.config.async_set_time_zone("Europe/Berlin")
            hass.config.language = "en"
            frame.async_setup(hass)
            for component in ("homeassistant", "network", "conversation"):
                check(f"{component} is set up", await async_setup_component(hass, component, {}))
            await hass.async_start()
            try:
                yield hass
            finally:
                await hass.async_stop(force=True)


async def connect(
    hass: HomeAssistant, token: str, households: list[str] | None = None
) -> ConfigEntry:
    """Go through the dialog a person sees."""
    flow = await hass.config_entries.flow.async_init(
        "mitlist",
        context={"source": "user"},
        data={"url": server.URL, "token": token, "verify_ssl": True},
    )
    if flow["type"] == "form" and flow["step_id"] == "households":
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"households": households}
        )
    check(f"connected: {flow.get('title')}", flow["type"] == "create_entry", flow)
    return flow["result"]


def today_in(zone: str) -> date:
    """Return the day it is somewhere."""
    return datetime.now(ZoneInfo(zone)).date()


def noon(day: date, zone: str) -> str:
    """Return the middle of a day somewhere."""
    return datetime(day.year, day.month, day.day, 12, tzinfo=ZoneInfo(zone)).isoformat()


class World:
    """Two people, two households."""

    def __init__(self) -> None:
        """Move in."""
        self.sam, self.kim = Person("Sam"), Person("Kim")
        self.home = self.sam.household("Home", EAST)
        self.cabin = self.sam.household("Cabin", WEST, "USD")
        for household in (self.home, self.cabin):
            self.kim.join(self.sam, household)
        sam = self.sam
        self.groceries = self.list(self.home, "Groceries", "shopping")
        self.repairs = self.list(self.home, "Repairs", "todo")
        for name, amount, unit in (("Butter", 1, ""), ("Oats", 500, "g")):
            sam.post(
                f"/lists/{self.groceries}/items", {"name": name, "quantity": amount, "unit": unit}
            )
        self.bins = self.chore(self.home, "Bins", frequency="weekly", supplies=["Bin bags"])
        self.dishes = self.chore(
            self.home, "Dishes", frequency="daily", assignment_type="no-assignment"
        )
        self.firewood = self.chore(self.cabin, "Firewood", frequency="daily", track_date_only=True)
        self.lasagne = self.recipe("Lasagne")
        self.soup = self.recipe("Pea soup")
        for household, zone in ((self.home, EAST), (self.cabin, WEST)):
            sam.post(
                "/meal-plans",
                {
                    "group_id": household,
                    "recipe_id": self.lasagne,
                    "date": today_in(zone).isoformat(),
                    "slot": "dinner",
                    "servings": 2,
                    "cook_user_id": self.kim.id,
                },
            )
        self.expense(self.sam, "Internet", 4000)

    def list(self, household: str, name: str, kind: str) -> str:
        """Make a list."""
        return self.sam.post("/lists", {"group_id": household, "name": name, "type": kind})["id"]

    def chore(self, household: str, name: str, **rule: Any) -> str:
        """Make a chore."""
        body = {"group_id": household, "name": name, "period_interval": 1, **rule}
        return self.sam.post("/chores", body)["id"]

    def recipe(self, name: str) -> str:
        """Write down a recipe."""
        body = {
            "group_id": self.home,
            "visibility": "household",
            "title": name,
            "servings": 4,
            "ingredients": [
                {"name": "Peas", "quantity": "400", "unit": "g", "raw_text": "400 g peas"},
                {"name": "Onions", "quantity": "2", "unit": "", "raw_text": "2 onions"},
            ],
            "steps": [{"description": "Cook it."}],
        }
        return self.sam.post("/recipes", body)["id"]

    def expense(self, payer: Person, what: str, cents: int) -> str:
        """Pay for something."""
        body = {
            "group_id": self.home,
            "payer_id": payer.id,
            "amount": cents,
            "base_amount": cents,
            "fx_rate": 1,
            "description": what,
            "category": "other",
            "currency": "EUR",
            "date": datetime.now(UTC).isoformat(),
            "split_mode": "equal",
            "split_user_ids": [self.sam.id, self.kim.id],
        }
        return payer.post("/expenses", body)["id"]

    def add(self, name: str, **more: Any) -> None:
        """Kim puts something on the groceries list."""
        self.kim.post(f"/lists/{self.groceries}/items", {"name": name, **more})

    def item(self, name: str) -> dict[str, Any]:
        """Return a line of the groceries list as the server has it."""
        items = self.kim.get(f"/lists/{self.groceries}/items", limit="500")
        return next((i for i in items if i["name"].lower() == name.lower()), {})

    def turn(self, chore: str, household: str | None = None) -> dict[str, Any]:
        """Return a chore's turns as the server has them."""
        rows = self.kim.get("/chores/current", group_id=household or self.home)
        return next(row for row in rows if row["chore"]["id"] == chore)


async def connecting(house: House, world: World) -> tuple[ConfigEntry, str]:
    """The dialog, with mistakes."""
    title("Connecting")
    hass = house.hass
    token, credential = world.sam.connection(
        [world.home, world.cabin], READ_SCOPES + WRITE_SCOPES + MONEY_SCOPES
    )
    for what, answers, error in (
        ("a wrong token", {"url": server.URL, "token": "ml_int_wrong"}, {"token": "invalid_auth"}),
        (
            "a dead address",
            {"url": "http://127.0.0.1:1", "token": token},
            {"base": "cannot_connect"},
        ),
        ("no address", {"url": "ftp://x", "token": token}, {"url": "invalid_url"}),
    ):
        flow = await hass.config_entries.flow.async_init(
            "mitlist", context={"source": "user"}, data={**answers, "verify_ssl": True}
        )
        check(f"{what} is explained", flow.get("errors") == error, flow.get("errors"))
        hass.config_entries.flow.async_abort(flow["flow_id"])
    entry = await connect(hass, token, [world.home, world.cabin])
    await hass.async_block_till_done()
    check("the entry is loaded", entry.state is ConfigEntryState.LOADED, entry.state)
    flow = await hass.config_entries.flow.async_init(
        "mitlist",
        context={"source": "user"},
        data={"url": server.URL, "token": token, "verify_ssl": True},
    )
    check(
        "the same households are not added twice", flow.get("reason") == "already_configured", flow
    )
    names = {d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)}
    check("a device per household", names == {"Home", "Cabin"}, names)
    for state in sorted(hass.states.async_all(), key=lambda s: s.entity_id):
        if "home_" in state.entity_id or "cabin_" in state.entity_id:
            print(f"       {state.entity_id} = {state.state}   “{state.name}”")
    return entry, credential


async def lists(house: House, world: World) -> None:
    """Lists, both ways."""
    title("Lists")
    groceries = "todo.home_groceries"
    check("open lines are counted", house.state(groceries) == "2", house.state(groceries))
    lines = await house.lines(groceries)
    check("amounts stand below", lines[1].get("description") == "500 g", lines)
    await house.do("todo.add_item", groceries, item="2 l milk")
    milk = world.item("milk")
    check("“2 l milk” is milk, 2 l", (milk.get("quantity"), milk.get("unit")) == (2, "l"), milk)
    await house.do("todo.add_item", groceries, item="1 l Milk")
    check(
        "adding it again adds the amount",
        world.item("milk").get("quantity") == 3,
        world.item("milk"),
    )
    await house.do("todo.update_item", groceries, item="milk", description="4 l\nthe blue one")
    milk = world.item("milk")
    check(
        "amount and note are edited",
        (milk["quantity"], milk["unit"], milk.get("note")) == (4, "l", "the blue one"),
        milk,
    )
    await house.do("todo.update_item", groceries, item="milk", rename="Oat drink")
    check(
        "renamed, amount kept",
        world.item("Oat drink").get("quantity") == 4,
        world.item("Oat drink"),
    )
    ids = {line["summary"]: line["uid"] for line in await house.lines(groceries)}
    entity = house.hass.data["entity_components"]["todo"].get_entity(groceries)
    await entity.async_move_todo_item(ids["Oat drink"], None)
    check(
        "moved to the top",
        (await house.names(groceries))[0] == "Oat drink",
        await house.names(groceries),
    )
    await entity.async_move_todo_item(ids["Butter"], ids["Oats"])
    names = [i["name"] for i in world.kim.get(f"/lists/{world.groceries}/items")]
    check("moved below another", names == ["Oat drink", "Oats", "Butter"], names)
    await house.do("todo.update_item", groceries, item="Butter", status="completed")
    check("ticked off", world.item("Butter").get("checked") is True, world.item("Butter"))
    await house.do("todo.remove_item", groceries, item="Oats")
    check("taken off", not world.item("Oats"), world.item("Oats"))
    await soon(
        "the tick is an event",
        lambda: house.happened(
            "home_list_activity", "item_checked", item="Butter", person="Sam", list="Groceries"
        ),
    )

    await house.do("todo.add_item", "todo.home_repairs", item="2 shelves in the hall")
    check(
        "a plain list takes the words as they are",
        await house.names("todo.home_repairs") == ["2 shelves in the hall"],
    )

    answer = await house.do(
        "conversation.process", text="add tomatoes to the groceries list", language="en"
    )
    speech = answer["response"]["speech"]["plain"]["speech"]
    check(f"Assist: “{speech}”", bool(world.item("tomatoes")), answer["response"])

    took = await asyncio.to_thread(world.add, "Coffee") or await soon(
        "what Kim adds shows up", lambda: _has(house, groceries, "Coffee")
    )
    check("within three seconds", took < 3, took)
    await soon(
        "and is an event",
        lambda: house.happened(
            "home_list_activity", "item_added", item="Coffee", person="Kim", list="Groceries"
        ),
    )
    await asyncio.sleep(1)
    house.requests.clear()
    await asyncio.to_thread(lambda: [world.add(f"Thing {n}") for n in range(20)])
    await soon("twenty more show up", lambda: _has(house, groceries, "Thing 19"))
    await asyncio.sleep(2.5)
    check("read in bursts, only that list", sum(house.requests.values()) <= 8, dict(house.requests))
    print(f"       {dict(house.requests)}")
    fired = [s for e, s in house.events if str(s.get("item", "")).startswith("Thing")]
    check("twenty events, none lost", len(fired) == 20, len(fired))

    await house.do("mitlist.add_items", groceries, items=["3 lemons", "Bread"], note="for Sunday")
    lemons = world.item("lemons")
    check(
        "several at once",
        lemons.get("quantity") == 3 and lemons.get("note") == "for Sunday",
        lemons,
    )
    await house.do(
        "mitlist.create_list", household=device(house, world.home), name="Party", type="shopping"
    )
    check(
        "a list made here appears",
        house.state("todo.home_party") == "0",
        house.state("todo.home_party"),
    )
    party = next(
        a["id"] for a in world.sam.get("/lists", group_id=world.home) if a["name"] == "Party"
    )
    world.kim.call("PATCH", f"/lists/{party}", {"name": "Big party"})
    await soon(
        "a list renamed there is renamed here",
        lambda: house.attribute("todo.home_party", "friendly_name") == "Home Big party",
    )
    world.kim.call("DELETE", f"/lists/{party}")
    await soon("a list deleted there is gone here", lambda: house.state("todo.home_party") is None)


async def _has(house: House, entity_id: str, name: str) -> bool:
    return name in await house.names(entity_id)


def device(house: House, household: str) -> str:
    """Return the id of a household's device."""
    found = device_of(house.hass, household)
    assert found
    return found.id


def device_of(hass: HomeAssistant, household: str) -> dr.DeviceEntry | None:
    """Return a household's device."""
    devices = dr.async_get(hass).async_get_devices(identifiers={("mitlist", household)})
    return devices[0] if devices else None


async def chores(house: House, world: World) -> None:
    """Chores: whose turn, doing it, taking it back, moving it."""
    title("Chores")
    todo = "todo.home_chores"
    # The server draws who starts.
    turn = world.turn(world.bins)["pending_assignment"]
    first, second = ("Sam", "Kim") if turn["user_id"] == world.sam.id else ("Kim", "Sam")
    check("whose turn it is", house.state("sensor.home_bins") == first)
    check("who comes next", house.attribute("sensor.home_bins", "next") == second)
    check(
        "a chore for anyone says so",
        house.state("sensor.home_dishes") == "anyone",
        house.state("sensor.home_dishes"),
    )
    line = next(i for i in await house.lines(todo) if i["summary"] == "Bins")
    week = today_in(EAST) + timedelta(days=7)
    check("due on the household's day", line["due"] == week.isoformat(), line)
    check("the person stands below", line["description"].startswith(first), line)

    today = today_in(EAST).isoformat()
    await house.do("todo.update_item", todo, item="Bins", due_date=today)
    check(
        "moved to today",
        house.attribute("sensor.home_bins", "due") == today,
        house.attribute("sensor.home_bins", "due"),
    )
    check(
        "counted as due today",
        house.state("sensor.home_chores_due_today") == "1",
        house.state("sensor.home_chores_due_today"),
    )
    check(
        "and as that person's",
        house.state("sensor.home_chores_due_today_" + first.lower()) == "1",
        house.state("sensor.home_chores_due_today_" + first.lower()),
    )
    await soon(
        "moving is an event",
        lambda: house.happened("home_chore_activity", "moved", chore="Bins", due=today),
    )

    await house.do("todo.update_item", todo, item="Bins", status="completed")
    status = [i["status"] for i in await house.lines(todo) if i["summary"] == "Bins"]
    check("done, it stays ticked and the next turn waits", status == ["completed"], status)
    check(
        "it is the other's turn next",
        house.state("sensor.home_bins") == second,
        house.state("sensor.home_bins"),
    )
    await soon(
        "doing it is an event",
        lambda: house.happened("home_chore_activity", "done", chore="Bins", person="Sam"),
    )
    await house.do("todo.update_item", todo, item="Bins", status="needs_action")
    status = [i["status"] for i in await house.lines(todo) if i["summary"] == "Bins"]
    check("taken back", status == ["needs_action"], status)
    check(
        "and the first one's again",
        house.state("sensor.home_bins") == first,
        house.state("sensor.home_bins"),
    )

    await house.do("button.press", "button.home_bins_done")
    check("the button does it", world.turn(world.bins)["last_assignment"]["status"] == "completed")
    await house.refused(
        "a second press does not do next week's",
        "already_done",
        "button.press",
        "button.home_bins_done",
    )
    await house.do(
        "mitlist.move_chore",
        "sensor.home_bins",
        person="sam",
        date=(week + timedelta(days=2)).isoformat(),
    )
    turn = world.turn(world.bins)["pending_assignment"]
    check("handed to Sam on another day", turn["user_id"] == world.sam.id, turn)
    await house.do("mitlist.skip_chore", "sensor.home_bins", reason="Holiday")
    await soon(
        "skipping is an event",
        lambda: house.happened("home_chore_activity", "skipped", chore="Bins"),
    )
    await house.refused(
        "a wrong name is explained",
        "unknown_person",
        "mitlist.move_chore",
        "sensor.home_bins",
        person="Bob",
    )
    yesterday = (today_in(EAST) - timedelta(days=1)).isoformat()
    await house.refused(
        "yesterday is explained",
        "past_day",
        "mitlist.move_chore",
        "sensor.home_bins",
        date=yesterday,
    )
    await house.do("mitlist.add_chore_supplies", "sensor.home_bins", list="todo.home_groceries")
    check("supplies go on the list", bool(world.item("Bin bags")), world.item("Bin bags"))

    await house.do("button.press", "button.home_dishes_done")
    check(
        "a chore for anyone is done too",
        house.attribute("sensor.home_dishes", "last_done_by") == "Sam",
    )
    world.kim.post(f"/chores/{world.firewood}/complete")
    await soon(
        "what Kim does shows up",
        lambda: house.attribute("sensor.cabin_firewood", "last_done_by") == "Kim",
    )

    await house.do(
        "mitlist.set_away",
        household=device(house, world.home),
        until=(week + timedelta(days=3)).isoformat(),
    )
    away = world.kim.get("/chores/away", group_id=world.home)
    check("away is set for Sam", away and away[0]["user_id"] == world.sam.id, away)
    check(
        "and in the calendar",
        house.state("calendar.home_time_away") == "on"
        or bool(house.attribute("calendar.home_time_away", "message")),
        house.state("calendar.home_time_away"),
    )
    await soon(
        "and an event", lambda: house.happened("home_household_activity", "away", person="Sam")
    )
    await house.do("mitlist.end_away", household=device(house, world.home))
    check("back again", not world.kim.get("/chores/away", group_id=world.home))


async def meals(house: House, world: World) -> None:
    """Dinner, the calendar, two time zones."""
    title("Meals and calendars")
    for household, zone in (("home", EAST), ("cabin", WEST)):
        sensor = f"sensor.{household}_dinner_tonight"
        check(f"dinner tonight in {zone}", house.state(sensor) == "Lasagne", house.state(sensor))
        day = today_in(zone)
        now = dt_util.now()
        found = await house.calendar(
            f"calendar.{household}_meals", now - timedelta(days=2), now + timedelta(days=2)
        )
        check(
            "an all-day event on the household's day",
            [(e["summary"], e["start"], e["end"]) for e in found]
            == [("Dinner: Lasagne", day.isoformat(), (day + timedelta(days=1)).isoformat())],
            found,
        )
    firewood = world.turn(world.firewood, world.cabin)["pending_assignment"]
    due = datetime.fromisoformat(firewood["due_date"]).astimezone(ZoneInfo(WEST)).date()
    now = dt_util.now()
    found = await house.calendar(
        "calendar.cabin_chores", now - timedelta(days=3), now + timedelta(days=9)
    )
    check(
        "a chore stands on its own day in the west",
        any(
            e["start"] == due.isoformat() and e["summary"].startswith("Firewood · ") for e in found
        ),
        found,
    )

    home = device(house, world.home)
    await house.do(
        "mitlist.plan_meal",
        household=home,
        recipe="pea",
        date=(today_in(EAST) + timedelta(days=200)).isoformat(),
        cook="Kim",
    )
    later = now + timedelta(days=200)
    found = await house.calendar(
        "calendar.home_meals", later - timedelta(days=3), later + timedelta(days=3)
    )
    check(
        "a recipe planned by a part of its name, seen 200 days ahead",
        [e["summary"] for e in found] == ["Dinner: Pea soup"],
        found,
    )
    tomorrow = today_in(EAST) + timedelta(days=1)
    await house.do(
        "mitlist.plan_meal",
        household=home,
        meal="leftovers",
        date=tomorrow.isoformat(),
        note="from today",
    )
    found = await house.calendar("calendar.home_meals", now, now + timedelta(days=3))
    check(
        "leftovers planned",
        any(
            e["summary"] == "Dinner: Leftovers" and e.get("description") == "from today"
            for e in found
        ),
        found,
    )
    await soon(
        "planning is an event",
        lambda: house.happened(
            "home_meal_activity", "meal_planned", meal="Leftovers", date=tomorrow.isoformat()
        ),
    )
    await house.refused(
        "an unknown recipe is explained",
        "unknown_recipe",
        "mitlist.plan_meal",
        household=home,
        recipe="Tiramisu",
    )
    answer = await house.do("mitlist.get_recipes", household=home, search="soup")
    check("recipes are answered", [r["title"] for r in answer["recipes"]] == ["Pea soup"], answer)
    groceries = "todo.home_groceries"
    await house.do("mitlist.shop_for_meals", groceries, days=2)
    check("today's dinner for two", world.item("Peas").get("quantity") == 200, world.item("Peas"))
    await house.do("mitlist.add_recipe_to_list", groceries, recipe="Pea soup", servings=2)
    check("and a recipe on top", world.item("Peas").get("quantity") == 400, world.item("Peas"))
    await house.do("mitlist.add_recipe_to_list", groceries, recipe="Pea soup", only_missing=True)
    check("nothing is missing", world.item("Peas").get("quantity") == 400, world.item("Peas"))

    await house.do(
        "mitlist.pin_note",
        household=home,
        note="Plumber comes",
        remind_at=(now + timedelta(hours=30)).isoformat(),
    )
    found = await house.calendar("calendar.home_reminders", now, now + timedelta(days=3))
    check("a reminder keeps its time", len(found) == 1 and "T" in found[0]["start"], found)
    await house.do(
        "notify.send_message", "notify.home_pinwall", message="The dryer is done", title="Laundry"
    )
    posts = world.kim.get("/pinwall/posts", group_id=world.home)
    check(
        "the pinwall takes messages",
        any(p["content"] == "Laundry\nThe dryer is done" for p in posts),
        posts,
    )
    await soon(
        "and tells", lambda: house.happened("home_pinwall_activity", "note_pinned", person="Sam")
    )


async def money(house: House, world: World) -> None:
    """Expenses and payments."""
    title("Money")
    check(
        "Sam is owed",
        house.state("sensor.home_balance_sam") == "20.0",
        house.state("sensor.home_balance_sam"),
    )
    check(
        "spent this month",
        float(house.state("sensor.home_spent_this_month") or 0) == 40,
        house.state("sensor.home_spent_this_month"),
    )
    world.expense(world.kim, "Cheese", 1250)
    await soon(
        "an expense of Kim's is an event with its amount",
        lambda: house.happened(
            "home_money_activity",
            "expense_added",
            description="Cheese",
            amount=12.5,
            currency="EUR",
            person="Kim",
        ),
    )
    check(
        "the balance follows",
        house.state("sensor.home_balance_kim") == "-13.75",
        house.state("sensor.home_balance_kim"),
    )
    home = device(house, world.home)
    await house.do("mitlist.add_expense", household=home, description="Electricity", amount=60)
    made = world.kim.get("/expenses", group_id=world.home, limit="1")[0]
    check(
        "added with nothing but a name and an amount",
        (made["description"], made["amount"], made["payer_id"], len(made["splits"]))
        == ("Electricity", 6000, world.sam.id, 2),
        made,
    )
    world.kim.post(
        "/finance/settlements",
        {
            "group_id": world.home,
            "from_user_id": world.kim.id,
            "to_user_id": world.sam.id,
            "amount": 1000,
        },
    )
    await soon(
        "a payment waits for Sam", lambda: house.state("sensor.home_payments_to_confirm") == "1"
    )
    await soon(
        "and is an event",
        lambda: house.happened(
            "home_money_activity", "payment_sent", to="Sam", amount=10.0, **{"from": "Kim"}
        ),
    )
    payment = house.attribute("sensor.home_payments_to_confirm", "payments")[0]
    before = float(house.state("sensor.home_balance_sam") or 0)
    await house.do(
        "mitlist.answer_payment", household=home, payment_id=payment["payment_id"], answer="confirm"
    )
    check(
        "confirmed, it counts",
        float(house.state("sensor.home_balance_sam") or 0) == before - 10,
        house.state("sensor.home_balance_sam"),
    )
    await house.do("mitlist.record_payment", household=home, amount="5", to="Kim")
    waiting = [
        p
        for p in world.kim.get("/finance/settlements", group_id=world.home)
        if p["status"] == "pending"
    ]
    check(
        "a payment recorded for Sam",
        len(waiting) == 1 and waiting[0]["from_user_id"] == world.sam.id,
        waiting,
    )
    check(
        "which Sam cannot confirm",
        house.state("sensor.home_payments_to_confirm") == "0",
        house.state("sensor.home_payments_to_confirm"),
    )


async def people(house: House, world: World) -> None:
    """Somebody shops, somebody moves in and out, the household is renamed."""
    title("People")
    shopping = "binary_sensor.home_shopping_now"
    check("nobody shops", house.state(shopping) == "off", house.state(shopping))
    world.kim.call("PUT", "/shopping/now", {"group_id": world.home, "list_ids": [world.groceries]})
    await soon("Kim goes shopping", lambda: house.state(shopping) == "on")
    check(
        "for which list",
        (house.attribute(shopping, "people"), house.attribute(shopping, "lists"))
        == (["Kim"], ["Groceries"]),
    )
    world.kim.call("DELETE", "/shopping/now", group_id=world.home)
    await soon("and is back", lambda: house.state(shopping) == "off")
    ash = Person("Ash")
    ash.join(world.sam, world.home)
    await soon(
        "Ash moves in", lambda: house.happened("home_household_activity", "joined", person="Ash")
    )
    await soon("and has a balance", lambda: house.state("sensor.home_balance_ash") == "0.0")
    ash.call("DELETE", f"/groups/{world.home}/members/{ash.id}")
    await soon(
        "Ash leaves", lambda: house.happened("home_household_activity", "left", person="Ash")
    )
    await soon("and so do the sensors", lambda: house.state("sensor.home_balance_ash") is None)
    world.sam.call("PATCH", f"/groups/{world.home}", {"name": "Our home"})
    devices = dr.async_get(house.hass)
    await soon(
        "the device follows the household's name",
        lambda: devices.async_get(device(house, world.home)).name == "Our home",
    )
    world.sam.call("PATCH", f"/groups/{world.home}", {"name": "Home"})
    await soon("and back", lambda: devices.async_get(device(house, world.home)).name == "Home")


async def automations(house: House, world: World) -> None:
    """The automations of the README, as they stand there."""
    title("The README's automations")
    hass = house.hass
    blocks = re.findall(r"```yaml\n(.*?)```", (ROOT / "README.md").read_text(), re.DOTALL)
    told: list[tuple[str, str]] = []
    for name in ("mobile_app_kim", "mobile_app_sam"):
        hass.services.async_register(
            "notify",
            name,
            lambda call, name=name: told.append((name, call.data["message"])),
        )
    shop = {"latitude": 52.5, "longitude": 13.4, "radius": 100, "friendly_name": "Shop"}
    hass.states.async_set("zone.supermarket", "0", shop)
    hass.states.async_set("person.sam", "home", {**shop, "latitude": 52.6})
    hass.states.async_set("sensor.coffee_beans", "12")
    hass.states.async_set("sensor.electricity_cost_last_month", "84.6")
    config = [parse_yaml(block) for block in blocks]
    check("they load", await async_setup_component(hass, "automation", {"automation": config}))
    await hass.async_block_till_done()
    running = {s.entity_id: s.state for s in hass.states.async_all("automation")}
    check("all five", len(running) == 5 and set(running.values()) == {"on"}, running)

    async def run(name: str, **more: Any) -> None:
        await house.do("automation.trigger", f"automation.{name}", **more)
        await hass.async_block_till_done()

    today = today_in(EAST).isoformat()
    await house.do("mitlist.move_chore", "sensor.home_bins", date=today, person="Kim")
    await run("whoever_has_the_bins", skip_condition=False)
    check("Kim hears about the bins", ("mobile_app_kim", "The bins are yours today.") in told, told)

    hass.states.async_set("person.sam", "Supermarket", {**shop, "gps_accuracy": 5})
    open_lines = ", ".join(await house.names("todo.home_groceries"))
    await soon("Sam sees the list", lambda: ("mobile_app_sam", open_lines) in told)

    lists = [world.groceries]
    world.kim.call("PUT", "/shopping/now", {"group_id": world.home, "list_ids": lists})
    shopping = "binary_sensor.home_shopping_now"
    await soon("Kim shops", lambda: house.state(shopping) == "on")
    await house.do("todo.add_item", "todo.home_groceries", item="Chocolate")
    late = ("mobile_app_kim", "Sam also needs Chocolate.")
    await soon("and hears of one more thing", lambda: late in told)
    world.kim.call("DELETE", "/shopping/now", group_id=world.home)

    hass.states.async_set("sensor.coffee_beans", "8")
    await soon("coffee is on the list", lambda: world.item("coffee beans").get("unit") == "kg")

    # There are two households here, and one in the example.
    entity = hass.data["entity_components"]["automation"].get_entity(
        "automation.electricity_on_the_first"
    )
    entity.action_script.sequence[0]["data"]["household"] = device(house, world.home)
    await run("electricity_on_the_first", skip_condition=True)
    made = world.kim.get("/expenses", group_id=world.home, limit="1")[0]
    seen = (made["description"], made["amount"], made["category"])
    check("the electricity is shared", seen == ("Electricity", 8460, "utilities"), seen)


async def away_and_back(house: House, world: World) -> None:
    """The server goes away and comes back."""
    title("The server goes away")
    await asyncio.sleep(3)
    await asyncio.to_thread(server.stop)
    await soon(
        "everything about the household is unavailable",
        lambda: house.state("todo.home_groceries") == "unavailable",
        20,
    )
    live = "binary_sensor.home_live_updates"
    await soon("the live line says so", lambda: house.state(live) == "off")
    await house.refused(
        "an action says why",
        "cannot_connect",
        "mitlist.create_list",
        household=device(house, world.home),
        name="x",
    )
    fired = len(house.events)
    await asyncio.to_thread(server.start)
    await asyncio.to_thread(world.add, "Honey")
    await soon(
        "it comes back by itself",
        lambda: house.state("todo.home_groceries") not in ("unavailable", None),
        70,
    )
    await soon("with what was added meanwhile", lambda: _has(house, "todo.home_groceries", "Honey"))
    await soon(
        "the live line stands", lambda: house.state("binary_sensor.home_live_updates") == "on", 70
    )
    await soon(
        "the news of the gap arrives once",
        lambda: house.happened("home_list_activity", "item_added", item="Honey"),
    )
    await asyncio.sleep(1)
    check("nothing old is told again", len(house.events) - fired == 1, house.events[fired:])


async def narrow_token(house: House, world: World) -> None:
    """A token that may read lists and nothing else."""
    title("A token that may do little")
    ada = Person("Ada")
    flat = ada.household("Flat", "UTC")
    list_id = ada.post("/lists", {"group_id": flat, "name": "Food", "type": "shopping"})["id"]
    ada.post(f"/lists/{list_id}/items", {"name": "Rice"})
    ada.post("/chores", {"group_id": flat, "name": "Sweep", "frequency": "daily"})
    token, _ = ada.connection([flat], ["groups:read", "lists:read"])
    entry = await connect(house.hass, token)
    await house.hass.async_block_till_done()
    check("it loads", entry.state is ConfigEntryState.LOADED, entry.state)
    registry = er.async_get(house.hass)
    ids = {e.entity_id for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    check(
        "only what it may see",
        ids
        == {"todo.flat_food", "binary_sensor.flat_shopping_now", "binary_sensor.flat_live_updates"},
        ids,
    )
    check("which works", await house.names("todo.flat_food") == ["Rice"])
    check(
        "nobody is asked for a new token",
        not house.hass.config_entries.flow.async_progress_by_handler("mitlist"),
    )
    try:
        await house.do("todo.add_item", "todo.flat_food", item="Beans")
    except HomeAssistantError:
        check("a read-only list takes nothing", True)
    else:
        check("a read-only list takes nothing", False)
    await house.hass.config_entries.async_remove(entry.entry_id)


async def dead_token(house: House, world: World, entry: ConfigEntry, credential: str) -> None:
    """The connection is removed in mitlist."""
    title("A revoked token")
    hass = house.hass
    world.sam.call("DELETE", f"/auth/integration-credentials/{credential}")
    world.add("Jam")
    flows = hass.config_entries.flow
    await soon("a new token is asked for", lambda: flows.async_progress_by_handler("mitlist"), 20)
    flow = flows.async_progress_by_handler("mitlist")[0]
    form = await flows.async_configure(flow["flow_id"])
    check(
        "without blaming anyone yet",
        form["step_id"] == "reauth_confirm" and not form["errors"],
        form,
    )
    other, _ = Person("Eve"), None
    wrong, _ = other.connection([other.household("Elsewhere", "UTC")], READ_SCOPES)
    form = await flows.async_configure(flow["flow_id"], {"token": wrong})
    check(
        "another household's token is not taken",
        form.get("errors") == {"token": "other_households"},
        form,
    )
    token, _ = world.kim.connection(
        [world.home, world.cabin], READ_SCOPES + WRITE_SCOPES + MONEY_SCOPES
    )
    done = await flows.async_configure(flow["flow_id"], {"token": token})
    check("a housemate's token is", done.get("reason") == "reauth_successful", done)
    await soon(
        "everything works again",
        lambda: (
            entry.state is ConfigEntryState.LOADED and _has(house, "todo.home_groceries", "Jam")
        ),
        20,
    )
    check("the entities are the same", house.state("sensor.home_bins") is not None)


async def moving_out(house: House, world: World, entry: ConfigEntry) -> None:
    """The token's person leaves one household, then the other."""
    title("The token's person moves out")
    hass = house.hass
    world.kim.call("DELETE", f"/groups/{world.cabin}/members/{world.kim.id}")
    await soon(
        "the cabin's device goes",
        lambda: device_of(hass, world.cabin) is None,
        20,
    )
    await soon(
        "the home stays",
        lambda: (
            entry.state is ConfigEntryState.LOADED
            and house.state("todo.home_groceries") not in (None, "unavailable")
        ),
        20,
    )
    world.kim.call("DELETE", f"/groups/{world.home}/members/{world.kim.id}")
    issues = ir.async_get(hass).issues
    await soon(
        "with none left, a repair says so",
        lambda: ("mitlist", f"no_household_{entry.entry_id}") in issues,
        20,
    )
    token, _ = world.sam.connection([world.home], READ_SCOPES + WRITE_SCOPES + MONEY_SCOPES)
    flow = (
        await entry.start_reconfigure_flow(hass)
        if hasattr(entry, "start_reconfigure_flow")
        else await hass.config_entries.flow.async_init(
            "mitlist", context={"source": "reconfigure", "entry_id": entry.entry_id}
        )
    )
    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"url": server.URL, "token": token, "verify_ssl": True}
    )
    check(
        "reconfigure takes a housemate's token",
        done.get("reason") == "reconfigure_successful",
        done,
    )
    await soon(
        "and the repair is over",
        lambda: (
            ("mitlist", f"no_household_{entry.entry_id}") not in issues
            and entry.state is ConfigEntryState.LOADED
        ),
        20,
    )


async def again(house: House, world: World, entry: ConfigEntry) -> None:
    """Remove it and add it again."""
    title("Removing and adding again")
    hass = house.hass
    registry = er.async_get(hass)
    before = {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    await hass.config_entries.async_remove(entry.entry_id)
    check("nothing is left", not [e for e in registry.entities.values() if e.platform == "mitlist"])
    token, _ = world.sam.connection([world.home], READ_SCOPES + WRITE_SCOPES + MONEY_SCOPES)
    new = await connect(hass, token)
    await hass.async_block_till_done()
    after = {
        e.unique_id: e.entity_id for e in er.async_entries_for_config_entry(registry, new.entry_id)
    }
    check("the same entities", before == after, set(before.items()) ^ set(after.items()))
    from custom_components.mitlist.diagnostics import async_get_config_entry_diagnostics

    text = json.dumps(await async_get_config_entry_diagnostics(hass, new))
    secrets = [w for w in (token, "Sam", "Home", "Groceries", server.URL, world.home) if w in text]
    check("diagnostics name nobody and nothing", not secrets, secrets)
    await hass.config_entries.async_remove(new.entry_id)


async def scenario() -> None:
    """Everything, in order."""
    world = await asyncio.to_thread(World)
    async with home_assistant() as hass:
        house = House(hass)
        from custom_components.mitlist.api import MitlistClient

        ask = MitlistClient.request

        async def counted(
            self: MitlistClient, method: str, path: str, *args: Any, **more: Any
        ) -> Any:
            house.requests[f"{method} {re.sub(r'[0-9a-f-]{36}', '…', path)}"] += 1
            return await ask(self, method, path, *args, **more)

        MitlistClient.request = counted  # type: ignore[method-assign]
        entry, credential = await connecting(house, world)
        for chapter in (
            lists,
            chores,
            meals,
            money,
            people,
            automations,
            away_and_back,
            narrow_token,
        ):
            await _chapter(chapter, house, world)
        await _chapter(dead_token, house, world, entry, credential)
        await _chapter(moving_out, house, world, entry)
        await _chapter(again, house, world, entry)


async def _chapter(chapter: Callable[..., Awaitable[None]], *args: Any) -> None:
    """Run a chapter; what breaks it is a failure, not the end."""
    try:
        await chapter(*args)
    except Exception as err:
        traceback.print_exc(limit=-3, chain=False)
        check(f"{chapter.__name__} runs to its end", False, err)


def main() -> int:
    """Run it."""
    logging.basicConfig(level=logging.WARNING, format="       %(levelname)s %(name)s: %(message)s")
    with server.running():
        asyncio.run(scenario())
    print(f"\n{len(failures)} failed" if failures else "\nAll as it should be.")
    for failure in failures:
        print(f"  {failure}")
    return bool(failures)


if __name__ == "__main__":
    sys.exit(main())
