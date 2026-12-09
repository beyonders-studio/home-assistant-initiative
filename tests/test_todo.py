"""Tests for projects as to-do lists, and the task actions."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN, TodoServices
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.api import InitiativeForbiddenError
from custom_components.initiative.const import DOMAIN

from .conftest import setup_integration, task

ENTITY = "todo.home_chores"


@pytest.fixture(autouse=True)
async def utc(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Count days in UTC, on 8 December 2026."""
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-08T12:00:00+00:00")


async def _items(hass: HomeAssistant) -> list[dict[str, Any]]:
    result = await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.GET_ITEMS,
        {ATTR_ENTITY_ID: ENTITY},
        blocking=True,
        return_response=True,
    )
    return result[ENTITY]["items"]


async def test_items(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Open tasks in board order, completed ones after; midnight is a date."""
    await setup_integration(hass, config_entry)
    assert hass.states.get(ENTITY).state == "2"
    items = await _items(hass)
    assert [(i["summary"], i["status"]) for i in items] == [
        ("Take the bins out", "needs_action"),
        ("Fix the gate", "needs_action"),
        ("Buy milk", "completed"),
    ]
    assert items[0]["due"] == "2026-12-09"
    assert items[1]["due"] == "2026-12-09T17:30:00+00:00"
    attributes = hass.states.get(ENTITY).attributes
    assert attributes["statuses"] == ["Backlog", "To do", "Doing", "Done"]


async def test_read_only_project(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A project the key's owner cannot add to offers no writes."""
    mock_client.projects.return_value = [
        {**mock_client.projects.return_value[0], "can": {"contribute": False, "edit": False}}
    ]
    await setup_integration(hass, config_entry)
    assert hass.states.get(ENTITY).attributes["supported_features"] == 0


async def test_add_item(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A new item is a new task, due at local midnight for a date."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.ADD_ITEM,
        {ATTR_ENTITY_ID: ENTITY, "item": "Water plants", "due_date": "2026-12-12"},
        blocking=True,
    )
    mock_client.create_task.assert_awaited_once_with(
        1,
        {"title": "Water plants", "project_id": 10, "due_date": "2026-12-12T00:00:00+00:00"},
    )


async def test_complete_and_reopen(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Checking an item off moves its task to done; unchecking reopens it."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {ATTR_ENTITY_ID: ENTITY, "item": "1", "status": "completed"},
        blocking=True,
    )
    mock_client.update_task.assert_awaited_with(1, 1, {"status_category": "done"})
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {ATTR_ENTITY_ID: ENTITY, "item": "Buy milk", "status": "needs_action"},
        blocking=True,
    )
    mock_client.update_task.assert_awaited_with(1, 3, {"status_category": "todo"})


async def test_rename_sends_only_the_change(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Fields Home Assistant sends back unchanged are not written."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {ATTR_ENTITY_ID: ENTITY, "item": "Fix the gate", "rename": "Fix the gate latch"},
        blocking=True,
    )
    mock_client.update_task.assert_awaited_once_with(1, 2, {"title": "Fix the gate latch"})


async def test_description_with_more_than_shown(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """An excerpt is not written back over the description it came from."""
    mock_client.tasks.return_value = [
        task(1, "Plan", has_description=True, description_excerpt="Steps: buy wood")
    ]
    mock_client.read_task.return_value = {"description": "Steps: buy wood\n\n![plan](x.png)"}
    await setup_integration(hass, config_entry)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.UPDATE_ITEM,
            {ATTR_ENTITY_ID: ENTITY, "item": "Plan", "description": "Steps: buy nails"},
            blocking=True,
        )
    assert err.value.translation_key == "description_too_rich"
    mock_client.update_task.assert_not_awaited()

    mock_client.read_task.return_value = {"description": "Steps: buy wood"}
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.UPDATE_ITEM,
        {ATTR_ENTITY_ID: ENTITY, "item": "Plan", "description": "Steps: buy nails"},
        blocking=True,
    )
    mock_client.update_task.assert_awaited_once_with(1, 1, {"description": "Steps: buy nails"})


async def test_delete(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Removing items moves their tasks to the trash."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        TODO_DOMAIN,
        TodoServices.REMOVE_ITEM,
        {ATTR_ENTITY_ID: ENTITY, "item": ["1", "Buy milk"]},
        blocking=True,
    )
    assert [c.args for c in mock_client.delete_task.await_args_list] == [(1, 1), (1, 3)]


async def test_read_only_key(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A read-only key's refusal says so."""
    mock_client.create_task.side_effect = InitiativeForbiddenError(code="USER_API_KEY_READ_ONLY")
    await setup_integration(hass, config_entry)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            TODO_DOMAIN,
            TodoServices.ADD_ITEM,
            {ATTR_ENTITY_ID: ENTITY, "item": "Water plants"},
            blocking=True,
        )
    assert err.value.translation_key == "read_only_key"


@pytest.mark.parametrize(
    ("uid", "previous", "expected"),
    [
        # After "Take the bins out" (To do, 1.0): the end of To do.
        ("2", "1", {"id": 2, "task_status_id": 101, "position": 2.0}),
        # To the top: before the first task, in its status.
        ("2", None, {"id": 2, "task_status_id": 101, "position": 0.0}),
    ],
)
async def test_move(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    config_entry: MockConfigEntry,
    uid: str,
    previous: str | None,
    expected: dict[str, Any],
) -> None:
    """Moving an item takes the status of the item it follows."""
    await setup_integration(hass, config_entry)
    entity = hass.data["entity_components"][TODO_DOMAIN].get_entity(ENTITY)
    await entity.async_move_todo_item(uid, previous)
    mock_client.reorder_tasks.assert_awaited_once_with(1, 10, [expected])


async def test_move_between(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Between two tasks of a status, halfway."""
    mock_client.tasks.return_value = [task(1, "A"), task(4, "B"), task(2, "C", status=102)]
    await setup_integration(hass, config_entry)
    entity = hass.data["entity_components"][TODO_DOMAIN].get_entity(ENTITY)
    await entity.async_move_todo_item("2", "1")
    mock_client.reorder_tasks.assert_awaited_once_with(
        1, 10, [{"id": 2, "task_status_id": 101, "position": 2.5}]
    )


async def test_create_task_action(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """``initiative.create_task`` takes priority, a status by name, and me."""
    await setup_integration(hass, config_entry)
    response = await hass.services.async_call(
        DOMAIN,
        "create_task",
        {
            ATTR_ENTITY_ID: ENTITY,
            "title": "Descale the kettle",
            "priority": "high",
            "status": "doing",
            "assign_to_me": True,
            "due_datetime": "2026-12-10 08:00:00",
        },
        blocking=True,
        return_response=True,
    )
    assert response == {ENTITY: {"task_id": 99, "title": "New"}}
    mock_client.create_task.assert_awaited_once_with(
        1,
        {
            "title": "Descale the kettle",
            "project_id": 10,
            "due_date": "2026-12-10T08:00:00+00:00",
            "priority": "high",
            "task_status_id": 102,
            "assignee_ids": [7],
        },
    )


async def test_update_task_action(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """``initiative.update_task`` finds a task by title and moves it."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        DOMAIN,
        "update_task",
        {
            ATTR_ENTITY_ID: ENTITY,
            "item": "take the BINS out",
            "status": "done",
            "assign_to_me": False,
            "clear_due": True,
        },
        blocking=True,
    )
    mock_client.update_task.assert_awaited_once_with(
        1, 1, {"due_date": None, "task_status_id": 103, "remove_assignee_ids": [7]}
    )


async def test_update_task_unknown(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """An unknown task or status is the caller's mistake."""
    await setup_integration(hass, config_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "update_task",
            {ATTR_ENTITY_ID: ENTITY, "item": "Nothing"},
            blocking=True,
        )
    assert err.value.translation_key == "item_not_found"
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            DOMAIN,
            "update_task",
            {ATTR_ENTITY_ID: ENTITY, "item": "1", "status": "Blocked"},
            blocking=True,
        )
    assert err.value.translation_key == "unknown_status"


async def test_add_comment_action(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """``initiative.add_comment`` comments on the task."""
    await setup_integration(hass, config_entry)
    await hass.services.async_call(
        DOMAIN,
        "add_comment",
        {ATTR_ENTITY_ID: ENTITY, "item": "Fix the gate", "comment": "Hinge ordered."},
        blocking=True,
    )
    mock_client.create_comment.assert_awaited_once_with(1, 2, "Hinge ordered.")
