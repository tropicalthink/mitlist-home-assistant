"""The HTTP client for a mitlist server."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
import json
from typing import Any
import uuid

import aiohttp
from yarl import URL

from .const import HOSTED_URL

type Json = dict[str, Any]

API_PATH = "/api/v1"
PAGE = 500
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
# The server says something at least every 25 seconds.
STREAM_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=15, sock_read=65)
NOBODY = "00000000-0000-0000-0000-000000000000"
# The feed's kinds that are only sent to who asks for them.
FEED_KINDS = (
    "member_left,expense_deleted,settlements,list_item_checked,chore_turns,"
    "pinwall_post_created,household,member_away"
)


class MitlistError(Exception):
    """Something went wrong talking to the server."""


class MitlistConnectionError(MitlistError):
    """No usable answer: the server is away or busy. Try again later."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        """Keep how long the server asked to wait."""
        super().__init__(message)
        self.retry_after = retry_after


class MitlistAuthError(MitlistError):
    """The token does not work any more."""


class MitlistScopeError(MitlistError):
    """The token may not do this."""


class MitlistCursorError(MitlistError):
    """The server cannot replay what was missed since the last event."""


class MitlistRequestError(MitlistError):
    """The server understood and said no."""

    def __init__(self, status: int, message: str) -> None:
        """Keep the status."""
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class Frame:
    """One frame of the live stream; the first one says the stream is open."""

    cursor: str | None = None
    event: Json | None = None


def normalize_url(text: str) -> str:
    """Turn what a person types into the server's address.

    Raises ValueError when it is not an address.
    """
    text = text.strip()
    if "://" not in text:
        text = f"https://{text}"
    url = URL(text)
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError(text)
    if url.host == "mitlist.me" or url.host.endswith(".mitlist.me"):
        return HOSTED_URL
    path = url.path.rstrip("/").removesuffix(API_PATH)
    return str(url.origin().with_path(path)).rstrip("/")


class MitlistClient:
    """Talks to one mitlist server with one token."""

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        """Remember where to go and who we are."""
        self.url = url
        # Our own list changes come back on the stream with this id.
        self.client_id = str(uuid.uuid4())
        self._session = session
        self._base = url + API_PATH
        self._token = token
        self._slots = asyncio.Semaphore(4)

    def _headers(self, household: str | None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "mitlist-home-assistant",
            "X-Mitlist-Client-Id": self.client_id,
        }
        if household:
            headers["X-Mitlist-Group-ID"] = household
        return headers

    async def request(
        self,
        method: str,
        path: str,
        household: str | None = None,
        *,
        body: Json | None = None,
        params: Mapping[str, str | int | None] | None = None,
    ) -> Any:
        """Send a request and return the decoded answer."""
        try:
            async with (
                self._slots,
                self._session.request(
                    method,
                    self._base + path,
                    headers=self._headers(household),
                    json=body,
                    params={k: v for k, v in (params or {}).items() if v is not None},
                    timeout=REQUEST_TIMEOUT,
                ) as response,
            ):
                text = await response.text()
                if response.status >= 400:
                    raise _error(response, text)
        except TimeoutError as err:
            raise MitlistConnectionError("the server did not answer in time") from err
        except aiohttp.ClientError as err:
            raise MitlistConnectionError(str(err) or type(err).__name__) from err
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError as err:
            # A login page of a proxy, or some other web site.
            raise MitlistConnectionError("the answer is not from a mitlist server") from err

    async def _pages(
        self, path: str, household: str, params: Mapping[str, str | int | None] | None = None
    ) -> list[Json]:
        """Read a list to its end."""
        found: list[Json] = []
        while True:
            page = await self.request(
                "GET",
                path,
                household,
                params={
                    "group_id": household,
                    **(params or {}),
                    "limit": PAGE,
                    "offset": len(found),
                },
            )
            found.extend(page or [])
            if len(page or []) < PAGE:
                return found

    # The server and the token

    async def async_get_features(self) -> Json:
        """Return what the server can do; also tells whether it is one."""
        try:
            features = await self.request("GET", "/oauth/providers")
        except MitlistRequestError as err:
            raise MitlistConnectionError("the answer is not from a mitlist server") from err
        if not isinstance(features, dict):
            raise MitlistConnectionError("the answer is not from a mitlist server")
        return features

    async def async_get_households(self) -> list[Json]:
        """Return the households the token covers."""
        answer = await self.request("GET", "/groups", params={"limit": PAGE})
        return answer or []

    async def async_may_write(self, household: str, path: str) -> bool:
        """Ask for a change to a thing that does not exist: refused, or not found."""
        try:
            await self.request("POST", path.format(id=NOBODY), household, body={})
        except MitlistScopeError:
            return False
        except MitlistRequestError:
            pass
        return True

    # Reading a household

    async def async_get_household(self, household: str) -> Json:
        """Return the household itself."""
        answer: Json = await self.request("GET", f"/groups/{household}", household)
        return answer

    async def async_get_members(self, household: str) -> list[Json]:
        """Return who lives there."""
        answer = await self.request("GET", f"/groups/{household}/members", household)
        return answer or []

    async def async_get_lists(self, household: str) -> list[Json]:
        """Return the lists."""
        return await self._pages("/lists", household)

    async def async_get_items(self, household: str, list_id: str) -> list[Json]:
        """Return a list's lines."""
        return await self._pages(f"/lists/{list_id}/items", household)

    async def async_get_chores(self, household: str) -> list[Json]:
        """Return the chores with their open and their last turn."""
        return await self._pages("/chores/current", household)

    async def async_get_away(self, household: str) -> list[Json]:
        """Return who is away, now or later."""
        answer = await self.request(
            "GET", "/chores/away", household, params={"group_id": household}
        )
        return answer or []

    async def async_get_agenda(self, household: str, first: date, last: date) -> list[Json]:
        """Return meals, reminders and bills, both days included."""
        answer = await self.request(
            "GET",
            "/calendar",
            household,
            params={
                "group_id": household,
                "from": first.isoformat(),
                "to": last.isoformat(),
                "include": "entries",
            },
        )
        return (answer or {}).get("events") or []

    async def async_get_balances(self, household: str) -> list[Json]:
        """Return what everybody is owed or owes."""
        answer = await self.request(
            "GET", "/finance/summary", household, params={"group_id": household}
        )
        return (answer or {}).get("balances") or []

    async def async_get_payments(self, household: str) -> list[Json]:
        """Return the newest payments between people."""
        answer = await self.request(
            "GET",
            "/finance/settlements",
            household,
            params={"group_id": household, "limit": PAGE},
        )
        return answer or []

    async def async_get_expenses(self, household: str, since: datetime) -> list[Json]:
        """Return the expenses since a moment, newest first."""
        found: list[Json] = []
        while True:
            page = await self.request(
                "GET",
                "/expenses",
                household,
                params={"group_id": household, "limit": 100, "offset": len(found)},
            )
            found.extend(page or [])
            if len(page or []) < 100 or datetime.fromisoformat(page[-1]["date"]) < since:
                return found

    async def async_get_news(self, household: str, before: str | None = None) -> Json:
        """Return a page of the household's feed, newest first."""
        answer = await self.request(
            "GET",
            "/activity",
            household,
            params={
                "group_id": household,
                "limit": 50,
                "before": before,
                "include": FEED_KINDS,
            },
        )
        return answer or {}

    async def async_get_recipes(self, household: str, search: str | None = None) -> list[Json]:
        """Return the recipes the token's person can read."""
        return await self._pages("/recipes", household, {"q": search})

    # Being told

    async def async_stream(self, household: str, cursor: str | None) -> AsyncIterator[Frame]:
        """Yield what happens in a household for as long as the server keeps the line."""
        headers = {**self._headers(household), "Accept": "text/event-stream"}
        if cursor:
            headers["Last-Event-ID"] = cursor
        try:
            async with self._session.get(
                f"{self._base}/events",
                params={"group_id": household},
                headers=headers,
                timeout=STREAM_TIMEOUT,
            ) as response:
                if response.status == 409:
                    raise MitlistCursorError
                if response.status >= 400:
                    raise _error(response, await response.text())
                yield Frame()
                cursor, data = None, ""
                async for raw in response.content:
                    line = raw.decode(errors="replace").rstrip("\r\n")
                    if line.startswith("id:"):
                        cursor = line[3:].strip()
                    elif line.startswith("data:"):
                        data += line[5:].strip()
                    elif not line and (cursor or data):
                        yield Frame(cursor, _event(data))
                        cursor, data = None, ""
        except TimeoutError as err:
            raise MitlistConnectionError("the live stream went silent") from err
        except aiohttp.ClientError as err:
            raise MitlistConnectionError(str(err) or type(err).__name__) from err


def _event(data: str) -> Json | None:
    try:
        event = json.loads(data) if data else None
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def _error(response: aiohttp.ClientResponse, text: str) -> MitlistError:
    """Say what a refusal means for us."""
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    ours = isinstance(body, dict) and "error" in body
    message = str(body.get("message") or body["error"]) if ours else (response.reason or "")
    status = response.status
    if status == 401:
        return MitlistAuthError(message)
    if status == 403 and "lacks" in message and "scope" in message:
        return MitlistScopeError(message)
    if status in (408, 429, 502, 503, 504):
        try:
            wait = float(response.headers.get("Retry-After", ""))
        except ValueError:
            wait = None
        return MitlistConnectionError(message, wait)
    return MitlistRequestError(status, message)
