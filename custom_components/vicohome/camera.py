"""Camera entity: the cloud snapshot, plus live view over Home Assistant's native WebRTC."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import time

import aiohttp
from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    WebRTCAnswer,
    WebRTCCandidate,
    WebRTCClientConfiguration,
    WebRTCError,
    WebRTCSendMessage,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later
from webrtc_models import RTCConfiguration, RTCIceCandidateInit, RTCIceServer

from .api import VicoHomeError
from .const import (
    CONF_TURN_SECRET,
    CONF_TURN_URLS,
    LIVE_COOLDOWN,
    LIVE_MAX,
    TURN_CREDENTIAL_TTL,
)
from .coordinator import VicoHomeConfigEntry, VicoHomeCoordinator
from .entity import VicoHomeEntity, add_entities_per_camera
from .live import LiveError, LiveSession

_LOGGER = logging.getLogger(__name__)

IMAGE_TIMEOUT = aiohttp.ClientTimeout(total=15)
# The camera talks to the viewer over a data channel of this label.
DATA_CHANNEL = "dataChannel"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VicoHomeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    add_entities_per_camera(
        coordinator, async_add_entities, lambda serial: [VicoHomeCamera(coordinator, serial)]
    )


def turn_credentials(secret: str, now: float) -> tuple[str, str]:
    """coturn `use-auth-secret` (TURN REST API) credentials valid for TURN_CREDENTIAL_TTL."""
    username = f"{int(now + TURN_CREDENTIAL_TTL.total_seconds())}:homeassistant"
    digest = hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()
    return username, base64.b64encode(digest).decode()


class VicoHomeCamera(VicoHomeEntity, Camera):
    """One VicoHome camera; one live viewer at a time, so a battery camera isn't kept busy."""

    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: VicoHomeCoordinator, serial: str) -> None:
        VicoHomeEntity.__init__(self, coordinator, serial, None)
        Camera.__init__(self)
        self._image: bytes | None = None
        self._image_url: str | None = None
        self._live: tuple[str, LiveSession] | None = None
        self._cancel_time_limit: CALLBACK_TYPE | None = None
        self._last_wake = -LIVE_COOLDOWN.total_seconds()

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        url = (self.coordinator.data.images.get(self.serial) or {}).get("lastPushImageUrl")
        if url and url != self._image_url:
            try:
                session = async_get_clientsession(self.hass)
                async with session.get(url, timeout=IMAGE_TIMEOUT) as resp:
                    resp.raise_for_status()
                    self._image = await resp.read()
                    self._image_url = url
            except (aiohttp.ClientError, TimeoutError) as err:
                _LOGGER.debug("Snapshot download failed for %s: %s", self.serial, err)
        return self._image

    @callback
    def _async_get_webrtc_client_configuration(self) -> WebRTCClientConfiguration:
        options = self.coordinator.config_entry.options
        if urls := options.get(CONF_TURN_URLS):
            # The own relay replaces VicoHome's: theirs can't reach a camera that announces only
            # its LAN address, and Safari stops using TURN allocations it deems redundant.
            username, credential = turn_credentials(options[CONF_TURN_SECRET], time.time())
            servers = [RTCIceServer(urls=urls.split(), username=username, credential=credential)]
        else:
            servers = [
                RTCIceServer(
                    urls=s["url"], username=s.get("username"), credential=s.get("credential")
                )
                for s in self.coordinator.ice_servers
            ]
        return WebRTCClientConfiguration(
            configuration=RTCConfiguration(ice_servers=servers), data_channel=DATA_CHANNEL
        )

    async def async_handle_async_webrtc_offer(
        self, offer_sdp: str, session_id: str, send_message: WebRTCSendMessage
    ) -> None:
        wait = self._last_wake + LIVE_COOLDOWN.total_seconds() - time.monotonic()
        if self._live:
            send_message(WebRTCError("camera_busy", "Another live view of this camera is open"))
            return
        if wait > 0:
            send_message(WebRTCError("cooldown", f"Camera was just woken, retry in {wait:.0f} s"))
            return
        self._last_wake = time.monotonic()

        def on_candidate(candidate: str, sdp_mid: str | None, index: int | None) -> None:
            send_message(
                WebRTCCandidate(
                    RTCIceCandidateInit(candidate, sdp_mid=sdp_mid, sdp_m_line_index=index)
                )
            )

        live = LiveSession(
            async_get_clientsession(self.hass),
            self.serial,
            on_candidate,
            lambda reason: self._end(session_id, send_message, reason),
        )
        self._live = (session_id, live)
        try:
            ticket = await self.coordinator.async_live_ticket(self.serial)
            answer = await live.start(ticket, offer_sdp)
        except (VicoHomeError, LiveError) as err:
            self._end(session_id, send_message, str(err))
            return
        if self._live and self._live[0] == session_id:
            send_message(WebRTCAnswer(answer))
            self._cancel_time_limit = async_call_later(
                self.hass,
                LIVE_MAX,
                callback(
                    lambda _: self._end(session_id, send_message, "live view time limit reached")
                ),
            )

    async def async_on_webrtc_candidate(
        self, session_id: str, candidate: RTCIceCandidateInit
    ) -> None:
        if self._live and self._live[0] == session_id:
            await self._live[1].add_candidate(
                candidate.candidate, candidate.sdp_mid, candidate.sdp_m_line_index
            )

    @callback
    def close_webrtc_session(self, session_id: str) -> None:
        self._end(session_id, None, None)

    async def async_will_remove_from_hass(self) -> None:
        if self._live:
            self._end(self._live[0], None, None)
        await super().async_will_remove_from_hass()

    @callback
    def _end(
        self, session_id: str, send_message: WebRTCSendMessage | None, reason: str | None
    ) -> None:
        """Close the session once, telling the viewer why when it didn't leave by itself."""
        if not self._live or self._live[0] != session_id:
            return
        live, self._live = self._live[1], None
        if self._cancel_time_limit:
            self._cancel_time_limit()
            self._cancel_time_limit = None
        self.coordinator.config_entry.async_create_background_task(
            self.hass, live.close(), f"vicohome live close {self.serial}"
        )
        if send_message and reason:
            send_message(WebRTCError("live_ended", reason))
