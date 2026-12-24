"""Being told what changes, and reading no more than that."""

from __future__ import annotations

from collections import Counter
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.mitlist.const import DOMAIN
from custom_components.mitlist.coordinator import HouseholdCoordinator

from .conftest import start
from .fake import HOME, KIM, SAM, FakeServer, Refusal, lost

SHOPPING, LIVE = "binary_sensor.home_shopping_now", "binary_sensor.home_live_updates"


def read(server: FakeServer) -> Counter[str]:
    """Return what was read since the last time, without the feed."""
    seen = Counter(path for method, path, *_ in server.calls if method == "GET")
    server.calls.clear()
    seen.pop("/activity", None)
    return seen


async def test_a_burst(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """Twenty lines at once are read once, and only their list."""
    read(server)
    for number in range(20):
        server.add("l1", str(number))
        server.say("list:item_created", {"list_id": "l1"})
    await hass.async_block_till_done()
    assert not read(server)
    await later(1)
    assert read(server) == {"/lists/l1/items": 1}
    assert hass.states.get("todo.home_groceries").state == "22"


async def test_a_burst_that_goes_on(
    home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """Nobody waits longer than two seconds for a household that never rests."""
    read(server)
    for _ in range(10):
        server.say("list:item_created", {"list_id": "l1"})
        await later(0.1)
    assert read(server)["/lists/l1/items"] == 1
    await later(1)
    assert read(server)["/lists/l1/items"] == 1


@pytest.mark.parametrize(
    ("kind", "paths"),
    [
        ("list:created", {"/lists", "/lists/l1/items", "/lists/l2/items"}),
        ("chore:completed", {"/chores/current", "/chores/away"}),
        ("meal_plan:created", {"/calendar"}),
        ("pinwall:post_created", {"/calendar"}),
        ("expense:created", {"/finance/summary", "/finance/settlements", "/expenses"}),
        ("notification:created", set()),
        ("presence:state", set()),
    ],
)
async def test_only_what_an_event_is_about(
    home: HouseholdCoordinator, server: FakeServer, later: Any, kind: str, paths: set[str]
) -> None:
    """An expense is no reason to read the chores."""
    read(server)
    server.say(kind, {"id": "x"})
    await later(1)
    assert set(read(server)) == paths


async def test_our_own_echo(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """What Home Assistant changed itself was read already."""
    read(server)
    server.say("list:item_created", {"list_id": "l1", "client_id": home.client.client_id})
    await later(1)
    assert not read(server)


async def test_one_part_fails(
    hass: HomeAssistant,
    home: HouseholdCoordinator,
    server: FakeServer,
    later: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The rest goes on, the log says it once, and it comes back."""
    server.instead["GET /lists"] = Refusal(500, "oops")
    server.say("list:updated")
    await later(1)
    server.say("list:updated")
    await later(1)
    assert caplog.text.count("Could not read the lists") == 1
    assert hass.states.get("todo.home_groceries").state == "unavailable"
    assert hass.states.get("todo.home_chores").state == "4"
    del server.instead["GET /lists"]
    server.say("list:item_updated", {"list_id": "l1"})
    await later(1)
    assert hass.states.get("todo.home_groceries").state == "2"
    assert "works again" in caplog.text


async def test_an_answer_nobody_expects(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """An answer without what it should hold is that part's failure too."""
    server.instead["GET /finance/summary"] = '{"balances": [{}]}'
    server.say("expense:created")
    await later(1)
    assert hass.states.get("sensor.home_balance_kim").state == "unavailable"
    assert hass.states.get("todo.home_groceries").state == "2"


async def test_a_bug_is_not_hidden(
    home: HouseholdCoordinator, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What only a mistake of ours can raise is raised."""

    async def broken(today: object) -> None:
        raise AttributeError("ours")

    monkeypatch.setattr(home, "_read_chores", broken)
    with pytest.raises(AttributeError):
        await home.async_read(["chores"])


async def test_the_server_goes_away(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """Everything is unavailable, and comes back with what was missed."""
    server.down = lost()
    server.hang_up(lost())
    await later(1)
    assert hass.states.get("todo.home_groceries").state == "unavailable"
    assert hass.states.get("sensor.home_bins").state == "unavailable"
    assert hass.states.get(LIVE).state == "off"
    with pytest.raises(HomeAssistantError, match="nobody answers"):
        await home.async_do("POST", "/lists", {"name": "x"})
    server.down = None
    server.add("l1", "Honey")
    for _ in range(4):
        await later(1)
    assert hass.states.get(LIVE).state == "on"
    assert hass.states.get("todo.home_groceries").state == "3"
    assert server.streams[0][2]["Last-Event-ID"]


async def test_a_line_that_drops(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """It is taken up where it was left, and nobody notices."""
    read(server)
    server.hang_up()
    await later(1)
    assert hass.states.get(LIVE).state == "on"
    assert home.live.reconnects == 1
    assert not read(server)


async def test_a_gap_too_old(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """When the server cannot replay it, everything is read again."""
    server.stream_down = Refusal(409, "cursor_expired")
    read(server)

    opened = server.get

    def once(*args: Any, **more: Any) -> Any:
        answer = opened(*args, **more)
        before = answer.before

        def open_() -> None:
            before()
            server.stream_down = None

        answer.before = open_
        return answer

    server.get = once  # type: ignore[method-assign]
    server.hang_up()
    await later(1)
    assert server.streams[0][2].get("Last-Event-ID") is None
    assert read(server)["/chores/current"] == 1


async def test_a_stream_that_is_refused(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer, later: Any
) -> None:
    """Without it the household is still read, every five minutes."""
    server.stream_down = Refusal(400, "no")
    await start(hass, entry)
    server.add("l1", "Honey")
    for seconds in (301, 1, 1):
        await later(seconds)
    assert hass.states.get("todo.home_groceries").state == "3"


async def test_a_token_that_dies(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """A new one is asked for, once."""
    server.token = "other"
    server.say("list:item_created", {"list_id": "l1"})
    await later(1)
    with pytest.raises(HomeAssistantError, match="does not accept the token"):
        await home.async_do("POST", "/lists", {"name": "x"})
    asked = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in asked] == ["reauth"]


async def test_a_right_taken_away(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer
) -> None:
    """An action that is not allowed says so."""
    server.scopes.discard("lists:write")
    with pytest.raises(HomeAssistantError, match="may not do this"):
        await home.async_do("POST", "/lists", {"name": "x"})


async def test_midnight(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """The household's day ends at its own midnight."""
    assert hass.states.get("sensor.home_dinner_tonight").state == "Lasagne"
    server.hang_up()
    # Berlin is an hour ahead of UTC; it is eleven in the morning there.
    await later(13 * 3600 + 3)
    assert home.data.today.isoformat() == "2026-12-17"
    assert hass.states.get("sensor.home_dinner_tonight").state == "leftovers"


async def test_shopping(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, later: Any
) -> None:
    """Somebody shops until they stop, or until nothing was heard of them."""
    assert hass.states.get(SHOPPING).state == "off"
    kim = {"user_id": KIM, "list_ids": ["l1", "gone"], "stale_in": 900}
    sam = {"user_id": SAM, "list_ids": ["l1", "l2"], "stale_in": 600}
    server.say("presence:shopping", {"shoppers": [kim, sam]})
    await hass.async_block_till_done()
    state = hass.states.get(SHOPPING)
    assert (state.state, state.attributes["people"], state.attributes["lists"]) == (
        "on",
        ["Kim", "Sam Example"],
        ["Groceries", "Repairs"],
    )
    await later(601)
    assert hass.states.get(SHOPPING).attributes["people"] == ["Kim"]
    await later(301)
    assert hass.states.get(SHOPPING).state == "off"
    server.say("presence:shopping", {"shoppers": [kim]})
    await later(1)
    server.say("presence:shopping", {"shoppers": []})
    await later(1)
    assert hass.states.get(SHOPPING).state == "off"


async def test_shopping_while_starting(
    hass: HomeAssistant, entry: MockConfigEntry, server: FakeServer
) -> None:
    """Who shops already is known from the first moment."""
    server.shopping[HOME] = [{"user_id": KIM, "list_ids": ["l1"], "stale_in": 900}]
    await start(hass, entry)
    assert hass.states.get(SHOPPING).state == "on"


async def test_unloading_in_the_middle(
    hass: HomeAssistant, home: HouseholdCoordinator, server: FakeServer, entry: MockConfigEntry
) -> None:
    """Timers do not outlive the entry."""
    server.say("list:item_created", {"list_id": "l1"})
    server.say("presence:shopping", {"shoppers": [{"user_id": KIM}]})
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    home.data = None  # type: ignore[assignment]
    await home.async_read(["lists"])
    assert not server.streams
