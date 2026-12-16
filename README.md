# Initiative for Home Assistant

Bring [Initiative](https://github.com/beyonders-studio/initiative) into Home Assistant: your calendars as calendar entities, your projects as to-do lists, your counters as numbers, boards you can post to from automations, counts of what's on your plate, and automations that react when something changes.

## What you get

| | |
|---|---|
| **Calendars** | Each calendar you pick is a calendar entity. Repeating events show every occurrence. Create, edit and delete events from Home Assistant, one occurrence or a whole series. |
| **Projects** | Each project you pick is a to-do list. Open tasks show in board order, and tasks finished in the last week show as completed. Check a task off to move it to the project's done status. Add, rename, reschedule, reorder and delete tasks too. |
| **Counters** | Each counter group you pick is a device, with a number entity for each of its counters, and with their min, max and step. Set a count from Home Assistant, or count up and down from automations. Counters added to or deleted from the group in Initiative come and go in Home Assistant too. Needs the community to have the Counters plug-in. |
| **Boards** | Each initiative board you pick is a notify entity: send it a message with `notify.send_message` and it's posted there, under the title, or under the message's first line when there is none. `initiative.create_post` can also ask a question with a poll, or hold the post back until a set time. |
| **My tasks** | A calendar of the tasks assigned to you, on the day they're due, across every community. |
| **Sensors** | My open tasks, my overdue tasks, my tasks due today, and unread notifications. |
| **People** | Link someone in Home Assistant to their own Initiative account: what they tick off is done as them, and they get their own tasks calendar and counts. |
| **Activity** | With push updates on, one event entity per community fires when a task is created, completed, assigned to you or deleted, when an event changes, when someone comments, and when a post goes up on a board. |
| **Actions** | `initiative.create_task`, `initiative.update_task`, `initiative.add_comment`, `initiative.increment_counter`, `initiative.decrement_counter` and `initiative.create_post`, for automations and scripts. |

Assist works with the calendars and lists too: *"Add descale the kettle to Chores"*, *"What's on the Family calendar today?"*

## Install

Initiative installs from the Home Assistant Marketplace, as a repository added from its link:

1. Go to **Settings › Marketplace** and select **Add from link**.
2. Enter `beyonders-studio/home-assistant-initiative` and select **Add**. The Marketplace asks you to connect GitHub the first time.
3. Open **Initiative** and install it, then restart Home Assistant.
4. **Settings › Devices & services › Add integration › Initiative.**

Needs Home Assistant 2026.9 or later, and a server running Initiative 0.85.0 or later. Before 2026.11, the Marketplace was HACS: add the same repository under HACS's **Custom repositories** as an **Integration**.

## Set up

1. In Initiative, open **My Settings › Security › API keys** and create a key. A **read-only** key lets you look at calendars and lists but not change them. Limit the key to one community if you only want that one.
2. In Home Assistant, keep `https://initiativetasks.com` for Initiative's cloud, or enter your own server's address, and paste the key.
3. Choose the communities, then the calendars, projects, counter groups and post boards to sync.

You can change what syncs, how often it checks, and push updates later under the integration's **Configure**.

## People

The integration has one Initiative account of its own, and by default everything done from Home Assistant is done as that account. Link the people in your household to their own accounts, and what each of them does is done as them: when your kid ticks off a chore on the dashboard, Initiative shows them as the one who finished it.

1. Each person creates an API key in their own Initiative account, on the same server, under **My Settings › Security › API keys**. It has to be able to make changes; it can be limited to one community.
2. Under the integration's **Configure › People**, choose their Home Assistant user and paste their key.

Each linked person gets a device with their own **Tasks** calendar and their own open, overdue and due-today counts, ready for a chore chart on a dashboard. `assign_to_me` in the actions assigns whoever ran the action.

To unlink someone, choose them under **People** and leave the key empty.

What's done as whom:

- **A linked person** acts with their own key. If their account can't reach that project, the change is refused with a message saying so; it is never made as the integration's account instead.
- **Anyone not linked, and automations**, act as the integration's account.
- **Reordering a to-do list** always acts as the integration's account: Home Assistant doesn't say who dragged the item.
- **Editing in the calendar card** acts as the integration's account for the same reason. The `calendar.create_event` action, run by a linked person, acts as them.
- **Voice** acts as the integration's account unless Home Assistant knows who is speaking.

What everyone sees on the lists and calendars is what the integration's account can see, so use an account that sees all the projects you sync.

## Push updates

Without push, the integration checks Initiative every five minutes, or at the interval you set.

With push on, Initiative tells Home Assistant the moment something changes, and the **Activity** entities start firing. Initiative only delivers to a public `https` address, so push needs one of:

- **Home Assistant Cloud**: a cloudhook is made for you.
- An **external URL** over `https`, under **Settings › System › Network**.

The integration subscribes to the whole community when you hold its **Webhooks** admin job. Otherwise it subscribes to each initiative your synced projects, calendars, counter groups and boards belong to. Calendars that belong to the whole community rather than an initiative then still update on the schedule.

Every change also fires an `initiative_event` on the event bus, with the community, the resource, what changed and its parents, for automations that need more than the Activity entity says.

## Actions

The actions target a project's to-do list. A task is named by its title or ID. A status is one of the project's statuses by name, or one of `backlog`, `todo`, `in_progress`, `done`.

```yaml
# When the washer finishes, file a task.
action: initiative.create_task
target:
  entity_id: todo.home_chores
data:
  title: Hang the washing out
  priority: high
  assign_to_me: true
  due_datetime: "{{ now() + timedelta(hours=1) }}"
```

```yaml
action: initiative.update_task
target:
  entity_id: todo.home_chores
data:
  item: Fix the gate
  status: Doing
```

```yaml
action: initiative.add_comment
target:
  entity_id: todo.home_chores
data:
  item: Fix the gate
  comment: "Hinge delivered {{ now().strftime('%H:%M') }}."
```

`create_task` answers with the new task's `task_id` when called with a response variable.

The counter actions target a counter's number entity. They count by the counter's own step, or by `amount`, and stop at its min and max. Two taps landing together both count, which setting the number's value can't promise.

```yaml
# Every time the front door opens, count one more visitor.
action: initiative.increment_counter
target:
  entity_id: number.open_day_visitors
```

```yaml
action: initiative.decrement_counter
target:
  entity_id: number.bake_sale_cakes_left
data:
  amount: 2
```

To set an exact count, or reset one, use `number.set_value`. Each counter's `initial_value` attribute is where Initiative's **Reset** sends it.

A board's notify entity posts what it's sent. The message is plain text, and each line becomes a paragraph. Like every change, a post is made as the linked person who ran the action, or as this entry's account.

```yaml
# Tell the house the bins go out tonight.
action: notify.send_message
target:
  entity_id: notify.home_house_board
data:
  title: Bin day
  message: Both bins go out tonight.
```

`initiative.create_post` posts in the same way. It can also ask a question, with at least two `poll_options`, and wait to go up until `publish_at`. It answers with the new post's `post_id`, and whether it's `published` yet.

```yaml
action: initiative.create_post
target:
  entity_id: notify.home_house_board
data:
  title: Dinner
  message: Vote by five.
  poll_options: [Pizza, Curry, Leftovers]
  poll_closes: "{{ today_at('17:00') }}"
```

## Automation example

```yaml
triggers:
  - trigger: state
    entity_id: event.home_activity
    attribute: event_type
    to: task_assigned_to_me
actions:
  - action: notify.mobile_app_phone
    data:
      title: New task
      message: "{{ trigger.to_state.attributes.title }}"
```

## Limits

- **Sign-in is by API key.** Signing in with your Initiative account (OAuth) is planned.
- **Descriptions.** A to-do item shows a plain-text excerpt of the task's description. Editing a description from Home Assistant is refused when the task's description holds more than the excerpt (formatting, pictures, more text), so nothing is lost. Edit those in Initiative.
- **Rate limits.** Each check reads a few requests per community, two per synced counter group, and one per community with a synced board. Initiative allows 100 a minute per address by default, which a short interval with many communities can reach.

## Development

```bash
uv venv --python 3.14 && uv pip install -r requirements_test.txt ruff
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

To try it in a Home Assistant install, copy `custom_components/initiative` into its `config/custom_components/` and restart.

## License

MIT
