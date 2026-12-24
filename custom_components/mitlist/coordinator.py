"""Everything known about one household, kept in step with the server."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers.event import async_call_later, async_track_point_in_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    Json,
    MitlistAuthError,
    MitlistClient,
    MitlistConnectionError,
    MitlistError,
    MitlistRequestError,
    MitlistScopeError,
)
from .const import AGENDA_DAYS, DOMAIN, LOGGER, POLL_INTERVAL, SAFETY_INTERVAL, Area
from .models import (
    Away,
    Chore,
    Entry,
    Expense,
    Household,
    HouseholdData,
    Item,
    MitList,
    Payment,
    Shopper,
    find_me,
    next_midnight,
)
from .news import News
from .stream import LiveUpdates

type MitlistConfigEntry = ConfigEntry[MitlistRuntime]

# A burst of changes is read once: this long after the last one, but never
# longer than that after the first.
QUIET = 0.5
LONGEST = 2.0

# What each kind of event on the stream is about.
TOUCHED: dict[str, tuple[Area, ...]] = {
    "list": (Area.LISTS,),
    "chore": (Area.CHORES,),
    "meal_plan": (Area.AGENDA,),
    "recipe": (Area.AGENDA,),
    "pinwall": (Area.AGENDA,),
    "expense": (Area.MONEY,),
    "settlement": (Area.MONEY,),
    "recurring_expense": (Area.AGENDA, Area.MONEY),
    "member": (Area.HOUSEHOLD, Area.CHORES, Area.MONEY),
    "group": tuple(area for area in Area if area is not Area.NEWS),
}
READ = (Area.HOUSEHOLD, Area.LISTS, Area.CHORES, Area.AGENDA, Area.MONEY)


@dataclass
class MitlistRuntime:
    """What a config entry holds while it is loaded."""

    client: MitlistClient
    features: Json
    households: dict[str, HouseholdCoordinator]


class HouseholdCoordinator(DataUpdateCoordinator[HouseholdData]):
    """Reads a household, whole or in part, and hears what changes."""

    config_entry: MitlistConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: MitlistConfigEntry,
        client: MitlistClient,
        household: Household,
        features: Json,
    ) -> None:
        """Set up reading."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} household",
            update_interval=POLL_INTERVAL,
            always_update=False,
        )
        self.client = client
        self.features = features
        self.household_id = household.id
        self.household = household
        self.news = News(client, household.id)
        self.live = LiveUpdates(client, self)
        self.may_write: dict[Area, bool] = {}
        self._lock = asyncio.Lock()
        self._touched: set[Area] = set()
        self._touched_lists: set[str] = set()
        self._touched_since: float | None = None
        self._cancel_read: CALLBACK_TYPE | None = None
        self._cancel_midnight: CALLBACK_TYPE | None = None
        self._cancel_shopping: CALLBACK_TYPE | None = None
        self._shoppers: tuple[Shopper, ...] = ()
        self._me_from_chores: str | None = None

    async def async_start(self) -> None:
        """Listen first, then read, so nothing falls between the two."""
        self.config_entry.async_create_background_task(
            self.hass, self.live.async_run(), f"{DOMAIN} live updates"
        )
        try:
            async with asyncio.timeout(10):
                await self.live.tried.wait()
        except TimeoutError:
            LOGGER.debug("The live stream is slow to open; going on without it")
        await self.async_config_entry_first_refresh()
        await self._async_read_news()
        try:
            lists, chores, pinwall = await self._guarded(
                asyncio.gather(
                    self.client.async_may_write(self.household_id, "/lists/{id}/archive"),
                    self.client.async_may_write(self.household_id, "/chores/{id}/complete"),
                    self.client.async_may_write(self.household_id, "/pinwall/posts"),
                )
            )
        except UpdateFailed as err:
            raise ConfigEntryNotReady(str(err)) from err
        self.may_write = {Area.LISTS: lists, Area.CHORES: chores}
        if not pinwall:
            self.data = replace(self.data, denied=self.data.denied | {Area.PINWALL})

    async def async_shutdown(self) -> None:
        """Stop every timer."""
        await super().async_shutdown()
        for cancel in (self._cancel_read, self._cancel_midnight, self._cancel_shopping):
            if cancel:
                cancel()
        self._cancel_read = self._cancel_midnight = self._cancel_shopping = None

    # Reading

    async def _async_update_data(self) -> HouseholdData:
        """Read everything."""
        async with self._lock:
            data = await self._guarded(self._async_read(self.data, READ))
        self._plan_midnight(data)
        if self.data is not None:
            self.config_entry.async_create_background_task(
                self.hass, self._async_read_news(), f"{DOMAIN} news", eager_start=False
            )
        return data

    async def async_read(self, areas: Iterable[Area], list_ids: Iterable[str] = ()) -> None:
        """Read some areas again, or only the lines of some lists."""
        areas, list_ids = set(areas), set(list_ids)
        async with self._lock:
            if self.data is None:
                return
            if list_ids and Area.LISTS in self.data.failed:
                areas.add(Area.LISTS)
            try:
                data = await self._guarded(self._async_read(self.data, areas, list_ids))
            except ConfigEntryAuthFailed as err:
                self.config_entry.async_start_reauth(self.hass)
                self.async_set_update_error(err)
                return
            except UpdateFailed as err:
                self.async_set_update_error(err)
                return
            if data != self.data or not self.last_update_success:
                self.async_set_updated_data(data)

    async def _guarded[T](self, reading: Awaitable[T]) -> T:
        """Say what a failure means to Home Assistant."""
        try:
            return await reading
        except MitlistAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except MitlistConnectionError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _async_read(
        self,
        before: HouseholdData | None,
        areas: Iterable[Area],
        list_ids: set[str] | None = None,
    ) -> HouseholdData:
        """Read areas side by side and lay them over what was known.

        A dead token or a server that is away fails the whole read. An area the
        token may not see is left out. Any other failure is that area's own.
        """
        today = dt_util.now(self.household.zone).date()
        data = before or HouseholdData(self.household, today)
        data = replace(data, today=today, shoppers=self._shoppers)
        readers: dict[Area, Callable[[date], Awaitable[Json]]] = {
            Area.HOUSEHOLD: self._read_household,
            Area.LISTS: self._read_lists,
            Area.CHORES: self._read_chores,
            Area.AGENDA: self._read_agenda,
            Area.MONEY: self._read_money,
        }
        wanted = [area for area in areas if area in readers and area not in data.denied]
        reads = [readers[area](today) for area in wanted]
        if list_ids and Area.LISTS not in wanted and Area.LISTS not in data.denied:
            wanted.append(Area.LISTS)
            reads.append(self._read_items(data, list_ids))
        answers = await asyncio.gather(*reads, return_exceptions=True)

        denied, failed = set(data.denied), set(data.failed)
        for area, answer in zip(wanted, answers, strict=True):
            if isinstance(answer, MitlistScopeError):
                denied.add(area)
            elif isinstance(answer, (MitlistAuthError, MitlistConnectionError)):
                raise answer
            elif (
                isinstance(answer, MitlistRequestError)
                and area is Area.HOUSEHOLD
                and answer.status in (403, 404)
            ):
                self._gone()
                raise UpdateFailed(
                    translation_domain=DOMAIN, translation_key="household_gone"
                ) from answer
            elif isinstance(answer, BaseException):
                if not isinstance(answer, (MitlistError, KeyError, ValueError, TypeError)):
                    raise answer
                if area not in failed:
                    LOGGER.warning("Could not read the %s of a household: %r", area, answer)
                failed.add(area)
            else:
                if area in failed:
                    LOGGER.info("Reading the %s of a household works again", area)
                failed.discard(area)
                data = replace(data, **answer)
        if data.me is None and Area.CHORES in wanted:
            data = replace(data, me=self._me_from_chores)
        self.household = data.household
        return replace(data, denied=frozenset(denied), failed=frozenset(failed))

    async def _read_household(self, today: date) -> Json:
        raw, members = await asyncio.gather(
            self.client.async_get_household(self.household_id),
            self.client.async_get_members(self.household_id),
        )
        me = find_me(members)
        return {
            "household": await Household.async_read(raw),
            "people": {m["user_id"]: m["display_name"] for m in members},
            **({"me": me} if me else {}),
        }

    async def _read_lists(self, today: date) -> Json:
        lists = [
            raw
            for raw in await self.client.async_get_lists(self.household_id)
            if not raw.get("archived_at")
        ]
        found = await asyncio.gather(
            *(
                self._read_list(MitList(raw["id"], raw["name"], raw.get("type") == "shopping"))
                for raw in lists
            )
        )
        return {"lists": {a.id: a for a in found if a}}

    async def _read_items(self, data: HouseholdData, list_ids: set[str]) -> Json:
        known = [data.lists[i] for i in list_ids if i in data.lists]
        lists = dict(data.lists)
        for one, found in zip(
            known, await asyncio.gather(*map(self._read_list, known)), strict=True
        ):
            if found:
                lists[one.id] = found
            else:
                del lists[one.id]
        return {"lists": lists}

    async def _read_list(self, one: MitList) -> MitList | None:
        try:
            raw = await self.client.async_get_items(self.household_id, one.id)
        except MitlistRequestError as err:
            if err.status == 404:
                return None
            raise
        ordered = sorted(raw, key=lambda item: item.get("position") or 0)
        return replace(one, items=tuple(Item.read(item) for item in ordered))

    async def _read_chores(self, today: date) -> Json:
        chores, away = await asyncio.gather(
            self.client.async_get_chores(self.household_id),
            self._read_away(),
        )
        for raw in chores:
            if raw.get("assigned_to_me"):
                self._me_from_chores = raw["pending_assignment"]["user_id"]
        zone = self.household.zone
        read = [Chore.read(raw, zone) for raw in chores if raw["chore"].get("is_active", True)]
        return {"chores": {chore.id: chore for chore in read}, "away": away}

    async def _read_away(self) -> tuple[Away, ...]:
        try:
            raw = await self.client.async_get_away(self.household_id)
        except MitlistRequestError:
            # A server from before time away.
            return ()
        return tuple(
            Away(a["user_id"], date.fromisoformat(a["starts_on"]), date.fromisoformat(a["ends_on"]))
            for a in raw
        )

    async def _read_agenda(self, today: date) -> Json:
        return {"agenda": await self.async_get_agenda(today, today + timedelta(days=AGENDA_DAYS))}

    async def async_get_agenda(self, first: date, last: date) -> tuple[Entry, ...]:
        """Return the meals, reminders and bills of some days."""
        zone = self.household.zone
        found: list[Entry] = []
        while first <= last:
            until = min(last, first + timedelta(days=360))
            raw = await self.client.async_get_agenda(self.household_id, first, until)
            found.extend(entry for one in raw if (entry := Entry.read(one, zone)))
            first = until + timedelta(days=1)
        return tuple(found)

    async def _read_money(self, today: date) -> Json:
        zone = self.household.zone
        since = datetime(today.year, today.month, 1, tzinfo=zone)
        balances, payments, expenses = await asyncio.gather(
            self.client.async_get_balances(self.household_id),
            self.client.async_get_payments(self.household_id),
            self.client.async_get_expenses(self.household_id, since),
        )
        return {
            "balances": {b["user_id"]: b["total"] for b in balances},
            "payments": tuple(
                Payment(
                    p["id"],
                    p["from_user_id"],
                    p["to_user_id"],
                    p.get("created_by", ""),
                    p["amount"],
                )
                for p in payments
                if p.get("status") == "pending"
            ),
            "expenses": {
                e["id"]: Expense(
                    e["id"],
                    e["amount"],
                    e["currency"],
                    e.get("base_amount") or e["amount"],
                    datetime.fromisoformat(e["date"]),
                )
                for e in expenses
            },
        }

    async def _async_read_news(self) -> None:
        """Read the feed; it is an extra, so its failure takes nothing down."""
        if self.data is None or Area.NEWS in self.data.denied:
            return
        try:
            await self.news.async_read(self.data)
        except MitlistScopeError:
            self.data = replace(self.data, denied=self.data.denied | {Area.NEWS})
        except MitlistError as err:
            LOGGER.debug("Could not read the feed: %s", err)

    @callback
    def _gone(self) -> None:
        """Load the entry again: setting up sorts out what is left."""
        LOGGER.info("A household is no longer within reach of the token")
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    # The household's midnight

    @callback
    def _plan_midnight(self, data: HouseholdData) -> None:
        if self._cancel_midnight:
            self._cancel_midnight()
        self._cancel_midnight = async_track_point_in_time(
            self.hass,
            self._async_midnight,
            next_midnight(dt_util.utcnow(), data.household.zone) + timedelta(seconds=2),
        )

    async def _async_midnight(self, now: datetime) -> None:
        self._cancel_midnight = None
        await self.async_refresh()

    # Being told

    @callback
    def async_stream_opened(self, resumed: bool) -> None:
        """Rest between reads. Catch up when the server cannot replay a gap."""
        self.update_interval = SAFETY_INTERVAL
        if self.data is None:
            return
        self.async_update_listeners()
        if not resumed or not self.last_update_success:
            self._refresh_soon()

    @callback
    def async_stream_lost(self) -> None:
        """Look whether the server is there, and read more often."""
        self.update_interval = POLL_INTERVAL
        self._set_shoppers(())
        if self.data is not None:
            self.async_update_listeners()
            self._refresh_soon()

    @callback
    def _refresh_soon(self) -> None:
        self.config_entry.async_create_background_task(
            self.hass, self.async_refresh(), f"{DOMAIN} refresh"
        )

    @callback
    def async_handle_event(self, event: Json) -> None:
        """Note what an event is about and read that when the burst is over."""
        kind, _, what = str(event.get("type", "")).partition(":")
        payload = event.get("payload") or {}
        if kind == "presence":
            if what == "shopping":
                self._shopping(payload.get("shoppers") or [])
            return
        if kind not in TOUCHED:
            return
        list_id = payload.get("list_id")
        if kind == "list" and what.startswith("item") and list_id:
            # Our own change is already read; it is still news to the feed.
            if payload.get("client_id") != self.client.client_id:
                self._touched_lists.add(list_id)
        else:
            self._touched.update(TOUCHED[kind])
        self._touched.add(Area.NEWS)
        now = self.hass.loop.time()
        if self._touched_since is None:
            self._touched_since = now
        if self._cancel_read:
            self._cancel_read()
        self._cancel_read = async_call_later(
            self.hass,
            max(0, min(QUIET, self._touched_since + LONGEST - now)),
            self._async_read_touched,
        )

    async def _async_read_touched(self, now: datetime) -> None:
        self._cancel_read = self._touched_since = None
        areas, lists = self._touched, self._touched_lists
        self._touched, self._touched_lists = set(), set()
        if areas - {Area.NEWS} or lists:
            await self.async_read(areas, lists)
        await self._async_read_news()

    @callback
    def _shopping(self, shoppers: list[Json], now: datetime | None = None) -> None:
        """Remember who shops; the server says how long that holds."""
        if self._cancel_shopping:
            self._cancel_shopping()
            self._cancel_shopping = None
        shoppers = [s for s in shoppers if s.get("stale_in", 1) > 0]
        if shoppers:
            soonest = min(s.get("stale_in", 900) for s in shoppers)
            left = [{**s, "stale_in": s.get("stale_in", 900) - soonest} for s in shoppers]
            self._cancel_shopping = async_call_later(
                self.hass, soonest, partial(self._shopping, left)
            )
        self._set_shoppers(
            tuple(Shopper(s["user_id"], tuple(s.get("list_ids") or ())) for s in shoppers)
        )

    @callback
    def _set_shoppers(self, shoppers: tuple[Shopper, ...]) -> None:
        self._shoppers = shoppers
        if self.data is not None and self.data.shoppers != shoppers:
            self.data = replace(self.data, shoppers=shoppers)
            self.async_update_listeners()

    # Doing

    async def async_do(
        self,
        method: str,
        path: str,
        body: Json | None = None,
        *,
        params: dict[str, str | int | None] | None = None,
        touches: Iterable[Area] = (),
        lists: Iterable[str] = (),
    ) -> Any:
        """Change something, then read back the part it changed."""
        try:
            answer = await self.client.request(
                method, path, self.household_id, body=body, params=params
            )
        except MitlistError as err:
            raise self.explain(err) from err
        touched = set(touches)
        await self.async_read(touched, lists)
        if Area.NEWS in touched:
            await self._async_read_news()
        return answer

    def explain(self, err: MitlistError) -> HomeAssistantError:
        """Turn a refusal into words for the person who asked."""
        if isinstance(err, MitlistAuthError):
            self.config_entry.async_start_reauth(self.hass)
            return HomeAssistantError(translation_domain=DOMAIN, translation_key="invalid_auth")
        if isinstance(err, MitlistScopeError):
            return HomeAssistantError(translation_domain=DOMAIN, translation_key="not_allowed")
        if isinstance(err, MitlistRequestError):
            return HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="refused",
                translation_placeholders={"error": str(err)},
            )
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        )
