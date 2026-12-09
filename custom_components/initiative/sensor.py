"""Counts of the tasks assigned to me, and my unread notifications."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import InitiativeCoordinator, Overview
from .entity import InitiativeEntity, account_device, entry_uid, person_device
from .people import Person

if TYPE_CHECKING:
    from . import InitiativeConfigEntry

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class InitiativeSensorDescription(SensorEntityDescription):
    """A count read off the overview."""

    value_fn: Callable[[Overview], int | None]


SENSORS: tuple[InitiativeSensorDescription, ...] = (
    InitiativeSensorDescription(
        key="open_tasks",
        translation_key="open_tasks",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda o: o.open_tasks,
    ),
    InitiativeSensorDescription(
        key="overdue_tasks",
        translation_key="overdue_tasks",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda o: o.overdue_tasks,
    ),
    InitiativeSensorDescription(
        key="tasks_due_today",
        translation_key="tasks_due_today",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda o: o.due_today,
    ),
    InitiativeSensorDescription(
        key="unread_notifications",
        translation_key="unread_notifications",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda o: o.unread_notifications,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: InitiativeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the overview sensors of the account and of each linked person."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(InitiativeSensor(coordinator, description) for description in SENSORS)
    async_add_entities(
        PersonSensor(entry, person, description)
        for person in entry.runtime_data.people.values()
        for description in SENSORS
    )


class InitiativeSensor(InitiativeEntity, SensorEntity):
    """One overview count."""

    entity_description: InitiativeSensorDescription

    def __init__(
        self, coordinator: InitiativeCoordinator, description: InitiativeSensorDescription
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry_uid(entry)}_{description.key}"
        self._attr_device_info = account_device(entry)

    @property
    def native_value(self) -> int | None:
        """The count."""
        return self.entity_description.value_fn(self.coordinator.data.overview)

    @property
    def available(self) -> bool:
        """Unavailable when the server would not say."""
        return super().available and self.native_value is not None


class PersonSensor(CoordinatorEntity, SensorEntity):
    """One overview count of a linked person's own account."""

    _attr_has_entity_name = True
    entity_description: InitiativeSensorDescription

    def __init__(
        self,
        entry: InitiativeConfigEntry,
        person: Person,
        description: InitiativeSensorDescription,
    ) -> None:
        super().__init__(person.coordinator)
        self.entity_description = description
        self._attr_translation_key = f"person_{description.translation_key}"
        self._attr_unique_id = f"{entry_uid(entry)}_person_{person.ha_user_id}_{description.key}"
        self._attr_device_info = person_device(entry, person)

    @property
    def native_value(self) -> int | None:
        """The count."""
        overview: Overview | None = self.coordinator.data
        return None if overview is None else self.entity_description.value_fn(overview)

    @property
    def available(self) -> bool:
        """Unavailable when the server would not say."""
        return super().available and self.native_value is not None
