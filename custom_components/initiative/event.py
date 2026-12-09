"""A community's activity, for automations, from Initiative's webhooks."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import ACTIVITY_TYPES, CONF_PUSH, SIGNAL_ACTIVITY
from .coordinator import InitiativeCoordinator
from .entity import InitiativeEntity, community_device, entry_uid, selected_communities

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InitiativeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up an activity entity per community, while push updates are on."""
    if not entry.options.get(CONF_PUSH):
        return
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        InitiativeActivity(coordinator, community_id)
        for community_id in sorted(selected_communities(entry))
    )


class InitiativeActivity(InitiativeEntity, EventEntity):
    """What happened in a community: tasks, events and comments."""

    _attr_translation_key = "activity"

    def __init__(self, coordinator: InitiativeCoordinator, community_id: int) -> None:
        super().__init__(coordinator)
        self._attr_event_types = list(ACTIVITY_TYPES)
        self.community_id = community_id
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry_uid(entry)}_activity_{community_id}"
        community = coordinator.data.communities.get(community_id)
        self._attr_device_info = community_device(
            entry, community_id, community.name if community else f"Community {community_id}"
        )

    async def async_added_to_hass(self) -> None:
        """Listen for the entry's activity."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_ACTIVITY.format(self.coordinator.config_entry.entry_id),
                self._async_activity,
            )
        )

    @callback
    def _async_activity(self, community_id: int, activity: str, attributes: dict[str, Any]) -> None:
        if community_id != self.community_id:
            return
        self._trigger_event(activity, attributes)
        self.async_write_ha_state()
