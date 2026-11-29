"""In-process stand-ins for MCP servers: fast, scriptable, and able to misbehave on demand.

The hub talks to a `Connection`; this is one that needs no program and no network. Whatever the
protocol itself does (versions, paging, caching, questions in the middle of a call) is tested
against real servers in `test_mcp_protocol.py`; these are for what the hub decides.

进程内的 MCP 服务器替身：快，可以编排，并且能按需捣乱。

中枢对话的对象是一个 `Connection`；这里是一个既不需要程序、也不需要网络的实现。协议本身做的事（版本、
翻页、缓存、调用中途的提问）在 `test_mcp_protocol.py` 里对着真实的服务器测；这些替身是用来测中枢自己做
的决定的。
"""

from __future__ import annotations

import inspect
from typing import Any

from mcp.types import (
    CallToolResult,
    GetPromptResult,
    ListPromptsResult,
    ListResourcesResult,
    ListResourceTemplatesResult,
    ReadResourceResult,
    TextContent,
    Tool,
    ToolAnnotations,
)

from personal_agent.config import McpServerConfig
from personal_agent.plugins.mcp import ServerFactory, Settings
from personal_agent.plugins.mcp_conn import Handlers, ServerFacts


def tool(
    name: str,
    description: str = "",
    properties: dict[str, Any] | None = None,
    *,
    read_only: bool | None = None,
    destructive: bool | None = None,
) -> Tool:
    annotations = None
    if read_only is not None or destructive is not None:
        annotations = ToolAnnotations(read_only_hint=read_only, destructive_hint=destructive)
    return Tool(
        name=name,
        description=description or f"The {name} tool.",
        input_schema={"type": "object", "properties": properties or {}},
        annotations=annotations,
    )


def answer(value: str, *, error: bool = False) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=value)], is_error=error)


class FakeServer:
    """A connection the test controls. `answers` maps a tool name to a `CallToolResult`, a function
    of the arguments (sync or async), or an exception to raise.

    一个由测试控制的连接。`answers` 把工具名映射成一个 `CallToolResult`、一个以参数为输入的函数（同步
    或异步均可），或者一个要抛出的异常。
    """

    def __init__(
        self,
        name: str = "fake",
        tools: list[Tool] | None = None,
        answers: dict[str, Any] | None = None,
        *,
        facts: ServerFacts | None = None,
    ) -> None:
        self.name = name
        self.tools: list[Tool] = list(tools or [])
        self.answers = answers or {}
        self.facts = facts or ServerFacts(protocol="2026-07-28", name=name, tools=True)
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.limits: list[float] = []
        """The `limit_s` each call was made with."""
        self.connects = 0
        self.cleanups = 0
        self.listings = 0
        self.fresh_listings = 0
        self.connect_error: BaseException | None = None
        self.list_error: BaseException | None = None
        self.handlers: Handlers | None = None
        """What the hub said the server may ask for (set by the factory)."""
        self.announced: set[str] = set()
        """Lists the server says have changed, handed over (once) by `changes()`."""
        self.resources = ListResourcesResult(resources=[])
        self.templates = ListResourceTemplatesResult(resource_templates=[])
        self.contents: dict[str, ReadResourceResult] = {}
        self.prompt_list = ListPromptsResult(prompts=[])
        self.prompt_results: dict[str, GetPromptResult] = {}
        self.task_results: dict[str, Any] = {}
        self.cancelled: list[str] = []

    # ---- the hub's side ------------------------------------------------------------------------
    async def start(self) -> None:
        self.connects += 1
        if self.connect_error is not None:
            raise self.connect_error

    async def aclose(self) -> None:
        self.cleanups += 1

    async def list_tools(self, *, fresh: bool = False) -> list[Tool]:
        self.listings += 1
        self.fresh_listings += int(fresh)
        if self.list_error is not None:
            raise self.list_error
        return list(self.tools)

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, limit_s: float
    ) -> CallToolResult:
        self.calls.append((name, dict(arguments or {})))
        self.limits.append(limit_s)
        result = self.answers.get(name, answer(f"{name} ran"))
        if isinstance(result, BaseException):
            raise result
        if callable(result):
            result = result(arguments or {})
            if inspect.isawaitable(result):
                result = await result
        return result

    async def list_resources(self, cursor: str | None = None) -> ListResourcesResult:
        return self.resources

    async def list_resource_templates(
        self, cursor: str | None = None
    ) -> ListResourceTemplatesResult:
        return self.templates

    async def read_resource(self, uri: str) -> ReadResourceResult:
        return self.contents[uri]

    async def list_prompts(self, cursor: str | None = None) -> ListPromptsResult:
        return self.prompt_list

    async def get_prompt(
        self, name: str, arguments: dict[str, str] | None = None
    ) -> GetPromptResult:
        return self.prompt_results[name]

    async def follow_task(self, task_id: str, *, tool: str, wait_s: float) -> CallToolResult:
        result = self.task_results[task_id]
        if isinstance(result, BaseException):
            raise result
        return result

    async def cancel_task(self, task_id: str) -> None:
        self.cancelled.append(task_id)

    def changes(self) -> set[str]:
        taken, self.announced = self.announced, set()
        return taken


def factory_for(
    *servers: FakeServer,
) -> tuple[ServerFactory, list[tuple[McpServerConfig, Settings]]]:
    """A server factory that hands out the given fakes by name, and records what it was asked.

    一个服务器工厂，按名字发出给定的替身，并记录它被要求了什么。
    """
    by_name = {s.name: s for s in servers}
    asked: list[tuple[McpServerConfig, Settings]] = []

    def make(cfg: McpServerConfig, settings: Settings, handlers: Handlers) -> FakeServer:
        asked.append((cfg, settings))
        fake = by_name[cfg.name]
        fake.handlers = handlers
        return fake

    return make, asked
