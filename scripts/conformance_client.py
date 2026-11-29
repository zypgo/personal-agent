#!/usr/bin/env python3
"""The official MCP conformance scenarios, run against this product's own connection layer.

`@modelcontextprotocol/conformance` plays a server (and, for sign-in, an authorization server); this
script is the client it tests. It does not reimplement anything: every scenario goes through
`ClientConnection`, the same class the hub connects with, and the sign-in scenarios through the same
OAuth provider and token file as `pa mcp login` (`mcp_auth`). Only two things are stand-ins: the
questions a server asks are answered by a script instead of the owner, and the browser is a plain
HTTP request (the harness's authorization server answers an authorization request with a redirect
at once, which is read rather than followed).

    cd /tmp/pa-conformance && npm install @modelcontextprotocol/conformance@0.2.0-alpha.12
    node_modules/.bin/conformance client --spec-version 2026-07-28 \\
        --command "uv run --project REPO python REPO/scripts/conformance_client.py" --scenario tools_call

Nothing here runs in the test suite (it needs Node and the npm package). Which scenarios pass, and
which are left out on purpose, is in docs/MCP.md.

官方的 MCP 一致性测试场景，对着本产品自己的连接层跑。

`@modelcontextprotocol/conformance` 扮演服务器（登录场景里还扮演授权服务器）；这个脚本是被它测试的客
户端。它什么也没有重新实现：每个场景都经过 `ClientConnection`（中枢连接时用的同一个类），登录场景则经
过和 `pa mcp login` 相同的 OAuth 提供者和令牌文件（`mcp_auth`）。只有两处是替身：服务器问的问题，由脚本
而不是主人回答；浏览器是一个普通的 HTTP 请求（测试工具的授权服务器收到授权请求，立刻回一个重定向，我们
读它，而不是跟随它）。

这些在测试套件里不会运行（需要 Node 和那个 npm 包）。哪些场景通过、哪些有意不做，写在 docs/MCP.md 里。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import mcp_types as types
from mcp.shared.auth import AuthorizationCodeResult

from personal_agent.config import McpServerConfig
from personal_agent.plugins import mcp_auth
from personal_agent.plugins.mcp_conn import ClientConnection, Handlers, http_transport
from personal_agent.plugins.mcp_input import ActiveCall, Answer, Broker, Question
from personal_agent.plugins.mcp_tasks import TasksExtension

Scenario = Callable[[str], Awaitable[None]]
SCENARIOS: dict[str, Scenario] = {}
NAME = "conformance"
PORT = 33418


def scenario(*names: str) -> Callable[[Scenario], Scenario]:
    def register(run: Scenario) -> Scenario:
        for name in names:
            SCENARIOS[name] = run
        return run

    return register


def say(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


# ---- what stands in for the owner ------------------------------------------------------------------
# ---- 替主人的东西 ----
class Scripted:
    """Answers every question the server asks, the way an owner who says yes would: with the
    defaults when the form has them, else the word "yes" for each field it names.

    回答服务器问的每一个问题，像一个说“好”的主人那样：表单有默认值就用默认值，否则对它列出的每个字段
    都答“yes”。
    """

    def __init__(self) -> None:
        self.questions: list[Question] = []
        self.during: Callable[[], Awaitable[None]] | None = None

    def present(self, call: ActiveCall) -> bool:
        return True

    async def ask(self, call: ActiveCall, question: Question) -> Answer:
        self.questions.append(question)
        say(f"asked: {question.summary}")
        if self.during is not None:
            await self.during()
        if question.needs_text:
            return Answer("answered", " ".join(f"{name}=yes" for name in question.fields))
        return Answer("answered", "")


def config(url: str, **fields: Any) -> McpServerConfig:
    return McpServerConfig(name=NAME, transport="http", url=url, **fields)


@asynccontextmanager
async def connected(
    url: str, *, auth: Any = None, asker: Scripted | None = None, wait_s: float = 30.0
) -> AsyncIterator[ClientConnection]:
    handlers = Handlers()
    if asker is not None:
        call = ActiveCall(server=NAME, tool="conformance")
        handlers = Broker(config(url), find=lambda: call, asker=asker).handlers()
    # What the hub always adds when a server's `tasks` is on (the default), so the scenarios see the
    # client as it really connects.
    # 一个服务器的 `tasks` 打开时（默认）中枢总会加上的东西，这样场景看到的，是真实连接时的客户端。
    handlers.extensions.append(TasksExtension(server=NAME, wait_s=5.0))
    conn = ClientConnection(
        http_transport(url, headers=None, timeout_s=20.0, auth=auth),
        name=NAME,
        mode="auto",
        handlers=handlers,
        connect_timeout_s=wait_s,
        call_timeout_s=20.0,
        listen=False,
    )
    await conn.start()
    say(f"connected: protocol {conn.facts.protocol or '?'}, server {conn.facts.name or '?'}")
    try:
        yield conn
    finally:
        await conn.aclose()


async def call(
    conn: ClientConnection, name: str, arguments: dict[str, Any]
) -> types.CallToolResult:
    result = await conn.call_tool(name, arguments, limit_s=20.0)
    say(f"called {name}: {'error' if result.is_error else 'ok'}")
    return result


# ---- the plain ones --------------------------------------------------------------------------------
# ---- 基本的几个 ----
@scenario("initialize", "tools_call", "tools-call")
async def basic(url: str) -> None:
    async with connected(url) as conn:
        tools = await conn.list_tools()
        say(f"listed {len(tools)} tool(s)")
        if tools:
            await call(conn, tools[0].name, {"a": 2, "b": 3})


@scenario("sse-retry")
async def reconnects(url: str) -> None:
    # The server closes the stream in the middle of this call, and sends the result only to a
    # client that comes back for it (with the id of the last event it saw).
    # 服务器在这次调用中途关掉流，只会把结果发给回来取的客户端（带着它见过的最后一个事件的编号）。
    async with connected(url) as conn:
        await call(conn, "test_reconnection", {})


@scenario("request-metadata")
async def metadata(url: str) -> None:
    async with connected(url) as conn:
        await conn.list_tools()


@scenario("json-schema-ref-no-deref")
async def no_deref(url: str) -> None:
    async with connected(url) as conn:
        await conn.list_tools()


@scenario("json-schema-2020-12-preservation")
async def schema_kept(url: str) -> None:
    async with connected(url) as conn:
        tools = await conn.list_tools()
        focal = next((t for t in tools if t.name == "json_schema_2020_12_tool"), None)
        if focal is None:
            raise RuntimeError("the tool json_schema_2020_12_tool is not listed")
        await call(conn, "json_schema_echo", {"schema": focal.input_schema})


# ---- what a server may ask in the middle of a call -------------------------------------------------
# ---- 服务器在调用中途可以问什么 ----
@scenario("elicitation-sep1034-client-defaults", "elicitation-defaults")
async def defaults(url: str) -> None:
    asker = Scripted()
    async with connected(url, asker=asker) as conn:
        tools = await conn.list_tools()
        for tool in tools:
            await call(conn, tool.name, {})
    say(f"{len(asker.questions)} question(s) were put to the owner")


@scenario("sep-2322-client-request-state")
async def request_state(url: str) -> None:
    asker = Scripted()
    async with connected(url, asker=asker) as conn:
        await conn.list_tools()

        async def unrelated() -> None:
            await call(conn, "test_mrtr_unrelated", {})

        asker.during = unrelated
        await call(conn, "test_mrtr_echo_state", {})
        asker.during = None
        await call(conn, "test_mrtr_no_state", {})
        await call(conn, "test_mrtr_no_result_type", {})


# ---- headers ---------------------------------------------------------------------------------------
# ---- 请求头 ----
@scenario("http-standard-headers", "http-custom-headers", "http-invalid-tool-headers")
async def headers(url: str) -> None:
    async with connected(url) as conn:
        tools = await conn.list_tools()
        say(f"listed {len(tools)} tool(s)")
        asked = context().get("toolCalls")
        if isinstance(asked, list):
            # The scenario says which calls it wants to see, with the arguments to use.
            # 场景会说明它想看到哪些调用、用什么参数。
            for item in asked:
                await call(conn, str(item["name"]), dict(item.get("arguments") or {}))
        else:
            for tool in tools:
                await call(conn, tool.name, arguments_for(tool))
        if conn.facts.resources:
            listed = await conn.list_resources()
            for resource in listed.resources[:1]:
                await conn.read_resource(str(resource.uri))
        if conn.facts.prompts:
            listed_prompts = await conn.list_prompts()
            for prompt in listed_prompts.prompts[:1]:
                await conn.get_prompt(prompt.name, {a.name: "x" for a in prompt.arguments or []})


def arguments_for(tool: types.Tool) -> dict[str, Any]:
    """Something that fits the tool's schema, so a server that checks its input is satisfied.

    一份符合工具 schema 的参数，好让检查输入的服务器满意。
    """
    values: dict[str, Any] = {}
    for key, spec in (tool.input_schema.get("properties") or {}).items():
        kind = spec.get("type") if isinstance(spec, dict) else None
        if isinstance(spec, dict) and "enum" in spec and spec["enum"]:
            values[key] = spec["enum"][0]
        elif kind == "integer" or kind == "number":
            values[key] = 1
        elif kind == "boolean":
            values[key] = True
        else:
            values[key] = "x"
    return values


# ---- signing in ------------------------------------------------------------------------------------
# ---- 登录 ----
class Headless:
    """The browser and the loopback page, in one: read the redirect the authorization server answers
    with, and hand the code in it to the provider.

    浏览器和回环页面合二为一：读授权服务器回答的重定向，把里面的授权码交给提供者。
    """

    def __init__(self) -> None:
        self._result: asyncio.Future[AuthorizationCodeResult] | None = None
        self.tasks: list[asyncio.Task[None]] = []

    def show(self, address: str) -> None:
        loop = asyncio.get_running_loop()
        self._result = loop.create_future()
        self.tasks.append(loop.create_task(self._follow(address)))

    async def _follow(self, address: str) -> None:
        assert self._result is not None
        try:
            async with httpx2.AsyncClient(follow_redirects=False, timeout=20.0) as http:
                reply = await http.get(address)
            where = reply.headers.get("location")
            if not where:
                raise RuntimeError(f"the authorization address answered {reply.status_code}")
            query = {k: v[0] for k, v in parse_qs(urlsplit(where).query).items()}
            if "error" in query:
                raise RuntimeError(f"the authorization server refused: {query['error']}")
            self._result.set_result(
                AuthorizationCodeResult(
                    code=query["code"], state=query.get("state"), iss=query.get("iss")
                )
            )
        except BaseException as exc:
            if not self._result.done():
                self._result.set_exception(exc)

    async def wait(self) -> AuthorizationCodeResult:
        assert self._result is not None
        return await self._result


def context() -> dict[str, Any]:
    try:
        value = json.loads(os.environ.get("MCP_CONFORMANCE_CONTEXT") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


async def signed_in(url: str, folder: Path, tool: str = "test-tool") -> None:
    given = context()
    cfg = config(url, auth="oauth", oauth_client_id=given.get("client_id") or None)
    storage = mcp_auth.FileTokenStorage(
        folder / "tokens.json", client_id=cfg.oauth_client_id, port=PORT
    )
    browser = Headless()
    provider = mcp_auth.build_provider(
        cfg,
        url=url,
        storage=storage,
        port=PORT,
        interactive=mcp_auth.Interactive(browser.show, browser, open_browser=False),  # type: ignore[arg-type]
    )
    async with connected(url, auth=provider) as conn:
        await conn.list_tools()
        await call(conn, tool, {})
    for task in browser.tasks:
        task.cancel()


def sign_in_scenario(url: str) -> Awaitable[None]:
    async def run() -> None:
        with tempfile.TemporaryDirectory(prefix="pa-conformance-") as folder:
            await signed_in(url, Path(folder))

    return run()


# ---- main ------------------------------------------------------------------------------------------
# ---- 入口 ----
def main() -> int:
    name = os.environ.get("MCP_CONFORMANCE_SCENARIO", "")
    if len(sys.argv) < 2:
        say("usage: conformance_client.py SERVER_URL (the scenario is in MCP_CONFORMANCE_SCENARIO)")
        return 2
    url = sys.argv[-1]
    run: Scenario | None = SCENARIOS.get(name)
    if run is None and name.startswith("auth/"):
        run = sign_in_scenario
    if run is None:
        say(f"no handler for the scenario {name!r}")
        return 2
    try:
        asyncio.run(run(url))
    except BaseException as exc:
        say(f"failed: {type(exc).__name__}: {exc}")
        with contextlib.suppress(Exception):
            for inner in getattr(exc, "exceptions", ()):
                say(f"  inside: {type(inner).__name__}: {inner}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
