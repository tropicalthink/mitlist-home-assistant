# mitlist for Home Assistant

For [mitlist](https://mitlist.me), the shared app for a household. Your shopping lists and chores become to-do lists in Home Assistant, your week a calendar, with sensors for what is due. Changes show up within seconds, in both directions.

## Install

1. [![Open in Home Assistant](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=tropicalthink&repository=mitlist-home-assistant&category=integration) opens this page in [HACS](https://hacs.xyz). Download **mitlist** and restart Home Assistant.
2. In mitlist, open **You → Connections → Integrations** and create a connection. Copy the token; it is shown once.
3. In Home Assistant, open **Settings → Devices & services**, add **mitlist**, and enter the token with your server's address: `https://api.mitlist.me`, or your own if you run it yourself.

Without HACS, copy `custom_components/mitlist` into Home Assistant's `config/custom_components` folder and restart.

The integration's options choose households, what to include, and how often to check when live updates are not available.

## Automations

Besides the to-do lists there are actions to skip or move a chore, put a recipe or the week's dinners on a shopping list, add an expense and answer a payment. Find them under `mitlist.` in the action picker.

## When something is off

- **Nothing updates.** Look at the connection sensor. `auth_failed` means the token was revoked: create a new one in mitlist and sign in again from the integration. `disconnected` recovers by itself.
- **Still stuck.** Download the diagnostics from the integration's page and [open an issue](https://github.com/tropicalthink/mitlist-home-assistant/issues).

Removing the integration deletes nothing in mitlist.

## Work on it

```bash
uv venv && uv pip install -r requirements_test.txt
uv run ruff check custom_components tests
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=. uv run pytest -q tests
```
