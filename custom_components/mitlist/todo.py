"""To-do lists: every list of the household, and its chores."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .amounts import Line, read_amount, read_line, write_amount
from .api import Json, MitlistError, MitlistRequestError
from .chores import async_finish_chore, async_move_chore, async_undo_chore
from .const import DOMAIN, Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .entity import MitlistEntity, ThingEntity, async_add_fixed, async_follow
from .models import Chore, Item, MitList

PARALLEL_UPDATES = 0

# These languages write "1,5 l".
COMMA_LANGUAGES = ("de", "es", "fr", "nl")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a to-do list for every list, and one for the chores."""
    for coordinator in entry.runtime_data.households.values():
        async_add_fixed(coordinator, async_add_entities, [ChoresTodo(coordinator)])
        async_follow(coordinator, async_add_entities, ListTodo, lambda data: data.lists)


class ListTodo(ThingEntity, TodoListEntity):
    """A list."""

    area = Area.LISTS
    kind = "list"
    _attr_translation_key = "list"

    def __init__(self, coordinator: HouseholdCoordinator, thing_id: str) -> None:
        """Offer only what the token may do."""
        super().__init__(coordinator, thing_id)
        registry = er.async_get(coordinator.hass)
        self._new = not registry.async_get_entity_id("todo", DOMAIN, self.unique_id or "")
        if coordinator.may_write[Area.LISTS]:
            self._attr_supported_features = (
                TodoListEntityFeature.CREATE_TODO_ITEM
                | TodoListEntityFeature.UPDATE_TODO_ITEM
                | TodoListEntityFeature.DELETE_TODO_ITEM
                | TodoListEntityFeature.MOVE_TODO_ITEM
                | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
            )

    async def async_added_to_hass(self) -> None:
        """Let Assist know a new list by its own name, without the household's."""
        await super().async_added_to_hass()
        if self._new:
            self._answer_to(self._called)

    @callback
    def _renamed(self, before: str) -> None:
        self._answer_to(self._called, before)

    @callback
    def _answer_to(self, name: str, before: str | None = None) -> None:
        """Put a name among the entity's aliases; an old one only if it is still there."""
        entry = self.registry_entry
        if entry is None or (before is not None and before not in entry.aliases):
            return
        aliases = [alias for alias in entry.aliases if alias not in (name, before)] + [name]
        er.async_get(self.hass).async_update_entity(
            self.entity_id, aliases=type(entry.aliases)(aliases)
        )

    @property
    def thing_name(self) -> str | None:
        """Return the list's name."""
        found = self.data.lists.get(self.thing_id)
        return found.name if found else None

    @property
    def _list(self) -> MitList:
        return self.data.lists[self.thing_id]

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Return the lines in mitlist's order."""
        if self.thing_id not in self.data.lists:
            return None
        return [
            TodoItem(
                uid=item.id,
                summary=item.name,
                status=TodoItemStatus.COMPLETED if item.checked else TodoItemStatus.NEEDS_ACTION,
                description=self._describe(item),
            )
            for item in self._list.items
        ]

    def _describe(self, item: Item) -> str | None:
        comma = self.hass.config.language[:2] in COMMA_LANGUAGES
        lines = (write_amount(item.quantity, item.unit, comma), item.note)
        return "\n".join(line for line in lines if line) or None

    def _path(self, rest: str = "") -> str:
        return f"/lists/{self.thing_id}{rest}"

    async def async_add_lines(
        self, lines: Iterable[Line], note: str = "", *, read_back: bool = True
    ) -> None:
        """Put things on the list.

        On a shopping list a thing that is already there gets the amount added.
        """
        for line in lines:
            if self._list.shopping:
                path = self._path("/items/add")
                body: Json = {"name": line.name, "amount": line.quantity}
            else:
                path = self._path("/items")
                body = {"name": line.name, "quantity": line.quantity}
            if line.unit:
                body["unit"] = line.unit
            if note:
                body["note"] = note
            await self.coordinator.async_do("POST", path, body)
        if read_back:
            await self.coordinator.async_read((), [self.thing_id])

    def read_line(self, text: str) -> Line:
        """Read an amount out of what was typed or said, on a shopping list only."""
        return read_line(text) if self._list.shopping else Line(text.strip())

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add a line."""
        line = self.read_line(item.summary or "")
        amount, note = _read_description(item.description)
        if amount:
            line = Line(line.name, *amount)
        await self.async_add_lines([line], note)

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Change a line: only what is different from what was shown."""
        known = next((i for i in self._list.items if i.id == item.uid), None)
        if known is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="line_gone")
        change: Json = {}
        checked = item.status == TodoItemStatus.COMPLETED
        if checked != known.checked:
            change["checked"] = checked
        if item.summary and item.summary != known.name:
            line = self.read_line(item.summary)
            change["name"] = line.name
            if line.quantity != 1 or line.unit:
                change |= {"quantity": line.quantity, "unit": line.unit}
        if (item.description or None) != self._describe(known):
            amount, note = _read_description(item.description)
            shown, _ = _read_description(self._describe(known))
            if note != known.note:
                change["note"] = note
            if amount != shown:
                quantity, unit = amount or (1, "")
                change |= {"quantity": quantity, "unit": unit}
        if change:
            await self.coordinator.async_do(
                "PATCH", self._path(f"/items/{known.id}"), change, lists=[self.thing_id]
            )

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Take lines off the list."""
        client, household = self.coordinator.client, self.coordinator.household_id
        answers = await asyncio.gather(
            *(client.request("DELETE", self._path(f"/items/{uid}"), household) for uid in uids),
            return_exceptions=True,
        )
        await self.coordinator.async_read((), [self.thing_id])
        for answer in answers:
            if isinstance(answer, MitlistRequestError) and answer.status == 404:
                # Somebody else was faster.
                continue
            if isinstance(answer, MitlistError):
                raise self.coordinator.explain(answer) from answer

    async def async_move_todo_item(self, uid: str, previous_uid: str | None = None) -> None:
        """Put a line after another one, or first."""
        order = [item.id for item in self._list.items if item.id != uid]
        order.insert(order.index(previous_uid) + 1 if previous_uid in order else 0, uid)
        await self.coordinator.async_do(
            "POST", self._path("/reorder"), {"item_ids": order}, lists=[self.thing_id]
        )


def _read_description(text: str | None) -> tuple[tuple[float, str] | None, str]:
    """Read the amount on the first line and the note under it."""
    lines = (text or "").strip().splitlines()
    amount = read_amount(lines[0]) if lines else None
    return amount, "\n".join(lines[1:] if amount else lines).strip()


class ChoresTodo(MitlistEntity, TodoListEntity):
    """The chores: every open turn, and what was done today."""

    area = Area.CHORES
    _attr_translation_key = "chores"

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        """Offer only what the token may do."""
        super().__init__(coordinator, "chores")
        if coordinator.may_write[Area.CHORES]:
            self._attr_supported_features = (
                TodoListEntityFeature.UPDATE_TODO_ITEM
                | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
                # The dialog sends a line back whole, and one field that is not
                # offered here would refuse all of it.
                | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
                | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
            )

    @property
    def todo_items(self) -> list[TodoItem]:
        """Return the open turns by day, then what is done."""
        today, zone = self.data.today, self.data.household.zone
        chores = sorted(
            self.data.chores.values(),
            key=lambda c: (c.due is None, c.due.timestamp() if c.due else 0, c.name),
        )
        return [
            TodoItem(
                uid=chore.turn.id if chore.turn else chore.id,
                summary=chore.name,
                status=TodoItemStatus.NEEDS_ACTION,
                due=chore.due if chore.hourly else chore.due_day,
                description=self._describe(chore, chore.turn.person_id if chore.turn else None),
            )
            for chore in chores
            if chore.open_on(today, zone)
        ] + [
            TodoItem(
                uid=chore.last.id,
                summary=chore.name,
                status=TodoItemStatus.COMPLETED,
                completed=chore.last.done_at,
                description=self._describe(chore, chore.last.person_id),
            )
            for chore in chores
            if chore.last and chore.done_on(today, zone)
        ]

    def _describe(self, chore: Chore, person_id: str | None) -> str | None:
        lines = (self.data.person(person_id), chore.description)
        return "\n".join(line for line in lines if line) or None

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Do a turn, take it back, or move it to another day."""
        shown = next((i for i in self.todo_items if i.uid == item.uid), None)
        if shown is None:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="turn_gone")
        if (item.summary, item.description or None) != (shown.summary, shown.description):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="chore_fixed")
        chore = next(
            c
            for c in self.data.chores.values()
            if item.uid in (c.id, c.turn and c.turn.id, c.last and c.last.id)
        )
        if (
            item.due
            and item.status == TodoItemStatus.NEEDS_ACTION
            and item.due not in (chore.due_day, chore.due and chore.due.replace(microsecond=0))
        ):
            await async_move_chore(self.coordinator, chore, day=item.due)
        if item.status == shown.status:
            return
        if item.status == TodoItemStatus.COMPLETED:
            await async_finish_chore(self.coordinator, chore)
        else:
            await async_undo_chore(self.coordinator, chore)
