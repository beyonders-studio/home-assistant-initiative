"""Tests for calendars and the My tasks calendar."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.convert import calendar_event, event_payload

from .conftest import EVENTS, setup_integration

ENTITY = "calendar.home_family"


@pytest.fixture(autouse=True)
async def utc(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Count days in UTC, on 8 December 2026."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-08T12:00:00+00:00")


def test_all_day_event() -> None:
    """An all-day event ends the day after its last, as Home Assistant counts."""
    event = calendar_event(EVENTS[1])
    assert event.start == date(2026, 12, 20)
    assert event.end == date(2026, 12, 23)
    assert event.uid == "51"


def test_repeating_occurrence() -> None:
    """An occurrence names its series and its start there, with the rule."""
    event = calendar_event(EVENTS[2])
    assert event.uid == "52"
    assert event.recurrence_id == "2026-12-10T18:00:00+00:00"
    assert event.rrule == "FREQ=WEEKLY;BYDAY=TH"


def test_changed_occurrence() -> None:
    """A changed occurrence is its own row, but answers to its series."""
    event = calendar_event(
        {**EVENTS[2], "id": 60, "series_id": 52, "original_start": "2026-12-17T18:00:00+00:00"}
    )
    assert event.uid == "52"
    assert event.recurrence_id == "2026-12-17T18:00:00+00:00"


def test_unreadable_rule_is_dropped() -> None:
    """A rule Home Assistant cannot read leaves the event without one."""
    event = calendar_event({**EVENTS[0], "recurrence": "RRULE:FREQ=SOMETIMES"})
    assert event.rrule is None


async def test_all_day_payload(hass: HomeAssistant) -> None:
    """Home Assistant's exclusive end becomes Initiative's last day."""
    await hass.config.async_set_time_zone("UTC")
    payload = event_payload(
        {"dtstart": date(2026, 12, 24), "dtend": date(2026, 12, 26), "summary": "Visit"}
    )
    assert payload["start_at"] == "2026-12-24T00:00:00+00:00"
    assert payload["end_at"] == "2026-12-25T23:59:59+00:00"
    assert payload["all_day"] is True


async def test_state_is_next_event(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """The calendar's state is its next event."""
    await setup_integration(hass, config_entry)
    state = hass.states.get(ENTITY)
    assert state.state == "off"
    assert state.attributes["message"] == "Dentist"
    assert state.attributes["location"] == "High Street"


async def test_get_events(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Events overlapping the window, asked from a week before it."""
    await setup_integration(hass, config_entry)
    result = await hass.services.async_call(
        CALENDAR_DOMAIN,
        "get_events",
        {
            ATTR_ENTITY_ID: ENTITY,
            "start_date_time": "2026-12-09T00:00:00+00:00",
            "end_date_time": "2026-12-11T00:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )
    assert [e["summary"] for e in result[ENTITY]["events"]] == ["Dentist", "Swimming"]
    args = mock_client.calendar_entries.await_args
    assert args.args[0] == 1
    assert args.args[1] == datetime(2026, 12, 2, tzinfo=dt_util.UTC)
    assert args.args[3] == [20]


async def test_create_event(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """``calendar.create_event`` creates an event on the calendar."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        CALENDAR_DOMAIN,
        "create_event",
        {
            ATTR_ENTITY_ID: ENTITY,
            "summary": "Boiler service",
            "start_date_time": "2026-12-15 09:00:00",
            "end_date_time": "2026-12-15 10:00:00",
            "location": "Home",
        },
        blocking=True,
    )
    community, payload = mock_client.create_event.await_args.args
    assert community == 1
    assert payload == {
        "title": "Boiler service",
        "start_at": "2026-12-15T09:00:00+00:00",
        "end_at": "2026-12-15T10:00:00+00:00",
        "all_day": False,
        "location": "Home",
        "tz": "UTC",
        "calendar_id": 20,
    }


@pytest.mark.parametrize(
    ("recurrence_id", "recurrence_range", "expected"),
    [
        (None, None, {"scope": None, "occurrence": None}),
        (
            "2026-12-10T18:00:00+00:00",
            None,
            {"scope": "this", "occurrence": "2026-12-10T18:00:00+00:00"},
        ),
        (
            "2026-12-10T18:00:00+00:00",
            "THISANDFUTURE",
            {"scope": "following", "occurrence": "2026-12-10T18:00:00+00:00"},
        ),
    ],
)
async def test_delete_event(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    config_entry: MockConfigEntry,
    recurrence_id: str | None,
    recurrence_range: str | None,
    expected: dict[str, Any],
) -> None:
    """Deleting one occurrence, those following, or the whole event."""
    await setup_integration(hass, config_entry)
    entity = hass.data["entity_components"][CALENDAR_DOMAIN].get_entity(ENTITY)
    await entity.async_delete_event("52", recurrence_id, recurrence_range)
    mock_client.delete_event.assert_awaited_once_with(1, 52, **expected)


async def test_update_one_occurrence(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Changing one occurrence leaves the series' rule alone."""
    await setup_integration(hass, config_entry)
    entity = hass.data["entity_components"][CALENDAR_DOMAIN].get_entity(ENTITY)
    await entity.async_update_event(
        "52",
        {
            "dtstart": datetime(2026, 12, 10, 19, tzinfo=dt_util.UTC),
            "dtend": datetime(2026, 12, 10, 20, tzinfo=dt_util.UTC),
            "summary": "Swimming (late)",
            "rrule": "FREQ=WEEKLY;BYDAY=TH",
        },
        recurrence_id="2026-12-10T18:00:00+00:00",
    )
    community, event_id, payload = mock_client.update_event.await_args.args
    assert (community, event_id) == (1, 52)
    assert payload["scope"] == "this"
    assert payload["occurrence"] == "2026-12-10T18:00:00+00:00"
    assert "recurrence" not in payload
    assert payload["title"] == "Swimming (late)"
    assert payload["description"] is None


async def test_my_tasks_calendar(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """My tasks show on the day they are due, with where they are."""
    await setup_integration(hass, config_entry)
    state = hass.states.get("calendar.ada_initiative_example_com_my_tasks")
    assert state.attributes["message"] == "Take the bins out"
    assert state.attributes["location"] == "Home › Chores"
    assert state.attributes["all_day"] is True
