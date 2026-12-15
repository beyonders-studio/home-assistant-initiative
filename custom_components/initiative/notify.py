"""Initiative boards as notify entities: a notification becomes a post."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.core import HomeAssistant, ServiceResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import InitiativeError
from .const import CONF_POST_BOARDS, DOMAIN, parse_item_key
from .convert import aware, lexical_text, post_parts
from .coordinator import Board, InitiativeCoordinator
from .entity import InitiativeEntity, community_device, entry_uid, prune_entities
from .errors import raise_for
from .people import Actor

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InitiativeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a notify entity for each synced board."""
    coordinator = entry.runtime_data.coordinator
    entities = [
        InitiativeBoard(coordinator, key) for key in entry.options.get(CONF_POST_BOARDS, [])
    ]
    prune_entities(hass, entry, "notify", {e.unique_id for e in entities if e.unique_id})
    async_add_entities(entities)


class InitiativeBoard(InitiativeEntity, NotifyEntity):
    """An initiative's board: what is sent to it is posted there."""

    _attr_translation_key = "board"
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, coordinator: InitiativeCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self.key = key
        self.community_id, self.initiative_id = parse_item_key(key)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry_uid(entry)}_board_{self.community_id}_{self.initiative_id}"
        community = coordinator.data.communities.get(self.community_id)
        self._attr_device_info = community_device(
            entry,
            self.community_id,
            community.name if community else f"Community {self.community_id}",
        )
        board = self.board
        self._attr_translation_placeholders = {
            "initiative": board.name if board else f"Initiative {self.initiative_id}"
        }

    @property
    def board(self) -> Board | None:
        """The board as last read."""
        return self.coordinator.data.boards.get(self.key)

    @property
    def available(self) -> bool:
        """Whether the board was read."""
        return super().available and self.board is not None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Where the board is, and whether the entry's account may post there."""
        board = self.board
        return {
            "community_id": self.community_id,
            "initiative_id": self.initiative_id,
            "can_post": board.can_post if board else None,
        }

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Post ``message`` to the board, headed by ``title`` or its first line."""
        actor = self.acting()
        await self._post(actor, message, title)

    async def async_create_post(
        self,
        message: str,
        title: str | None = None,
        poll_options: list[str] | None = None,
        poll_question: str | None = None,
        poll_multiple: bool = False,
        poll_closes: datetime | None = None,
        publish_at: datetime | None = None,
    ) -> ServiceResponse:
        """The ``initiative.create_post`` action: a post, with a poll or a
        time to go up at.
        """
        actor = self.acting()
        extra: dict[str, Any] = {}
        if poll_options:
            choices = [choice.strip() for choice in poll_options if choice.strip()]
            if len(choices) < 2:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="poll_too_few_options"
                )
            poll: dict[str, Any] = {
                "options": [{"text": choice} for choice in choices],
                "allows_multiple": poll_multiple,
            }
            if poll_question:
                poll["question"] = poll_question
            if poll_closes is not None:
                poll["closes_at"] = aware(poll_closes).isoformat()
            extra["poll"] = poll
        if publish_at is not None:
            extra["scheduled_for"] = aware(publish_at).isoformat()
        post = await self._post(actor, message, title, extra)
        return {
            "post_id": post.get("id"),
            "published": bool(post.get("is_published", True)),
        }

    async def _post(
        self,
        actor: Actor,
        message: str,
        title: str | None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        name, body = post_parts(message, title)
        if not name:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="post_empty")
        try:
            return await actor.client.create_post(
                self.community_id,
                {
                    "initiative_id": self.initiative_id,
                    "name": name,
                    "body": lexical_text(body),
                    **(extra or {}),
                },
            )
        except InitiativeError as err:
            raise_for(err, actor.person)
