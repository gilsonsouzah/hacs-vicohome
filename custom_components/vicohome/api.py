"""Minimal async client for the unofficial VicoHome cloud API."""

from __future__ import annotations

import time
from typing import Any

import aiohttp

# What the Android app sends as `app` in ticket and library requests (from vicolocal's notes).
APP_INFO = {
    "appName": "VicoHome",
    "appType": "Android",
    "bundle": "com.smartaddx.vicohome",
    "channelId": 1000,
    "tenantId": "vicoo",
    "version": 406000877,
    "versionName": "4.6.0",
}
# The server answers these when the token died, e.g. because the account logged in elsewhere.
AUTH_ERRORS = {-1024, -1025, -1026, -1027}
TIMEOUT = aiohttp.ClientTimeout(total=20)


class VicoHomeError(Exception):
    """The API or the network failed."""


class VicoHomeAuthError(VicoHomeError):
    """The credentials were rejected."""


class VicoHomeClient:
    """Talks to api-{us,eu}.vicohome.io with an account's email and password."""

    def __init__(
        self, session: aiohttp.ClientSession, api_url: str, email: str, password: str
    ) -> None:
        self.session = session
        self._api = api_url
        self._email = email
        self._password = password
        self._token: str | None = None

    async def login(self) -> None:
        body = {"email": self._email, "password": self._password, "loginType": 0}
        resp = await self._request("/account/login", body, auth=False)
        if resp.get("result") != 0:
            raise VicoHomeAuthError(resp.get("msg") or "login failed")
        self._token = resp["data"]["token"]["token"]

    async def devices(self) -> list[dict[str, Any]]:
        data = await self._post("/device/listuserdevices", {"language": "en", "countryNo": "US"})
        return (data or {}).get("list") or []

    async def push_images(self) -> dict[str, dict[str, Any]]:
        """Latest cloud snapshot per camera, keyed by serial. Does not wake the cameras."""
        body = {
            "app": APP_INFO,
            "countryNo": "US",
            "language": "en",
            "tenantId": APP_INFO["tenantId"],
        }
        return {
            img["serialNumber"]: img
            for img in await self._post("/device/devicePushImage", body) or []
        }

    async def events(self, since: int, limit: int = 20) -> list[dict[str, Any]]:
        body = {
            "app": APP_INFO,
            "countryNo": "US",
            "language": "en",
            "serialNumbers": [],
            "startTimestamp": since,
            "endTimestamp": int(time.time()),
            "from": 0,
            "to": limit,
        }
        return ((await self._post("/library/newselectlibrary", body)) or {}).get("list") or []

    async def webrtc_ticket(self, serial: str) -> dict[str, Any]:
        body = {
            "app": APP_INFO,
            "countryNo": "US",
            "language": "en",
            "serialNumber": serial,
            "supportUnlimitedWebsocket": True,
            "verifyDormancyStatus": True,
            "verify4GVIPStatus": True,
            "needWakeupDevice": False,
        }
        return await self._post("/device/getWebrtcTicket", body)

    async def _post(self, path: str, body: dict[str, Any]) -> Any:
        if self._token is None:
            await self.login()
        resp = await self._request(path, body)
        if resp.get("result") in AUTH_ERRORS:
            await self.login()
            resp = await self._request(path, body)
        if resp.get("result") != 0:
            raise VicoHomeError(f"{path}: {resp.get('result')} {resp.get('msg')}")
        return resp.get("data")

    async def _request(self, path: str, body: dict[str, Any], auth: bool = True) -> dict[str, Any]:
        headers = {"Authorization": self._token} if auth and self._token else {}
        try:
            async with self.session.post(
                self._api + path, json=body, headers=headers, timeout=TIMEOUT
            ) as resp:
                resp.raise_for_status()
                return await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise VicoHomeError(f"{path}: {err}") from err
