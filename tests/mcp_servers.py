"""Real MCP servers that live inside the test process.

`mcp_fakes.py` has stand-ins for the *hub's* side (it decides what to offer); these are the SDK's own
servers, reached through the SDK's own client in either protocol era, so what is tested here is
what really goes over the wire: versions, paging, caching, questions in the middle of a call, tasks.
A test brings its own `Demo` and reads back what the server saw.

存在于测试进程里的真实 MCP 服务器。

`mcp_fakes.py` 里是*中枢*这一侧的替身（由它决定提供什么）；这里是 SDK 自己的服务器，用 SDK 自己的客户
端、在任一协议时代去连，所以这里测的，是真正经过线路的东西：版本、翻页、缓存、调用中途的提问、任务。
测试带上自己的 `Demo`，读回服务器看到了什么。
"""

from __future__ import annotations

from typing import Annotated, Any

import mcp.server.mcpserver as ms
import mcp_types as types
from mcp.server.caching import CacheHint
from mcp.server.mcpserver import Context, MCPServer, MethodBinding
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel

from personal_agent.plugins.mcp import ServerFactory
from personal_agent.plugins.mcp_conn import ClientConnection
from personal_agent.plugins.mcp_tasks import (
    TASKS_EXTENSION,
    CreateTaskResult,
    GetTaskResult,
    TaskIdParams,
    UpdateTaskParams,
)

MODERN = "2026-07-28"
LEGACY = "2025-11-25"


class Pick(BaseModel):
    project: str


def _pick() -> ms.Elicit[Pick]:
    return ms.Elicit("Which project?", Pick)


def _roots() -> ms.ListRoots:
    return ms.ListRoots()


def _sample(text: str) -> ms.Sample:
    message = types.SamplingMessage(role="user", content=types.TextContent(text=text))
    return ms.Sample([message], max_tokens=500, system_prompt="Be brief.")


class Demo:
    """A small server with tools, a resource, a template and a prompt, which asks, samples and
    announces changes when told to. It writes down what it saw.

    一个小服务器，有工具、一个资源、一个模板和一个提示模板；被要求时会提问、采样、宣布变化。它把
    看到的东西记下来。
    """

    def __init__(self, name: str = "demo", *, hints: bool = False) -> None:
        self.name = name
        self.requests: list[str] = []
        """The methods the server received, in order."""
        self.answers: list[str] = []
        """What each question put to the client came back as (`accept:beta`, `decline`, …)."""
        hint_map = {"tools/list": CacheHint(ttl_ms=60_000)} if hints else None
        self.server = MCPServer(
            name, version="1.2.3", instructions="Be nice.", cache_hints=hint_map
        )
        self.server.middleware.append(self._watch)
        self._add_tools()
        self._add_content()

    async def _watch(self, ctx: Any, call_next: Any) -> Any:
        self.requests.append(ctx.method)
        return await call_next(ctx)

    def _add_tools(self) -> None:
        server = self.server
        demo = self

        @server.tool()
        def add(a: int, b: int) -> int:
            return a + b

        @server.tool()
        def fail() -> str:
            raise ToolError("kaput")

        @server.tool()
        def deploy(
            title: str, choice: Annotated[ms.ElicitationResult[Pick], ms.Resolve(_pick)]
        ) -> str:
            if choice.action == "accept":
                demo.answers.append(f"accept:{choice.data.project}")
                return f"{title} -> {choice.data.project}"
            demo.answers.append(choice.action)
            return f"{title} -> {choice.action}"

        @server.tool()
        def summarize(
            text: str, reply: Annotated[types.CreateMessageResult, ms.Resolve(_sample)]
        ) -> str:
            assert isinstance(reply.content, types.TextContent)
            return f"{reply.model}: {reply.content.text}"

        @server.tool()
        def folders(roots: Annotated[types.ListRootsResult, ms.Resolve(_roots)]) -> str:
            return ",".join(str(r.uri) for r in roots.roots)

        @server.tool()
        async def chatty(ctx: Context) -> str:
            await ctx.info("hello from the server")
            return "done"

        @server.tool()
        async def poke(ctx: Context) -> str:
            await demo.announce(ctx)
            return "poked"

        @server.tool()
        async def grow(ctx: Context) -> str:
            @server.tool(name="extra", description="Added while the server runs.")
            def extra() -> str:
                return "extra"

            await demo.announce(ctx)
            return "grew"

    async def announce(self, ctx: Context) -> None:
        """Say the tool list changed, the way the protocol era the client speaks does it.

        说工具列表变了，用客户端所说的那个协议时代的方式。
        """
        if ctx.protocol_version in MODERN_PROTOCOL_VERSIONS:
            await ctx.notify_tools_changed()
        else:
            await ctx.session.send_tool_list_changed()

    def _add_content(self) -> None:
        server = self.server

        @server.resource("notes://one")
        def one() -> str:
            return "the first note"

        @server.resource("notes://{name}")
        def named(name: str) -> str:
            return f"note {name}"

        @server.prompt()
        def greet(name: str) -> str:
            return f"Say hello to {name}"


class Tasks(ms.Extension):
    """The server side of the tasks extension (SEP-2663), as a script: a call to `slow` answers
    with a task, and `tasks/get` says what each look is scripted to say, repeating the last.

    tasks 扩展（SEP-2663）的服务器一侧，按剧本：对 `slow` 的调用回一个任务，`tasks/get` 每次看到
    什么，就按剧本说什么，最后一个重复。
    """

    identifier = TASKS_EXTENSION

    def __init__(self, script: list[GetTaskResult]) -> None:
        self.script = script
        self.looks = 0
        self.updates: list[dict[str, Any]] = []
        self.cancelled: list[str] = []

    def methods(self) -> list[MethodBinding]:
        return [
            MethodBinding("tasks/get", TaskIdParams, self._get),
            MethodBinding("tasks/update", UpdateTaskParams, self._update),
            MethodBinding("tasks/cancel", TaskIdParams, self._cancel),
        ]

    async def intercept_tool_call(self, params: Any, ctx: Any, call_next: Any) -> Any:
        if params.name == "slow":
            return CreateTaskResult(task_id="t-1", poll_interval_ms=10)
        return await call_next(ctx)

    async def _get(self, ctx: Any, params: TaskIdParams) -> GetTaskResult:
        current = self.script[min(self.looks, len(self.script) - 1)]
        self.looks += 1
        return current.model_copy(update={"task_id": params.task_id})

    async def _update(self, ctx: Any, params: UpdateTaskParams) -> types.EmptyResult:
        self.updates.append({k: v.model_dump() for k, v in params.input_responses.items()})
        return types.EmptyResult()

    async def _cancel(self, ctx: Any, params: TaskIdParams) -> types.EmptyResult:
        self.cancelled.append(params.task_id)
        return types.EmptyResult()


def task_server(script: list[GetTaskResult]) -> tuple[MCPServer, Tasks]:
    tasks = Tasks(script)
    server = MCPServer("tasks-demo", extensions=[tasks])

    @server.tool(structured_output=False)
    def slow() -> str:
        return "this is never what comes back"

    return server, tasks


def working() -> GetTaskResult:
    return GetTaskResult(task_id="t-1", status="working", poll_interval_ms=10)


def finished(text: str) -> GetTaskResult:
    return GetTaskResult(
        task_id="t-1",
        status="completed",
        result={"content": [{"type": "text", "text": text}], "isError": False},
    )


def asking(message: str = "Which?") -> GetTaskResult:
    form = {"type": "object", "properties": {"x": {"type": "string"}}}
    params = types.ElicitRequestFormParams(message=message, requested_schema=form)
    return GetTaskResult(
        task_id="t-1",
        status="input_required",
        poll_interval_ms=10,
        input_requests={"k1": types.ElicitRequest(params=params)},
    )


def real_factory(*servers: Demo | tuple[str, MCPServer]) -> ServerFactory:
    """A hub factory that connects to these servers through the real client, by name.

    一个中枢工厂，通过真实的客户端，按名字连到这些服务器。
    """
    by_name: dict[str, MCPServer] = {}
    for each in servers:
        name, server = (each.name, each.server) if isinstance(each, Demo) else each
        by_name[name] = server

    def make(cfg: Any, settings: Any, handlers: Any) -> ClientConnection:
        return ClientConnection(
            by_name[cfg.name],
            name=cfg.name,
            mode=cfg.protocol,
            handlers=handlers,
            connect_timeout_s=cfg.connect_timeout_s,
            call_timeout_s=cfg.call_timeout_s,
            log_level=cfg.log_level or None,
            listen=cfg.listen,
        )

    return make
