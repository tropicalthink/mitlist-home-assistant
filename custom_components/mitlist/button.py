"""Buttons: a chore is done."""

from __future__ import annotations

from collections.abc import Iterable

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .chores import async_finish_chore
from .const import DOMAIN, Area
from .coordinator import MitlistConfigEntry
from .entity import ThingEntity, async_follow
from .models import HouseholdData

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a button for every chore, when the token may do chores."""
    for coordinator in entry.runtime_data.households.values():
        may = coordinator.may_write[Area.CHORES]
        async_follow(
            coordinator, async_add_entities, ChoreDoneButton, _all_chores if may else _none
        )


def _all_chores(data: HouseholdData) -> Iterable[str]:
    return data.chores


def _none(data: HouseholdData) -> Iterable[str]:
    return ()


class ChoreDoneButton(ThingEntity, ButtonEntity):
    """Does a chore's open turn, whoever's it is."""

    area = Area.CHORES
    kind = "chore_done"
    placeholder = "chore"
    _attr_translation_key = "chore_done"

    @property
    def thing_name(self) -> str | None:
        """Return the chore's name."""
        chore = self.data.chores.get(self.thing_id)
        return chore.name if chore else None

    async def async_press(self) -> None:
        """Do the turn, but not next week's because a tag was read twice."""
        chore = self.data.chores[self.thing_id]
        if not chore.open_on(self.data.today, self.data.household.zone):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="already_done",
                translation_placeholders={"chore": chore.name},
            )
        await async_finish_chore(self.coordinator, chore)
