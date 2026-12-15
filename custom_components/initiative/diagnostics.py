"""Diagnostics for the Initiative integration."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant

from .const import CONF_SUBSCRIPTIONS, CONF_USERNAME, CONF_WEBHOOK_ID

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

TO_REDACT = {
    CONF_API_KEY,
    CONF_URL,
    CONF_USERNAME,
    CONF_WEBHOOK_ID,
    "secret",
    "target_url",
    "unique_id",
    "title",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: InitiativeConfigEntry
) -> dict[str, Any]:
    """What the entry holds and last read, without its secrets or names."""
    runtime = entry.runtime_data
    data = runtime.coordinator.data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "subscriptions": async_redact_data(entry.data.get(CONF_SUBSCRIPTIONS, []), TO_REDACT),
        "push_status": runtime.push.status,
        "people": [
            {
                "last_update_success": person.coordinator.last_update_success,
                "overview_read": person.coordinator.data is not None,
            }
            for person in runtime.people.values()
        ],
        "last_update_success": runtime.coordinator.last_update_success,
        "communities": sorted(data.communities),
        "projects": {
            key: {
                "initiative_id": project.initiative_id,
                "can_write": project.can_write,
                "statuses": [
                    {"id": s["id"], "category": s["category"], "position": s["position"]}
                    for s in project.statuses
                ],
                "tasks": len(project.tasks),
            }
            for key, project in data.projects.items()
        },
        "calendars": {
            key: {
                "initiative_id": calendar.initiative_id,
                "can_write": calendar.can_write,
                "events": len(calendar.events),
            }
            for key, calendar in data.calendars.items()
        },
        "counter_groups": {
            key: {
                "initiative_id": group.initiative_id,
                "kinds": [group.kinds.group, group.kinds.item],
                "counters": len(group.counters),
            }
            for key, group in data.counter_groups.items()
        },
        "boards": {
            key: {"initiative_id": board.initiative_id, "can_post": board.can_post}
            for key, board in data.boards.items()
        },
        "overview": {
            "open_tasks": data.overview.open_tasks,
            "overdue_tasks": data.overview.overdue_tasks,
            "due_today": data.overview.due_today,
            "unread_notifications": data.overview.unread_notifications,
        },
    }
