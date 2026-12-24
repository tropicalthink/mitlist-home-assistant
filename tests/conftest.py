"""What the tests share."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.const import CONF_HOUSEHOLDS, DOMAIN
from custom_components.mitlist.coordinator import HouseholdCoordinator

from .fake import HOME, FakeServer

URL = "https://mitlist.example.com"


@pytest.fixture(scope="session")
def mock_bluetooth_adapters() -> None:
    """Take the place of a fixture every test gets and none here needs.

    The original patches a Bluetooth library that has to be there in the very
    version Home Assistant was built with.
    """


@pytest.fixture(autouse=True)
def _setup(enable_custom_integrations: None, freezer: FrozenDateTimeFactory) -> None:
    """Load the integration. It is Wednesday morning, eleven o'clock in Berlin."""
    freezer.move_to("2026-12-16T10:00:00+00:00")


@pytest.fixture
def server() -> Iterator[FakeServer]:
    """A server that both the dialogs and the integration talk to."""
    fake = FakeServer()
    with (
        patch("custom_components.mitlist.async_get_clientsession", return_value=fake),
        patch("custom_components.mitlist.config_flow.async_get_clientsession", return_value=fake),
        # A stream that dropped is taken up again a thousand times sooner.
        patch("custom_components.mitlist.stream.random.uniform", return_value=0.001),
    ):
        yield fake


@pytest.fixture
async def entry(hass: HomeAssistant, server: FakeServer) -> AsyncIterator[MockConfigEntry]:
    """An entry that is not set up yet."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    made = MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        data={CONF_URL: URL, CONF_TOKEN: "good", CONF_VERIFY_SSL: True},
        options={CONF_HOUSEHOLDS: [HOME]},
    )
    made.add_to_hass(hass)
    yield made
    if made in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(made.entry_id)


async def start(hass: HomeAssistant, entry: MockConfigEntry) -> HouseholdCoordinator:
    """Set the entry up, for a test that changes the server first."""
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    return entry.runtime_data.households[HOME]


@pytest.fixture
async def home(hass: HomeAssistant, entry: MockConfigEntry) -> HouseholdCoordinator:
    """The household called Home, set up."""
    return await start(hass, entry)


type Pass = Callable[[float], Any]


@pytest.fixture
def later(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> Pass:
    """Let time pass. The loop's own clock is frozen too, so its timers follow."""

    async def pass_time(seconds: float, steps: int = 150) -> None:
        await hass.async_block_till_done()
        freezer.tick(seconds)
        for step in range(steps):
            # What is read from the disk needs real time.
            await (asyncio.sleep(0) if step % 10 else asyncio.to_thread(int))
            freezer.tick(0.002)
        await hass.async_block_till_done()

    return pass_time
