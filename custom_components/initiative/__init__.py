"""The Initiative integration: calendars, projects, counters, boards and activity."""

from __future__ import annotations

from dataclasses import dataclass, field

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_KEY, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    issue_registry as ir,
)
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import InitiativeAuthError, InitiativeClient, InitiativeError
from .const import CONF_COUNTER_GROUPS, CONF_PEOPLE, CONF_USER_ID, CONF_USERNAME, DOMAIN
from .coordinator import InitiativeCoordinator, PersonCoordinator, person_issue_id
from .entity import (
    account_device,
    community_identifier,
    counter_group_identifier,
    entry_uid,
    person_identifier,
    selected_communities,
)
from .people import Person
from .push import PushManager
from .services import async_setup_services

PLATFORMS: list[Platform] = [
    Platform.CALENDAR,
    Platform.EVENT,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.TODO,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass(slots=True)
class InitiativeRuntimeData:
    """What a loaded entry holds."""

    client: InitiativeClient
    coordinator: InitiativeCoordinator
    push: PushManager
    account_device_id: str
    #: Linked people, by Home Assistant user id.
    people: dict[str, Person] = field(default_factory=dict)


type InitiativeConfigEntry = ConfigEntry[InitiativeRuntimeData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the integration's actions."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: InitiativeConfigEntry) -> bool:
    """Connect to Initiative and set up the account's entities."""
    client = InitiativeClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_API_KEY]
    )
    try:
        user = await client.me()
    except InitiativeAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from err
    except InitiativeError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err
    if int(user["id"]) != entry.data[CONF_USER_ID]:
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="wrong_account")

    coordinator = InitiativeCoordinator(hass, entry, client, user)
    push = PushManager(hass, entry, client, coordinator)
    account = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **account_device(entry)
    )
    entry.runtime_data = InitiativeRuntimeData(
        client, coordinator, push, account.id, await _async_people(hass, entry)
    )
    await coordinator.async_config_entry_first_refresh()
    for person in entry.runtime_data.people.values():
        await person.coordinator.async_refresh()

    _remove_stale_devices(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await push.async_start()
    entry.async_on_unload(push.async_stop)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: InitiativeConfigEntry) -> bool:
    """Unload an entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: InitiativeConfigEntry) -> None:
    """End the entry's webhook subscriptions on Initiative."""
    client = InitiativeClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_API_KEY]
    )
    # A coordinator is not needed to end subscriptions.
    await PushManager(hass, entry, client, None).async_remove()  # type: ignore[arg-type]
    for ha_user_id in entry.data.get(CONF_PEOPLE, {}):
        ir.async_delete_issue(hass, DOMAIN, person_issue_id(entry.entry_id, ha_user_id))


async def _async_people(hass: HomeAssistant, entry: InitiativeConfigEntry) -> dict[str, Person]:
    """The linked people whose Home Assistant user still exists. A removed
    user's link is dropped from the entry.
    """
    linked: dict[str, dict] = entry.data.get(CONF_PEOPLE, {})
    people: dict[str, Person] = {}
    for ha_user_id, link in linked.items():
        user = await hass.auth.async_get_user(ha_user_id)
        if user is None:
            continue
        name = user.name or link.get(CONF_USERNAME) or ha_user_id
        client = InitiativeClient(
            async_get_clientsession(hass), entry.data[CONF_URL], link[CONF_API_KEY]
        )
        people[ha_user_id] = Person(
            ha_user_id=ha_user_id,
            name=name,
            user_id=int(link[CONF_USER_ID]),
            username=link.get(CONF_USERNAME) or "",
            client=client,
            coordinator=PersonCoordinator(hass, entry, client, ha_user_id, name),
        )
    if len(people) != len(linked):
        for ha_user_id in set(linked) - set(people):
            ir.async_delete_issue(hass, DOMAIN, person_issue_id(entry.entry_id, ha_user_id))
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_PEOPLE: {k: v for k, v in linked.items() if k in people},
            },
        )
    return people


def _kept_identifiers(entry: InitiativeConfigEntry) -> set[str]:
    """The device identifiers of what the entry syncs now: the account, its
    communities, its counter groups and its linked people.
    """
    return {
        entry_uid(entry),
        *(community_identifier(entry, cid) for cid in selected_communities(entry)),
        *(
            counter_group_identifier(entry, key)
            for key in entry.options.get(CONF_COUNTER_GROUPS, [])
        ),
        *(person_identifier(entry, ha_user_id) for ha_user_id in entry.data.get(CONF_PEOPLE, {})),
    }


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: InitiativeConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing a device once nothing of it is synced."""
    kept = _kept_identifiers(entry)
    return not any(
        domain == DOMAIN and identifier in kept for domain, identifier in device.identifiers
    )


def _remove_stale_devices(hass: HomeAssistant, entry: InitiativeConfigEntry) -> None:
    """Remove the devices of communities nothing is synced from any more, of
    counter groups no longer synced, and of people no longer linked.
    """
    kept = _kept_identifiers(entry)
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        identifiers = {i for d, i in device.identifiers if d == DOMAIN}
        if identifiers and not identifiers & kept:
            registry.async_update_device(device.id, remove_config_entry_id=entry.entry_id)
