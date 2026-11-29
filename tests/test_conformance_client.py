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
import re
import sys
from pathlib import Path

import mcp_types as types
import pytest
import yaml

from oauth_server import MachineAuthority, made_up, serving, serving_machine
from personal_agent.plugins.mcp_input import ActiveCall, Question

ROOT = Path(__file__).resolve().parents[1]
GIVEN_SECRET = made_up("given", "secret", "3c1d")


def _load():
    spec = importlib.util.spec_from_file_location(
        "conformance_client", ROOT / "scripts" / "conformance_client.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


cc = _load()


# ---- the scenarios it answers ------------------------------------------------------------------------
# ---- 它回答的场景 ----
def test_every_scenario_the_runner_script_names_has_a_handler():
    # A loop over `$passed` names no scenario itself: the suite says which passed. The other loop
    # names the older handshake's scenarios, and those need a handler here.
    # 遍历 `$passed` 的那个循环自己没有点名任何场景（通过了哪些，是套件说的）；另一个循环点名的是更老的
    # 握手的场景，这些在这里要有处理。
    text = (ROOT / "scripts" / "conformance.sh").read_text(encoding="utf-8")
    loops = re.findall(r"for scenario in ([^;]+); do", text)
    named = {word for loop in loops for word in loop.split() if not word.startswith("$")}
    assert named, "the script names no scenario of its own"
    assert named <= set(cc.SCENARIOS)
    assert {"initialize", "sse-retry"} <= named


def test_the_runner_script_runs_each_scenario_that_passed_once_more_on_its_own():
    # The suite counts checks, so a client that passes them all and then dies is still a tick in its
    # summary; only a run of the scenario alone reports that.
    # 套件数的是检查项，所以全过检查之后崩掉的客户端，在它的汇总里仍然是一个 ✓；只有把场景单独再跑
    # 一遍，才报得出来。
    text = (ROOT / "scripts" / "conformance.sh").read_text(encoding="utf-8")
    assert re.search(r"for scenario in \$passed; do", text)
    assert "CLIENT EXITED WITH ERROR" in text
    assert "OVERALL: PASSED" in text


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
        "auth/client-credentials-jwt",
        "auth/iss-wrong-issuer",
        "auth/dpop",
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
async def answering(location: str | None, status: int = 302):
    """A web server on this machine that answers any request with a redirect (or without one)."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        where = f"Location: {location}\r\n" if location else ""
        writer.write(
            f"HTTP/1.1 {status} X\r\n{where}Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"http://127.0.0.1:{port}/authorize"


async def test_the_headless_browser_hands_over_the_code_in_the_redirect():
    server, address = await answering(
        "http://127.0.0.1:33418/callback?code=abc&state=xyz&iss=https%3A%2F%2Fissuer.example"
    )
    try:
        browser = cc.Headless()
        browser.show(address)
        got = await asyncio.wait_for(browser.wait(), 5)
    finally:
        server.close()
    assert (got.code, got.state, got.iss) == ("abc", "xyz", "https://issuer.example")


async def test_the_headless_browser_reports_a_refusal():
    server, address = await answering("http://127.0.0.1:33418/callback?error=access_denied")
    try:
        browser = cc.Headless()
        browser.show(address)
        with pytest.raises(RuntimeError, match="refused: access_denied"):
            await asyncio.wait_for(browser.wait(), 5)
    finally:
        server.close()


async def test_the_headless_browser_reports_an_answer_that_is_no_redirect():
    server, address = await answering(None, status=200)
    try:
        browser = cc.Headless()
        browser.show(address)
        with pytest.raises(RuntimeError, match="answered 200"):
            await asyncio.wait_for(browser.wait(), 5)
    finally:
        server.close()


# ---- signing in, against a real protected server -----------------------------------------------------
# ---- 登录，对着一个真实的受保护服务器 ----
async def test_the_sign_in_path_works_against_a_real_protected_server(tmp_path):
    async with serving() as served:
        await cc.signed_in(served.url, tmp_path, tool="whoami")

    kept = (tmp_path / "tokens.json").read_text(encoding="utf-8")
    assert "access_token" in kept  # the sign-in went through the product's own token file


async def test_a_client_id_document_is_what_the_sign_in_path_offers_a_provider_that_reads_them(
    tmp_path,
):
    # The harness always has an address for its client ID document (the owner of a real agent writes
    # theirs into `[mcp] client_metadata_url`); a provider that does not read them is signed in to by
    # registering, as before.
    # 脚手架总有一个客户端 ID 文档的地址（真实 agent 的主人把自己的写进 `[mcp] client_metadata_url`）；
    # 不读文档的提供方，照旧靠注册来登录。
    async with serving() as served:
        await cc.signed_in(served.url, tmp_path, tool="whoami")

    assert cc.CIMD_URL.startswith("https://") and cc.CIMD_URL.count("/") >= 3
    assert served.authority.registrations == 1  # this provider does not read client documents


async def test_what_a_scenario_hands_over_is_used_as_a_pre_registered_client(tmp_path, monkeypatch):
    from mcp.shared.auth import OAuthClientInformationFull

    from personal_agent.plugins import mcp_auth

    async with serving() as served:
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


async def test_the_authorization_server_is_read_from_what_the_protected_server_names(tmp_path):
    machine = MachineAuthority()
    async with serving_machine(machine) as served:
        named = await cc.authorization_server_of(served.url)

    assert named.rstrip("/") == machine.issuer


async def test_an_agent_that_signs_in_as_itself_proves_who_it_is_with_the_secret_it_was_given(
    tmp_path,
):
    machine = MachineAuthority()
    async with serving_machine(machine) as served:
        await cc.signed_in_as_itself(
            served.url,
            tmp_path,
            {"client_id": machine.client_id, "client_secret": machine.secret},
        )

    assert machine.proofs == ["client_secret_basic"]
    assert machine.secret not in (tmp_path / "tokens.json").read_text(encoding="utf-8")


async def test_an_agent_that_signs_in_as_itself_proves_who_it_is_with_the_key_it_was_given(
    tmp_path,
):
    from test_mcp_oauth_hosted import pair

    private, public = pair("p256")
    machine = MachineAuthority(methods=frozenset({"private_key_jwt"}), public_key=public)
    async with serving_machine(machine) as served:
        await cc.signed_in_as_itself(
            served.url,
            tmp_path,
            {"client_id": machine.client_id, "private_key_pem": private},
        )

    assert machine.proofs == ["private_key_jwt"]
    assert "PRIVATE KEY" not in (tmp_path / "tokens.json").read_text(encoding="utf-8")
