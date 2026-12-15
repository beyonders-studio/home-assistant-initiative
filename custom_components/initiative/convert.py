"""Converting between Initiative's items and Home Assistant's."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from homeassistant.components.calendar import (
    EVENT_DESCRIPTION,
    EVENT_END,
    EVENT_LOCATION,
    EVENT_RRULE,
    EVENT_START,
    EVENT_SUMMARY,
    CalendarEvent,
)
from homeassistant.components.todo import TodoItem, TodoItemStatus
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .const import DONE_CATEGORY, MAX_POST_TITLE

#: The time an all-day event's last day ends at, as Initiative stores it.
END_OF_DAY = time(23, 59, 59)


def parse_time(value: str | None) -> datetime | None:
    """An API timestamp as an aware datetime."""
    if not value:
        return None
    parsed = dt_util.parse_datetime(value)
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def aware(value: datetime) -> datetime:
    """A datetime with a zone: Home Assistant's when it has none."""
    if value.tzinfo is None:
        return value.replace(tzinfo=dt_util.get_default_time_zone())
    return value


# ---------------------------------------------------------------------- events


def rrule_of(recurrence: str | None) -> str | None:
    """The RRULE value of Initiative's repeat lines (EXDATE/RDATE dropped)."""
    if not recurrence:
        return None
    for raw in recurrence.strip().splitlines():
        line = raw.strip()
        if line.upper().startswith("RRULE:"):
            return line[len("RRULE:") :]
        if line and ":" not in line:
            return line
    return None


def calendar_event(raw: dict[str, Any]) -> CalendarEvent:
    """An Initiative event (or one occurrence of a repeating one)."""
    start = parse_time(raw["start_at"])
    end = parse_time(raw["end_at"])
    assert start is not None and end is not None
    begin: date | datetime
    finish: date | datetime
    if raw.get("all_day"):
        begin = start.astimezone(UTC).date()
        finish = max((end - timedelta(seconds=1)).astimezone(UTC).date(), begin) + timedelta(days=1)
    else:
        begin = dt_util.as_local(start)
        finish = max(dt_util.as_local(end), begin)
    fields: dict[str, Any] = {
        "start": begin,
        "end": finish,
        "summary": raw.get("title") or "",
        "description": raw.get("description") or None,
        "location": raw.get("location") or None,
        "uid": str(raw.get("series_id") or raw["id"]),
        "recurrence_id": raw.get("original_start") or None,
    }
    rrule = rrule_of(raw.get("recurrence"))
    if rrule:
        try:
            return CalendarEvent(**fields, rrule=rrule)
        except HomeAssistantError:
            pass
    return CalendarEvent(**fields)


def event_payload(event: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """What Initiative takes to create (or with ``partial``, change) an event
    from Home Assistant's event fields.
    """
    start = event[EVENT_START]
    end = event[EVENT_END]
    payload: dict[str, Any] = {"title": event[EVENT_SUMMARY]}
    if isinstance(start, datetime):
        start = aware(start)
        end = aware(end) if isinstance(end, datetime) else start
        payload.update(start_at=start.isoformat(), end_at=end.isoformat(), all_day=False)
    else:
        end_day = end if isinstance(end, date) and not isinstance(end, datetime) else start
        last_day = max(end_day - timedelta(days=1), start)
        payload.update(
            start_at=datetime.combine(start, time(), UTC).isoformat(),
            end_at=datetime.combine(last_day, END_OF_DAY, UTC).isoformat(),
            all_day=True,
        )
    for key, api_key in (
        (EVENT_DESCRIPTION, "description"),
        (EVENT_LOCATION, "location"),
        (EVENT_RRULE, "recurrence"),
    ):
        if key in event and (event[key] or partial):
            payload[api_key] = event[key] or None
        elif partial and api_key != "recurrence":
            payload[api_key] = None
    payload["tz"] = str(dt_util.get_default_time_zone())
    return payload


def overlaps(event: CalendarEvent, start: datetime, end: datetime) -> bool:
    """Whether ``event`` takes up any of [start, end)."""
    return event.start_datetime_local < end and event.end_datetime_local > start


# ----------------------------------------------------------------------- tasks


def due_of(value: str | None) -> date | datetime | None:
    """A task's due date: a date when it falls on local midnight."""
    parsed = parse_time(value)
    if parsed is None:
        return None
    local = dt_util.as_local(parsed)
    if local.time() == time():
        return local.date()
    return local


def due_payload(due: date | datetime | None) -> str | None:
    """A due date as Initiative takes it: a date is local midnight."""
    if due is None:
        return None
    if isinstance(due, datetime):
        return aware(due).isoformat()
    return datetime.combine(due, time(), dt_util.get_default_time_zone()).isoformat()


def is_done(task: dict[str, Any]) -> bool:
    """Whether a task's status is in the done category."""
    return (task.get("task_status") or {}).get("category") == DONE_CATEGORY


def todo_item(task: dict[str, Any]) -> TodoItem:
    """A task as a to-do item."""
    return TodoItem(
        uid=str(task["id"]),
        summary=task["title"],
        status=TodoItemStatus.COMPLETED if is_done(task) else TodoItemStatus.NEEDS_ACTION,
        due=due_of(task.get("due_date")),
        description=task.get("description_excerpt") if task.get("has_description") else None,
        completed=parse_time(task.get("completed_at")) if is_done(task) else None,
    )


# ----------------------------------------------------------------- posts


def lexical_text(text: str) -> dict[str, Any]:
    """Plain text as a Lexical editor state, one paragraph per line. Empty
    text is an empty body.
    """
    if not text.strip():
        return {}
    paragraphs = [
        {
            "type": "paragraph",
            "version": 1,
            "format": "",
            "indent": 0,
            "direction": "ltr",
            "children": [
                {
                    "type": "text",
                    "version": 1,
                    "text": line,
                    "format": 0,
                    "style": "",
                    "mode": "normal",
                    "detail": 0,
                }
            ]
            if line
            else [],
        }
        for line in text.split("\n")
    ]
    return {
        "root": {
            "type": "root",
            "version": 1,
            "format": "",
            "indent": 0,
            "direction": "ltr",
            "children": paragraphs,
        }
    }


def post_parts(message: str, title: str | None) -> tuple[str, str]:
    """A post's headline and body text from a notification.

    Without a title, the message's first line is the headline and the rest the
    body. A first line too long for a headline is shortened there, and the body
    keeps the whole message, so nothing is lost.
    """
    message = message.replace("\r\n", "\n").strip("\n")
    if title and title.strip():
        return _headline(title.strip()), message
    first, _, rest = message.partition("\n")
    first = first.strip()
    if len(first) > MAX_POST_TITLE:
        return _headline(first), message
    return first, rest.strip("\n")


def _headline(text: str) -> str:
    """``text`` as a headline: shortened with an ellipsis past the limit."""
    if len(text) <= MAX_POST_TITLE:
        return text
    return text[: MAX_POST_TITLE - 1].rstrip() + "…"


def post_attributes(post: dict[str, Any]) -> dict[str, Any]:
    """What an activity says about a post."""
    author = post.get("author") or {}
    return {
        "post_id": post.get("id"),
        "initiative_id": post.get("initiative_id"),
        "title": post.get("name"),
        "excerpt": post.get("excerpt") or None,
        "author_id": author.get("id"),
        "author": author.get("display_name") or author.get("username"),
        "has_poll": post.get("poll") is not None,
        "published_at": post.get("published_at"),
    }
