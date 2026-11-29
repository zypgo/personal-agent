"""One live connection to one MCP server.

The hub (`mcp.py`) decides *what* to connect to and what to offer the model; this module is *how*:
it opens the transport, lets the SDK negotiate the newest protocol version both sides speak
(2026-07-28 is stateless, with no handshake and nothing to keep alive; older servers get the
`initialize` handshake), and offers the same few calls whichever one it turned out to be.

Three things shape it:

* The SDK's client enters and leaves its connection inside one task (cancel scopes must), but the
  hub connects in one run and drops the connection in another. So each connection lives in a task of
  its own, from start to end, and the calls come in from outside.
* What a server may ask of the agent (a question for the owner, a model reply, folders, log lines)
  is passed in as `Handlers`. A handler that is not given is not advertised, so the server is never
  invited to ask for something that would only be refused.
* A server's lists change. Whether it says so over a `subscriptions/listen` stream (2026-07-28) or
  a notification (older), the connection notes it, and the hub looks again before the next run.

一个到 MCP 服务器的、活着的连接。

中枢（`mcp.py`）决定连什么、给模型提供什么；这个模块管的是*怎么连*：它打开传输层，让 SDK 协商出双方
都会说的最新协议版本（2026-07-28 是无状态的，没有握手，也没有什么要保活；更老的服务器走 `initialize`
握手），然后无论最后用的是哪一个，都提供同样的几个调用。

三件事塑造了它：

* SDK 的客户端必须在同一个任务里进入、退出它的连接（取消作用域的要求），而中枢在一次运行里连、在另一
  次运行里断。所以每个连接都在自己的任务里，从头到尾，调用从外面进来。
* 服务器可以向 agent 要什么（问主人一个问题、要一次模型回复、要文件夹、发日志行），作为 `Handlers` 传
  进来。没有给的处理函数，就不会对外声明，所以服务器不会被邀请去要一个只会被拒绝的东西。
* 服务器的列表会变。无论它是通过 `subscriptions/listen` 流（2026-07-28）还是通知（更老的版本）说的，
  连接都会记下来，中枢在下一次运行之前再看一遍。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar

import httpx2
import mcp_types as types
from mcp import Client, StdioServerParameters
from mcp.client.caching import CacheConfig, CacheMode
from mcp.client.extension import ClientExtension
from mcp.client.session import ElicitationFnT, ListRootsFnT, LoggingFnT, SamplingFnT
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.client.subscriptions import (
    ListenNotSupportedError,
    PromptsListChanged,
    ResourcesListChanged,
    ToolsListChanged,
)
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from personal_agent import __version__
from personal_agent.plugins.mcp_tasks import TASKS_EXTENSION, cancel_task, follow
from personal_agent.plugins.mcp_wire import AssumeComplete

log = logging.getLogger(__name__)

_T = TypeVar("_T")

MAX_LIST_PAGES = 20
CLEANUP_TIMEOUT_S = 10.0
CLOSE_WAIT_S = 2.0
"""How long a request that heard "Connection closed" waits to learn why the connection ended."""
LISTEN_OPEN_S = 5.0
"""The most a connection waits for the change stream to be live before it is called ready."""
RELISTEN_START_S = 1.0
RELISTEN_MAX_S = 60.0


class McpStartError(Exception):
    """A server could not be started; the message says why, in words for the owner.

    一个服务器没能启动；消息里用写给主人看的话说明原因。
    """


class NeedsLogin(McpStartError):
    """The server wants a sign-in that has not happened (`pa mcp login NAME`).

    服务器要求登录，而登录还没做（`pa mcp login NAME`）。
    """


def unwrap(exc: BaseException | None) -> BaseException | None:
    """The first real error inside the groups anyio wraps errors of concurrent tasks in.

    anyio 把并发任务的错误包在其中的各层异常组里，这里取出里面第一个真正的错误。
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def describe_error(exc: BaseException | None, timeout: float) -> str:
    exc = unwrap(exc)
    if exc is None:
        return "it could not be started"
    if isinstance(exc, TimeoutError):
        return f"it did not answer within {timeout:g} seconds"
    if isinstance(exc, asyncio.CancelledError):
        return f"it did not finish starting within {timeout:g} seconds"
    if isinstance(exc, FileNotFoundError):
        return f"the program was not found ({exc})"
    if isinstance(exc, McpStartError):
        return str(exc)
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {text}"[:300]


# ---- what a server tells about itself ------------------------------------------------------------
# ---- 服务器对自己的说明 ----
@dataclass(frozen=True)
class ServerFacts:
    """What the connection learned when it opened. Text here is the server's own: it is shown to
    the owner (escaped, shortened), and never given to the model.

    连接打开时了解到的情况。这里的文字是服务器自己写的：会（转义、缩短之后）给主人看，绝不给模型。
    """

    protocol: str = ""
    name: str = ""
    version: str = ""
    title: str = ""
    instructions: str = ""
    tools: bool = False
    resources: bool = False
    prompts: bool = False
    logging: bool = False
    completions: bool = False
    subscribe: bool = False
    list_changed: frozenset[str] = frozenset()
    extensions: tuple[str, ...] = ()

    @property
    def modern(self) -> bool:
        """It speaks the stateless protocol (2026-07-28 or newer).  它说的是无状态协议。"""
        return self.protocol in MODERN_PROTOCOL_VERSIONS

    @property
    def tasks(self) -> bool:
        """Both sides agreed on the tasks extension.  双方都同意了任务扩展。"""
        return self.modern and TASKS_EXTENSION in self.extensions


def facts_of(client: Client) -> ServerFacts:
    caps = client.server_capabilities
    info = client.server_info
    announce: set[str] = set()
    if caps.tools is not None and caps.tools.list_changed:
        announce.add("tools")
    if caps.prompts is not None and caps.prompts.list_changed:
        announce.add("prompts")
    if caps.resources is not None and caps.resources.list_changed:
        announce.add("resources")
    return ServerFacts(
        protocol=client.protocol_version,
        name=(info.name if info else "") or "",
        version=(info.version if info else "") or "",
        title=(info.title if info else "") or "",
        instructions=client.instructions or "",
        tools=caps.tools is not None,
        resources=caps.resources is not None,
        prompts=caps.prompts is not None,
        logging=caps.logging is not None,
        completions=caps.completions is not None,
        subscribe=bool(caps.resources is not None and caps.resources.subscribe),
        list_changed=frozenset(announce),
        extensions=tuple(sorted((caps.extensions or {}).keys())),
    )


@dataclass
class Handlers:
    """What a server may ask of the agent. `None` means: not offered, and not advertised.

    服务器可以向 agent 要什么。`None` 表示：不提供，也不对外声明。
    """

    elicitation: ElicitationFnT | None = None
    sampling: SamplingFnT | None = None
    roots: ListRootsFnT | None = None
    logging: LoggingFnT | None = None
    extensions: list[ClientExtension] = field(default_factory=list)


class Connection(Protocol):
    """The calls the hub makes. The real thing is `ClientConnection`; tests may bring their own.

    中枢发出的那些调用。真正的实现是 `ClientConnection`；测试可以自带一个。
    """

    facts: ServerFacts

    async def start(self) -> None: ...

    async def aclose(self) -> None: ...

    async def list_tools(self, *, fresh: bool = False) -> list[types.Tool]: ...

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, limit_s: float
    ) -> types.CallToolResult: ...

    async def list_resources(self, cursor: str | None = None) -> types.ListResourcesResult: ...

    async def list_resource_templates(
        self, cursor: str | None = None
    ) -> types.ListResourceTemplatesResult: ...

    async def read_resource(self, uri: str) -> types.ReadResourceResult: ...

    async def list_prompts(self, cursor: str | None = None) -> types.ListPromptsResult: ...

    async def get_prompt(
        self, name: str, arguments: dict[str, str] | None = None
    ) -> types.GetPromptResult: ...

    async def follow_task(
        self, task_id: str, *, tool: str, wait_s: float
    ) -> types.CallToolResult: ...

    async def cancel_task(self, task_id: str) -> None: ...

    def changes(self) -> set[str]: ...


# ---- transports --------------------------------------------------------------------------------
# ---- 传输层 ----
def stdio_transport(
    params: StdioServerParameters, log_path: Path
) -> AbstractAsyncContextManager[Any]:
    """The program's own messages (stderr) go to a private log file, not over the chat.

    程序自己的消息（stderr）写进一个私有的日志文件，而不是通过聊天发出去。
    """
    return AssumeComplete(_stdio_streams(params, log_path))


@asynccontextmanager
async def _stdio_streams(params: StdioServerParameters, log_path: Path) -> AsyncIterator[Any]:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # Appending, so that `logs.trim_logs` can cut a long log down without the program that writes to
    # it carrying on at the old length (which would leave a hole of nothing before its next line).
    # 用追加的方式，这样 `logs.trim_logs` 就能把一个很长的日志裁短，而写它的程序不会还按原来的长度继
    # 续写（那样会在它的下一行之前留下一片空白）。
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", errors="replace") as errlog:
        async with stdio_client(params, errlog=errlog) as streams:
            yield streams


def http_transport(
    url: str,
    *,
    headers: dict[str, str] | None,
    timeout_s: float,
    auth: httpx2.Auth | None = None,
) -> AbstractAsyncContextManager[Any]:
    return AssumeComplete(_http_streams(url, headers=headers, timeout_s=timeout_s, auth=auth))


@asynccontextmanager
async def _http_streams(
    url: str,
    *,
    headers: dict[str, str] | None,
    timeout_s: float,
    auth: httpx2.Auth | None,
) -> AsyncIterator[Any]:
    timeout = httpx2.Timeout(timeout_s, read=max(300.0, timeout_s))
    async with (
        create_mcp_http_client(headers=headers, timeout=timeout, auth=auth) as http,
        streamable_http_client(url, http_client=http) as streams,
    ):
        yield streams


def sse_transport(
    url: str,
    *,
    headers: dict[str, str] | None,
    timeout_s: float,
    auth: httpx2.Auth | None = None,
) -> AbstractAsyncContextManager[Any]:
    return AssumeComplete(
        sse_client(
            url,
            headers=headers,
            timeout=timeout_s,
            sse_read_timeout=max(300.0, timeout_s),
            auth=auth,
        )
    )


# ---- the connection ---------------------------------------------------------------------------
# ---- 连接本身 ----
_CHANGED = {
    types.ToolListChangedNotification: "tools",
    types.PromptListChangedNotification: "prompts",
    types.ResourceListChangedNotification: "resources",
}


class ClientConnection:
    """A connection made with the SDK's `Client`, kept alive by a task of its own.

    用 SDK 的 `Client` 建立、由自己专属的任务保持住的连接。
    """

    def __init__(
        self,
        target: Any,
        *,
        name: str,
        mode: str = "auto",
        handlers: Handlers | None = None,
        connect_timeout_s: float = 30.0,
        call_timeout_s: float = 60.0,
        log_level: types.LoggingLevel | None = None,
        listen: bool = True,
    ) -> None:
        self.facts = ServerFacts()
        self._target = target
        self._name = name
        self._mode = mode
        self._handlers = handlers or Handlers()
        self._connect_timeout_s = connect_timeout_s
        self._call_timeout_s = call_timeout_s
        self._log_level = log_level
        self._listen_enabled = listen
        self._client: Client | None = None
        self._task: asyncio.Task[None] | None = None
        self._listener: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()
        self._listening = asyncio.Event()
        self._stop = asyncio.Event()
        self._error: BaseException | None = None
        self._ended: BaseException | None = None
        self._changed: set[str] = set()

    # ---- lifecycle -------------------------------------------------------------------------
    # ---- 生命周期 ----
    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name=f"mcp:{self._name}")
        try:
            await asyncio.wait_for(self._ready.wait(), self._connect_timeout_s)
        except BaseException:
            await self.aclose(force=True)
            raise
        if self._error is not None:
            error, self._error = self._error, None
            await self.aclose(force=True)
            raise error

    @property
    def login_needed(self) -> bool:
        """A connection that was up came to an end because the server wants a new sign-in (the
        provider ended it): what a call in flight then hears is only "Connection closed".

        一个原本连着的连接结束了，是因为服务器要求重新登录（提供方结束了它）：那时飞行中的调用听到的
        只是“Connection closed”。
        """
        return isinstance(unwrap(self._ended), NeedsLogin)

    async def aclose(self, *, force: bool = False) -> None:
        """Leave the connection cleanly, or (when it takes too long, or `force`) cut it.

        干净地离开连接；花的时间太长、或者 `force` 时，直接切断。
        """
        self._stop.set()
        task, self._task = self._task, None
        if task is None:
            return
        if not force:
            try:
                await asyncio.wait_for(asyncio.shield(task), CLEANUP_TIMEOUT_S)
                return
            except TimeoutError:
                log.warning("MCP %s: it did not close in time; cutting it", self._name)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        h = self._handlers
        try:
            async with Client(
                self._target,
                mode=self._mode,
                read_timeout_seconds=self._call_timeout_s,
                sampling_callback=h.sampling,
                elicitation_callback=h.elicitation,
                list_roots_callback=h.roots,
                logging_callback=h.logging,
                log_level=self._log_level,
                message_handler=self._on_message,
                client_info=types.Implementation(
                    name="personal-agent", title="Qixu 栖序", version=__version__
                ),
                extensions=h.extensions or None,
                cache=CacheConfig(),
            ) as client:
                self._client = client
                self.facts = facts_of(client)
                if self._log_level and self.facts.logging and not self.facts.modern:
                    # Older servers take the level as a request; newer ones as a field of each.
                    # 更老的服务器把级别当作一个请求；更新的把它作为每个请求里的一个字段。
                    await client.set_logging_level(self._log_level)
                self._listener = asyncio.create_task(
                    self._listen(client), name=f"mcp-listen:{self._name}"
                )
                # The stream first, the listing after: a change made in between would otherwise be
                # lost (the stream does not replay what happened before it was open).
                # 先有流，后有清单：夹在两者之间的变化，否则会丢失（流不会重放它打开之前发生的事）。
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._listening.wait(), LISTEN_OPEN_S)
                self._ready.set()
                await self._stop.wait()
        except (KeyboardInterrupt, SystemExit):
            raise
        except asyncio.CancelledError:
            pass  # closed by `aclose`; there is nothing to report  # 被 `aclose` 关掉；没有什么可报告的
        except BaseException as exc:
            if not self._ready.is_set():
                self._error = exc
            else:
                self._ended = exc
                log.warning("MCP %s: connection ended: %s", self._name, describe_error(exc, 0))
        finally:
            listener, self._listener = self._listener, None
            if listener is not None:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
            self._client = None
            self._ready.set()

    # ---- hearing about changes -----------------------------------------------------------------
    # ---- 听到变化 ----
    async def _on_message(self, message: Any) -> None:
        for kind, label in _CHANGED.items():
            if isinstance(message, kind):
                self._changed.add(label)
                return

    async def _listen(self, client: Client) -> None:
        """Keep a `subscriptions/listen` stream open (2026-07-28). It has no replay: after it was
        lost, everything that could have changed is looked at again.

        保持一条 `subscriptions/listen` 流打开（2026-07-28）。它没有重放：断开之后，凡是可能变过的，
        都重新看一遍。
        """
        try:
            await self._keep_listening(client)
        finally:
            self._listening.set()  # whatever happened, nobody waits for a stream that cannot come

    async def _keep_listening(self, client: Client) -> None:
        facts = self.facts
        wanted = facts.list_changed
        if not (self._listen_enabled and facts.modern and wanted):
            return
        delay = RELISTEN_START_S
        while True:
            try:
                async with client.listen(
                    tools_list_changed="tools" in wanted,
                    prompts_list_changed="prompts" in wanted,
                    resources_list_changed="resources" in wanted,
                ) as stream:
                    delay = RELISTEN_START_S
                    self._listening.set()  # acknowledged: the stream is live
                    async for event in stream:
                        self._note(event)
            except asyncio.CancelledError:
                raise
            except ListenNotSupportedError:
                return
            except MCPError as exc:
                log.info("MCP %s: no change stream (%s)", self._name, describe_error(exc, 0))
                return
            except Exception as exc:
                if self._stop.is_set():
                    return
                log.info("MCP %s: change stream lost (%s)", self._name, describe_error(exc, 0))
            if self._stop.is_set():
                return
            self._changed |= set(wanted)
            await asyncio.sleep(delay)
            delay = min(RELISTEN_MAX_S, delay * 2)

    def _note(self, event: object) -> None:
        if isinstance(event, ToolsListChanged):
            self._changed.add("tools")
        elif isinstance(event, PromptsListChanged):
            self._changed.add("prompts")
        elif isinstance(event, ResourcesListChanged):
            self._changed.add("resources")

    def changes(self) -> set[str]:
        """What the server said has changed since last asked ("tools", "prompts", "resources").

        自上次询问以来，服务器说过变了的东西（"tools"、"prompts"、"resources"）。
        """
        taken, self._changed = self._changed, set()
        return taken

    # ---- calls -----------------------------------------------------------------------------
    # ---- 调用 ----
    def _need(self) -> Client:
        if self._client is None:
            if self.login_needed:
                raise NeedsLogin(f"it needs you to sign in: run `pa mcp login {self._name}`")
            raise ConnectionError(f"the connection to {self._name} is closed")
        return self._client

    async def _through(self, request: Awaitable[_T]) -> _T:
        """Await a request. When the connection is cut under it, the SDK only says "Connection
        closed"; if the task keeping the connection is ending because the server wants a new
        sign-in, say that instead (the one reason the owner can do something about).

        等一个请求。连接在它下面被切断时，SDK 只会说“Connection closed”；如果保持连接的那个任务，是因
        为服务器要求重新登录才结束的，就说这个（唯一一个主人能做点什么的原因）。
        """
        try:
            return await request
        except MCPError as exc:
            if exc.code == types.CONNECTION_CLOSED and self._task is not None:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(self._task), CLOSE_WAIT_S)
                if self.login_needed:
                    raise NeedsLogin(
                        f"it needs you to sign in: run `pa mcp login {self._name}`"
                    ) from exc
            raise

    async def list_tools(self, *, fresh: bool = False) -> list[types.Tool]:
        client = self._need()
        mode: CacheMode = "refresh" if fresh else "use"
        found: list[types.Tool] = []
        cursor: str | None = None
        for _ in range(MAX_LIST_PAGES):
            page = await self._through(client.list_tools(cursor=cursor, cache_mode=mode))
            found.extend(page.tools)
            cursor = page.next_cursor
            if not cursor:
                return found
        raise McpStartError(f"it lists tools on more than {MAX_LIST_PAGES} pages")

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, limit_s: float
    ) -> types.CallToolResult:
        return await self._through(
            self._need().call_tool(name, arguments, read_timeout_seconds=limit_s)
        )

    async def list_resources(self, cursor: str | None = None) -> types.ListResourcesResult:
        return await self._through(self._need().list_resources(cursor=cursor))

    async def list_resource_templates(
        self, cursor: str | None = None
    ) -> types.ListResourceTemplatesResult:
        return await self._through(self._need().list_resource_templates(cursor=cursor))

    async def read_resource(self, uri: str) -> types.ReadResourceResult:
        return await self._through(self._need().read_resource(uri))

    async def list_prompts(self, cursor: str | None = None) -> types.ListPromptsResult:
        return await self._through(self._need().list_prompts(cursor=cursor))

    async def get_prompt(
        self, name: str, arguments: dict[str, str] | None = None
    ) -> types.GetPromptResult:
        return await self._through(self._need().get_prompt(name, arguments))

    async def follow_task(self, task_id: str, *, tool: str, wait_s: float) -> types.CallToolResult:
        return await self._through(
            follow(self._need().session, task_id, server=self._name, tool=tool, wait_s=wait_s)
        )

    async def cancel_task(self, task_id: str) -> None:
        await self._through(cancel_task(self._need().session, task_id))


def stdio_params(
    command: str, args: Sequence[str], env: dict[str, str], cwd: str | None
) -> StdioServerParameters:
    """What to start for a stdio server. It gets the environment the owner listed, on top of the
    few variables the SDK always passes along (HOME, PATH, USER, LOGNAME, SHELL, TERM).

    为一个 stdio 服务器要启动的东西。它拿到主人列出的环境变量，外加 SDK 一直会带上的那几个（HOME、
    PATH、USER、LOGNAME、SHELL、TERM）。
    """
    return StdioServerParameters(
        command=command,
        args=list(args),
        env=dict(env) if env else None,
        cwd=os.path.expanduser(cwd) if cwd else None,
    )
