"""Constants for the Initiative integration."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Final

DOMAIN: Final = "initiative"
LOGGER = logging.getLogger(__package__)

#: The Initiative cloud, offered as the server address when setting up.
DEFAULT_URL: Final = "https://initiativetasks.com"

# Config entry data.
CONF_USER_ID: Final = "user_id"
CONF_WEBHOOK_ID: Final = "webhook_id"
CONF_SUBSCRIPTIONS: Final = "subscriptions"
#: Home Assistant users linked to an Initiative account of their own, by user id.
CONF_PEOPLE: Final = "people"
CONF_USERNAME: Final = "username"

# Config entry options.
CONF_COMMUNITIES: Final = "communities"
CONF_CALENDARS: Final = "calendars"
CONF_PROJECTS: Final = "projects"
CONF_COUNTER_GROUPS: Final = "counter_groups"
#: Initiatives whose board the entry posts to, as ``item_key(community, initiative)``.
CONF_POST_BOARDS: Final = "post_boards"
CONF_MY_TASKS_CALENDAR: Final = "my_tasks_calendar"
CONF_PUSH: Final = "push_updates"
CONF_SCAN_INTERVAL: Final = "scan_interval"

DEFAULT_SCAN_MINUTES: Final = 5
MIN_SCAN_MINUTES: Final = 1
MAX_SCAN_MINUTES: Final = 60

#: How long a completed task stays on its to-do list.
COMPLETED_VISIBLE_FOR: Final = timedelta(days=7)

#: How far back the calendar asks for events, so one still running is found:
#: Initiative answers with the events that *start* inside a window.
EVENT_LOOKBACK: Final = timedelta(days=7)
#: The window the coordinator keeps for each calendar's current/next event.
EVENT_LOOKAHEAD: Final = timedelta(days=60)
#: The longest window Initiative's calendar accepts is 400 days.
MAX_EVENT_WINDOW: Final = timedelta(days=390)

OPEN_CATEGORIES: Final = ("backlog", "todo", "in_progress")
DONE_CATEGORY: Final = "done"
STATUS_CATEGORIES: Final = (*OPEN_CATEGORIES, DONE_CATEGORY)
PRIORITIES: Final = ("low", "medium", "high", "urgent")

#: The key of the Counters plug-in's tool. Its kind on a server is
#: ``counter_group.<install id>``, found by asking which tools a community has.
COUNTER_GROUP_KEY: Final = "counter_group"
#: The posts tool's kind, as an initiative's ``can.create`` names it.
POST_KIND: Final = "post"
#: The most a post's headline may hold.
MAX_POST_TITLE: Final = 255

#: Fired on the bus for every change a webhook delivers.
EVENT_INITIATIVE: Final = "initiative_event"

#: Webhook event types the integration subscribes to.
WEBHOOK_EVENT_TYPES: Final = (
    "tasks.created",
    "tasks.updated",
    "tasks.deleted",
    "calendar_events.created",
    "calendar_events.updated",
    "calendar_events.deleted",
    "projects.updated",
    "comments.created",
    "posts.created",
    # A scheduled post goes up as an update that stamps ``published_at``.
    "posts.updated",
)

# Activity event types, what the event entity reports.
ACTIVITY_TASK_CREATED: Final = "task_created"
ACTIVITY_TASK_UPDATED: Final = "task_updated"
ACTIVITY_TASK_COMPLETED: Final = "task_completed"
ACTIVITY_TASK_ASSIGNED: Final = "task_assigned_to_me"
ACTIVITY_TASK_DELETED: Final = "task_deleted"
ACTIVITY_EVENT_CREATED: Final = "event_created"
ACTIVITY_EVENT_UPDATED: Final = "event_updated"
ACTIVITY_EVENT_DELETED: Final = "event_deleted"
ACTIVITY_COMMENT_CREATED: Final = "comment_created"
ACTIVITY_POST_PUBLISHED: Final = "post_published"
ACTIVITY_TYPES: Final = (
    ACTIVITY_TASK_CREATED,
    ACTIVITY_TASK_UPDATED,
    ACTIVITY_TASK_COMPLETED,
    ACTIVITY_TASK_ASSIGNED,
    ACTIVITY_TASK_DELETED,
    ACTIVITY_EVENT_CREATED,
    ACTIVITY_EVENT_UPDATED,
    ACTIVITY_EVENT_DELETED,
    ACTIVITY_COMMENT_CREATED,
    ACTIVITY_POST_PUBLISHED,
)

#: Dispatcher signal an activity is sent on: format with the entry id.
SIGNAL_ACTIVITY: Final = f"{DOMAIN}_activity_{{}}"


def item_key(community_id: int, item_id: int) -> str:
    """The option value naming a calendar, project, counter group or post board
    (by its initiative) in a community.
    """
    return f"{community_id}:{item_id}"


def parse_item_key(key: str) -> tuple[int, int]:
    """The community and item a :func:`item_key` names."""
    community, _, item = key.partition(":")
    return int(community), int(item)
