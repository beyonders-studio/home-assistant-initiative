"""Initiative calendars, and a calendar of the tasks assigned to me."""

from __future__ import annotations

import contextlib
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.components.calendar import (
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .api import InitiativeError
from .const import (
    CONF_CALENDARS,
    CONF_MY_TASKS_CALENDAR,
    DOMAIN,
    EVENT_LOOKBACK,
    MAX_EVENT_WINDOW,
    parse_item_key,
)
from .convert import (
    calendar_event,
    due_of,
    event_payload,
    is_done,
    overlaps,
)
from .coordinator import Calendar, InitiativeCoordinator, PersonCoordinator
from .entity import (
    InitiativeEntity,
    account_device,
    community_device,
    entry_uid,
    person_device,
    prune_entities,
)
from .errors import raise_for

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

PARALLEL_UPDATES = 0

RANGE_THIS_AND_FUTURE = "THISANDFUTURE"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InitiativeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a calendar entity for each synced calendar."""
    coordinator = entry.runtime_data.coordinator
    entities: list[CalendarEntity] = [
        InitiativeCalendar(coordinator, key) for key in entry.options.get(CONF_CALENDARS, [])
    ]
    if entry.options.get(CONF_MY_TASKS_CALENDAR, True):
        uid = entry_uid(entry)
        entities.append(
            MyTasksCalendar(
                coordinator,
                unique_id=f"{uid}_my_tasks",
                device_info=account_device(entry),
                translation_key="my_tasks",
            )
        )
        entities.extend(
            MyTasksCalendar(
                person.coordinator,
                unique_id=f"{uid}_person_{person.ha_user_id}_tasks",
                device_info=person_device(entry, person),
                translation_key="person_tasks",
            )
            for person in entry.runtime_data.people.values()
        )
    prune_entities(hass, entry, "calendar", {e.unique_id for e in entities if e.unique_id})
    async_add_entities(entities)


def _windows(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    """[start, end] cut into windows Initiative accepts."""
    windows = []
    cursor = start
    while cursor < end:
        upper = min(cursor + MAX_EVENT_WINDOW, end)
        windows.append((cursor, upper))
        cursor = upper
    return windows


class InitiativeCalendar(InitiativeEntity, CalendarEntity):
    """One Initiative calendar."""

    def __init__(self, coordinator: InitiativeCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self.key = key
        self.community_id, self.calendar_id = parse_item_key(key)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry_uid(entry)}_calendar_{self.community_id}_{self.calendar_id}"
        community = coordinator.data.communities.get(self.community_id)
        self._attr_device_info = community_device(
            entry,
            self.community_id,
            community.name if community else f"Community {self.community_id}",
        )
        calendar = self.calendar
        self._attr_name = calendar.name if calendar else f"Calendar {self.calendar_id}"

    @property
    def calendar(self) -> Calendar | None:
        """The calendar as last read."""
        return self.coordinator.data.calendars.get(self.key)

    @property
    def available(self) -> bool:
        """Whether the calendar was read."""
        return super().available and self.calendar is not None

    @property
    def supported_features(self) -> CalendarEntityFeature:
        """Writes, when the key's owner may add to the calendar."""
        calendar = self.calendar
        if calendar is None or not calendar.can_write:
            return CalendarEntityFeature(0)
        return (
            CalendarEntityFeature.CREATE_EVENT
            | CalendarEntityFeature.DELETE_EVENT
            | CalendarEntityFeature.UPDATE_EVENT
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        if (calendar := self.calendar) is not None:
            self._attr_name = calendar.name
        super()._handle_coordinator_update()

    @property
    def event(self) -> CalendarEvent | None:
        """The event happening now, or the next one."""
        calendar = self.calendar
        if calendar is None:
            return None
        now = dt_util.now()
        upcoming = [
            event
            for event in (calendar_event(raw) for raw in calendar.events)
            if event.end_datetime_local > now
        ]
        return min(upcoming, key=lambda e: e.start_datetime_local, default=None)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """The events taking up any of [start_date, end_date)."""
        found: dict[tuple[str | None, str | None], CalendarEvent] = {}
        try:
            for lower, upper in _windows(start_date - EVENT_LOOKBACK, end_date):
                for raw in await self.coordinator.client.calendar_entries(
                    self.community_id,
                    lower,
                    upper,
                    [self.calendar_id],
                    tz=self.coordinator.time_zone,
                ):
                    event = calendar_event(raw)
                    if overlaps(event, start_date, end_date):
                        found[(event.uid, event.recurrence_id or event.start.isoformat())] = event
        except InitiativeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="read_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        return sorted(found.values(), key=lambda e: e.start_datetime_local)

    async def async_create_event(self, **kwargs: Any) -> None:
        """Add an event to the calendar."""
        actor = self.acting()
        payload = {**event_payload(kwargs), "calendar_id": self.calendar_id}
        try:
            await actor.client.create_event(self.community_id, payload)
        except InitiativeError as err:
            raise_for(err, actor.person)
        await self.coordinator.async_request_refresh()

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Change an event, or one occurrence of a repeating one and maybe those after it."""
        actor = self.acting()
        payload = event_payload(event, partial=True)
        if recurrence_id:
            scope = "following" if recurrence_range == RANGE_THIS_AND_FUTURE else "this"
            payload.update(scope=scope, occurrence=recurrence_id)
            if scope == "this":
                payload.pop("recurrence", None)
        else:
            payload.setdefault("recurrence", None)
        try:
            await actor.client.update_event(self.community_id, int(uid), payload)
        except InitiativeError as err:
            raise_for(err, actor.person)
        await self.coordinator.async_request_refresh()

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Delete an event, or one occurrence of a repeating one and maybe those after it."""
        actor = self.acting()
        scope = None
        if recurrence_id:
            scope = "following" if recurrence_range == RANGE_THIS_AND_FUTURE else "this"
        try:
            await actor.client.delete_event(
                self.community_id, int(uid), scope=scope, occurrence=recurrence_id
            )
        except InitiativeError as err:
            raise_for(err, actor.person)
        await self.coordinator.async_request_refresh()


def task_event(task: dict[str, Any]) -> CalendarEvent | None:
    """A task on the calendar, on the day (or at the time) it is due."""
    due = due_of(task.get("due_date"))
    if due is None:
        return None
    end = due + timedelta(days=1) if not isinstance(due, datetime) else due
    where = " › ".join(
        part for part in (task.get("community_name"), task.get("project_name")) if part
    )
    return CalendarEvent(
        start=due,
        end=end,
        summary=f"✓ {task['title']}" if is_done(task) else task["title"],
        description=task.get("description_excerpt") or None,
        location=where or None,
        uid=f"task-{task['id']}",
    )


class MyTasksCalendar(CoordinatorEntity[InitiativeCoordinator | PersonCoordinator], CalendarEntity):
    """The tasks assigned to a key's owner, by when they are due, across
    communities: the entry's own account, or a linked person.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: InitiativeCoordinator | PersonCoordinator,
        *,
        unique_id: str,
        device_info: DeviceInfo,
        translation_key: str,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = unique_id
        self._attr_device_info = device_info
        self._attr_translation_key = translation_key
        self._next: CalendarEvent | None = None

    @property
    def event(self) -> CalendarEvent | None:
        """The next task due."""
        return self._next

    async def async_update(self) -> None:
        """Find the next task due, when the entity is polled."""
        now = dt_util.now()
        events = await self._events(now - timedelta(days=1), now + timedelta(days=30))
        self._next = min(
            (e for e in events if e.end_datetime_local > now),
            key=lambda e: e.start_datetime_local,
            default=None,
        )

    async def async_added_to_hass(self) -> None:
        """Read the next task once the entity is added."""
        await super().async_added_to_hass()
        with contextlib.suppress(HomeAssistantError):
            await self.async_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.hass.async_create_task(self._async_refresh_next())

    async def _async_refresh_next(self) -> None:
        try:
            await self.async_update()
        except HomeAssistantError:
            return
        self.async_write_ha_state()

    async def _events(self, start: datetime, end: datetime) -> list[CalendarEvent]:
        found: dict[str | None, CalendarEvent] = {}
        try:
            for lower, upper in _windows(start, end):
                for task in await self.coordinator.client.my_task_entries(
                    lower, upper, tz=self.coordinator.time_zone
                ):
                    event = task_event(task)
                    if event is not None and overlaps(event, start, end):
                        found[f"{event.uid}@{event.start.isoformat()}"] = event
        except InitiativeError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="read_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        return sorted(found.values(), key=lambda e: e.start_datetime_local)

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        """The tasks due in [start_date, end_date)."""
        return await self._events(start_date, end_date)
