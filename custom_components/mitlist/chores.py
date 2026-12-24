"""What can be done with a chore's turn."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .api import Json, MitlistError, MitlistRequestError
from .const import DOMAIN, Area
from .coordinator import HouseholdCoordinator
from .models import Chore, Turn


def shown_turn(chore: Chore) -> Turn:
    """Return the open turn; a chore that is nobody's in particular has none."""
    if chore.turn is None:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="no_turn")
    return chore.turn


async def async_finish_chore(coordinator: HouseholdCoordinator, chore: Chore) -> None:
    """Do the turn that is shown; a housemate who was faster did it already."""
    try:
        await coordinator.client.request(
            "POST",
            f"/chores/{chore.id}/complete",
            coordinator.household_id,
            body={},
            params={"assignment_id": chore.turn.id if chore.turn else None},
        )
    except MitlistRequestError as err:
        if err.status != 409:
            raise coordinator.explain(err) from err
    except MitlistError as err:
        raise coordinator.explain(err) from err
    await coordinator.async_read([Area.CHORES])


async def async_undo_chore(coordinator: HouseholdCoordinator, chore: Chore) -> None:
    """Take back that the last turn was done."""
    await coordinator.async_do(
        "POST",
        f"/chores/{chore.id}/undo",
        {},
        params={"assignment_id": chore.last.id if chore.last else None},
        touches=[Area.CHORES],
    )


async def async_move_chore(
    coordinator: HouseholdCoordinator,
    chore: Chore,
    *,
    day: date | None = None,
    person_id: str | None = None,
) -> None:
    """Move a chore's open turn to another day or person."""
    shown_turn(chore)
    body: Json = {}
    if day:
        body["due_date"] = _due_on(chore, day, coordinator).isoformat()
    if person_id:
        body["assignee_id"] = person_id
    await coordinator.async_do("PATCH", f"/chores/{chore.id}/pending", body, touches=[Area.CHORES])


def _due_on(chore: Chore, day: date, coordinator: HouseholdCoordinator) -> datetime:
    """Return the moment of a day a turn is due: at its old time, unless one is given.

    The server refuses a moment that has passed, so for today it is the end of
    the day when that time is over.
    """
    zone = coordinator.household.zone
    now = dt_util.now(zone)
    if isinstance(day, datetime):
        due = day.astimezone(zone)
        day = due.date()
    else:
        at = chore.due.timetz().replace(tzinfo=None) if chore.due else time()
        due = datetime.combine(day, at, zone)
    if day < now.date():
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="past_day")
    if due < now + timedelta(minutes=1):
        due = datetime.combine(day, time(23, 59, 59), zone)
    return due
