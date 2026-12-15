"""Push updates: Initiative's webhooks delivered to Home Assistant.

Initiative only delivers to a public ``https`` address, so push needs Home
Assistant Cloud (a cloudhook) or an external ``https`` URL. Without either the
integration keeps polling and raises a repair issue saying why.

A subscription covering a whole community needs the community's Webhooks admin
job; without it the integration subscribes once per initiative the synced
projects, calendars, counter groups and boards belong to, which any member of
that initiative may do.

A community whose counter groups are synced is also subscribed to the Counters
plug-in's changes, named by its kinds there; a subscription is made again when
the changes it should name differ from those it was made with.
"""

from __future__ import annotations

from collections import deque
import contextlib
from dataclasses import dataclass
import hashlib
import hmac
import json
import time
from typing import TYPE_CHECKING, Any

from aiohttp import web
from homeassistant.components import webhook
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import (
    InitiativeClient,
    InitiativeError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
)
from .const import (
    ACTIVITY_COMMENT_CREATED,
    ACTIVITY_EVENT_CREATED,
    ACTIVITY_EVENT_DELETED,
    ACTIVITY_EVENT_UPDATED,
    ACTIVITY_POST_PUBLISHED,
    ACTIVITY_TASK_ASSIGNED,
    ACTIVITY_TASK_COMPLETED,
    ACTIVITY_TASK_CREATED,
    ACTIVITY_TASK_DELETED,
    ACTIVITY_TASK_UPDATED,
    CONF_PUSH,
    CONF_SUBSCRIPTIONS,
    CONF_WEBHOOK_ID,
    DOMAIN,
    DONE_CATEGORY,
    EVENT_INITIATIVE,
    LOGGER,
    SIGNAL_ACTIVITY,
    WEBHOOK_EVENT_TYPES,
)
from .convert import post_attributes

if TYPE_CHECKING:
    from . import InitiativeConfigEntry
    from .coordinator import InitiativeCoordinator

#: Deliveries older than this are refused, as Initiative's docs ask.
MAX_SIGNATURE_AGE = 300
#: Tasks and posts read per delivery, to tell what a change was.
MAX_TASK_READS = 20
#: The resource a post's changes name.
POST_RESOURCE = "posts"

STATUS_DISABLED = "disabled"
STATUS_ACTIVE = "active"
STATUS_UNAVAILABLE = "unavailable"


@dataclass(slots=True)
class Activity:
    """One thing that happened, as the event entity reports it."""

    community_id: int
    type: str
    attributes: dict[str, Any]


def signature_valid(secret: str, timestamp: str | None, signature: str | None, body: bytes) -> bool:
    """Whether ``signature`` signs ``timestamp.body`` with ``secret`` and is recent."""
    if not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > MAX_SIGNATURE_AGE:
            return False
    except ValueError:
        return False
    mac = hmac.new(secret.encode("utf-8"), digestmod=hashlib.sha256)
    mac.update(timestamp.encode("utf-8") + b"." + body)
    return hmac.compare_digest("sha256=" + mac.hexdigest(), signature)


class PushManager:
    """Keeps the account's webhook and its Initiative subscriptions."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: InitiativeConfigEntry,
        client: InitiativeClient,
        coordinator: InitiativeCoordinator,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.coordinator = coordinator
        self.status = STATUS_DISABLED
        self._registered = False
        self._seen: deque[str] = deque(maxlen=500)

    @property
    def webhook_id(self) -> str | None:
        """The webhook id, once push has been turned on."""
        return self.entry.data.get(CONF_WEBHOOK_ID)

    @property
    def subscriptions(self) -> list[dict[str, Any]]:
        """The subscriptions made on Initiative, with their secrets."""
        return list(self.entry.data.get(CONF_SUBSCRIPTIONS, []))

    @property
    def _issue_id(self) -> str:
        return f"push_unavailable_{self.entry.entry_id}"

    def _save(self, **data: Any) -> None:
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, **data})

    # -------------------------------------------------------------- lifecycle

    async def async_start(self) -> None:
        """Turn push on or off to match the entry's options."""
        if not self.entry.options.get(CONF_PUSH):
            ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
            await self._async_drop_subscriptions(self.subscriptions)
            self._save(**{CONF_SUBSCRIPTIONS: []})
            self.status = STATUS_DISABLED
            return

        webhook_id = self.webhook_id
        if webhook_id is None:
            webhook_id = webhook.async_generate_id()
            self._save(**{CONF_WEBHOOK_ID: webhook_id})
        webhook.async_register(
            self.hass,
            DOMAIN,
            self.entry.title,
            webhook_id,
            self._async_handle,
            allowed_methods=["POST"],
        )
        self._registered = True

        target_url = await self._async_target_url(webhook_id)
        if target_url is None:
            self.status = STATUS_UNAVAILABLE
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="push_unavailable",
                translation_placeholders={"title": self.entry.title},
            )
            return
        ir.async_delete_issue(self.hass, DOMAIN, self._issue_id)
        try:
            await self._async_sync_subscriptions(target_url)
        except InitiativeError as err:
            LOGGER.warning("Could not subscribe to Initiative's webhooks: %s", err)
            self.status = STATUS_UNAVAILABLE
            return
        self.status = STATUS_ACTIVE if self.subscriptions else STATUS_UNAVAILABLE

    @callback
    def async_stop(self) -> None:
        """Stop answering the webhook; the subscriptions are kept for next time."""
        if self._registered and self.webhook_id:
            webhook.async_unregister(self.hass, self.webhook_id)
            self._registered = False

    async def async_remove(self) -> None:
        """End every subscription and the cloudhook: the entry is going away."""
        await self._async_drop_subscriptions(self.subscriptions)
        if self.webhook_id and "cloud" in self.hass.config.components:
            from homeassistant.components import cloud

            with contextlib.suppress(cloud.CloudNotAvailable, ValueError):
                await cloud.async_delete_cloudhook(self.hass, self.webhook_id)

    async def _async_target_url(self, webhook_id: str) -> str | None:
        if "cloud" in self.hass.config.components:
            from homeassistant.components import cloud

            if cloud.async_active_subscription(self.hass):
                try:
                    return await cloud.async_get_or_create_cloudhook(self.hass, webhook_id)
                except cloud.CloudNotAvailable:
                    LOGGER.debug("Home Assistant Cloud is not connected; trying the external URL")
        try:
            base = get_url(
                self.hass,
                allow_internal=False,
                allow_cloud=False,
                allow_ip=False,
                require_ssl=True,
            )
        except NoURLAvailableError:
            return None
        return f"{base}{webhook.async_generate_path(webhook_id)}"

    # ---------------------------------------------------------- subscriptions

    async def _async_drop_subscriptions(self, subscriptions: list[dict[str, Any]]) -> None:
        for subscription in subscriptions:
            try:
                await self.client.delete_webhook_subscription(
                    subscription["community_id"], subscription["id"]
                )
            except InitiativeNotFoundError:
                pass
            except InitiativeError as err:
                LOGGER.warning("Could not end webhook subscription %s: %s", subscription["id"], err)

    def _wanted_initiatives(self, community_id: int) -> set[int]:
        data = self.coordinator.data
        found: set[int] = set()
        synced = (
            *data.projects.values(),
            *data.calendars.values(),
            *data.counter_groups.values(),
            *data.boards.values(),
        )
        for item in synced:
            if item.community_id == community_id and item.initiative_id is not None:
                found.add(item.initiative_id)
        return found

    def _event_types(self, community_id: int) -> list[str]:
        """The changes to subscribe to in a community: the built-in ones, and
        its counters' when a counter group of it is synced.
        """
        types = list(WEBHOOK_EVENT_TYPES)
        for group in self.coordinator.data.counter_groups.values():
            if group.community_id == community_id:
                kinds = group.kinds
                types.extend(
                    [
                        f"{kinds.group}.updated",
                        f"{kinds.group}.deleted",
                        f"{kinds.item}.created",
                        f"{kinds.item}.updated",
                        f"{kinds.item}.deleted",
                    ]
                )
                break
        return types

    async def _async_sync_subscriptions(self, target_url: str) -> None:
        wanted_communities = set(self.coordinator.data.communities)
        kept: list[dict[str, Any]] = []
        stale: list[dict[str, Any]] = []
        live_ids: dict[int, set[int]] = {}

        for community_id in wanted_communities:
            try:
                live_ids[community_id] = {
                    int(s["id"]) for s in await self.client.webhook_subscriptions(community_id)
                }
            except InitiativeForbiddenError, InitiativeNotFoundError:
                live_ids[community_id] = set()

        for subscription in self.subscriptions:
            community_id = subscription["community_id"]
            if (
                community_id in wanted_communities
                and subscription["target_url"] == target_url
                and subscription["id"] in live_ids.get(community_id, set())
                and sorted(subscription.get("event_types", WEBHOOK_EVENT_TYPES))
                == sorted(self._event_types(community_id))
                and (
                    subscription["initiative_id"] is None
                    or subscription["initiative_id"] in self._wanted_initiatives(community_id)
                )
            ):
                kept.append(subscription)
            else:
                stale.append(subscription)
        await self._async_drop_subscriptions(stale)

        for community_id in wanted_communities:
            have = [s for s in kept if s["community_id"] == community_id]
            if any(s["initiative_id"] is None for s in have):
                continue
            if not have:
                created = await self._async_subscribe(community_id, target_url, None)
                if created is not None:
                    kept.append(created)
                    continue
            covered = {s["initiative_id"] for s in have}
            for initiative_id in sorted(self._wanted_initiatives(community_id) - covered):
                created = await self._async_subscribe(community_id, target_url, initiative_id)
                if created is not None:
                    kept.append(created)

        self._save(**{CONF_SUBSCRIPTIONS: kept})

    async def _async_subscribe(
        self, community_id: int, target_url: str, initiative_id: int | None
    ) -> dict[str, Any] | None:
        event_types = self._event_types(community_id)
        try:
            created = await self.client.create_webhook_subscription(
                community_id, target_url, event_types, initiative_id
            )
        except InitiativeForbiddenError:
            LOGGER.debug(
                "No webhook subscription allowed for community %s, initiative %s",
                community_id,
                initiative_id,
            )
            return None
        return {
            "community_id": community_id,
            "initiative_id": initiative_id,
            "id": int(created["id"]),
            "secret": created["hmac_secret"],
            "target_url": target_url,
            "event_types": event_types,
        }

    # --------------------------------------------------------------- delivery

    async def _async_handle(
        self, hass: HomeAssistant, webhook_id: str, request: web.Request
    ) -> web.Response:
        body = await request.read()
        try:
            envelope = json.loads(body)
            subscription_id = int(envelope["subscription_id"])
        except ValueError, KeyError, TypeError:
            return web.Response(status=400)
        subscription = next((s for s in self.subscriptions if s["id"] == subscription_id), None)
        if subscription is None or not signature_valid(
            subscription["secret"],
            request.headers.get("X-Initiative-Timestamp"),
            request.headers.get("X-Initiative-Signature"),
            body,
        ):
            return web.Response(status=401)
        event_id = str(envelope.get("event_id") or request.headers.get("X-Initiative-Event-ID"))
        if event_id in self._seen:
            return web.Response(status=200)
        self._seen.append(event_id)
        self.entry.async_create_background_task(
            hass,
            self._async_process(subscription["community_id"], envelope),
            f"{DOMAIN} webhook {event_id}",
        )
        return web.Response(status=200)

    async def _async_process(self, community_id: int, envelope: dict[str, Any]) -> None:
        changes = envelope.get("changes") or []
        activities: list[Activity] = []
        budget = [MAX_TASK_READS]
        for change in changes:
            resource = change.get("resource") or {}
            self.hass.bus.async_fire(
                EVENT_INITIATIVE,
                {
                    "config_entry_id": self.entry.entry_id,
                    "community_id": community_id,
                    "event_type": change.get("event_type"),
                    "action": change.get("action"),
                    "resource_type": resource.get("type"),
                    "resource_id": resource.get("id"),
                    "initiative_id": change.get("initiative_id"),
                    "parents": change.get("parents") or [],
                    "changed": change.get("changed") or [],
                    "occurred_at": envelope.get("occurred_at"),
                },
            )
            try:
                activities.extend(await self._async_activities(community_id, change, budget))
            except InitiativeError as err:
                LOGGER.debug("Could not read what change %s was about: %s", change, err)

        # Read before refreshing: an assignment is told by what the task was.
        # Nothing read holds a post, so a delivery only about posts reads nothing.
        if not changes or any(
            (change.get("resource") or {}).get("type") != POST_RESOURCE for change in changes
        ):
            await self.coordinator.async_request_refresh()
        signal = SIGNAL_ACTIVITY.format(self.entry.entry_id)
        for activity in activities:
            async_dispatcher_send(
                self.hass, signal, activity.community_id, activity.type, activity.attributes
            )

    def _known_task(self, task_id: int) -> dict[str, Any] | None:
        for project in self.coordinator.data.projects.values():
            for task in project.tasks:
                if task["id"] == task_id:
                    return task
        return None

    async def _async_activities(
        self, community_id: int, change: dict[str, Any], budget: list[int]
    ) -> list[Activity]:
        resource = change.get("resource") or {}
        kind = resource.get("type")
        action = change.get("action")
        resource_id = resource.get("id")
        parents = {p.get("type"): p.get("id") for p in change.get("parents") or []}
        changed = set(change.get("changed") or [])

        if kind == "calendar_events":
            activity = {
                "created": ACTIVITY_EVENT_CREATED,
                "updated": ACTIVITY_EVENT_UPDATED,
                "deleted": ACTIVITY_EVENT_DELETED,
            }.get(action)
            if activity is None:
                return []
            return [
                Activity(
                    community_id,
                    activity,
                    {"event_id": resource_id, "calendar_id": parents.get("calendars")},
                )
            ]

        if kind == "comments" and action == "created":
            return [
                Activity(
                    community_id,
                    ACTIVITY_COMMENT_CREATED,
                    {
                        "comment_id": resource_id,
                        "task_id": parents.get("tasks"),
                        "project_id": parents.get("projects"),
                    },
                )
            ]

        if kind == POST_RESOURCE:
            return await self._async_post_activities(community_id, change, budget)

        if kind != "tasks":
            return []
        base = {"task_id": resource_id, "project_id": parents.get("projects")}
        if action == "deleted":
            return [Activity(community_id, ACTIVITY_TASK_DELETED, base)]

        before = self._known_task(resource_id) if isinstance(resource_id, int) else None
        task: dict[str, Any] | None = None
        if (action == "created" or changed & {"task_status_id", "assignees"}) and budget[0] > 0:
            budget[0] -= 1
            try:
                task = await self.client.read_task(community_id, resource_id)
            except InitiativeNotFoundError, InitiativeForbiddenError:
                task = None
        if task is not None:
            base = {
                **base,
                "title": task.get("title"),
                "project_id": task.get("project_id"),
                "status": (task.get("task_status") or {}).get("name"),
                "status_category": (task.get("task_status") or {}).get("category"),
                "due_date": task.get("due_date"),
                "priority": task.get("priority"),
            }

        found = [
            Activity(
                community_id,
                ACTIVITY_TASK_CREATED if action == "created" else ACTIVITY_TASK_UPDATED,
                {**base, "changed": sorted(changed)},
            )
        ]
        if task is None:
            return found
        if (
            action == "updated"
            and "task_status_id" in changed
            and base["status_category"] == DONE_CATEGORY
        ):
            found.append(Activity(community_id, ACTIVITY_TASK_COMPLETED, base))
        me = self.coordinator.user_id
        assigned_now = any(a.get("id") == me for a in task.get("assignees") or [])
        assigned_before = before is not None and any(
            a.get("id") == me for a in before.get("assignees") or []
        )
        if assigned_now and not assigned_before and (action == "created" or "assignees" in changed):
            found.append(Activity(community_id, ACTIVITY_TASK_ASSIGNED, base))
        return found

    async def _async_post_activities(
        self, community_id: int, change: dict[str, Any], budget: list[int]
    ) -> list[Activity]:
        """A post going up: made now, or a scheduled one reaching its time.
        A post made for later is a draft until then, and says nothing yet.
        """
        action = change.get("action")
        changed = set(change.get("changed") or [])
        if action == "updated" and "published_at" not in changed:
            return []
        if action not in ("created", "updated") or budget[0] <= 0:
            return []
        budget[0] -= 1
        post_id = (change.get("resource") or {}).get("id")
        try:
            post = await self.client.read_post(community_id, post_id)
        except InitiativeNotFoundError, InitiativeForbiddenError:
            return []
        if not post.get("is_published", post.get("published_at") is not None):
            return []
        return [Activity(community_id, ACTIVITY_POST_PUBLISHED, post_attributes(post))]
