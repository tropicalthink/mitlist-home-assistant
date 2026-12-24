"""A made-up mitlist server that answers the way the real one was seen to (see e2e/)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
import json
import re
from typing import Any

import aiohttp

type Json = dict[str, Any]

SAM, KIM = "sam-id", "kim-id"
HOME, CABIN = "home-id", "cabin-id"
READ = {"groups", "lists", "chores", "calendar", "recipes", "activity", "finance"}
WRITE = {"lists:write", "chores:write", "pinwall:write", "meal_plans:write", "finance:write"}


def at(text: str) -> str:
    """Return a moment in UTC the way the server writes it."""
    return datetime.fromisoformat(text).replace(tzinfo=UTC).isoformat().replace("+00:00", "Z")


class Refusal(Exception):  # noqa: N818
    """An answer that says no."""

    def __init__(self, status: int, message: str = "", headers: Json | None = None) -> None:
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}


class Answer:
    """What aiohttp gives back for a request."""

    def __init__(self, status: int = 200, text: str = "", headers: Json | None = None) -> None:
        self.status, self._text, self.headers = status, text, headers or {}
        self.reason = "Some reason"
        self.content: AsyncIterator[bytes] | None = None
        self.before: Callable[[], Any] | None = None

    async def __aenter__(self) -> Answer:
        await asyncio.sleep(0)
        if self.before:
            self.before()
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def text(self) -> str:
        return self._text


class FakeServer:
    """The server, and what stands in for aiohttp's session."""

    def __init__(self) -> None:
        self.token = "good"
        self.scopes = READ | WRITE
        self.features: Json = {
            "web_app_url": "https://app.example.com",
            "meal_plan_entries": True,
            "api_level": 4,
        }
        self.down: Exception | None = None
        self.stream_down: Exception | Refusal | None = None
        # A path's beginning, and what is answered instead.
        self.instead: dict[str, Refusal | str] = {}
        self.calls: list[tuple[str, str, Json | None, Json]] = []
        self.streams: list[tuple[str, asyncio.Queue[bytes | Exception | None], Json]] = []
        self.shopping: dict[str, list[Json]] = {}
        self.households = {
            HOME: {"id": HOME, "name": "Home", "currency": "EUR", "time_zone": "Europe/Berlin"},
            CABIN: {"id": CABIN, "name": "Cabin", "currency": "USD", "time_zone": "Not/AZone"},
        }
        self.covered = [HOME]
        self.members = {
            household: [
                self.member(SAM, "Sam Example", "2026-01-01", False),
                self.member(KIM, "Kim", "2026-02-01", True),
            ]
            for household in (HOME, CABIN)
        }
        self.lists: list[Json] = [
            {"id": "l1", "group_id": HOME, "name": "Groceries", "type": "shopping"},
            {"id": "l2", "group_id": HOME, "name": "Repairs", "type": "todo"},
            {
                "id": "l3",
                "group_id": HOME,
                "name": "Old",
                "type": "todo",
                "archived_at": at("2026-01-01"),
            },
        ]
        self.items: dict[str, list[Json]] = {"l1": [], "l2": []}
        self.add("l1", "Butter")
        self.add("l1", "Oats", quantity=1.5, unit="kg", note="the big ones")
        self.add("l1", "Tea", checked=True)
        self.chores: dict[str, list[Json]] = {
            HOME: [
                self.chore(
                    "c1",
                    "Bins",
                    pending=self.turn("t1", SAM, "2026-12-16T18:00"),
                    last=self.turn("t0", KIM, "2026-12-09T18:00", done="2026-12-09T19:00", by=SAM),
                    next_=KIM,
                    description="The brown one",
                ),
                self.chore(
                    "c2",
                    "Dishes",
                    assignment_type="no-assignment",
                    frequency="daily",
                    last=self.turn("d0", KIM, None, done="2026-12-14T20:00"),
                ),
                self.chore("c3", "Windows", pending=self.turn("t3", KIM, "2026-12-01T08:00")),
                self.chore("c4", "Attic", pending=None),
                self.chore(
                    "c5",
                    "Medicine",
                    frequency="hourly",
                    pending=self.turn("t5", KIM, "2026-12-16T15:30"),
                ),
                self.chore("c6", "Retired", pending=None, is_active=False),
            ],
            CABIN: [],
        }
        self.away: list[Json] = [
            {"user_id": KIM, "starts_on": "2026-12-20", "ends_on": "2026-12-24"}
        ]
        self.agenda: list[Json] = [
            self.meal("m1", "2026-12-16", "Lasagne", recipe="r1", servings=2, cook=KIM),
            self.meal("m2", "2026-12-17", "Restes", kind="leftovers", note="from today"),
            self.meal("m3", "2026-12-18", "Out", kind="out"),
            self.meal("m4", "2026-12-16", "Porridge", recipe="r2", slot="breakfast"),
            {
                "id": "pinwall_p1",
                "type": "pinwall_reminder",
                "title": "Plumber\ncomes",
                "date": at("2026-12-17T08:30"),
            },
            {
                "id": "b1",
                "type": "recurring_expense",
                "title": "Rent",
                "date": at("2026-12-31T23:30"),
                "recurring_expense": {"payer_id": SAM, "amount": 120000, "currency": "EUR"},
            },
            {"id": "x", "type": "chore", "title": "Bins", "date": at("2026-12-16T18:00")},
        ]
        self.balances = [{"user_id": SAM, "total": 2050}, {"user_id": KIM, "total": -2050}]
        self.payments: list[Json] = [
            self.payment("s1", KIM, SAM, 1000, by=KIM),
            self.payment("s2", SAM, KIM, 500, by=SAM),
            self.payment("s3", KIM, SAM, 700, by=KIM, status="confirmed"),
        ]
        self.expenses: list[Json] = [
            self.expense("e2", 4000, "2026-12-10T12:00"),
            self.expense("e1", 9900, "2026-11-10T12:00"),
        ]
        self.feed: list[Json] = [
            self.news("list_item_added", "old", "2026-12-16T09:50", title="Butter", entity="l1")
        ]
        self.recipes: list[Json] = [
            {"id": "r1", "title": "Lasagne", "servings": 4, "total_time": 60, "tags": ["oven"]},
            {"id": "r2", "title": "Pea soup", "servings": 4, "prep_time": 5, "cook_time": 20},
            {"id": "r3", "title": "Fish soup", "servings": 0, "source_url": "https://x.example"},
        ]

    # Making things

    def member(self, who: str, name: str, since: str, can_remove: bool) -> Json:
        return {
            "user_id": who,
            "display_name": name,
            "first_joined_at": at(since),
            "can_remove": can_remove,
        }

    def add(self, list_id: str, name: str, **more: Any) -> Json:
        items = self.items[list_id]
        item = {
            "id": f"{list_id}-{len(items) + 1}",
            "name": name,
            "quantity": 1,
            "checked": False,
            "position": len(items),
            **more,
        }
        items.append(item)
        return item

    def turn(
        self, turn: str, who: str, due: str | None, *, done: str | None = None, by: str = ""
    ) -> Json:
        return {
            "id": turn,
            "user_id": who,
            "due_date": at(due) if due else None,
            "status": "completed" if done else "pending",
            "completed_at": at(done) if done else None,
            "completed_by": by or None,
        }

    def chore(
        self,
        chore: str,
        name: str,
        *,
        pending: Json | None = None,
        last: Json | None = None,
        next_: str | None = None,
        **more: Any,
    ) -> Json:
        return {
            "chore": {
                "id": chore,
                "name": name,
                "frequency": "weekly",
                "period_interval": 1,
                "is_active": True,
                "start_date": at("2026-12-01T08:00"),
                **more,
            },
            "pending_assignment": pending,
            "last_assignment": last,
            "next_assignee_user_id": next_,
            "assigned_to_me": bool(pending and pending["user_id"] == SAM),
        }

    def meal(
        self,
        meal: str,
        day: str,
        title: str,
        *,
        kind: str = "recipe",
        recipe: str | None = None,
        slot: str = "dinner",
        note: str = "",
        servings: int = 0,
        cook: str | None = None,
    ) -> Json:
        about = {
            "slot": slot,
            "kind": kind,
            "recipe_id": recipe,
            "note": note,
            "servings": servings,
            "cook_user_id": cook,
        }
        return {
            "id": meal,
            "type": "meal_plan",
            "title": title,
            "date": at(day),
            "meal_plan": about,
        }

    def payment(
        self, payment: str, giver: str, taker: str, amount: int, *, by: str, status: str = "pending"
    ) -> Json:
        return {
            "id": payment,
            "from_user_id": giver,
            "to_user_id": taker,
            "created_by": by,
            "amount": amount,
            "status": status,
        }

    def expense(self, expense: str, amount: int, when: str, **more: Any) -> Json:
        return {"id": expense, "amount": amount, "currency": "EUR", "date": at(when), **more}

    def news(
        self,
        kind: str,
        event: str,
        when: str,
        *,
        who: str = KIM,
        entity: str = "",
        entity_type: str = "",
        **more: Any,
    ) -> Json:
        return {
            "type": kind,
            "id": event,
            "created_at": at(when),
            "user_id": who,
            "user_name": {SAM: "Sam", KIM: "Kim"}.get(who, "Ash"),
            "entity_type": entity_type,
            "entity_id": entity,
            **more,
        }

    # The live stream

    def say(self, kind: str, payload: Json | None = None, household: str = HOME) -> None:
        """Send an event to everybody who listens."""
        event = {"type": kind, "group_id": household, "payload": payload or {}}
        frame = f"id: {len(self.calls)}\nevent: {kind}\ndata: {json.dumps(event)}\n\n"
        for listening, queue, _ in self.streams:
            if listening == household:
                for line in frame.splitlines(keepends=True):
                    queue.put_nowait(line.encode())

    def hang_up(self, err: Exception | None = None) -> None:
        """End every stream."""
        for _, queue, _ in self.streams:
            queue.put_nowait(err)
        self.streams.clear()

    def get(self, url: str, *, params: Json, headers: Json, timeout: object) -> Answer:
        """Open a stream."""
        answer = Answer()

        def open_() -> None:
            if err := self.down or self.stream_down:
                if not isinstance(err, Refusal):
                    raise err
                answer.status, answer._text = err.status, json.dumps({"error": err.message})
                return
            queue: asyncio.Queue[bytes | Exception | None] = asyncio.Queue()
            queue.put_nowait(b": ping\n")
            queue.put_nowait(b"\n")
            for line in (b"id: 7\n", b"\n"):
                queue.put_nowait(line)
            household = params["group_id"]
            self.streams.append((household, queue, headers))
            answer.content = self._lines(queue)
            if shoppers := self.shopping.get(household):
                self.say("presence:shopping", {"shoppers": shoppers}, household)

        answer.before = open_
        return answer

    async def _lines(self, queue: asyncio.Queue[bytes | Exception | None]) -> AsyncIterator[bytes]:
        try:
            while (line := await queue.get()) is not None:
                if isinstance(line, Exception):
                    raise line
                yield line
        finally:
            self.streams = [stream for stream in self.streams if stream[1] is not queue]

    # Answering

    def request(
        self, method: str, url: str, *, headers: Json, json: Json | None, params: Json, timeout: Any
    ) -> Answer:
        """Stand in for ClientSession.request."""
        answer = Answer()

        def respond() -> None:
            if self.down:
                raise self.down
            path = re.sub(r"^https?://[^/]+/api/v1", "", url)
            if method != "GET":
                self.calls.append((method, path, json, params))
            else:
                self.calls.append((method, path, None, params))
            try:
                found = self._answer(method, path, headers, json or {}, params)
            except Refusal as err:
                answer.status, answer.headers = err.status, err.headers
                answer._text = _dump({"error": err.message}) if err.message else "<html>"
            else:
                answer._text = found if isinstance(found, str) else _dump(found)

        answer.before = respond
        return answer

    def did(self, method: str = "", path: str = "") -> list[tuple[str, str, Json | None, Json]]:
        """Return the requests like this, changes only unless a GET is asked for."""
        return [
            call
            for call in self.calls
            if (
                (call[0] == method if method else call[0] != "GET")
                and call[1].startswith(path)
                and "00000000" not in call[1]
                and call[2] != {}
            )
            or (method and call[0] == method and call[1] == path)
        ]

    def _need(self, scope: str) -> None:
        if scope not in self.scopes:
            raise Refusal(403, f"integration credential lacks {scope} scope: permission denied")

    def _answer(self, method: str, path: str, headers: Json, body: Json, params: Json) -> Any:
        for beginning, answer in self.instead.items():
            if f"{method} {path}".startswith(beginning):
                if isinstance(answer, Refusal):
                    raise answer
                return answer
        if path == "/oauth/providers":
            return self.features
        if headers["Authorization"] != f"Bearer {self.token}":
            raise Refusal(401, "invalid token")
        household = params.get("group_id") or headers.get("X-Mitlist-Group-ID") or HOME
        if path == "/groups":
            self._need("groups")
            return [self.households[i] for i in self.covered]
        if household not in self.covered:
            raise Refusal(403, "permission denied")
        area = path.split("/")[1]
        if method != "GET":
            return self._change(method, path, body, area)
        self._need({"expenses": "finance"}.get(area, area))
        match path.split("/")[1:]:
            case ["groups", household]:
                return self.households[household]
            case ["groups", household, "members"]:
                return self.members[household]
            case ["lists"]:
                return self._page([a for a in self.lists if a["group_id"] == household], params)
            case ["lists", list_id, "items"]:
                if list_id not in self.items:
                    raise Refusal(404, "list not found")
                return self._page(self.items[list_id], params)
            case ["chores", "current"]:
                return self._page(self.chores[household], params)
            case ["chores", "away"]:
                return self.away
            case ["calendar"]:
                first, last = params["from"], params["to"]
                return {
                    "events": [e for e in self.agenda if first <= e["date"][:10] <= last]
                    if household == HOME
                    else None
                }
            case ["finance", "summary"]:
                return {"balances": self.balances}
            case ["finance", "settlements"]:
                return self.payments
            case ["expenses"]:
                return self._page(self.expenses, params)
            case ["activity"]:
                newest = sorted(self.feed, key=lambda e: e["created_at"], reverse=True)
                skip = int(params.get("before", 0))
                page = newest[skip : skip + params["limit"]]
                more = skip + len(page) < len(newest)
                return {"events": page, "next_before": str(skip + len(page)) if more else None}
            case ["recipes"]:
                wanted = (params.get("q") or "").casefold()
                return self._page([r for r in self.recipes if wanted in r["title"].lower()], params)
        raise Refusal(404, "not found")

    def _page(self, rows: list[Json], params: Json) -> list[Json] | None:
        return rows[params["offset"] : params["offset"] + params["limit"]] or None

    def _change(self, method: str, path: str, body: Json, area: str) -> Any:
        writes = {"expenses": "finance", "meal-plans": "meal_plans", "recipes": "lists"}
        self._need(f"{writes.get(area, area)}:write")
        if "00000000" in path:
            raise Refusal(404, "not found")
        match method, *path.split("/")[1:]:
            case "POST", "pinwall", "posts" if not body:
                raise Refusal(400, "content is required")
            case "POST", "lists", list_id, "items" | "items/add":
                return self._add_item(list_id, body)
            case "POST", "lists", list_id, "items", "add":
                for item in self.items[list_id]:
                    if item["name"].lower() == body["name"].lower() and not item["checked"]:
                        item["quantity"] += body["amount"]
                        return item
                return self._add_item(list_id, {**body, "quantity": body["amount"]})
            case "PATCH", "lists", list_id, "items", item_id:
                next(i for i in self.items[list_id] if i["id"] == item_id).update(body)
            case "DELETE", "lists", list_id, "items", item_id:
                left = [i for i in self.items[list_id] if i["id"] != item_id]
                if len(left) == len(self.items[list_id]):
                    raise Refusal(404, "item not found")
                self.items[list_id] = left
            case "POST", "lists", list_id, "reorder":
                for item in self.items[list_id]:
                    item["position"] = body["item_ids"].index(item["id"])
            case "POST", "lists":
                self.lists.append({"id": "new", **body})
                self.items["new"] = []
            case "POST", "chores", chore_id, "complete":
                row = next(c for c in self.chores[HOME] if c["chore"]["id"] == chore_id)
                turn = row["pending_assignment"] or self.turn("anyone", SAM, None)
                turn |= {"status": "completed", "completed_by": SAM}
                turn["completed_at"] = datetime.now(UTC).isoformat()
                row["last_assignment"], row["pending_assignment"] = turn, None
                if chore_id == "c1":
                    row["pending_assignment"] = self.turn("t2", KIM, "2026-12-23T18:00")
        return ""

    def _add_item(self, list_id: str, body: Json) -> Json:
        return self.add(list_id, **{k: v for k, v in body.items() if k not in ("amount",)})


def _dump(value: Any) -> str:
    return json.dumps(value)


def lost() -> aiohttp.ClientError:
    """Return what aiohttp raises when nobody answers."""
    return aiohttp.ClientConnectionError("nobody answers")


def minutes(count: float) -> timedelta:
    """Return some minutes."""
    return timedelta(minutes=count)
