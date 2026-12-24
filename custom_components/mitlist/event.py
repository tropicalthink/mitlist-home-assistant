"""Event entities: what just happened, by kind."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .entity import MitlistEntity, async_add_fixed
from .news import KINDS, Happening

PARALLEL_UPDATES = 0

SUBJECTS = ("lists", "chores", "meals", "money", "pinwall", "household")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the event entities."""
    for coordinator in entry.runtime_data.households.values():
        async_add_fixed(
            coordinator, async_add_entities, [NewsEvent(coordinator, one) for one in SUBJECTS]
        )


class NewsEvent(MitlistEntity, EventEntity):
    """Fires when somebody does something of one kind."""

    area = Area.NEWS

    def __init__(self, coordinator: HouseholdCoordinator, subject: str) -> None:
        """Name it after what it is about."""
        super().__init__(coordinator, f"event_{subject}")
        self._subject = subject
        self._attr_translation_key = subject
        self._attr_event_types = [kind for about, kind in KINDS.values() if about == subject]
        if subject == "money" and Area.MONEY in coordinator.data.denied:
            # The feed names expenses to a token that may not see money. We do not.
            self.area = Area.MONEY

    async def async_added_to_hass(self) -> None:
        """Start listening."""
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.news.async_listen(self._subject, self._happened))

    @callback
    def _happened(self, happening: Happening) -> None:
        self._trigger_event(happening.type, happening.attributes)
        self.async_write_ha_state()
