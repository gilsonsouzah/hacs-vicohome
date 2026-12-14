"""Signaling for one live view of a camera.

The viewer's browser does the WebRTC itself, straight to the camera (or through a TURN relay);
this only relays the offer, the answer and the ICE candidates through Vico's signal server,
speaking the app's protocol: AUTH, JOIN_LIVE (which also wakes a sleeping camera), then one
compressed SDP offer.

An awake camera gets the offer at once. A sleeping one announces itself (PEER_IN) and again a
few seconds later in a burst; offers it gets before that burst are ignored or answered with
its LAN address only, so the offer waits for the burst to settle.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import aiohttp

from .sdp import compress_offer, decompress_answer

_LOGGER = logging.getLogger(__name__)

READY_TIMEOUT = 60
ANSWER_TIMEOUT = 15
# After a sleeping camera's first PEER_IN its second burst came ~4.7 s later in every test.
WAKE_BURST_WAIT = 8.0
WAKE_BURST_SETTLE = 0.5
HEARTBEAT = 15
# The camera's ICE agent rejects these candidate extensions, as the Android app knows.
STRIPPED_EXTENSIONS = {"raddr", "rport", "generation", "network-cost"}
SIGNAL_VERSION = "0.0.2"


class LiveError(Exception):
    """The camera could not be reached or hung up."""


def camera_candidate(candidate: str) -> str | None:
    """The viewer's candidate in the form the camera accepts, or None to drop it.

    The camera can't use IPv6 or mDNS (.local) addresses.
    """
    parts = candidate.split()
    if len(parts) < 8 or ":" in parts[4] or parts[4].endswith(".local"):
        return None
    kept, i = parts[:8], 8
    while i < len(parts):
        if parts[i] in STRIPPED_EXTENSIONS:
            i += 2
            continue
        kept.append(parts[i])
        i += 1
    return " ".join(kept)


def decode_payload(raw: Any) -> Any:
    """messagePayload comes as an object, or as JSON text, plain or base64 encoded."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except ValueError:
        pass
    try:
        return json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)))
    except ValueError:
        return raw


def camera_offer(offer_sdp: str) -> dict[str, Any]:
    """Compress the viewer's offer, claiming the audio it only receives is also sent.

    The camera only streams to a viewer that sends audio with an SSRC, but Home Assistant's
    player offers audio recvonly.
    """
    offer = compress_offer(offer_sdp)
    audio = offer.get("a")
    if audio and audio[1] == 2:
        offer["a"] = [audio[0], 1, [secrets.randbits(31), secrets.token_hex(8)]]
    return offer


def viewer_answer(answer: dict[str, Any], offered_audio_recvonly: bool) -> str:
    """Decompress the camera's answer, matching audio to what the viewer really offered."""
    audio = answer.get("a")
    if offered_audio_recvonly and audio and audio[1] == 1:
        answer = {**answer, "a": [audio[0], 3, *audio[2:]]}
    return decompress_answer(answer)


class LiveSession:
    """One viewer of one camera, over its own signal socket."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        serial: str,
        on_candidate: Callable[[str, str | None, int | None], None],
        on_hangup: Callable[[str], None],
    ) -> None:
        self._session = session
        self._serial = serial
        self._on_candidate = on_candidate
        self._on_hangup = on_hangup
        self._uid = ""
        self._session_id = ""
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader: asyncio.Task[None] | None = None
        self._waiters: dict[str, asyncio.Future[Any]] = {}
        self._pending_candidates: list[dict[str, Any]] | None = []
        self._peer_ins = 0
        self._ready_timer: asyncio.TimerHandle | None = None
        self._closed = False

    async def start(self, ticket: dict[str, Any], offer_sdp: str) -> str:
        """Wake the camera, send the viewer's offer and return the camera's answer."""
        self._uid = ticket["id"]
        self._session_id = f"Android-{self._uid}-{int(time.time() * 1000)}"
        host = urlparse(ticket["signalServer"]).hostname
        url = f"wss://{host}:{ticket.get('signalPort') or 443}{ticket['websocketPath']}"
        try:
            async with asyncio.timeout(10):
                self._ws = await self._session.ws_connect(url, heartbeat=HEARTBEAT)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise LiveError(f"signal server unreachable: {err}") from err
        if self._closed:
            await self._ws.close()
            raise LiveError("session closed")
        self._reader = asyncio.create_task(self._read())

        ready = self._wait("ready")
        await self._send(
            {
                "method": "AUTH",
                "accessToken": ticket["accessToken"],
                "version": "0.0.1",
                "id": self._uid,
                "clientType": "app",
                "status": "normal",
            }
        )
        await self._send(
            {
                "method": "JOIN_LIVE",
                "group": ticket.get("groupId") or self._serial,
                "role": ticket.get("role") or "viewer",
                "name": self._uid,
                "traceId": ticket.get("traceId") or f"trace-{int(time.time() * 1000)}",
                "traceparent": f"00-{os.urandom(16).hex()}-{os.urandom(8).hex()}-01",
                "recipientClientId": self._serial,
                "supportRtcConnectAcceleration": 1,
                "accessToken": ticket["accessToken"],
            }
        )
        await self._until(ready, READY_TIMEOUT, "camera did not wake up")

        offer = camera_offer(offer_sdp)
        answered = self._wait("answer")
        await self._transmit(
            "SDP_OFFER",
            {"type": "offer", "sdp": offer},
            viewerType="a4x_sdk",
            resolution="auto",
            sdpMode=0,
        )
        answer = await self._until(answered, ANSWER_TIMEOUT, "camera did not answer")

        pending, self._pending_candidates = self._pending_candidates or [], None
        for body in pending:
            await self._transmit("ICE_CANDIDATE", body)
        return viewer_answer(answer, offered_audio_recvonly=offer_sdp_audio_recvonly(offer_sdp))

    async def add_candidate(self, candidate: str, sdp_mid: str | None, index: int | None) -> None:
        """Forward one of the viewer's candidates; held back until the camera has answered."""
        if not (text := camera_candidate(candidate)):
            return
        body = {"candidate": text, "sdpMid": sdp_mid, "sdpMLineIndex": index}
        if self._pending_candidates is not None:
            self._pending_candidates.append(body)
        else:
            await self._transmit("ICE_CANDIDATE", body)

    async def close(self) -> None:
        self._closed = True
        if self._ready_timer:
            self._ready_timer.cancel()
        self._fail_waiters("session closed")
        if self._reader:
            self._reader.cancel()
        if self._ws:
            await self._ws.close()

    def _wait(self, name: str) -> asyncio.Future[Any]:
        self._waiters[name] = asyncio.get_running_loop().create_future()
        return self._waiters[name]

    def _resolve(self, name: str, value: Any = None) -> None:
        if (waiter := self._waiters.get(name)) and not waiter.done():
            waiter.set_result(value)

    def _ready_after(self, delay: float) -> None:
        if self._ready_timer:
            self._ready_timer.cancel()
        self._ready_timer = asyncio.get_running_loop().call_later(delay, self._resolve, "ready")

    def _fail_waiters(self, reason: str) -> None:
        for waiter in self._waiters.values():
            if not waiter.done():
                waiter.set_exception(LiveError(reason))

    async def _until(self, waiter: asyncio.Future[Any], timeout: int, message: str) -> Any:
        try:
            async with asyncio.timeout(timeout):
                return await waiter
        except TimeoutError as err:
            raise LiveError(message) from err

    async def _transmit(self, message_type: str, payload: Any, **extra: Any) -> None:
        await self._send(
            {
                "method": "TRANSMIT",
                "messageType": message_type,
                "messagePayload": payload,
                "recipientClientId": self._serial,
                "senderClientId": self._uid,
                "sessionId": self._session_id,
                "version": SIGNAL_VERSION,
                **extra,
            }
        )

    async def _send(self, message: dict[str, Any]) -> None:
        if self._ws is None or self._ws.closed:
            raise LiveError("signal socket closed")
        _LOGGER.debug(
            "%s -> %s %s", self._serial, message["method"], message.get("messageType", "")
        )
        await self._ws.send_str(json.dumps(message, separators=(",", ":")))

    async def _read(self) -> None:
        reason = "signal socket closed"
        try:
            async for msg in self._ws:
                if msg.type is not aiohttp.WSMsgType.TEXT:
                    continue
                if (ended := self._handle(json.loads(msg.data))) is not None:
                    reason = ended
                    break
        except (aiohttp.ClientError, ValueError) as err:
            reason = f"signal socket error: {err}"
        if not self._closed:
            self._fail_waiters(reason)
            self._on_hangup(reason)

    def _handle(self, msg: dict[str, Any]) -> str | None:
        """Act on one signal message; return a reason when the camera ended the session."""
        method, kind = msg.get("method"), msg.get("messageType")
        payload = decode_payload(msg.get("messagePayload"))
        _LOGGER.debug(
            "%s <- %s %s code=%s reason=%s %s",
            self._serial,
            method,
            kind or "",
            msg.get("code"),
            msg.get("reason"),
            payload.get("candidate", "") if isinstance(payload, dict) else "",
        )
        if method == "JOIN_LIVE_RESPONSE":
            # 0: camera awake; 1: the server is waking it up; 2: offline, it may still come.
            if msg.get("code") == 0:
                self._resolve("ready")
        elif method == "PEER_IN":
            self._peer_ins += 1
            self._ready_after(WAKE_BURST_WAIT if self._peer_ins == 1 else WAKE_BURST_SETTLE)
        elif method == "TRANSMIT" and kind == "SDP_ANSWER" and isinstance(payload, dict):
            if isinstance(sdp := payload.get("sdp"), dict):
                self._resolve("answer", sdp)
        elif method == "TRANSMIT" and kind == "ICE_CANDIDATE" and isinstance(payload, dict):
            if payload.get("candidate"):
                self._on_candidate(
                    payload["candidate"], payload.get("sdpMid"), payload.get("sdpMLineIndex")
                )
        elif method in ("PEER_OUT", "NEED_REAUTH"):
            return f"camera left ({method} {msg.get('reason')})"
        return None


def offer_sdp_audio_recvonly(offer_sdp: str) -> bool:
    audio = offer_sdp.split("m=audio", 1)
    return len(audio) == 2 and "a=recvonly" in audio[1].split("m=", 1)[0]
