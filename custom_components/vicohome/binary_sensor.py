"""Motion (from cloud events), charging and online state of each camera."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import MOTION_WINDOW
from .coordinator import VicoHomeConfigEntry, VicoHomeCoordinator, VicoHomeData
from .entity import VicoHomeEntity, add_entities_per_camera


@dataclass(frozen=True, kw_only=True)
class VicoHomeBinarySensorDescription(BinarySensorEntityDescription):
    is_on_fn: Callable[[VicoHomeData, str], bool | None]


def _recent_event(data: VicoHomeData, serial: str) -> bool:
    event = data.last_events.get(serial)
    return bool(event) and dt_util.utcnow().timestamp() - event["timestamp"] < (
        MOTION_WINDOW.total_seconds()
    )


def _charging(data: VicoHomeData, serial: str) -> bool | None:
    # 0 = on battery; 1 and 2 are the charging/plugged-in states.
    value = data.devices[serial].get("isCharging")
    return None if value is None else value != 0


BINARY_SENSORS = (
    VicoHomeBinarySensorDescription(
        key="motion",
        device_class=BinarySensorDeviceClass.MOTION,
        is_on_fn=_recent_event,
    ),
    VicoHomeBinarySensorDescription(
        key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        is_on_fn=_charging,
    ),
    VicoHomeBinarySensorDescription(
        key="online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda data, serial: bool(data.devices[serial].get("online")),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VicoHomeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    add_entities_per_camera(
        coordinator,
        async_add_entities,
        lambda serial: [VicoHomeBinarySensor(coordinator, serial, d) for d in BINARY_SENSORS],
    )


class VicoHomeBinarySensor(VicoHomeEntity, BinarySensorEntity):
    entity_description: VicoHomeBinarySensorDescription

    def __init__(
        self,
        coordinator: VicoHomeCoordinator,
        serial: str,
        description: VicoHomeBinarySensorDescription,
    ) -> None:
        super().__init__(coordinator, serial, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.is_on_fn(self.coordinator.data, self.serial)
