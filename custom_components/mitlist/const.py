"""Constants for mitlist."""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum
import logging
from typing import Final

DOMAIN: Final = "mitlist"
LOGGER: Final = logging.getLogger(__package__)

HOSTED_URL: Final = "https://api.mitlist.me"
CONF_HOUSEHOLDS: Final = "households"

# How often everything is read again while the live stream stands, and
# without it.
SAFETY_INTERVAL: Final = timedelta(minutes=30)
POLL_INTERVAL: Final = timedelta(minutes=5)

# How far ahead the calendars look for their next event.
AGENDA_DAYS: Final = 31


class Area(StrEnum):
    """A part of a household that is read, and can be refused, by itself."""

    HOUSEHOLD = "household"
    LISTS = "lists"
    CHORES = "chores"
    AGENDA = "agenda"
    MONEY = "money"
    PINWALL = "pinwall"
    NEWS = "news"
