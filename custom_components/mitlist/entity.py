"""What all mitlist entities share."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, Area
from .coordinator import HouseholdCoordinator
from .models import HouseholdData


class MitlistEntity(CoordinatorEntity[HouseholdCoordinator]):
    """An entity on a household's device."""

    _attr_has_entity_name = True
    area: Area

    def __init__(self, coordinator: HouseholdCoordinator, key: str) -> None:
        """Take the id from the household, so it survives the config entry."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.household_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.household_id)},
            name=coordinator.household.name,
            manufacturer="mitlist",
            model="Household",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=coordinator.features.get("web_app_url") or None,
        )

    @property
    def data(self) -> HouseholdData:
        """Return the household as it was last read."""
        return self.coordinator.data

    @property
    def available(self) -> bool:
        """Return whether this entity's part of the household could be read."""
        return super().available and self.area not in self.data.failed


class ThingEntity(MitlistEntity):
    """An entity about one thing that can be renamed or go away: a list, a chore, a person."""

    # The word that starts its id; one entity class per word.
    kind: str
    # The placeholder its name has in the translations; without one the
    # thing's own name is the entity's name.
    placeholder: str | None = None

    def __init__(self, coordinator: HouseholdCoordinator, thing_id: str) -> None:
        """Remember which thing."""
        super().__init__(coordinator, f"{self.kind}_{thing_id}")
        self.thing_id = thing_id
        self._called = self.thing_name or ""
        self._take_name()

    @property
    def thing_name(self) -> str | None:
        """Return what the thing is called now; None when it is gone."""
        raise NotImplementedError

    def _take_name(self) -> None:
        if self.placeholder:
            self._attr_translation_placeholders = {self.placeholder: self._called}
        else:
            self._attr_name = self._called

    @property
    def available(self) -> bool:
        """Return whether the thing is still there."""
        return super().available and self.thing_name is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        if (name := self.thing_name) and name != self._called:
            before, self._called = self._called, name
            self._take_name()
            self._renamed(before)
            # The name is worked out once and then kept, here and in the registry.
            self.__dict__.pop("name", None)
            if self.registry_entry:
                er.async_get(self.hass).async_update_entity(
                    self.entity_id, original_name=str(self.name)
                )
        super()._handle_coordinator_update()

    @callback
    def _renamed(self, before: str) -> None:
        """Do what else a new name asks for."""


@callback
def async_add_fixed(
    coordinator: HouseholdCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    entities: Sequence[MitlistEntity],
) -> None:
    """Add the entities every household has, except what the token may not see."""
    denied = coordinator.data.denied
    async_add_entities(entity for entity in entities if entity.area not in denied)
    registry = er.async_get(coordinator.hass)
    domain = async_get_current_platform().domain
    for entity in entities:
        if entity.area in denied and (
            entity_id := registry.async_get_entity_id(domain, DOMAIN, entity.unique_id or "")
        ):
            registry.async_remove(entity_id)


@callback
def async_follow(
    coordinator: HouseholdCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    make: type[ThingEntity],
    things: Callable[[HouseholdData], Iterable[str]],
) -> None:
    """Keep one entity per thing: add what is new, remove what is gone."""
    registry = er.async_get(coordinator.hass)
    entry = coordinator.config_entry
    domain = async_get_current_platform().domain
    prefix = f"{coordinator.household_id}_{make.kind}_"
    known: set[str] = set()

    @callback
    def follow() -> None:
        data = coordinator.data
        if not coordinator.last_update_success or make.area in data.failed:
            return
        now = set() if make.area in data.denied else set(things(data))
        if fresh := now - known:
            async_add_entities(make(coordinator, thing) for thing in things(data) if thing in fresh)
        known.clear()
        known.update(now)
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                entity.domain == domain
                and entity.unique_id.startswith(prefix)
                and entity.unique_id.removeprefix(prefix) not in now
            ):
                registry.async_remove(entity.entity_id)

    follow()
    entry.async_on_unload(coordinator.async_add_listener(follow))
