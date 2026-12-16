# Initiative for Home Assistant

A custom Home Assistant integration (domain `initiative`), installed from the Home Assistant Marketplace (formerly HACS), that
talks to an [Initiative](https://github.com/beyonders-studio/initiative) server over its
REST API with a user's API key. Calendars become calendar entities, projects become to-do
lists, counter groups become devices of number entities, initiatives' boards become notify
entities that post, and Initiative's webhooks push changes in.

## Commands

```bash
uv venv --python 3.14 .venv && uv pip install --python .venv -r requirements_test.txt
.venv/bin/pytest                 # every test; quick, no network
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

CI runs the same three (`tests.yml`) plus hassfest and the Marketplace's validation, `hacs/action` (`validate.yml`).
The organization only runs allowed actions, pinned by commit: keep the SHA and a
version comment when bumping one.
Run everything from the repo root: inside `custom_components/initiative`, `calendar.py`
shadows the standard library's `calendar`.

## Layout (`custom_components/initiative/`)

| File | Holds |
|---|---|
| `api.py` | `InitiativeClient`: every request, paging (`page`/`page_size` → `{items, has_next}`), and status codes mapped to `InitiativeError` subclasses. No Home Assistant imports. |
| `coordinator.py` | `InitiativeCoordinator` reads the synced projects, calendars, counter groups and the overview counts; `PersonCoordinator` reads one linked person's counts. |
| `people.py` | Linked people, and `acting_ha_user`, which reads who is running the current action from the entity's context. |
| `entity.py` | Unique-id and device helpers, and `InitiativeEntity.acting()` / `.owner()`: the client and user a change is made as. |
| `convert.py` | Initiative ↔ Home Assistant shapes: events, all-day bounds, repeat rules, due dates, to-do items, plain text → a post's headline and Lexical body. |
| `todo.py`, `calendar.py`, `number.py`, `notify.py`, `sensor.py`, `event.py` | The platforms. The task actions are methods on the to-do entity, the counter actions on the number entity, `create_post` on the board's notify entity. |
| `push.py` | The webhook: subscriptions on Initiative, signature checks, de-duplication, the bus event and the Activity entities. |
| `services.py` / `services.yaml` | The `initiative.*` actions, registered once in `async_setup` against the to-do entity domain. |
| `config_flow.py` | Setup (URL, key, communities, what to sync), reauth, reconfigure, and the options menu (settings, people). |
| `errors.py` | `raise_for`: Initiative refusals → translated `HomeAssistantError`s, naming the person when one acted. |
| `strings.json` | Every user-facing word. `translations/en.json` is an identical copy, and a test fails when they differ. |
| `brand/` | The icon Home Assistant shows; no brands-repo PR is needed. |

## Rules

- **Minimum Home Assistant is 2026.9** (`hacs.json`, which the Marketplace still reads). It replaced voluptuous with
  `probatio`; schemas import `try: import probatio as vol / except ImportError: import
  voluptuous as vol`.
- **Minimum Initiative is 0.85.0** (README.md): an older server answers 404 to these paths.
- **Words live in `strings.json`**, copied to `translations/en.json`. Exceptions use
  `translation_domain`/`translation_key`, never an English message. Write plainly: say
  what happened and what to do, in the user's terms.
- **Secrets live in the entry's `data`** (the main key, each linked person's key, webhook
  secrets); choices live in `options`. Add any new secret to `TO_REDACT` in
  `diagnostics.py`.
- **A write is made as whoever acted.** Every write calls `self.acting()` *before its first
  `await`* (the context is only the action's until then) and passes the actor's
  `person` to `raise_for`. Calls Home Assistant makes without a user (to-do reordering, the
  calendar card's websocket edits) use `self.owner()`. A linked person's refusal is
  reported, never retried with the entry's key.
- **Reads use the entry's own account.** Lists and calendars show what it can see.
- **Never truncate a description.** Task lists only carry a plain-text excerpt; an edit is
  refused when the full description holds more.
- **Mind the rate limit**: 100 requests a minute per address. A refresh reads a few
  requests per community, two per synced counter group, one per community with a synced
  board, plus three or four per linked person. A webhook delivery only about posts reads
  nothing again. Counter writes keep the row the write answers with instead of reading again.
- **Unique ids start with `entry_uid(entry)`**, the entry's `"{url}#{user_id}"`, so two
  accounts never collide. Devices: the account, one per community, one per linked person;
  `_remove_stale_devices` removes what is no longer synced.

## Initiative API facts worth knowing

- Base `/api/v1`, `Authorization: Bearer ppk_…`. Community content sits under `/c/{id}/…`;
  the caller's own cross-community views under `/me/…`.
- Errors: 401 `COULD_NOT_VALIDATE_CREDENTIALS`, 403 `USER_API_KEY_READ_ONLY` for a
  read-only key, 404 for content in an initiative the caller isn't in, 429 rate limited.
- Task filters are JSON `conditions` (`{field, op, value}` or `{logic, conditions}`);
  `status_category` is a virtual field (backlog, todo, in_progress, done).
- Calendar entries return only events that *start* inside the window (at most 400 days),
  so reads start a week early to catch one still running. All-day events run from UTC
  midnight to 23:59:59 UTC of their last day.
- Webhook deliveries are signed: `X-Initiative-Signature: sha256=HMAC(secret, "<ts>.<body>")`,
  at most 300 s old, and name what changed rather than carrying the new values.
- Counters are a tool plug-in, not a built-in tool. Its routes are the generic
  `/c/{id}/plugin-tools/{kind}/…`, and its kinds differ per install
  (`counter_group.<uid>`, with `counter.<uid>` items under it): find them from
  `/tools/counts/by-initiative` and `GET /plugin-tools/{kind}/declaration`, never hard-code
  them.
  `POST …/{row_id}/step` moves a counter atomically within its bounds. Webhook events
  name the kinds (`counter.<uid>.updated`).
- The API's source and OpenAPI spec are in the Initiative repo (`backend/app/api`).

## Tests

`tests/conftest.py` patches `InitiativeClient` with an autospec mock (`mock_client`)
holding fixed communities, a project, a calendar, tasks and events. A key added to
`mock_client.by_key` gets a client of its own; `sam_client` and `link()` use that for a
linked person. Drive behaviour through Home Assistant (service calls, websocket commands,
flows) rather than calling entity methods. Pass a `Context(user_id=…)` to act as someone.

## Releasing

1. Bump `version` in `manifest.json` and `pyproject.toml` together (a test checks).
2. Commit, tag `vX.Y.Z`, push, and publish a GitHub release for the tag: the Marketplace
   installs releases.
3. Getting listed in the Marketplace's catalog is a pull request to `hacs/default`, once
   hassfest and `hacs/action` pass with no ignored checks.

Commit messages are imperative, first line at most 50 characters, and never mention coding
agents.
