"""Words the integration says itself, in Home Assistant's language."""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.translation import async_get_cached_translations, async_get_translations

from .const import DOMAIN

SLOTS = ("breakfast", "lunch", "dinner", "snack")


async def async_load_words(hass: HomeAssistant) -> None:
    """Have the words ready before an entity needs one."""
    await async_get_translations(hass, hass.config.language, "selector", [DOMAIN])


@callback
def word(hass: HomeAssistant, group: str, key: str) -> str:
    """Return a word of a selector's options; the key itself when there is none."""
    words = async_get_cached_translations(hass, hass.config.language, "selector", DOMAIN)
    return words.get(f"component.{DOMAIN}.selector.{group}.options.{key}", key)
