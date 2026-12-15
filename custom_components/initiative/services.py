"""The integration's actions, run on a project's to-do list, a counter or a board."""

from __future__ import annotations

try:  # Home Assistant 2026.9 replaced voluptuous with probatio.
    import probatio as vol
except ImportError:  # pragma: no cover
    import voluptuous as vol  # type: ignore[no-redef]

from homeassistant.components.notify import DOMAIN as NOTIFY_DOMAIN
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.helpers import config_validation as cv, service

from .const import DOMAIN, PRIORITIES

SERVICE_CREATE_TASK = "create_task"
SERVICE_UPDATE_TASK = "update_task"
SERVICE_ADD_COMMENT = "add_comment"
SERVICE_INCREMENT_COUNTER = "increment_counter"
SERVICE_DECREMENT_COUNTER = "decrement_counter"
SERVICE_CREATE_POST = "create_post"

_DUE = {
    vol.Exclusive("due_date", "due"): cv.date,
    vol.Exclusive("due_datetime", "due"): cv.datetime,
}

CREATE_TASK_SCHEMA = {
    vol.Required("title"): cv.string,
    vol.Optional("description"): cv.string,
    **_DUE,
    vol.Optional("priority"): vol.In(PRIORITIES),
    vol.Optional("status"): cv.string,
    vol.Optional("assign_to_me", default=False): cv.boolean,
}

UPDATE_TASK_SCHEMA = {
    vol.Required("item"): cv.string,
    vol.Optional("rename"): cv.string,
    vol.Optional("description"): cv.string,
    **_DUE,
    vol.Optional("clear_due", default=False): cv.boolean,
    vol.Optional("priority"): vol.In(PRIORITIES),
    vol.Optional("status"): cv.string,
    vol.Optional("assign_to_me"): cv.boolean,
}

ADD_COMMENT_SCHEMA = {
    vol.Required("item"): cv.string,
    vol.Required("comment"): cv.string,
}

STEP_COUNTER_SCHEMA = {
    vol.Optional("amount"): vol.All(vol.Coerce(float), vol.Range(min=0, min_included=False)),
}

CREATE_POST_SCHEMA = {
    vol.Required("message"): cv.string,
    vol.Optional("title"): cv.string,
    vol.Optional("poll_options"): vol.All(cv.ensure_list, [cv.string]),
    vol.Optional("poll_question"): cv.string,
    vol.Optional("poll_multiple", default=False): cv.boolean,
    vol.Optional("poll_closes"): cv.datetime,
    vol.Optional("publish_at"): cv.datetime,
}


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_CREATE_TASK,
        entity_domain=TODO_DOMAIN,
        schema=CREATE_TASK_SCHEMA,
        func="async_create_task",
        supports_response=SupportsResponse.OPTIONAL,
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_UPDATE_TASK,
        entity_domain=TODO_DOMAIN,
        schema=UPDATE_TASK_SCHEMA,
        func="async_update_task",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_ADD_COMMENT,
        entity_domain=TODO_DOMAIN,
        schema=ADD_COMMENT_SCHEMA,
        func="async_add_comment",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_INCREMENT_COUNTER,
        entity_domain=NUMBER_DOMAIN,
        schema=STEP_COUNTER_SCHEMA,
        func="async_increment",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_DECREMENT_COUNTER,
        entity_domain=NUMBER_DOMAIN,
        schema=STEP_COUNTER_SCHEMA,
        func="async_decrement",
    )
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_CREATE_POST,
        entity_domain=NOTIFY_DOMAIN,
        schema=CREATE_POST_SCHEMA,
        func="async_create_post",
        supports_response=SupportsResponse.OPTIONAL,
    )
