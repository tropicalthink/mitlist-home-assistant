"""What just happened in a household, from its own feed.

The live stream only says that something changed. The feed knows who did what,
so an automation can tell milk on the list from a payment.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.util import dt as dt_util

from .api import Json, MitlistClient
from .const import SAFETY_INTERVAL, Area
from .models import HouseholdData

# What is older when it is first seen is history, not news. Longer than the time
# between two reads, as the stream does not tell everything the feed does.
MAX_AGE: Final = SAFETY_INTERVAL + timedelta(minutes=5)

# The feed's kind: the event entity it belongs to, and its type there.
KINDS: Final[dict[str, tuple[str, str]]] = {
    "list_item_added": ("lists", "item_added"),
    "list_item_checked": ("lists", "item_checked"),
    "chore_completed": ("chores", "done"),
    "chore_skipped": ("chores", "skipped"),
    "chore_rescheduled": ("chores", "moved"),
    "chore_handed_on": ("chores", "handed_on"),
    "meal_plan_created": ("meals", "meal_planned"),
    "recipe_added": ("meals", "recipe_added"),
    "expense_created": ("money", "expense_added"),
    "expense_edited": ("money", "expense_changed"),
    "expense_deleted": ("money", "expense_deleted"),
    "settlement_sent": ("money", "payment_sent"),
    "settlement_confirmed": ("money", "payment_confirmed"),
    "settlement_declined": ("money", "payment_declined"),
    "pinwall_post_created": ("pinwall", "note_pinned"),
    "member_joined": ("household", "joined"),
    "member_restored": ("household", "returned"),
    "member_left": ("household", "left"),
    "member_removed": ("household", "removed"),
    "member_away": ("household", "away"),
}


@dataclass(frozen=True, slots=True)
class Happening:
    """Something somebody did."""

    subject: str
    type: str
    attributes: dict[str, Any]


type Listener = Callable[[Happening], None]


class News:
    """Reads the feed and tells the event entities what is new."""

    def __init__(self, client: MitlistClient, household: str) -> None:
        """Start knowing nothing."""
        self._client = client
        self._household = household
        self._seen: set[tuple[str, str, str]] | None = None
        self._listeners: dict[str, list[Listener]] = {}
        self._lock = asyncio.Lock()

    @callback
    def async_listen(self, subject: str, listener: Listener) -> CALLBACK_TYPE:
        """Call somebody when something happens."""
        listeners = self._listeners.setdefault(subject, [])
        listeners.append(listener)
        return lambda: listeners.remove(listener)

    async def async_read(self, data: HouseholdData) -> None:
        """Read the last minutes of the feed and pass on what was not there last time.

        The first read only remembers: what happened before is not news.
        """
        async with self._lock:
            await self._async_read(data)

    async def _async_read(self, data: HouseholdData) -> None:
        since = dt_util.utcnow() - MAX_AGE
        recent: list[Json] = []
        before: str | None = None
        while True:
            page = await self._client.async_get_news(self._household, before)
            events = page.get("events") or []
            fresh = [e for e in events if _when(e) >= since]
            recent.extend(fresh)
            before = page.get("next_before")
            if not before or len(fresh) < len(events):
                break
        seen, self._seen = self._seen, {_key(e) for e in recent}
        if seen is None:
            return
        for event in sorted(recent, key=_when):
            if _key(event) in seen or (happening := _happening(event, data)) is None:
                continue
            for listener in list(self._listeners.get(happening.subject, ())):
                listener(happening)
            # An event's state is its time in milliseconds: two in one would be one.
            await asyncio.sleep(0.002)


def _when(event: Json) -> datetime:
    return datetime.fromisoformat(event["created_at"])


def _key(event: Json) -> tuple[str, str, str]:
    return event["type"], event["id"], event["created_at"]


def _happening(event: Json, data: HouseholdData) -> Happening | None:
    """Turn a line of the feed into what an automation wants to know."""
    if event["type"] not in KINDS:
        return None
    subject, kind = KINDS[event["type"]]
    if subject == "money" and Area.MONEY in data.denied:
        return None
    title = event.get("title")
    about: dict[str, Any] = {
        "person": data.person(event.get("user_id")) or event.get("user_name"),
        "person_id": event.get("user_id"),
    }
    target = data.person(event.get("target_user_id")) or event.get("target_user_name")
    match subject:
        case "lists":
            about |= {"item": title, "list": event.get("context"), "list_id": event["entity_id"]}
        case "chores":
            about |= {"chore": title, "chore_id": event["entity_id"]}
            if kind == "handed_on":
                about["to"] = target
            if kind == "moved" and event.get("due_at"):
                due = datetime.fromisoformat(event["due_at"]).astimezone(data.household.zone)
                about["due"] = due.date().isoformat()
        case "meals" if kind == "meal_planned":
            meal = next((e for e in data.agenda if e.id == event["entity_id"]), None)
            about |= {
                "meal": meal.title if meal else None,
                "date": meal.when.isoformat() if meal else None,
                "slot": event.get("context"),
            }
        case "meals":
            about["recipe"] = title
        case "money":
            about |= _money(event, data, title, target)
        case "pinwall":
            about["note"] = title
        case "household" if kind == "away":
            until = event.get("due_at")
            about |= {"from": event.get("context"), "until": until[:10] if until else None}
        case "household" if kind in ("removed", "returned"):
            about = {
                "person": target,
                "person_id": event.get("target_user_id"),
                "by": about["person"],
            }
    return Happening(subject, kind, about)


def _money(event: Json, data: HouseholdData, title: str | None, target: str | None) -> Json:
    if event["entity_type"] == "settlement":
        # The feed names who acted; which way the money went is in the context.
        payer, payee = event.get("user_name"), target
        if event.get("context") == "from":
            payer, payee = payee, payer
        return {
            "from": payer,
            "to": payee,
            "payment_id": event["entity_id"],
            "amount": (event.get("amount") or 0) / 100,
            "currency": event.get("currency"),
        }
    change = event.get("change") or {}
    expense = data.expenses.get(event["entity_id"])
    amount = event.get("amount") or (expense.amount if expense else change.get("amount_after"))
    about: Json = {
        "description": title,
        "amount": amount / 100 if amount else None,
        "currency": event.get("currency")
        or (expense.currency if expense else change.get("currency")),
    }
    if changed := change.get("changed"):
        about["changed"] = changed
    return about
