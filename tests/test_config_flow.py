"""Config, reauth and options flows."""

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.vicohome.api import VicoHomeAuthError, VicoHomeError
from custom_components.vicohome.const import DOMAIN

USER = {"email": "User@Example.com", "password": "secret", "region": "US"}


@pytest.fixture(autouse=True)
def no_setup():
    with patch("custom_components.vicohome.async_setup_entry", return_value=True):
        yield


async def test_user_creates_entry(hass: HomeAssistant, client):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER
    assert result["result"].options == {}
    assert result["result"].unique_id == "user@example.com"


async def test_user_sets_own_turn(hass: HomeAssistant, client):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER | {"turn_urls": "turn:203.0.113.1:3478"}
    )
    assert result["errors"] == {"turn_secret": "turn_secret_required"}
    client.login.assert_not_called()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        USER | {"turn_urls": " turn:192.0.2.1:3478  turn:203.0.113.1:3478", "turn_secret": "s"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER
    assert result["result"].options == {
        "turn_urls": "turn:192.0.2.1:3478 turn:203.0.113.1:3478",
        "turn_secret": "s",
    }


@pytest.mark.parametrize(
    ("error", "devices", "key"),
    [
        (VicoHomeAuthError("bad"), [], "invalid_auth"),
        (VicoHomeError("down"), [], "cannot_connect"),
        (None, [], "no_devices"),
    ],
)
async def test_user_errors(hass: HomeAssistant, client, error, devices, key):
    client.login.side_effect = error
    client.devices.return_value = devices
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": key}


async def test_already_configured(hass: HomeAssistant, client, entry):
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth_updates_password(hass: HomeAssistant, client, entry):
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": "new"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new"


async def test_options_validate_turn(hass: HomeAssistant, client, entry):
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"turn_urls": "stun:x:3478"}
    )
    assert result["errors"] == {"turn_urls": "invalid_turn_url"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"turn_urls": "turn:203.0.113.1:3478"}
    )
    assert result["errors"] == {"turn_secret": "turn_secret_required"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"turn_urls": "turn:203.0.113.1:3478", "turn_secret": "s"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {"turn_urls": "turn:203.0.113.1:3478", "turn_secret": "s"}
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert entry.options == {}
