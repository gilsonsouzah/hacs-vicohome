"""Config flow: a VicoHome account, plus an optional own TURN server for the live view."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import VicoHomeAuthError, VicoHomeClient, VicoHomeError
from .const import CONF_REGION, CONF_TURN_SECRET, CONF_TURN_URLS, DOMAIN, REGIONS
from .coordinator import VicoHomeConfigEntry

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
TURN_FIELDS = {
    vol.Optional(CONF_TURN_URLS): str,
    vol.Optional(CONF_TURN_SECRET): PASSWORD,
}


def turn_options(user_input: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Validate the own TURN fields; return (entry options, form errors)."""
    urls = user_input.get(CONF_TURN_URLS, "").split()
    if any(not url.startswith(("turn:", "turns:")) for url in urls):
        return {}, {CONF_TURN_URLS: "invalid_turn_url"}
    if not urls:
        return {}, {}
    if not (secret := user_input.get(CONF_TURN_SECRET)):
        return {}, {CONF_TURN_SECRET: "turn_secret_required"}
    return {CONF_TURN_URLS: " ".join(urls), CONF_TURN_SECRET: secret}, {}


class VicoHomeConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_EMAIL].lower())
            self._abort_if_unique_id_configured()
            turn, errors = turn_options(user_input)
            if not errors:
                account = {key: user_input[key] for key in (CONF_EMAIL, CONF_PASSWORD, CONF_REGION)}
                if not (error := await self._check(account)):
                    return self.async_create_entry(
                        title=user_input[CONF_EMAIL], data=account, options=turn
                    )
                errors["base"] = error
        schema = vol.Schema(
            {
                vol.Required(CONF_EMAIL): str,
                vol.Required(CONF_PASSWORD): PASSWORD,
                vol.Required(CONF_REGION, default="US"): vol.In(list(REGIONS)),
                **TURN_FIELDS,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {**entry.data, **user_input}
            if not (error := await self._check(data)):
                return self.async_update_reload_and_abort(entry, data=data)
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD}),
            description_placeholders={"email": entry.data[CONF_EMAIL]},
            errors=errors,
        )

    async def _check(self, data: Mapping[str, Any]) -> str | None:
        """Log in and list the cameras; return an error key on failure."""
        client = VicoHomeClient(
            async_get_clientsession(self.hass),
            REGIONS[data[CONF_REGION]],
            data[CONF_EMAIL],
            data[CONF_PASSWORD],
        )
        try:
            await client.login()
            devices = await client.devices()
        except VicoHomeAuthError:
            return "invalid_auth"
        except VicoHomeError:
            return "cannot_connect"
        return None if devices else "no_devices"

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: VicoHomeConfigEntry) -> OptionsFlow:
        return VicoHomeOptionsFlow()


class VicoHomeOptionsFlow(OptionsFlow):
    """Edit the own TURN server (coturn `use-auth-secret`), used instead of VicoHome's."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            turn, errors = turn_options(user_input)
            if not errors:
                return self.async_create_entry(data=turn)
        schema = vol.Schema(TURN_FIELDS)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or self.config_entry.options
            ),
            errors=errors,
        )
