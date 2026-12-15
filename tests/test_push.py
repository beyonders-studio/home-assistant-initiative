"""Tests for push updates through Initiative's webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from unittest.mock import AsyncMock

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.core_config import async_process_ha_core_config
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.initiative.api import InitiativeForbiddenError
from custom_components.initiative.const import (
    CONF_COUNTER_GROUPS,
    CONF_PUSH,
    CONF_SUBSCRIPTIONS,
    CONF_WEBHOOK_ID,
    DOMAIN,
    EVENT_INITIATIVE,
    WEBHOOK_EVENT_TYPES,
)
from custom_components.initiative.push import signature_valid

from .conftest import options, post, setup_integration, task

SECRET = "s" * 64


def _sign(body: bytes, secret: str = SECRET, timestamp: int | None = None) -> dict[str, str]:
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    mac = hmac.new(secret.encode(), digestmod=hashlib.sha256)
    mac.update(stamp.encode() + b"." + body)
    return {
        "X-Initiative-Timestamp": stamp,
        "X-Initiative-Signature": "sha256=" + mac.hexdigest(),
        "Content-Type": "application/json",
    }


def _envelope(*changes: dict[str, Any], event_id: str = "e1") -> bytes:
    return json.dumps(
        {
            "event_id": event_id,
            "subscription_id": 5,
            "community_ref": "c",
            "actor_ref": "a",
            "occurred_at": "2026-12-08T12:00:00+00:00",
            "changes": list(changes),
        }
    ).encode()


@pytest.fixture
async def push_entry(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> MockConfigEntry:
    """An entry with push updates on, reachable at an external https address."""
    await async_setup_component(hass, "webhook", {})
    await async_process_ha_core_config(hass, {"external_url": "https://ha.example.net"})
    mock_client.create_webhook_subscription.return_value = {"id": 5, "hmac_secret": SECRET}
    return _with_push(config_entry)


def _with_push(entry: MockConfigEntry) -> MockConfigEntry:
    return MockConfigEntry(
        domain=entry.domain,
        title=entry.title,
        unique_id=entry.unique_id,
        data=dict(entry.data),
        options=options(**{CONF_PUSH: True}),
    )


def test_signature() -> None:
    """A signature counts when it signs the body, recently, with the secret."""
    body = b'{"a":1}'
    headers = _sign(body)
    stamp, signature = headers["X-Initiative-Timestamp"], headers["X-Initiative-Signature"]
    assert signature_valid(SECRET, stamp, signature, body)
    assert not signature_valid("x" * 64, stamp, signature, body)
    assert not signature_valid(SECRET, stamp, signature, b'{"a":2}')
    old = _sign(body, timestamp=int(time.time()) - 600)
    assert not signature_valid(
        SECRET, old["X-Initiative-Timestamp"], old["X-Initiative-Signature"], body
    )


async def test_subscribes_community_wide(
    hass: HomeAssistant, mock_client: AsyncMock, push_entry: MockConfigEntry
) -> None:
    """Push subscribes the community, to the webhook's external address."""
    await setup_integration(hass, push_entry)
    community, url, event_types, initiative = (
        mock_client.create_webhook_subscription.await_args.args
    )
    webhook_id = push_entry.data[CONF_WEBHOOK_ID]
    assert community == 1
    assert url == f"https://ha.example.net/api/webhook/{webhook_id}"
    assert event_types == list(WEBHOOK_EVENT_TYPES)
    assert initiative is None
    assert push_entry.data[CONF_SUBSCRIPTIONS] == [
        {
            "community_id": 1,
            "initiative_id": None,
            "id": 5,
            "secret": SECRET,
            "target_url": url,
            "event_types": list(WEBHOOK_EVENT_TYPES),
        }
    ]
    assert push_entry.runtime_data.push.status == "active"
    assert hass.states.get("event.home_activity") is not None


async def test_falls_back_to_initiatives(
    hass: HomeAssistant, mock_client: AsyncMock, push_entry: MockConfigEntry
) -> None:
    """Without the Webhooks job, each synced initiative is subscribed instead."""
    mock_client.create_webhook_subscription.side_effect = [
        InitiativeForbiddenError(),
        {"id": 6, "hmac_secret": SECRET},
    ]
    await setup_integration(hass, push_entry)
    calls = mock_client.create_webhook_subscription.await_args_list
    assert [c.args[3] for c in calls] == [None, 3]
    assert [s["initiative_id"] for s in push_entry.data[CONF_SUBSCRIPTIONS]] == [3]


async def test_keeps_live_subscription(
    hass: HomeAssistant, mock_client: AsyncMock, push_entry: MockConfigEntry
) -> None:
    """A subscription still live at the same address is kept across restarts."""
    await setup_integration(hass, push_entry)
    assert await hass.config_entries.async_unload(push_entry.entry_id)
    mock_client.webhook_subscriptions.return_value = [{"id": 5}]
    mock_client.create_webhook_subscription.reset_mock()
    assert await hass.config_entries.async_setup(push_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.create_webhook_subscription.assert_not_awaited()
    mock_client.delete_webhook_subscription.assert_not_awaited()


async def test_no_public_address(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Without a public https address push says why, and polling goes on."""
    await async_setup_component(hass, "webhook", {})
    config_entry = _with_push(config_entry)
    await setup_integration(hass, config_entry)
    mock_client.create_webhook_subscription.assert_not_awaited()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"push_unavailable_{config_entry.entry_id}")
    assert issue is not None


async def test_turning_push_off_ends_subscriptions(
    hass: HomeAssistant, mock_client: AsyncMock, push_entry: MockConfigEntry
) -> None:
    """Push turned off ends the subscriptions on Initiative."""
    await setup_integration(hass, push_entry)
    hass.config_entries.async_update_entry(push_entry, options=options(**{CONF_PUSH: False}))
    await hass.config_entries.async_reload(push_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.delete_webhook_subscription.assert_awaited_once_with(1, 5)
    assert push_entry.data[CONF_SUBSCRIPTIONS] == []


async def test_removing_entry_ends_subscriptions(
    hass: HomeAssistant, mock_client: AsyncMock, push_entry: MockConfigEntry
) -> None:
    """Removing the entry ends its subscriptions."""
    await setup_integration(hass, push_entry)
    await hass.config_entries.async_remove(push_entry.entry_id)
    await hass.async_block_till_done()
    mock_client.delete_webhook_subscription.assert_awaited_once_with(1, 5)


async def test_delivery(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    mock_client: AsyncMock,
    push_entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A signed delivery refreshes, fires on the bus and on the activity entity."""
    await setup_integration(hass, push_entry)
    bus_events = async_capture_events(hass, EVENT_INITIATIVE)
    mock_client.read_task.return_value = task(
        1, "Take the bins out", status=103, assignees=[{"id": 7}]
    )
    refreshes = mock_client.tasks.await_count
    client = await hass_client_no_auth()
    body = _envelope(
        {
            "event_type": "tasks.updated",
            "initiative_id": 3,
            "resource": {"type": "tasks", "id": 1},
            "parents": [{"type": "projects", "id": 10}],
            "action": "updated",
            "changed": ["task_status_id", "assignees"],
        }
    )
    url = f"/api/webhook/{push_entry.data[CONF_WEBHOOK_ID]}"
    response = await client.post(url, data=body, headers=_sign(body))
    assert response.status == 200
    await hass.async_block_till_done()
    freezer.tick(15)
    await hass.async_block_till_done()

    assert len(bus_events) == 1
    assert bus_events[0].data["event_type"] == "tasks.updated"
    assert bus_events[0].data["resource_id"] == 1
    assert mock_client.tasks.await_count > refreshes

    state = hass.states.get("event.home_activity")
    # The last of what happened: completed, then assigned to me.
    assert state.attributes["event_type"] == "task_assigned_to_me"
    assert state.attributes["title"] == "Take the bins out"
    assert state.attributes["project_id"] == 10

    # The same delivery again is ignored.
    response = await client.post(url, data=body, headers=_sign(body))
    assert response.status == 200
    await hass.async_block_till_done()
    assert len(bus_events) == 1


async def test_delivery_refused(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    mock_client: AsyncMock,
    push_entry: MockConfigEntry,
) -> None:
    """A delivery signed with another secret is refused."""
    await setup_integration(hass, push_entry)
    bus_events = async_capture_events(hass, EVENT_INITIATIVE)
    client = await hass_client_no_auth()
    body = _envelope({"event_type": "tasks.created", "resource": {"type": "tasks", "id": 1}})
    response = await client.post(
        f"/api/webhook/{push_entry.data[CONF_WEBHOOK_ID]}",
        data=body,
        headers=_sign(body, secret="x" * 64),
    )
    assert response.status == 401
    await hass.async_block_till_done()
    assert not bus_events


async def test_subscribes_to_counters(
    hass: HomeAssistant, mock_client: AsyncMock, push_entry: MockConfigEntry
) -> None:
    """A community with a synced counter group is subscribed to its counters
    too, and a subscription made without them is made again.
    """
    await setup_integration(hass, push_entry)
    assert await hass.config_entries.async_unload(push_entry.entry_id)
    mock_client.webhook_subscriptions.return_value = [{"id": 5}]
    mock_client.create_webhook_subscription.reset_mock()
    hass.config_entries.async_update_entry(
        push_entry, options={**push_entry.options, CONF_COUNTER_GROUPS: ["1:30"]}
    )
    assert await hass.config_entries.async_setup(push_entry.entry_id)
    await hass.async_block_till_done()

    mock_client.delete_webhook_subscription.assert_awaited_once_with(1, 5)
    event_types = mock_client.create_webhook_subscription.await_args.args[2]
    assert event_types == [
        *WEBHOOK_EVENT_TYPES,
        "counter_group.k1.updated",
        "counter_group.k1.deleted",
        "counter.k1.created",
        "counter.k1.updated",
        "counter.k1.deleted",
    ]
    assert push_entry.data[CONF_SUBSCRIPTIONS][0]["event_types"] == event_types


async def test_post_published(
    hass: HomeAssistant,
    hass_client_no_auth: ClientSessionGenerator,
    mock_client: AsyncMock,
    push_entry: MockConfigEntry,
) -> None:
    """A post going up is activity, made now or reaching its scheduled time;
    a draft for later, or another change to a post, is not, and nothing is
    read again for them.
    """
    await setup_integration(hass, push_entry)
    client = await hass_client_no_auth()
    url = f"/api/webhook/{push_entry.data[CONF_WEBHOOK_ID]}"
    refreshes = mock_client.tasks.await_count

    async def deliver(event_id: str, action: str, changed: list[str]) -> None:
        body = _envelope(
            {
                "event_type": f"posts.{action}",
                "initiative_id": 3,
                "resource": {"type": "posts", "id": 60},
                "action": action,
                "changed": changed,
            },
            event_id=event_id,
        )
        response = await client.post(url, data=body, headers=_sign(body))
        assert response.status == 200
        await hass.async_block_till_done()

    # Made for later: a draft, nothing to say yet.
    mock_client.read_post.return_value = post(60, "Bin day", is_published=False, published_at=None)
    await deliver("p1", "created", [])
    assert hass.states.get("event.home_activity").attributes.get("event_type") is None

    # A reaction or an edit: not read at all.
    await deliver("p2", "updated", ["reactions"])
    assert mock_client.read_post.await_count == 1

    # Its time comes.
    mock_client.read_post.return_value = post(60, "Bin day", excerpt="Both of them", poll={})
    await deliver("p3", "updated", ["published_at"])
    state = hass.states.get("event.home_activity")
    assert state.attributes["event_type"] == "post_published"
    assert state.attributes["post_id"] == 60
    assert state.attributes["title"] == "Bin day"
    assert state.attributes["author"] == "Ada"
    assert state.attributes["excerpt"] == "Both of them"
    assert state.attributes["has_poll"] is True
    assert mock_client.tasks.await_count == refreshes
