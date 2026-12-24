"""Binary sensors: somebody is shopping, and whether the live line stands."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .entity import MitlistEntity, async_add_fixed

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    for coordinator in entry.runtime_data.households.values():
        async_add_fixed(
            coordinator, async_add_entities, [Shopping(coordinator), LiveLine(coordinator)]
        )


class Shopping(MitlistEntity, BinarySensorEntity):
    """On while somebody in the household is shopping."""

    area = Area.HOUSEHOLD
    _attr_translation_key = "shopping"

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        """Name it."""
        super().__init__(coordinator, "shopping")

    @property
    def available(self) -> bool:
        """Return whether the live line, the only one to tell, stands."""
        return super().available and self.coordinator.live.connected

    @property
    def is_on(self) -> bool:
        """Return whether somebody is shopping."""
        return bool(self.data.shoppers)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return who shops, and for which lists."""
        data = self.data
        lists = {i: None for shopper in data.shoppers for i in shopper.list_ids}
        return {
            "people": [name for s in data.shoppers if (name := data.person(s.person_id))],
            "lists": [data.lists[i].name for i in lists if i in data.lists],
        }


class LiveLine(MitlistEntity, BinarySensorEntity):
    """On while changes arrive as they happen."""

    area = Area.HOUSEHOLD
    _attr_translation_key = "live_updates"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        """Name it."""
        super().__init__(coordinator, "live_updates")

    @property
    def available(self) -> bool:
        """Return always: that the line is down is what it is there to say."""
        return True

    @property
    def is_on(self) -> bool:
        """Return whether the line stands."""
        return self.coordinator.live.connected
