"""Initiative projects as to-do lists."""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant, ServiceResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import InitiativeError
from .const import (
    CONF_PROJECTS,
    DOMAIN,
    DONE_CATEGORY,
    STATUS_CATEGORIES,
    parse_item_key,
)
from .convert import due_of, due_payload, is_done, todo_item
from .coordinator import InitiativeCoordinator, Project
from .entity import InitiativeEntity, community_device, entry_uid, prune_entities
from .errors import raise_for
from .people import Actor

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

PARALLEL_UPDATES = 0

WRITE_FEATURES = (
    TodoListEntityFeature.CREATE_TODO_ITEM
    | TodoListEntityFeature.UPDATE_TODO_ITEM
    | TodoListEntityFeature.DELETE_TODO_ITEM
    | TodoListEntityFeature.MOVE_TODO_ITEM
    | TodoListEntityFeature.SET_DUE_DATE_ON_ITEM
    | TodoListEntityFeature.SET_DUE_DATETIME_ON_ITEM
    | TodoListEntityFeature.SET_DESCRIPTION_ON_ITEM
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InitiativeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a to-do list for each synced project."""
    coordinator = entry.runtime_data.coordinator
    entities = [
        InitiativeTodoList(coordinator, key) for key in entry.options.get(CONF_PROJECTS, [])
    ]
    prune_entities(hass, entry, "todo", {e.unique_id for e in entities if e.unique_id})
    async_add_entities(entities)


def _sort_key(project: Project) -> Any:
    rank = {status["id"]: index for index, status in enumerate(project.statuses)}

    def key(task: dict[str, Any]) -> tuple[int, float]:
        return rank.get(task["task_status_id"], len(rank)), float(task.get("position") or 0)

    return key


class InitiativeTodoList(InitiativeEntity, TodoListEntity):
    """One Initiative project's tasks."""

    def __init__(self, coordinator: InitiativeCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self.key = key
        self.community_id, self.project_id = parse_item_key(key)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry_uid(entry)}_project_{self.community_id}_{self.project_id}"
        community = coordinator.data.communities.get(self.community_id)
        self._attr_device_info = community_device(
            entry,
            self.community_id,
            community.name if community else f"Community {self.community_id}",
        )
        project = self.project
        self._attr_name = project.name if project else f"Project {self.project_id}"

    # ----------------------------------------------------------------- state

    @property
    def project(self) -> Project | None:
        """The project as last read."""
        return self.coordinator.data.projects.get(self.key)

    @property
    def available(self) -> bool:
        """Whether the project was read."""
        return super().available and self.project is not None

    @property
    def supported_features(self) -> TodoListEntityFeature:
        """Writes, when the key's owner may add to the project."""
        project = self.project
        if project is None or not project.can_write:
            return TodoListEntityFeature(0)
        return WRITE_FEATURES

    @callback
    def _handle_coordinator_update(self) -> None:
        if (project := self.project) is not None:
            self._attr_name = project.name
        super()._handle_coordinator_update()

    def _ordered(self) -> list[dict[str, Any]]:
        project = self.project
        if project is None:
            return []
        open_tasks = sorted((t for t in project.tasks if not is_done(t)), key=_sort_key(project))
        done_tasks = sorted(
            (t for t in project.tasks if is_done(t)),
            key=lambda t: t.get("completed_at") or "",
            reverse=True,
        )
        return [*open_tasks, *done_tasks]

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Open tasks in board order, then those completed lately."""
        if self.project is None:
            return None
        return [todo_item(task) for task in self._ordered()]

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The project's statuses, for automations that move tasks."""
        project = self.project
        if project is None:
            return None
        return {
            "community_id": self.community_id,
            "project_id": self.project_id,
            "statuses": [status["name"] for status in project.statuses],
        }

    # --------------------------------------------------------------- helpers

    def _task(self, uid: str) -> dict[str, Any]:
        project = self.project
        if project is not None:
            for task in project.tasks:
                if str(task["id"]) == uid:
                    return task
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="item_not_found",
            translation_placeholders={"item": uid},
        )

    def find_task(self, item: str) -> dict[str, Any]:
        """A task named by its uid or its title, an open one first."""
        ordered = self._ordered()
        for task in ordered:
            if str(task["id"]) == item:
                return task
        wanted = item.strip().casefold()
        for task in ordered:
            if task["title"].strip().casefold() == wanted:
                return task
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="item_not_found",
            translation_placeholders={"item": item},
        )

    def status_change(self, status: str) -> dict[str, Any]:
        """The change that puts a task in ``status``: one of the project's
        statuses by name, or a status category.
        """
        project = self.project
        wanted = status.strip().casefold()
        if project is not None:
            for candidate in project.statuses:
                if candidate["name"].strip().casefold() == wanted:
                    return {"task_status_id": candidate["id"]}
        if wanted in STATUS_CATEGORIES:
            return {"status_category": wanted}
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_status",
            translation_placeholders={
                "status": status,
                "statuses": ", ".join(s["name"] for s in project.statuses) if project else "",
            },
        )

    async def _write(self, call: Any, actor: Actor) -> Any:
        try:
            result = await call
        except InitiativeError as err:
            raise_for(err, actor.person)
        await self.coordinator.async_request_refresh()
        return result

    async def _description_change(
        self, task: dict[str, Any], description: str | None, actor: Actor
    ) -> dict[str, Any]:
        """The change for a new description, refused when Home Assistant only
        saw an excerpt of a description with more in it.
        """
        shown = task.get("description_excerpt") if task.get("has_description") else None
        if (description or None) == (shown or None):
            return {}
        if task.get("has_description"):
            try:
                full = await actor.client.read_task(self.community_id, task["id"])
            except InitiativeError as err:
                raise_for(err, actor.person)
            if (full.get("description") or "").strip() != (shown or "").strip():
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="description_too_rich"
                )
        return {"description": description or None}

    # ---------------------------------------------------------------- to-do

    async def async_create_todo_item(self, item: TodoItem) -> None:
        """Add a task to the project."""
        actor = self.acting()
        payload: dict[str, Any] = {"title": item.summary, "project_id": self.project_id}
        if item.description:
            payload["description"] = item.description
        if item.due is not None:
            payload["due_date"] = due_payload(item.due)
        if item.status == TodoItemStatus.COMPLETED and (status := self._first_done()):
            payload["task_status_id"] = status
        await self._write(actor.client.create_task(self.community_id, payload), actor)

    def _first_done(self) -> int | None:
        project = self.project
        if project is None:
            return None
        return next((s["id"] for s in project.statuses if s["category"] == DONE_CATEGORY), None)

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Rename, complete, reopen, reschedule or describe a task."""
        actor = self.acting()
        task = self._task(item.uid or "")
        changes: dict[str, Any] = {}
        if item.summary is not None and item.summary != task["title"]:
            changes["title"] = item.summary
        if item.status is not None and (item.status == TodoItemStatus.COMPLETED) != is_done(task):
            changes["status_category"] = (
                DONE_CATEGORY if item.status == TodoItemStatus.COMPLETED else "todo"
            )
        if item.due != due_of(task.get("due_date")):
            changes["due_date"] = due_payload(item.due)
        changes.update(await self._description_change(task, item.description, actor))
        if changes:
            await self._write(
                actor.client.update_task(self.community_id, task["id"], changes), actor
            )

    async def async_delete_todo_items(self, uids: list[str]) -> None:
        """Move tasks to Initiative's trash."""
        actor = self.acting()
        tasks = [self._task(uid) for uid in uids]
        try:
            for task in tasks:
                await actor.client.delete_task(self.community_id, task["id"])
        except InitiativeError as err:
            raise_for(err, actor.person)
        finally:
            await self.coordinator.async_request_refresh()

    async def async_move_todo_item(self, uid: str, previous_uid: str | None = None) -> None:
        """Move a task after another: into that task's status, between it and
        the one after it there. Home Assistant does not say who moved it, so
        the entry's own account does.
        """
        actor = self.owner()
        task = self._task(uid)
        open_tasks = [t for t in self._ordered() if not is_done(t) and t["id"] != task["id"]]
        if previous_uid is None:
            status_id = open_tasks[0]["task_status_id"] if open_tasks else task["task_status_id"]
            column = [t for t in open_tasks if t["task_status_id"] == status_id]
            position = float(column[0]["position"]) - 1 if column else 0.0
        else:
            previous = self._task(previous_uid)
            status_id = previous["task_status_id"]
            column = [t for t in open_tasks if t["task_status_id"] == status_id]
            index = next(
                (i for i, t in enumerate(column) if t["id"] == previous["id"]), len(column) - 1
            )
            before = float(previous["position"])
            if index + 1 < len(column):
                position = (before + float(column[index + 1]["position"])) / 2
            else:
                position = before + 1
        await self._write(
            actor.client.reorder_tasks(
                self.community_id,
                self.project_id,
                [{"id": task["id"], "task_status_id": status_id, "position": position}],
            ),
            actor,
        )

    # -------------------------------------------------------------- actions

    async def async_create_task(
        self,
        title: str,
        description: str | None = None,
        due_date: date | None = None,
        due_datetime: datetime | None = None,
        priority: str | None = None,
        status: str | None = None,
        assign_to_me: bool = False,
    ) -> ServiceResponse:
        """The ``initiative.create_task`` action."""
        actor = self.acting()
        payload: dict[str, Any] = {"title": title, "project_id": self.project_id}
        if description:
            payload["description"] = description
        if due_datetime is not None or due_date is not None:
            payload["due_date"] = due_payload(due_datetime or due_date)
        if priority:
            payload["priority"] = priority
        if status:
            change = self.status_change(status)
            if "task_status_id" in change:
                payload["task_status_id"] = change["task_status_id"]
            else:
                payload["task_status_id"] = self._status_for_category(change["status_category"])
        if assign_to_me:
            payload["assignee_ids"] = [actor.user_id]
        created = await self._write(actor.client.create_task(self.community_id, payload), actor)
        return {"task_id": created["id"], "title": created["title"]}

    def _status_for_category(self, category: str) -> int | None:
        project = self.project
        if project is None:
            return None
        return next((s["id"] for s in project.statuses if s["category"] == category), None)

    async def async_update_task(
        self,
        item: str,
        rename: str | None = None,
        description: str | None = None,
        due_date: date | None = None,
        due_datetime: datetime | None = None,
        clear_due: bool = False,
        priority: str | None = None,
        status: str | None = None,
        assign_to_me: bool | None = None,
    ) -> None:
        """The ``initiative.update_task`` action."""
        actor = self.acting()
        task = self.find_task(item)
        changes: dict[str, Any] = {}
        if rename:
            changes["title"] = rename
        if description is not None:
            changes.update(await self._description_change(task, description, actor))
        if clear_due:
            changes["due_date"] = None
        elif due_datetime is not None or due_date is not None:
            changes["due_date"] = due_payload(due_datetime or due_date)
        if priority:
            changes["priority"] = priority
        if status:
            changes.update(self.status_change(status))
        if assign_to_me is True:
            changes["add_assignee_ids"] = [actor.user_id]
        elif assign_to_me is False:
            changes["remove_assignee_ids"] = [actor.user_id]
        if changes:
            await self._write(
                actor.client.update_task(self.community_id, task["id"], changes), actor
            )

    async def async_add_comment(self, item: str, comment: str) -> None:
        """The ``initiative.add_comment`` action."""
        actor = self.acting()
        task = self.find_task(item)
        await self._write(
            actor.client.create_comment(self.community_id, task["id"], comment), actor
        )
