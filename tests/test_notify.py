"""Tests for boards as notify entities, and the create_post action."""

from __future__ import annotations

from unittest.mock import AsyncMock

from homeassistant.auth.models import User
from homeassistant.components.notify import (
    ATTR_MESSAGE,
    ATTR_TITLE,
    DOMAIN as NOTIFY_DOMAIN,
    SERVICE_SEND_MESSAGE,
)
from homeassistant.const import ATTR_ENTITY_ID, STATE_UNAVAILABLE
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.api import InitiativeForbiddenError
from custom_components.initiative.const import CONF_POST_BOARDS, DOMAIN
from custom_components.initiative.convert import lexical_text, post_parts

from .conftest import link, options, post, setup_integration

BOARD = "notify.home_house_board"


@pytest.fixture
def board_entry(config_entry: MockConfigEntry) -> MockConfigEntry:
    """The entry, syncing House's board as well."""
    return MockConfigEntry(
        domain=DOMAIN,
        title=config_entry.title,
        unique_id=config_entry.unique_id,
        data=dict(config_entry.data),
        options=options(**{CONF_POST_BOARDS: ["1:3"]}),
    )


def _paragraphs(body: dict) -> list[str]:
    """A Lexical body's paragraphs as text."""
    return [
        "".join(child["text"] for child in paragraph["children"])
        for paragraph in body["root"]["children"]
    ]


async def _send(hass: HomeAssistant, data: dict, context: Context | None = None) -> None:
    await hass.services.async_call(
        NOTIFY_DOMAIN,
        SERVICE_SEND_MESSAGE,
        {ATTR_ENTITY_ID: BOARD, **data},
        blocking=True,
        context=context,
    )


def test_post_parts() -> None:
    """Without a title the first line heads the post, and nothing is lost."""
    assert post_parts("Bins tonight\nBoth of them", None) == ("Bins tonight", "Both of them")
    assert post_parts("Bins tonight", " Heads up ") == ("Heads up", "Bins tonight")
    assert post_parts("Bins tonight", None) == ("Bins tonight", "")
    long = "x" * 300
    title, body = post_parts(long, None)
    assert len(title) == 255
    assert title.endswith("…")
    assert body == long
    assert lexical_text("  ") == {}
    assert _paragraphs(lexical_text("One\n\nTwo")) == ["One", "", "Two"]


async def test_board(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """A synced board is a notify entity on its community's device."""
    await setup_integration(hass, board_entry)
    state = hass.states.get(BOARD)
    assert state is not None
    assert state.attributes["initiative_id"] == 3
    assert state.attributes["can_post"] is True
    # One request for the community's boards.
    mock_client.initiatives.assert_awaited_with(1)


async def test_send_message_posts(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """A message sent to the board is posted there."""
    await setup_integration(hass, board_entry)
    await _send(hass, {ATTR_MESSAGE: "Both of them\nRecycling too", ATTR_TITLE: "Bins tonight"})
    community, payload = mock_client.create_post.await_args.args
    assert community == 1
    assert payload["initiative_id"] == 3
    assert payload["name"] == "Bins tonight"
    assert _paragraphs(payload["body"]) == ["Both of them", "Recycling too"]
    assert "poll" not in payload
    assert "scheduled_for" not in payload


async def test_send_message_without_title(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """Without a title, a one-line message is the headline alone."""
    await setup_integration(hass, board_entry)
    await _send(hass, {ATTR_MESSAGE: "The washer is done"})
    payload = mock_client.create_post.await_args.args[1]
    assert payload["name"] == "The washer is done"
    assert payload["body"] == {}


async def test_send_message_refused(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """A refusal is reported in words."""
    await setup_integration(hass, board_entry)
    mock_client.create_post.side_effect = InitiativeForbiddenError()
    with pytest.raises(HomeAssistantError) as err:
        await _send(hass, {ATTR_MESSAGE: "Hello"})
    assert err.value.translation_key == "forbidden"


async def test_a_linked_person_posts_as_themselves(
    hass: HomeAssistant,
    mock_client: AsyncMock,
    sam_client: AsyncMock,
    board_entry: MockConfigEntry,
    hass_owner_user: User,
) -> None:
    """A linked person's message is posted with their own key."""
    sam = await hass.auth.async_create_user("Sam", group_ids=["system-users"])
    await setup_integration(hass, link(board_entry, sam.id))
    await _send(hass, {ATTR_MESSAGE: "Back at six"}, Context(user_id=sam.id))
    sam_client.create_post.assert_awaited_once()
    mock_client.create_post.assert_not_awaited()


async def test_create_post_with_poll(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """The action asks a question and can wait to go up."""
    await setup_integration(hass, board_entry)
    mock_client.create_post.return_value = post(62, "Dinner", is_published=False, published_at=None)
    response = await hass.services.async_call(
        DOMAIN,
        "create_post",
        {
            ATTR_ENTITY_ID: BOARD,
            "title": "Dinner",
            "message": "Vote by five",
            "poll_options": ["Pizza", " Curry ", ""],
            "poll_question": "What's for dinner?",
            "poll_closes": "2026-12-08T17:00:00+00:00",
            "publish_at": "2026-12-08T13:00:00+00:00",
        },
        blocking=True,
        return_response=True,
    )
    assert response == {BOARD: {"post_id": 62, "published": False}}
    payload = mock_client.create_post.await_args.args[1]
    assert payload["poll"] == {
        "options": [{"text": "Pizza"}, {"text": "Curry"}],
        "allows_multiple": False,
        "question": "What's for dinner?",
        "closes_at": "2026-12-08T17:00:00+00:00",
    }
    assert payload["scheduled_for"] == "2026-12-08T13:00:00+00:00"


async def test_create_post_poll_needs_two_choices(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """A poll of one choice is refused before Initiative is asked."""
    await setup_integration(hass, board_entry)
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            DOMAIN,
            "create_post",
            {ATTR_ENTITY_ID: BOARD, "message": "Dinner?", "poll_options": ["Pizza"]},
            blocking=True,
        )
    assert err.value.translation_key == "poll_too_few_options"
    mock_client.create_post.assert_not_awaited()


async def test_board_gone(
    hass: HomeAssistant, mock_client: AsyncMock, board_entry: MockConfigEntry
) -> None:
    """A board no longer read is unavailable; one no longer synced is removed."""
    await setup_integration(hass, board_entry)
    mock_client.initiatives.return_value = []
    await board_entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(BOARD).state == STATE_UNAVAILABLE

    hass.config_entries.async_update_entry(board_entry, options=options())
    await hass.config_entries.async_reload(board_entry.entry_id)
    await hass.async_block_till_done()
    assert er.async_get(hass).async_get(BOARD) is None
