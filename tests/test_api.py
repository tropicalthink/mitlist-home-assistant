"""The client."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import pytest

from custom_components.mitlist import api
from custom_components.mitlist.api import MitlistClient, normalize_url

from .fake import HOME, FakeServer, Refusal, lost


@pytest.fixture
def client(server: FakeServer) -> MitlistClient:
    """A client of the made-up server."""
    return MitlistClient(server, "https://mitlist.example.com", "good")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("typed", "address"),
    [
        ("https://mitlist.example.com/", "https://mitlist.example.com"),
        (" mitlist.example.com ", "https://mitlist.example.com"),
        ("http://192.168.1.5:8080/api/v1/", "http://192.168.1.5:8080"),
        ("https://example.com/mitlist/", "https://example.com/mitlist"),
        ("https://app.mitlist.me/you/connections", "https://api.mitlist.me"),
        ("mitlist.me", "https://api.mitlist.me"),
    ],
)
def test_addresses(typed: str, address: str) -> None:
    """What people type is put right."""
    assert normalize_url(typed) == address


@pytest.mark.parametrize("typed", ["ftp://x", "https://", "", "http://["])
def test_no_address(typed: str) -> None:
    """What is no address is said to be none."""
    with pytest.raises(ValueError, match=r".*"):
        normalize_url(typed)


@pytest.mark.parametrize(
    ("answer", "error", "says"),
    [
        (Refusal(401, "no"), api.MitlistAuthError, "no"),
        (Refusal(403, "integration credential lacks x scope"), api.MitlistScopeError, "x scope"),
        (Refusal(403, "permission denied"), api.MitlistRequestError, "permission denied"),
        (Refusal(404), api.MitlistRequestError, "Some reason"),
        (Refusal(429, "slow", {"Retry-After": "7"}), api.MitlistConnectionError, "slow"),
        (Refusal(502), api.MitlistConnectionError, "Some reason"),
        ("<html>", api.MitlistConnectionError, "not from a mitlist server"),
    ],
)
async def test_refusals(
    client: MitlistClient, server: FakeServer, answer: Refusal | str, error: type, says: str
) -> None:
    """Every refusal has its meaning."""
    server.instead["GET /lists"] = answer
    with pytest.raises(error, match=says) as raised:
        await client.async_get_lists(HOME)
    if isinstance(answer, Refusal) and answer.status == 429:
        assert raised.value.retry_after == 7


@pytest.mark.parametrize("err", [lost(), TimeoutError()])
async def test_nobody_there(client: MitlistClient, server: FakeServer, err: Exception) -> None:
    """A server that is away is one kind of error."""
    server.down = err
    with pytest.raises(api.MitlistConnectionError):
        await client.async_get_lists(HOME)
    with pytest.raises(api.MitlistConnectionError):
        await anext(client.async_stream(HOME, None))


@pytest.mark.parametrize("answer", [Refusal(404, "no"), "[]"])
async def test_another_web_site(
    client: MitlistClient, server: FakeServer, answer: Refusal | str
) -> None:
    """The first question tells whether this is mitlist."""
    server.instead["GET /oauth/providers"] = answer
    with pytest.raises(api.MitlistConnectionError, match="not from a mitlist server"):
        await client.async_get_features()


async def test_long_lists(client: MitlistClient, server: FakeServer) -> None:
    """A list is read to its end."""
    server.items["l2"] = []
    for number in range(1001):
        server.add("l2", str(number))
    assert len(await client.async_get_items(HOME, "l2")) == 1001


async def test_expenses_since(client: MitlistClient, server: FakeServer) -> None:
    """Expenses are read back to a day, no further."""
    server.expenses = [server.expense(str(n), 1, "2026-12-10") for n in range(100)] + [
        server.expense(f"old{n}", 1, "2026-10-10") for n in range(250)
    ]
    assert len(await client.async_get_expenses(HOME, datetime(2026, 12, 1, tzinfo=UTC))) == 200


async def test_the_stream(client: MitlistClient, server: FakeServer) -> None:
    """The first frame says it is open, then come cursors and events."""
    stream = client.async_stream(HOME, "5")
    assert await anext(stream) == api.Frame()
    assert server.streams[0][2]["Last-Event-ID"] == "5"
    assert await anext(stream) == api.Frame("7")
    server.say("list:updated", {"list_id": "l1"})
    frame = await anext(stream)
    assert frame.event == {"type": "list:updated", "group_id": HOME, "payload": {"list_id": "l1"}}
    queue = server.streams[0][1]
    for line in (b"data: nonsense\n", b"\n", b"data: [1]\n", b"\n"):
        queue.put_nowait(line)
    assert (await anext(stream)).event is None
    assert (await anext(stream)).event is None
    server.hang_up()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_a_stream_refused(client: MitlistClient, server: FakeServer) -> None:
    """A gap too old to replay is its own kind of error."""
    server.stream_down = Refusal(409, "cursor_expired")
    with pytest.raises(api.MitlistCursorError):
        await anext(client.async_stream(HOME, "5"))
    server.stream_down = Refusal(401, "no")
    with pytest.raises(api.MitlistAuthError):
        await anext(client.async_stream(HOME, "5"))
    await asyncio.sleep(0)
