"""Turning Initiative's refusals into errors Home Assistant shows."""

from __future__ import annotations

from typing import NoReturn

from homeassistant.exceptions import HomeAssistantError

from .api import (
    InitiativeAuthError,
    InitiativeError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
    InitiativeRateLimitError,
)
from .const import DOMAIN
from .people import Person


def raise_for(err: InitiativeError, person: Person | None = None) -> NoReturn:
    """Raise the translated error for a failed write, made as ``person`` when
    a linked person made it.
    """
    if person is not None and not isinstance(err, InitiativeRateLimitError):
        if isinstance(err, InitiativeForbiddenError) and err.read_only:
            key = "person_read_only_key"
        elif isinstance(err, InitiativeAuthError):
            key = "person_invalid_auth"
        elif isinstance(err, (InitiativeForbiddenError, InitiativeNotFoundError)):
            key = "person_no_access"
        else:
            key = "write_failed"
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders={"name": person.name, "error": str(err)},
        ) from err
    if isinstance(err, InitiativeForbiddenError) and err.read_only:
        key = "read_only_key"
    elif isinstance(err, InitiativeForbiddenError):
        key = "forbidden"
    elif isinstance(err, InitiativeNotFoundError):
        key = "not_found"
    elif isinstance(err, InitiativeAuthError):
        key = "invalid_auth"
    elif isinstance(err, InitiativeRateLimitError):
        key = "rate_limited"
    else:
        key = "write_failed"
    raise HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={"error": str(err)},
    ) from err
