"""An in-memory HTTP peer and a simulated owner who can approve one exact operation."""

from __future__ import annotations

import gzip
import json
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from mcp.shared.auth import AuthorizationCodeResult

from mcp_servers import MODERN
from personal_agent.config import McpServerConfig
from personal_agent.plugins import mcp_auth, mcp_conn
from test_v4_remote import connected
from test_v4_remote_http import Peer

ENDPOINT = "https://service.invalid/mcp"
FIRST = "https://first.invalid/"
SECOND = "https://second.invalid/"


class Protected(Peer):
    def __init__(self, scenario):
        super().__init__(False, 200)
        self.issuer = FIRST
        self.scenario = scenario
        self.current = True
        self.reviews = []
        self.authorizations = []
        self.registrations = []
        self.exchanges = []
        self.posts = []
        self.applied = 0
        self.methods = []

    def check(self):
        if not self.current:
            raise RuntimeError("private marker")

    async def review(self, question):
        self.reviews.append(question)
        if self.scenario == "revoked":
            self.current = False
        return self.scenario != "refused"

    def show(self, url):
        self.authorizations.append(parse_qs(urlsplit(url).query))

    async def wait(self):
        if self.scenario == "callback" or (
            self.scenario == "revoked_late" and len(self.authorizations) == 2
        ):
            self.current = False
        return AuthorizationCodeResult(
            code="synthetic", state=self.authorizations[-1]["state"][0], iss=self.issuer
        )

    def provider(self, path):
        cfg = McpServerConfig(
            name="owner",
            transport="http",
            url=ENDPOINT,
            auth="oauth",
            oauth_scopes=["read"] if self.scenario == "ceiling" else [],
        )
        user = mcp_auth.Interactive(
            self.show,
            self,
            open_browser=False,
            review=None if self.scenario == "absent" else self.review,
            require_current=self.check,
        )
        return mcp_auth.build_provider(
            cfg, url=ENDPOINT, port=33418, storage=mcp_auth.FileTokenStorage(path), interactive=user
        )

    def challenge(self, status):
        scope, error = (
            ("write", "insufficient_scope") if status == 403 else ("read", "invalid_token")
        )
        if status == 401 and self.scenario == "restart":
            scope = "read offline_access"
        header = f'Bearer scope="{scope}", resource_metadata="https://service.invalid/.well-known/oauth-protected-resource/mcp"'
        if status == 403:
            header += f', error="{error}"'
            if self.scenario == "duplicate_header":
                header += ', Error="invalid_token"'
            if self.scenario == "duplicate_scope":
                header += ', scope="read"'
            if self.scenario == "another_challenge":
                header += ', Basic realm="other"'
            if self.scenario == "chunked":

                class Denial(httpx2.AsyncByteStream):
                    async def __aiter__(self):
                        yield b'{"error":'
                        yield b'"insufficient_scope"}'

                return httpx2.Response(
                    status, headers={"WWW-Authenticate": header}, stream=Denial()
                )
            if self.scenario == "duplicate_key":
                return httpx2.Response(
                    status,
                    headers={"WWW-Authenticate": header},
                    content=b'{"error":"invalid_token","error":"insufficient_scope"}',
                )
        body = {"error": error}
        if status == 403 and self.scenario == "ambiguous":
            body["result"] = "unknown"
        return httpx2.Response(status, headers={"WWW-Authenticate": header}, json=body)

    async def response(self, request):
        url = str(request.url)
        if request.method == "GET":
            if request.url.host == "service.invalid":
                return httpx2.Response(
                    200,
                    json={
                        "resource": ENDPOINT,
                        "authorization_servers": [self.issuer],
                        "scopes_supported": ["other"],
                    },
                )
            return httpx2.Response(
                200,
                json={
                    "issuer": self.issuer,
                    "authorization_endpoint": self.issuer + "authorize",
                    "registration_endpoint": self.issuer + "register",
                    "token_endpoint": self.issuer + "token",
                    "response_types_supported": ["code"],
                    "grant_types_supported": ["authorization_code"],
                    "token_endpoint_auth_methods_supported": ["none"],
                    "code_challenge_methods_supported": ["S256"],
                },
            )
        if url == self.issuer + "register":
            self.registrations.append(self.issuer)
            if self.scenario == "register":
                self.current = False
            return httpx2.Response(
                201,
                json={
                    **json.loads(request.content),
                    "client_id": f"owner-{len(self.registrations)}",
                },
            )
        if url == self.issuer + "token":
            form = parse_qs(request.content.decode())
            self.exchanges.append((self.issuer, form["client_id"][0]))
            if self.scenario == "exchange":
                self.current = False
            assert form["code_verifier"] and form["grant_type"] == ["authorization_code"]
            scope = self.authorizations[-1]["scope"][0]
            if self.scenario == "restart":
                # RFC 6749 allows the AS to omit offline_access from the granted set.
                scope = " ".join(s for s in scope.split() if s != "offline_access")
            if self.scenario == "partial" and len(self.exchanges) == 2:
                scope = "read"
            return httpx2.Response(
                200,
                json={
                    "access_token": f"issued-{len(self.exchanges)}",
                    "token_type": "Bearer",
                    "scope": scope,
                    "expires_in": 3600,
                },
            )
        if request.method != "POST":
            return httpx2.Response(405)
        assert url == ENDPOINT
        raw = json.loads(request.content)
        token = request.headers.get("authorization")
        self.methods.append(raw["method"])
        if raw["method"] == "server/discover":
            if not token:
                return self.challenge(401)
            if self.scenario == "migration":
                self.issuer = SECOND
            return httpx2.Response(
                200,
                json={
                    "id": raw["id"],
                    "jsonrpc": "2.0",
                    "result": {
                        "resultType": "complete",
                        "ttlMs": 0,
                        "cacheScope": "private",
                        "supportedVersions": [MODERN],
                        "capabilities": {"tools": {}},
                    },
                },
            )
        if raw["method"] == "tools/list" and self.scenario == "migration":
            self.posts.append((raw, token))
            if token == "Bearer issued-1":
                return self.challenge(401)
        if raw["method"] == "tools/call" and self.scenario != "migration":
            self.posts.append((raw, token))
            if token == "Bearer issued-1" or self.scenario == "again":
                return self.challenge(403)
        if raw["method"] == "tools/call":
            self.applied += 1
        return await super().response(request)


@pytest.mark.parametrize("scenario", ["scope", "migration", "chunked"])
async def test_review_permits_one_exact_continuation(monkeypatch, tmp_path, scenario):
    peer = Protected(scenario)
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    async with connected(target, connect_timeout_s=2) as conn:
        await conn.list_tools()
        assert (await conn.call_tool("write", {"value": 3}, limit_s=2)).content[0].text == "ok"
    [review] = peer.reviews
    assert review.server == "owner" and review.previous_issuer == FIRST
    assert review.previous_scopes == ("read",)
    assert peer.applied == 1 and len(peer.posts) == 2
    assert peer.posts[0][0] == peer.posts[1][0]
    assert [t for _, t in peer.posts] == ["Bearer issued-1", "Bearer issued-2"]
    if scenario == "migration":
        assert peer.registrations == [FIRST, SECOND]
        assert peer.exchanges == [(FIRST, "owner-1"), (SECOND, "owner-2")]
        assert review.reason == "issuer" and review.issuer == SECOND
        assert review.method == "tools/list" and review.tool is None
        assert "owner-1" not in path.read_text() and "issued-1" not in path.read_text()
    else:
        assert review.reason == "scope" and review.issuer == FIRST
        assert review.method == "tools/call" and review.tool == "write"
        assert review.scopes == ("read", "write")
        assert peer.authorizations[-1]["scope"] == ["read write"]


@pytest.mark.parametrize(
    "scenario",
    [
        "refused",
        "absent",
        "revoked",
        "revoked_late",
        "ceiling",
        "ambiguous",
        "duplicate_header",
        "duplicate_scope",
        "another_challenge",
        "duplicate_key",
    ],
)
async def test_no_approval_or_unclear_rejection_never_reposts(monkeypatch, tmp_path, scenario):
    peer = Protected(scenario)
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    async with connected(target, connect_timeout_s=2) as conn:
        await conn.list_tools()
        before = path.read_bytes()
        with pytest.raises(mcp_conn.McpOperationError):
            await conn.call_tool("write", {}, limit_s=2)
        assert before == path.read_bytes()
    assert len(peer.posts) == 1 and peer.applied == 0
    assert len(peer.authorizations) == (2 if scenario == "revoked_late" else 1)
    assert len(peer.exchanges) == 1
    if scenario not in ("refused", "revoked", "revoked_late"):
        assert not peer.reviews


@pytest.mark.parametrize("scenario", ["again", "partial"])
async def test_no_second_review_or_retry_after_an_incomplete_grant(monkeypatch, tmp_path, scenario):
    peer = Protected(scenario)
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    async with connected(target, connect_timeout_s=2) as conn:
        await conn.list_tools()
        before = path.read_bytes()
        with pytest.raises(mcp_conn.McpOperationError):
            await conn.call_tool("write", {}, limit_s=2)
        if scenario == "partial":
            assert before == path.read_bytes()
    assert len(peer.reviews) == 1 and len(peer.authorizations) == 2 and len(peer.exchanges) == 2
    assert len(peer.posts) == (2 if scenario == "again" else 1) and peer.applied == 0


class LegacyPeer(Protected):
    """Legacy servers may negotiate anonymously and require login at the first list."""

    async def response(self, request):
        if request.method != "POST" or str(request.url) != ENDPOINT:
            return await super().response(request)
        raw = json.loads(request.content)
        token = request.headers.get("authorization")
        method = raw["method"]
        self.posts.append((raw, token))
        if method == "server/discover":
            return httpx2.Response(
                200,
                json={
                    "id": raw["id"],
                    "jsonrpc": "2.0",
                    "error": {"code": -32601, "message": "method not found"},
                },
            )
        if method == "tools/list":
            if not token:
                return self.challenge(401)
            if self.scenario == "migration":
                self.issuer = SECOND
        if method == "tools/call":
            if token == "Bearer issued-1":
                return self.challenge(401 if self.issuer == SECOND else 403)
            self.applied += 1
        return await Peer.response(self, request)


@pytest.mark.parametrize("scenario", ["scope", "migration"])
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_legacy_anonymous_handshake_then_two_separate_reviews(
    monkeypatch, tmp_path, mode, scenario
):
    peer = LegacyPeer(scenario)
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    async with connected(target, mode=mode, connect_timeout_s=2) as conn:
        assert not conn.facts.modern
        await conn.list_tools()
        assert (await conn.call_tool("write", {"value": 3}, limit_s=2)).content[0].text == "ok"
    first, second = peer.reviews
    assert first.reason == "login" and first.method == "tools/list" and first.tool is None
    assert second.reason == ("issuer" if scenario == "migration" else "scope")
    assert second.method == "tools/call" and second.tool == "write"
    assert len(peer.exchanges) == 2 and peer.applied == 1
    assert peer.exchanges[-1] == (
        (SECOND, "owner-2") if scenario == "migration" else (FIRST, "owner-1")
    )
    assert [p["method"] for p, _ in peer.posts] == (
        (["server/discover"] if mode == "auto" else [])
        + [
            "initialize",
            "notifications/initialized",
            "tools/list",
            "tools/list",
            "tools/call",
            "tools/call",
        ]
    )
    assert peer.posts[-1][0] == peer.posts[-2][0]
    assert peer.posts[-3][0] == peer.posts[-4][0]


@pytest.mark.parametrize(
    "at", ["register", "callback", "exchange", "writing", "replacement", "store_error"]
)
async def test_initial_login_cannot_outlive_the_initiating_owner_or_replace_a_new_grant(
    monkeypatch, tmp_path, at
):
    peer = Protected(at)
    path = tmp_path / "grant.json"
    provider = peer.provider(path)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=provider)
    original = mcp_auth.FileTokenStorage._write

    def write(storage, data):
        if at == "writing":
            peer.current = False
        elif at == "replacement":
            path.write_text('{"generation":2}')
        elif at == "store_error":
            raise PermissionError("synthetic store failure")
        original(storage, data)

    monkeypatch.setattr(mcp_auth.FileTokenStorage, "_write", write)
    with pytest.raises((mcp_conn.McpOperationError, PermissionError, ExceptionGroup)) as rejection:
        async with connected(target, connect_timeout_s=2):
            pytest.fail("login succeeded without current authority")
    expected = PermissionError if at == "store_error" else mcp_conn.McpOperationError
    assert isinstance(mcp_conn.unwrap(rejection.value), expected)
    assert not target.login_verified
    assert peer.methods == ["server/discover"]
    assert len(peer.exchanges) == (0 if at in {"register", "callback"} else 1)
    assert len(peer.authorizations) == (0 if at == "register" else 1)
    assert provider.context.current_tokens is None
    assert not mcp_auth.FileTokenStorage(path).signed_in()
    if at == "replacement":
        assert path.read_text() == '{"generation":2}'
    else:
        assert not path.exists()
    assert not list(tmp_path.glob(".auth-*.tmp"))
    if not peer.current:
        with pytest.raises(mcp_conn.McpOperationError, match="stale"):
            await peer.provider(path)._initialize()
    restored = Protected("new-owner").provider(path)
    await restored._initialize()
    assert restored.context.current_tokens is None


async def test_failed_unlink_is_not_success_and_the_old_provider_is_dead(monkeypatch, tmp_path):
    path = tmp_path / "grant.json"
    peer = Protected("scope")
    provider = peer.provider(path)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=provider)
    assert not target.login_verified
    async with connected(target, connect_timeout_s=2):
        assert target.login_verified
    store = mcp_auth.FileTokenStorage(path)
    assert store.signed_in()

    def denied(_path):
        raise PermissionError("test")

    with monkeypatch.context() as context:
        context.setattr(type(path), "unlink", denied)
        with pytest.raises(PermissionError):
            store.clear()
    assert store.signed_in()
    with pytest.raises(mcp_conn.McpOperationError, match="stale"):
        provider._add_auth_header(httpx2.Request("POST", ENDPOINT))
    assert store.clear() and not store.clear()


@pytest.mark.parametrize("method", ["GET", "DELETE", "POST"])
@pytest.mark.parametrize("status", [401, 403])
async def test_background_and_shutdown_requests_never_trigger_a_new_grant(
    monkeypatch, tmp_path, method, status
):
    peer = Protected("scope")
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    async with connected(target, connect_timeout_s=2):
        assert target.login_verified
    before = path.read_bytes()
    peer.issuer = SECOND
    attempted = []

    async def background(request):
        attempted.append(request.method)
        if str(request.url) == ENDPOINT:
            return peer.challenge(status)
        return await peer.response(request)

    async with httpx2.AsyncClient(
        auth=peer.provider(path), transport=httpx2.MockTransport(background), trust_env=False
    ) as client:
        kwargs = {"json": {"method": "notifications/initialized"}} if method == "POST" else {}
        with pytest.raises(mcp_conn.McpOperationError, match="disabled"):
            await client.request(method, ENDPOINT, **kwargs)
    assert attempted == [method] and not peer.reviews
    assert len(peer.exchanges) == len(peer.authorizations) == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "point", ["resource", "issuer", "registration", "scopes", "url", "token", "token_gzip"]
)
async def test_oauth_limits_precede_use_of_the_oversized_reply(monkeypatch, tmp_path, point):
    class Stream(httpx2.AsyncByteStream):
        async def __aiter__(self):
            yield gzip.compress(b"x" * 200_000)
            pytest.fail("decoder should have stopped at the limit")

    class Oversize(Protected):
        async def response(self, request):
            answer = await super().response(request)
            if answer.status_code not in (200, 201):
                return answer
            url = str(request.url)
            body = answer.json()
            if request.method == "GET" and request.url.host == "service.invalid":
                if point == "scopes":
                    body["scopes_supported"] = [f"read_{i}" for i in range(65)]
                elif point == "resource":
                    body["extra"] = "x" * 70_000
            elif request.method == "GET":
                if point == "issuer":
                    body["extra"] = "x" * 70_000
                elif point == "url":
                    body["authorization_endpoint"] += "/" + "x" * 17_000
            elif url.endswith("/register") and point == "registration":
                body["extra"] = "x" * 70_000
            elif url.endswith("/token"):
                if point == "token":
                    body["extra"] = "x" * 20_000
                elif point == "token_gzip":
                    return httpx2.Response(
                        200, headers={"Content-Encoding": "gzip"}, stream=Stream()
                    )
            return httpx2.Response(answer.status_code, json=body)

    peer = Oversize(point)
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    with pytest.raises(mcp_conn.McpOperationError, match="too_large"):
        async with connected(target, connect_timeout_s=2):
            pytest.fail("accepted oversized input")
    assert not path.exists() and not target.login_verified
    assert len(peer.authorizations) == len(peer.exchanges) == int(point.startswith("token"))
    assert peer.methods == ["server/discover"]


async def test_scope_step_up_after_restart_keeps_the_previous_requested_set(monkeypatch, tmp_path):
    peer = Protected("restart")
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    for attempt in range(2):
        target = mcp_conn.http_transport(
            ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path)
        )
        async with connected(target, connect_timeout_s=2) as conn:
            if attempt:
                await conn.list_tools()
                await conn.call_tool("write", {"value": 1}, limit_s=2)
    assert len(peer.reviews) == 1 and peer.applied == 1
    assert peer.reviews[0].previous_scopes == ("read",)
    assert set(peer.reviews[0].scopes) == {"read", "offline_access", "write"}
    assert peer.authorizations[-1]["scope"] == ["read offline_access write"]


@pytest.mark.parametrize(
    "conflict", ["multiple_headers", "repeated_scope", "duplicate_keys", "error_and_result"]
)
async def test_ambiguous_initial_challenge_cannot_open_a_browser(monkeypatch, tmp_path, conflict):
    class Ambiguous(Protected):
        def challenge(self, status):
            header = 'Bearer scope="read"'
            if conflict == "repeated_scope":
                header += ', scope="write"'
            headers = [("WWW-Authenticate", header)]
            if conflict == "multiple_headers":
                headers.append(("WWW-Authenticate", 'Bearer scope="other"'))
            body = b'{"error":"invalid_token"}'
            if conflict == "duplicate_keys":
                body = b'{"error":"unknown","error":"invalid_token"}'
            if conflict == "error_and_result":
                body = b'{"error":"invalid_token","result":"unknown"}'
            return httpx2.Response(status, headers=headers, content=body)

    peer = Ambiguous("initial")
    path = tmp_path / "grant.json"
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    target = mcp_conn.http_transport(ENDPOINT, headers=None, timeout_s=2, auth=peer.provider(path))
    with pytest.raises(mcp_conn.McpOperationError):
        async with connected(target, connect_timeout_s=2):
            pytest.fail("ambiguous login was accepted")
    assert peer.methods == ["server/discover"]
    assert not peer.authorizations and not peer.registrations and not peer.exchanges
    assert not path.exists()
