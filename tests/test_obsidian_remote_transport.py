"""An in-memory HTTP/1.1 stream below the guarded transport and hostile response fixtures.

在防护传输层下方接入内存 HTTP/1.1 流，另用合成异常响应测试拒绝路径。
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import ssl

import httpcore
import httpx
import pytest

from personal_agent.obsidian import remote_transport as wire
from personal_agent.obsidian.cloud import CloudError
from personal_agent.obsidian.remote import RemoteVault

_HOST = "connector.example.invalid"
_TOKEN = "synthetic-bearer"
_ROOT = "/vault/Share/"
_INFO = {
    "service": "Obsidian Local REST API",
    "versions": {"self": "5.6.0"},
    "authenticated": True,
}


def adapter():
    return RemoteVault.from_env(
        {
            "PA_OBSIDIAN_REMOTE_URL": "https://" + _HOST + "/",
            "PA_OBSIDIAN_REMOTE_TOKEN": _TOKEN,
            "PA_OBSIDIAN_REMOTE_FOLDER": "Share",
            "PA_OBSIDIAN_REMOTE_WRITE": "ask",
        },
        exclude=(),
        read_only=(),
    )


async def check(*, guard=lambda: True):
    return await adapter().query("check", path="", query="", limit=20, offset=0, guard=guard)


def _raw(data):
    body = json.dumps(data).encode()
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        b"X-Private-Header: hidden-in-debug\r\nContent-Length: "
        + str(len(body)).encode()
        + b"\r\n\r\n"
        + body
    )


class MemoryStream(httpcore.AsyncNetworkStream):
    def __init__(self):
        self.received = [_raw(_INFO), _raw({"files": ["sample.md"]})]
        self.sent = bytearray()
        self.tls = False
        self.closed = False

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):  # noqa: ASYNC109
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        assert server_hostname == _HOST and 0 < timeout <= 5
        self.tls = True
        return self

    async def write(self, buffer, timeout=None):  # noqa: ASYNC109
        assert self.tls and 0 < timeout <= 5
        self.sent.extend(buffer)

    async def read(self, max_bytes, timeout=None):  # noqa: ASYNC109
        response = self.received.pop(0)
        assert len(response) <= max_bytes and 0 < timeout <= 5
        return response

    async def aclose(self):
        self.closed = True


def fake_backend(monkeypatch, answers):
    stream = MemoryStream()
    lookups = []
    connects = []

    def resolve(name, port, **kwargs):
        lookups.append((name, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in answers]

    async def connect(self, host, port, **kwargs):
        connects.append((host, port))
        return stream

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    monkeypatch.setenv("HTTPS_PROXY", "http://no-proxy.invalid")
    monkeypatch.setenv("SSL_CERT_FILE", "no-env-certificates")
    return stream, lookups, connects


def _capture_httpcore_debug(caplog):
    # setup_logging can leave httpcore at WARNING independently of the root logger.
    # 应用日志配置可单独把 httpcore 设为 WARNING，先验证两条调试日志都能被捕获。
    caplog.set_level(logging.DEBUG)
    caplog.set_level(logging.DEBUG, logger="httpcore")
    for name in ("httpcore.connection", "httpcore.http11"):
        logging.getLogger(name).debug("before exchange")
        assert (name, logging.DEBUG, "before exchange") in caplog.record_tuples


async def test_actual_transport_pins_dns_but_uses_original_host_and_verifies_tls(
    monkeypatch, caplog
):
    stream, lookups, connects = fake_backend(monkeypatch, ["93.184.216.34"])
    _capture_httpcore_debug(caplog)
    assert await check() == {"readable": True, "write": "ask"}
    assert lookups == [(_HOST, 443)] and connects == [("93.184.216.34", 443)]
    assert stream.tls and stream.closed and not stream.received
    assert stream.sent.count(b"Host: " + _HOST.encode()) == 2
    assert stream.sent.count(b"Authorization: Bearer " + _TOKEN.encode()) == 2
    assert b"GET /vault/Share/ HTTP/1.1" in stream.sent
    assert all(
        value not in caplog.text
        for value in (_HOST, _TOKEN, "93.184.216.34", _ROOT, "hidden-in-debug")
    )
    logging.getLogger("httpcore.connection").debug("outside exchange")
    assert "outside exchange" in caplog.text


async def test_one_non_public_dns_result_blocks_every_connect(monkeypatch, caplog):
    _capture_httpcore_debug(caplog)
    stream, lookups, connects = fake_backend(monkeypatch, ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(CloudError, match="unsafe") as error:
        await check()
    assert lookups == [(_HOST, 443)] and not connects and not stream.sent
    assert error.value.__context__ is None
    assert _HOST not in caplog.text and _TOKEN not in caplog.text


async def test_revoked_during_handshake_never_transmits_headers(monkeypatch):
    stream, _, connects = fake_backend(monkeypatch, ["93.184.216.34"])
    with pytest.raises(CloudError, match="forbidden"):
        await check(guard=lambda: not stream.tls)
    assert connects and stream.closed and not stream.sent


async def test_revoked_between_headers_and_body_does_not_upload_text(monkeypatch):
    stream, _, _ = fake_backend(monkeypatch, ["93.184.216.34"])
    stream.received.append(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n")
    with pytest.raises(CloudError, match="forbidden"):
        await adapter().write(
            "create",
            path="new.md",
            text="never transmit",
            rev="",
            guard=lambda: b"PUT " not in stream.sent,
        )
    assert stream.closed and stream.sent.count(b"PUT /vault/Share/new.md ") == 1
    assert b"If-None-Match: *" in stream.sent and b"never transmit" not in stream.sent


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.count = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.count += 1
            yield chunk

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize(
    "headers,code",
    [
        ({"Content-Encoding": "br"}, "unsupported"),
        ({"Content-Encoding": "gzip"}, "unsupported"),
        ({"Content-Type": "text/html"}, "unsupported"),
        ({"Content-Location": "other.md"}, "unsafe"),
        ({"Content-Range": "bytes 0-6/200"}, "unsafe"),
        ({"Content-Length": "99999999999"}, "too_large"),
        ({"Content-Length": "-1"}, "unavailable"),
    ],
)
async def test_untrusted_body_is_closed_without_decoding(monkeypatch, headers, code):
    stream = Chunks(b"ignored")
    headers = {"Content-Type": "application/json", **headers}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, headers=headers, stream=stream))
    monkeypatch.setattr(wire, "GuardedTransport", lambda _: transport)
    with pytest.raises(CloudError, match=code):
        await check()
    assert stream.closed and not stream.count


async def test_chunked_body_is_bounded_even_without_content_length(monkeypatch):
    stream = Chunks(b"x" * (64 * 1024), b"y", b"z")
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, headers={"Content-Type": "application/json"}, stream=stream)
    )
    monkeypatch.setattr(wire, "GuardedTransport", lambda _: transport)
    with pytest.raises(CloudError, match="too_large"):
        await check()
    assert stream.closed and stream.count == 2


@pytest.mark.parametrize(
    "stage,code", [("probe", "timeout"), ("preflight", "timeout"), ("commit", "write_unknown")]
)
async def test_total_deadline_and_no_replay_after_upload(monkeypatch, stage, code):
    methods = []

    async def answer(req):
        methods.append(req.method)
        if req.url.path == "/" and stage != "probe":
            return httpx.Response(200, json=_INFO)
        if req.url.path == _ROOT:
            return httpx.Response(200, json={"files": []})
        if req.url.path.endswith(".md") and req.method == "GET" and stage == "commit":
            return httpx.Response(404)
        await asyncio.Event().wait()
        pytest.fail("deadline missed")

    monkeypatch.setattr(wire, "DEADLINE_S", 0.05)
    monkeypatch.setattr(wire, "GuardedTransport", lambda _: httpx.MockTransport(answer))
    with pytest.raises(CloudError, match=code):
        await adapter().write("create", path="new.md", text="new", rev="", guard=lambda: True)
    assert methods.count("PUT") == (1 if stage == "commit" else 0)


async def test_lost_receipt_cannot_leak_body_or_headers_even_in_debug_logs(monkeypatch, caplog):
    methods = []
    _capture_httpcore_debug(caplog)

    async def answer(req):
        methods.append(req.method)
        if req.url.path == "/":
            return httpx.Response(200, json=_INFO)
        if req.url.path == _ROOT:
            return httpx.Response(200, json={"files": []})
        if req.method == "GET":
            return httpx.Response(404)
        detail = f"{req.url} {req.headers['Authorization']} {req.content!r}"
        logging.getLogger("httpcore.http11").debug(detail)
        raise httpx.ReadError(detail)

    monkeypatch.setattr(wire, "GuardedTransport", lambda _: httpx.MockTransport(answer))
    with pytest.raises(CloudError, match="write_unknown") as error:
        await adapter().write(
            "create", path="confidential.md", text="synthetic note body", rev="", guard=lambda: True
        )
    assert methods == ["GET", "GET", "GET", "PUT"]
    assert error.value.__context__ is None
    assert all(
        value not in caplog.text + repr(error.value)
        for value in (_HOST, _TOKEN, "confidential.md", "synthetic note body")
    )
    logging.getLogger("httpcore.http11").debug("outside exchange")
    assert ("httpcore.http11", logging.DEBUG, "outside exchange") in caplog.record_tuples


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
async def test_no_redirects_not_even_within_origin(monkeypatch, status):
    requests = []

    def answer(req):
        requests.append(req)
        return httpx.Response(status, headers={"Location": "/vault/elsewhere/"})

    monkeypatch.setattr(wire, "GuardedTransport", lambda _: httpx.MockTransport(answer))
    with pytest.raises(CloudError, match="unavailable"):
        await check()
    assert len(requests) == 1
