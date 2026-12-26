"""The script that lets the official MCP conformance scenarios test this product's client layer.

The scenarios themselves need Node and an npm package, so they are run by hand (`scripts/conformance.sh`).
What can be checked here is the script: that it has a handler for every scenario the runner names, that
the stand-ins for the owner and for the browser behave, and that its sign-in path works against a real
protected server.

让官方 MCP 一致性测试场景去测试本产品客户端层的那个脚本。

场景本身需要 Node 和一个 npm 包，所以是手动运行的（`scripts/conformance.sh`）。这里能检查的是脚本：它对运
行脚本点名的每个场景都有处理函数，替主人和替浏览器的东西行为正确，以及它的登录路径对着一个真实的受保护服
务器能走通。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import mcp_types as types
import pytest
import yaml

from oauth_server import Authority, MachineAuthority, Served, made_up, protected_server
from personal_agent.plugins.mcp_input import ActiveCall, Question

ROOT = Path(__file__).resolve().parents[1]
GIVEN_SECRET = made_up("given", "secret", "3c1d")


def _load():
    spec = importlib.util.spec_from_file_location(
        "conformance_client", ROOT / "scripts" / "conformance_client.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(ROOT / "scripts"))
        spec.loader.exec_module(module)
    return module


cc = _load()


# ---- the scenarios it answers ------------------------------------------------------------------------
# ---- 它回答的场景 ----
def test_every_frozen_case_has_an_explicit_handler_and_version():
    from conformance_cases import EXTRAS, JWT_CASE, LEGACY, MODERN, SCORED, UNSUPPORTED

    assert {k: len(v) for k, v in SCORED.items()} == {MODERN: 32, LEGACY: 18}
    assert len(set(SCORED[MODERN]) & set(SCORED[LEGACY])) == 15
    for version, names in SCORED.items():
        assert len(names) == len(set(names))
        for name in (*names, *EXTRAS, JWT_CASE):
            assert cc.valid_case(name, version) and cc.handler(name) is not None
    assert all(cc.handler(name) is None for name in UNSUPPORTED)
    assert cc.handler("auth/unknown") is None


def test_runner_requires_a_prepared_tree_and_does_not_auto_install():
    script = (ROOT / "scripts" / "conformance.sh").read_text(encoding="utf-8")
    assert "CONFORMANCE_DIR:?" in script and "conformance_supervisor.py" in script
    assert all(
        word not in script
        for word in ("npm install", "npm init", "npx ", "--expected-failures", "tee ")
    )


def test_the_scenarios_of_the_2026_07_28_revision_that_are_not_sign_in_have_a_handler():
    assert {
        "tools_call",
        "request-metadata",
        "sep-2322-client-request-state",
        "http-standard-headers",
        "http-custom-headers",
        "http-invalid-tool-headers",
        "json-schema-ref-no-deref",
        "json-schema-2020-12-preservation",
    } <= set(cc.SCENARIOS)


def test_every_failure_that_is_expected_says_why():
    # (Since 0.15.0 none is expected; whenever one is, it must say why.)
    # （0.15.0 起没有一个是预期的；以后只要有，就必须说明原因。）
    text = (ROOT / "scripts" / "conformance_expected.yml").read_text(encoding="utf-8")
    assert yaml.safe_load(text) == {"client": []}
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("  - "):
            assert lines[i - 1].lstrip().startswith("#"), f"{line!r} has no comment above it"


def test_every_sign_in_scenario_is_answered_by_the_sign_in_path_and_nothing_else_is():
    for name in (
        "auth/basic-cimd",
        "auth/pre-registration",
        "auth/client-credentials-basic",
        "auth/iss-wrong-issuer",
    ):
        assert cc.handler(name) is cc.sign_in_scenario
    assert cc.handler("tools_call") is cc.SCENARIOS["tools_call"]
    assert cc.handler("nothing-like-it") is None


def test_a_scenario_that_is_not_known_is_refused(monkeypatch, capsys):
    monkeypatch.setenv("MCP_CONFORMANCE_SCENARIO", "nothing-like-it")
    monkeypatch.setattr(sys, "argv", ["conformance_client.py", "http://127.0.0.1:9/mcp"])
    assert cc.main() == 2
    assert "no handler" in capsys.readouterr().err


def test_a_missing_address_is_refused(monkeypatch, capsys):
    monkeypatch.setenv("MCP_CONFORMANCE_SCENARIO", "tools_call")
    monkeypatch.setattr(sys, "argv", ["conformance_client.py"])
    assert cc.main() == 2
    assert "usage" in capsys.readouterr().err


# ---- what stands in for the owner --------------------------------------------------------------------
# ---- 替主人的东西 ----
def test_the_arguments_made_for_a_tool_fit_its_schema():
    tool = types.Tool(
        name="t",
        input_schema={
            "type": "object",
            "properties": {
                "count": {"type": "integer"},
                "ratio": {"type": "number"},
                "flag": {"type": "boolean"},
                "kind": {"enum": ["x", "y"]},
                "text": {"type": "string"},
                "loose": {},
            },
        },
    )
    assert cc.arguments_for(tool) == {
        "count": 1,
        "ratio": 1,
        "flag": True,
        "kind": "x",
        "text": "x",
        "loose": "x",
    }


async def test_the_script_answers_like_an_owner_who_says_yes():
    asker = cc.Scripted()
    call = ActiveCall(server="s", tool="t")
    needs = Question("form", "Which?", "how", "k1", 1.0, ("a", "b"), needs_text=True)
    free = Question("form", "Sure?", "how", "k2", 1.0)

    assert asker.present(call)
    assert (await asker.ask(call, needs)).text == "a=yes b=yes"
    assert (await asker.ask(call, free)).text == ""  # a bare yes: the defaults
    assert asker.questions == [needs, free]


async def test_what_the_script_does_during_a_question_is_done_before_it_answers():
    asker = cc.Scripted()
    done: list[str] = []

    async def meanwhile() -> None:
        done.append("something else")

    asker.during = meanwhile
    answer = await asker.ask(
        ActiveCall(server="s", tool="t"), Question("form", "Sure?", "how", "k", 1.0)
    )
    assert done == ["something else"] and answer.outcome == "answered"


# ---- what stands in for the browser ------------------------------------------------------------------
# ---- 替浏览器的东西 ----
AUTH_URL = "http://localhost:51234/authorize?state=xyz&redirect_uri=http%3A%2F%2F127.0.0.1%3A33418%2Fcallback"
CALLBACK = "http://127.0.0.1:33418/callback"


async def answering(monkeypatch, location=None, status=302):
    """Only one HTTP request, including on a malformed redirect."""
    calls = []

    def answer(request):
        calls.append(str(request.url))
        headers = [] if not location else [("Location", location)]
        return httpx2.Response(status, headers=headers)

    constructor = httpx2.AsyncClient
    transport = httpx2.MockTransport(answer)
    monkeypatch.setattr(httpx2, "AsyncClient", lambda **kw: constructor(transport=transport, **kw))
    browser = cc.Headless()
    browser.show(AUTH_URL)
    try:
        return await asyncio.wait_for(browser.wait(), 5)
    finally:
        await browser.close()
        assert calls == [AUTH_URL]


async def test_the_headless_browser_hands_over_the_code_in_the_redirect(monkeypatch):
    got = await answering(
        monkeypatch, CALLBACK + "?code=abc&state=xyz&iss=https%3A%2F%2Fissuer.example"
    )
    assert (got.code, got.state, got.iss) == ("abc", "xyz", "https://issuer.example")


async def test_the_headless_browser_reports_a_refusal(monkeypatch):
    with pytest.raises(RuntimeError, match="authorization refused"):
        await answering(monkeypatch, CALLBACK + "?error=access_denied&state=xyz")


async def test_the_headless_browser_reports_an_answer_that_is_no_redirect(monkeypatch):
    with pytest.raises(RuntimeError, match="answered 200"):
        await answering(monkeypatch, status=200)


@pytest.mark.parametrize(
    "location",
    [
        "http://localhost:33418/callback?code=abc&state=xyz",
        "http://127.0.0.1:33419/callback?code=abc&state=xyz",
        "http://127.0.0.1:33418/other?code=abc&state=xyz",
        CALLBACK + "?code=abc&state=xyz#fragment",
        CALLBACK + "?code=abc",
        CALLBACK + "?state=xyz&code=",
        CALLBACK + "?code=abc&state=wrong",
        CALLBACK + "?code=abc&code=second&state=xyz",
        CALLBACK + "?code=abc&state=xyz&state=xyz",
        CALLBACK + "?code=abc&state=xyz&iss=first&iss=second",
    ],
)
async def test_callback_target_and_single_state_are_required(monkeypatch, location):
    with pytest.raises(ValueError):
        await answering(monkeypatch, location)


@asynccontextmanager
async def local_service(monkeypatch, *, machine=None, revision="2026-07-28"):
    """Use the real SDK and OAuth endpoints, routing both origins to ASGI in memory."""
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.routing import Route

    base = "http://127.0.0.1:51239"
    authority = Authority()
    origins = {}
    if machine is None:
        server = protected_server(base, authority)
    else:
        machine.issuer = "http://127.0.0.1:51240"
        server = protected_server(base, issuer=machine.issuer, verifier=machine)
        issuer = Starlette(
            routes=[
                Route("/.well-known/oauth-authorization-server", machine.metadata),
                Route("/token", machine.token, methods=["POST"]),
            ]
        )
        origins[51240] = httpx2.ASGITransport(app=issuer)
    asgi = server.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(allowed_hosts=["127.0.0.1:51239"]),
    )
    origins[51239] = httpx2.ASGITransport(app=asgi)
    seen = []

    async def local(_http, request):
        assert request.url.scheme == "http" and request.url.host == "127.0.0.1"
        assert request.url.port in origins and request.url.path != "/callback"
        seen.append(request.url.path)
        return await origins[request.url.port].handle_async_request(request)

    with monkeypatch.context() as patch:
        patch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", local)
        patch.setenv("MCP_CONFORMANCE_PROTOCOL_VERSION", revision)
        patch.setenv("MCP_CONFORMANCE_SCENARIO", "auth/metadata-default")
        patch.delenv("MCP_CONFORMANCE_CONTEXT", raising=False)
        patch.setattr(cc, "NEGOTIATED", None)
        async with asgi.router.lifespan_context(asgi), asyncio.timeout(10):
            yield Served(base + "/mcp", authority, server, base), seen


@pytest.mark.parametrize("revision", ["2026-07-28", "2025-11-25"])
async def test_scripted_authorization_against_sdk_in_memory(revision, tmp_path, monkeypatch):
    async with local_service(monkeypatch, revision=revision) as (served, seen):
        await cc.signed_in(served.url, tmp_path, tool="whoami")
        assert revision == cc.NEGOTIATED
    assert served.authority.registrations == len(served.authority.asked) == 1
    assert seen.count("/authorize") == seen.count("/token") == 1
    assert "/callback" not in seen and (tmp_path / "tokens.json").is_file()


# ---- signing in, against a real protected server -----------------------------------------------------
# ---- 登录，对着一个真实的受保护服务器 ----
async def test_the_sign_in_path_works_against_a_real_protected_server(tmp_path, monkeypatch):
    async with local_service(monkeypatch) as (served, _):
        await cc.signed_in(served.url, tmp_path, tool="whoami")

    kept = (tmp_path / "tokens.json").read_text(encoding="utf-8")
    assert "access_token" in kept  # the sign-in went through the product's own token file


async def test_a_client_id_document_is_what_the_sign_in_path_offers_a_provider_that_reads_them(
    tmp_path,
    monkeypatch,
):
    # The harness always has an address for its client ID document (the owner of a real agent writes
    # theirs into `[mcp] client_metadata_url`); a provider that does not read them is signed in to by
    # registering, as before.
    # 脚手架总有一个客户端 ID 文档的地址（真实 agent 的主人把自己的写进 `[mcp] client_metadata_url`）；
    # 不读文档的提供方，照旧靠注册来登录。
    async with local_service(monkeypatch) as (served, _):
        await cc.signed_in(served.url, tmp_path, tool="whoami")

    assert cc.CIMD_URL.startswith("https://") and cc.CIMD_URL.count("/") >= 3
    assert served.authority.registrations == 1  # this provider does not read client documents


async def test_what_a_scenario_hands_over_is_used_as_a_pre_registered_client(tmp_path, monkeypatch):
    from mcp.shared.auth import OAuthClientInformationFull

    from personal_agent.plugins import mcp_auth

    async with local_service(monkeypatch) as (served, _):
        served.authority.clients["given"] = OAuthClientInformationFull.model_validate(
            {
                "client_id": "given",
                "client_secret": GIVEN_SECRET,
                "redirect_uris": [mcp_auth.redirect_uri(cc.PORT)],
                "token_endpoint_auth_method": "client_secret_basic",
                "scope": "mcp",
            }
        )
        handed_over = {
            "client_id": "given",
            "client_secret": GIVEN_SECRET,
            "issuer": served.issuer,
        }
        monkeypatch.setenv("MCP_CONFORMANCE_CONTEXT", json.dumps(handed_over))
        await cc.signed_in(served.url, tmp_path, tool="whoami")

    assert served.authority.registrations == 0  # no one was registered: the given client was used
    assert GIVEN_SECRET not in (tmp_path / "tokens.json").read_text(encoding="utf-8")


async def test_the_authorization_server_is_read_from_what_the_protected_server_names(monkeypatch):
    machine = MachineAuthority()
    async with local_service(monkeypatch, machine=machine) as (served, _):
        named = await cc.authorization_server_of(served.url)

    assert named.rstrip("/") == machine.issuer


async def test_an_agent_that_signs_in_as_itself_proves_who_it_is_with_the_secret_it_was_given(
    tmp_path,
    monkeypatch,
):
    machine = MachineAuthority()
    async with local_service(monkeypatch, machine=machine) as (served, _):
        await cc.signed_in_as_itself(
            served.url,
            tmp_path,
            {"client_id": machine.client_id, "client_secret": machine.secret},
            tool="whoami",
        )

    assert machine.proofs == ["client_secret_basic"]
    assert machine.secret not in (tmp_path / "tokens.json").read_text(encoding="utf-8")


def test_one_use_storage_never_reads_or_writes_a_grant_file(tmp_path):
    storage = cc.MemoryGrant(tmp_path / "tokens.json")
    assert not storage.signed_in() and storage.revision() is None
    storage._write({"tokens": {"access_token": "placeholder"}})
    assert storage.signed_in() and storage.revision()
    with pytest.raises(RuntimeError, match="unexpected signing data"):
        storage._write({"signing_key": "placeholder"})
    assert storage.clear() and not storage.signed_in()
    assert storage.revision() is None and not list(tmp_path.iterdir())


async def test_an_agent_that_signs_in_as_itself_proves_who_it_is_with_the_key_it_was_given(
    tmp_path,
    monkeypatch,
):
    from test_mcp_oauth_hosted import pair

    private, public = pair("p256")
    machine = MachineAuthority(methods=frozenset({"private_key_jwt"}), public_key=public)
    async with local_service(monkeypatch, machine=machine) as (served, _):
        await cc.signed_in_as_itself(
            served.url,
            tmp_path,
            {"client_id": machine.client_id, "private_key_pem": private},
            tool="whoami",
        )

    assert machine.proofs == ["private_key_jwt"]
    assert not list(tmp_path.iterdir())
