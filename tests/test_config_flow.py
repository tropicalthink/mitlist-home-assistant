"""The dialogs."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.const import CONF_HOUSEHOLDS, DOMAIN
from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import URL
from .fake import CABIN, HOME, FakeServer, Refusal, lost

ANSWERS = {CONF_URL: "mitlist.example.com/", CONF_TOKEN: " good ", CONF_VERIFY_SSL: True}


async def open_dialog(hass: HomeAssistant, answers: dict[str, Any] | None = None) -> Any:
    """Add the integration."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert (flow["type"], flow["step_id"], flow["errors"]) == (FlowResultType.FORM, "user", {})
    return await hass.config_entries.flow.async_configure(flow["flow_id"], answers or ANSWERS)


async def test_one_household(hass: HomeAssistant, server: FakeServer) -> None:
    """There is nothing to choose."""
    done = await open_dialog(hass)
    await hass.async_block_till_done()
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert (done["title"], done["options"]) == ("Home", {CONF_HOUSEHOLDS: [HOME]})
    assert done["data"] == {CONF_URL: URL, CONF_TOKEN: "good", CONF_VERIFY_SSL: True}
    again = await open_dialog(hass)
    assert (again["type"], again["reason"]) == (FlowResultType.ABORT, "already_configured")
    # A household more is another entry's.
    server.covered = [HOME, CABIN]
    more = await open_dialog(hass)
    more = await hass.config_entries.flow.async_configure(
        more["flow_id"], {CONF_HOUSEHOLDS: [CABIN]}
    )
    assert more["title"] == "Cabin"
    await hass.async_block_till_done()


async def test_two_households(hass: HomeAssistant, server: FakeServer) -> None:
    """At least one has to be chosen."""
    server.covered = [HOME, CABIN]
    form = await open_dialog(hass)
    assert form["step_id"] == "households"
    form = await hass.config_entries.flow.async_configure(form["flow_id"], {CONF_HOUSEHOLDS: []})
    assert form["errors"] == {CONF_HOUSEHOLDS: "choose_one"}
    done = await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_HOUSEHOLDS: [HOME, CABIN]}
    )
    assert done["title"] == "Home, Cabin"
    await hass.async_block_till_done()
    assert done["result"].state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("path", "answer", "errors"),
    [
        ("GET /groups", Refusal(401, "no"), {CONF_TOKEN: "invalid_auth"}),
        ("GET /groups", Refusal(403, "lacks scope"), {CONF_TOKEN: "no_households"}),
        ("GET /groups", "[]", {CONF_TOKEN: "no_households"}),
        ("GET /groups", Refusal(400, "no"), {"base": "unknown"}),
        ("GET /oauth", "<html>", {"base": "cannot_connect"}),
    ],
)
async def test_mistakes(
    hass: HomeAssistant,
    server: FakeServer,
    path: str,
    answer: Refusal | str,
    errors: dict[str, str],
) -> None:
    """The dialog says what is wrong, and goes on once it is right."""
    server.instead[path] = answer
    form = await open_dialog(hass)
    assert form["errors"] == errors
    server.instead.clear()
    form = await hass.config_entries.flow.async_configure(
        form["flow_id"], {**ANSWERS, CONF_URL: "ftp://x"}
    )
    assert form["errors"] == {CONF_URL: "invalid_url"}
    done = await hass.config_entries.flow.async_configure(form["flow_id"], ANSWERS)
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def test_a_new_token(
    hass: HomeAssistant, server: FakeServer, entry: MockConfigEntry, home: HouseholdCoordinator
) -> None:
    """The dialog opens without an error and takes a token for the same households."""
    form = await entry.start_reauth_flow(hass)
    assert (form["step_id"], form["errors"]) == ("reauth_confirm", {})
    server.token = "better"
    flows = hass.config_entries.flow
    form = await flows.async_configure(form["flow_id"], {CONF_TOKEN: "worse"})
    assert form["errors"] == {CONF_TOKEN: "invalid_auth"}
    server.covered = [CABIN]
    form = await flows.async_configure(form["flow_id"], {CONF_TOKEN: "better"})
    assert form["errors"] == {CONF_TOKEN: "other_households"}
    server.covered = [HOME]
    done = await flows.async_configure(form["flow_id"], {CONF_TOKEN: "better"})
    assert done["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data == {CONF_URL: URL, CONF_TOKEN: "better", CONF_VERIFY_SSL: True}
    assert entry.state is ConfigEntryState.LOADED


async def test_another_address(
    hass: HomeAssistant, server: FakeServer, entry: MockConfigEntry, home: HouseholdCoordinator
) -> None:
    """An empty token keeps the one there is."""
    form = await entry.start_reconfigure_flow(hass)
    flows = hass.config_entries.flow
    form = await flows.async_configure(
        form["flow_id"], {CONF_URL: "ftp://x", CONF_VERIFY_SSL: True}
    )
    assert form["errors"] == {CONF_URL: "invalid_url"}
    moved = {CONF_URL: "http://10.0.0.2:8080", CONF_VERIFY_SSL: False}
    server.down = lost()
    form = await flows.async_configure(form["flow_id"], moved)
    assert form["errors"] == {"base": "cannot_connect"}
    server.down = None
    done = await flows.async_configure(form["flow_id"], moved)
    assert done["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.data == {**moved, CONF_TOKEN: "good"}


async def test_other_households(
    hass: HomeAssistant, server: FakeServer, entry: MockConfigEntry, home: HouseholdCoordinator
) -> None:
    """The options add and remove households."""
    server.covered = [HOME, CABIN]
    form = await hass.config_entries.options.async_init(entry.entry_id)
    flows = hass.config_entries.options
    form = await flows.async_configure(form["flow_id"], {CONF_HOUSEHOLDS: []})
    assert form["errors"] == {CONF_HOUSEHOLDS: "choose_one"}
    done = await flows.async_configure(form["flow_id"], {CONF_HOUSEHOLDS: [HOME, CABIN]})
    assert done["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert set(entry.runtime_data.households) == {HOME, CABIN}
    server.down = lost()
    gone = await flows.async_init(entry.entry_id)
    assert (gone["type"], gone["reason"]) == (FlowResultType.ABORT, "cannot_connect")
    server.down = None
