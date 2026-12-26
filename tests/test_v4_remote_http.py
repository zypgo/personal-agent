"""Exercise the SDK's real HTTP writers against an in-process HTTPX transport."""

from __future__ import annotations

import asyncio
import json

import httpx2
import pytest

from mcp_servers import LEGACY, MODERN
from personal_agent.plugins import mcp_conn
from test_v4_remote import connected


class Challenge(httpx2.Auth):
    """Like a 401 or insufficient-scope handler, try to resubmit the same request."""

    async def async_auth_flow(self, request):
        response = yield request
        if response.status_code in (401, 403):
            request.headers["authorization"] = "Bearer replacement"
            yield request


class Events(httpx2.AsyncByteStream):
    def __init__(self):
        self.queue = asyncio.Queue()

    async def __aiter__(self):
        yield b"event: endpoint\ndata: /messages\n\n"
        while True:
            yield await self.queue.get()


class Peer:
    def __init__(self, sse, status):
        self.status = status
        self.requests = []
        self.events = Events() if sse else None

    def factory(self, headers=None, timeout=None, auth=None):
        return httpx2.AsyncClient(
            transport=httpx2.MockTransport(self.response),
            auth=auth,
            headers=headers,
            timeout=timeout,
            trust_env=False,
        )

    async def response(self, request):
        if request.method == "GET" and self.events:
            return httpx2.Response(
                200, headers={"Content-Type": "text/event-stream"}, stream=self.events
            )
        if request.method != "POST":
            return httpx2.Response(405)
        raw = json.loads(request.content)
        self.requests.append(raw["method"])
        if "id" not in raw:
            return httpx2.Response(202)
        if raw["method"] == "initialize":
            result = {
                "protocolVersion": LEGACY,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "test", "version": "1"},
            }
        elif raw["method"] == "tools/list":
            result = {
                "cacheScope": "private",
                "ttlMs": 0,
                "tools": [{"name": "write", "inputSchema": {"type": "object"}}],
            }
        elif raw["method"] == "tools/call":
            if self.status != 200:
                return httpx2.Response(self.status, headers={"Location": "/redirect"})
            result = {"content": [{"type": "text", "text": "ok"}]}
        else:
            raise AssertionError(raw["method"])
        reply = {"jsonrpc": "2.0", "id": raw["id"], "result": result}
        if self.events:
            await self.events.queue.put(
                ("event: message\ndata: " + json.dumps(reply) + "\n\n").encode()
            )
            return httpx2.Response(202)
        return httpx2.Response(200, json=reply)


@pytest.mark.parametrize("sse", [False, True])
@pytest.mark.parametrize("status", [200, 307, 308, 401, 403])
async def test_real_transport_never_replays_a_tool_post(monkeypatch, sse, status):
    peer = Peer(sse, status)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    transport = mcp_conn.sse_transport if sse else mcp_conn.http_transport
    target = transport("https://example.invalid/mcp", headers=None, timeout_s=2, auth=Challenge())
    async with connected(target, mode="legacy" if sse else MODERN, connect_timeout_s=2) as conn:
        await conn.list_tools()
        peer.requests.clear()
        request = conn.call_tool("write", {"text": "only once"}, limit_s=1)
        if status == 200:
            assert (await request).content[0].text == "ok"
        else:
            with pytest.raises(mcp_conn.McpOperationError, match=r"^unavailable$") as caught:
                await request
            assert "replacement" not in str(caught.value)
        assert peer.requests == ["tools/call"]


async def test_sdk_machine_auth_can_renew_but_cannot_repost_the_original_tool(
    monkeypatch, tmp_path
):
    from urllib.parse import parse_qs

    from personal_agent.config import McpServerConfig
    from personal_agent.plugins import mcp_auth

    issuer = "https://issuer.invalid"
    url = "https://peer.invalid/mcp"
    cfg = McpServerConfig.model_validate(
        {
            "name": "demo",
            "url": url,
            "transport": "http",
            "auth": "client_credentials",
            "oauth_client_id": "test-agent",
            "oauth_client_secret_env": "SYNTHETIC",
            "oauth_issuer": issuer,
            "oauth_scopes": ["read"],
        }
    )
    path = tmp_path / "synthetic.json"

    def machine():
        return mcp_auth.build_machine_provider(
            cfg, url=url, storage=mcp_auth.FileTokenStorage(path), secret="in-memory-only"
        )

    proofs = []
    calls = []
    peer = Peer(False, 200)
    serve = peer.response

    async def respond(request):
        if request.method == "GET" and request.url.host == "peer.invalid":
            return httpx2.Response(
                200,
                json={
                    "resource": url,
                    "authorization_servers": [issuer + "/"],
                    "scopes_supported": ["read", "admin"],
                },
            )
        if request.method == "GET" and request.url.host == "issuer.invalid":
            return httpx2.Response(
                200,
                json={
                    "issuer": issuer + "/",
                    "authorization_endpoint": issuer + "/authorize",
                    "token_endpoint": issuer + "/token",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["client_credentials"],
                    "scopes_supported": ["read", "admin"],
                    "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                },
            )
        if str(request.url) == issuer + "/token":
            form = parse_qs(request.content.decode())
            proofs.append(form["scope"])
            return httpx2.Response(
                200,
                json={
                    "access_token": "renewed",
                    "token_type": "Bearer",
                    "scope": "read",
                    "expires_in": 3600,
                },
            )
        if request.method == "POST" and json.loads(request.content).get("method") == "tools/call":
            calls.append(request.headers.get("authorization"))
            if len(calls) == 1:
                return httpx2.Response(
                    401, headers={"WWW-Authenticate": 'Bearer scope="read admin"'}
                )
        return await serve(request)

    peer.response = respond
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(url, headers=None, timeout_s=2, auth=machine())
    async with connected(target, mode=MODERN, connect_timeout_s=2) as conn:
        await conn.list_tools()
        with pytest.raises(mcp_conn.McpOperationError, match=r"^unavailable$"):
            await conn.call_tool("write", {}, limit_s=1)
        assert calls == [None] and proofs == [["read"]]
        assert (await conn.call_tool("write", {}, limit_s=1)).content[0].text == "ok"
        assert calls == [None, "Bearer renewed"]
    restored = machine()
    await restored._initialize()
    assert restored.context.is_token_valid() and "in-memory-only" not in path.read_text()


@pytest.mark.parametrize("cancel", [False, True])
async def test_revocation_or_cancellation_before_http_send_releases_the_permit(monkeypatch, cancel):
    peer = Peer(False, 200)
    blocked = asyncio.Event()
    resume = asyncio.Event()
    live = True

    def check():
        if not live:
            raise ValueError("private-run")

    class Hold(httpx2.Auth):
        async def async_auth_flow(self, request):
            blocked.set()
            await resume.wait()
            yield request

    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(
        "https://peer.invalid/mcp", headers=None, timeout_s=2, auth=Hold()
    )
    handlers = mcp_conn.Handlers(bind_call=lambda: mcp_conn.CallHooks(check))
    async with connected(target, mode=MODERN, handlers=handlers, connect_timeout_s=2) as conn:
        call = asyncio.create_task(conn.call_tool("write", {}, limit_s=2))
        await asyncio.wait_for(blocked.wait(), 1)
        assert len(target._permits._pending) == 1
        if cancel:
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            resume.set()
        else:
            live = False
            resume.set()
            with pytest.raises(mcp_conn.McpOperationError, match=r"^stale$"):
                await call
        assert not target._permits._pending
    assert not peer.requests


async def test_a_json_post_losing_its_request_extensions_has_no_implicit_permit():
    from personal_agent.plugins.mcp_wire import SendPermits

    event = SendPermits()
    request = httpx2.Request(
        "POST",
        "https://peer.invalid/replay",
        content=json.dumps(
            {"method": "tools/call", "id": 123, "jsonrpc": "2.0", "params": {"name": "x"}}
        ).encode(),
    )
    with pytest.raises(mcp_conn.McpOperationError, match="unavailable"):
        await event.on_request(request)
