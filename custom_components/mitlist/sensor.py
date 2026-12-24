"""Sensors: dinner, whose turn it is, what is due and who owes what."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .const import Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .entity import MitlistEntity, ThingEntity, async_add_fixed, async_follow
from .models import Chore, HouseholdData

PARALLEL_UPDATES = 0

# A state holds no more.
LONGEST = 255


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    for coordinator in entry.runtime_data.households.values():
        async_add_fixed(
            coordinator,
            async_add_entities,
            [HouseholdSensor(coordinator, description) for description in SENSORS],
        )
        for thing in (ChoreTurn, ChoreDue):
            async_follow(coordinator, async_add_entities, thing, lambda data: data.chores)
        for person in (PersonChores, PersonBalance):
            async_follow(coordinator, async_add_entities, person, lambda data: data.people)


@dataclass(frozen=True, kw_only=True)
class HouseholdSensorDescription(SensorEntityDescription):
    """What a sensor of the household shows."""

    area: Area
    value: Callable[[HouseholdData], StateType]
    attributes: Callable[[HouseholdData], dict[str, Any]] | None = None
    money: bool = False


def _dinner(data: HouseholdData, day: date) -> str:
    meals = data.dinner(day)
    if not meals:
        return "nothing_planned"
    if len(meals) == 1 and meals[0].meal != "recipe" and not meals[0].recipe_id:
        return "eating_out" if meals[0].meal == "out" else "leftovers"
    return ", ".join(meal.title for meal in meals)[:LONGEST]


def _dinner_details(data: HouseholdData, day: date) -> dict[str, Any]:
    meals = data.dinner(day)
    return {
        "cook": next((name for m in meals if (name := data.person(m.person_id))), None),
        "servings": next((m.servings for m in meals if m.servings), None),
        "note": next((m.note for m in meals if m.note), None),
    }


def _chores(data: HouseholdData, chores: list[Chore]) -> dict[str, Any]:
    return {
        "chores": [
            {
                "name": chore.name,
                "person": data.person(chore.turn.person_id) if chore.turn else None,
                "late": chore.due_day is not None and chore.due_day < data.today,
            }
            for chore in chores
        ]
    }


SENSORS = (
    HouseholdSensorDescription(
        key="dinner_tonight",
        translation_key="dinner_tonight",
        area=Area.AGENDA,
        value=lambda data: _dinner(data, data.today),
        attributes=lambda data: _dinner_details(data, data.today),
    ),
    HouseholdSensorDescription(
        key="dinner_tomorrow",
        translation_key="dinner_tomorrow",
        area=Area.AGENDA,
        value=lambda data: _dinner(data, data.today + timedelta(days=1)),
        attributes=lambda data: _dinner_details(data, data.today + timedelta(days=1)),
        entity_registry_enabled_default=False,
    ),
    HouseholdSensorDescription(
        key="chores_due_today",
        translation_key="chores_due_today",
        area=Area.CHORES,
        value=lambda data: len(data.due_today()),
        attributes=lambda data: _chores(data, data.due_today()),
    ),
    HouseholdSensorDescription(
        key="spent_this_month",
        translation_key="spent_this_month",
        area=Area.MONEY,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        money=True,
        value=lambda data: data.spent_this_month / 100,
    ),
    HouseholdSensorDescription(
        key="payments_to_confirm",
        translation_key="payments_to_confirm",
        area=Area.MONEY,
        value=lambda data: len(data.payments_for_me) if data.me else None,
        attributes=lambda data: {
            "payments": [
                {
                    "payment_id": payment.id,
                    "from": data.person(payment.from_id),
                    "to": data.person(payment.to_id),
                    "amount": payment.amount / 100,
                }
                for payment in data.payments_for_me
            ]
        },
    ),
)


class HouseholdSensor(MitlistEntity, SensorEntity):
    """Something about the household as a whole."""

    entity_description: HouseholdSensorDescription

    def __init__(
        self, coordinator: HouseholdCoordinator, description: HouseholdSensorDescription
    ) -> None:
        """Take what the description says."""
        super().__init__(coordinator, description.key)
        self.entity_description = description
        self.area = description.area

    @property
    def native_value(self) -> StateType:
        """Return the value."""
        return self.entity_description.value(self.data)

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Return the household's currency for money."""
        return self.data.household.currency if self.entity_description.money else None

    @property
    def last_reset(self) -> datetime | None:
        """Return the first of the month for what was spent since."""
        if not self.entity_description.money:
            return None
        today = self.data.today
        return datetime(today.year, today.month, 1, tzinfo=self.data.household.zone)

    @property
    def extra_state_attributes(self) -> Mapping[str, Any] | None:
        """Return the details."""
        details = self.entity_description.attributes
        return details(self.data) if details else None


class ChoreSensor(ThingEntity, SensorEntity):
    """Something about a chore."""

    area = Area.CHORES

    @property
    def chore(self) -> Chore:
        """Return the chore."""
        return self.data.chores[self.thing_id]

    @property
    def thing_name(self) -> str | None:
        """Return the chore's name."""
        chore = self.data.chores.get(self.thing_id)
        return chore.name if chore else None


class ChoreTurn(ChoreSensor):
    """Whose turn it is."""

    kind = "chore_turn"
    _attr_translation_key = "chore_turn"

    @property
    def native_value(self) -> str | None:
        """Return the person; anyone when it is nobody's in particular."""
        if self.chore.anyone:
            return "anyone"
        return self.data.person(self.chore.turn.person_id) if self.chore.turn else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return when it is due and who comes next."""
        chore, data = self.chore, self.data
        day = chore.due_day
        return {
            "due": day.isoformat() if day else None,
            "due_today": day == data.today,
            "late": day is not None and day < data.today,
            "next": data.person(chore.next_person_id),
            "last_done": chore.last.done_at if chore.last else None,
            "last_done_by": data.person(chore.last.person_id) if chore.last else None,
        }


class ChoreDue(ChoreSensor):
    """The day a chore is due."""

    kind = "chore_due"
    placeholder = "chore"
    _attr_translation_key = "chore_due"
    _attr_device_class = SensorDeviceClass.DATE
    _attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> date | None:
        """Return the household's day."""
        return self.chore.due_day


class PersonSensor(ThingEntity, SensorEntity):
    """Something about a person."""

    placeholder = "person"

    @property
    def thing_name(self) -> str | None:
        """Return the person's name."""
        return self.data.person(self.thing_id)


class PersonChores(PersonSensor):
    """How many chores a person has today."""

    area = Area.CHORES
    kind = "person_chores"
    _attr_translation_key = "person_chores"

    @property
    def native_value(self) -> int:
        """Return how many."""
        return len(self.data.due_today(self.thing_id))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which."""
        return _chores(self.data, self.data.due_today(self.thing_id))


class PersonBalance(PersonSensor):
    """What a person is owed; below zero, what they owe."""

    area = Area.MONEY
    kind = "balance"
    _attr_translation_key = "balance"
    _attr_device_class = SensorDeviceClass.MONETARY

    @property
    def native_value(self) -> float:
        """Return the amount."""
        return self.data.balances.get(self.thing_id, 0) / 100

    @property
    def native_unit_of_measurement(self) -> str:
        """Return the household's currency."""
        return self.data.household.currency
