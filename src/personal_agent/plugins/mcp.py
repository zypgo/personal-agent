"""The MCP hub: connects the owner's MCP servers and offers what they have like any other tool.

What the hub does, and what it refuses to do:

* A tool of an MCP server is registered under `mcp__<server>__<tool>` and goes through the same
  `ToolGuard` as every built-in tool: policy, approval, audit, timeout, output limits. The server
  is never asked anything the guard has not allowed.
* The model sees a tool only while its definition is the one the owner reviewed (`McpPins`). A
  new or changed tool waits for `pa mcp trust`, because a description is text the model obeys.
* Results are outside content: fenced as data, and a run that read one asks before acting.
  Images and other binary content are left out. The same goes for what a server's resources and
  prompts say (the `mcp_hub` tool): it is read, never obeyed.
* Servers run with the owner's privileges and only the environment the owner listed. They are
  not sandboxed (the shell sandbox is for commands the model writes, not for programs the owner
  chose to run), and they can fail: a server that does not start or stops answering costs its own
  tools and a note to the model, never the run.
* Protocol: the newest version both sides speak (2026-07-28 is stateless; older servers get the
  `initialize` handshake), tools/resources/prompts with paging and change notices, long-running
  tasks, and sign-in with OAuth. A server can *ask* for things (a question for the owner, a model
  reply, folders). A question goes to the owner, and only while the owner is there; a model reply
  and folders are off until the owner switches them on for that server (`mcp_input.py`).

One hub belongs to one event loop (the connections do). Every place that runs a loop to its end
calls `stop()` first; a hub that finds itself in another loop drops what it had and starts fresh.

MCP 中枢：连接主人的 MCP 服务器，把它们有的东西像别的工具一样提供出来。

中枢做什么，又拒绝做什么：

* MCP 服务器的工具注册为 `mcp__<server>__<tool>`，和每个内置工具一样，经过同一个 `ToolGuard`：策略、
  审批、审计、超时、输出限制。守卫没有允许的事，绝不会去问服务器。
* 只有工具的定义，和主人审阅过的那份一致时（`McpPins`），模型才看得到这个工具。新增的或改过的工具要
  等 `pa mcp trust`，因为描述是模型会服从的文字。
* 结果是外部内容：围起来当数据，读过一个结果的运行，在行动之前要先问。图片和其他二进制内容一律不要。
  服务器的资源和提示模板说的话也一样（`mcp_hub` 工具）：只读，绝不服从。
* 服务器以主人的权限运行，只带主人列出的环境变量。它们没有沙箱（shell 沙箱是给模型写的命令用的，不是
  给主人选择运行的程序用的），而且它们会出故障：一个起不来或不再应答的服务器，损失的是它自己的工具和
  给模型的一条说明，绝不是整次运行。
* 协议：双方都会说的最新版本（2026-07-28 是无状态的；更老的服务器走 `initialize` 握手）、带翻页和变更
  通知的工具/资源/提示模板、长时间运行的任务、以及 OAuth 登录。服务器可以*要*东西（问主人一个问题、要
  一次模型回复、要文件夹）。问题只会送到主人那里，而且只在主人在场时；模型回复和文件夹是关的，直到主人
  给那个服务器打开（`mcp_input.py`）。

一个中枢属于一个事件循环（连接就是这样）。每个把事件循环跑到底的地方，都要先调用 `stop()`；发现自己
处在另一个循环里的中枢，会丢掉原来的东西，重新开始。
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from agents import FunctionTool
from mcp.shared.exceptions import MCPError

from personal_agent.clock import Clock
from personal_agent.config import ENV_REFERENCE, McpConfig, McpServerConfig, RuntimeConfig
from personal_agent.db import Database
from personal_agent.harness.instructions import wrap_untrusted
from personal_agent.parsing import loads_json
from personal_agent.paths import Paths
from personal_agent.plugins import mcp_auth, mcp_tool
from personal_agent.plugins.mcp_conn import (
    ClientConnection,
    Connection,
    Handlers,
    McpStartError,
    NeedsLogin,
    ServerFacts,
    describe_error,
    http_transport,
    sse_transport,
    stdio_params,
    stdio_transport,
    unwrap,
)
from personal_agent.plugins.mcp_convert import (
    describe,
    matches_any,
    parameters_schema,
    public_name,
    render_result,
)
from personal_agent.plugins.mcp_input import (
    ACTIVE,
    MAX_QUESTIONS,
    ActiveCall,
    Asker,
    Broker,
    Sampler,
)
from personal_agent.plugins.mcp_pins import Definition, McpPins, Review, definition_of, digest_of
from personal_agent.plugins.mcp_tasks import ProductResult, TasksExtension
from personal_agent.security.audit import safe_args
from personal_agent.security.redact import known_secret_values, redact, register_secret_envs
from personal_agent.tools.base import Category, ToolDef, ToolRegistry, ToolResult

__all__ = [
    "McpHub",
    "McpStartError",
    "ServerFactory",
    "ServerReport",
    "ServerState",
    "ServerSummary",
    "Settings",
    "ToolInfo",
    "default_server_factory",
    "describe_error",
]

log = logging.getLogger(__name__)

MAX_BACKOFF_S = 600.0
LOOK_S = 10.0
"""The most a look at a server's resources or prompts may take."""
LOG_TAIL_BYTES = 4_000


@dataclass(frozen=True)
class Settings:
    """A server's configuration with `${NAME}` filled in. Never printed or logged.

    把 `${NAME}` 填好之后的一个服务器的配置。绝不打印，也绝不写进日志。
    """

    env: dict[str, str]
    headers: dict[str, str]
    log_path: Path
    args: list[str] = field(default_factory=list)
    url: str = ""
    auth: httpx2.Auth | None = field(default=None, repr=False)
    """Signs the requests of a server that asks for OAuth (`auth = "oauth"`)."""


ServerFactory = Callable[[McpServerConfig, Settings, Handlers], Connection]
"""Makes the connection to one server. Tests bring their own."""


def default_server_factory(
    cfg: McpServerConfig, settings: Settings, handlers: Handlers
) -> Connection:
    session_timeout = max(cfg.call_timeout_s, cfg.connect_timeout_s)
    target: Any
    if cfg.transport == "stdio":
        target = stdio_transport(
            stdio_params(cfg.command or "", settings.args, settings.env, cfg.cwd),
            settings.log_path,
        )
    elif cfg.transport == "sse":
        target = sse_transport(
            settings.url,
            headers=settings.headers or None,
            timeout_s=session_timeout,
            auth=settings.auth,
        )
    else:
        target = http_transport(
            settings.url,
            headers=settings.headers or None,
            timeout_s=session_timeout,
            auth=settings.auth,
        )
    return ClientConnection(
        target,
        name=cfg.name,
        mode=cfg.protocol,
        handlers=handlers,
        connect_timeout_s=cfg.connect_timeout_s,
        call_timeout_s=session_timeout,
        log_level=cfg.log_level or None,
        listen=cfg.listen,
    )


# ---- state the hub keeps per server ------------------------------------------------------------
# ---- 中枢为每个服务器保存的状态 ----
@dataclass
class ToolInfo:
    """One tool a server lists, with what the hub decided about it.

    服务器列出的一个工具，连同中枢对它的决定。
    """

    name: str
    definition: Definition
    digest: str
    review: Review
    category: Category
    filtered: str = ""
    """Why the owner's own settings exclude it (`allow_tools`, `deny_tools`)."""
    public: str = ""
    offered: bool = False
    withheld: str = ""
    """Why a tool that passed the filters is still not offered."""

    @property
    def reads_only(self) -> bool:
        """It only looks at things, so it runs without asking.  它只看东西，所以不用问就运行。"""
        return self.category is Category.READ


@dataclass
class ServerState:
    config: McpServerConfig
    status: str = "stopped"  # stopped | connected | failed | review
    error: str = ""
    conn: Connection | None = None
    facts: ServerFacts = field(default_factory=ServerFacts)
    has_resources: bool = False
    """It really has resources (or templates) to read, not only the ability to have them."""
    has_prompts: bool = False
    """It really has prompt templates, not only the ability to have them."""
    needs_login: bool = False
    login_mark: int = 0
    """When the sign-in was found missing, the state of its file (see `McpHub._mark`)."""
    failures: int = 0
    retry_at: float = 0.0
    listed_at: float = 0.0
    suspect: bool = False
    """A call failed: the next `prepare` checks the connection before trusting it."""
    pins_seen: str = ""
    """Fingerprint of the reviewed set the tools were last judged against."""
    raw_tools: list[Any] = field(default_factory=list)
    tools: list[ToolInfo] = field(default_factory=list)
    calls: list[ActiveCall] = field(default_factory=list)
    """Tool calls in flight to this server, oldest first."""


@dataclass(frozen=True)
class ServerReport:
    name: str
    transport: str
    status: str
    error: str
    tools: list[ToolInfo]
    log_tail: str = ""
    facts: ServerFacts = field(default_factory=ServerFacts)
    needs_login: bool = False
    has_resources: bool = False
    has_prompts: bool = False


@dataclass(frozen=True)
class ServerSummary:
    """What is known without connecting (for `pa mcp list` and `pa doctor`).

    不连接就能知道的信息（给 `pa mcp list` 和 `pa doctor` 用）。
    """

    name: str
    transport: str
    target: str
    enabled: bool
    pin: str
    reviewed_tools: int
    auth: str = "none"
    signed_in: bool = False


async def _is_there(find: Callable[[], Awaitable[bool]]) -> bool:
    """Whether `find` turns something up. When it cannot be told, yes: the model may try.

    `find` 是否找到了什么。看不出来的时候，算有：模型可以试一试。
    """
    try:
        return await asyncio.wait_for(find(), LOOK_S)
    except Exception:
        return True


def _extender(scope: asyncio.Timeout, cap: float) -> Callable[[float], None]:
    """Gives a call more time, at most `cap` seconds in all.

    给一次调用多加一点时间，总共最多 `cap` 秒。
    """
    granted = 0.0

    def extend(seconds: float) -> None:
        nonlocal granted
        room = min(max(0.0, seconds), cap - granted)
        if room <= 0:
            return
        when = scope.when()
        if when is None:
            return
        try:
            scope.reschedule(when + room)
        except RuntimeError:
            return  # it has already run out / 已经到时间了
        granted += room

    return extend


class McpHub:
    def __init__(
        self,
        config: McpConfig,
        *,
        paths: Paths,
        db: Database,
        clock: Clock,
        registry: ToolRegistry,
        runtime: RuntimeConfig,
        environ: Mapping[str, str] | None = None,
        factory: ServerFactory | None = None,
    ) -> None:
        self.config = config
        self.paths = paths
        self.clock = clock
        self.registry = registry
        self.runtime = runtime
        self.pins = McpPins(db, clock)
        self.asker: Asker | None = None
        """Whoever puts a server's question to the owner (set once the app exists)."""
        self.sampler: Sampler | None = None
        """Whoever writes the model reply a server asks for."""
        self._environ = environ if environ is not None else os.environ
        self._factory = factory or default_server_factory
        self._states = {s.name: ServerState(s) for s in config.servers}
        self._registered: dict[str, tuple[str, str, str]] = {}
        self._meta: tuple[str, ...] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock: asyncio.Lock | None = None
        register_secret_envs(name for s in config.servers for name in s.referenced_env())

    # ---- what is configured ----------------------------------------------------------------
    # ---- 配置了什么 ----
    @property
    def active(self) -> bool:
        return self.config.enabled and any(s.config.enabled for s in self._states.values())

    def names(self) -> list[str]:
        return list(self._states)

    def auth_file(self, name: str) -> Path:
        return mcp_auth.token_file(self.paths.auth_dir, name)

    def signed_in(self, name: str) -> bool:
        cfg = self._state(name).config
        return cfg.auth == "oauth" and mcp_auth.FileTokenStorage(self.auth_file(name)).signed_in()

    def _mark(self, name: str) -> int:
        """The state of a server's sign-in file: when it was last written, or 0 when there is none.

        一个服务器的登录文件的状态：上次写入的时间，没有文件就是 0。
        """
        try:
            return self.auth_file(name).stat().st_mtime_ns
        except OSError:
            return 0

    def _signed_in_since(self, st: ServerState) -> bool:
        """A server that was waiting for a sign-in has had one since (`pa mcp login`, made by another
        process, such as a shell into the container the agent runs in): connect now rather than when
        the back-off ends.

        一个在等登录的服务器，此后已经有人登录了（`pa mcp login`，由另一个进程做的，比如进入 agent 所在
        容器的一个 shell）：现在就连，而不是等退避结束。
        """
        return st.needs_login and self._mark(st.config.name) != st.login_mark

    def summaries(self) -> list[ServerSummary]:
        out = []
        for st in self._states.values():
            cfg = st.config
            target = cfg.command if cfg.transport == "stdio" else cfg.url
            if cfg.transport == "stdio" and cfg.args:
                target = f"{cfg.command} {' '.join(cfg.args)}"
            out.append(
                ServerSummary(
                    name=cfg.name,
                    transport=cfg.transport,
                    target=target or "",
                    enabled=cfg.enabled and self.config.enabled,
                    pin=cfg.pin,
                    reviewed_tools=self.pins.count(cfg.name),
                    auth=cfg.auth,
                    signed_in=self.signed_in(cfg.name),
                )
            )
        return out

    def log_path(self, name: str) -> Path:
        return self.paths.logs_dir / f"mcp-{name}.log"

    def log_tail(self, name: str) -> str:
        path = self.log_path(name)
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                handle.seek(max(0, handle.tell() - LOG_TAIL_BYTES))
                text = handle.read().decode("utf-8", errors="replace")
        except OSError:
            return ""
        return redact(text, known_secret_values(self._environ)).strip()

    # ---- the run-time interface ----------------------------------------------------------------
    # ---- 运行时的接口 ----
    async def prepare(self) -> None:
        """Make the tools of every usable server available. Cheap when nothing changed; a server
        that cannot be reached is skipped (and retried later), never an error.

        让每个可用服务器的工具都可用。没有变化时开销很小；连不上的服务器会被跳过（以后再试），绝不是
        错误。
        """
        if not self.active:
            return
        self._bind()
        assert self._lock is not None
        async with self._lock:
            now = self.clock.now()
            states = [s for s in self._states.values() if s.config.enabled]
            await asyncio.gather(*(self._ensure(s, now) for s in states))
            self._sync_registry()

    async def stop(self) -> None:
        """Close every connection. Call before the event loop ends.

        关闭所有连接。在事件循环结束之前调用。
        """
        if self._loop is None:
            return
        if self._loop is not asyncio.get_running_loop():
            # 另一个循环的连接，在这里关不掉
            self._bind()  # connections of another event loop cannot be closed from here
            self._loop = None
            return
        assert self._lock is not None
        async with self._lock:
            await asyncio.gather(*(self._drop(s) for s in self._states.values()))
            self._unregister_all()
            for state in self._states.values():
                state.status = "stopped"
                state.tools = []
                state.raw_tools = []
        self._loop = None
        self._lock = None

    def notes(self) -> list[str]:
        """What the model should know about servers it cannot use right now.

        模型应该知道的、关于它现在用不了的服务器的情况。
        """
        notes: list[str] = []
        if not self.active:
            return notes
        for st in self._states.values():
            if not st.config.enabled:
                continue
            name = st.config.name
            if st.status == "failed" and st.needs_login:
                notes.append(
                    f"MCP server '{name}' needs the owner to sign in; its tools are not offered "
                    f"in this run (`pa mcp login {name}`)."
                )
            elif st.status == "failed":
                notes.append(
                    f"MCP server '{name}' is not available; its tools are not offered in this run. "
                    f"The owner can inspect it with `pa mcp tools {name}`."
                )
            elif st.status == "review":
                notes.append(
                    f"MCP server '{name}' has tools waiting for the owner's review "
                    f"(`pa mcp trust {name}`); none are offered yet."
                )
                continue
            waiting = [
                t for t in st.tools if not t.filtered and t.review in (Review.NEW, Review.CHANGED)
            ]
            if waiting:
                notes.append(
                    f"MCP server '{name}': {len(waiting)} tool(s) are new or changed since the owner "
                    f"reviewed them and are not offered (`pa mcp trust {name}`)."
                )
        return notes

    def unavailable(self, name: str) -> str | None:
        st = self._states.get(name)
        if st is None or st.status != "connected":
            return f"the MCP server {name!r} is not connected"
        return None

    def state_of(self, name: str) -> ServerState | None:
        return self._states.get(name)

    def states(self) -> list[ServerState]:
        return list(self._states.values())

    def usable(
        self, name: str, profile: str | None, need: str | None = None
    ) -> tuple[ServerState, Connection] | str:
        """The server and its connection, or why the model cannot use it right now (in words for
        the model: the names are the owner's own).

        服务器和它的连接，或者模型现在为什么用不了它（用写给模型看的话；名字是主人自己起的）。
        """
        st = self._states.get(name)
        if st is None:
            return f"there is no MCP server called {name!r} (servers: {', '.join(self._states) or 'none'})."
        cfg = st.config
        if st.status != "connected" or not cfg.enabled or st.conn is None:
            return f"the MCP server {name!r} is not connected right now."
        if profile is not None and profile not in cfg.profiles:
            return f"the MCP server {name!r} is not open to this kind of run."
        if need in ("resources", "prompts") and not cfg.resources:
            return f"resources and prompts are switched off for {name!r}."
        if need and not getattr(st.facts, need):
            return f"{name!r} does not offer {need}."
        return st, st.conn

    def any_beyond_tools(self) -> bool:
        return any(self.beyond_tools(st) for st in self._states.values())

    # ---- the owner-facing interface (`pa mcp`) -----------------------------------------------
    # ---- 面向主人的接口（`pa mcp`） ----
    async def inspect(self, name: str) -> ServerReport:
        """Connect to one server now (even one that is switched off or not reviewed) and report.

        现在就连上一个服务器（即使它是关着的或没审阅过），并报告。
        """
        st = self._state(name)
        self._bind()
        assert self._lock is not None
        async with self._lock:
            if st.status != "connected":
                await self._connect(st, self.clock.now())
            self._classify_all()
            return self._report(st)

    def pin(self, name: str, report: ServerReport | None = None, *, by: str = "owner") -> int:
        """The owner has read these tools: from now on those definitions are the trusted ones.

        Pass the report that was shown to them, so that exactly what they read is what gets
        trusted, even if the server has changed its mind since.

        主人读过这些工具了：从现在起，这些定义才是可信的。

        传入当时展示给他们看的那份报告，这样被信任的，恰好就是他们读到的，即使服务器后来又改了主意。
        """
        st = self._state(name)
        shown = report.tools if report is not None else st.tools
        count = self.pins.replace(name, [t.definition for t in shown if not t.filtered], by=by)
        st.tools = self._classify(st, st.raw_tools)
        if st.status == "review":
            st.status = "stopped"
        return count

    def report(self, name: str) -> ServerReport:
        return self._report(self._state(name))

    async def login(
        self,
        name: str,
        *,
        show: Callable[[str], None],
        open_browser: bool = True,
        ask: Callable[[threading.Event], str | None] | None = None,
    ) -> ServerFacts:
        """Sign in to a server that asks for OAuth: the one place where a browser is involved, and
        where the owner is waited for. The tokens are kept for `auth_file(name)`.

        With `ask` there is no browser on this machine to come back to: the owner opens the address
        anywhere and `ask` brings back the address the browser ended on (`mcp_auth.PastedCallback`).
        A server that signs in as itself (`client_credentials`) has no one to wait for: this only
        proves that its credentials are accepted.

        登录一个要求 OAuth 的服务器：整个产品里唯一会牵涉浏览器、并且会等主人的地方。令牌保存在
        `auth_file(name)` 里。

        给了 `ask` 的话，这台机器上没有可让浏览器回来的地方：主人在任何地方打开那个地址，`ask` 把浏览器
        最后停在的地址带回来（`mcp_auth.PastedCallback`）。以自己的身份登录的服务器
        （`client_credentials`）没有人可等：这里只是证明它的凭据被接受。
        """
        cfg = self._state(name).config
        if cfg.auth == "client_credentials":
            return await self._prove(cfg, self._resolve(cfg), cfg.connect_timeout_s)
        if cfg.auth != "oauth":
            raise McpStartError(
                'this server does not sign in with OAuth (`auth = "oauth"` or `"client_credentials"`)'
            )
        if ask is not None:
            interactive = mcp_auth.Interactive(
                show, mcp_auth.PastedCallback(ask), open_browser=False
            )
            return await self._prove(
                cfg,
                self._resolve(cfg, interactive),
                mcp_auth.LOGIN_WAIT_S + cfg.connect_timeout_s,
            )
        async with mcp_auth.LoopbackCallback(self.config.oauth_port) as callback:
            interactive = mcp_auth.Interactive(show, callback, open_browser)
            return await self._prove(
                cfg, self._resolve(cfg, interactive), callback.wait_s + cfg.connect_timeout_s
            )

    async def _prove(self, cfg: McpServerConfig, settings: Settings, wait: float) -> ServerFacts:
        """Connect once, with a sign-in allowed to take `wait` seconds, and let go again.

        连接一次，其间允许一次登录花上 `wait` 秒，然后放手。
        """
        conn = ClientConnection(
            http_transport(
                settings.url,
                headers=settings.headers or None,
                timeout_s=cfg.connect_timeout_s,
                auth=settings.auth,
            )
            if cfg.transport != "sse"
            else sse_transport(
                settings.url,
                headers=settings.headers or None,
                timeout_s=cfg.connect_timeout_s,
                auth=settings.auth,
            ),
            name=cfg.name,
            mode=cfg.protocol,
            connect_timeout_s=wait,
            call_timeout_s=cfg.call_timeout_s,
            listen=False,
        )
        try:
            await conn.start()
            return conn.facts
        finally:
            await conn.aclose(force=True)

    def logout(self, name: str) -> bool:
        """Forget the sign-in to a server. True if there was one.

        忘掉对一个服务器的登录。原来有登录就返回 True。
        """
        self._state(name)
        return mcp_auth.FileTokenStorage(self.auth_file(name)).clear()

    def connection(self, name: str) -> Connection:
        """The live connection to a server `inspect` just connected to (for `pa mcp resources`).

        `inspect` 刚连上的那个服务器的、活着的连接（给 `pa mcp resources` 用）。
        """
        st = self._state(name)
        if st.conn is None or st.status != "connected":
            raise McpStartError(st.error or "it is not connected")
        return st.conn

    # ---- connecting ------------------------------------------------------------------------
    def _state(self, name: str) -> ServerState:
        try:
            return self._states[name]
        except KeyError:
            raise KeyError(f"no MCP server called {name!r}") from None

    def _bind(self) -> None:
        loop = asyncio.get_running_loop()
        if loop is self._loop:
            return
        if self._loop is not None:
            log.warning("MCP connections belonged to another event loop; starting afresh")
            for state in self._states.values():
                state.conn = None
                state.status = "stopped"
                state.tools = []
                state.calls = []
            self._unregister_all()
        self._loop = loop
        self._lock = asyncio.Lock()

    def _report(self, st: ServerState) -> ServerReport:
        return ServerReport(
            name=st.config.name,
            transport=st.config.transport,
            status=st.status,
            error=st.error,
            tools=list(st.tools),
            log_tail=self.log_tail(st.config.name) if st.config.transport == "stdio" else "",
            facts=st.facts,
            needs_login=st.needs_login,
            has_resources=st.has_resources,
            has_prompts=st.has_prompts,
        )

    async def _ensure(self, st: ServerState, now: float) -> None:
        if st.status == "connected":
            if self.pins.fingerprint(st.config.name) != st.pins_seen:
                # 主人审阅了点什么
                st.tools = self._classify(st, st.raw_tools)  # the owner reviewed something
            changed = st.conn.changes() if st.conn is not None else set()
            if st.suspect or "tools" in changed or now - st.listed_at >= self.config.refresh_s:
                try:
                    await self._relist(st, now, fresh=st.suspect or "tools" in changed)
                except Exception as exc:
                    await self._fail(st, now, exc)
            elif changed:
                await self._look_beyond(st)
            return
        if now < st.retry_at and not self._signed_in_since(st):
            return
        if st.config.pin == "ask" and self.pins.count(st.config.name) == 0:
            # 什么都提供不了，所以连程序都不启动
            st.status = "review"  # nothing could be offered, so do not even start the program
            st.error = ""
            return
        await self._connect(st, now)

    async def _connect(self, st: ServerState, now: float) -> None:
        cfg = st.config
        settings: Settings | None = None
        try:
            settings = self._resolve(cfg)
            conn = self._factory(cfg, settings, self._handlers(cfg))
            await conn.start()
            st.conn = conn
            st.facts = conn.facts
            await self._relist(st, now, fresh=True)
        except asyncio.CancelledError:
            await self._drop(st)
            raise
        except Exception as exc:
            login = bool(getattr(settings.auth if settings else None, "login_needed", False))
            await self._fail(st, now, exc, login=login)
            return
        st.status = "connected"
        st.failures = 0
        st.error = ""
        st.needs_login = False
        st.retry_at = 0.0

    def _resolve(
        self, cfg: McpServerConfig, interactive: mcp_auth.Interactive | None = None
    ) -> Settings:
        def need(ref: str) -> str:
            value = self._environ.get(ref)
            if not value:
                raise McpStartError(f"{ref} is not set (put it in {self.paths.env_file})")
            return value

        def expand(value: str) -> str:
            for ref in ENV_REFERENCE.findall(value):
                need(ref)
            return ENV_REFERENCE.sub(lambda m: self._environ[m.group(1)], value)

        url = expand(cfg.url or "")
        auth: httpx2.Auth | None = None
        secret = need(cfg.oauth_client_secret_env) if cfg.oauth_client_secret_env else None
        if cfg.auth == "oauth":
            storage = mcp_auth.FileTokenStorage(
                self.auth_file(cfg.name),
                client_id=cfg.oauth_client_id,
                client_secret=secret,
                auth_method=cfg.oauth_auth_method,
                issuer=cfg.oauth_issuer,
                port=self.config.oauth_port,
            )
            auth = mcp_auth.build_provider(
                cfg,
                url=url,
                storage=storage,
                port=self.config.oauth_port,
                interactive=interactive,
                client_metadata_url=self.config.client_metadata_url,
            )
        elif cfg.auth == "client_credentials":
            auth = mcp_auth.build_machine_provider(
                cfg,
                url=url,
                storage=mcp_auth.FileTokenStorage(self.auth_file(cfg.name)),
                secret=secret,
                key=need(cfg.oauth_private_key_env) if cfg.oauth_private_key_env else None,
            )
        return Settings(
            env={key: expand(value) for key, value in cfg.env.items()},
            headers={key: expand(value) for key, value in cfg.headers.items()},
            log_path=self.log_path(cfg.name),
            args=[expand(arg) for arg in cfg.args],
            url=url,
            auth=auth,
        )

    # ---- what a server may ask for -------------------------------------------------------------
    # ---- 服务器可以要什么 ----
    def _handlers(self, cfg: McpServerConfig) -> Handlers:
        name = cfg.name
        broker = Broker(
            cfg,
            find=lambda: self.active_call(name),
            asker=self.asker,
            sampler=self.sampler,
            log_path=self.log_path(name),
            environ=self._environ,
        )
        handlers = broker.handlers()
        if cfg.tasks:
            handlers.extensions.append(
                TasksExtension(
                    server=name,
                    wait_s=cfg.task_wait_s,
                    extend=lambda seconds: self._extend(name, seconds),
                )
            )
        return handlers

    def active_call(self, server: str) -> ActiveCall | None:
        """The call that what a server is asking right now belongs to: the one this task is making
        (2026-07-28), or else the newest in flight to that server (older connections answer from
        another task).

        服务器此刻的提问属于哪次调用：这个任务正在做的那次（2026-07-28），否则是飞往该服务器的最新一
        次（更老的连接是在另一个任务里应答的）。
        """
        call = ACTIVE.get()
        if call is not None and call.server == server:
            return call
        st = self._states.get(server)
        return st.calls[-1] if st is not None and st.calls else None

    def _extend(self, server: str, seconds: float) -> None:
        call = self.active_call(server)
        if call is not None:
            call.extend(seconds)

    def extra_s(self, st: ServerState) -> float:
        """The most time a call may be given on top of its own limit: waiting for the owner, and
        waiting for a task the server started.

        一次调用在自己的时限之外，最多还可以得到多少时间：等主人，以及等服务器启动的任务。
        """
        cfg = st.config
        asks = self.asker is not None and (cfg.elicitation == "ask" or cfg.sampling == "ask")
        return (MAX_QUESTIONS * cfg.elicit_wait_s if asks else 0.0) + (
            cfg.task_wait_s if st.facts.tasks else 0.0
        )

    def new_call(self, st: ServerState, tool: str, context: Any) -> ActiveCall:
        run = getattr(context, "context", None)
        return ActiveCall(
            server=st.config.name,
            tool=tool,
            run=run if hasattr(run, "origin") else None,
            call_id=str(getattr(context, "tool_call_id", "") or ""),
        )

    @asynccontextmanager
    async def running(self, st: ServerState, call: ActiveCall) -> AsyncIterator[ActiveCall]:
        """Time a call: its own limit, plus what it spends waiting for the owner (up to `extra_s`).

        给一次调用计时：它自己的时限，加上它等主人所花的时间（最多 `extra_s`）。
        """
        st.calls.append(call)
        token = ACTIVE.set(call)
        try:
            async with asyncio.timeout(st.config.call_timeout_s) as scope:
                call.extend = _extender(scope, self.extra_s(st))
                yield call
        finally:
            ACTIVE.reset(token)
            if call in st.calls:
                st.calls.remove(call)

    # ---- connections coming and going ------------------------------------------------------------
    async def _relist(self, st: ServerState, now: float, *, fresh: bool = False) -> None:
        assert st.conn is not None
        tools = await asyncio.wait_for(st.conn.list_tools(fresh=fresh), st.config.connect_timeout_s)
        st.raw_tools = list(tools)
        st.tools = self._classify(st, st.raw_tools)
        st.listed_at = now
        st.suspect = False
        await self._look_beyond(st)

    async def _look_beyond(self, st: ServerState) -> None:
        """See what a server really has besides tools. Saying it can have resources and prompts
        costs a server nothing (the SDK's own servers always say so), so the model is offered the
        `mcp_hub` tool for what is there, not for what is claimed. Where that cannot be told, it
        is taken to be there: the model may try.

        看一个服务器除了工具真正有什么。声称可以有资源和提示模板，对服务器没有任何代价（SDK 自己的服务
        器总是这么说），所以提供 `mcp_hub` 工具，是因为有东西在那里，而不是因为它声称有。看不出来的，就
        当作有：模型可以试一试。
        """
        conn, facts = st.conn, st.facts
        st.has_resources = st.has_prompts = False
        if conn is None or not st.config.resources:
            return

        async def resources() -> bool:
            if (await conn.list_resources(None)).resources:
                return True
            try:
                return bool((await conn.list_resource_templates()).resource_templates)
            except Exception:
                return False  # many servers have none, and say so by refusing  # 许多服务器没有，用拒绝来表示

        async def prompts() -> bool:
            return bool((await conn.list_prompts(None)).prompts)

        if facts.resources:
            st.has_resources = await _is_there(resources)
        if facts.prompts:
            st.has_prompts = await _is_there(prompts)

    async def _fail(
        self, st: ServerState, now: float, exc: BaseException, *, login: bool = False
    ) -> None:
        st.failures += 1
        st.needs_login = login or isinstance(unwrap(exc), NeedsLogin)
        if st.needs_login:
            st.login_mark = self._mark(st.config.name)
        text = describe_error(exc, st.config.connect_timeout_s)
        st.error = redact(text, known_secret_values(self._environ))
        st.status = "failed"
        st.tools = []
        st.raw_tools = []
        st.retry_at = now + min(MAX_BACKOFF_S, self.config.retry_s * 2 ** (st.failures - 1))
        log.warning("MCP server %s is not available: %s", st.config.name, st.error)
        await self._drop(st)

    async def _drop(self, st: ServerState) -> None:
        conn, st.conn = st.conn, None
        if conn is not None:
            try:
                await conn.aclose()
            except Exception as exc:
                log.warning("could not close an MCP server cleanly: %s", describe_error(exc, 0))

    # ---- deciding what is offered ------------------------------------------------------------
    # ---- 决定提供什么 ----
    def _category(self, cfg: McpServerConfig, definition: Definition) -> Category:
        if matches_any(definition["name"], cfg.read_only):
            return Category.READ
        annotations = definition["annotations"]
        if cfg.trust_annotations and annotations.get("readOnlyHint") is True:
            return Category.READ
        # Everything else may change something. A program on this machine runs with the owner's
        # rights; a web service receives whatever the model sends it.
        # 其余的都可能改变点什么。这台机器上的程序以主人的权限运行；一个 web 服务会收到模型发给它的
        # 任何东西。
        return Category.EXEC if cfg.transport == "stdio" else Category.NET_WRITE

    def _classify(self, st: ServerState, raw_tools: list[Any]) -> list[ToolInfo]:
        cfg = st.config
        definitions = [definition_of(t) for t in raw_tools]
        wanted = [
            d
            for d in definitions
            if (not cfg.allow_tools or matches_any(d["name"], cfg.allow_tools))
            and not matches_any(d["name"], cfg.deny_tools)
        ]
        pins = self.pins.for_server(cfg.name)
        if cfg.pin == "auto" and not pins and wanted:
            self.pins.replace(cfg.name, wanted, by="auto")
            pins = self.pins.for_server(cfg.name)
        st.pins_seen = self.pins.fingerprint(cfg.name)
        infos: list[ToolInfo] = []
        for definition in definitions:
            name = definition["name"]
            info = ToolInfo(
                name=name,
                definition=definition,
                digest=digest_of(definition),
                review=self.pins.review(pins, definition),
                category=self._category(cfg, definition),
            )
            if cfg.allow_tools and not matches_any(name, cfg.allow_tools):
                info.filtered = "not in allow_tools"
            elif matches_any(name, cfg.deny_tools):
                info.filtered = "in deny_tools"
            elif info.review is not Review.TRUSTED:
                info.withheld = {
                    Review.UNREVIEWED: "not reviewed yet",
                    Review.NEW: "new since your review",
                    Review.CHANGED: "changed since your review",
                }[info.review]
            else:
                info.offered = True
            infos.append(info)
        return infos

    def _classify_all(self) -> None:
        for st in self._states.values():
            if st.raw_tools:
                st.tools = self._classify(st, st.raw_tools)

    # ---- the tool registry --------------------------------------------------------------------
    # ---- 工具注册表 ----
    def _sync_registry(self) -> None:
        desired: dict[str, tuple[ServerState, ToolInfo]] = {}
        taken: set[str] = {n for n in self.registry.names() if n not in self._registered}
        for st in self._states.values():
            if st.status != "connected" or not st.config.enabled:
                continue
            for info in st.tools:
                if not info.offered:
                    continue
                if len(desired) >= self.config.max_tools:
                    info.offered = False
                    info.withheld = f"over the limit of {self.config.max_tools} MCP tools"
                    continue
                info.public = public_name(st.config.name, info.name, taken | set(desired))
                desired[info.public] = (st, info)

        for name in list(self._registered):
            server, tool, digest = self._registered[name]
            wanted = desired.get(name)
            if wanted is None or (wanted[0].config.name, wanted[1].name, wanted[1].digest) != (
                server,
                tool,
                digest,
            ):
                self.registry.unregister(name)
                del self._registered[name]
        for name, (st, info) in desired.items():
            if name in self._registered:
                continue
            try:
                self.registry.register(self._tool_def(st.config, info))
            except ValueError:
                log.warning("MCP tool %s clashes with another tool and is skipped", name)
                info.offered = False
                info.withheld = "its name clashes with another tool"
                continue
            self._registered[name] = (st.config.name, info.name, info.digest)
        self._sync_meta()

    def _sync_meta(self) -> None:
        """The `mcp_hub` tool exists while some connected server has resources, prompts or tasks to
        offer, and is open to the kinds of run those servers are.

        只要有连着的服务器提供资源、提示模板或任务，`mcp_hub` 工具就存在，并且对这些服务器所对应的运
        行类型开放。
        """
        profiles: set[str] = set()
        for st in self._states.values():
            if self.beyond_tools(st):
                profiles.update(st.config.profiles)
        wanted = tuple(sorted(profiles)) if profiles else None
        if wanted == self._meta:
            return
        if self._meta is not None:
            self.registry.unregister(mcp_tool.NAME)
            self._meta = None
        if wanted is not None:
            try:
                self.registry.register(mcp_tool.build(self, frozenset(wanted)))
            except ValueError:
                log.warning("the %s tool clashes with another tool and is skipped", mcp_tool.NAME)
                return
            self._meta = wanted

    def beyond_tools(self, st: ServerState) -> bool:
        """The server is connected, switched on, and has resources, prompts or tasks to offer.

        服务器连着、开着，并且有资源、提示模板或任务可以提供。
        """
        cfg = st.config
        if st.status != "connected" or not cfg.enabled:
            return False
        return st.facts.tasks or (cfg.resources and (st.has_resources or st.has_prompts))

    def _unregister_all(self) -> None:
        for name in self._registered:
            self.registry.unregister(name)
        self._registered.clear()
        if self._meta is not None:
            self.registry.unregister(mcp_tool.NAME)
            self._meta = None

    def _tool_def(self, cfg: McpServerConfig, info: ToolInfo) -> ToolDef:
        hub, server_name, tool_name = self, cfg.name, info.name

        async def invoke(context: Any, raw_args: str) -> ToolResult:
            return await hub._call(context, server_name, tool_name, raw_args)

        tool = FunctionTool(
            name=info.public,
            description=describe(info.definition["description"], info.definition["title"]),
            params_json_schema=parameters_schema(info.definition["inputSchema"]),
            on_invoke_tool=invoke,
            strict_json_schema=False,
        )
        return ToolDef(
            name=info.public,
            category=info.category,
            tool=tool,
            profiles=frozenset(cfg.profiles),
            taints=cfg.taints,
            source=f"mcp:{cfg.name}",
            detail=lambda args: safe_args(args),
            review=lambda args: safe_args(args),
            available=lambda _app: hub.unavailable(server_name),
            timeout=lambda _app, _args: hub.limit_s(server_name),
        )

    def limit_s(self, name: str) -> float:
        """How long the guard lets one call to this server run, all told.

        守卫让一次飞往这个服务器的调用最多运行多久，总共。
        """
        st = self._states.get(name)
        if st is None:
            return 65.0
        return st.config.call_timeout_s + 5 + self.extra_s(st)

    # ---- calling ------------------------------------------------------------------------------
    def room(self) -> int:
        """How much of a result may be shown: the tool output limit, less what the fence takes.

        一个结果最多可以显示多少：工具输出的上限，减去围栏占的部分。
        """
        return max(500, self.runtime.tool_output_chars - 800)

    @staticmethod
    def with_notes(call: ActiveCall, text: str) -> str:
        """What happened to the server's own requests (a question put to the owner, say) goes in
        front, in the product's words, so the model can explain why the result is what it is.

        服务器自己的请求遇到了什么（比如向主人提了一个问题）写在前面，用产品自己的话，这样模型就能解释
        结果为什么是这样。
        """
        return "\n".join([*call.notes, "", text]) if call.notes else text

    def answer(self, st: ServerState, label: str, call: ActiveCall, result: Any) -> ToolResult:
        """A result from a server, as the model gets it.

        一个来自服务器的结果，模型拿到的样子。
        """
        cfg = st.config
        rendered = render_result(result, room=self.room())
        text = rendered.text
        if isinstance(result, ProductResult):
            # Written by this client, not by the server: there is nothing to fence.
            # 是这个客户端写的，不是服务器写的：没有什么要围起来的。
            return ToolResult(self.with_notes(call, text), error=rendered.is_error)
        if cfg.taints:
            text = wrap_untrusted(text, f"mcp:{cfg.name}")
        if rendered.is_error:
            return ToolResult(
                self.with_notes(call, f"The tool {label} reported a failure:\n{text}"),
                error=True,
                untrusted=cfg.taints,
            )
        # Keep the established readable prefix for string-only callers; the guard uses metadata.
        # 为只处理字符串的调用方，保留已经确立的可读前缀；守卫用的是元数据。
        body = f"Result: {text}" if text.startswith("Error") else text
        return ToolResult(self.with_notes(call, body), untrusted=cfg.taints)

    def fenced(self, st: ServerState, call: ActiveCall, text: str) -> ToolResult:
        """Text a server wrote (a resource, a prompt, a listing), shown as outside content.

        服务器写的文字（一个资源、一个提示模板、一份清单），作为外部内容展示。
        """
        if st.config.taints:
            text = wrap_untrusted(text, f"mcp:{st.config.name}")
        return ToolResult(self.with_notes(call, text), untrusted=st.config.taints)

    def failure(
        self, st: ServerState, label: str, call: ActiveCall, exc: BaseException
    ) -> ToolResult:
        """What the model hears when a call did not come back with a result.

        一次调用没有带回结果时，模型听到的内容。
        """
        cfg = st.config
        if isinstance(exc, TimeoutError):
            st.suspect = True
            return ToolResult(
                self.with_notes(
                    call,
                    f"Error: {label} did not answer within {cfg.call_timeout_s:g} "
                    "seconds. It may have partly run; check the current state before trying again.",
                ),
                error=True,
            )
        st.suspect = True
        if st.needs_login or isinstance(unwrap(exc), NeedsLogin):
            # Not the server's words: its provider ended the sign-in. (The connection says so
            # itself; a call in flight would only have heard "Connection closed".) The owner is
            # told on the next look as well.
            # 不是服务器的话：它的提供方结束了登录。（连接自己会这么说；飞行中的调用本来只会听到
            # “Connection closed”。）下一次查看时，主人也会被告知。
            st.needs_login = True
            return ToolResult(
                self.with_notes(
                    call,
                    f"Error: {cfg.name} needs the owner to sign in again "
                    f"(`pa mcp login {cfg.name}`).",
                ),
                error=True,
            )
        if isinstance(exc, MCPError):
            # JSON-RPC errors are authored by the server. Preserve a bounded useful explanation,
            # but give it the same trust boundary as a regular MCP result, even though it failed.
            # JSON-RPC 错误是服务器写的。保留一段有界而有用的说明，但给它和普通 MCP 结果同样的信任边
            # 界，哪怕它是失败的。
            text = describe_error(exc, cfg.call_timeout_s)
            if cfg.taints:
                text = wrap_untrusted(text, f"mcp:{cfg.name}")
            return ToolResult(
                self.with_notes(
                    call, f"Error: the server {label} reported a protocol error:\n{text}"
                ),
                error=True,
                untrusted=cfg.taints,
            )
        # Other SDK/transport exceptions may include response bodies too. Keep arbitrary
        # exception text in the owner-facing diagnostics, never in an untainted model result.
        # 其他 SDK 或传输层的异常里，也可能带着响应体。任意的异常文本只放在给主人看的诊断里，绝不放
        # 进未被污染标记的模型结果里。
        log.warning(
            "MCP call %s failed: %s",
            label,
            redact(describe_error(exc, cfg.call_timeout_s), known_secret_values(self._environ)),
        )
        return ToolResult(
            self.with_notes(call, f"Error: the call to {label} failed ({type(exc).__name__})."),
            error=True,
        )

    async def _call(
        self, context: Any, server_name: str, tool_name: str, raw_args: str
    ) -> ToolResult:
        st = self._states[server_name]
        cfg = st.config
        conn = st.conn
        if conn is None or st.status != "connected":
            return ToolResult(
                f"Error: the MCP server {server_name!r} is not connected right now.", error=True
            )
        try:
            args = loads_json(raw_args) if raw_args and raw_args.strip() else {}
        except ValueError:
            return ToolResult("Error: the arguments were not valid JSON.", error=True)
        if not isinstance(args, dict):
            return ToolResult("Error: the arguments must be a JSON object.", error=True)
        label = f"{server_name}/{tool_name}"
        call = self.new_call(st, tool_name, context)
        try:
            async with self.running(st, call):
                # The SDK's own read limit has to outlast the owner's thinking time (an older
                # server asks its question in the middle of this very request); the real limit is
                # `running`'s, which stops the waiting when the call has used up its time.
                # SDK 自己的读取时限必须比主人思考的时间长（更老的服务器就在这个请求的中途提问）；真
                # 正的时限是 `running` 的，调用用完时间时，它会停下等待。
                result = await conn.call_tool(
                    tool_name, args, limit_s=cfg.call_timeout_s + self.extra_s(st)
                )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return self.failure(st, label, call, exc)
        return self.answer(st, label, call, result)
