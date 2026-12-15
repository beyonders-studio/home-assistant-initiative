"""A small async client for Initiative's REST API."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
import json
from typing import Any

import aiohttp

API_PREFIX = "/api/v1"
PAGE_SIZE = 100
#: A list longer than this many pages is cut short rather than read whole.
MAX_PAGES = 20
REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)

READ_ONLY_KEY = "USER_API_KEY_READ_ONLY"


class InitiativeError(Exception):
    """Initiative answered with an error, or could not be reached."""

    def __init__(
        self, message: str = "", *, status: int | None = None, code: str | None = None
    ) -> None:
        super().__init__(message or code or "Initiative request failed")
        self.status = status
        self.code = code


class InitiativeConnectionError(InitiativeError):
    """The server could not be reached, or did not answer like Initiative."""


class InitiativeAuthError(InitiativeError):
    """The API key was refused: unknown, expired or disabled."""


class InitiativeForbiddenError(InitiativeError):
    """The key may not do this (read-only key, community refused, no access)."""

    @property
    def read_only(self) -> bool:
        """Whether the key is read-only."""
        return self.code == READ_ONLY_KEY


class InitiativeNotFoundError(InitiativeError):
    """The item does not exist, or the key's owner cannot see it."""


class InitiativeRateLimitError(InitiativeError):
    """Too many requests."""


def normalize_url(url: str) -> str:
    """The server's base URL: a scheme, no trailing slash, no API prefix."""
    url = url.strip()
    if "://" not in url:
        url = f"https://{url}"
    url = url.rstrip("/")
    if url.endswith(API_PREFIX):
        url = url[: -len(API_PREFIX)]
    return url


def iso(value: datetime) -> str:
    """An aware datetime as ISO 8601."""
    return value.isoformat()


def _detail(body: Any) -> str | None:
    if isinstance(body, Mapping):
        detail = body.get("detail")
        if isinstance(detail, str):
            return detail
        error = body.get("error")
        if isinstance(error, str):
            return error
    return None


class InitiativeClient:
    """Talks to one Initiative server as one API key's owner."""

    def __init__(self, session: aiohttp.ClientSession, url: str, api_key: str) -> None:
        self._session = session
        self.url = normalize_url(url)
        self._api_key = api_key

    # ------------------------------------------------------------------ core

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | Sequence[tuple[str, Any]] | None = None,
        payload: Any = None,
        auth: bool = True,
    ) -> Any:
        """Send one request and return its decoded JSON body (None for 204)."""
        headers = {"Accept": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {self._api_key}"
        try:
            async with self._session.request(
                method,
                f"{self.url}{API_PREFIX}{path}",
                params=_encode_params(params),
                json=payload,
                headers=headers,
                timeout=REQUEST_TIMEOUT,
            ) as response:
                if response.status == 204:
                    return None
                try:
                    body = await response.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError, ValueError) as err:
                    if response.status >= 400:
                        body = None
                    else:
                        raise InitiativeConnectionError(
                            "The server did not answer like Initiative", status=response.status
                        ) from err
        except TimeoutError as err:
            raise InitiativeConnectionError("Initiative did not answer in time") from err
        except aiohttp.ClientError as err:
            raise InitiativeConnectionError(str(err)) from err

        status = response.status
        if status < 400:
            return body
        code = _detail(body)
        if status == 401:
            raise InitiativeAuthError(status=status, code=code)
        if status == 403:
            raise InitiativeForbiddenError(status=status, code=code)
        if status == 404:
            raise InitiativeNotFoundError(status=status, code=code)
        if status == 429:
            raise InitiativeRateLimitError(status=status, code=code)
        if status >= 500:
            raise InitiativeConnectionError(
                f"Initiative answered {status}", status=status, code=code
            )
        raise InitiativeError(f"Initiative answered {status}: {code}", status=status, code=code)

    async def _paged(
        self, path: str, params: Mapping[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for page in range(1, MAX_PAGES + 1):
            body = await self.request(
                "GET", path, params={**(params or {}), "page": page, "page_size": PAGE_SIZE}
            )
            items.extend(body["items"])
            if not body.get("has_next"):
                break
        return items

    # ------------------------------------------------------------- account

    async def version(self) -> str:
        """The server's Initiative version. Needs no key."""
        body = await self.request("GET", "/version", auth=False)
        if not isinstance(body, Mapping) or "version" not in body:
            raise InitiativeConnectionError("The server did not answer like Initiative")
        return str(body["version"])

    async def me(self) -> dict[str, Any]:
        """The key's owner."""
        return await self.request("GET", "/me")

    async def communities(self) -> list[dict[str, Any]]:
        """The communities the key's owner belongs to."""
        return await self.request("GET", "/communities/")

    async def unread_notification_count(self) -> int:
        """How many of the owner's notifications are unread."""
        body = await self.request(
            "GET", "/notifications/", params={"limit": 1, "unread_only": "true"}
        )
        return int(body.get("unread_count") or 0)

    # ------------------------------------------------------------- listings

    async def initiatives(self, community_id: int) -> list[dict[str, Any]]:
        """The community's initiatives the owner is in, each with what they may
        open (``can.view``) and make (``can.create``) there, by tool kind.
        """
        body = await self.request("GET", f"/c/{community_id}/initiatives/")
        return body if isinstance(body, list) else body.get("items", [])

    async def calendars(self, community_id: int) -> list[dict[str, Any]]:
        """A community's calendars the owner can see, archived ones left out."""
        return await self._paged(f"/c/{community_id}/calendars/", {"archived": "false"})

    async def projects(self, community_id: int) -> list[dict[str, Any]]:
        """A community's projects the owner can see, with their statuses."""
        return await self._paged(
            f"/c/{community_id}/projects/",
            {"archived": "false", "is_template": "false"},
        )

    async def tasks(
        self,
        community_id: int,
        conditions: list[dict[str, Any]],
        sorting: list[dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """A community's tasks matching ``conditions``."""
        params: dict[str, Any] = {"conditions": conditions}
        if sorting:
            params["sorting"] = sorting
        return await self._paged(f"/c/{community_id}/tasks/", params)

    async def my_task_count(self, conditions: list[dict[str, Any]]) -> int:
        """How many tasks assigned to the owner match ``conditions``."""
        body = await self.request(
            "GET", "/me/tasks", params={"conditions": conditions, "page": 1, "page_size": 1}
        )
        return int(body["total_count"])

    async def calendar_entries(
        self,
        community_id: int,
        start: datetime,
        end: datetime,
        calendar_ids: Iterable[int],
        tz: str | None = None,
    ) -> list[dict[str, Any]]:
        """The events of ``calendar_ids`` starting in [start, end], each
        occurrence of a repeating one on its own.
        """
        params: list[tuple[str, Any]] = [
            ("start_after", iso(start)),
            ("start_before", iso(end)),
            ("include_tasks", "false"),
        ]
        params.extend(("calendar_ids", calendar_id) for calendar_id in calendar_ids)
        if tz:
            params.append(("tz", tz))
        body = await self.request("GET", f"/c/{community_id}/calendar-entries/", params=params)
        return body["events"]

    async def my_task_entries(
        self, start: datetime, end: datetime, tz: str | None = None
    ) -> list[dict[str, Any]]:
        """The owner's tasks that fall in [start, end], across communities."""
        params: dict[str, Any] = {
            "start_after": iso(start),
            "start_before": iso(end),
            "include_events": "false",
            "include_tasks": "true",
        }
        if tz:
            params["tz"] = tz
        body = await self.request("GET", "/me/calendar-entries", params=params)
        return [*body.get("tasks", []), *body.get("task_occurrences", [])]

    async def tool_counts(self, community_id: int) -> dict[str, dict[int, int]]:
        """Every tool in a community by kind, the built-in ones and each
        installed tool plug-in's (``counter_group.<install id>``), with how
        many live rows of it each initiative holds.
        """
        body = await self.request("GET", f"/c/{community_id}/tools/counts/by-initiative")
        return {
            kind: {int(initiative_id): int(count) for initiative_id, count in counts.items()}
            for kind, counts in ((body or {}).get("counts") or {}).items()
        }

    # --------------------------------------------------------- plug-in tools

    async def plugin_tool(self, community_id: int, kind: str) -> dict[str, Any]:
        """A tool plug-in's tool as it declares it: its fields and its items'."""
        return await self.request("GET", f"/c/{community_id}/plugin-tools/{kind}")

    async def plugin_tool_rows(
        self,
        community_id: int,
        kind: str,
        *,
        initiative_id: int | None = None,
        parent_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """A tool's rows in an initiative, or an item's under the row
        ``parent_id`` names, in their own order.
        """
        params: dict[str, Any] = {}
        if initiative_id is not None:
            params["initiative_id"] = initiative_id
        if parent_id is not None:
            params["parent_id"] = parent_id
        return await self._paged(f"/c/{community_id}/plugin-tools/{kind}/", params)

    async def plugin_tool_row(self, community_id: int, kind: str, row_id: int) -> dict[str, Any]:
        """One row of a tool plug-in's tool or of one of its items."""
        return await self.request("GET", f"/c/{community_id}/plugin-tools/{kind}/{row_id}")

    async def update_plugin_tool_row(
        self, community_id: int, kind: str, row_id: int, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """Change a row's declared ``fields``; a counter is held to its bounds."""
        return await self.request(
            "PATCH",
            f"/c/{community_id}/plugin-tools/{kind}/{row_id}",
            payload={"fields": fields},
        )

    async def step_plugin_tool_row(
        self,
        community_id: int,
        kind: str,
        row_id: int,
        field: str,
        *,
        by: float | None = None,
        down: bool = False,
    ) -> dict[str, Any]:
        """Move a row's counter ``field`` by ``by``, signed, or by its own step,
        up or ``down``. Two steps landing together both count.
        """
        payload: dict[str, Any] = {"field": field}
        if by is not None:
            payload["by"] = by
        elif down:
            payload["down"] = True
        return await self.request(
            "POST", f"/c/{community_id}/plugin-tools/{kind}/{row_id}/step", payload=payload
        )

    # ---------------------------------------------------------------- tasks

    async def read_task(self, community_id: int, task_id: int) -> dict[str, Any]:
        """One task, whole."""
        return await self.request("GET", f"/c/{community_id}/tasks/{task_id}")

    async def create_task(self, community_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Create a task; ``payload`` names its ``project_id``."""
        return await self.request("POST", f"/c/{community_id}/tasks/", payload=payload)

    async def update_task(
        self, community_id: int, task_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Change a task."""
        return await self.request("PATCH", f"/c/{community_id}/tasks/{task_id}", payload=payload)

    async def delete_task(self, community_id: int, task_id: int) -> None:
        """Move a task to the trash."""
        await self.request("DELETE", f"/c/{community_id}/tasks/{task_id}")

    async def reorder_tasks(
        self, community_id: int, project_id: int, items: list[dict[str, Any]]
    ) -> None:
        """Set tasks' status and position within a project."""
        await self.request(
            "POST",
            f"/c/{community_id}/tasks/reorder",
            payload={"project_id": project_id, "items": items},
        )

    async def create_comment(self, community_id: int, task_id: int, content: str) -> dict[str, Any]:
        """Comment on a task."""
        return await self.request(
            "POST",
            f"/c/{community_id}/comments/",
            payload={"content": content, "subject_type": "task", "subject_id": task_id},
        )

    # --------------------------------------------------------------- events

    async def create_event(self, community_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Create an event; ``payload`` names its ``calendar_id``."""
        return await self.request("POST", f"/c/{community_id}/calendar-events/", payload=payload)

    async def update_event(
        self, community_id: int, event_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Change an event, or with ``scope``/``occurrence`` one occurrence of it."""
        return await self.request(
            "PATCH", f"/c/{community_id}/calendar-events/{event_id}", payload=payload
        )

    async def delete_event(
        self,
        community_id: int,
        event_id: int,
        *,
        scope: str | None = None,
        occurrence: str | None = None,
    ) -> None:
        """Delete an event, or with ``scope``/``occurrence`` one occurrence of it."""
        params = {
            key: value
            for key, value in (("scope", scope), ("occurrence", occurrence))
            if value is not None
        }
        await self.request(
            "DELETE", f"/c/{community_id}/calendar-events/{event_id}", params=params or None
        )

    # ---------------------------------------------------------------- posts

    async def read_post(self, community_id: int, post_id: int) -> dict[str, Any]:
        """One notice on an initiative's board."""
        return await self.request("GET", f"/c/{community_id}/posts/{post_id}")

    async def create_post(self, community_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Post a notice; ``payload`` names its ``initiative_id``, its ``name``
        and its Lexical ``body``.
        """
        return await self.request("POST", f"/c/{community_id}/posts/", payload=payload)

    # ------------------------------------------------------------- webhooks

    async def webhook_subscriptions(self, community_id: int) -> list[dict[str, Any]]:
        """The community's webhook subscriptions the owner can reach."""
        body = await self.request("GET", f"/c/{community_id}/webhooks/subscriptions")
        return body if isinstance(body, list) else body.get("items", [])

    async def create_webhook_subscription(
        self,
        community_id: int,
        target_url: str,
        event_types: Iterable[str],
        initiative_id: int | None = None,
    ) -> dict[str, Any]:
        """Subscribe ``target_url``; the answer carries the ``hmac_secret``."""
        payload: dict[str, Any] = {"target_url": target_url, "event_types": list(event_types)}
        if initiative_id is not None:
            payload["initiative_id"] = initiative_id
        return await self.request(
            "POST", f"/c/{community_id}/webhooks/subscriptions", payload=payload
        )

    async def delete_webhook_subscription(self, community_id: int, subscription_id: int) -> None:
        """End a subscription."""
        await self.request("DELETE", f"/c/{community_id}/webhooks/subscriptions/{subscription_id}")


def _encode_params(
    params: Mapping[str, Any] | Sequence[tuple[str, Any]] | None,
) -> list[tuple[str, str]] | None:
    """Query parameters as strings: a list or mapping becomes JSON, a bool
    lower case, so ``conditions`` reach the server as it reads them.
    """
    if params is None:
        return None
    pairs = params.items() if isinstance(params, Mapping) else params
    encoded: list[tuple[str, str]] = []
    for key, value in pairs:
        if isinstance(value, bool):
            encoded.append((key, "true" if value else "false"))
        elif isinstance(value, (list, dict)):
            encoded.append((key, json.dumps(value, separators=(",", ":"))))
        else:
            encoded.append((key, str(value)))
    return encoded
