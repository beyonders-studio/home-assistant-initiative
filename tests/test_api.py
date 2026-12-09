"""Tests for the API client."""

from __future__ import annotations

import json

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.initiative.api import (
    InitiativeAuthError,
    InitiativeClient,
    InitiativeConnectionError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
    InitiativeRateLimitError,
    normalize_url,
)

BASE = "https://initiative.example.com/api/v1"


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("initiative.example.com", "https://initiative.example.com"),
        ("https://initiative.example.com/", "https://initiative.example.com"),
        ("https://initiative.example.com/api/v1/", "https://initiative.example.com"),
        ("http://localhost:8000", "http://localhost:8000"),
    ],
)
def test_normalize_url(given: str, expected: str) -> None:
    """Addresses are reduced to the server's base."""
    assert normalize_url(given) == expected


async def test_key_and_conditions(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """The key goes as a bearer token, conditions as JSON."""
    aioclient_mock.get(f"{BASE}/me/tasks", json={"total_count": 4, "items": []})
    client = InitiativeClient(async_get_clientsession(hass), "initiative.example.com", "ppk_x")
    count = await client.my_task_count([{"field": "due_date", "op": "lt", "value": "x"}])
    assert count == 4
    _, url, _, headers = aioclient_mock.mock_calls[0]
    assert headers["Authorization"] == "Bearer ppk_x"
    assert json.loads(url.query["conditions"]) == [{"field": "due_date", "op": "lt", "value": "x"}]
    assert url.query["page_size"] == "1"


async def test_pages(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A list is read page by page until there is no next."""
    aioclient_mock.get(
        f"{BASE}/c/1/calendars/",
        params={"archived": "false", "page": "1", "page_size": "100"},
        json={"items": [{"id": 1}], "has_next": True},
    )
    aioclient_mock.get(
        f"{BASE}/c/1/calendars/",
        params={"archived": "false", "page": "2", "page_size": "100"},
        json={"items": [{"id": 2}], "has_next": False},
    )
    client = InitiativeClient(async_get_clientsession(hass), "https://initiative.example.com", "k")
    assert [c["id"] for c in await client.calendars(1)] == [1, 2]


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (401, {"detail": "COULD_NOT_VALIDATE_CREDENTIALS"}, InitiativeAuthError),
        (403, {"detail": "USER_API_KEY_READ_ONLY"}, InitiativeForbiddenError),
        (404, {"detail": "NOT_FOUND"}, InitiativeNotFoundError),
        (429, {"error": "Rate limit exceeded"}, InitiativeRateLimitError),
        (502, None, InitiativeConnectionError),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    status: int,
    body: dict | None,
    error: type[Exception],
) -> None:
    """Each refusal is its own error, carrying the server's code."""
    aioclient_mock.get(f"{BASE}/me", status=status, json=body)
    client = InitiativeClient(async_get_clientsession(hass), "https://initiative.example.com", "k")
    with pytest.raises(error) as raised:
        await client.me()
    if body and "detail" in body:
        assert raised.value.code == body["detail"]


async def test_read_only_code(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A read-only key's refusal is told apart."""
    aioclient_mock.post(f"{BASE}/c/1/tasks/", status=403, json={"detail": "USER_API_KEY_READ_ONLY"})
    client = InitiativeClient(async_get_clientsession(hass), "https://initiative.example.com", "k")
    with pytest.raises(InitiativeForbiddenError) as raised:
        await client.create_task(1, {"title": "x", "project_id": 1})
    assert raised.value.read_only


async def test_not_initiative(hass: HomeAssistant, aioclient_mock: AiohttpClientMocker) -> None:
    """A server answering something else is not Initiative."""
    aioclient_mock.get(f"{BASE}/version", text="<html>hello</html>")
    client = InitiativeClient(async_get_clientsession(hass), "https://initiative.example.com", "k")
    with pytest.raises(InitiativeConnectionError):
        await client.version()
