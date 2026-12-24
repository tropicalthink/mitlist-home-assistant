"""The dialogs: connect, sign in again, move, choose households."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .api import (
    MitlistAuthError,
    MitlistClient,
    MitlistConnectionError,
    MitlistError,
    MitlistScopeError,
    normalize_url,
)
from .const import CONF_HOUSEHOLDS, DOMAIN, HOSTED_URL, LOGGER
from .coordinator import MitlistConfigEntry

TOKEN = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="off"))
SERVER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
        vol.Required(CONF_TOKEN): TOKEN,
        vol.Required(CONF_VERIFY_SSL, default=True): BooleanSelector(),
    }
)


class ConnectionFailedError(Exception):
    """The answer to a form is not usable; the argument is the error to show."""

    def __init__(self, field: str, error: str) -> None:
        """Keep the field and the error."""
        super().__init__(error)
        self.errors = {field: error}


async def async_connect(hass: HomeAssistant, answers: Mapping[str, Any]) -> dict[str, str]:
    """Try an address and a token; return the names of the households they reach."""
    client = MitlistClient(
        async_get_clientsession(hass, answers[CONF_VERIFY_SSL]),
        answers[CONF_URL],
        answers[CONF_TOKEN].strip(),
    )
    try:
        await client.async_get_features()
        households = await client.async_get_households()
    except MitlistAuthError as err:
        raise ConnectionFailedError(CONF_TOKEN, "invalid_auth") from err
    except MitlistScopeError as err:
        raise ConnectionFailedError(CONF_TOKEN, "no_households") from err
    except MitlistConnectionError as err:
        LOGGER.debug("Could not connect: %s", err)
        raise ConnectionFailedError("base", "cannot_connect") from err
    except MitlistError as err:
        LOGGER.warning("The server refused to say which households there are: %s", err)
        raise ConnectionFailedError("base", "unknown") from err
    if not households:
        raise ConnectionFailedError(CONF_TOKEN, "no_households")
    return {household["id"]: household["name"] for household in households}


def _clean(answers: dict[str, Any]) -> dict[str, Any]:
    try:
        url = normalize_url(answers[CONF_URL])
    except ValueError as err:
        raise ConnectionFailedError(CONF_URL, "invalid_url") from err
    return {**answers, CONF_URL: url, CONF_TOKEN: answers[CONF_TOKEN].strip()}


def _households_schema(households: Mapping[str, str], chosen: Iterable[str]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOUSEHOLDS, default=list(chosen)): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=household_id, label=name)
                        for household_id, name in households.items()
                    ],
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                )
            )
        }
    )


class MitlistConfigFlow(ConfigFlow, domain=DOMAIN):
    """Connect a mitlist server."""

    VERSION = 1

    def __init__(self) -> None:
        """Start empty."""
        self._server: dict[str, Any] = {}
        self._households: dict[str, str] = {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the address and the token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                self._server = _clean(user_input)
                found = await async_connect(self.hass, self._server)
            except ConnectionFailedError as err:
                errors = err.errors
            else:
                taken = _taken(self.hass)
                self._households = {i: name for i, name in found.items() if i not in taken}
                if not self._households:
                    return self.async_abort(reason="already_configured")
                if len(found) == 1:
                    return self._finish(list(found))
                return await self.async_step_households()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                SERVER_SCHEMA, _without_token(user_input) or {CONF_URL: HOSTED_URL}
            ),
            errors=errors,
        )

    async def async_step_households(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask which of the token's households to show."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_HOUSEHOLDS]:
                return self._finish(user_input[CONF_HOUSEHOLDS])
            errors[CONF_HOUSEHOLDS] = "choose_one"
        return self.async_show_form(
            step_id="households",
            data_schema=_households_schema(self._households, self._households),
            errors=errors,
        )

    def _finish(self, chosen: list[str]) -> ConfigFlowResult:
        return self.async_create_entry(
            title=", ".join(self._households[i] for i in chosen),
            data=self._server,
            options={CONF_HOUSEHOLDS: chosen},
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The token does not work any more."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new token."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            server = _clean({**entry.data, **user_input})
            errors = await self._async_check(entry, server)
            if not errors:
                return self.async_update_reload_and_abort(entry, data=server)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_TOKEN): TOKEN}),
            errors=errors,
            description_placeholders={"title": entry.title},
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for another address or token; an empty token keeps the old one."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input.get(CONF_TOKEN) or entry.data[CONF_TOKEN]
            try:
                server = _clean({**user_input, CONF_TOKEN: token})
            except ConnectionFailedError as err:
                errors = err.errors
            else:
                errors = await self._async_check(entry, server)
                if not errors:
                    return self.async_update_reload_and_abort(entry, data=server)
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_URL): SERVER_SCHEMA.schema[CONF_URL],
                        vol.Optional(CONF_TOKEN): TOKEN,
                        vol.Required(CONF_VERIFY_SSL): BooleanSelector(),
                    }
                ),
                _without_token(user_input or entry.data),
            ),
            errors=errors,
        )

    async def _async_check(
        self, entry: MitlistConfigEntry, server: Mapping[str, Any]
    ) -> dict[str, str]:
        """Check that the entry's households are where the answers lead."""
        try:
            found = await async_connect(self.hass, server)
        except ConnectionFailedError as err:
            return err.errors
        if not set(entry.options[CONF_HOUSEHOLDS]) & set(found):
            return {CONF_TOKEN: "other_households"}
        return {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: MitlistConfigEntry) -> MitlistOptionsFlow:
        """Return the options dialog."""
        return MitlistOptionsFlow()


def _without_token(answers: Mapping[str, Any] | None) -> dict[str, Any]:
    return {key: value for key, value in (answers or {}).items() if key != CONF_TOKEN}


@callback
def _taken(hass: HomeAssistant, but: str | None = None) -> set[str]:
    """Return the households other entries show already."""
    return {
        household
        for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        if entry.entry_id != but
        for household in entry.options[CONF_HOUSEHOLDS]
    }


class MitlistOptionsFlow(OptionsFlowWithReload):
    """Choose which households to show."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask which."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_HOUSEHOLDS]:
                return self.async_create_entry(data=user_input)
            errors[CONF_HOUSEHOLDS] = "choose_one"
        entry: MitlistConfigEntry = self.config_entry
        try:
            found = await async_connect(self.hass, entry.data)
        except ConnectionFailedError as err:
            return self.async_abort(reason=next(iter(err.errors.values())))
        taken = _taken(self.hass, entry.entry_id)
        households = {i: name for i, name in found.items() if i not in taken}
        return self.async_show_form(
            step_id="init",
            data_schema=_households_schema(
                households, [i for i in entry.options[CONF_HOUSEHOLDS] if i in households]
            ),
            errors=errors,
        )
