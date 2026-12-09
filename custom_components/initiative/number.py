"""Initiative counters as number entities, one device per counter group."""

from __future__ import annotations

from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any

from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN, NumberEntity, NumberMode
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import InitiativeError
from .const import CONF_COUNTER_GROUPS, DOMAIN, item_key, parse_item_key
from .coordinator import Counter, CounterGroup, CounterKinds, InitiativeCoordinator
from .entity import InitiativeEntity, counter_group_device, entry_uid
from .errors import raise_for
from .people import Actor

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

PARALLEL_UPDATES = 0

#: The range offered for a side of a counter left open.
OPEN_BOUND = 1_000_000_000


def counter_unique_id(entry: InitiativeConfigEntry, group_key: str, counter_id: int) -> str:
    """A counter's unique id, naming its group so a group's are found."""
    community_id, group_id = parse_item_key(group_key)
    return f"{entry_uid(entry)}_counter_{community_id}_{group_id}_{counter_id}"


def parse_counter_unique_id(entry: InitiativeConfigEntry, unique_id: str) -> tuple[str, int] | None:
    """The group key and counter id a :func:`counter_unique_id` names."""
    prefix = f"{entry_uid(entry)}_counter_"
    if not unique_id.startswith(prefix):
        return None
    try:
        community_id, group_id, counter_id = (int(p) for p in unique_id[len(prefix) :].split("_"))
    except ValueError:
        return None
    return item_key(community_id, group_id), counter_id


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InitiativeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up a number for each counter in the synced counter groups, adding
    and removing them as counters come and go.
    """
    coordinator = entry.runtime_data.coordinator
    registry = er.async_get(hass)
    wanted = set(entry.options.get(CONF_COUNTER_GROUPS, []))

    # By unique id, the group and counter of each number registered so far.
    known: dict[str, tuple[str, int]] = {}
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.domain != NUMBER_DOMAIN:
            continue
        parsed = parse_counter_unique_id(entry, entity.unique_id)
        if parsed is None or parsed[0] not in wanted:
            # A counter group no longer synced.
            registry.async_remove(entity.entity_id)
        else:
            known[entity.unique_id] = parsed

    added: set[str] = set()

    @callback
    def sync() -> None:
        groups = coordinator.data.counter_groups
        new: list[InitiativeCounter] = []
        for group in groups.values():
            for counter_id in group.counters:
                unique_id = counter_unique_id(entry, group.key, counter_id)
                known[unique_id] = (group.key, counter_id)
                if unique_id not in added:
                    added.add(unique_id)
                    new.append(InitiativeCounter(coordinator, group.key, counter_id))
        # A counter gone from a group that was read was deleted in Initiative.
        for unique_id, (group_key, counter_id) in list(known.items()):
            group = groups.get(group_key)
            if group is None or counter_id in group.counters:
                continue
            known.pop(unique_id)
            added.discard(unique_id)
            if entity_id := registry.async_get_entity_id(NUMBER_DOMAIN, DOMAIN, unique_id):
                registry.async_remove(entity_id)
        if new:
            async_add_entities(new)

    sync()
    entry.async_on_unload(coordinator.async_add_listener(sync))


class InitiativeCounter(InitiativeEntity, NumberEntity):
    """One counter of an Initiative counter group."""

    _attr_icon = "mdi:counter"
    _attr_mode = NumberMode.AUTO

    def __init__(self, coordinator: InitiativeCoordinator, group_key: str, counter_id: int) -> None:
        super().__init__(coordinator)
        self.group_key = group_key
        self.counter_id = counter_id
        self.community_id, self.group_id = parse_item_key(group_key)
        entry = coordinator.config_entry
        self._attr_unique_id = counter_unique_id(entry, group_key, counter_id)
        group = self.group
        self._attr_device_info = counter_group_device(
            entry, group_key, group.name if group else f"Counter group {self.group_id}"
        )
        counter = self.counter
        self._attr_name = counter.name if counter else f"Counter {counter_id}"

    # ----------------------------------------------------------------- state

    @property
    def group(self) -> CounterGroup | None:
        """The counter group as last read."""
        return self.coordinator.data.counter_groups.get(self.group_key)

    @property
    def counter(self) -> Counter | None:
        """The counter as last read."""
        group = self.group
        return group.counters.get(self.counter_id) if group else None

    @property
    def available(self) -> bool:
        """Whether the counter was read."""
        return super().available and self.counter is not None

    @callback
    def _handle_coordinator_update(self) -> None:
        if (counter := self.counter) is not None:
            self._attr_name = counter.name
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> float | None:
        """The count."""
        counter = self.counter
        return counter.value if counter else None

    @property
    def native_min_value(self) -> float:
        """The counter's min, or far below when it has none."""
        counter = self.counter
        if counter is None or counter.minimum is None:
            return -OPEN_BOUND
        return counter.minimum

    @property
    def native_max_value(self) -> float:
        """The counter's max, or far above when it has none."""
        counter = self.counter
        if counter is None or counter.maximum is None:
            return OPEN_BOUND
        return counter.maximum

    @property
    def native_step(self) -> float:
        """How far one tap moves it."""
        counter = self.counter
        return counter.step if counter else 1

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Where the counter is, and where a reset sends it."""
        counter = self.counter
        if counter is None:
            return None
        return {
            "community_id": self.community_id,
            "counter_group_id": self.group_id,
            "counter_id": self.counter_id,
            "initial_value": counter.initial,
        }

    # ---------------------------------------------------------------- writes

    async def _write(self, call: Awaitable[dict[str, Any]], actor: Actor) -> None:
        try:
            row = await call
        except InitiativeError as err:
            raise_for(err, actor.person)
        self.coordinator.async_set_counter(self.group_key, row)

    def _kinds(self) -> CounterKinds:
        group = self.group
        if group is None or self.counter_id not in group.counters:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="not_found")
        return group.kinds

    async def async_set_native_value(self, value: float) -> None:
        """Set the count; Initiative holds it to the counter's bounds."""
        actor = self.acting()
        kinds = self._kinds()
        await self._write(
            actor.client.update_plugin_tool_row(
                self.community_id,
                kinds.item,
                self.counter_id,
                {kinds.field: int(value) if float(value).is_integer() else value},
            ),
            actor,
        )

    async def async_step(self, amount: float | None, down: bool) -> None:
        """Move the count by ``amount``, or by the counter's step, up or ``down``."""
        actor = self.acting()
        kinds = self._kinds()
        await self._write(
            actor.client.step_plugin_tool_row(
                self.community_id,
                kinds.item,
                self.counter_id,
                kinds.field,
                by=None if amount is None else (-amount if down else amount),
                down=down and amount is None,
            ),
            actor,
        )

    async def async_increment(self, amount: float | None = None) -> None:
        """The ``initiative.increment_counter`` action."""
        await self.async_step(amount, down=False)

    async def async_decrement(self, amount: float | None = None) -> None:
        """The ``initiative.decrement_counter`` action."""
        await self.async_step(amount, down=True)
