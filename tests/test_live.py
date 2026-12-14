"""The signaling and SDP rewrites that make the camera stream to Home Assistant's player."""

import asyncio
import base64
import json
from unittest.mock import AsyncMock

import aiohttp

from custom_components.vicohome import live as live_module
from custom_components.vicohome.live import (
    LiveSession,
    camera_candidate,
    camera_offer,
    viewer_answer,
)

from .conftest import TICKET

# What Chrome offers for HA's player: data channel, audio and video recvonly.
HA_OFFER = "\r\n".join(
    [
        "v=0",
        "o=- 4611731400430051336 2 IN IP4 127.0.0.1",
        "s=-",
        "t=0 0",
        "a=group:BUNDLE 0 1 2",
        "m=audio 9 UDP/TLS/RTP/SAVPF 111 0 8",
        "c=IN IP4 0.0.0.0",
        "a=ice-ufrag:abcd",
        "a=ice-pwd:aaaaaaaaaaaaaaaaaaaaaaaa",
        "a=fingerprint:sha-256 " + ":".join(["AB"] * 32),
        "a=setup:actpass",
        "a=mid:0",
        "a=recvonly",
        "a=rtcp-mux",
        "a=rtpmap:111 opus/48000/2",
        "a=rtpmap:0 PCMU/8000",
        "a=rtpmap:8 PCMA/8000",
        "m=video 9 UDP/TLS/RTP/SAVPF 96 97 98 99",
        "c=IN IP4 0.0.0.0",
        "a=mid:1",
        "a=recvonly",
        "a=rtcp-mux",
        "a=rtpmap:96 H264/90000",
        "a=rtcp-fb:96 nack",
        "a=rtcp-fb:96 nack pli",
        "a=fmtp:96 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f",
        "a=rtpmap:97 rtx/90000",
        "a=fmtp:97 apt=96",
        "a=rtpmap:98 H264/90000",
        "a=rtcp-fb:98 nack",
        "a=fmtp:98 level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64001f",
        "a=rtpmap:99 rtx/90000",
        "a=fmtp:99 apt=98",
        "m=application 9 UDP/DTLS/SCTP webrtc-datachannel",
        "c=IN IP4 0.0.0.0",
        "a=mid:2",
        "a=sctp-port:5000",
        "a=max-message-size:262144",
        "",
    ]
)
# The shape of an X83 compact answer (keys shortened by the camera; values made up).
CAMERA_ANSWER = {
    "t": "answer",
    "sid": "123456789",
    "sv": 2,
    "ice": ["wxyz", "bbbbbbbbbbbbbbbbbbbbbbbb"],
    "fp": "q6urq6urq6urq6urq6urq6urq6urq6urq6urq6urq6s=",
    "a": [0, 1, [111111111, "cnamecnamecname1"], "Stream-1", "AudioTrack-1"],
    "acp": [[0, 2, 1]],
    "vcp": [[51, 2, 3, 52], [120, 1, 3, 121, "64001f"]],
    "v": [[1, 3, [222222222, 333333333], "Stream-1", "VideoTrack-2", "cnamecnamecname1"]],
    "dc": [2, 5000, 0],
}


def test_candidates_reach_the_camera_stripped():
    srflx = (
        "candidate:1 1 udp 1677729535 203.0.113.5 64227 typ srflx raddr 0.0.0.0 rport 0 "
        "generation 0 ufrag MdO+ network-cost 999"
    )
    assert camera_candidate(srflx) == (
        "candidate:1 1 udp 1677729535 203.0.113.5 64227 typ srflx ufrag MdO+"
    )
    assert camera_candidate("candidate:2 1 udp 2113937151 abc-1.local 64227 typ host") is None
    assert camera_candidate("candidate:3 1 udp 2113937151 2001:db8::1 64227 typ host") is None
    assert camera_candidate("") is None


def test_offer_claims_audio_the_player_only_receives():
    offer = camera_offer(HA_OFFER)
    mid, direction, (ssrc, cname) = offer["a"]
    assert (mid, direction) == (0, 1)
    assert 0 < ssrc < 2**31 and cname
    assert offer["v"] == [[1, 2]]
    assert offer["dc"] == [2, 5000, 262144]
    assert [row[1] for row in offer["vcp"]] == [1, 1]


def test_answer_matches_the_player_offer():
    sdp = viewer_answer(CAMERA_ANSWER, offered_audio_recvonly=True)
    sections = sdp.split("\r\nm=")[1:]
    assert [s.split()[0] for s in sections] == ["audio", "video", "application"]
    assert "a=mid:0" in sections[0] and "a=sendonly" in sections[0]
    assert "a=mid:1" in sections[1] and "a=sendonly" in sections[1]
    assert "a=rtpmap:120 H264/90000" in sections[1]
    assert "a=group:BUNDLE 0 1 2" in sdp
    assert viewer_answer(CAMERA_ANSWER, offered_audio_recvonly=False).count("a=sendrecv") == 1


class FakeSignal:
    """The signal server as the tests saw it with a sleeping camera."""

    def __init__(self):
        self.sent: list[dict] = []
        self.peer_ins = 0
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send_str(self, data):
        msg = json.loads(data)
        self.sent.append(msg)
        method, kind = msg.get("method"), msg.get("messageType")
        if method == "JOIN_LIVE":
            self.push({"method": "JOIN_LIVE_RESPONSE", "code": 1})
            self.push({"method": "WEBRTC_CONFIG", "iceServers": []})
            self.push({"method": "PEER_IN", "reason": 11})
            # The wake-up burst: the camera only answers usefully after it.
            asyncio.get_running_loop().call_later(0.2, self.push, {"method": "PEER_IN"})
            asyncio.get_running_loop().call_later(0.21, self.push, {"method": "PEER_IN"})
        elif kind == "SDP_OFFER":
            self.offered_after_peer_ins = self.peer_ins
            # The camera sends its answer base64 encoded at times, unpadded.
            answer = json.dumps({"type": "answer", "sdp": CAMERA_ANSWER}).encode()
            payload = base64.b64encode(answer).decode().rstrip("=")
            self.push(
                {"method": "TRANSMIT", "messageType": "SDP_ANSWER", "messagePayload": payload}
            )
            cand = {"candidate": "candidate:0 1 udp 1 198.51.100.7 1 typ srflx", "sdpMid": "0"}
            self.push(
                {"method": "TRANSMIT", "messageType": "ICE_CANDIDATE", "messagePayload": cand}
            )

    def push(self, msg):
        self.peer_ins += msg.get("method") == "PEER_IN"
        self.inbox.put_nowait(
            type("Msg", (), {"type": aiohttp.WSMsgType.TEXT, "data": json.dumps(msg)})
        )

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.inbox.get()
        if msg is None:
            raise StopAsyncIteration
        return msg

    async def close(self):
        self.closed = True
        self.inbox.put_nowait(None)


async def test_session_offers_after_the_wake_burst_and_relays_candidates(monkeypatch):
    monkeypatch.setattr(live_module, "WAKE_BURST_WAIT", 1.0)
    monkeypatch.setattr(live_module, "WAKE_BURST_SETTLE", 0.05)
    signal = FakeSignal()
    session = AsyncMock()
    session.ws_connect.return_value = signal
    camera_candidates, hangups = [], []
    live = LiveSession(session, "cam1", lambda *c: camera_candidates.append(c), hangups.append)

    viewer_cand = "candidate:9 1 udp 1677729535 203.0.113.5 5000 typ srflx raddr 0.0.0.0 rport 0"
    start = asyncio.create_task(live.start(TICKET, HA_OFFER))
    await asyncio.sleep(0)
    await live.add_candidate(viewer_cand, "0", 0)  # before the answer: held back
    answer = await asyncio.wait_for(start, 5)

    assert signal.offered_after_peer_ins == 3
    methods = [m.get("messageType") or m["method"] for m in signal.sent]
    assert methods == ["AUTH", "JOIN_LIVE", "SDP_OFFER", "ICE_CANDIDATE"]
    assert signal.sent[2]["messagePayload"]["sdp"]["a"][1] == 1
    assert signal.sent[3]["messagePayload"]["candidate"].endswith("typ srflx")
    assert "a=sendonly" in answer
    await asyncio.sleep(0)
    assert camera_candidates == [("candidate:0 1 udp 1 198.51.100.7 1 typ srflx", "0", None)]

    signal.push({"method": "PEER_OUT", "reason": 1})
    await asyncio.sleep(0.01)
    assert hangups == ["camera left (PEER_OUT 1)"]
    session.ws_connect.assert_awaited_once_with(
        "wss://signal.example:443/iot-channel/connect", heartbeat=15
    )
    await live.close()
    assert signal.closed
