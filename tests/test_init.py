"""Tests for setting the integration up, its sensors and diagnostics."""

from __future__ import annotations

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.api import (
    InitiativeAuthError,
    InitiativeConnectionError,
    InitiativeForbiddenError,
)
from custom_components.initiative.diagnostics import async_get_config_entry_diagnostics

from .conftest import API_KEY, setup_integration


@pytest.fixture(autouse=True)
async def utc(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Count days in UTC, on 8 December 2026."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-08T12:00:00+00:00")


async def test_setup_and_unload(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """The entry loads its entities and unloads."""
    await setup_integration(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert hass.states.get("todo.home_chores") is not None
    assert hass.states.get("calendar.home_family") is not None
    # No activity entities while push is off.
    assert not hass.states.async_entity_ids("event")

    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED


async def test_overview_sensors(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Counts of my tasks and unread notifications."""
    await setup_integration(hass, config_entry)
    prefix = "sensor.ada_initiative_example_com"
    assert hass.states.get(f"{prefix}_my_open_tasks").state == "4"
    assert hass.states.get(f"{prefix}_my_overdue_tasks").state == "1"
    assert hass.states.get(f"{prefix}_my_tasks_due_today").state == "2"
    assert hass.states.get(f"{prefix}_unread_notifications").state == "3"

    open_, overdue, today = (c.args[0] for c in mock_client.my_task_count.await_args_list[:3])
    status = {"field": "status_category", "op": "in_", "value": ["backlog", "todo", "in_progress"]}
    assert open_ == [status]
    assert overdue == [
        status,
        {"field": "due_date", "op": "lt", "value": "2026-12-08T12:00:00+00:00"},
    ]
    assert today[1:] == [
        {"field": "due_date", "op": "gte", "value": "2026-12-08T00:00:00+00:00"},
        {"field": "due_date", "op": "lt", "value": "2026-12-09T00:00:00+00:00"},
    ]


async def test_unread_refused(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A server that will not count notifications leaves that sensor unavailable."""
    mock_client.unread_notification_count.side_effect = InitiativeForbiddenError()
    await setup_integration(hass, config_entry)
    state = hass.states.get("sensor.ada_initiative_example_com_unread_notifications")
    assert state.state == "unavailable"


async def test_task_query(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Tasks are read once per community: open, or done in the last week."""
    await setup_integration(hass, config_entry)
    community, conditions = mock_client.tasks.await_args.args
    assert community == 1
    assert conditions[0] == {"field": "project_id", "op": "in_", "value": [10]}
    assert conditions[1]["logic"] == "or"
    assert conditions[1]["conditions"][1] == {
        "field": "completed_at",
        "op": "gte",
        "value": "2026-12-01T12:00:00+00:00",
    }


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A refused key asks for a new one."""
    mock_client.me.side_effect = InitiativeAuthError()
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [f["context"]["source"] for f in flows] == ["reauth"]


async def test_unreachable_retries(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """An unreachable server is tried again later."""
    mock_client.me.side_effect = InitiativeConnectionError()
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unsynced_items_removed(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A project no longer synced loses its entity, and its community its device."""
    await setup_integration(hass, config_entry)
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    assert entities.async_get("todo.home_chores") is not None

    hass.config_entries.async_update_entry(
        config_entry, options={**config_entry.options, "calendars": [], "projects": []}
    )
    await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert entities.async_get("todo.home_chores") is None
    assert entities.async_get("calendar.home_family") is None
    names = {d.name for d in dr.async_entries_for_config_entry(devices, config_entry.entry_id)}
    assert names == {"ada @ initiative.example.com"}


async def test_diagnostics_redact(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Diagnostics leave out the key and the server."""
    await setup_integration(hass, config_entry)
    diagnostics = await async_get_config_entry_diagnostics(hass, config_entry)
    text = str(diagnostics)
    assert API_KEY not in text
    assert "initiative.example.com" not in text
    assert diagnostics["projects"]["1:10"]["tasks"] == 3
