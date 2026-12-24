# What this integration is

Written before version 1.0.0 was built, kept true since. It says what a person
gets, why, and what is left out.

## Who it is for

- The kitchen tablet: tonight's dinner, whose turn it is, the shopping list.
- The voice: "add milk to the groceries list".
- The automation: remind whoever has the bins, light the porch when somebody
  goes shopping, say who ticked the last thing.
- The household that keeps its own server, in any time zone, on a line that
  sometimes drops.

mitlist stays the place where a household is run. Home Assistant shows it,
ticks it off, adds to it and reacts to it.

## One entry is one connection

A connection is made in mitlist (You > Connections). Its token belongs to one
person, covers the households they picked, and carries their permissions.

- **What the token may do decides what is there.** There are no switches for
  it. A 403 for one area leaves that area out and nothing else. Only a 401 is
  a dead token.
- **Options** hold one thing: which of the token's households to show. No
  polling interval: changes arrive over a stream, and what is polled besides
  it is nothing a person can choose well.
- **Reconfigure** changes the address, the token and the certificate check.
  **Reauthentication** takes a new token. A housemate's token is fine as long
  as it covers the same households.
- A household can be in one entry only.
- Ids are built from mitlist's own ids (the household, the list, the chore,
  the person), never from the entry. Removing and adding again gives the same
  entities, with their history and their place on the dashboard.

Who the token belongs to is needed for "I paid" and "I am away". The server has
no answer for tokens, so it is read from the member list: the person who cannot
remove themselves or anyone who moved in before them is the last in the order
of moving in that they cannot remove. When a server cannot say, the action asks
for a name.

## Devices and entities

One device per household. Everything on it is about that household.

| Entity | What it says | Why |
| --- | --- | --- |
| To-do list per list | the lines, with amount and note, in mitlist's order | the shopping list on the wall and by voice |
| To-do list **Chores** | each open turn: what, when, who | tick it where you stand |
| Calendars **Meals**, **Chores**, **Reminders**, **Bills**, **Time away** | all-day events, reminders at their time | each can be shown, hidden and coloured by itself, so a title need not explain what it is |
| Sensor **Dinner tonight** | the dish, "Leftovers", "Eating out" or "Nothing planned" | the most looked-at thing on a kitchen tablet |
| Sensor **Dinner tomorrow** | the same, off by default | "take the meat out of the freezer" |
| Sensor per chore | whose turn it is | "remind whoever has the bins" |
| Sensor per chore, due | a date, off by default | for a card or a condition; the calendar has it too |
| Button per chore, done | does the turn | an NFC tag on the bin |
| Sensor **Chores due today** | how many, late ones included, with their names | a morning announcement |
| Sensor per person, chores due | the same for one person | their own dashboard |
| Sensor per person, balance | what they are owed, or owe (below zero) | "what do I owe" |
| Sensor **Spent this month** | in the household's currency | |
| Sensor **Payments to confirm** | payments waiting for the token's person | |
| Binary sensor **Shopping now** | whether somebody is shopping, who, for which lists | "last chance, Sam is at the shop" |
| Notify **Pinwall** | pins a note | the house writes to the household |
| Event **Lists**, **Chores**, **Meals**, **Money**, **Pinwall**, **Household** | what just happened, with a real type | see below |
| Binary sensor **Live updates** | whether the stream stands (diagnostic) | "why is nothing moving" |

Money entities exist only when the token may read money. Bills are money: the
server sends them to a token without that permission, and they are left out all
the same.

### Days

A household lives in its own time zone, whatever Home Assistant's is. A chore
stored as an instant is due on the household's day. A meal is a plain date.
Both are all-day events. A chore that repeats by the hour and a reminder keep
their time. At the household's midnight the "today" entities move on by
themselves.

### To-do lists

A line's text is the thing. Its amount and note stand below it, in the
description: the amount on the first line ("2 l"), the note under it. Editing
the description edits both. On a shopping list, what is typed or said is read
the way the app reads it: "2 l milk" is milk, two litres. A thing already on
the list gets the amount added instead of a second line. "7up" and "4 cheese
pizza" are names. On any other list the text is left as typed.

Assist knows an entity by its full name, "Home Groceries". So a new list gets
its own name as an alias, and "the groceries list" works from the start. The
alias follows a new name; one that a person removed stays away.

Chores:

- Ticking does the turn the entity showed. If a housemate did it a second
  earlier, nothing is done twice.
- What is done stays, ticked, until the household's midnight, and the chore's
  next turn stays out of sight until then unless it is due already. Unticking
  takes it back.
- Changing the due date moves the turn.
- The person stands in the description and cannot be changed there; **Move a
  chore** can.
- Nothing can be added or deleted here. A chore has a rhythm and people, which
  a to-do line cannot hold, and Home Assistant's "remove completed items"
  would delete chores.

### Events

Each area has one event entity. Its state is when, `event_type` is what, and
the attributes say who and which: `person`, `person_id`, and per kind
`item`, `list`, `chore`, `meal`, `date`, `description`, `amount`,
`currency`, `to`, `payment_id`, `note`.

| Entity | Types |
| --- | --- |
| Lists | `item_added`, `item_checked` |
| Chores | `done`, `skipped`, `moved`, `handed_on` |
| Meals | `meal_planned`, `recipe_added` |
| Money | `expense_added`, `expense_changed`, `expense_deleted`, `payment_sent`, `payment_confirmed`, `payment_declined` |
| Pinwall | `note_pinned` |
| Household | `joined`, `returned`, `left`, `removed`, `away` |

They are read from the household's own feed, which knows who and what; the
stream only says that something happened. What is older than 35 minutes when it
is first seen (Home Assistant was off, the server was away) is not fired: a
light should not flash for yesterday's milk. The feed is read after every live
event and with every full read. Somebody setting their time away sends no live
event, so `away` can come up to half an hour late.

## Actions

Everything a card can do goes through Home Assistant's own actions
(`todo.add_item`, `todo.update_item`, `todo.move_item`, `button.press`,
`notify.send_message`, `calendar.get_events`). These are for the rest. None
wants an id a person has to look up; people are named, recipes are named,
lists and chores are targets. The household is only asked for when there is
more than one.

| Action | On | Notes |
| --- | --- | --- |
| `add_items` | a list | one or many lines, read like typed ones |
| `create_list` | household | |
| `skip_chore` | a chore's sensor | |
| `move_chore` | a chore's sensor | another day, another person, or both |
| `add_chore_supplies` | a chore's sensor | onto a list |
| `plan_meal` | household | a recipe, leftovers or eating out; tonight's dinner by default |
| `get_recipes` | household | answers with recipes |
| `add_recipe_to_list` | a list | all of it, or only what is missing |
| `shop_for_meals` | a list | the coming days' ingredients; what is on the list already stays as it is, which is the server's rule |
| `add_expense` | household | paid by the token's person, between everyone, today, unless said otherwise |
| `record_payment` | household | |
| `answer_payment` | household | confirm or decline; the payment comes from the event |
| `pin_note` | household | with a reminder time |
| `set_away`, `end_away` | household | the token's person only: the server allows no other |

## Staying in step

- One coordinator per household holds everything; entities read from it.
- One stream per household. A change is mapped to the part it is about (one
  list's lines, the chores, the money) and that part is read once when the
  burst is over: half a second after the last change, two seconds at most
  after the first.
- After a drop the stream resumes where it was. When the server cannot replay
  the gap, everything is read once.
- While the stream stands, everything is read again every 30 minutes, without
  it every 5. When the stream drops, one read says at once whether the server
  is there, so entities go unavailable within seconds and not at the next poll.
- Our own writes read back only the part they changed.
- A part that fails (a 500 from one route) makes that part's entities
  unavailable, and only those.
- A list, chore or person that is gone takes its entities along; a household
  the person left takes its device along. When none is left, a repair says so.

## Older servers

`/oauth/providers` says what a server can do; an unknown field is refused
with a 400. Leftovers, eating out and meal notes are sent only where the server
says `meal_plan_entries`. Everything else used here is in every self-hosted
release.

## Left out

- **Creating chores, recipes and repeating bills.** Forms with many parts; the
  app does them well.
- **Counts of lists, notes, notifications and known groceries.** Nobody acts on
  them. The number of open lines is the to-do entity's state.
- **A refresh action.** `homeassistant.update_entity` does it.
- **Past expenses in the calendar.** A list of spending is not a calendar.
- **Housemates' own calendars.** The server gives them to people, not to
  connections.
- **Saying "I am shopping" from Home Assistant.** The same.
- **Photos.** A signed address runs out within minutes.
- **A dashboard card.** The built-in to-do, calendar, tile and button cards
  show all of this.
- **Discovery.** A mitlist server does not announce itself on the network.

## Ready for later

- If the server learns to answer who a token belongs to, only `find_me` in
  `models.py` and the coordinator that calls it change.
- If it learns to sign in with a code, it becomes a menu in the user step, next
  to the token.
