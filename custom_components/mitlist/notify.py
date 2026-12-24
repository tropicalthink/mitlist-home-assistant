"""The pinwall as a place to leave a message for the household."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import Area
from .coordinator import HouseholdCoordinator, MitlistConfigEntry
from .entity import MitlistEntity, async_add_fixed

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MitlistConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a pinwall for every household."""
    for coordinator in entry.runtime_data.households.values():
        async_add_fixed(coordinator, async_add_entities, [Pinwall(coordinator)])


class Pinwall(MitlistEntity, NotifyEntity):
    """Pins what it is told."""

    area = Area.PINWALL
    _attr_translation_key = "pinwall"
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, coordinator: HouseholdCoordinator) -> None:
        """Name it."""
        super().__init__(coordinator, "pinwall")

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Pin a note."""
        await async_pin(self.coordinator, f"{title}\n{message}" if title else message)


async def async_pin(
    coordinator: HouseholdCoordinator, note: str, remind_at: str | None = None
) -> None:
    """Pin a note, with a reminder if there is a time."""
    body = {"group_id": coordinator.household_id, "content": note}
    if remind_at:
        body["remind_at"] = remind_at
    await coordinator.async_do(
        "POST", "/pinwall/posts", body, touches=[Area.AGENDA] if remind_at else ()
    )
