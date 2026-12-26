"""Synthetic OAuth storage, callbacks and transport. No server, credentials or browser."""

from __future__ import annotations

import asyncio
import io
import json
import threading

import httpx2
import pytest
from mcp.client.auth import OAuthFlowError
from mcp.shared.auth import OAuthMetadata, OAuthToken

from personal_agent.config import McpServerConfig
from personal_agent.plugins import mcp_auth, mcp_wire

SERVER = "https://server.invalid/mcp"
ISSUER = "https://issuer.invalid"


class MemoryWriter:
    def __init__(self):
        self.output = b""
        self.closed = False

    def write(self, data):
        self.output += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True


async def reply(callback, request):
    reader = asyncio.StreamReader()
    reader.feed_data(request + b"\r\nHost: localhost\r\n\r\n")
    reader.feed_eof()
    writer = MemoryWriter()
    await callback._serve(reader, writer)
    assert writer.closed
    return writer.output


@pytest.mark.parametrize(
    "bad",
    [
        b"GET /callback?code=first&state=s&padding=" + b"a" * 16384 + b"&code=second HTTP/1.1",
        b"GET /callback?code=first&state=s",
        b"GET /callback?code=first&state=s HTTP/1.1 extra",
        b"GET /callback?code=first&state=s#more HTTP/1.1",
    ],
)
async def test_whole_callback_request_must_be_valid_before_accepting_it(bad):
    callback = mcp_auth.LoopbackCallback(33418)
    callback._result = asyncio.get_running_loop().create_future()
    page = await reply(callback, bad)
    assert b" 200 " not in page and not callback._result.done()
    ok = await reply(callback, b"GET /callback?code=valid&state=s HTTP/1.1")
    assert b" 200 " in ok and b"You can close this tab" in ok and b"Signed in" not in ok
    assert (await callback.wait()).code == "valid"


@pytest.mark.parametrize("prefix", [" " * 16384, "https://test.invalid/" + "非" * 5500 + "?"])
def test_paste_limit_applies_before_stripping_or_extracting_the_query(prefix):
    with pytest.raises(OAuthFlowError):
        mcp_auth.parse_callback_text(prefix + "code=abc&state=s")


def test_limit_the_read_itself_even_when_standard_input_has_no_file_descriptor():
    class Source(io.StringIO):
        def readline(self, size=-1):
            assert 0 < size <= mcp_auth.MAX_REQUEST_BYTES + 1
            return super().readline(size)

    with pytest.raises(OAuthFlowError):
        mcp_auth.read_line(threading.Event(), Source("code=abc&state=s&x=" + "x" * 16384 + "\n"))
    assert mcp_auth.read_line(threading.Event(), Source("pasted\n")) == "pasted\n"


def test_a_query_containing_an_issuer_url_remains_a_query():
    reply = mcp_auth.parse_callback_text("code=test&state=s&iss=https://issuer.invalid")
    assert (reply.code, reply.state, reply.iss) == ("test", "s", "https://issuer.invalid")


def provider(
    path, *, url=SERVER, client="owner", issuer=ISSUER, scopes=("read",), interactive=None
):
    cfg = McpServerConfig.model_validate(
        {
            "name": "demo",
            "transport": "http",
            "url": url,
            "auth": "oauth",
            "oauth_client_id": client,
            "oauth_issuer": issuer,
            "oauth_scopes": list(scopes),
        }
    )
    return mcp_auth.build_provider(
        cfg,
        url=url,
        port=33418,
        storage=mcp_auth.FileTokenStorage(path, client_id=client, issuer=issuer),
        interactive=interactive,
    )


async def issue(path):
    auth = provider(path)
    await auth._initialize()
    auth.context.auth_server_url = ISSUER
    auth.context.oauth_metadata = OAuthMetadata.model_validate(
        {
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/authorize",
            "token_endpoint": ISSUER + "/token",
        }
    )
    await auth._handle_token_response(
        httpx2.Response(
            200,
            json={
                "access_token": "synthetic-access",
                "refresh_token": "synthetic-refresh",
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": "read",
            },
        )
    )
    return auth


@pytest.mark.parametrize(
    "change",
    ["same", "client", "issuer", "url", "scope", "unbound", "wrong_binding", "wrong_request"],
)
async def test_stored_access_and_refresh_must_belong_to_this_grant(tmp_path, change):
    path = tmp_path / "auth.json"
    await issue(path)
    if change in ("unbound", "wrong_binding", "wrong_request"):
        data = json.loads(path.read_text())
        if change == "unbound":
            data["tokens"].pop("bound_issuer")
            data["tokens"].pop("bound_client_id")
        elif change == "wrong_request":
            data["requested_scope"] = "read write"
        else:
            data["tokens"]["bound_issuer"] = "https://elsewhere.invalid"
        path.write_text(json.dumps(data))
    options = {
        "client": {"client": "changed"},
        "issuer": {"issuer": "https://other.invalid"},
        "url": {"url": "https://changed.invalid/mcp"},
        "scope": {"scopes": ["read", "write"]},
    }.get(change, {})
    auth = provider(path, **options)
    await auth._initialize()
    if change == "same":
        assert auth.context.is_token_valid() and auth._may_refresh()
    else:
        assert auth.context.current_tokens is None
        assert not auth._may_refresh()


async def test_token_response_cannot_enlarge_the_requested_scope(tmp_path):
    path = tmp_path / "auth.json"
    auth = await issue(path)
    before = path.read_bytes()
    with pytest.raises(OAuthFlowError, match="scope"):
        await auth._store_tokens(
            OAuthToken(
                access_token="synthetic-expanded",
                token_type="Bearer",
                scope="read admin",
            )
        )
    assert path.read_bytes() == before


async def reviewed_whoami(app):
    """Use the real Hub binding and definition review in the existing OAuth fixtures."""
    from types import SimpleNamespace

    from personal_agent.harness.runctx import Origin, RunContext

    state = app.mcp.state_of("cloud")
    ctx = SimpleNamespace(
        context=RunContext(app, "oauth-run", "oauth-session", "full", Origin("web")),
        tool_call_id="oauth-whoami",
    )
    assert state.conn is not None
    call = app.mcp.new_call(state, "whoami", ctx)
    async with app.mcp.running(state, call):
        return await state.conn.call_tool("whoami", {}, limit_s=10)


@pytest.mark.parametrize("field", ["iss", "state", "code"])
def test_ambiguous_callback_fields_are_rejected(field):
    with pytest.raises(OAuthFlowError, match=r"^ambiguous authorization response$"):
        mcp_auth.parse_callback_text(f"code=one&state=s&iss=i&{field}=private-marker")


@pytest.mark.parametrize("cause", ["state", "iss", "missing"])
async def test_real_sdk_oauth_callback_validation_never_echoes_values(tmp_path, cause):
    from urllib.parse import parse_qs, urlsplit

    from mcp.shared.auth import AuthorizationCodeResult

    shown = []

    class Reply:
        async def wait(self):
            state = parse_qs(urlsplit(shown[0]).query)["state"][0]
            return AuthorizationCodeResult(
                code="synthetic",
                state="private-marker" if cause == "state" else state,
                iss=None if cause == "missing" else "https://private-marker.invalid",
            )

    path = tmp_path / "auth.json"
    auth = provider(
        path,
        interactive=mcp_auth.Interactive(show=shown.append, callback=Reply(), open_browser=False),
    )
    await auth._initialize()
    auth.context.oauth_metadata = OAuthMetadata.model_validate(
        {
            "issuer": ISSUER,
            "authorization_endpoint": ISSUER + "/authorize",
            "token_endpoint": ISSUER + "/token",
            "authorization_response_iss_parameter_supported": True,
            "code_challenge_methods_supported": ["S256"],
        }
    )
    with pytest.raises(OAuthFlowError) as failed:
        await auth._perform_authorization()
    assert str(failed.value) == (
        "State parameter mismatch" if cause == "state" else "authorization response issuer mismatch"
    )
    assert not path.exists() and len(shown) == 1


async def test_refresh_preserves_the_grant_and_never_accepts_scope_expansion(tmp_path):
    path = tmp_path / "auth.json"
    await issue(path)
    auth = provider(path)
    await auth._initialize()
    assert await auth._select_scopes(["read", "write"]) == ["read"]
    assert await auth._handle_refresh_response(
        httpx2.Response(
            200, json={"access_token": "replacement", "token_type": "Bearer", "expires_in": 3600}
        )
    )
    fresh = provider(path)
    await fresh._initialize()
    assert fresh.context.current_tokens.access_token == "replacement"
    assert fresh.context.current_tokens.scope == "read"
    assert fresh._may_refresh()
    before = path.read_bytes()
    with pytest.raises(OAuthFlowError, match="scope"):
        await fresh._handle_refresh_response(
            httpx2.Response(
                200,
                json={"access_token": "expanded", "token_type": "Bearer", "scope": "read write"},
            )
        )
    assert path.read_bytes() == before


async def test_failed_refresh_does_not_write_or_echo_a_remote_reason(tmp_path, caplog):
    path = tmp_path / "auth.json"
    auth = await issue(path)
    before = path.read_bytes()
    reason = "private-marker"
    assert not await auth._handle_refresh_response(httpx2.Response(401, text=reason))
    assert auth.context.current_tokens is None
    with pytest.raises(OAuthFlowError, match="HTTP 401") as error:
        await auth._handle_token_response(httpx2.Response(401, text=reason))
    assert reason not in caplog.text + str(error.value)
    assert path.read_bytes() == before


@pytest.mark.parametrize("operation", ["send", "refresh", "accept"])
async def test_signout_invalidates_a_live_provider_even_during_refresh(tmp_path, operation):
    path = tmp_path / "auth.json"
    auth = await issue(path)
    request = httpx2.Request("POST", SERVER)
    assert mcp_auth.FileTokenStorage(path).clear()
    with pytest.raises(mcp_auth.NeedsLogin):
        if operation == "send":
            auth._add_auth_header(request)
        elif operation == "refresh":
            await auth._refresh_token()
        else:
            await auth._handle_refresh_response(
                httpx2.Response(
                    200, json={"access_token": "late", "token_type": "Bearer", "scope": "read"}
                )
            )
    assert "authorization" not in request.headers
    assert not path.exists()
    assert auth.context.current_tokens is None and auth.login_needed


async def test_auth_file_limits_reject_the_whole_new_or_existing_document(tmp_path):
    path = tmp_path / "grant.json"
    await issue(path)
    before = path.read_bytes()
    store = mcp_auth.FileTokenStorage(path)
    with pytest.raises(mcp_wire.McpOperationError, match="too_large"):
        await store.set_tokens(
            OAuthToken(access_token="x" * mcp_auth.MAX_AUTH_FILE_BYTES, token_type="Bearer")
        )
    assert path.read_bytes() == before
    oversized = before + b" " * mcp_auth.MAX_AUTH_FILE_BYTES
    path.write_bytes(oversized)
    assert not store.signed_in()
    with pytest.raises(mcp_wire.McpOperationError, match="too_large"):
        await provider(path)._initialize()
    with pytest.raises(mcp_wire.McpOperationError, match="too_large"):
        await store.set_tokens(OAuthToken(access_token="another", token_type="Bearer"))
    assert path.read_bytes() == oversized
    assert store.clear()


async def test_an_ordinary_refresh_preserves_the_published_account(tmp_path):
    path = tmp_path / "grant.json"
    await issue(path)
    store = mcp_auth.FileTokenStorage(path)
    assert store.login_epoch() == ""
    epoch = "published." + "d" * 32
    path.write_text(json.dumps({**json.loads(path.read_bytes()), "login_epoch": epoch}))
    restored = provider(path)
    await restored._initialize()
    assert await restored._handle_refresh_response(
        httpx2.Response(
            200, json={"access_token": "fresh", "token_type": "Bearer", "scope": "read"}
        )
    )
    assert store.login_epoch() == epoch
    path.write_text(json.dumps({"login_epoch": "malformed"}))
    assert store.login_epoch() == "invalid"


@pytest.mark.parametrize("operation", ["GET", "DELETE", "refresh", "late_token", "hook"])
async def test_bound_account_revision_invalidates_a_provider_without_changing_its_file(
    tmp_path, operation
):
    path = tmp_path / "grant.json"
    await issue(path)
    before = path.read_bytes()
    live = True

    def current():
        if not live:
            raise ValueError("private reason")

    auth = provider(path)
    auth.bind_authority(current)
    await auth._initialize()
    sent = []

    async def send(request):
        sent.append(request.method)
        return httpx2.Response(200)

    request = httpx2.Request("GET", SERVER)
    auth._add_auth_header(request)
    assert request.headers.get("authorization")
    permits = mcp_wire.SendPermits(auth=auth)
    live = False
    with pytest.raises(mcp_wire.McpOperationError, match=r"^stale$"):
        if operation in {"GET", "DELETE"}:
            async with httpx2.AsyncClient(
                transport=httpx2.MockTransport(send), auth=auth, trust_env=False
            ) as client:
                await client.request(operation, SERVER)
        elif operation == "refresh":
            await auth._refresh_token()
        elif operation == "late_token":
            await auth._handle_refresh_response(
                httpx2.Response(
                    200, json={"access_token": "late", "token_type": "Bearer", "scope": "read"}
                )
            )
        else:
            await permits.on_request(request)
    assert not sent and path.read_bytes() == before
    assert auth.context.current_tokens is None
