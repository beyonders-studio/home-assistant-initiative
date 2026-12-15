"""Base entity and devices for the Initiative integration."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeassistant.const import CONF_URL
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import normalize_url
from .const import (
    CONF_CALENDARS,
    CONF_COUNTER_GROUPS,
    CONF_POST_BOARDS,
    CONF_PROJECTS,
    DOMAIN,
    parse_item_key,
)
from .coordinator import InitiativeCoordinator
from .people import Actor, Person, acting_ha_user

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from . import InitiativeConfigEntry


def entry_uid(entry: InitiativeConfigEntry) -> str:
    """What every unique id of the entry starts with: its server and user."""
    return entry.unique_id or entry.entry_id


def selected_communities(entry: InitiativeConfigEntry) -> set[int]:
    """The communities the entry syncs a calendar, project, counter group or
    board from.
    """
    return {
        parse_item_key(key)[0]
        for option in (CONF_CALENDARS, CONF_PROJECTS, CONF_COUNTER_GROUPS, CONF_POST_BOARDS)
        for key in entry.options.get(option, [])
    }


def account_device(entry: InitiativeConfigEntry) -> DeviceInfo:
    """The device for the account itself."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry_uid(entry))},
        name=entry.title,
        manufacturer="Initiative",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=normalize_url(entry.data[CONF_URL]),
    )


def community_identifier(entry: InitiativeConfigEntry, community_id: int) -> str:
    """The device identifier of a community."""
    return f"{entry_uid(entry)}_community_{community_id}"


def community_device(entry: InitiativeConfigEntry, community_id: int, name: str) -> DeviceInfo:
    """The device a community's entities belong to."""
    return DeviceInfo(
        identifiers={(DOMAIN, community_identifier(entry, community_id))},
        name=name,
        manufacturer="Initiative",
        model="Community",
        entry_type=DeviceEntryType.SERVICE,
        via_device_id=entry.runtime_data.account_device_id,
        configuration_url=f"{normalize_url(entry.data[CONF_URL])}/c/{community_id}",
    )


def counter_group_identifier(entry: InitiativeConfigEntry, key: str) -> str:
    """The device identifier of a counter group, by its option key."""
    community_id, group_id = parse_item_key(key)
    return f"{entry_uid(entry)}_counter_group_{community_id}_{group_id}"


def counter_group_device(entry: InitiativeConfigEntry, key: str, name: str) -> DeviceInfo:
    """The device a counter group's counters belong to."""
    community_id, _ = parse_item_key(key)
    return DeviceInfo(
        identifiers={(DOMAIN, counter_group_identifier(entry, key))},
        name=name,
        manufacturer="Initiative",
        model="Counter group",
        entry_type=DeviceEntryType.SERVICE,
        via_device_id=entry.runtime_data.account_device_id,
        configuration_url=f"{normalize_url(entry.data[CONF_URL])}/c/{community_id}",
    )


def person_identifier(entry: InitiativeConfigEntry, ha_user_id: str) -> str:
    """The device identifier of a linked person."""
    return f"{entry_uid(entry)}_person_{ha_user_id}"


def person_device(entry: InitiativeConfigEntry, person: Person) -> DeviceInfo:
    """The device a linked person's entities belong to."""
    return DeviceInfo(
        identifiers={(DOMAIN, person_identifier(entry, person.ha_user_id))},
        name=person.name,
        manufacturer="Initiative",
        model="Person",
        entry_type=DeviceEntryType.SERVICE,
        via_device_id=entry.runtime_data.account_device_id,
        configuration_url=normalize_url(entry.data[CONF_URL]),
    )


class InitiativeEntity(CoordinatorEntity[InitiativeCoordinator]):
    """An entity fed by the account's coordinator."""

    _attr_has_entity_name = True

    def acting(self) -> Actor:
        """Who a change is made as: the linked person running the action, or
        the entry's own account. Read it before the first ``await``, while the
        context is the action's.
        """
        runtime = self.coordinator.config_entry.runtime_data
        ha_user = acting_ha_user(self)
        if ha_user is not None and (person := runtime.people.get(ha_user)) is not None:
            return Actor(person.client, person.user_id, person)
        return Actor(runtime.client, self.coordinator.user_id)

    def owner(self) -> Actor:
        """The entry's own account, for changes that never say who made them."""
        return Actor(self.coordinator.config_entry.runtime_data.client, self.coordinator.user_id)


def prune_entities(
    hass: HomeAssistant, entry: InitiativeConfigEntry, domain: str, keep: set[str]
) -> None:
    """Remove the entry's ``domain`` entities whose unique id is not in ``keep``:
    a calendar or project no longer synced.
    """
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain == domain and entity.unique_id not in keep:
            registry.async_remove(entity.entity_id)
