"""Battery, Wi-Fi signal and last cloud event of each camera."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, SIGNAL_STRENGTH_DECIBELS_MILLIWATT, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .coordinator import VicoHomeConfigEntry, VicoHomeCoordinator, VicoHomeData
from .entity import VicoHomeEntity, add_entities_per_camera


@dataclass(frozen=True, kw_only=True)
class VicoHomeSensorDescription(SensorEntityDescription):
    value_fn: Callable[[VicoHomeData, str], StateType | datetime]


def _last_event(data: VicoHomeData, serial: str) -> datetime | None:
    event = data.last_events.get(serial)
    return dt_util.utc_from_timestamp(event["timestamp"]) if event else None


SENSORS = (
    VicoHomeSensorDescription(
        key="battery",
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data, serial: data.devices[serial].get("batteryLevel"),
    ),
    VicoHomeSensorDescription(
        key="signal_strength",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data, serial: data.devices[serial].get("signalStrength"),
    ),
    VicoHomeSensorDescription(
        key="last_event",
        translation_key="last_event",
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=_last_event,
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
        lambda serial: [VicoHomeSensor(coordinator, serial, d) for d in SENSORS],
    )


class VicoHomeSensor(VicoHomeEntity, SensorEntity):
    entity_description: VicoHomeSensorDescription

    def __init__(
        self,
        coordinator: VicoHomeCoordinator,
        serial: str,
        description: VicoHomeSensorDescription,
    ) -> None:
        super().__init__(coordinator, serial, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator.data, self.serial)
