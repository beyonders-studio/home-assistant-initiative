"""Fixtures for the Initiative integration's tests."""

from __future__ import annotations

from collections.abc import Generator
import copy
from typing import Any
from unittest.mock import AsyncMock, create_autospec, patch

from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.api import InitiativeClient
from custom_components.initiative.const import (
    CONF_CALENDARS,
    CONF_COMMUNITIES,
    CONF_MY_TASKS_CALENDAR,
    CONF_PEOPLE,
    CONF_PROJECTS,
    CONF_PUSH,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
)

pytest_plugins = "pytest_homeassistant_custom_component"

URL = "https://initiative.example.com"
API_KEY = "ppk_test"
USER: dict[str, Any] = {"id": 7, "username": "ada", "timezone": "UTC"}
COMMUNITIES = [{"id": 1, "name": "Home"}, {"id": 2, "name": "Club"}]
#: A second Initiative account, a linked person's.
SAM_KEY = "ppk_sam"
SAM: dict[str, Any] = {"id": 8, "username": "sam", "timezone": "UTC"}

STATUSES = [
    {"id": 100, "name": "Backlog", "category": "backlog", "position": 0},
    {"id": 101, "name": "To do", "category": "todo", "position": 1},
    {"id": 102, "name": "Doing", "category": "in_progress", "position": 2},
    {"id": 103, "name": "Done", "category": "done", "position": 3},
]
PROJECT = {
    "id": 10,
    "name": "Chores",
    "initiative_id": 3,
    "initiative": {"id": 3, "name": "House", "color": None},
    "can": {"contribute": True, "edit": True},
    "task_statuses": STATUSES,
}
CALENDAR = {
    "id": 20,
    "name": "Family",
    "initiative_id": None,
    "can": {"contribute": True, "edit": True},
}


def task(task_id: int, title: str, status: int = 101, **fields: Any) -> dict[str, Any]:
    """A task as the list endpoint answers it."""
    found = next(s for s in STATUSES if s["id"] == status)
    return {
        "id": task_id,
        "title": title,
        "project_id": 10,
        "task_status_id": status,
        "task_status": {**found, "project_id": 10},
        "position": float(task_id),
        "due_date": None,
        "completed_at": "2026-12-07T10:00:00+00:00" if found["category"] == "done" else None,
        "has_description": False,
        "description_excerpt": None,
        "assignees": [],
        "priority": "medium",
        **fields,
    }


TASKS = [
    task(1, "Take the bins out", due_date="2026-12-09T00:00:00+00:00"),
    task(2, "Fix the gate", status=102, due_date="2026-12-09T17:30:00+00:00"),
    task(3, "Buy milk", status=103),
]

EVENTS = [
    {
        "id": 50,
        "calendar_id": 20,
        "title": "Dentist",
        "description": None,
        "location": "High Street",
        "start_at": "2026-12-09T09:00:00+00:00",
        "end_at": "2026-12-09T10:00:00+00:00",
        "all_day": False,
        "recurrence": None,
        "series_id": None,
        "original_start": None,
    },
    {
        "id": 51,
        "calendar_id": 20,
        "title": "Holiday",
        "description": "Away",
        "location": None,
        "start_at": "2026-12-20T00:00:00+00:00",
        "end_at": "2026-12-22T23:59:59+00:00",
        "all_day": True,
        "recurrence": None,
        "series_id": None,
        "original_start": None,
    },
    {
        "id": 52,
        "calendar_id": 20,
        "title": "Swimming",
        "description": None,
        "location": None,
        "start_at": "2026-12-10T18:00:00+00:00",
        "end_at": "2026-12-10T19:00:00+00:00",
        "all_day": False,
        "recurrence": "RRULE:FREQ=WEEKLY;BYDAY=TH",
        "series_id": None,
        "original_start": "2026-12-10T18:00:00+00:00",
    },
]


GROUP_KIND = "counter_group.k1"
COUNTER_KIND = "counter.k1"
#: The Counters plug-in's tool as a community declares it.
COUNTER_TOOL = {
    "kind": GROUP_KIND,
    "key": "counter_group",
    "fields": [{"key": "description", "kind": "text"}],
    "items": [
        {
            "kind": COUNTER_KIND,
            "key": "counter",
            "parent": GROUP_KIND,
            "fields": [
                {
                    "key": "count",
                    "kind": "counter",
                    "counter": {
                        "min": "min",
                        "max": "max",
                        "step": "step",
                        "initial": "initial_count",
                    },
                },
                {"key": "min", "kind": "number"},
                {"key": "max", "kind": "number"},
                {"key": "step", "kind": "number"},
                {"key": "initial_count", "kind": "number"},
            ],
        }
    ],
    "actions": [],
}
COUNTER_GROUP = {"kind": GROUP_KIND, "id": 30, "name": "Scores", "initiative_id": 3, "fields": {}}


def counter(counter_id: int, name: str, count: float, **fields: Any) -> dict[str, Any]:
    """A counter as the plug-in tool routes answer it."""
    return {
        "kind": COUNTER_KIND,
        "id": counter_id,
        "parent_id": 30,
        "initiative_id": 3,
        "name": name,
        "fields": {
            "count": count,
            "min": None,
            "max": None,
            "step": 1,
            "initial_count": 0,
            **fields,
        },
    }


#: The initiatives of community 1: the account may post on House's board,
#: and only read Garden's.
INITIATIVES = [
    {"id": 3, "name": "House", "can": {"view": ["project", "post"], "create": ["project", "post"]}},
    {"id": 4, "name": "Garden", "can": {"view": ["post"], "create": []}},
]


def post(post_id: int, name: str, **fields: Any) -> dict[str, Any]:
    """A post as Initiative answers it."""
    return {
        "id": post_id,
        "initiative_id": 3,
        "name": name,
        "excerpt": "",
        "author": {"id": 7, "username": "ada", "display_name": "Ada"},
        "published_at": "2026-12-08T12:00:00+00:00",
        "is_published": True,
        "scheduled_for": None,
        "poll": None,
        **fields,
    }


COUNTERS = [
    counter(31, "Laps", 4, min=0, max=10),
    counter(32, "Raised", 120.5, step=0.5, initial_count=100),
]


def options(**overrides: Any) -> dict[str, Any]:
    """An entry's options, syncing the project and calendar."""
    return {
        CONF_COMMUNITIES: [1],
        CONF_CALENDARS: ["1:20"],
        CONF_PROJECTS: ["1:10"],
        CONF_MY_TASKS_CALENDAR: True,
        CONF_PUSH: False,
        CONF_SCAN_INTERVAL: 5,
        **overrides,
    }


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the custom integration in every test."""


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A set-up account."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="ada @ initiative.example.com",
        unique_id=f"{URL}#7",
        data={CONF_URL: URL, CONF_API_KEY: API_KEY, CONF_USER_ID: 7},
        options=options(),
    )


@pytest.fixture
def mock_client() -> Generator[AsyncMock]:
    """An Initiative client answering with the data above."""
    with (
        patch("custom_components.initiative.InitiativeClient", autospec=True) as cls,
        patch("custom_components.initiative.config_flow.InitiativeClient", new=cls),
    ):
        client = cls.return_value
        # A key added here gets a client of its own: a linked person's.
        client.by_key = {}
        cls.side_effect = lambda session, url, key: client.by_key.get(key, client)
        client.url = URL
        client.version.return_value = "0.90.0"
        client.me.return_value = USER
        client.communities.return_value = COMMUNITIES
        client.projects.return_value = [PROJECT]
        client.calendars.return_value = [CALENDAR]
        client.tasks.return_value = copy.deepcopy(TASKS)
        client.calendar_entries.return_value = copy.deepcopy(EVENTS)
        client.my_task_entries.return_value = [
            {**TASKS[0], "community_name": "Home", "project_name": "Chores"}
        ]
        client.my_task_count.side_effect = [4, 1, 2] * 50
        client.unread_notification_count.return_value = 3
        client.webhook_subscriptions.return_value = []
        client.create_task.return_value = {"id": 99, "title": "New"}
        client.tool_counts.return_value = {"projects": {3: 1}, GROUP_KIND: {3: 1}}
        client.initiatives.return_value = copy.deepcopy(INITIATIVES)
        client.create_post.return_value = post(60, "New")
        client.plugin_tool.return_value = COUNTER_TOOL
        client.plugin_tool_row.return_value = COUNTER_GROUP
        client.plugin_tool_rows.side_effect = lambda community_id, kind, **where: (
            copy.deepcopy(COUNTERS) if kind == COUNTER_KIND else [COUNTER_GROUP]
        )
        yield client


async def setup_integration(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Add the entry and set it up."""
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


@pytest.fixture
def sam_client(mock_client: AsyncMock) -> AsyncMock:
    """The client for Sam's own key, once Sam is linked."""
    client = create_autospec(InitiativeClient, instance=True)
    client.url = URL
    client.version.return_value = "0.90.0"
    client.me.return_value = SAM
    client.my_task_count.side_effect = [2, 1, 0] * 50
    client.unread_notification_count.return_value = 0
    client.my_task_entries.return_value = [
        {**TASKS[1], "community_name": "Home", "project_name": "Chores"}
    ]
    client.create_task.return_value = {"id": 98, "title": "Sam's"}
    client.create_post.return_value = post(61, "Sam's", author={"id": 8, "username": "sam"})
    mock_client.by_key[SAM_KEY] = client
    return client


def link(entry: MockConfigEntry, ha_user_id: str) -> MockConfigEntry:
    """``entry`` with Sam's Initiative account linked to a Home Assistant user."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=entry.title,
        unique_id=entry.unique_id,
        data={
            **entry.data,
            CONF_PEOPLE: {
                ha_user_id: {CONF_API_KEY: SAM_KEY, CONF_USER_ID: 8, CONF_USERNAME: "sam"}
            },
        },
        options=entry.options,
    )
