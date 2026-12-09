"""The coordinator that keeps one account's Initiative data."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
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
    CONF_PROJECTS,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_MINUTES,
    DOMAIN,
    EVENT_LOOKAHEAD,
    EVENT_LOOKBACK,
    LOGGER,
    OPEN_CATEGORIES,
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

        reachable = {int(c["id"]): c for c in await self.client.communities()}
        communities: dict[int, Community] = {}
        projects: dict[str, Project] = {}
        calendars: dict[str, Calendar] = {}

        for community_id in sorted(set(projects_wanted) | set(calendars_wanted)):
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
            except (InitiativeForbiddenError, InitiativeNotFoundError) as err:
                LOGGER.warning("Community %s refused the key: %s", community_id, err)

        return InitiativeData(
            communities=communities,
            projects=projects,
            calendars=calendars,
            overview=await read_overview(self.client),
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
