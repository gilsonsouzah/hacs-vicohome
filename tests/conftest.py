"""Shared fixtures: a fake VicoHome account with two cameras."""

from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vicohome.const import CONF_REGION, DOMAIN

NOW = 1_800_000_000


def device(serial: str, name: str, **extra):
    return {
        "serialNumber": serial,
        "deviceName": name,
        "displayModelNo": "X83",
        "modelNo": "CG625D1-JS1",
        "userSn": f"SN-{serial}",
        "firmwareId": "1.19.900",
        "batteryLevel": 80,
        "signalStrength": -57,
        "isCharging": 0,
        "online": 1,
        **extra,
    }


TICKET = {
    "id": "4049588",
    "accessToken": "token",
    "groupId": "group",
    "role": "viewer",
    "traceId": "trace",
    "signalServer": "https://signal.example",
    "websocketPath": "/iot-channel/connect",
    "iceServer": [
        {"url": "turn:turn1.example:5349", "username": f"{NOW + 172800}:x", "credential": "c1"},
        {"url": "turn:turn2.example:5349", "username": f"{NOW + 172800}:x", "credential": "c2"},
    ],
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def client():
    """The VicoHome client every module builds, faked."""
    fake = AsyncMock()
    fake.devices.return_value = [device("cam1", "Garage"), device("cam2", "Porch")]
    fake.push_images.return_value = {
        "cam1": {"serialNumber": "cam1", "lastPushImageUrl": "https://img.example/cam1.jpg"}
    }
    fake.events.return_value = []
    fake.webrtc_ticket.return_value = TICKET
    with (
        patch("custom_components.vicohome.VicoHomeClient", return_value=fake),
        patch("custom_components.vicohome.config_flow.VicoHomeClient", return_value=fake),
    ):
        yield fake


@pytest.fixture
def entry():
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="user@example.com",
        title="user@example.com",
        data={"email": "user@example.com", "password": "secret", CONF_REGION: "US"},
    )
