"""Setup with several cameras, cameras added later, and the live view over HA's WebSocket."""

from unittest.mock import AsyncMock, patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.vicohome.camera import turn_credentials
from custom_components.vicohome.const import LIVE_MAX, SCAN_INTERVAL
from custom_components.vicohome.live import LiveError

from .conftest import device


async def setup(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_every_camera_gets_a_device(hass: HomeAssistant, client, entry):
    client.events.return_value = [
        {"serialNumber": "cam2", "timestamp": 100},
        {"serialNumber": "cam2", "timestamp": 200},
    ]
    await setup(hass, entry)
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert sorted(d.name for d in devices) == ["Garage", "Porch"]
    assert hass.states.get("camera.garage") is not None
    assert hass.states.get("sensor.porch_battery").state == "80"
    assert hass.states.get("binary_sensor.porch_charging").state == "off"
    assert hass.states.get("sensor.porch_last_event").state == "1970-01-01T00:03:20+00:00"
    assert hass.states.get("sensor.garage_last_event").state == "unknown"


async def test_camera_added_to_the_account_appears(
    hass: HomeAssistant, client, entry, freezer: FrozenDateTimeFactory
):
    await setup(hass, entry)
    client.devices.return_value = [*client.devices.return_value, device("cam3", "Garagem")]
    freezer.tick(SCAN_INTERVAL)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass.states.get("camera.garagem") is not None
    assert hass.states.get("sensor.garagem_battery").state == "80"


async def test_client_config_turn_servers(hass: HomeAssistant, client, entry, hass_ws_client):
    entry.add_to_hass(hass)
    await setup(hass, entry)
    ws = await hass_ws_client(hass)

    async def turn_urls():
        await ws.send_json_auto_id(
            {"type": "camera/webrtc/get_client_config", "entity_id": "camera.garage"}
        )
        config = (await ws.receive_json())["result"]
        assert config["dataChannel"] == "dataChannel"
        urls = [s["urls"] for s in config["configuration"]["iceServers"]]
        return [u for u in urls if "turn" in str(u)]

    assert await turn_urls() == ["turn:turn1.example:5349", "turn:turn2.example:5349"]
    hass.config_entries.async_update_entry(
        entry, options={"turn_urls": "turn:203.0.113.1:3478", "turn_secret": "s3cret"}
    )
    assert await turn_urls() == [["turn:203.0.113.1:3478"]]


def test_turn_credentials_follow_coturn_rest_api():
    username, credential = turn_credentials("s3cret", 1_000)
    assert username == "44200:homeassistant"
    # base64(hmac_sha1(secret, username)); the same formula's output was accepted by coturn.
    assert credential == "TjKBgAKb+99gMlGE5j+R2jlYtQo="


class FakeLive:
    instances: list["FakeLive"] = []

    def __init__(self, session, serial, on_candidate, on_hangup):
        self.on_candidate, self.on_hangup = on_candidate, on_hangup
        self.candidates, self.closed = [], False
        self.start = AsyncMock(return_value="v=0\r\nanswer\r\n")
        FakeLive.instances.append(self)

    async def add_candidate(self, *candidate):
        self.candidates.append(candidate)

    async def close(self):
        self.closed = True


async def offer(ws, entity_id="camera.garage"):
    await ws.send_json_auto_id(
        {"type": "camera/webrtc/offer", "entity_id": entity_id, "offer": "v=0\r\n"}
    )
    assert (await ws.receive_json())["success"]
    session = (await ws.receive_json())["event"]
    assert session["type"] == "session"
    return session["session_id"]


async def test_live_view_answers_and_relays(hass: HomeAssistant, client, entry, hass_ws_client):
    FakeLive.instances.clear()
    with patch("custom_components.vicohome.camera.LiveSession", FakeLive):
        await setup(hass, entry)
        ws = await hass_ws_client(hass)
        session_id = await offer(ws)
        assert (await ws.receive_json())["event"] == {
            "type": "answer",
            "answer": "v=0\r\nanswer\r\n",
        }
        live = FakeLive.instances[0]
        live.start.assert_awaited_once()
        assert live.start.await_args.args[0]["accessToken"] == "token"

        await ws.send_json_auto_id(
            {
                "type": "camera/webrtc/candidate",
                "entity_id": "camera.garage",
                "session_id": session_id,
                "candidate": {
                    "candidate": "candidate:1 1 udp 1 203.0.113.5 1 typ srflx",
                    "sdpMLineIndex": 0,
                },
            }
        )
        assert (await ws.receive_json())["success"]
        assert live.candidates == [("candidate:1 1 udp 1 203.0.113.5 1 typ srflx", None, 0)]

        live.on_candidate("candidate:0 1 udp 1 198.51.100.7 1 typ srflx", "0", 0)
        event = (await ws.receive_json())["event"]
        assert event["type"] == "candidate" and event["candidate"]["sdpMid"] == "0"

        # A second viewer of the same camera is turned away; the other camera is free.
        other = await hass_ws_client(hass)
        await offer(other)
        assert (await other.receive_json())["event"]["code"] == "camera_busy"
        await offer(other, "camera.porch")
        assert (await other.receive_json())["event"]["type"] == "answer"

        live.on_hangup("camera left (PEER_OUT 1)")
        event = (await ws.receive_json())["event"]
        assert event == {
            "type": "error",
            "code": "live_ended",
            "message": "camera left (PEER_OUT 1)",
        }
        await hass.async_block_till_done()
        assert live.closed


async def test_live_view_time_limit(hass: HomeAssistant, client, entry, hass_ws_client):
    FakeLive.instances.clear()
    with patch("custom_components.vicohome.camera.LiveSession", FakeLive):
        await setup(hass, entry)
        ws = await hass_ws_client(hass)
        await offer(ws)
        assert (await ws.receive_json())["event"]["type"] == "answer"

        async_fire_time_changed(hass, dt_util.utcnow() + LIVE_MAX)
        event = (await ws.receive_json(timeout=1))["event"]
        assert event == {
            "type": "error",
            "code": "live_ended",
            "message": "live view time limit reached",
        }
        await hass.async_block_till_done()
        assert FakeLive.instances[0].closed


class SleepyLive(FakeLive):
    def __init__(self, *args):
        super().__init__(*args)
        self.start = AsyncMock(side_effect=LiveError("camera did not wake up"))


async def test_live_view_failure_and_cooldown(hass: HomeAssistant, client, entry, hass_ws_client):
    FakeLive.instances.clear()
    with patch("custom_components.vicohome.camera.LiveSession", SleepyLive):
        await setup(hass, entry)
        ws = await hass_ws_client(hass)
        await offer(ws)
        event = (await ws.receive_json())["event"]
        assert event == {"type": "error", "code": "live_ended", "message": "camera did not wake up"}
        await hass.async_block_till_done()
        assert FakeLive.instances[0].closed

        await offer(ws)
        assert (await ws.receive_json())["event"]["code"] == "cooldown"
        assert len(FakeLive.instances) == 1
