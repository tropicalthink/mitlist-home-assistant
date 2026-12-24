"""mitlist: the lists, chores, meals and money of a household."""

from __future__ import annotations

import asyncio

from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import MitlistAuthError, MitlistClient, MitlistError
from .const import CONF_HOUSEHOLDS, DOMAIN, LOGGER
from .coordinator import HouseholdCoordinator, MitlistConfigEntry, MitlistRuntime
from .models import Household
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CALENDAR,
    Platform.EVENT,
    Platform.NOTIFY,
    Platform.SENSOR,
    Platform.TODO,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MitlistConfigEntry) -> bool:
    """Connect to a mitlist server."""
    client = MitlistClient(
        async_get_clientsession(hass, entry.data[CONF_VERIFY_SSL]),
        entry.data[CONF_URL],
        entry.data[CONF_TOKEN],
    )
    try:
        features, answer = await asyncio.gather(
            client.async_get_features(), client.async_get_households()
        )
    except MitlistAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except MitlistError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err

    reachable = [await Household.async_read(raw) for raw in answer]
    households = _still_there(hass, entry, reachable)
    coordinators = {
        household.id: HouseholdCoordinator(hass, entry, client, household, features)
        for household in households
    }
    for coordinator in coordinators.values():
        entry.async_on_unload(coordinator.async_shutdown)
    await asyncio.gather(*(coordinator.async_start() for coordinator in coordinators.values()))
    entry.runtime_data = MitlistRuntime(client, features, coordinators)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for coordinator in coordinators.values():
        _follow_name(hass, coordinator)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: MitlistConfigEntry) -> bool:
    """Disconnect."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: MitlistConfigEntry) -> None:
    """Take the entry's repair along."""
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: MitlistConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Let a person delete a device that is no longer one of the entry's households."""
    return not any((DOMAIN, household) in device.identifiers for household in _chosen(entry))


def _chosen(entry: MitlistConfigEntry) -> list[str]:
    chosen: list[str] = entry.options[CONF_HOUSEHOLDS]
    return chosen


def _issue_id(entry: MitlistConfigEntry) -> str:
    return f"no_household_{entry.entry_id}"


@callback
def _still_there(
    hass: HomeAssistant, entry: MitlistConfigEntry, reachable: list[Household]
) -> list[Household]:
    """Return the chosen households the token still covers; forget the others.

    When none is left the entry is kept as it is, so that being let in again is
    enough, and a repair says what happened.
    """
    chosen = _chosen(entry)
    here = [household for household in reachable if household.id in chosen]
    if not here:
        ir.async_create_issue(
            hass,
            DOMAIN,
            _issue_id(entry),
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="no_household",
            translation_placeholders={"title": entry.title},
        )
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="household_gone")
    ir.async_delete_issue(hass, DOMAIN, _issue_id(entry))

    ids = [household.id for household in here]
    if set(ids) != set(chosen):
        LOGGER.warning("The token no longer covers %d of the households", len(chosen) - len(ids))
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, CONF_HOUSEHOLDS: ids}
        )
    devices = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(devices, entry.entry_id):
        if not any((DOMAIN, household_id) in device.identifiers for household_id in ids):
            devices.async_remove_device(device.id)
    return here


@callback
def _follow_name(hass: HomeAssistant, coordinator: HouseholdCoordinator) -> None:
    """Keep the device's name the household's name."""

    @callback
    def follow() -> None:
        devices = dr.async_get(hass)
        entry_id, name = coordinator.config_entry.entry_id, coordinator.household.name
        for device in dr.async_entries_for_config_entry(devices, entry_id):
            ours = (DOMAIN, coordinator.household_id) in device.identifiers
            if ours and device.name != name:
                devices.async_update_device(device.id, name=name)

    follow()
    coordinator.config_entry.async_on_unload(coordinator.async_add_listener(follow))
