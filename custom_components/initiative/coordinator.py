"""The coordinator that keeps one account's Initiative data."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    InitiativeAuthError,
    InitiativeClient,
    InitiativeError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
    iso,
)
from .const import (
    COMPLETED_VISIBLE_FOR,
    CONF_CALENDARS,
    CONF_COUNTER_GROUPS,
    CONF_POST_BOARDS,
    CONF_PROJECTS,
    CONF_SCAN_INTERVAL,
    COUNTER_GROUP_KEY,
    DEFAULT_SCAN_MINUTES,
    DOMAIN,
    EVENT_LOOKAHEAD,
    EVENT_LOOKBACK,
    LOGGER,
    OPEN_CATEGORIES,
    POST_KIND,
    item_key,
    parse_item_key,
)

if TYPE_CHECKING:
    from . import InitiativeConfigEntry


@dataclass(slots=True)
class Community:
    """A community the account syncs from."""

    id: int
    name: str


@dataclass(slots=True)
class Project:
    """A synced project and the tasks its to-do list shows."""

    key: str
    community_id: int
    id: int
    name: str
    initiative_id: int | None
    statuses: list[dict[str, Any]]
    can_write: bool
    tasks: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class Calendar:
    """A synced calendar and its events around now."""

    key: str
    community_id: int
    id: int
    name: str
    initiative_id: int | None
    can_write: bool
    events: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True, frozen=True)
class CounterKinds:
    """Where a community keeps its counters: the Counters plug-in's kinds
    there, and its counters' counter field with that field's bounds.
    """

    #: The counter groups' kind, ``counter_group.<install id>``.
    group: str
    #: The counters' kind, the item under a group.
    item: str
    #: The key of a counter's counter field.
    field: str
    #: Its bounds, step and start: each a number, or the key of a number
    #: field of the same counter.
    bounds: dict[str, Any]


@dataclass(slots=True)
class Counter:
    """One counter in a counter group."""

    id: int
    name: str
    value: float | None
    minimum: float | None
    maximum: float | None
    step: float
    initial: float


@dataclass(slots=True)
class CounterGroup:
    """A synced counter group and its counters, in their order."""

    key: str
    community_id: int
    id: int
    name: str
    initiative_id: int | None
    kinds: CounterKinds
    counters: dict[int, Counter] = field(default_factory=dict)


@dataclass(slots=True)
class Board:
    """A synced initiative's board, which notices are posted to."""

    key: str
    community_id: int
    initiative_id: int
    name: str
    #: Whether the entry's account may post there.
    can_post: bool


@dataclass(slots=True)
class Overview:
    """Counts across every community the account belongs to."""

    open_tasks: int
    overdue_tasks: int
    due_today: int
    unread_notifications: int | None


@dataclass(slots=True)
class InitiativeData:
    """Everything one refresh read."""

    communities: dict[int, Community]
    projects: dict[str, Project]
    calendars: dict[str, Calendar]
    overview: Overview
    counter_groups: dict[str, CounterGroup] = field(default_factory=dict)
    boards: dict[str, Board] = field(default_factory=dict)


def open_conditions() -> list[dict[str, Any]]:
    """Tasks in a status that is not done."""
    return [{"field": "status_category", "op": "in_", "value": list(OPEN_CATEGORIES)}]


async def read_overview(client: InitiativeClient) -> Overview:
    """The counts of the tasks assigned to the key's owner, and their unread
    notifications.
    """
    now = dt_util.utcnow()
    today = dt_util.start_of_local_day()
    tomorrow = dt_util.start_of_local_day(today + timedelta(days=1, hours=2))
    open_ = open_conditions()
    try:
        unread: int | None = await client.unread_notification_count()
    except InitiativeForbiddenError, InitiativeNotFoundError:
        unread = None
    return Overview(
        open_tasks=await client.my_task_count(open_),
        overdue_tasks=await client.my_task_count(
            [*open_, {"field": "due_date", "op": "lt", "value": iso(now)}]
        ),
        due_today=await client.my_task_count(
            [
                *open_,
                {"field": "due_date", "op": "gte", "value": iso(today)},
                {"field": "due_date", "op": "lt", "value": iso(tomorrow)},
            ]
        ),
        unread_notifications=unread,
    )


def counter_group_kind(kinds: Iterable[str]) -> str | None:
    """The Counters plug-in's tool among a community's tool kinds, if it is
    installed there.
    """
    return next((k for k in kinds if k.partition(".")[0] == COUNTER_GROUP_KEY), None)


async def find_counter_kinds(client: InitiativeClient, community_id: int) -> CounterKinds | None:
    """Where a community keeps its counters, or None without the Counters
    plug-in.
    """
    group = counter_group_kind(await client.tool_counts(community_id))
    if group is None:
        return None
    tool = await client.plugin_tool(community_id, group)
    for item in tool.get("items") or []:
        if item.get("parent") != group:
            continue
        for declared in item.get("fields") or []:
            if declared.get("kind") == "counter":
                return CounterKinds(
                    group=group,
                    item=item["kind"],
                    field=declared["key"],
                    bounds=dict(declared.get("counter") or {}),
                )
    return None


def _number(value: Any) -> float | None:
    """A number as Initiative sends it, whole numbers as ints."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except TypeError, ValueError:
        return None
    return int(number) if number.is_integer() else number


def counter_of(row: dict[str, Any], kinds: CounterKinds) -> Counter:
    """A counter row as a :class:`Counter`, its bounds read from its fields."""
    fields = row.get("fields") or {}

    def bound(name: str) -> float | None:
        declared = kinds.bounds.get(name)
        return _number(fields.get(declared) if isinstance(declared, str) else declared)

    step = bound("step")
    return Counter(
        id=int(row["id"]),
        name=row.get("name") or "",
        value=_number(fields.get(kinds.field)),
        minimum=bound("min"),
        maximum=bound("max"),
        step=step if step is not None and step > 0 else 1,
        initial=bound("initial") or 0,
    )


def person_issue_id(entry_id: str, ha_user_id: str) -> str:
    """The repair issue raised when a linked person's key stops working."""
    return f"person_auth_{entry_id}_{ha_user_id}"


class InitiativeCoordinator(DataUpdateCoordinator[InitiativeData]):
    """Reads the synced projects, calendars and the account's overview."""

    config_entry: InitiativeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: InitiativeConfigEntry,
        client: InitiativeClient,
        user: dict[str, Any],
    ) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                minutes=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_MINUTES)
            ),
        )
        self.client = client
        self.user = user
        #: Where each community keeps its counters, once found.
        self._counter_kinds: dict[int, CounterKinds] = {}

    @property
    def user_id(self) -> int:
        """The account's user id."""
        return int(self.user["id"])

    @property
    def time_zone(self) -> str:
        """The zone dates are counted in: Home Assistant's."""
        return self.hass.config.time_zone

    def _selected(self, option: str) -> dict[int, set[int]]:
        by_community: dict[int, set[int]] = defaultdict(set)
        for key in self.config_entry.options.get(option, []):
            community_id, item_id = parse_item_key(key)
            by_community[community_id].add(item_id)
        return by_community

    async def _async_update_data(self) -> InitiativeData:
        try:
            return await self._read()
        except InitiativeAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from err
        except InitiativeError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

    async def _read(self) -> InitiativeData:
        now = dt_util.utcnow()
        projects_wanted = self._selected(CONF_PROJECTS)
        calendars_wanted = self._selected(CONF_CALENDARS)
        groups_wanted = self._selected(CONF_COUNTER_GROUPS)
        boards_wanted = self._selected(CONF_POST_BOARDS)

        reachable = {int(c["id"]): c for c in await self.client.communities()}
        communities: dict[int, Community] = {}
        projects: dict[str, Project] = {}
        calendars: dict[str, Calendar] = {}
        counter_groups: dict[str, CounterGroup] = {}
        boards: dict[str, Board] = {}

        for community_id in sorted(
            set(projects_wanted) | set(calendars_wanted) | set(groups_wanted) | set(boards_wanted)
        ):
            community = reachable.get(community_id)
            if community is None:
                LOGGER.warning("Community %s is no longer reachable", community_id)
                continue
            communities[community_id] = Community(community_id, community["name"])
            try:
                if wanted := projects_wanted.get(community_id):
                    projects.update(await self._read_projects(community_id, wanted, now))
                if wanted := calendars_wanted.get(community_id):
                    calendars.update(await self._read_calendars(community_id, wanted, now))
                if wanted := groups_wanted.get(community_id):
                    counter_groups.update(await self._read_counter_groups(community_id, wanted))
                if wanted := boards_wanted.get(community_id):
                    boards.update(await self._read_boards(community_id, wanted))
            except (InitiativeForbiddenError, InitiativeNotFoundError) as err:
                LOGGER.warning("Community %s refused the key: %s", community_id, err)

        return InitiativeData(
            communities=communities,
            projects=projects,
            calendars=calendars,
            overview=await read_overview(self.client),
            counter_groups=counter_groups,
            boards=boards,
        )

    async def _read_projects(
        self, community_id: int, wanted: set[int], now: datetime
    ) -> dict[str, Project]:
        found: dict[str, Project] = {}
        for raw in await self.client.projects(community_id):
            if raw["id"] not in wanted:
                continue
            key = item_key(community_id, raw["id"])
            can = raw.get("can") or {}
            found[key] = Project(
                key=key,
                community_id=community_id,
                id=raw["id"],
                name=raw["name"],
                initiative_id=raw.get("initiative_id"),
                statuses=sorted(raw.get("task_statuses") or [], key=lambda s: s["position"]),
                can_write=bool(can.get("contribute") or can.get("edit")),
            )
        if not found:
            return found
        tasks = await self.client.tasks(
            community_id,
            [
                {"field": "project_id", "op": "in_", "value": sorted(p.id for p in found.values())},
                {
                    "logic": "or",
                    "conditions": [
                        *open_conditions(),
                        {
                            "field": "completed_at",
                            "op": "gte",
                            "value": iso(now - COMPLETED_VISIBLE_FOR),
                        },
                    ],
                },
            ],
            sorting=[{"field": "position", "dir": "asc"}],
        )
        by_id = {project.id: project for project in found.values()}
        for task in tasks:
            if (project := by_id.get(task["project_id"])) is not None:
                project.tasks.append(task)
        return found

    async def _read_calendars(
        self, community_id: int, wanted: set[int], now: datetime
    ) -> dict[str, Calendar]:
        found: dict[str, Calendar] = {}
        for raw in await self.client.calendars(community_id):
            if raw["id"] not in wanted:
                continue
            key = item_key(community_id, raw["id"])
            can = raw.get("can") or {}
            found[key] = Calendar(
                key=key,
                community_id=community_id,
                id=raw["id"],
                name=raw["name"],
                initiative_id=raw.get("initiative_id"),
                can_write=bool(can.get("contribute") or can.get("edit")),
            )
        if not found:
            return found
        events = await self.client.calendar_entries(
            community_id,
            now - EVENT_LOOKBACK,
            now + EVENT_LOOKAHEAD,
            sorted(c.id for c in found.values()),
            tz=self.time_zone,
        )
        by_id = {calendar.id: calendar for calendar in found.values()}
        for event in events:
            if (calendar := by_id.get(event["calendar_id"])) is not None:
                calendar.events.append(event)
        return found

    async def _read_boards(self, community_id: int, wanted: set[int]) -> dict[str, Board]:
        """The wanted initiatives' boards: one request for the community."""
        found: dict[str, Board] = {}
        for raw in await self.client.initiatives(community_id):
            if raw["id"] not in wanted:
                continue
            key = item_key(community_id, raw["id"])
            found[key] = Board(
                key=key,
                community_id=community_id,
                initiative_id=raw["id"],
                name=raw["name"],
                can_post=POST_KIND in ((raw.get("can") or {}).get("create") or []),
            )
        return found

    async def _read_counter_groups(
        self, community_id: int, wanted: set[int]
    ) -> dict[str, CounterGroup]:
        """The wanted counter groups and their counters: two requests each,
        and two more the first time, to find where the community keeps them.
        """
        kinds = self._counter_kinds.get(community_id)
        if kinds is None:
            kinds = await find_counter_kinds(self.client, community_id)
            if kinds is None:
                LOGGER.warning("Community %s does not have the Counters plug-in", community_id)
                return {}
            self._counter_kinds[community_id] = kinds
        found: dict[str, CounterGroup] = {}
        for group_id in sorted(wanted):
            try:
                raw = await self.client.plugin_tool_row(community_id, kinds.group, group_id)
                rows = await self.client.plugin_tool_rows(
                    community_id, kinds.item, parent_id=group_id
                )
            except InitiativeNotFoundError:
                # Deleted, or the plug-in was installed again under a new kind.
                LOGGER.warning("Counter group %s in community %s is gone", group_id, community_id)
                self._counter_kinds.pop(community_id, None)
                continue
            key = item_key(community_id, group_id)
            found[key] = CounterGroup(
                key=key,
                community_id=community_id,
                id=group_id,
                name=raw["name"],
                initiative_id=raw.get("initiative_id"),
                kinds=kinds,
                counters={int(row["id"]): counter_of(row, kinds) for row in rows},
            )
        return found

    @callback
    def async_set_counter(self, group_key: str, row: dict[str, Any]) -> None:
        """Keep a counter as a write answered it, without reading again."""
        if (group := self.data.counter_groups.get(group_key)) is None:
            return
        counter = counter_of(row, group.kinds)
        if counter.id in group.counters:
            group.counters[counter.id] = counter
            self.async_update_listeners()


class PersonCoordinator(DataUpdateCoordinator[Overview]):
    """Reads the overview of one linked person's own Initiative account.

    A key that stops working raises a repair issue for that person rather
    than asking to set the whole entry up again.
    """

    config_entry: InitiativeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: InitiativeConfigEntry,
        client: InitiativeClient,
        ha_user_id: str,
        name: str,
    ) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_person_{ha_user_id}",
            update_interval=timedelta(
                minutes=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_MINUTES)
            ),
        )
        self.client = client
        self.ha_user_id = ha_user_id
        self.person_name = name

    @property
    def time_zone(self) -> str:
        """The zone dates are counted in: Home Assistant's."""
        return self.hass.config.time_zone

    async def _async_update_data(self) -> Overview:
        issue_id = person_issue_id(self.config_entry.entry_id, self.ha_user_id)
        try:
            overview = await read_overview(self.client)
        except InitiativeAuthError as err:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="person_invalid_auth",
                translation_placeholders={
                    "name": self.person_name,
                    "title": self.config_entry.title,
                },
            )
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="person_invalid_auth",
                translation_placeholders={"name": self.person_name},
            ) from err
        except InitiativeError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        return overview
