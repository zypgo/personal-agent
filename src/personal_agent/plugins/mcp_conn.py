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
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Protocol, TypeVar

import httpx2
import mcp_types as types
from mcp import Client, StdioServerParameters
from mcp.client import MCPMessage, NotificationFilter, SendNext
from mcp.client.auth import OAuthFlowError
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
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.extensions.skills.types import EXTENSION_ID as SKILLS_EXTENSION
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

from personal_agent import __version__
from personal_agent.plugins import mcp_skills, mcp_wire
from personal_agent.plugins.mcp_tasks import TASKS_EXTENSION, TaskReceipt, cancel_task, follow
from personal_agent.plugins.mcp_wire import AssumeComplete, SendPermits
from personal_agent.plugins.mcp_wire import McpOperationError as McpOperationError
from personal_agent.plugins.mcp_wire import request_guard as request_guard

log = logging.getLogger(__name__)

_T = TypeVar("_T")

MAX_LIST_PAGES = 20
MAX_COMPLETION_BYTES = 16 * 1024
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
        return "the MCP program was not found"
    if isinstance(exc, McpStartError):
        return str(exc)
    if isinstance(exc, McpOperationError):
        return exc.code
    if isinstance(exc, OAuthFlowError):
        text = str(exc)
        if text in {
            "the provider refused authorization",
            "State parameter mismatch",
            "configured authorization server not advertised",
            "authorization server issuer mismatch",
            "no authorization server metadata was found",
            "authorization response issuer mismatch",
            "OAuth scope requires separate authorization",
            "invalid authorization response",
            "ambiguous authorization response",
            "invalid token response",
            "nothing was pasted",
        } or re.fullmatch(r"Token exchange failed \(HTTP [1-5][0-9]{2}\)", text):
            return text
        if text.startswith("there is no `code=`"):
            return "no `code=` in the authorization response"
        if "issuer" in text.lower():
            return "authorization server issuer mismatch"
        return "OAuth authorization failed"
    if isinstance(exc, MCPError):
        return "MCP request failed"
    if isinstance(exc, httpx2.HTTPError | OSError):
        return "MCP transport unavailable"
    return "MCP operation unavailable"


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
    client_extensions: tuple[str, ...] = ()
    capabilities_known: bool = True

    def __post_init__(self) -> None:
        if not self.protocol:
            object.__setattr__(self, "capabilities_known", False)

    @property
    def modern(self) -> bool:
        """It speaks the stateless protocol (2026-07-28 or newer).  它说的是无状态协议。"""
        return self.protocol in MODERN_PROTOCOL_VERSIONS

    @property
    def tasks(self) -> bool:
        """Both sides agreed on the tasks extension.  双方都同意了任务扩展。"""
        return self._agreed(TASKS_EXTENSION)

    @property
    def skills(self) -> bool:
        return self.resources and self._agreed(SKILLS_EXTENSION)

    def _agreed(self, extension: str) -> bool:
        return (
            self.capabilities_known
            and self.modern
            and extension in self.extensions
            and extension in self.client_extensions
        )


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
        client_extensions=tuple(sorted(e.identifier for e in client.extensions or ())),
        capabilities_known=client.mode not in MODERN_PROTOCOL_VERSIONS,
    )


@dataclass(frozen=True)
class CallHooks:
    require_current: Callable[[], None]
    progress: Callable[[float, float | None], None] | None = None


@dataclass(frozen=True)
class CompletionPage:
    values: tuple[str, ...]
    has_more: bool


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
    bind_call: Callable[[], CallHooks] | None = None
    skills: bool = False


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

    async def complete(
        self, kind: str, target: str, argument: str, value: str
    ) -> CompletionPage: ...

    async def list_skills(self, cursor: str | None = None) -> mcp_skills.SkillPage: ...

    async def preview_skill(self, uri: str) -> mcp_skills.SkillPreview: ...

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
    permits = SendPermits(auth=auth)
    return AssumeComplete(
        _http_streams(url, headers=headers, timeout_s=timeout_s, auth=auth, permits=permits),
        permits,
    )


@asynccontextmanager
async def _http_streams(
    url: str,
    *,
    headers: dict[str, str] | None,
    timeout_s: float,
    auth: httpx2.Auth | None,
    permits: SendPermits,
) -> AsyncIterator[Any]:
    timeout = httpx2.Timeout(timeout_s, read=max(300.0, timeout_s))
    async with create_mcp_http_client(headers=headers, timeout=timeout, auth=auth) as http:
        http.event_hooks["request"].append(permits.on_request)
        http.event_hooks["response"].append(permits.on_response)
        async with streamable_http_client(url, http_client=http) as streams:
            yield streams


def sse_transport(
    url: str,
    *,
    headers: dict[str, str] | None,
    timeout_s: float,
    auth: httpx2.Auth | None = None,
) -> AbstractAsyncContextManager[Any]:
    permits = SendPermits(auth=auth, sse_url=url)

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        http = create_mcp_http_client(headers=headers, timeout=timeout, auth=auth)
        http.event_hooks["request"].append(permits.on_request)
        http.event_hooks["response"].append(permits.on_response)
        return http

    return AssumeComplete(
        sse_client(
            url,
            headers=headers,
            timeout=timeout_s,
            sse_read_timeout=max(300.0, timeout_s),
            auth=auth,
            httpx_client_factory=factory,
        ),
        permits,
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
        self._handlers = (
            replace(handlers, extensions=list(handlers.extensions)) if handlers else Handlers()
        )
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
        self._skills: mcp_skills.SkillCatalog | None = None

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
                log.warning("MCP connection close timed out")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def _run(self) -> None:
        h = self._handlers
        try:
            extensions = [e for e in h.extensions if e.identifier != SKILLS_EXTENSION]
            if h.skills is True:
                extensions.append(SkillsClientExtension())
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
                extensions=extensions or None,
                middleware=[self._send, NotificationFilter(mcp_wire.filter_progress)],
                cache=CacheConfig(),
            ) as client:
                self._client = client
                self.facts = facts_of(client)
                if h.skills and self.facts.skills:
                    self._skills = mcp_skills.SkillCatalog(client)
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
                log.warning("MCP connection ended")
        finally:
            listener, self._listener = self._listener, None
            if listener is not None:
                listener.cancel()
                await asyncio.gather(listener, return_exceptions=True)
            self._client = None
            self._skills = None
            self._ready.set()

    async def _send(self, message: MCPMessage, call_next: SendNext) -> dict[str, Any]:
        if message.method.startswith("tasks/") and not self.facts.tasks:
            raise McpOperationError("unsupported")
        if message.method.startswith("skills/") and not self.facts.skills:
            raise McpOperationError("unsupported")
        result = await mcp_wire.checked_send(
            message, call_next, managed=self._handlers.bind_call is not None
        )
        if (
            message.method == "tools/call"
            and result.get("resultType") == "task"
            and not self.facts.tasks
        ):
            raise McpOperationError("unsupported")
        mcp_skills.validate_reply(message.method, result)
        return result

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
            except MCPError:
                log.info("MCP change stream unavailable")
                return
            except Exception:
                if self._stop.is_set():
                    return
                log.info("MCP change stream lost")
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
        mcp_wire.check_current(required=self._handlers.bind_call is not None)
        mode: CacheMode = "refresh" if fresh else "use"
        found: list[types.Tool] = []
        cursor: str | None = None
        seen: set[str] = set()
        for _ in range(MAX_LIST_PAGES):
            page = await self._through(client.list_tools(cursor=cursor, cache_mode=mode))
            found.extend(page.tools)
            cursor = page.next_cursor
            if cursor is None:
                return found
            if not cursor or cursor in seen or len(cursor) > 4096:
                raise McpOperationError("invalid_cursor")
            seen.add(cursor)
        raise McpStartError(f"it lists tools on more than {MAX_LIST_PAGES} pages")

    @contextmanager
    def _bound_call(self) -> Iterator[CallHooks]:
        """Capture the active run once. An old callback cannot find a replacement run."""
        client = self._need()
        bind = self._handlers.bind_call
        try:
            hooks = bind() if bind is not None else CallHooks(lambda: None)
        except McpOperationError:
            raise
        except Exception as exc:
            raise McpOperationError(getattr(exc, "code", "stale")) from None
        if not isinstance(hooks, CallHooks):
            raise McpOperationError("disabled")
        active = True

        def check() -> None:
            if not active or self._client is not client or self._stop.is_set():
                raise McpOperationError("stale")
            hooks.require_current()

        try:
            with request_guard(check):
                yield CallHooks(check, hooks.progress)
        finally:
            active = False

    async def call_tool(
        self, name: str, arguments: dict[str, Any], *, limit_s: float
    ) -> types.CallToolResult:
        last = -1.0

        async def report(progress: float, total: float | None, message: str | None) -> None:
            nonlocal last
            if not mcp_wire.valid_progress(progress, total) or progress < last:
                return
            try:
                hooks.require_current()
                if hooks.progress is not None:
                    last = progress
                    hooks.progress(float(progress), None if total is None else float(total))
            except Exception:
                # Progress is optional. Never log or surface the server's message.
                return

        with self._bound_call() as hooks, mcp_wire.tool_rounds(name, arguments):
            try:
                return await self._through(
                    self._need().call_tool(
                        name,
                        arguments,
                        read_timeout_seconds=limit_s,
                        progress_callback=report if hooks.progress is not None else None,
                    )
                )
            except TaskReceipt as receipt:
                return receipt.result

    async def list_resources(self, cursor: str | None = None) -> types.ListResourcesResult:
        return await self._through(self._need().list_resources(cursor=cursor, cache_mode="refresh"))

    async def list_resource_templates(
        self, cursor: str | None = None
    ) -> types.ListResourceTemplatesResult:
        return await self._through(
            self._need().list_resource_templates(cursor=cursor, cache_mode="refresh")
        )

    async def read_resource(self, uri: str) -> types.ReadResourceResult:
        return await self._through(self._need().read_resource(uri, cache_mode="bypass"))

    async def list_prompts(self, cursor: str | None = None) -> types.ListPromptsResult:
        return await self._through(self._need().list_prompts(cursor=cursor, cache_mode="refresh"))

    async def get_prompt(
        self, name: str, arguments: dict[str, str] | None = None
    ) -> types.GetPromptResult:
        return await self._through(self._need().get_prompt(name, arguments))

    async def complete(self, kind: str, target: str, argument: str, value: str) -> CompletionPage:
        mcp_wire.check_current(required=True)
        facts = self.facts
        if not (facts.capabilities_known and facts.completions):
            raise McpOperationError("unsupported")
        if (
            kind not in ("prompt", "template")
            or not target
            or not argument
            or not all(isinstance(v, str) for v in (target, argument, value))
            or len(target) > 4096
            or len(argument) > 256
            or len(value) > 1024
        ):
            raise McpOperationError("invalid")
        if (kind == "prompt" and not facts.prompts) or (kind == "template" and not facts.resources):
            raise McpOperationError("unsupported")
        ref = (
            types.PromptReference(name=target)
            if kind == "prompt"
            else types.ResourceTemplateReference(uri=target)
        )
        try:
            result = await self._through(
                self._need().complete(ref, {"name": argument, "value": value})
            )
            mcp_wire.check_current(required=True)
            completion = result.completion
            if len(completion.values) > 100:
                raise McpOperationError("too_large")
            values: list[str] = []
            remaining = MAX_COMPLETION_BYTES
            for candidate in completion.values:
                remaining -= len(candidate.encode("utf-8"))
                if remaining < 0:
                    break
                values.append(candidate)
            more = (
                bool(completion.has_more)
                or len(values) < len(completion.values)
                or (completion.total is not None and completion.total > len(values))
            )
            return CompletionPage(tuple(values), more)
        except McpOperationError:
            raise
        except Exception:
            raise McpOperationError("unavailable") from None

    def _skill_catalog(self) -> mcp_skills.SkillCatalog:
        mcp_wire.check_current(required=True)
        if not self._handlers.skills:
            raise McpOperationError("disabled")
        if not self.facts.skills or self._skills is None:
            raise McpOperationError("unsupported")
        return self._skills

    async def list_skills(self, cursor: str | None = None) -> mcp_skills.SkillPage:
        return await self._skill_catalog().page(cursor)

    async def preview_skill(self, uri: str) -> mcp_skills.SkillPreview:
        return await self._skill_catalog().preview(uri)

    async def follow_task(self, task_id: str, *, tool: str, wait_s: float) -> types.CallToolResult:
        if not self.facts.tasks:
            raise McpOperationError("unsupported")
        with self._bound_call():
            try:
                return await self._through(
                    follow(
                        self._need().session, task_id, server=self._name, tool=tool, wait_s=wait_s
                    )
                )
            except TaskReceipt as receipt:
                return receipt.result

    async def cancel_task(self, task_id: str) -> None:
        if not self.facts.tasks:
            raise McpOperationError("unsupported")
        with self._bound_call():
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
