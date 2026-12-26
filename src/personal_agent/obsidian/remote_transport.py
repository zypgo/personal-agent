"""One bounded, authenticated exchange with an Obsidian Local REST API gateway.

一次用户操作共用一个限时、限量的 Obsidian Local REST API 网关连接池。
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from personal_agent.obsidian.cloud import CloudError, Guard, check_guard, validate_path
from personal_agent.security.ssrf import Blocked, GuardedTransport, NetPolicy, check_url

DEADLINE_S = 12.0
NOTE_BYTES = 256 * 1024
MAX_BYTES = 2 * 1024 * 1024
MAX_REQUESTS = 40
_VERSION = re.compile(r"5\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})")
_STRONG_TAG = re.compile(r'"[A-Za-z0-9._:+/-]{1,128}"')
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_ATTACHMENT = re.compile(r'attachment;\s*filename="([^"]+)"', re.I)


def https_origin(raw: str) -> httpx.URL | None:
    """Validate the origin without DNS. The transport checks every DNS answer on connect.

    配置检查不解析域名，实际连接时由传输层检查全部解析结果。
    """
    if not raw or len(raw) > 512 or raw != raw.strip() or any(c in raw for c in "?#%\\@"):
        return None
    try:
        url = check_url(raw)
        parts = urlsplit(raw)
        host = url.raw_host.decode("ascii")
        if url.scheme != "https" or parts.path not in ("", "/") or parts.netloc.endswith(":"):
            return None
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            suffix = host.rsplit(".", 1)[-1]
            if (
                "." not in host
                or len(host) > 253
                or url.host == "metadata.goog"
                or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))
                or not all(_LABEL.fullmatch(s) for s in host.split("."))
                or (not suffix.isalpha() and not suffix.startswith("xn--"))
            ):
                return None
        else:
            if NetPolicy().check(host, address):
                return None
        return url.copy_with(path="/")
    except (Blocked, ValueError, httpx.InvalidURL):
        return None


def _unique_fields(fields: list[tuple[str, Any]]) -> dict[str, Any]:
    data = dict(fields)
    if len(data) != len(fields):
        raise CloudError("unavailable")
    return data


@contextmanager
def _private_trace() -> Iterator[None]:
    # httpcore DEBUG traces include SNI and response headers. Suppress only this
    # context's traces, leaving concurrent tasks and the configured levels alone.
    # httpcore 调试日志含主机和响应头，仅拦截本次操作，不影响其他任务和日志级别。
    active = ContextVar("obsidian_request", default=False)
    token = active.set(True)

    def allow(record: logging.LogRecord) -> bool:
        return not active.get()

    loggers = [logging.getLogger(name) for name in ("httpcore.connection", "httpcore.http11")]
    for logger in loggers:
        logger.addFilter(allow)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(allow)
        active.reset(token)


async def _body(response: httpx.Response, maximum: int) -> bytes:
    headers = response.headers
    if headers.get("content-encoding", "identity").strip().lower() != "identity":
        raise CloudError("unsupported")
    if "content-range" in headers or "content-location" in headers:
        raise CloudError("unsafe")
    length = headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdigit() or len(length) > 12:
            raise CloudError("unavailable")
        if int(length) > maximum:
            raise CloudError("too_large")
    body = bytearray()
    if response.is_stream_consumed:
        if len(response.content) > maximum:
            raise CloudError("too_large")
        body.extend(response.content)
    else:
        async for chunk in response.aiter_raw():
            if len(body) + len(chunk) > maximum:
                raise CloudError("too_large")
            body.extend(chunk)
    if length is not None and int(length) != len(body):
        raise CloudError("unavailable")
    return bytes(body)


def _http_error(status: int, *, writing: bool) -> CloudError:
    if status in (401, 403):
        return CloudError("forbidden")
    if status in (409, 412):
        return CloudError("conflict")
    if status in (400, 405, 415, 428):
        return CloudError("unsupported")
    if status == 404:
        return CloudError("not_found")
    if status == 413:
        return CloudError("too_large")
    return CloudError("write_unknown" if writing else "unavailable")


class Exchange:
    """No arbitrary URL, method, header or redirect from a caller or a response.

    调用方和响应均不能指定任意地址、方法、请求头或重定向。
    """

    def __init__(
        self,
        http: httpx.AsyncBaseTransport,
        origin: httpx.URL,
        token: str,
        folder: str,
        guard: Guard,
        deadline: float,
    ) -> None:
        if (
            https_origin(str(origin)) != origin
            or not folder
            or validate_path(folder, folder=True) != folder
        ):
            raise CloudError("unsafe")
        self._http = http
        self._origin = origin
        self._prefix = "/vault/" + quote(folder, safe="/") + "/"
        self._authorization = "Bearer " + token
        self._guard = guard
        self._deadline = deadline
        self.remaining = MAX_BYTES
        self.requests = MAX_REQUESTS
        self.writing = False

    def can_continue(self) -> bool:
        # Leave room for the last response instead of losing a whole slow page.
        # 给最后一次响应留时间，避免慢速网页丢失整页结果。
        return (
            self.requests > 0
            and self.remaining >= NOTE_BYTES
            and asyncio.get_running_loop().time() < self._deadline - DEADLINE_S / 3
        )

    def check(self) -> None:
        check_guard(self._guard)
        if asyncio.get_running_loop().time() >= self._deadline:
            raise TimeoutError

    async def _trace(self, event: str, info: dict[str, Any]) -> None:
        # DNS and TLS can take time. Check again at the actual HTTP/1.1 send.
        # DNS 和 TLS 握手期间可能撤权，真正发送请求头、正文前再次复验。
        if event in ("http11.send_request_headers.started", "http11.send_request_body.started"):
            self.check()

    async def _send(
        self,
        path: str | None,
        *,
        directory: bool = False,
        content: bytes | None = None,
        match: str | None = None,
    ) -> tuple[bytes, str]:
        if self.requests < 1 or self.remaining < 1:
            raise CloudError("too_large")
        self.requests -= 1
        if path is not None and validate_path(path, folder=directory) != path:
            raise CloudError("unsafe")
        endpoint = "/" if path is None else self._prefix + quote(path, safe="/")
        if directory and path:
            endpoint += "/"
        metadata = path is None or directory
        headers = {
            "Authorization": self._authorization,
            "Accept": "application/json" if metadata else "text/markdown",
            "Accept-Encoding": "identity",
            "Cache-Control": "no-cache, no-store",
        }
        method = "GET"
        if content is not None:
            headers["Content-Type"] = "text/markdown; charset=utf-8"
            if match is None:
                method, headers["If-None-Match"] = "PUT", "*"
            elif _STRONG_TAG.fullmatch(match):
                method, headers["If-Match"] = "POST", match
            else:
                raise CloudError("read_only")
        request = httpx.Request(
            method,
            self._origin.copy_with(raw_path=endpoint.encode("ascii")),
            headers=headers,
            content=content,
            extensions={"timeout": httpx.Timeout(5.0).as_dict(), "trace": self._trace},
        )
        # Use the transport directly. No client URL log, cookies, proxies or retries.
        # 直接使用传输层，避免客户端记录网址、传递 Cookie、走代理或重试。
        self.check()
        self.writing = content is not None
        response = await self._http.handle_async_request(request)
        try:
            self.check()
            if response.status_code != (204 if self.writing else 200):
                raise _http_error(response.status_code, writing=self.writing)
            tag = response.headers.get("etag", "")
            if not _STRONG_TAG.fullmatch(tag):
                tag = ""
            if self.writing:
                if not tag or tag == match or "content-location" in response.headers:
                    raise CloudError("write_unknown")
                return b"", tag
            if not metadata and "content-disposition" in response.headers:
                attachment = _ATTACHMENT.fullmatch(response.headers["content-disposition"])
                if not attachment or unquote(attachment[1], errors="strict") != unquote(
                    endpoint.removeprefix("/vault/")
                ):
                    raise CloudError("unsafe")
            mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
            if mime not in (("application/json",) if metadata else ("text/markdown", "text/plain")):
                raise CloudError("unsupported")
            if mime != "text/markdown":
                tag = ""
            maximum = min(self.remaining, 64 * 1024 if path is None else NOTE_BYTES)
            self.remaining -= maximum
            body = await _body(response, maximum)
            self.remaining += maximum - len(body)
            return body, tag
        finally:
            await response.aclose()

    async def _json(self, path: str | None) -> dict[str, Any]:
        body, _ = await self._send(path, directory=path is not None)
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
        if not isinstance(data, dict):
            raise CloudError("unavailable")
        return data

    async def supports_writes(self) -> bool:
        info = await self._json(None)
        if info.get("service") != "Obsidian Local REST API" or info.get("status", "OK") != "OK":
            raise CloudError("unsupported")
        if info.get("authenticated") is not True:
            raise CloudError("forbidden")
        versions = info.get("versions")
        version = versions.get("self") if isinstance(versions, dict) else None
        manifest = info.get("manifest")
        if manifest is not None and (
            not isinstance(manifest, dict)
            or manifest.get("id") != "obsidian-local-rest-api"
            or manifest.get("version") != version
        ):
            raise CloudError("unsupported")
        # 5.5 introduced conditional writes, 5.6 hardened path handling.
        # 5.5 加入条件写，5.6 完善路径保护。未知主版本仅允许读取。
        release = _VERSION.fullmatch(version) if isinstance(version, str) else None
        return bool(release and int(release[1]) >= 6)

    async def directory(self, path: str) -> list[str]:
        files = (await self._json(path)).get("files")
        if not isinstance(files, list) or not all(isinstance(name, str) for name in files):
            raise CloudError("unavailable")
        return files

    async def read(self, path: str) -> tuple[str, str]:
        data, tag = await self._send(path)
        return data.decode("utf-8"), tag

    async def commit(self, path: str, text: str, *, match: str | None) -> None:
        await self._send(path, content=text.encode("utf-8"), match=match)


async def exchange(
    origin: httpx.URL,
    token: str,
    folder: str,
    guard: Guard,
    operation: Callable[[Exchange], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """One deadline includes all preflights and every read. Never expose upstream exceptions.

    预检、读取和提交共用总时限。上游异常不得携带原始内容离开这里。
    """
    call = None
    check_guard(guard)
    deadline = asyncio.get_running_loop().time() + DEADLINE_S
    try:
        with _private_trace():
            async with asyncio.timeout_at(deadline), GuardedTransport(NetPolicy()) as http:
                call = Exchange(http, origin, token, folder, guard, deadline)
                result = await operation(call)
                call.check()
        return result
    except CloudError as exc:
        code = exc.code
    except Exception as exc:
        if call and call.writing:
            code = "write_unknown"
        elif isinstance(exc, (TimeoutError, httpx.TimeoutException)):
            code = "timeout"
        elif isinstance(exc, Blocked):
            code = "unsafe"
        else:
            code = "unavailable"
    # Raise outside the handler. Even __context__ must not retain an upstream request.
    # 离开异常处理后再抛出，连 __context__ 也不能保留上游请求。
    raise CloudError(code)
