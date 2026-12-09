"""Tests for counter groups' counters as number entities, and the counter actions."""

from __future__ import annotations

import copy
from unittest.mock import AsyncMock

from homeassistant.auth.models import User
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.api import InitiativeForbiddenError, InitiativeNotFoundError
from custom_components.initiative.const import CONF_COUNTER_GROUPS, DOMAIN

from .conftest import COUNTER_KIND, COUNTERS, counter, link, options, setup_integration

LAPS = "number.scores_laps"
RAISED = "number.scores_raised"


@pytest.fixture
def counter_entry(config_entry: MockConfigEntry) -> MockConfigEntry:
    """The entry, syncing the Scores counter group as well."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=options(**{CONF_COUNTER_GROUPS: ["1:30"]}),
    )


async def _call(
    hass: HomeAssistant, service: str, data: dict, context: Context | None = None
) -> None:
    domain = NUMBER_DOMAIN if service == SERVICE_SET_VALUE else DOMAIN
    await hass.services.async_call(domain, service, data, blocking=True, context=context)


async def test_counters(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """Each counter is a number on its group's device, with its bounds and step."""
    await setup_integration(hass, counter_entry)
    laps = hass.states.get(LAPS)
    assert laps.state == "4"
    assert laps.attributes["min"] == 0
    assert laps.attributes["max"] == 10
    assert laps.attributes["step"] == 1
    assert laps.attributes["mode"] == "auto"
    assert laps.attributes["counter_id"] == 31
    raised = hass.states.get(RAISED)
    assert raised.state == "120.5"
    # A counter without bounds offers a wide range.
    assert raised.attributes["min"] == -1_000_000_000
    assert raised.attributes["max"] == 1_000_000_000
    assert raised.attributes["step"] == 0.5
    assert raised.attributes["initial_value"] == 100

    device = dr.async_get(hass).async_get(er.async_get(hass).async_get(LAPS).device_id)
    assert device.name == "Scores"
    assert device.model == "Counter group"
    mock_client.plugin_tool_row.assert_awaited_with(1, "counter_group.k1", 30)


async def test_kinds_found_once(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """Where a community keeps its counters is asked once, not every refresh."""
    await setup_integration(hass, counter_entry)
    await counter_entry.runtime_data.coordinator.async_refresh()
    mock_client.plugin_tool.assert_awaited_once()
    assert mock_client.plugin_tool_rows.await_count == 2


async def test_no_counters_plugin(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """A community that lost the Counters plug-in has no counters, and the rest works."""
    mock_client.tool_counts.return_value = {"projects": {3: 1}}
    await setup_integration(hass, counter_entry)
    assert hass.states.get(LAPS) is None
    assert hass.states.get("todo.home_chores") is not None


async def test_set_value(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """Setting a value writes the count, and shows the answer without reading again."""
    await setup_integration(hass, counter_entry)
    reads = mock_client.plugin_tool_rows.await_count
    mock_client.update_plugin_tool_row.return_value = counter(31, "Laps", 7, min=0, max=10)
    await _call(hass, SERVICE_SET_VALUE, {ATTR_ENTITY_ID: LAPS, ATTR_VALUE: 7})
    mock_client.update_plugin_tool_row.assert_awaited_once_with(1, COUNTER_KIND, 31, {"count": 7})
    assert hass.states.get(LAPS).state == "7"
    assert mock_client.plugin_tool_rows.await_count == reads


async def test_increment_and_decrement(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """The actions step the counter on Initiative: by its step, or by an amount."""
    await setup_integration(hass, counter_entry)
    mock_client.step_plugin_tool_row.return_value = counter(31, "Laps", 5, min=0, max=10)
    await _call(hass, "increment_counter", {ATTR_ENTITY_ID: LAPS})
    mock_client.step_plugin_tool_row.assert_awaited_with(
        1, COUNTER_KIND, 31, "count", by=None, down=False
    )
    assert hass.states.get(LAPS).state == "5"

    await _call(hass, "decrement_counter", {ATTR_ENTITY_ID: LAPS})
    mock_client.step_plugin_tool_row.assert_awaited_with(
        1, COUNTER_KIND, 31, "count", by=None, down=True
    )
    await _call(hass, "decrement_counter", {ATTR_ENTITY_ID: RAISED, "amount": 2.5})
    mock_client.step_plugin_tool_row.assert_awaited_with(
        1, COUNTER_KIND, 32, "count", by=-2.5, down=False
    )


async def test_refused(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """A refusal is reported in the user's terms."""
    await setup_integration(hass, counter_entry)
    mock_client.step_plugin_tool_row.side_effect = InitiativeForbiddenError()
    with pytest.raises(HomeAssistantError) as err:
        await _call(hass, "increment_counter", {ATTR_ENTITY_ID: LAPS})
    assert err.value.translation_key == "forbidden"


async def test_linked_person_steps_as_themselves(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    counter_entry: MockConfigEntry,
    hass_owner_user: User,
) -> None:
    """A linked person's tap is made with their own key."""
    sam = await hass.auth.async_create_user("Sam", group_ids=["system-users"])
    await setup_integration(hass, link(counter_entry, sam.id))
    sam_client.step_plugin_tool_row.return_value = counter(31, "Laps", 5, min=0, max=10)
    await _call(hass, "increment_counter", {ATTR_ENTITY_ID: LAPS}, Context(user_id=sam.id))
    sam_client.step_plugin_tool_row.assert_awaited_once()
    mock_client.step_plugin_tool_row.assert_not_awaited()


async def test_counters_come_and_go(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """A counter added in Initiative appears; one deleted there is removed."""
    await setup_integration(hass, counter_entry)
    rows = [copy.deepcopy(COUNTERS[1]), counter(33, "Cups", 2)]
    mock_client.plugin_tool_rows.side_effect = lambda *args, **kwargs: copy.deepcopy(rows)
    await counter_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert registry.async_get(LAPS) is None
    assert hass.states.get(LAPS) is None
    assert hass.states.get("number.scores_cups").state == "2"
    assert hass.states.get(RAISED).state == "120.5"


async def test_gone_group_keeps_its_counters(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """A group that could not be read leaves its counters unavailable, not deleted,
    and where the community keeps counters is asked again.
    """
    await setup_integration(hass, counter_entry)
    mock_client.plugin_tool_row.side_effect = InitiativeNotFoundError()
    await counter_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(LAPS).state == "unavailable"
    assert er.async_get(hass).async_get(LAPS) is not None
    mock_client.plugin_tool_row.side_effect = None
    await counter_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert mock_client.plugin_tool.await_count == 2
    assert hass.states.get(LAPS).state == "4"


async def test_unsynced_group_removed(
    hass: HomeAssistant, mock_client: AsyncMock, counter_entry: MockConfigEntry
) -> None:
    """A counter group no longer synced loses its numbers and its device."""
    await setup_integration(hass, counter_entry)
    hass.config_entries.async_update_entry(
        counter_entry, options={**counter_entry.options, CONF_COUNTER_GROUPS: []}
    )
    await hass.config_entries.async_reload(counter_entry.entry_id)
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(LAPS) is None
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), counter_entry.entry_id)
    assert "Scores" not in {d.name for d in devices}
