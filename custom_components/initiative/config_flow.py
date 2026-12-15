"""Config flow for Initiative: an API key, then what to sync."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple
from urllib.parse import urlsplit

try:  # Home Assistant 2026.9 replaced voluptuous with probatio.
    import probatio as vol
except ImportError:  # pragma: no cover
    import voluptuous as vol  # type: ignore[no-redef]

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    InitiativeAuthError,
    InitiativeClient,
    InitiativeConnectionError,
    InitiativeError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
)
from .const import (
    CONF_CALENDARS,
    CONF_COMMUNITIES,
    CONF_COUNTER_GROUPS,
    CONF_MY_TASKS_CALENDAR,
    CONF_PEOPLE,
    CONF_POST_BOARDS,
    CONF_PROJECTS,
    CONF_PUSH,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    CONF_USERNAME,
    DEFAULT_SCAN_MINUTES,
    DEFAULT_URL,
    DOMAIN,
    LOGGER,
    MAX_SCAN_MINUTES,
    MIN_SCAN_MINUTES,
    POST_KIND,
    item_key,
    parse_item_key,
)
from .coordinator import counter_group_kind, person_issue_id

CONF_PERSON = "person"
#: The options naming what syncs, in the order :class:`SyncChoices` offers them.
SYNCED = (CONF_CALENDARS, CONF_PROJECTS, CONF_COUNTER_GROUPS, CONF_POST_BOARDS)

URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
KEY_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class CannotValidate(Exception):
    """The server or key could not be used; ``reason`` is the form error."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


async def validate(
    hass: HomeAssistant, url: str, api_key: str
) -> tuple[InitiativeClient, dict[str, Any]]:
    """Reach the server and read the key's owner."""
    client = InitiativeClient(async_get_clientsession(hass), url, api_key.strip())
    try:
        await client.version()
        user = await client.me()
    except InitiativeAuthError as err:
        raise CannotValidate("invalid_auth") from err
    except InitiativeForbiddenError as err:
        raise CannotValidate("key_refused") from err
    except InitiativeNotFoundError as err:
        raise CannotValidate("not_initiative") from err
    except InitiativeConnectionError as err:
        raise CannotValidate("cannot_connect") from err
    except InitiativeError as err:
        LOGGER.exception("Unexpected answer while setting up Initiative")
        raise CannotValidate("unknown") from err
    return client, user


def unique_id_for(client: InitiativeClient, user: Mapping[str, Any]) -> str:
    """One entry per account on a server."""
    return f"{client.url}#{user['id']}"


def title_for(client: InitiativeClient, user: Mapping[str, Any]) -> str:
    """The entry's title: the account and its server."""
    return f"{user.get('username') or user['id']} @ {urlsplit(client.url).netloc}"


def _multi(options: list[SelectOptionDict], *, dropdown: bool = False) -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=options,
            multiple=True,
            mode=SelectSelectorMode.DROPDOWN if dropdown else SelectSelectorMode.LIST,
        )
    )


class SyncChoices(NamedTuple):
    """What the chosen communities offer to sync, as options."""

    calendars: list[SelectOptionDict]
    projects: list[SelectOptionDict]
    counter_groups: list[SelectOptionDict]
    post_boards: list[SelectOptionDict]


async def sync_choices(
    client: InitiativeClient,
    communities: Mapping[int, str],
    chosen: Iterable[int],
) -> SyncChoices:
    """The calendars, projects, counter groups and boards of the chosen
    communities. A board is offered where the account may post.
    """
    chosen = list(chosen)
    prefix = len(chosen) > 1
    calendars: list[SelectOptionDict] = []
    projects: list[SelectOptionDict] = []
    groups: list[SelectOptionDict] = []
    boards: list[SelectOptionDict] = []
    for community_id in chosen:
        community = communities.get(community_id, str(community_id))
        initiatives: dict[int, str] = {}
        for initiative in await client.initiatives(community_id):
            initiatives[int(initiative["id"])] = initiative["name"]
            if POST_KIND in ((initiative.get("can") or {}).get("create") or []):
                boards.append(
                    SelectOptionDict(
                        value=item_key(community_id, initiative["id"]),
                        label=f"{community} › {initiative['name']}"
                        if prefix
                        else initiative["name"],
                    )
                )
        for calendar in await client.calendars(community_id):
            label = f"{community} › {calendar['name']}" if prefix else calendar["name"]
            calendars.append(
                SelectOptionDict(value=item_key(community_id, calendar["id"]), label=label)
            )
        for project in await client.projects(community_id):
            initiative = project.get("initiative") or {}
            if initiative.get("id") is not None and initiative.get("name"):
                initiatives[int(initiative["id"])] = initiative["name"]
            parts = [community if prefix else None, initiative.get("name"), project["name"]]
            projects.append(
                SelectOptionDict(
                    value=item_key(community_id, project["id"]),
                    label=" › ".join(p for p in parts if p),
                )
            )
        for group in await _counter_groups(client, community_id):
            parts = [
                community if prefix else None,
                initiatives.get(group.get("initiative_id")),
                group["name"],
            ]
            groups.append(
                SelectOptionDict(
                    value=item_key(community_id, group["id"]),
                    label=" › ".join(p for p in parts if p),
                )
            )
    return SyncChoices(*(_by_label(found) for found in (calendars, projects, groups, boards)))


def _by_label(options: list[SelectOptionDict]) -> list[SelectOptionDict]:
    return sorted(options, key=lambda o: o["label"].casefold())


async def _counter_groups(client: InitiativeClient, community_id: int) -> list[dict[str, Any]]:
    """A community's counter groups, read only from the initiatives that have
    one. None where the Counters plug-in is not installed.
    """
    try:
        counts = await client.tool_counts(community_id)
    except InitiativeForbiddenError, InitiativeNotFoundError:
        return []
    kind = counter_group_kind(counts)
    if kind is None:
        return []
    found: list[dict[str, Any]] = []
    for initiative_id, count in sorted(counts[kind].items()):
        if count:
            found.extend(
                await client.plugin_tool_rows(community_id, kind, initiative_id=initiative_id)
            )
    return found


def _keep(selected: Iterable[str], communities: Iterable[int]) -> list[str]:
    allowed = set(communities)
    return [key for key in selected if parse_item_key(key)[0] in allowed]


class InitiativeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an Initiative account."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a flow."""
        self._client: InitiativeClient | None = None
        self._user: dict[str, Any] = {}
        self._data: dict[str, Any] = {}
        self._communities: dict[int, str] = {}
        self._chosen: list[int] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> InitiativeOptionsFlow:
        """What can be changed later."""
        return InitiativeOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the server and an API key."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                client, user = await validate(
                    self.hass, user_input[CONF_URL], user_input[CONF_API_KEY]
                )
            except CannotValidate as err:
                errors["base"] = err.reason
            else:
                await self.async_set_unique_id(unique_id_for(client, user))
                self._abort_if_unique_id_configured()
                self._client, self._user = client, user
                self._data = {
                    CONF_URL: client.url,
                    CONF_API_KEY: user_input[CONF_API_KEY].strip(),
                    CONF_USER_ID: int(user["id"]),
                }
                try:
                    found = await client.communities()
                except InitiativeError:
                    errors["base"] = "cannot_connect"
                else:
                    self._communities = {int(c["id"]): c["name"] for c in found}
                    if not self._communities:
                        return self.async_abort(reason="no_communities")
                    if len(self._communities) == 1:
                        self._chosen = list(self._communities)
                        return await self.async_step_sync()
                    return await self.async_step_communities()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_URL): URL_SELECTOR,
                        vol.Required(CONF_API_KEY): KEY_SELECTOR,
                    }
                ),
                user_input or {CONF_URL: DEFAULT_URL},
            ),
            description_placeholders={"cloud_url": DEFAULT_URL},
            errors=errors,
        )

    async def async_step_communities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the communities to sync from."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._chosen = [int(c) for c in user_input[CONF_COMMUNITIES]]
            if self._chosen:
                return await self.async_step_sync()
            errors["base"] = "no_community_chosen"
        return self.async_show_form(
            step_id="communities",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_COMMUNITIES): _multi(
                        [
                            SelectOptionDict(value=str(cid), label=name)
                            for cid, name in self._communities.items()
                        ]
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_sync(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the calendars, projects, counter groups and boards to sync."""
        assert self._client is not None
        if user_input is not None:
            return self.async_create_entry(
                title=title_for(self._client, self._user),
                data=self._data,
                options={
                    CONF_COMMUNITIES: self._chosen,
                    CONF_CALENDARS: user_input.get(CONF_CALENDARS, []),
                    CONF_PROJECTS: user_input.get(CONF_PROJECTS, []),
                    CONF_COUNTER_GROUPS: user_input.get(CONF_COUNTER_GROUPS, []),
                    CONF_POST_BOARDS: user_input.get(CONF_POST_BOARDS, []),
                    CONF_MY_TASKS_CALENDAR: user_input.get(CONF_MY_TASKS_CALENDAR, True),
                    CONF_PUSH: user_input.get(CONF_PUSH, False),
                    CONF_SCAN_INTERVAL: DEFAULT_SCAN_MINUTES,
                },
            )
        try:
            choices = await sync_choices(self._client, self._communities, self._chosen)
        except InitiativeError:
            return self.async_abort(reason="cannot_connect")
        return self.async_show_form(
            step_id="sync",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_CALENDARS, default=[]): _multi(
                        choices.calendars, dropdown=True
                    ),
                    vol.Optional(CONF_PROJECTS, default=[]): _multi(
                        choices.projects, dropdown=True
                    ),
                    vol.Optional(CONF_COUNTER_GROUPS, default=[]): _multi(
                        choices.counter_groups, dropdown=True
                    ),
                    vol.Optional(CONF_POST_BOARDS, default=[]): _multi(
                        choices.post_boards, dropdown=True
                    ),
                    vol.Optional(CONF_MY_TASKS_CALENDAR, default=True): BooleanSelector(),
                    vol.Optional(CONF_PUSH, default=False): BooleanSelector(),
                }
            ),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The key stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new API key for the same account."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                _, user = await validate(self.hass, entry.data[CONF_URL], user_input[CONF_API_KEY])
            except CannotValidate as err:
                errors["base"] = err.reason
            else:
                if int(user["id"]) != entry.data[CONF_USER_ID]:
                    errors["base"] = "wrong_account"
                else:
                    return self.async_update_reload_and_abort(
                        entry, data_updates={CONF_API_KEY: user_input[CONF_API_KEY].strip()}
                    )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_API_KEY): KEY_SELECTOR}),
            description_placeholders={"title": entry.title, "url": entry.data[CONF_URL]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the server address or the key, for the same account."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                client, user = await validate(
                    self.hass, user_input[CONF_URL], user_input[CONF_API_KEY]
                )
            except CannotValidate as err:
                errors["base"] = err.reason
            else:
                if int(user["id"]) != entry.data[CONF_USER_ID]:
                    errors["base"] = "wrong_account"
                else:
                    await self.async_set_unique_id(unique_id_for(client, user))
                    return self.async_update_reload_and_abort(
                        entry,
                        unique_id=unique_id_for(client, user),
                        title=title_for(client, user),
                        data_updates={
                            CONF_URL: client.url,
                            CONF_API_KEY: user_input[CONF_API_KEY].strip(),
                        },
                    )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_URL): URL_SELECTOR,
                        vol.Required(CONF_API_KEY): KEY_SELECTOR,
                    }
                ),
                user_input or {CONF_URL: entry.data[CONF_URL]},
            ),
            errors=errors,
        )


class InitiativeOptionsFlow(OptionsFlowWithReload):
    """Change what syncs and how."""

    def __init__(self) -> None:
        """Start an options flow."""
        self._communities: dict[int, str] = {}
        self._options: dict[str, Any] = {}

    def _client(self) -> InitiativeClient:
        entry = self.config_entry
        runtime = getattr(entry, "runtime_data", None)
        if runtime is not None:
            return runtime.client
        return InitiativeClient(
            async_get_clientsession(self.hass), entry.data[CONF_URL], entry.data[CONF_API_KEY]
        )

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Change what syncs, or who is linked."""
        return self.async_show_menu(step_id="init", menu_options=["settings", "people"])

    async def async_step_people(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Link a Home Assistant user to their own Initiative account, or unlink them."""
        entry = self.config_entry
        linked: dict[str, dict[str, Any]] = dict(entry.data.get(CONF_PEOPLE, {}))
        users = sorted(
            (
                user
                for user in await self.hass.auth.async_get_users()
                if not user.system_generated and user.is_active
            ),
            key=lambda u: (u.name or "").casefold(),
        )
        names = {user.id: user.name or user.id for user in users}
        errors: dict[str, str] = {}
        if user_input is not None:
            ha_user_id = user_input[CONF_PERSON]
            api_key = (user_input.get(CONF_API_KEY) or "").strip()
            if not api_key:
                if ha_user_id in linked:
                    linked.pop(ha_user_id)
                    ir.async_delete_issue(
                        self.hass, DOMAIN, person_issue_id(entry.entry_id, ha_user_id)
                    )
                    return self._save_people(linked)
                errors[CONF_API_KEY] = "key_required"
            else:
                try:
                    _, user = await validate(self.hass, entry.data[CONF_URL], api_key)
                except CannotValidate as err:
                    errors["base"] = err.reason
                else:
                    linked[ha_user_id] = {
                        CONF_API_KEY: api_key,
                        CONF_USER_ID: int(user["id"]),
                        CONF_USERNAME: user.get("username") or str(user["id"]),
                    }
                    ir.async_delete_issue(
                        self.hass, DOMAIN, person_issue_id(entry.entry_id, ha_user_id)
                    )
                    return self._save_people(linked)
        listing = "\n".join(
            f"- {names[ha_user_id]} → {link.get(CONF_USERNAME) or link[CONF_USER_ID]}"
            for ha_user_id, link in linked.items()
            if ha_user_id in names
        )
        return self.async_show_form(
            step_id="people",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_PERSON): SelectSelector(
                            SelectSelectorConfig(
                                options=[
                                    SelectOptionDict(value=user.id, label=names[user.id])
                                    for user in users
                                ],
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        ),
                        vol.Optional(CONF_API_KEY): KEY_SELECTOR,
                    }
                ),
                {CONF_PERSON: user_input[CONF_PERSON]} if user_input else {},
            ),
            description_placeholders={"linked": listing or "–"},
            errors=errors,
        )

    def _save_people(self, linked: dict[str, dict[str, Any]]) -> ConfigFlowResult:
        """Store the links in the entry's data, where its keys live, and reload."""
        entry = self.config_entry
        self.hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_PEOPLE: linked})
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_create_entry(data=dict(entry.options))

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the communities, and how to stay up to date."""
        options = self.config_entry.options
        errors: dict[str, str] = {}
        if not self._communities:
            try:
                found = await self._client().communities()
            except InitiativeError:
                return self.async_abort(reason="cannot_connect")
            self._communities = {int(c["id"]): c["name"] for c in found}
        if user_input is not None:
            chosen = [int(c) for c in user_input[CONF_COMMUNITIES]]
            if chosen:
                self._options = {
                    **options,
                    CONF_COMMUNITIES: chosen,
                    CONF_MY_TASKS_CALENDAR: user_input[CONF_MY_TASKS_CALENDAR],
                    CONF_PUSH: user_input[CONF_PUSH],
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                }
                return await self.async_step_sync()
            errors["base"] = "no_community_chosen"
        current = [str(c) for c in options.get(CONF_COMMUNITIES, []) if c in self._communities]
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_COMMUNITIES, default=current): _multi(
                        [
                            SelectOptionDict(value=str(cid), label=name)
                            for cid, name in self._communities.items()
                        ]
                    ),
                    vol.Required(
                        CONF_MY_TASKS_CALENDAR,
                        default=options.get(CONF_MY_TASKS_CALENDAR, True),
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_PUSH, default=options.get(CONF_PUSH, False)
                    ): BooleanSelector(),
                    vol.Required(
                        CONF_SCAN_INTERVAL,
                        default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_MINUTES),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_MINUTES,
                            max=MAX_SCAN_MINUTES,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                            unit_of_measurement="min",
                        )
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_sync(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the calendars, projects, counter groups and boards."""
        chosen = self._options[CONF_COMMUNITIES]
        if user_input is not None:
            return self.async_create_entry(
                data={
                    **self._options,
                    **{option: user_input.get(option, []) for option in SYNCED},
                }
            )
        try:
            choices = await sync_choices(self._client(), self._communities, chosen)
        except InitiativeError:
            return self.async_abort(reason="cannot_connect")
        options = self.config_entry.options
        schema: dict[Any, Any] = {}
        for option, offered in zip(SYNCED, choices, strict=True):
            values = {o["value"] for o in offered}
            schema[
                vol.Optional(
                    option,
                    default=[k for k in _keep(options.get(option, []), chosen) if k in values],
                )
            ] = _multi(offered, dropdown=True)
        return self.async_show_form(step_id="sync", data_schema=vol.Schema(schema))
