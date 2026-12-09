"""Tests for linking Home Assistant users to Initiative accounts of their own."""

from __future__ import annotations

from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.auth.models import User
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN, TodoServices
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, CONF_API_KEY, STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, issue_registry as ir
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.initiative.api import (
    InitiativeAuthError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
)
from custom_components.initiative.const import (
    CONF_PEOPLE,
    CONF_USER_ID,
    CONF_USERNAME,
    DOMAIN,
)
from custom_components.initiative.coordinator import person_issue_id

from .conftest import SAM_KEY, link, setup_integration

TODO = "todo.home_chores"


@pytest.fixture(autouse=True)
async def utc(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Count days in UTC, on 8 December 2026."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-08T12:00:00+00:00")


@pytest.fixture
async def sam(hass: HomeAssistant, hass_owner_user: User) -> User:
    """Sam, a Home Assistant user who is not its owner."""
    return await hass.auth.async_create_user("Sam", group_ids=["system-users"])


@pytest.fixture
async def linked(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    config_entry: MockConfigEntry,
    sam: User,
) -> MockConfigEntry:
    """The entry, set up with Sam linked."""
    entry = link(config_entry, sam.id)
    await setup_integration(hass, entry)
    return entry


async def _complete(hass: HomeAssistant, item: str, context: Context | None = None) -> None:
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {ATTR_ENTITY_ID: TODO, "item": item, "status": "completed"},
        blocking=True,
        context=context,
    )


async def test_a_linked_person_acts_as_themselves(
    hass: HomeAssistant,
    linked: MockConfigEntry,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    sam: User,
) -> None:
    """Sam ticking a chore off completes it with Sam's key."""
    await _complete(hass, "Take the bins out", Context(user_id=sam.id))
    sam_client.update_task.assert_awaited_once_with(1, 1, {"status_category": "done"})
    mock_client.update_task.assert_not_awaited()


async def test_others_act_as_the_entry(
    hass: HomeAssistant,
    linked: MockConfigEntry,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    hass_admin_user: User,
) -> None:
    """Someone not linked, and an automation, use the entry's own key."""
    await _complete(hass, "Take the bins out", Context(user_id=hass_admin_user.id))
    await _complete(hass, "Fix the gate")
    assert mock_client.update_task.await_count == 2
    sam_client.update_task.assert_not_awaited()


async def test_assign_to_me_assigns_the_person(
    hass: HomeAssistant, linked: MockConfigEntry, sam_client: AsyncMock, sam: User
) -> None:
    """ "Me" is whoever runs the action."""
    await hass.services.async_call(
        DOMAIN,
        "create_task",
        {ATTR_ENTITY_ID: TODO, "title": "Feed the cat", "assign_to_me": True},
        blocking=True,
        context=Context(user_id=sam.id),
    )
    payload = sam_client.create_task.await_args.args[1]
    assert payload["assignee_ids"] == [8]


async def test_moves_act_as_the_entry(
    hass: HomeAssistant,
    linked: MockConfigEntry,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    sam: User,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Reordering does not say who did it, so it never borrows a person's key."""
    await _complete(hass, "Take the bins out", Context(user_id=sam.id))
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"type": "todo/item/move", "entity_id": TODO, "uid": "2"})
    assert (await client.receive_json())["success"]
    mock_client.reorder_tasks.assert_awaited_once()
    sam_client.reorder_tasks.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (InitiativeNotFoundError(), "person_no_access"),
        (InitiativeForbiddenError(), "person_no_access"),
        (InitiativeForbiddenError(code="USER_API_KEY_READ_ONLY"), "person_read_only_key"),
        (InitiativeAuthError(), "person_invalid_auth"),
    ],
)
async def test_a_person_refused(
    hass: HomeAssistant,
    linked: MockConfigEntry,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    sam: User,
    error: Exception,
    key: str,
) -> None:
    """A refusal names the person, and never falls back to the entry's key."""
    sam_client.update_task.side_effect = error
    with pytest.raises(HomeAssistantError) as raised:
        await _complete(hass, "Take the bins out", Context(user_id=sam.id))
    assert raised.value.translation_key == key
    assert raised.value.translation_placeholders["name"] == "Sam"
    mock_client.update_task.assert_not_awaited()


async def test_a_person_has_their_own_counts_and_calendar(
    hass: HomeAssistant, linked: MockConfigEntry
) -> None:
    """Each linked person gets a device with their own counts and tasks calendar."""
    assert hass.states.get("sensor.sam_open_tasks").state == "2"
    assert hass.states.get("sensor.sam_overdue_tasks").state == "1"
    assert hass.states.get("sensor.sam_tasks_due_today").state == "0"
    assert hass.states.get("sensor.sam_unread_notifications").state == "0"
    assert hass.states.get("calendar.sam_tasks").attributes["message"] == "Fix the gate"
    # The entry's own counts are still its own.
    assert hass.states.get("sensor.ada_initiative_example_com_my_open_tasks").state == "4"


async def test_a_person_key_stops_working(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    config_entry: MockConfigEntry,
    sam: User,
) -> None:
    """Sam's counts go unavailable and a repair says so; the entry still loads."""
    sam_client.my_task_count.side_effect = InitiativeAuthError()
    entry = link(config_entry, sam.id)
    await setup_integration(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.sam_open_tasks").state == STATE_UNAVAILABLE
    issue = ir.async_get(hass).async_get_issue(DOMAIN, person_issue_id(entry.entry_id, sam.id))
    assert issue is not None
    assert issue.translation_placeholders["name"] == "Sam"


async def test_a_removed_user_is_unlinked(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    config_entry: MockConfigEntry,
    sam: User,
) -> None:
    """A Home Assistant user that no longer exists loses their link and device."""
    entry = link(config_entry, sam.id)
    await setup_integration(hass, entry)
    assert hass.states.get("sensor.sam_open_tasks") is not None
    await hass.auth.async_remove_user(sam)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.data[CONF_PEOPLE] == {}
    assert hass.states.get("sensor.sam_open_tasks") is None
    names = {d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)}
    assert "Sam" not in names


async def _people_step(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "people"}
    )
    assert result["step_id"] == "people"
    return result


async def test_link_and_unlink(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    config_entry: MockConfigEntry,
    sam: User,
) -> None:
    """The People options link a user with their key, and unlinks with none."""
    await setup_integration(hass, config_entry)
    result = await _people_step(hass, config_entry)
    users = result["data_schema"].schema["person"].config["options"]
    assert {"value": sam.id, "label": "Sam"} in users

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"person": sam.id, CONF_API_KEY: f" {SAM_KEY} "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.data[CONF_PEOPLE] == {
        sam.id: {CONF_API_KEY: SAM_KEY, CONF_USER_ID: 8, CONF_USERNAME: "sam"}
    }
    # The reload sets Sam's entities up.
    assert hass.states.get("sensor.sam_open_tasks").state == "2"

    result = await _people_step(hass, config_entry)
    assert result["description_placeholders"]["linked"] == "- Sam → sam"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"person": sam.id}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert config_entry.data[CONF_PEOPLE] == {}
    assert hass.states.get("sensor.sam_open_tasks") is None


async def test_link_errors(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    config_entry: MockConfigEntry,
    sam: User,
) -> None:
    """Linking needs a key, and one Initiative accepts."""
    await setup_integration(hass, config_entry)
    result = await _people_step(hass, config_entry)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"person": sam.id}
    )
    assert result["errors"] == {CONF_API_KEY: "key_required"}

    sam_client.me.side_effect = InitiativeAuthError()
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"person": sam.id, CONF_API_KEY: SAM_KEY}
    )
    assert result["errors"] == {"base": "invalid_auth"}
    assert CONF_PEOPLE not in config_entry.data
