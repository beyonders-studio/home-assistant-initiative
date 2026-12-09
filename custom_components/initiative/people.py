"""Home Assistant users linked to Initiative accounts of their own.

A change someone makes from Home Assistant is made with their own API key when
they are linked, so Initiative records it as theirs.
"""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import TYPE_CHECKING

from .api import InitiativeClient

if TYPE_CHECKING:
    from homeassistant.helpers.entity import Entity

    from .coordinator import PersonCoordinator

#: How old an entity's context may be and still name who is acting. An action
#: sets it just before calling the entity; some calls (reordering a to-do list,
#: the calendar card's edits) set none, and must not inherit an earlier one.
CONTEXT_FRESH_SECONDS = 1.0


@dataclass(slots=True)
class Person:
    """A Home Assistant user linked to their own Initiative account."""

    ha_user_id: str
    #: Their name in Home Assistant.
    name: str
    #: Their Initiative account.
    user_id: int
    username: str
    client: InitiativeClient
    coordinator: PersonCoordinator


@dataclass(slots=True, frozen=True)
class Actor:
    """Who a change is made as: a linked person, or the entry's own account."""

    client: InitiativeClient
    user_id: int
    person: Person | None = None


def acting_ha_user(entity: Entity) -> str | None:
    """The Home Assistant user the entity is acting for right now, if any."""
    context = getattr(entity, "_context", None)
    set_at = getattr(entity, "_context_set", None)
    if context is None or set_at is None or time.time() - set_at > CONTEXT_FRESH_SECONDS:
        return None
    return context.user_id
