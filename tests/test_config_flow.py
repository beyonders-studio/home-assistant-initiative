"""Tests for the config and options flows."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_API_KEY, CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.initiative.api import (
    InitiativeAuthError,
    InitiativeConnectionError,
    InitiativeForbiddenError,
    InitiativeNotFoundError,
)
from custom_components.initiative.const import (
    CONF_CALENDARS,
    CONF_COMMUNITIES,
    CONF_COUNTER_GROUPS,
    CONF_MY_TASKS_CALENDAR,
    CONF_POST_BOARDS,
    CONF_PROJECTS,
    CONF_PUSH,
    CONF_SCAN_INTERVAL,
    CONF_USER_ID,
    DOMAIN,
)

from .conftest import API_KEY, COMMUNITIES, GROUP_KIND, URL, setup_integration


@pytest.fixture(autouse=True)
def no_setup() -> None:
    """Keep the flows from setting the entry up."""
    with patch("custom_components.initiative.async_setup_entry", return_value=True):
        yield


async def test_full_flow(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """Server and key, then communities, then what to sync."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    # Initiative's cloud is offered.
    url_field = next(k for k in result["data_schema"].schema if k == CONF_URL)
    assert url_field.description == {"suggested_value": "https://initiativetasks.com"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "initiative.example.com/", CONF_API_KEY: f" {API_KEY} "}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "communities"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_COMMUNITIES: ["1"]}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "sync"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_CALENDARS: ["1:20"],
            CONF_PROJECTS: ["1:10"],
            CONF_COUNTER_GROUPS: ["1:30"],
            CONF_POST_BOARDS: ["1:3"],
            CONF_PUSH: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "ada @ initiative.example.com"
    assert result["data"] == {CONF_URL: URL, CONF_API_KEY: API_KEY, CONF_USER_ID: 7}
    assert result["options"] == {
        CONF_COMMUNITIES: [1],
        CONF_CALENDARS: ["1:20"],
        CONF_PROJECTS: ["1:10"],
        CONF_COUNTER_GROUPS: ["1:30"],
        CONF_POST_BOARDS: ["1:3"],
        CONF_MY_TASKS_CALENDAR: True,
        CONF_PUSH: True,
        CONF_SCAN_INTERVAL: 5,
    }
    assert result["result"].unique_id == f"{URL}#7"


async def test_one_community_skips_choosing(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """With one community there is nothing to choose."""
    mock_client.communities.return_value = COMMUNITIES[:1]
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
    )
    assert result["step_id"] == "sync"
    # Labels name no community when there is one.
    schema = result["data_schema"].schema
    projects = next(v for k, v in schema.items() if k == CONF_PROJECTS)
    assert projects.config["options"] == [{"value": "1:10", "label": "House › Chores"}]
    # A counter group is named by its initiative too, read from the projects.
    groups = next(v for k, v in schema.items() if k == CONF_COUNTER_GROUPS)
    assert groups.config["options"] == [{"value": "1:30", "label": "House › Scores"}]
    mock_client.plugin_tool_rows.assert_awaited_once_with(1, GROUP_KIND, initiative_id=3)
    # Only the boards the account may post to.
    boards = next(v for k, v in schema.items() if k == CONF_POST_BOARDS)
    assert boards.config["options"] == [{"value": "1:3", "label": "House"}]


async def test_no_counters_plugin(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """A community without the Counters plug-in offers no counter groups."""
    mock_client.communities.return_value = COMMUNITIES[:1]
    mock_client.tool_counts.return_value = {"projects": {3: 1}}
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
    )
    groups = next(v for k, v in result["data_schema"].schema.items() if k == CONF_COUNTER_GROUPS)
    assert groups.config["options"] == []
    mock_client.plugin_tool_rows.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (InitiativeAuthError(), "invalid_auth"),
        (InitiativeForbiddenError(code="COMMUNITY_API_KEYS_REFUSED"), "key_refused"),
        (InitiativeNotFoundError(), "not_initiative"),
        (InitiativeConnectionError(), "cannot_connect"),
    ],
)
async def test_user_errors(
    hass: HomeAssistant, mock_client: AsyncMock, error: Exception, reason: str
) -> None:
    """A refusal shows on the form, and the form can be sent again."""
    mock_client.me.side_effect = error
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": reason}

    mock_client.me.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
    )
    assert result["step_id"] == "communities"


async def test_already_configured(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """The same account on the same server is set up once."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_no_communities(hass: HomeAssistant, mock_client: AsyncMock) -> None:
    """An account in no community has nothing to sync."""
    mock_client.communities.return_value = []
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: URL, CONF_API_KEY: API_KEY}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_communities"


async def test_reauth(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """A new key for the same account replaces the old one."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    mock_client.me.return_value = {"id": 8, "username": "bob"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "ppk_other"}
    )
    assert result["errors"] == {"base": "wrong_account"}

    mock_client.me.return_value = {"id": 7, "username": "ada"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_KEY: "ppk_new"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_API_KEY] == "ppk_new"


async def test_reconfigure(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """The server's address can change for the same account."""
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    mock_client.url = "https://tasks.example.org"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_URL: "https://tasks.example.org", CONF_API_KEY: "ppk_new"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert config_entry.data[CONF_URL] == "https://tasks.example.org"
    assert config_entry.unique_id == "https://tasks.example.org#7"


async def test_options_flow(
    hass: HomeAssistant, mock_client: AsyncMock, config_entry: MockConfigEntry
) -> None:
    """Communities and settings, then calendars and projects."""
    await setup_integration(hass, config_entry)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    assert result["step_id"] == "settings"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_COMMUNITIES: ["1", "2"],
            CONF_MY_TASKS_CALENDAR: False,
            CONF_PUSH: False,
            CONF_SCAN_INTERVAL: 10,
        },
    )
    assert result["step_id"] == "sync"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_CALENDARS: [],
            CONF_PROJECTS: ["1:10", "2:10"],
            CONF_COUNTER_GROUPS: ["2:30"],
            CONF_POST_BOARDS: ["2:3"],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options[CONF_COMMUNITIES] == [1, 2]
    assert config_entry.options[CONF_PROJECTS] == ["1:10", "2:10"]
    assert config_entry.options[CONF_CALENDARS] == []
    assert config_entry.options[CONF_COUNTER_GROUPS] == ["2:30"]
    assert config_entry.options[CONF_POST_BOARDS] == ["2:3"]
    assert config_entry.options[CONF_SCAN_INTERVAL] == 10
    assert config_entry.options[CONF_MY_TASKS_CALENDAR] is False
