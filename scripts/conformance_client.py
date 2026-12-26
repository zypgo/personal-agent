#!/usr/bin/env python3
"""Exercise the product connection and OAuth provider against one official client scenario.

The supervisor supplies a fresh synthetic server, an isolated token directory and a checked
protocol revision. The scripted owner answers forms. The browser reads a single callback
Location in memory and never opens the callback address. Run via scripts/conformance.sh.
"""

from __future__ import annotations

import asyncio
import hashlib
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
from conformance_cases import (
    CALLBACK_PORT,
    JWT_CASE,
    LEGACY,
    MODERN,
    SCORED,
    SERVER_NAME,
    valid_case,
)
from mcp.shared.auth import AuthorizationCodeResult

from personal_agent.config import McpServerConfig
from personal_agent.plugins import mcp_auth
from personal_agent.plugins.mcp_conn import ClientConnection, Handlers, http_transport
from personal_agent.plugins.mcp_input import ActiveCall, Answer, Broker, Question
from personal_agent.plugins.mcp_tasks import TasksExtension

Scenario = Callable[[str], Awaitable[None]]
SCENARIOS: dict[str, Scenario] = {}
NAME = SERVER_NAME
PORT = CALLBACK_PORT
NEGOTIATED: str | None = None
CIMD_URL = "https://conformance-test.local/client-metadata.json"
"""The address the client ID document scenario expects as the client's id. The owner of a real
agent writes the address its web page serves into `[mcp] client_metadata_url`; here it is fixed."""
SECRET_ENV = "CONFORMANCE_CLIENT_SECRET"  # noqa: S105 (the name of a variable, not a secret)
KEY_ENV = "CONFORMANCE_CLIENT_KEY"


def scenario(*names: str) -> Callable[[Scenario], Scenario]:
    def register(run: Scenario) -> Scenario:
        for name in names:
            SCENARIOS[name] = run
        return run

    return register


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
    global NEGOTIATED
    protocol = os.environ.get("MCP_CONFORMANCE_PROTOCOL_VERSION", MODERN)
    if protocol not in SCORED:
        raise ValueError("invalid revision")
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
        mode="legacy" if protocol == LEGACY else "auto",
        handlers=handlers,
        connect_timeout_s=wait_s,
        call_timeout_s=20.0,
        listen=False,
    )
    await conn.start()
    try:
        NEGOTIATED = conn.facts.protocol
        if protocol != NEGOTIATED:
            raise RuntimeError("revision mismatch")
        yield conn
    finally:
        await conn.aclose()


async def call(
    conn: ClientConnection, name: str, arguments: dict[str, Any]
) -> types.CallToolResult:
    result = await conn.call_tool(name, arguments, limit_s=20.0)
    if result.is_error:
        raise RuntimeError("tool returned an error")
    return result


# ---- the plain ones --------------------------------------------------------------------------------
# ---- 基本的几个 ----
@scenario("initialize", "tools_call", "tools-call")
async def basic(url: str) -> None:
    async with connected(url) as conn:
        tools = await conn.list_tools()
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
def single_query(query: str) -> dict[str, str]:
    pairs = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
    if any(len(values) != 1 for values in pairs.values()):
        raise ValueError("duplicate parameter")
    return {name: values[0] for name, values in pairs.items()}


def callback(address: str, location: str) -> AuthorizationCodeResult:
    requested = single_query(urlsplit(address).query)
    target = urlsplit(location)
    expected = mcp_auth.redirect_uri(PORT)
    if (
        requested.get("redirect_uri") != expected
        or location.split("?", 1)[0] != expected
        or "#" in location
    ):
        raise ValueError("unexpected redirect")
    params = single_query(target.query)
    if not requested.get("state") or params.get("state") != requested["state"]:
        raise ValueError("state mismatch")
    if "error" in params:
        raise RuntimeError("authorization refused")
    if not params.get("code") or ("iss" in params and not params["iss"]):
        raise ValueError("incomplete callback")
    # Let the actual OAuth provider check issuer equality and whether iss is mandatory.
    return AuthorizationCodeResult(
        code=params["code"], state=params["state"], iss=params.get("iss")
    )


class Headless:
    """Collect one authorization response, without a browser or callback listener."""

    def __init__(self) -> None:
        self._result: asyncio.Future[AuthorizationCodeResult] | None = None
        self.tasks: list[asyncio.Task[None]] = []

    def show(self, address: str) -> None:
        if self._result is not None and not self._result.done():
            raise RuntimeError("concurrent authorization")
        loop = asyncio.get_running_loop()
        self._result = loop.create_future()
        self.tasks.append(loop.create_task(self._follow(address, self._result)))

    async def _follow(self, address: str, future: asyncio.Future[AuthorizationCodeResult]) -> None:
        try:
            async with httpx2.AsyncClient(
                follow_redirects=False, timeout=20.0, trust_env=False
            ) as http:
                reply = await http.get(address)
            locations = reply.headers.get_list("location")
            if reply.status_code not in (302, 303) or len(locations) != 1:
                raise RuntimeError(f"authorization endpoint answered {reply.status_code}")
            result = callback(address, locations[0])
            if not future.done():
                future.set_result(result)
        except Exception as exc:
            if not future.done():
                future.set_exception(exc)

    async def wait(self) -> AuthorizationCodeResult:
        assert self._result is not None
        return await self._result

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


def context() -> dict[str, Any]:
    raw = os.environ.get("MCP_CONFORMANCE_CONTEXT")
    value = json.loads(raw) if raw is not None else {}
    if not isinstance(value, dict):
        raise ValueError("invalid scenario context")
    return value


async def signed_in(
    url: str,
    folder: Path,
    tool: str = "test-tool",
    *,
    review: Callable[[mcp_auth.AuthReview], Awaitable[bool]] | None = None,
    require_current: Callable[[], None] | None = None,
) -> None:
    """A person signs in: with what the scenario hands over (a pre-registered client and the
    authorization server it belongs to) or, with nothing handed over, the way a first-time user does
    (a client ID document if the server reads them, else by registering).

    一个人登录：用场景交过来的东西（预先注册的客户端，和它所属的授权服务器），或者什么也没交的话，就像
    第一次用的人那样（服务器读客户端 ID 文档就用文档，否则注册）。
    """
    given = context()
    secret = given.get("client_secret") or None
    cfg = config(
        url,
        auth="oauth",
        oauth_client_id=given.get("client_id") or None,
        oauth_client_secret_env=SECRET_ENV if secret else None,
        oauth_issuer=given.get("issuer") or None,
    )
    storage = mcp_auth.FileTokenStorage(
        folder / "tokens.json",
        client_id=cfg.oauth_client_id,
        client_secret=secret,
        issuer=cfg.oauth_issuer,
        port=PORT,
    )
    browser = Headless()
    provider = mcp_auth.build_provider(
        cfg,
        url=url,
        storage=storage,
        port=PORT,
        interactive=mcp_auth.Interactive(
            browser.show,
            browser,
            open_browser=False,  # type: ignore[arg-type]
            review=review,
            require_current=require_current,
        ),
        client_metadata_url=(
            None
            if os.environ.get("MCP_CONFORMANCE_SCENARIO") == "auth/offline-access-scope"
            else CIMD_URL
        ),
    )
    try:
        async with connected(url, auth=provider) as conn:
            await conn.list_tools()
            await call(conn, tool, {})
    finally:
        await browser.close()


async def authorization_server_of(url: str) -> str:
    """The authorization server a protected server names, written the way an owner who has been told
    where to sign in writes it into `oauth_issuer`. (The agent never takes this from the server in
    real use: that is what the setting is for. The scenarios give no other way to know it.)

    一个受保护的服务器所指的授权服务器，写成一个被告知去哪里登录的主人会写进 `oauth_issuer` 的样子。
    （实际使用中，agent 绝不会从服务器那里取这个：设置存在的意义就在这里。场景没有给别的办法去知道它。）
    """
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    async with httpx2.AsyncClient(timeout=20.0, trust_env=False, follow_redirects=False) as http:
        reply = await http.get(
            f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource{path}"
        )
        reply.raise_for_status()
        named = reply.json().get("authorization_servers") or []
    if not named:
        raise RuntimeError("the protected server names no authorization server")
    return str(named[0])


class MemoryGrant(mcp_auth.FileTokenStorage):
    """Keep product serialization and rotation checks, with no filesystem access."""

    _value: bytes | None = None

    def _read(self) -> dict[str, Any]:
        return json.loads(self._value) if self._value is not None else {}

    def _write(self, data: dict[str, Any]) -> None:
        value = json.dumps(data, sort_keys=True).encode()
        if any(marker in value for marker in (b"PRIVATE KEY", b"client_assertion", b"signing_key")):
            raise RuntimeError("unexpected signing data")
        self._value = value

    def revision(self) -> bytes | None:
        return hashlib.sha256(self._value).digest() if self._value is not None else None

    def clear(self) -> bool:
        present = self._value is not None
        self._value = None
        self.epoch.number += 1
        return present


async def signed_in_as_itself(
    url: str, folder: Path, given: dict[str, Any], *, tool: str = "test-tool"
) -> None:
    """No person: the agent proves who it is with a secret or a signed key and takes a token.

    没有人：agent 用密钥或签名的私钥证明自己是谁，然后取得令牌。
    """
    secret = given.get("client_secret") or None
    key = given.get("private_key_pem") or None
    cfg = config(
        url,
        auth="client_credentials",
        oauth_client_id=given["client_id"],
        oauth_issuer=await authorization_server_of(url),
        oauth_client_secret_env=SECRET_ENV if secret else None,
        oauth_private_key_env=KEY_ENV if key else None,
    )
    storage = (MemoryGrant if key else mcp_auth.FileTokenStorage)(folder / "tokens.json")
    try:
        provider = mcp_auth.build_machine_provider(
            cfg,
            url=url,
            storage=storage,
            secret=secret,
            key=key,
        )
        async with connected(url, auth=provider) as conn:
            await conn.list_tools()
            await call(conn, tool, {})
    finally:
        if isinstance(storage, MemoryGrant):
            storage.clear()


def sign_in_scenario(
    url: str,
    *,
    ephemeral: dict[str, Any] | None = None,
    review: Callable[[mcp_auth.AuthReview], Awaitable[bool]] | None = None,
    require_current: Callable[[], None] | None = None,
) -> Awaitable[None]:
    async def run() -> None:
        if os.environ.get("MCP_CONFORMANCE_SCENARIO") == JWT_CASE:
            if not ephemeral or "MCP_CONFORMANCE_CONTEXT" in os.environ:
                raise RuntimeError("expected an isolated one-time input")
            await signed_in_as_itself(url, Path(os.environ["PA_HOME"]), ephemeral)
            return
        given = context()
        with tempfile.TemporaryDirectory(prefix="pa-conformance-") as folder:
            if os.environ.get("MCP_CONFORMANCE_SCENARIO") == "auth/client-credentials-basic":
                await signed_in_as_itself(url, Path(folder), given)
            else:
                await signed_in(url, Path(folder), review=review, require_current=require_current)

    return run()


def handler(name: str) -> Scenario | None:
    if name.startswith("auth/") and any(valid_case(name, version) for version in SCORED):
        return sign_in_scenario
    return SCENARIOS.get(name)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: scripts/conformance.sh --scenario NAME", file=sys.stderr)
    elif handler(os.environ.get("MCP_CONFORMANCE_SCENARIO", "")) is None:
        print("no handler for the requested scenario", file=sys.stderr)
    else:
        print("use the isolated scripts/conformance.sh supervisor", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
