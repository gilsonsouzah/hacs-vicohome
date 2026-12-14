"""Base entity: one Home Assistant device per camera."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import VicoHomeCoordinator


class VicoHomeEntity(CoordinatorEntity[VicoHomeCoordinator]):
    """An entity of one camera."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: VicoHomeCoordinator, serial: str, key: str | None) -> None:
        super().__init__(coordinator)
        self.serial = serial
        self._attr_unique_id = f"{serial}_{key}" if key else serial
        device = coordinator.data.devices[serial]
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            name=device.get("deviceName") or serial,
            manufacturer="VicoHome",
            model=device.get("displayModelNo"),
            model_id=device.get("modelNo"),
            serial_number=device.get("userSn"),
            sw_version=device.get("firmwareId"),
        )

    @property
    def device(self) -> dict[str, Any]:
        return self.coordinator.data.devices.get(self.serial, {})

    @property
    def available(self) -> bool:
        return super().available and self.serial in self.coordinator.data.devices


def add_entities_per_camera(
    coordinator: VicoHomeCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    entities_for: Callable[[str], list[Entity]],
) -> None:
    """Add a camera's entities now, and those of cameras added to the account later."""
    known: set[str] = set()

    @callback
    def add_new() -> None:
        new = coordinator.data.devices.keys() - known
        known.update(new)
        async_add_entities([entity for serial in new for entity in entities_for(serial)])

    add_new()
    coordinator.config_entry.async_on_unload(coordinator.async_add_listener(add_new))
