# mitlist for Home Assistant

<picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/tropicalthink/mitlist/new-main-fr/docs/readme/hero-dark.webp"><img src="https://raw.githubusercontent.com/tropicalthink/mitlist/new-main-fr/docs/readme/hero-light.webp" width="100%" alt="mitlist: the trick to living together. A red squirrel holds an acorn beside the name; two phones show a shared shopping list and what everyone owes."></picture>

[mitlist](https://mitlist.me) is an app for the people who share a home: shopping lists, chores, money and meals. This integration puts your household into Home Assistant, live and in both directions. It works with mitlist.me and with a server of your own, and speaks English, German, French, Spanish and Dutch.

## Install

It needs Home Assistant 2026.4 or newer and [HACS](https://hacs.xyz).

1. [Open this page in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=tropicalthink&repository=mitlist-home-assistant&category=integration) and download **mitlist**.
2. Restart Home Assistant.
3. In the mitlist app, open **You → Connections → Integrations** and create a Home Assistant connection. Two switches decide what Home Assistant may do: **Allow Home Assistant to make changes** and **Include financial data**. Copy the token; it is shown once.
4. In Home Assistant, open **Settings → Devices & services → Add integration**, choose **mitlist** and paste the token. Change the server address only if you run your own server. If the token covers several households, choose the ones you want; **Configure** changes that later.

What Home Assistant does in mitlist, it does as the person whose token it is.

To remove it, delete the entry under **Devices & services**, then the connection in mitlist.

## What you get

A device per household. The examples below are for a household called Home.

| | |
|---|---|
| **Lists** `todo.home_groceries` | Every list, with ticking, renaming, reordering and notes. On a shopping list “2 l milk” becomes two litres of milk, and a thing already there gets the amount added. Say “add milk to the groceries list” to Assist. |
| **Chores** `todo.home_chores` | Every open turn with its day and person, and what was done today. Tick to do it, untick to take it back, change the date to move it. |
| **A chore** `sensor.home_bins`, `button.home_bins_done` | Whose turn it is, with `due`, `due_today`, `late`, `next`, `last_done` and `last_done_by`. The button does it, once a day. |
| **Chores due today** `sensor.home_chores_due_today` | How many, with their names; also one per person. |
| **Dinner tonight** `sensor.home_dinner_tonight` | The recipe, with cook, servings and note. |
| **Calendars** `calendar.home_meals` | Meals, chores, reminders, bills and time away, one calendar each. |
| **Shopping now** `binary_sensor.home_shopping_now` | On while somebody is on a shopping trip, with who and for which lists. |
| **Money** `sensor.home_balance_kim` | Each person's balance (above zero is owed to them), what was spent this month, and payments waiting for your answer. |
| **Pinwall** `notify.home_pinwall` | Messages become notes. |
| **What just happened** `event.home_list_activity` | Also for chores, meals, money, the pinwall and the household. |

Off until you turn them on: dinner tomorrow and each chore's date.

For automations, the trigger **Event received** takes one of these and the types you want; its attributes say who did it and to what:

| Entity | Types |
|---|---|
| `event.home_list_activity` | `item_added`, `item_checked` |
| `event.home_chore_activity` | `done`, `skipped`, `moved`, `handed_on` |
| `event.home_meal_activity` | `meal_planned`, `recipe_added` |
| `event.home_money_activity` | `expense_added`, `expense_changed`, `expense_deleted`, `payment_sent`, `payment_confirmed`, `payment_declined` |
| `event.home_pinwall_activity` | `note_pinned` |
| `event.home_household_activity` | `joined`, `returned`, `left`, `removed`, `away` |

### Actions

People and recipes go by name, a chore by its sensor, a list by its to-do entity. Every field is explained under **Developer tools → Actions**.

- **Lists**: `mitlist.add_items`, `mitlist.create_list`
- **Chores**: `mitlist.skip_chore`, `mitlist.move_chore`, `mitlist.add_chore_supplies`
- **Meals**: `mitlist.plan_meal`, `mitlist.get_recipes` (answers), `mitlist.add_recipe_to_list`, `mitlist.shop_for_meals`
- **Money**: `mitlist.add_expense` (paid by you and split between everyone unless you say otherwise), `mitlist.record_payment`, `mitlist.answer_payment`
- **The household**: `mitlist.pin_note`, `mitlist.set_away`, `mitlist.end_away`

## Five automations

Remind whoever has the bins:

```yaml
alias: Whoever has the bins
triggers:
  - trigger: time
    at: "18:00:00"
conditions:
  - "{{ state_attr('sensor.home_bins', 'due_today') }}"
actions:
  - action: "notify.mobile_app_{{ states('sensor.home_bins') | slugify }}"
    data:
      message: The bins are yours today.
```

Show the list at the shop:

```yaml
alias: The list at the shop
triggers:
  - trigger: zone
    entity_id: person.sam
    zone: zone.supermarket
    event: enter
actions:
  - action: todo.get_items
    target:
      entity_id: todo.home_groceries
    data:
      status: needs_action
    response_variable: groceries
  - action: notify.mobile_app_sam
    data:
      title: Groceries
      message: "{{ groceries['todo.home_groceries']['items'] | map(attribute='summary') | join(', ') }}"
```

Tell whoever is shopping what was added a moment ago:

```yaml
alias: One more thing
triggers:
  - trigger: event.received
    target:
      entity_id: event.home_list_activity
    options:
      event_type: item_added
conditions:
  - condition: state
    entity_id: binary_sensor.home_shopping_now
    state: "on"
actions:
  - action: "notify.mobile_app_{{ state_attr('binary_sensor.home_shopping_now', 'people') | first | slugify }}"
    data:
      message: "{{ trigger.to_state.attributes.person }} also needs {{ trigger.to_state.attributes.item }}."
```

Buy coffee before it runs out:

```yaml
alias: Coffee is running low
triggers:
  - trigger: numeric_state
    entity_id: sensor.coffee_beans
    below: 10
actions:
  - action: mitlist.add_items
    target:
      entity_id: todo.home_groceries
    data:
      items: 1 kg coffee beans
```

Split the electricity on the first of the month:

```yaml
alias: Electricity on the first
triggers:
  - trigger: time
    at: "08:00:00"
conditions:
  - "{{ now().day == 1 }}"
actions:
  - action: mitlist.add_expense
    data:
      description: Electricity
      amount: "{{ states('sensor.electricity_cost_last_month') }}"
      category: utilities
```

## When something is off

- **Something is missing.** The token may not see it: money needs **Include financial data**, and ticking, buttons and actions that change something need **Allow Home Assistant to make changes**. A token's rights are fixed, so create a new connection and enter it with **Reconfigure** in the entry's menu.
- **Home Assistant asks to connect again.** The connection was removed in mitlist. Enter a new token; your entities stay.
- **Changes arrive late.** They normally take about a second. Look at **Live updates** on the household's device: while it is disconnected, mitlist is read every five minutes. On your own server, a proxy that holds back `/api/v1/events` is the usual cause.
- **The household belongs to somebody who moved out.** Home Assistant says so under **Repairs**, and a token of anyone who still lives there puts it right.
- **An older server of your own** does what it can. An action it does not know says so.

mitlist cannot record that somebody else did a chore: what Home Assistant ticks counts for the token's person. New chores, recipes and invitations are made in the app.

For a bug, [open an issue](https://github.com/tropicalthink/mitlist-home-assistant/issues) with the entry's **Download diagnostics**: they hold no names, words, amounts, addresses or tokens.

## Development

`docs/design.md` says what is in here and why.

```sh
uv venv --python 3.14 && uv pip install -r requirements_test.txt
uv run pytest               # with a made-up server
uv run python -m e2e.run    # with a real one, in Docker
```
