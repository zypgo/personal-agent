"""Feishu bot OpenAPI calls, authenticated with a cached tenant access token."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import quote

import httpx

from personal_agent.channels.base import ChannelError

MAX_CARD_MESSAGE = 28_000
MAX_FILE_BYTES = 30 * 1024 * 1024


class FeishuRejected(ChannelError):
    """The platform explicitly rejected a request before delivery."""

    def __init__(self, code: int, *, retry_after: float | None = None) -> None:
        super().__init__(
            f"Feishu rejected the request ({code})",
            permanent=retry_after is None,
            retry_after=retry_after,
        )
        self.code = code


class FeishuUncertain(RuntimeError):
    """A request left the process and a delivery acknowledgement is unavailable."""


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class FeishuApi:
    def __init__(self, domain: str, app_id: str, secret: str) -> None:
        self.http = httpx.AsyncClient(base_url=f"https://{domain}", timeout=8.0, trust_env=False)
        self._credentials = {"app_id": app_id, "app_secret": secret}
        self._token = ""
        self._expires = 0.0
        self._auth_lock = asyncio.Lock()

    async def close(self) -> None:
        await self.http.aclose()

    async def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = await self.http.request(method, path, **kwargs)
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise ChannelError("Feishu endpoint is temporarily unreachable") from exc
        except httpx.HTTPError:
            raise FeishuUncertain("Feishu did not confirm the request") from None
        if response.status_code >= 500:
            raise FeishuUncertain(f"Feishu service error ({response.status_code})")
        if response.status_code == 429:
            raise FeishuRejected(429, retry_after=1.0)
        try:
            data = response.json()
        except ValueError:
            data = None
        if not isinstance(data, dict) or not isinstance(data.get("code"), int):
            if 400 <= response.status_code < 500:
                raise FeishuRejected(response.status_code)
            raise FeishuUncertain("Feishu returned an invalid response")
        code = data["code"]
        if code or not response.is_success:
            raise FeishuRejected(
                code or response.status_code, retry_after=1.0 if code == 99991400 else None
            )
        return data

    async def _authorize(self) -> str:
        async with self._auth_lock:
            if self._token and time.monotonic() < self._expires:
                return self._token
            data = await self._call(
                "POST", "/open-apis/auth/v3/tenant_access_token/internal", json=self._credentials
            )
            token, duration = data.get("tenant_access_token"), data.get("expire")
            if not isinstance(token, str) or not isinstance(duration, int):
                raise FeishuUncertain("Feishu did not return a tenant credential")
            self._token = token
            self._expires = time.monotonic() + max(0, duration - 60)
            return self._token

    async def request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        for attempt in range(2):
            token = await self._authorize()
            try:
                response = await self._call(
                    method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
                )
                result = response.get("data")
                return result if isinstance(result, dict) else {}
            except FeishuRejected as exc:
                if attempt or exc.code not in {401, 99991663, 99991668}:
                    raise
                if self._token == token:
                    self._expires = 0.0
        raise AssertionError("unreachable")

    async def endpoint(self) -> dict[str, Any]:
        result = await self._call(
            "POST",
            "/callback/ws/endpoint",
            headers={"locale": "zh"},
            json={
                "AppID": self._credentials["app_id"],
                "AppSecret": self._credentials["app_secret"],
            },
        )
        data = result.get("data")
        if not isinstance(data, dict):
            raise FeishuUncertain("Feishu did not return a WebSocket endpoint")
        return data

    async def send(self, owner: str, kind: str, content: dict[str, Any], *, uuid: str) -> str:
        response = await self.request(
            "POST",
            "/open-apis/im/v1/messages",
            params={"receive_id_type": "open_id"},
            json={"receive_id": owner, "msg_type": kind, "content": encode(content), "uuid": uuid},
        )
        message_id = response.get("message_id")
        if not isinstance(message_id, str) or not message_id.startswith("om_"):
            raise FeishuUncertain("Feishu did not confirm the message ID")
        return message_id

    async def create_card(self, spec: dict[str, Any]) -> str:
        response = await self.request(
            "POST", "/open-apis/cardkit/v1/cards", json={"type": "card_json", "data": encode(spec)}
        )
        card_id = response.get("card_id")
        if not isinstance(card_id, str) or not card_id.isascii() or not card_id.isdecimal():
            raise FeishuUncertain("Feishu did not return a card ID")
        return card_id

    async def stream_text(self, card_id: str, element: str, text: str, *, sequence: int) -> None:
        await self.request(
            "PUT",
            f"/open-apis/cardkit/v1/cards/{quote(card_id, safe='')}/elements/{element}/content",
            json={"content": text, "sequence": sequence},
        )

    async def end_stream(self, card_id: str, *, sequence: int) -> None:
        await self.request(
            "PATCH",
            f"/open-apis/cardkit/v1/cards/{quote(card_id, safe='')}/settings",
            json={"settings": encode({"streaming_mode": False}), "sequence": sequence},
        )

    async def replace_card(self, message_id: str, spec: dict[str, Any]) -> None:
        await self.request(
            "PATCH",
            f"/open-apis/im/v1/messages/{quote(message_id, safe='')}",
            json={"content": encode(spec)},
        )

    async def upload_file(self, data: bytes, name: str, mime: str) -> str:
        result = await self.request(
            "POST",
            "/open-apis/im/v1/files",
            data={"file_type": "stream", "file_name": name},
            files={"file": (name, data, mime)},
        )
        key = result.get("file_key")
        if not isinstance(key, str) or not key:
            raise FeishuUncertain("Feishu did not return a file key")
        return key

    async def resource(
        self, message_id: str, key: str, *, kind: str, limit: int
    ) -> tuple[bytes, str]:
        token = await self._authorize()
        async with self.http.stream(
            "GET",
            f"/open-apis/im/v1/messages/{quote(message_id, safe='')}/resources/{quote(key, safe='')}",
            params={"type": kind},
            headers={"Authorization": f"Bearer {token}"},
        ) as response:
            mime = response.headers.get("content-type", "").split(";")[0]
            if not response.is_success or mime == "application/json":
                raise ChannelError("Feishu could not download the attachment", permanent=True)
            result = bytearray()
            async for chunk in response.aiter_bytes():
                if len(result) + len(chunk) > limit:
                    raise ChannelError(
                        "Feishu attachment exceeded the configured limit", permanent=True
                    )
                result.extend(chunk)
            return bytes(result), mime
