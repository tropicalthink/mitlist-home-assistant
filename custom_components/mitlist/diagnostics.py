"""Diagnostics: how things stand, without a name, an address or a token."""

from __future__ import annotations

from typing import Any

from homeassistant.const import CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant

from .const import CONF_HOUSEHOLDS, HOSTED_URL
from .coordinator import HouseholdCoordinator, MitlistConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: MitlistConfigEntry
) -> dict[str, Any]:
    """Return what helps with a problem."""
    url: str = entry.data[CONF_URL]
    # What the server can do, less what says where it is.
    features = {
        key: value
        for key, value in entry.runtime_data.features.items()
        if isinstance(value, bool | int)
    }
    return {
        "server": "mitlist.me" if url == HOSTED_URL else url.partition(":")[0] + " self-hosted",
        "verify_ssl": entry.data[CONF_VERIFY_SSL],
        "households_chosen": len(entry.options[CONF_HOUSEHOLDS]),
        "features": features,
        "households": [_household(c) for c in entry.runtime_data.households.values()],
    }


def _household(coordinator: HouseholdCoordinator) -> dict[str, Any]:
    data = coordinator.data
    return {
        "last_read_worked": coordinator.last_update_success,
        "last_error": type(coordinator.last_exception).__name__
        if coordinator.last_exception
        else None,
        "live": coordinator.live.connected,
        "live_reconnects": max(coordinator.live.reconnects, 0),
        "time_zone": str(data.household.zone),
        "today": data.today.isoformat(),
        "currency": data.household.currency,
        "not_allowed": sorted(data.denied),
        "could_not_read": sorted(data.failed),
        "may_write": sorted(area for area, may in coordinator.may_write.items() if may),
        "knows_whose_token": data.me is not None,
        "people": len(data.people),
        "lists": [
            {
                "shopping": one.shopping,
                "lines": len(one.items),
                "ticked": sum(item.checked for item in one.items),
            }
            for one in data.lists.values()
        ],
        "chores": [
            {
                "anyone": chore.anyone,
                "hourly": chore.hourly,
                "open_turn": chore.turn is not None,
                "due": chore.due_day.isoformat() if chore.due_day else None,
            }
            for chore in data.chores.values()
        ],
        "agenda": len(data.agenda),
        "payments_waiting": len(data.payments),
        "expenses_this_month": len(data.expenses),
        "shopping_now": len(data.shoppers),
    }
