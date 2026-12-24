"""Setting up, going away, coming back."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist import async_remove_config_entry_device
from custom_components.mitlist.const import CONF_HOUSEHOLDS, DOMAIN
from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import start
from .fake import CABIN, HOME, KIM, SAM, FakeServer, Refusal, lost


def device(hass: HomeAssistant, entry: MockConfigEntry, household: str) -> dr.DeviceEntry | None:
    """Return a household's device."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return next((d for d in devices if (DOMAIN, household) in d.identifiers), None)


async def test_loading_and_unloading(
    hass: HomeAssistant, entry: MockConfigEntry, home: HouseholdCoordinator
) -> None:
    """Nothing is left running."""
    assert entry.state is ConfigEntryState.LOADED
    assert home.data.me == SAM
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


@pytest.mark.parametrize(
    ("path", "answer", "state"),
    [
        ("GET /groups", Refusal(503, "later"), ConfigEntryState.SETUP_RETRY),
        ("GET /groups", Refusal(400, "no"), ConfigEntryState.SETUP_RETRY),
        ("GET /groups", Refusal(401, "no"), ConfigEntryState.SETUP_ERROR),
        ("GET /lists", Refusal(503, "later"), ConfigEntryState.SETUP_RETRY),
        ("GET /lists", Refusal(401, "no"), ConfigEntryState.SETUP_ERROR),
        ("POST /lists", Refusal(503, "later"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_a_bad_start(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    server: FakeServer,
    path: str,
    answer: Refusal,
    state: ConfigEntryState,
) -> None:
    """A server that is away is tried again; a dead token is asked for."""
    server.instead[path] = answer
    await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert entry.state is state
    asked = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert bool(asked) == (answer.status == 401)
    await hass.async_block_till_done()
    assert server.streams == []


async def test_a_household_out_of_reach(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer, later: Any
) -> None:
    """One of two is forgotten; the last one is a repair."""
    server.covered = [HOME, CABIN]
    hass.config_entries.async_update_entry(entry, options={CONF_HOUSEHOLDS: [HOME, CABIN]})
    await start(hass, entry)
    cabin = device(hass, entry, CABIN)
    assert cabin
    assert not await async_remove_config_entry_device(hass, entry, cabin)
    server.covered = [HOME]
    server.say("member:left", household=CABIN)
    await later(1)
    assert entry.options == {CONF_HOUSEHOLDS: [HOME]}
    assert device(hass, entry, CABIN) is None
    server.covered = []
    server.say("group:updated")
    await later(1)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    issue = f"no_household_{entry.entry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue)
    assert entry.options == {CONF_HOUSEHOLDS: [HOME]}
    server.covered = [HOME]
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert not ir.async_get(hass).async_get_issue(DOMAIN, issue)
    await hass.config_entries.async_remove(entry.entry_id)


async def test_a_new_name(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    server: FakeServer,
    home: HouseholdCoordinator,
    later: Any,
) -> None:
    """The device is called what the household is called."""
    server.households[HOME] = {**server.households[HOME], "name": "The flat"}
    server.say("group:updated")
    await later(1)
    assert device(hass, entry, HOME).name == "The flat"


@pytest.mark.parametrize(
    ("scopes", "missing"),
    [
        ({"finance", "finance:write"}, {"sensor.home_spent_this_month", "calendar.home_bills"}),
        ({"chores", "chores:write"}, {"todo.home_chores", "calendar.home_chores"}),
        ({"activity"}, {"event.home_list_activity", "event.home_money_activity"}),
        ({"calendar"}, {"calendar.home_meals", "sensor.home_dinner_tonight"}),
        ({"lists", "lists:write"}, {"todo.home_groceries"}),
    ],
)
async def test_a_token_with_less(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    server: FakeServer,
    scopes: set[str],
    missing: set[str],
) -> None:
    """One missing right takes away its own entities and nothing else."""
    await start(hass, entry)
    before = {e.entity_id for e in er.async_get(hass).entities.values()}
    assert missing <= before
    server.scopes = server.scopes - scopes
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    after = {e.entity_id for e in er.async_get(hass).entities.values()}
    assert entry.state is ConfigEntryState.LOADED
    assert missing <= before - after
    assert "binary_sensor.home_shopping_now" in after
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_an_older_server(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer, later: Any
) -> None:
    """Without the newer answers there is still nearly everything."""
    server.features = {}
    server.instead["GET /chores/away"] = Refusal(404, "not found")
    for member in server.members[HOME]:
        del member["can_remove"], member["first_joined_at"]
    home = await start(hass, entry)
    assert home.data.away == ()
    # Whose token it is shows in whose turn is "mine".
    assert home.data.me == SAM
    server.members[HOME] = [server.member(KIM, "Kim", "2026-01-01", True)]
    server.say("member:left")
    await later(1)
    assert home.data.people == {KIM: "Kim"}


async def test_a_server_that_is_slow_to_stream(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer
) -> None:
    """Without the stream the household is read every five minutes."""
    server.stream_down = lost()
    home = await start(hass, entry)
    assert not home.live.connected
    assert home.update_interval.total_seconds() == 300
    assert hass.states.get("binary_sensor.home_shopping_now").state == "unavailable"
