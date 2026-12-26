"""Actual HTTP decoding and SDK error paths, over an in-memory transport."""

from __future__ import annotations

import gzip
import io
import json
import logging

import httpx2
import pytest
from mcp.extensions.skills.types import EXTENSION_ID

from mcp_servers import MODERN
from personal_agent.plugins import mcp_conn, mcp_skills
from test_v4_remote import connected
from test_v4_remote_http import Peer
from test_v4_remote_skills import TEXT, URI, enabled, manifest

LIMIT = mcp_skills.MAX_CATALOG_BYTES
PRIVATE = "private-skill-marker"


class Chunks(httpx2.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.consumed = 0
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            self.consumed += 1
            yield chunk

    async def aclose(self):
        self.closed = True


class Catalog(Peer):
    def __init__(self, mode, where="skills/list"):
        super().__init__(False, 200)
        self.mode = mode
        self.where = where
        self.stream = None

    async def response(self, request):
        if request.method != "POST":
            return httpx2.Response(405)
        raw = json.loads(request.content)
        method = raw["method"]
        self.requests.append(method)
        skill = manifest().model_dump(by_alias=True, exclude_none=True, mode="json")
        if method == "server/discover":
            capabilities = {"extensions": {EXTENSION_ID: {}}}
            if self.mode != "missing":
                capabilities["resources"] = {}
            result = {
                "supportedVersions": [MODERN],
                "capabilities": capabilities,
                "ttlMs": 0,
                "cacheScope": "private",
            }
        elif method == "skills/list":
            result = {"skills": [skill]}
        elif method == "skills/get":
            result = {"skill": skill}
        elif method == "resources/read":
            result = {"contents": [{"uri": URI, "text": TEXT}]}
        else:
            pytest.fail(method)
        result["resultType"] = "complete"
        message = {"jsonrpc": "2.0", "id": raw["id"], "result": result}
        if method != self.where:
            return httpx2.Response(200, json=message)
        headers = {"Content-Type": "application/json"}
        if self.mode == "malformed":
            return httpx2.Response(200, headers=headers, content=(PRIVATE + "{").encode())
        if self.mode == "incomplete":
            result["resultType"] = "input_required"
            return httpx2.Response(200, json=message)
        if self.mode == "pages":
            if not raw["params"].get("cursor"):
                result["skills"] = []
                result["nextCursor"] = "next"
            result["_meta"] = {"padding": "x" * (LIMIT // 2)}
            return httpx2.Response(200, json=message)
        result["_meta"] = {"padding": ""}
        size = len(json.dumps(message).encode())
        result["_meta"]["padding"] = "a" * (LIMIT - size + int(self.mode != "exact"))
        body = json.dumps(message).encode()
        if self.mode == "cached":
            return httpx2.Response(200, headers=headers, content=body)
        if self.mode in {"gzip", "valid_gzip"}:
            headers["Content-Encoding"] = "gzip"
            if self.mode == "valid_gzip":
                del result["_meta"]
                body = json.dumps(message).encode()
            body = gzip.compress(body)
        if self.mode == "overdeclared":
            headers["Content-Length"] = str(LIMIT + 1)
        if self.mode == "underdeclared":
            headers["Content-Length"] = "9"
        if self.mode == "events":
            headers["Content-Type"] = "text/event-stream"
            body = b"data: " + body + b"\n\n"
        chunks = [body[:32], body[32:]]
        if self.mode not in {"valid_gzip", "exact"}:
            chunks.append(b" ")
        self.stream = Chunks(*chunks)
        return httpx2.Response(200, headers=headers, stream=self.stream)


def transport(peer, monkeypatch):
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    return mcp_conn.http_transport("https://peer.invalid/mcp", headers=None, timeout_s=2)


async def test_metadata_across_pages_shares_one_budget(monkeypatch):
    peer = Catalog("pages")
    async with connected(transport(peer, monkeypatch), handlers=enabled()) as conn:
        with mcp_conn.request_guard(lambda: None):
            first = await conn.list_skills()
            assert not first.items and first.next_cursor
            with pytest.raises(mcp_conn.McpOperationError, match="too_large"):
                await conn.list_skills(first.next_cursor)
            with pytest.raises(mcp_conn.McpOperationError, match="stale"):
                await conn.preview_skill(URI)
    assert peer.requests == ["server/discover", "skills/list", "skills/list"]


@pytest.mark.parametrize("where", ["skills/list", "skills/get", "resources/read"])
async def test_incomplete_skill_reply_never_starts_an_input_round(monkeypatch, where):
    peer = Catalog("incomplete", where)
    async with connected(transport(peer, monkeypatch), handlers=enabled()) as conn:
        with (
            mcp_conn.request_guard(lambda: None),
            pytest.raises(mcp_conn.McpOperationError, match="integrity"),
        ):
            await conn.list_skills()
            await conn.preview_skill(URI)
    assert peer.requests[-1] == where and peer.requests.count(where) == 1


@pytest.mark.parametrize("mode", ["missing", "off"])
async def test_skills_need_both_server_capabilities_and_opt_in(monkeypatch, mode):
    peer = Catalog(mode)
    handlers = None if mode == "off" else enabled()
    async with connected(transport(peer, monkeypatch), handlers=handlers) as conn:
        assert not conn.facts.skills
        with mcp_conn.request_guard(lambda: None), pytest.raises(mcp_conn.McpOperationError):
            await conn.list_skills()
    assert peer.requests == ["server/discover"]


@pytest.mark.parametrize("mode", ["exact", "valid_gzip"])
async def test_raw_and_compressed_in_budget_allow_only_the_root(monkeypatch, mode):
    peer = Catalog(mode)
    async with connected(transport(peer, monkeypatch), handlers=enabled()) as conn:
        with mcp_conn.request_guard(lambda: None):
            assert (await conn.list_skills()).items[0].uri == URI
            assert (await conn.preview_skill(URI)).text == TEXT
    assert peer.requests == ["server/discover", "skills/list", "skills/get", "resources/read"]
    assert peer.stream.closed


@pytest.mark.parametrize("where", ["skills/list", "skills/get", "resources/read"])
@pytest.mark.parametrize(
    "mode", ["cached", "chunked", "gzip", "overdeclared", "underdeclared", "events"]
)
async def test_complete_response_including_metadata_is_limited(monkeypatch, mode, where):
    peer = Catalog(mode, where)
    async with connected(transport(peer, monkeypatch), handlers=enabled()) as conn:
        with mcp_conn.request_guard(lambda: None):
            with pytest.raises(mcp_conn.McpOperationError, match="too_large"):
                await conn.list_skills()
                await conn.preview_skill(URI)
            with pytest.raises(mcp_conn.McpOperationError, match="stale"):
                await conn.preview_skill(URI)
    assert peer.requests[-1] == where
    if peer.stream is not None:
        assert peer.stream.closed
        assert peer.stream.consumed == (0 if mode == "overdeclared" else 2)


async def test_malformed_skill_json_never_reaches_logs_or_product_errors(monkeypatch):
    peer = Catalog("malformed")
    log = logging.getLogger("mcp.client.streamable_http")
    out = io.StringIO()
    sink = logging.StreamHandler(out)
    log.addHandler(sink)
    try:
        async with connected(transport(peer, monkeypatch), handlers=enabled()) as conn:
            with (
                mcp_conn.request_guard(lambda: None),
                pytest.raises(mcp_conn.McpOperationError) as caught,
            ):
                await conn.list_skills()
    finally:
        log.removeHandler(sink)
    assert PRIVATE not in str(caught.value) + out.getvalue()
    assert "parse" in out.getvalue().lower() and caught.value.code == "integrity"
