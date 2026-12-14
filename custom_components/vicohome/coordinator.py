"""Polls the VicoHome cloud for every camera on the account."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import VicoHomeAuthError, VicoHomeClient, VicoHomeError
from .const import DOMAIN, EVENT_LOOKBACK, SCAN_INTERVAL

_LOGGER = logging.getLogger(__name__)

# Renew Vico's TURN credentials (valid ~48 h) this long before they expire.
ICE_RENEW_MARGIN = 3600


@dataclass
class VicoHomeData:
    """Cloud state, every dict keyed by camera serial."""

    devices: dict[str, dict[str, Any]]
    images: dict[str, dict[str, Any]] = field(default_factory=dict)
    last_events: dict[str, dict[str, Any]] = field(default_factory=dict)


type VicoHomeConfigEntry = ConfigEntry[VicoHomeCoordinator]


class VicoHomeCoordinator(DataUpdateCoordinator[VicoHomeData]):
    """One poll per account covers all of its cameras."""

    config_entry: VicoHomeConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: VicoHomeConfigEntry, client: VicoHomeClient
    ) -> None:
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=SCAN_INTERVAL
        )
        self.client = client
        # Vico's TURN servers from the latest live ticket, for viewers outside the camera's LAN.
        self.ice_servers: list[dict[str, Any]] = []
        self._ice_expires = 0.0

    async def async_live_ticket(self, serial: str) -> dict[str, Any]:
        """A fresh live ticket for the camera; its TURN servers are kept for the next viewers."""
        ticket = await self.client.webrtc_ticket(serial)
        servers = [s for s in ticket.get("iceServer") or [] if s.get("url")]
        if servers:
            self.ice_servers = servers
            # TURN REST usernames start with their expiry time.
            prefix = str(servers[0].get("username", "")).split(":")[0]
            self._ice_expires = int(prefix) if prefix.isdigit() else time.time() + ICE_RENEW_MARGIN
        return ticket

    async def _async_update_data(self) -> VicoHomeData:
        since = int((dt_util.utcnow() - EVENT_LOOKBACK).timestamp())
        try:
            devices = await self.client.devices()
            images = await self.client.push_images()
            events = await self.client.events(since)
        except VicoHomeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except VicoHomeError as err:
            raise UpdateFailed(str(err)) from err

        if devices and time.time() > self._ice_expires - ICE_RENEW_MARGIN:
            # A ticket doesn't wake the camera (needWakeupDevice is False).
            try:
                await self.async_live_ticket(devices[0]["serialNumber"])
            except VicoHomeError as err:
                _LOGGER.warning("Could not renew VicoHome TURN servers: %s", err)

        # The event page is shared by all cameras, so a busy one can push another's latest
        # event off it: keep what earlier polls saw.
        last_events = dict(self.data.last_events) if self.data else {}
        for event in events:
            serial = event.get("serialNumber")
            known = last_events.get(serial)
            if serial and (known is None or event["timestamp"] > known["timestamp"]):
                last_events[serial] = event

        return VicoHomeData(
            devices={d["serialNumber"]: d for d in devices},
            images=images,
            last_events=last_events,
        )
