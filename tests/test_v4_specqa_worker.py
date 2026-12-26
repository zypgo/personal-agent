"""The product's MCP client and worker over the real ASGI routes, without a listener."""

from __future__ import annotations

import base64
import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace

import httpx2
import pytest
from mcp.shared.exceptions import MCPError
from starlette.testclient import TestClient

from personal_agent.channels.web.agents import AgentApi
from personal_agent.plugins import mcp_conn
from test_agent_orchestration_http import accept, approve, create_task
from web_fake import Web

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
VERSIONS = (MODERN, LEGACY)
VERSION = "io.modelcontextprotocol/protocolVersion"
CAPS = "io.modelcontextprotocol/clientCapabilities"
TOOLS = {
    "claim_task",
    "task_status",
    "heartbeat",
    "report_progress",
    "ask_question",
    "submit_result",
    "report_uncertainty",
    "fetch_artifact",
}


@dataclass(frozen=True)
class Worker:
    agent: str
    credential: str = field(repr=False)
    space: str = "personal-owner"

    @property
    def path(self):
        return f"/api/v4/agents/{self.agent}/worker/mcp?space={self.space}"

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.credential}"}


@pytest.fixture
def site(make_app):
    web = Web(make_app())
    try:
        web.pair()
        yield web
    finally:
        web.client.close()


@pytest.fixture(params=VERSIONS)
def protocol(request):
    return request.param


def register(site, kind="muse", *, space="personal-owner", client=None):
    result = (client or site.client).post(
        "/api/v4/agents",
        params={"space": space},
        headers=site.write,
        json={"name": kind, "kind": kind},
    )
    assert result.status_code == 201
    value = result.json()
    return Worker(value["agent"]["id"], value["worker_token"], space)


def counts(site):
    db = site.app.db
    return {
        table: db.scalar(f"SELECT count(*) FROM orchestration_{table}")
        for table in ("attempts", "events", "questions", "artifacts", "wakes")
    }


def lease(attempt):
    return {key: attempt[key] for key in ("attempt_id", "generation", "lease_token")}


async def call(conn, name, *, rejected=False, **args):
    result = await conn.call_tool(name, args, limit_s=5)
    assert result.is_error is rejected
    if rejected:
        assert not result.structured_content and result.content
        return None
    assert isinstance(result.structured_content, dict)
    return result.structured_content


@asynccontextmanager
async def connected(site, worker, protocol, monkeypatch, *, intercept=None, handlers=None):
    """Only replace HTTP I/O. Both sides keep the SDK's serialization and validation."""
    seen = []

    async def observe(request):
        assert request.method == "POST"
        assert str(request.url) == site.origin + worker.path
        assert "cookie" not in request.headers
        message = json.loads(await request.aread())
        method = message["method"]
        params = message.get("params", {})
        seen.append(method)
        if protocol == MODERN:
            assert params["_meta"][VERSION] == protocol
            assert isinstance(params["_meta"][CAPS], dict)
            assert request.headers["mcp-method"] == method
            assert request.headers.get("mcp-name") == params.get("name")
        elif method == "initialize":
            assert params["protocolVersion"] == protocol
            assert "mcp-protocol-version" not in request.headers
            return
        assert request.headers["mcp-protocol-version"] == protocol

    class Local(httpx2.ASGITransport):
        async def handle_async_request(self, request):
            # A proxy can change the HTTP version field without touching the RPC body.
            if intercept is not None and json.loads(request.content)["method"] == "tools/call":
                intercept(request)
            return await super().handle_async_request(request)

    def client(**kwargs):
        return httpx2.AsyncClient(
            transport=Local(app=site.client.app),
            event_hooks={"request": [observe]},
            trust_env=False,
            **kwargs,
        )

    with monkeypatch.context() as patch:
        patch.setattr(mcp_conn, "create_mcp_http_client", client)
        target = mcp_conn.http_transport(
            site.origin + worker.path, headers=worker.headers, timeout_s=5
        )
        conn = mcp_conn.ClientConnection(
            target,
            name="worker",
            handlers=handlers,
            mode="auto" if protocol == MODERN else "legacy",
            connect_timeout_s=5,
            listen=False,
        )
        await conn.start()
        try:
            assert conn.facts.protocol == protocol
            assert conn.facts.name == "Qixu task connector"
            assert conn.facts.tools
            if handlers is not None and handlers.bind_call is not None:
                # Managed catalog reads have their own per-source guard, including cache hits.
                with pytest.raises(mcp_conn.McpOperationError, match="disabled"):
                    await conn.list_tools()
                with mcp_conn.request_guard(handlers.bind_call().require_current):
                    tools = await conn.list_tools()
            else:
                tools = await conn.list_tools()
            assert len(tools) == len(TOOLS) and {tool.name for tool in tools} == TOOLS
            handshake = (
                ["server/discover"]
                if protocol == MODERN
                else ["initialize", "notifications/initialized"]
            )
            assert seen == [*handshake, "tools/list"]
            yield conn
            assert seen[len(handshake) + 1 :] and set(seen[len(handshake) + 1 :]) == {"tools/call"}
        finally:
            await conn.aclose()


async def test_sdk_claim_to_review_preserves_receipts(site, protocol, monkeypatch, clock):
    worker = register(site)
    task = create_task(site, [worker.agent])
    async with connected(site, worker, protocol, monkeypatch) as conn:
        claim = {"worker_id": "first", "task_id": task["id"]}
        assert await call(conn, "claim_task", **claim) == {"attempt": None}
        assert counts(site)["attempts"] == 0
        task = approve(site, task)
        first = await call(conn, "claim_task", **claim)
        attempt = first["attempt"]
        assert attempt["payload"]["space_id"] == worker.space
        assert attempt["payload"]["plan_hash"] == task["plan_hash"]
        auth = lease(attempt)
        claimed = counts(site)
        assert claimed["attempts"] == 1
        assert await call(conn, "claim_task", **claim) == first
        assert await call(conn, "claim_task", worker_id="second") == {"attempt": None}
        assert counts(site) == claimed

        clock.advance(10)
        live = await call(conn, "heartbeat", **auth)
        assert live["state"] == "running" and live["lease_expires_at"] > attempt["lease_expires_at"]
        progress = dict(auth, sequence=1, text="Checked the first input")
        update = await call(conn, "report_progress", **progress)
        assert update["last_sequence"] == 1
        after = counts(site)
        assert await call(conn, "report_progress", **progress) == update
        await call(conn, "report_progress", **dict(progress, text="Conflict"), rejected=True)
        assert counts(site) == after

        prompt = dict(auth, request_id="format", text="Which format?", choices=["JSON", "Text"])
        question = await call(conn, "ask_question", **prompt)
        assert question["state"] == "waiting_input"
        assert await call(conn, "ask_question", **prompt) == question
        assert counts(site)["questions"] == 1
        answer = site.client.post(
            f"/api/v4/tasks/{task['id']}/questions/format/answer",
            headers=site.write,
            json={"answer": "Text"},
        )
        assert answer.status_code == 200
        status = await call(conn, "task_status", attempt_id=attempt["attempt_id"])
        assert status["questions"][0]["answer"] == "Text"
        assert "payload" not in status

        pending = counts(site)
        for stale in (
            dict(auth, generation=auth["generation"] + 1),
            dict(auth, lease_token="x" * 40),
        ):
            await call(conn, "submit_result", **stale, text="Stale", rejected=True)
        assert counts(site) == pending
        result = dict(auth, text="Verified")
        reported = await call(conn, "submit_result", **result)
        assert reported["state"] == "result_reported" and reported["result_eligible"]
        delivered = counts(site)
        assert await call(conn, "submit_result", **result) == reported
        await call(conn, "submit_result", **dict(result, text="Conflict"), rejected=True)
        assert counts(site) == delivered
        assert delivered["wakes"] == 0
    review = site.client.get(f"/api/v4/tasks/{task['id']}")
    assert review.json()["task"]["steps"][0]["state"] == "result_reported"
    assert attempt["lease_token"] not in review.text and worker.credential not in review.text


async def test_sdk_artifact_scope_and_uncertain_attempt(site, protocol, monkeypatch, clock):
    first, second, third = (register(site, kind) for kind in ("grok", "muse", "codex"))
    task = approve(site, create_task(site, [first.agent, second.agent, third.agent]))
    raw = b"verified input"
    artifact = {
        "name": "input.txt",
        "mime": "text/plain",
        "content_base64": base64.b64encode(raw).decode(),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }
    async with connected(site, first, protocol, monkeypatch) as conn:
        a = (await call(conn, "claim_task", worker_id="producer"))["attempt"]
        data = dict(lease(a), text="First", artifacts=[artifact])
        submitted = await call(conn, "submit_result", **data)
        assert await call(conn, "submit_result", **data) == submitted
        assert counts(site)["artifacts"] == 1
        file_id = submitted["result"]["artifacts"][0]["id"]
    async with connected(site, second, protocol, monkeypatch) as conn:
        assert await call(conn, "claim_task", worker_id="reader") == {"attempt": None}
        task = accept(site, task, "step0", a)
        b = (await call(conn, "claim_task", worker_id="reader"))["attempt"]
        grabbed = await call(
            conn, "fetch_artifact", attempt_id=b["attempt_id"], artifact_id=file_id
        )
        assert all(grabbed[k] == v for k, v in artifact.items())
        await call(conn, "submit_result", **lease(b), text="Second")
    accept(site, task, "step1", b)
    async with connected(site, third, protocol, monkeypatch) as conn:
        c = (await call(conn, "claim_task", worker_id="final"))["attempt"]
        for attempt in (b, c):
            denied = await call(
                conn, "fetch_artifact", attempt_id=attempt["attempt_id"], artifact_id=file_id
            )
            assert set(denied) == {"error"}
        uncertain = await call(conn, "report_uncertainty", **lease(c), reason="Outcome unknown")
        assert uncertain["state"] == "uncertain"
        clock.advance(301)
        assert await call(conn, "claim_task", worker_id="retry") == {"attempt": None}
        assert counts(site)["attempts"] == 3 and counts(site)["wakes"] == 0


def post(site, worker, protocol, *, name="claim_task", args=None, headers=None, raw=None):
    params = {"name": name, "arguments": args if args is not None else {"worker_id": "pending"}}
    if protocol == MODERN:
        params["_meta"] = {VERSION: protocol, CAPS: {}}
    body = {"jsonrpc": "2.0", "id": "receipt", "method": "tools/call", "params": params}
    request_headers = {
        **worker.headers,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Mcp-Protocol-Version": protocol,
        "Mcp-Method": "tools/call",
        "Mcp-Name": name,
        **(headers or {}),
    }
    client = TestClient(site.client.app, base_url=site.origin, follow_redirects=False)
    try:
        return client.post(
            worker.path, headers=request_headers, content=json.dumps(body) if raw is None else raw
        )
    finally:
        client.close()


def rpc_result(response, *, rejected=False):
    assert response.status_code == 200
    message = response.json()
    assert message["jsonrpc"] == "2.0" and message["id"] == "receipt"
    assert "error" not in message
    result = message["result"]
    assert result.get("isError", False) is rejected
    if rejected:
        assert result["content"] and not result.get("structuredContent")
        return None
    return result["structuredContent"]


@pytest.mark.parametrize("action", ["rotate", "revoke"])
def test_authority_is_rechecked_in_the_write_transaction(site, protocol, monkeypatch, action):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    original = AgentApi.worker
    visited = []
    after_change = {}

    def change_after_auth(api, request):
        app, agent = original(api, request)
        revalidate = request.state.v3_revalidate
        assert not app.db._conn.in_transaction
        if action == "rotate":
            app.orchestration.rotate_agent_token(agent["id"], "owner")
        else:
            app.orchestration.revoke_agent(agent["id"], "owner")
        after_change.update(counts(site))

        def check():
            visited.append(app.db._conn.in_transaction)
            revalidate()

        request.state.v3_revalidate = check
        return app, agent

    with monkeypatch.context() as patch:
        patch.setattr(AgentApi, "worker", change_after_auth)
        denied = post(site, worker, protocol)
    rpc_result(denied, rejected=True)
    assert visited == [True] and "Agent authorization failed" in denied.text
    assert worker.credential not in denied.text and "payload" not in denied.text
    assert post(site, worker, protocol, raw=b"{").status_code == 401
    assert counts(site) == after_change and after_change["attempts"] == 0


def test_new_credential_does_not_inherit_old_attempt(site, protocol):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    attempt = rpc_result(post(site, worker, protocol))["attempt"]
    changed = site.client.post(f"/api/v4/agents/{worker.agent}/token", headers=site.write)
    assert changed.status_code == 200
    fresh = replace(worker, credential=changed.json()["worker_token"])
    snapshot = counts(site)
    assert post(site, worker, protocol).status_code == 401
    for name, args in (
        ("task_status", {"attempt_id": attempt["attempt_id"]}),
        ("claim_task", {"worker_id": "pending"}),
        ("heartbeat", lease(attempt)),
        ("submit_result", dict(lease(attempt), text="Late")),
    ):
        reply = post(site, fresh, protocol, name=name, args=args)
        rpc_result(reply, rejected=True)
        assert attempt["lease_token"] not in reply.text and "payload" not in reply.text
    assert rpc_result(post(site, fresh, protocol, name="task_status", args={}))["attempts"] == []
    assert counts(site) == snapshot


@pytest.mark.parametrize("change", ["membership", "principal"])
def test_old_member_identity_never_recovers_worker_access(site, protocol, change):
    ids = site.app.identities
    project = ids.create_project("owner", "Test space")
    invite = ids.create_member_invite("owner", project.id, "member")
    member = ids.redeem_member(invite.code, label="Connector owner").principal.id
    client = TestClient(site.client.app, base_url=site.origin)
    try:
        client.cookies.set("pa_session", site.app.web_auth.create_session(member).token)
        worker = register(site, space=project.id, client=client)
        assert rpc_result(post(site, worker, protocol)) == {"attempt": None}
        assert post(site, replace(worker, space="personal-owner"), protocol).status_code == 401
        if change == "principal":
            assert ids.disable_principal("owner", member)
            assert post(site, worker, protocol).status_code == 401
            return
        assert ids.revoke_member("owner", project.id, member)
        assert post(site, worker, protocol).status_code == 401
        renewed = ids.create_member_invite("owner", project.id, "member")
        ids.redeem_member(renewed.code, existing_principal_id=member)
        assert post(site, worker, protocol).status_code == 401
        rotated = client.post(
            f"/api/v4/agents/{worker.agent}/token", params={"space": project.id}, headers=site.write
        )
        assert rotated.status_code == 200
        fresh = replace(worker, credential=rotated.json()["worker_token"])
        assert rpc_result(post(site, fresh, protocol)) == {"attempt": None}
        assert post(site, worker, protocol).status_code == 401
    finally:
        client.close()


def test_legacy_empty_authorization_snapshot_is_not_a_personal_grant(site, protocol):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    site.app.db.execute(
        "UPDATE orchestration_agents SET owner_authorization='{}' WHERE id=?", (worker.agent,)
    )
    snapshot = counts(site)
    assert post(site, worker, protocol).status_code == 401
    assert counts(site) == snapshot and snapshot["attempts"] == 0


def test_guard_and_worker_reject_before_parsing_or_claiming(site, protocol):
    worker = register(site)
    other = register(site, "grok")
    approve(site, create_task(site, [worker.agent]))
    snapshot = counts(site)
    for target, headers, status in (
        (worker, {"Host": "wrong.invalid"}, 421),
        (worker, {"Origin": "https://wrong.invalid"}, 403),
        (worker, {"Sec-Fetch-Site": "cross-site"}, 403),
        (worker, {"Cookie": "pa_session=" + site.token()}, 403),
        (replace(worker, agent=other.agent), {}, 401),
        (replace(worker, space="missing"), {}, 401),
        (
            replace(worker, credential="expired" * 6),
            {**site.write, "Cookie": "pa_session=" + site.token()},
            401,
        ),
    ):
        for raw in (None, b"not JSON"):
            reply = post(site, target, protocol, headers=headers, raw=raw)
            assert reply.status_code == status
            assert "payload" not in reply.text and worker.credential not in reply.text
    assert counts(site) == snapshot


def test_sdk_json_rpc_rejections_and_worker_body_limit(site, protocol):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    snapshot = counts(site)
    for raw, code in (
        (b"{", -32700),
        (b"[" * 256 + b"]" * 256, -32700),
        (b'{"jsonrpc":"2.0","id":"receipt"}', -32600),
    ):
        reply = post(site, worker, protocol, raw=raw)
        assert reply.status_code == 400
        assert reply.json()["error"]["code"] == code and "result" not in reply.json()
    limit = 16 * 1024 * 1024
    at_limit = post(site, worker, protocol, raw=b"{}".ljust(limit))
    assert at_limit.status_code == 400 and at_limit.json()["error"]["code"] == -32600
    too_large = post(site, worker, protocol, headers={"Content-Length": str(limit + 1)})
    assert too_large.status_code == 413
    assert counts(site) == snapshot


def test_modern_headers_must_match_the_message_before_tool_execution(site):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    snapshot = counts(site)
    for headers in (
        {"Mcp-Name": "heartbeat"},
        {"Mcp-Method": "tools/list"},
        {"Mcp-Protocol-Version": LEGACY},
    ):
        response = post(site, worker, MODERN, headers=headers)
        assert response.status_code == 400, (headers, counts(site)["attempts"])
        reply = response.json()
        assert reply["error"]["code"] == -32020 and reply["id"] == "receipt"
        assert "result" not in reply
    assert counts(site) == snapshot


def test_unknown_matching_revision_gets_negotiation_data_without_claiming(site):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    before = counts(site)
    proposed = "2099-01-01"
    body = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": "negotiate",
        "params": {
            "name": "claim_task",
            "arguments": {"worker_id": "future"},
            "_meta": {VERSION: proposed, CAPS: {}},
        },
    }
    response = post(site, worker, proposed, raw=json.dumps(body))
    assert response.status_code == 400
    message = response.json()
    assert message["id"] == "negotiate" and "result" not in message
    assert message["error"]["code"] == -32022
    data = message["error"]["data"]
    assert data["requested"] == proposed and MODERN in data["supported"]
    assert counts(site) == before


def test_legacy_meta_keeps_progress_but_rejects_an_ambiguous_version(site):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    before = counts(site)
    body = {
        "jsonrpc": "2.0",
        "method": "tools/call",
        "id": "receipt",
        "params": {
            "name": "claim_task",
            "arguments": {"worker_id": "legacy"},
            "_meta": {"progressToken": 1},
        },
    }
    old = json.dumps(body)
    ambiguous = old.replace(
        '"_meta":', f'"_meta": {json.dumps({VERSION: MODERN, CAPS: {}})}, "_meta":'
    )
    rejected = post(site, worker, LEGACY, raw=ambiguous)
    assert rejected.status_code == 400 and rejected.json()["error"]["code"] == -32600
    assert counts(site) == before
    assert rpc_result(post(site, worker, LEGACY, raw=old))["attempt"]["state"] == "claimed"
    assert counts(site)["attempts"] == 1


@pytest.mark.parametrize("change", ["legacy", "missing", "duplicate", "invalid"])
async def test_sdk_conflicting_protocol_cannot_claim(site, monkeypatch, change):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    snapshot = counts(site)
    calls = []

    def intercept(request):
        calls.append(request.headers["mcp-protocol-version"])
        if change == "duplicate":
            request.headers = httpx2.Headers(
                [*request.headers.multi_items(), ("MCP-Protocol-Version", LEGACY)]
            )
        elif change == "missing":
            del request.headers["mcp-protocol-version"]
        else:
            request.headers["mcp-protocol-version"] = LEGACY if change == "legacy" else "invalid"

    async with connected(site, worker, MODERN, monkeypatch, intercept=intercept) as conn:
        with pytest.raises((mcp_conn.McpOperationError, MCPError)):
            await call(conn, "claim_task", worker_id="blocked")
    assert calls == [MODERN] and counts(site) == snapshot


async def test_sdk_stale_client_authority_stops_before_dispatch(site, protocol, monkeypatch):
    worker = register(site)
    approve(site, create_task(site, [worker.agent]))
    current = True
    sent = []

    def require_current():
        if not current:
            raise mcp_conn.McpOperationError("stale")

    handlers = mcp_conn.Handlers(bind_call=lambda: mcp_conn.CallHooks(require_current))
    async with connected(
        site,
        worker,
        protocol,
        monkeypatch,
        handlers=handlers,
        intercept=lambda req: sent.append(json.loads(req.content)["params"]["name"]),
    ) as conn:
        assert (await call(conn, "task_status"))["attempts"] == []
        before = counts(site)
        with (
            pytest.raises(mcp_conn.McpOperationError, match="stale"),
            mcp_conn.request_guard(require_current),
        ):
            current = False
            for fresh in (False, True):
                with pytest.raises(mcp_conn.McpOperationError, match="stale"):
                    await conn.list_tools(fresh=fresh)
        with pytest.raises(mcp_conn.McpOperationError, match="stale"):
            await call(conn, "claim_task", worker_id="stale")
        assert sent == ["task_status"] and counts(site) == before
