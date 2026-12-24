"""The live stream of one household."""

from __future__ import annotations

import asyncio
import random
from typing import TYPE_CHECKING

from .api import MitlistClient, MitlistConnectionError, MitlistCursorError, MitlistError
from .const import LOGGER

if TYPE_CHECKING:
    from .coordinator import HouseholdCoordinator

LONGEST_WAIT = 60


class LiveUpdates:
    """Keeps a stream open and tells the coordinator what it says."""

    def __init__(self, client: MitlistClient, coordinator: HouseholdCoordinator) -> None:
        """Start closed."""
        self.connected = False
        self.reconnects = -1
        # Set once the first try is over, whichever way it went.
        self.tried = asyncio.Event()
        self._client = client
        self._coordinator = coordinator
        self._cursor: str | None = None

    async def async_run(self) -> None:
        """Listen until cancelled.

        A line that drops is taken up again at once. Only when that fails is the
        server taken to be away, and the coordinator asked to look.
        """
        failures = 0
        while True:
            wait: float | None = None
            opened = False
            try:
                async for frame in self._client.async_stream(
                    self._coordinator.household_id, self._cursor
                ):
                    if not opened:
                        opened, failures = True, 0
                        self._opened()
                    if frame.cursor:
                        self._cursor = frame.cursor
                    if frame.event:
                        self._coordinator.async_handle_event(frame.event)
                LOGGER.debug("The live stream ended")
            except MitlistCursorError:
                self._cursor = None
                continue
            except MitlistConnectionError as err:
                LOGGER.debug("The live stream dropped: %s", err)
                wait = err.retry_after
            except MitlistError as err:
                # A dead token or a household that is gone: reading will tell.
                LOGGER.debug("The live stream was refused: %s", err)
                wait = LONGEST_WAIT
            if not opened:
                failures += 1
                self._failed(failures)
            await asyncio.sleep(wait or min(LONGEST_WAIT, 2**failures) * random.uniform(0.5, 1))

    def _opened(self) -> None:
        resumed = self._cursor is not None
        self.connected = True
        self.reconnects += 1
        self.tried.set()
        self._coordinator.async_stream_opened(resumed)

    def _failed(self, failures: int) -> None:
        self.tried.set()
        if self.connected or failures == 1:
            self.connected = False
            self._coordinator.async_stream_lost()
