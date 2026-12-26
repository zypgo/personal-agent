"""Worker requests stay bound to a single, unambiguous protocol envelope.

工作者请求只能使用单一、无歧义的协议声明。
"""

from __future__ import annotations

import json

import pytest
from mcp_types import CLIENT_CAPABILITIES_META_KEY as CAPS
from mcp_types import PROTOCOL_VERSION_META_KEY as VERSION

from test_agent_orchestration_http import agents as agents
from test_agent_orchestration_http import approve, create_task
from test_agent_orchestration_http import site as site

LEGACY = "2025-11-25"
MODERN = "2026-07-28"


def _claim(meta):
    params = {"name": "claim_task", "arguments": {"worker_id": "synthetic"}}
    if meta is not None:
        params["_meta"] = meta
    return {"jsonrpc": "2.0", "id": "probe", "method": "tools/call", "params": params}


def _headers(version):
    return [
        ("Accept", "application/json, text/event-stream"),
        ("Content-Type", "application/json"),
        ("Mcp-Method", "tools/call"),
        ("Mcp-Name", "claim_task"),
        *([("Mcp-Protocol-Version", version)] if version is not None else []),
    ]


@pytest.mark.parametrize(
    "header,meta,extra",
    [
        (LEGACY, {VERSION: MODERN, CAPS: {}}, []),
        (None, {VERSION: MODERN, CAPS: {}}, []),
        (LEGACY, {CAPS: {}}, []),
        (LEGACY, {VERSION: LEGACY, CAPS: {}}, []),
        (LEGACY, {}, [("Mcp-Protocol-Version", LEGACY)]),
        (LEGACY, {}, [("mCp-mEtHoD", "tools/call")]),
        (LEGACY, {}, [("mCp-nAmE", "claim_task")]),
        (MODERN, {VERSION: MODERN, CAPS: True}, []),
        (MODERN, {VERSION: MODERN, CAPS: {}}, [("MCP-PROTOCOL-VERSION", LEGACY)]),
    ],
)
def test_conflicting_worker_envelopes_have_no_effect(site, agents, header, meta, extra):
    agent, client, path = agents()
    approve(site, create_task(site, [agent["agent"]["id"]]))
    before = site.app.db.scalar("SELECT count(*) FROM orchestration_events")
    response = client.post(path + "/mcp", headers=[*_headers(header), *extra], json=_claim(meta))
    assert response.status_code == 400
    assert response.json()["id"] == "probe"
    assert "result" not in response.json()
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_events") == before


def test_worker_duplicate_json_fields_rejected_before_chunked_dispatch(site, agents):
    agent, client, path = agents()
    approve(site, create_task(site, [agent["agent"]["id"]]))
    raw = (
        json.dumps(_claim({VERSION: MODERN, CAPS: {}}))
        .replace('"_meta":', '"_meta": {}, "_meta":')
        .encode()
    )
    response = client.post(
        path + "/mcp", headers=_headers(MODERN), content=iter((raw[:50], raw[50:]))
    )
    assert response.status_code == 400
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0


def test_unknown_matching_version_still_negotiates_with_the_sdk(site, agents):
    agent, client, path = agents()
    approve(site, create_task(site, [agent["agent"]["id"]]))
    requested = "2099-01-01"
    response = client.post(
        path + "/mcp", headers=_headers(requested), json=_claim({VERSION: requested, CAPS: {}})
    )
    assert response.status_code == 400
    fault = response.json()["error"]
    assert fault["code"] == -32022
    assert fault["data"]["requested"] == requested and MODERN in fault["data"]["supported"]
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0


def test_headerless_legacy_handshake_and_progress_token_are_compatible(site, agents):
    agent, client, path = agents()
    approve(site, create_task(site, [agent["agent"]["id"]]))
    legacy = {"Accept": "application/json, text/event-stream"}
    handshake = client.post(
        path + "/mcp",
        headers=legacy,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": LEGACY,
                "clientInfo": {"name": "synthetic", "version": "1"},
                "capabilities": {},
            },
        },
    )
    assert handshake.status_code == 200 and handshake.json()["result"]["protocolVersion"] == LEGACY
    reply = client.post(
        path + "/mcp",
        headers={**legacy, "MCP-Protocol-Version": LEGACY},
        json=_claim({"progressToken": "fixture"}),
    )
    assert reply.status_code == 200 and reply.json()["result"]["structuredContent"]["attempt"]
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 1


async def test_chunked_body_consumed_once_and_bounded_without_a_declared_length(site, agents):
    from httpx import ASGITransport, AsyncClient

    agent, _, path = agents()
    approve(site, create_task(site, [agent["agent"]["id"]]))
    headers = [*_headers(MODERN), ("Authorization", "Bearer " + agent["worker_token"])]
    raw = json.dumps(_claim({VERSION: MODERN, CAPS: {}})).encode()
    chunks = []

    async def payload(large):
        if large:
            for _ in range(256):
                yield b" " * 65536
        for offset in range(0, len(raw), 32):
            chunks.append(offset)
            yield raw[offset : offset + 32]

    async with AsyncClient(
        transport=ASGITransport(app=site.client.app), base_url=site.origin
    ) as client:
        too_large = await client.post(path + "/mcp", headers=headers, content=payload(True))
        assert too_large.status_code == 413 and chunks == [0]
        assert site.app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0
        chunks.clear()
        result = await client.post(path + "/mcp", headers=headers, content=payload(False))
        assert result.status_code == 200 and result.json()["result"]["structuredContent"]["attempt"]
        assert chunks == list(range(0, len(raw), 32))
        assert site.app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 1
