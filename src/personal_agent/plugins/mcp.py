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
import fcntl
import logging
import os
import secrets
import sqlite3
import threading
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import httpx2
import mcp_types as types
from agents import FunctionTool
from mcp.client.auth.utils import issuers_match
from mcp.shared.exceptions import MCPError

from personal_agent.clock import Clock
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE
from personal_agent.config import ENV_REFERENCE, McpConfig, McpServerConfig, RuntimeConfig
from personal_agent.core.events import Trust
from personal_agent.db import Database
from personal_agent.harness.instructions import wrap_untrusted
from personal_agent.harness.runctx import RunContext
from personal_agent.parsing import loads_json
from personal_agent.paths import Paths
from personal_agent.plugins import mcp_auth, mcp_catalog, mcp_conn, mcp_tool
from personal_agent.plugins.mcp_catalog import CatalogAccess, CatalogState, McpAccessError, McpPage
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
    UnsupportedSchema,
    check_schema,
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
from personal_agent.plugins.mcp_pins import (
    CATALOG,
    Authority,
    Definition,
    McpPins,
    Review,
    definition_of,
    digest_of,
)
from personal_agent.plugins.mcp_skills import SkillPreview
from personal_agent.plugins.mcp_tasks import (
    ProductResult,
    TaskOrigin,
    TaskReceipt,
    TasksExtension,
    TaskStore,
)
from personal_agent.plugins.mcp_wire import valid_progress
from personal_agent.security.audit import safe_args
from personal_agent.security.redact import known_secret_values, redact, register_secret_envs
from personal_agent.tools.base import Category, ToolDef, ToolRegistry, ToolResult

__all__ = [
    "McpAccessError",
    "McpHub",
    "McpLoginUnverified",
    "McpLogoutError",
    "McpPage",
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
REVIEW_S = 300.0
CAPABILITIES = ("tools", *CATALOG, "completions", "tasks")
PRIORITY = ("review", "login", "stale", "unavailable", "available", "unchecked", "disabled")
LOOK_S = 10.0
"""The most a look at a server's resources or prompts may take."""
LOG_TAIL_BYTES = 4_000


class McpLoginUnverified(McpStartError):
    """This connection did not demonstrate an authenticated handshake."""

    def __init__(self, status: int | None = None) -> None:
        detail = f" (HTTP {status})" if type(status) is int and 400 <= status <= 599 else ""
        super().__init__("MCP sign-in was not verified" + detail)


class McpLogoutError(McpStartError):
    """The previous sign-in is blocked until the owner completes its removal."""

    def __init__(self) -> None:
        super().__init__("MCP sign-in removal is incomplete")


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
    has_templates: bool = False
    catalog_kinds: tuple[str, ...] = ()
    catalog_checked: tuple[str, ...] = ()
    catalog_failed: tuple[str, ...] = ()
    catalog_grants: tuple[str, ...] = ()
    catalog_epoch: int = 0
    catalog: CatalogState = field(default_factory=CatalogState, repr=False)
    target: str = ""
    policy: str = ""
    generation: str = ""
    connection_id: str = ""
    inspected: bool = False
    review_pending: bool = False
    inspecting_skills: bool = False
    refreshing: bool = False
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
    has_templates: bool = False
    catalog_kinds: tuple[str, ...] = ()
    catalog_checked: tuple[str, ...] = ()
    catalog_failed: tuple[str, ...] = ()
    _ticket: str = field(default="", repr=False, compare=False)


@dataclass(frozen=True)
class _Review:
    catalog_epoch: int
    created: float
    target: str
    policy: str
    revision: str
    digest: str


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
    catalog_grants: tuple[str, ...] = ()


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
        self.pins = McpPins(db, clock, target_for=self._target, on_change=self._authority_changed)
        self.task_store = TaskStore(db, clock)
        self._reviews: dict[str, _Review] = {}
        self._progress_keys: dict[int, tuple[str, str]] = {}
        self.asker: Asker | None = None
        """Whoever puts a server's question to the owner (set once the app exists)."""
        self.sampler: Sampler | None = None
        """Whoever writes the model reply a server asks for."""
        self._environ = environ if environ is not None else os.environ
        self._factory = factory or default_server_factory
        self._states = {s.name: ServerState(s) for s in config.servers}
        self._registered: dict[str, str] = {}
        self._meta: str | None = None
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

    def logout_pending(self, name: str) -> bool:
        """A committed account transition must agree with the actual credential file."""
        epoch = self.pins.login_epoch(name)
        if epoch.startswith("pending."):
            return True
        stored = mcp_auth.FileTokenStorage(self.auth_file(name)).login_epoch()
        return stored != (epoch if epoch.startswith("published.") else "")

    @contextmanager
    def _login_writer(self, name: str) -> Iterator[None]:
        """Only serialize the final local publication and logout. Never wait on the network."""
        path = self.auth_file(name)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = path.with_name(f".{path.name}.lock")
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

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
            authority = self._authority(cfg.name)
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
                    reviewed_tools=authority.tools,
                    catalog_grants=authority.grants,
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
    async def prepare(self, profile: str | None = None) -> None:
        """Make the tools of every usable server available. Cheap when nothing changed; a server
        that cannot be reached is skipped (and retried later), never an error.

        让每个可用服务器的工具都可用。没有变化时开销很小；连不上的服务器会被跳过（以后再试），绝不是
        错误。
        """
        if not self.active:
            self._unregister_all()
            return
        self._bind()
        assert self._lock is not None
        async with self._lock:
            now = self.clock.now()
            states = [
                s
                for s in self._states.values()
                if s.config.enabled and (profile is None or profile in s.config.profiles)
            ]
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
            await asyncio.gather(*(self._drop(s, closing=True) for s in self._states.values()))
            self._unregister_all()
            for state in self._states.values():
                state.status = "stopped"
                state.tools = []
                state.raw_tools = []
        self._loop = None
        self._lock = None

    def notes(self, profile: str | None = None) -> list[str]:
        """What the model should know about servers it cannot use right now.

        模型应该知道的、关于它现在用不了的服务器的情况。
        """
        notes: list[str] = []
        if not self.active:
            return notes
        for st in self._states.values():
            if not st.config.enabled or (profile is not None and profile not in st.config.profiles):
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

    def _authority_changed(self, name: str, revision: str) -> None:
        """Invalidate this process immediately, but never on a rolled-back transaction."""
        st = self._states.get(name)
        if st is None or revision == st.pins_seen or st.conn is None:
            return
        self._invalidate(st)
        st.catalog_grants = ()
        st.tools = []
        st.review_pending = True

    def _oauth_client(self, cfg: McpServerConfig) -> tuple[str | None, int] | None:
        """Interactive grants are specific to the client ID and its redirect address."""
        if cfg.auth != "oauth":
            return None
        return self.config.client_metadata_url, self.config.oauth_port

    def _target(self, name: str, *, with_account: bool = True) -> str:
        """Bind grants to the transport and resolved destination. Persist the digest only."""
        cfg = self._state(name).config
        fields = {
            "name",
            "transport",
            "url",
            "headers",
            "command",
            "args",
            "cwd",
            "env",
            "protocol",
            "auth",
            "oauth_client_id",
            "oauth_client_secret_env",
            "oauth_private_key_env",
            "oauth_issuer",
            "oauth_scopes",
            "oauth_auth_method",
        }
        return digest_of(
            {
                "server": cfg.model_dump(mode="json", include=fields),
                "client": self._oauth_client(cfg),
                "account": self.pins.login_epoch(name)
                if with_account and cfg.auth != "none"
                else "",
                "bindings": {ref: self._environ.get(ref) for ref in cfg.referenced_env()},
            }
        )

    def _policy(self, st: ServerState) -> str:
        return digest_of(
            {
                "config": st.config.model_dump(mode="json"),
                "client": self._oauth_client(st.config),
                "enabled": self.config.enabled,
                "refresh": self.config.refresh_s,
                "limit": self.config.max_tools,
            }
        )

    def _authority(self, name: str) -> Authority:
        authority = self.pins.authority(name)
        if authority.target != self._target(name) or (
            self._state(name).config.auth != "none" and self.logout_pending(name)
        ):
            return Authority(revision=authority.revision)
        return authority

    @staticmethod
    def _declares(st: ServerState, kind: str) -> bool:
        facts = st.facts
        if not facts.capabilities_known:
            # A pinned modern version skips discovery. Keep its existing, explicit
            # tool-list path without assuming *any* negotiated optional capability.
            return kind == "tools" and facts.modern and st.config.protocol == facts.protocol
        if kind == "templates":
            return facts.resources
        if kind == "skills":
            return facts.resources and facts.skills
        return kind in CAPABILITIES and getattr(facts, kind, False) is True

    def _invalidate(self, st: ServerState, *, keep_review: bool = False) -> None:
        for call in st.calls:
            self._end_progress(call)
        if not keep_review:
            st.catalog_epoch += 1
        st.generation = secrets.token_hex(16)
        st.catalog = CatalogState()
        st.catalog_kinds = st.catalog_checked = st.catalog_failed = ()
        st.has_resources = st.has_prompts = st.has_templates = False

    def _stale(self, st: ServerState) -> bool:
        return (
            st.suspect
            or st.refreshing
            or not st.generation
            or not 0 <= self.clock.now() - st.listed_at < self.config.refresh_s
        )

    def _current(self, st: ServerState) -> bool:
        """A live check for actions. Diagnostics never call this or touch a transport."""
        if st.status != "connected" or st.conn is None or self._stale(st) or st.review_pending:
            return False
        # Any unavailable proof blocks this invocation. Reconnect or refresh
        # during prepare, never from a stale callback.
        with suppress(Exception):
            self._check_source(st)
            if not st.conn.changes():
                return True
        st.suspect = True
        self._invalidate(st)
        return False

    def _capabilities(self, st: ServerState, profile: str | None) -> set[str]:
        """Pure snapshot projection shared with the owner's passive diagnostics."""
        cfg = st.config
        if (
            profile not in cfg.profiles
            or not self.config.enabled
            or not cfg.enabled
            or st.status != "connected"
            or st.conn is None
            or self._stale(st)
            or st.needs_login
            or st.policy != self._policy(st)
        ):
            return set()
        caps: set[str] = set()
        if self._declares(st, "tools") and any(t.offered for t in st.tools):
            caps.add("tools")
            if cfg.tasks and self._declares(st, "tasks"):
                caps.add("tasks")
        if cfg.resources:
            caps.update(
                k
                for k in CATALOG
                if k in st.catalog_kinds
                and k in st.catalog_checked
                and k not in st.catalog_failed
                and k in st.catalog_grants
                and self._declares(st, k)
            )
            if caps.intersection({"templates", "prompts"}) and self._declares(st, "completions"):
                caps.add("completions")
        return caps

    def offers(self, st: ServerState, need: str, profile: str | None) -> bool:
        return (
            self._states.get(st.config.name) is st
            and need in self._capabilities(st, profile)
            and self._current(st)
        )

    def usable(
        self, name: str, profile: str | None, need: str | None = None
    ) -> tuple[ServerState, Connection] | str:
        st = self._states.get(name)
        if st is None or not profile or profile not in st.config.profiles:
            return "This MCP server is not open to this kind of run."
        if (
            not self.config.enabled
            or not st.config.enabled
            or st.conn is None
            or not self._current(st)
        ):
            return "The MCP server is not connected right now."
        caps = self._capabilities(st, profile)
        if not caps or (need is not None and need not in caps):
            return "This MCP server does not offer that capability."
        return st, st.conn

    def diagnostics(self, profile: str = "full") -> dict[str, Any]:
        """Aggregate memory only. No credential, pin, socket, log or environment reads."""
        counts = dict.fromkeys(("configured", *PRIORITY), 0)
        capabilities = dict.fromkeys(CAPABILITIES, False)
        for st in self._states.values():
            cfg = st.config
            if profile not in cfg.profiles:
                continue
            counts["configured"] = min(999, counts["configured"] + 1)
            caps = self._capabilities(st, profile)
            if not self.config.enabled or not cfg.enabled:
                status = "disabled"
            elif (
                st.status == "review"
                or st.review_pending
                or any(not tool.filtered and tool.review != Review.TRUSTED for tool in st.tools)
                or any(kind not in st.catalog_grants for kind in st.catalog_kinds)
            ):
                status = "review"
            elif st.needs_login:
                status = "login"
            elif st.status == "connected" and (self._stale(st) or st.policy != self._policy(st)):
                status = "stale"
            elif st.status == "failed" or st.catalog_failed:
                status = "unavailable"
            elif caps:
                status = "available"
            elif st.status == "connected" and st.facts.capabilities_known:
                status = "unavailable"
            else:
                status = "unchecked"
            counts[status] = min(999, counts[status] + 1)
            for cap in caps:
                capabilities[cap] = True
        status = next((key for key in PRIORITY if counts[key]), "unconfigured")
        return {"status": status, "counts": counts, "capabilities": capabilities}

    def _actor(self, rc: RunContext | None) -> str:
        if (
            not isinstance(rc, RunContext)
            or rc.app.mcp is not self
            or not rc.profile
            or not rc.principal_id
            or not rc.session_key
            or not rc.run_id
            or rc.app.identities is None
            or type(rc.principal_version) is not int
            or type(rc.membership_version) is not int
            or type(rc.session_generation) is not int
            or not isinstance(rc.trust, Trust)
            or (rc.trust is Trust.UNTRUSTED and rc.profile != "untrusted")
        ):
            raise McpAccessError("disabled")
        try:
            rc.require_authorized()
        except Exception:
            raise McpAccessError("stale") from None
        return digest_of(
            {
                "space": rc.app.space_id,
                "principal": rc.principal_id,
                "member": rc.membership_version,
                "principal_version": rc.principal_version,
                "session": rc.session_key,
                "generation": rc.session_generation,
                "profile": rc.profile,
                "trust": rc.trust.value,
            }
        )

    def _access(self, name: str, rc: RunContext | None, owner_cli: bool) -> CatalogAccess:
        st = self._states.get(name)
        if (
            st is None
            or not self.config.enabled
            or not st.config.enabled
            or type(owner_cli) is not bool
            or (rc is None) != owner_cli
        ):
            raise McpAccessError("disabled")
        scope = "owner-cli" if owner_cli else self._actor(rc)
        if st.conn is None or not self._current(st) or st.needs_login:
            raise McpAccessError("stale")
        conn, generation = st.conn, st.generation
        lease = rc.lease if rc is not None else None
        run_id = rc.run_id if rc is not None else None
        if owner_cli:
            if not st.inspected:
                raise McpAccessError("disabled")
            caps = {
                kind
                for kind in CATALOG
                if st.config.resources
                and self._declares(st, kind)
                and kind in st.catalog_checked
                and kind not in st.catalog_failed
            }
            if self._declares(st, "completions") and caps.intersection({"templates", "prompts"}):
                caps.add("completions")
            if st.config.skills and st.inspecting_skills and self._declares(st, "skills"):
                caps.add("skills")
        else:
            assert rc is not None
            caps = self._capabilities(st, rc.profile)

        def require_current() -> None:
            if (
                conn is not st.conn
                or generation != st.generation
                or not self._current(st)
                or st.needs_login
                or (
                    rc is not None
                    and (self._actor(rc) != scope or rc.lease is not lease or rc.run_id != run_id)
                )
                or (owner_cli and not st.inspected)
            ):
                raise McpAccessError("stale")

        return CatalogAccess(
            conn,
            st.catalog,
            scope,
            frozenset(caps),
            require_current,
            self.clock.now,
            st.config.call_timeout_s,
        )

    async def page(
        self,
        name: str,
        kind: str,
        *,
        cursor: str | None = None,
        rc: RunContext | None = None,
        owner_cli: bool = False,
    ) -> McpPage:
        if kind not in (*CATALOG, "skills"):
            raise McpAccessError("invalid")
        return await self._access(name, rc, owner_cli).page(kind, cursor)

    async def read_resource(
        self, name: str, uri: str, *, rc: RunContext | None = None, owner_cli: bool = False
    ) -> types.ReadResourceResult:
        return await self._access(name, rc, owner_cli).read_resource(uri)

    async def get_prompt(
        self,
        name: str,
        prompt: str,
        arguments: dict[str, str] | None = None,
        *,
        rc: RunContext | None = None,
        owner_cli: bool = False,
    ) -> types.GetPromptResult:
        return await self._access(name, rc, owner_cli).get_prompt(prompt, arguments)

    async def complete(
        self,
        name: str,
        kind: str,
        target: str,
        argument: str,
        value: str,
        *,
        rc: RunContext | None = None,
        owner_cli: bool = False,
    ) -> mcp_conn.CompletionPage:
        return await self._access(name, rc, owner_cli).complete(kind, target, argument, value)

    async def preview_skill(self, name: str, uri: str, *, owner_cli: bool = False) -> SkillPreview:
        return await self._access(name, None, owner_cli).preview_skill(uri)

    def any_beyond_tools(self) -> bool:
        return any(self.beyond_tools(st) for st in self._states.values())

    # ---- the owner-facing interface (`pa mcp`) -----------------------------------------------
    # ---- 面向主人的接口（`pa mcp`） ----
    async def inspect(self, name: str, *, skills: bool = False) -> ServerReport:
        """Explicit CLI inspection. The operation neither grants access nor registers a tool."""
        st = self._state(name)
        if type(skills) is not bool or (
            skills and not (self.config.enabled and st.config.enabled and st.config.skills)
        ):
            raise McpAccessError("disabled")
        self._bind()
        assert self._lock is not None
        async with self._lock:
            if st.conn is not None:
                await self._drop(st)
            await self._connect(st, self.clock.now(), inspect=True, skills=skills)
            return self._report(st)

    @staticmethod
    def _review_digest(report: ServerReport) -> str:
        return digest_of(
            {
                "name": report.name,
                "transport": report.transport,
                "status": report.status,
                "resources": report.has_resources,
                "templates": report.has_templates,
                "prompts": report.has_prompts,
                "kinds": report.catalog_kinds,
                "checked": report.catalog_checked,
                "failed": report.catalog_failed,
                "facts": repr(report.facts),
                "login": report.needs_login,
                "tools": [
                    (
                        t.name,
                        t.digest,
                        t.definition,
                        t.filtered,
                        t.category.value,
                        t.review.value,
                        t.withheld,
                        t.offered,
                        t.public,
                    )
                    for t in report.tools
                ],
            }
        )

    def _check_report(self, st: ServerState, shown: ServerReport, *, catalog: bool = False) -> None:
        """Called inside the writer transaction. A close does not consume a review."""
        if catalog and st.conn is not None and not self._current(st):
            raise McpAccessError("stale")
        ticket = self._reviews.get(shown._ticket)
        if not ticket or shown.name != st.config.name or shown.status != "connected":
            raise McpAccessError("review_required")
        if (
            not 0 <= self.clock.now() - ticket.created < REVIEW_S
            # Exact tool definitions cannot approve a changed listing. Catalog
            # grants cover a whole kind, so a superseded check is insufficient.
            or (catalog and ticket.catalog_epoch != st.catalog_epoch)
            or ticket.target != self._target(shown.name)
            or ticket.policy != self._policy(st)
            or ticket.revision != self.pins.fingerprint(shown.name)
        ):
            raise McpAccessError("stale")
        try:
            valid = ticket.digest == self._review_digest(shown)
        except (TypeError, ValueError, AttributeError, RecursionError):
            valid = False
        if not valid:
            raise McpAccessError("invalid")

    def pin(self, name: str, report: ServerReport | None = None, *, by: str = "owner") -> int:
        """Approve precisely the reviewed definitions, even after closing the inspection."""
        st = self._state(name)
        shown = report if report is not None else self._report(st)
        with self.pins.db.tx():
            self._check_report(st, shown)
            definitions = [t.definition for t in shown.tools if not t.filtered]
            if not definitions:
                raise McpAccessError("review_required")
            count = self.pins.replace(name, definitions, by=by)
        self._reviews.pop(shown._ticket, None)
        return count

    def pin_catalog(self, name: str, report: ServerReport) -> int:
        st = self._state(name)
        with self.pins.db.tx():
            self._check_report(st, report, catalog=True)
            if not (self.config.enabled and st.config.enabled and st.config.resources):
                raise McpAccessError("disabled")
            kinds = report.catalog_kinds
            if not kinds:
                raise McpAccessError("review_required")
            if (
                kinds != tuple(k for k in CATALOG if k in kinds)
                or not set(kinds) <= set(report.catalog_checked)
                or set(report.catalog_checked).intersection(report.catalog_failed)
                or report.has_resources != bool({"resources", "templates"}.intersection(kinds))
                or report.has_templates != ("templates" in kinds)
                or report.has_prompts != ("prompts" in kinds)
            ):
                raise McpAccessError("invalid")
            self.pins.set_catalog(name, kinds)
        self._reviews.pop(report._ticket, None)
        return len(kinds)

    def catalog_revision(self, name: str) -> str | None:
        authority = self._authority(name)
        return authority.revision if authority.grants else None

    def forget_catalog(self, name: str, *, expected_revision: str) -> bool:
        self._state(name)
        with self.pins.db.tx():
            if not expected_revision or self.catalog_revision(name) != expected_revision:
                return False
            self.pins.set_catalog(name, ())
        return True

    def report(self, name: str) -> ServerReport:
        return self._report(self._state(name))

    async def login(
        self,
        name: str,
        *,
        show: Callable[[str], None],
        open_browser: bool = True,
        ask: Callable[[threading.Event], str | None] | None = None,
        review: Callable[[mcp_auth.AuthReview], Awaitable[bool]] | None = None,
        require_current: Callable[[], None] | None = None,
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
        st = self._state(name)
        cfg = st.config
        if cfg.auth == "none":
            raise McpStartError(
                'this server does not sign in with OAuth (`auth = "oauth"` or `"client_credentials"`)'
            )
        epoch = self.pins.login_epoch(name)
        if self.logout_pending(name):
            raise McpLogoutError()
        if cfg.protocol not in ("auto", "legacy"):
            # A fixed protocol skips discovery. Never open a browser, fall back
            # to a different protocol, or try an unrelated tool to prove login.
            raise McpLoginUnverified()
        target = self._target(name, with_account=False)
        policy = self._policy(st)
        revision = self.pins.fingerprint(name)
        deadline = self.clock.now() + mcp_auth.LOGIN_WAIT_S + cfg.connect_timeout_s
        active, shown, reviewed = True, False, False

        def current() -> None:
            if (
                not active
                or self.clock.now() >= deadline
                or st.config is not cfg
                or epoch != self.pins.login_epoch(name)
                or target != self._target(name, with_account=False)
                or policy != self._policy(st)
                or revision != self.pins.fingerprint(name)
            ):
                raise McpAccessError("stale")
            if require_current is not None:
                try:
                    require_current()
                except Exception:
                    raise McpAccessError("stale") from None

        def present(address: str) -> None:
            nonlocal shown
            current()
            shown = True
            show(address)
            current()

        async def confirm(request: mcp_auth.AuthReview) -> bool:
            nonlocal reviewed
            current()
            if (
                reviewed
                or review is None
                or require_current is None
                or not cfg.enabled
                or not self.config.enabled
                or not isinstance(request, mcp_auth.AuthReview)
                or request.server != name
                or request.tool is not None
                or request.method not in ("server/discover", "initialize")
                or request.reason not in ("login", "scope", "issuer")
                or (cfg.oauth_scopes and not set(request.scopes) <= set(cfg.oauth_scopes))
                or (cfg.oauth_issuer and not issuers_match(cfg.oauth_issuer, request.issuer))
            ):
                return False
            reviewed = True
            accepted = await review(request)
            current()
            return accepted is True

        def owner(callback: mcp_auth.CallbackSource, browser: bool) -> mcp_auth.Interactive:
            return mcp_auth.Interactive(
                present,
                callback,
                open_browser=browser,
                review=confirm if review is not None and require_current is not None else None,
                require_current=current,
            )

        async def prove(interactive: mcp_auth.Interactive | None, wait: float) -> ServerFacts:
            nonlocal epoch
            current()
            settings = self._resolve(cfg, interactive)
            begin = getattr(settings.auth, "begin_login", None)
            commit = getattr(settings.auth, "commit_login", None)
            if not callable(begin) or not callable(commit):
                raise McpLoginUnverified()
            begin(current)
            # Neither token exchange nor opening a connection proves that a grant
            # can be published. Stage it privately until the authenticated reply.
            with mcp_conn.request_guard(current):
                facts = await self._prove(cfg, settings, wait + cfg.connect_timeout_s)
            try:
                with self._login_writer(name):
                    current()
                    pending = getattr(settings.auth, "pending_login", None)
                    if pending is None or pending.verified is not True:
                        raise mcp_conn.McpOperationError("disabled")
                    # The database cannot roll back an external replace. Reserve
                    # the new identity durably first. A crash in between leaves a
                    # detectable mismatch and requires explicit cleanup.
                    publish = pending.candidate is not None and (shown or reviewed)
                    if publish:
                        durable: list[str] = []
                        with self.pins.db.tx():
                            current()
                            reserved = self.pins.changed_login(name, expected=epoch, publish=True)
                            if not reserved:
                                raise McpAccessError("stale")
                            self.pins.db.after_commit(lambda: durable.append(reserved))
                        if not durable:
                            raise McpLoginUnverified()
                        epoch = durable[0]
                    current()
                    commit(epoch=epoch if publish else None)
            except (OSError, sqlite3.Error):
                raise McpLoginUnverified() from None
            return facts

        try:
            current()
            if cfg.auth == "client_credentials":
                return await prove(None, 0)
            if ask is not None:
                return await prove(
                    owner(mcp_auth.PastedCallback(ask), False), mcp_auth.LOGIN_WAIT_S
                )
            async with mcp_auth.LoopbackCallback(self.config.oauth_port) as callback:
                return await prove(owner(callback, open_browser), callback.wait_s)
        finally:
            active = False

    async def _prove(self, cfg: McpServerConfig, settings: Settings, wait: float) -> ServerFacts:
        """Connect once, with a sign-in allowed to take `wait` seconds, and let go again.

        连接一次，其间允许一次登录花上 `wait` 秒，然后放手。
        """
        transport = sse_transport if cfg.transport == "sse" else http_transport
        stream = transport(
            settings.url,
            headers=settings.headers or None,
            timeout_s=cfg.connect_timeout_s,
            auth=settings.auth,
        )
        conn = ClientConnection(
            stream,
            name=cfg.name,
            mode=cfg.protocol,
            connect_timeout_s=wait,
            call_timeout_s=cfg.call_timeout_s,
            listen=False,
        )
        try:
            await conn.start()
            if (
                not conn.facts.capabilities_known
                or getattr(stream, "login_verified", False) is not True
            ):
                raise McpLoginUnverified()
            return conn.facts
        except Exception as exc:
            # HTTP exceptions often include the full endpoint, including its query.
            cause = unwrap(exc)
            if isinstance(cause, httpx2.HTTPStatusError):
                raise McpLoginUnverified(cause.response.status_code) from None
            if isinstance(cause, httpx2.HTTPError | OSError):
                raise McpLoginUnverified() from None
            raise
        finally:
            await conn.aclose(force=True)

    def logout(self, name: str) -> bool:
        """Forget the sign-in to a server. True if there was one.

        忘掉对一个服务器的登录。原来有登录就返回 True。
        """
        self._state(name)
        # Commit the revocation first. An unlink error (or crash) must not
        # revive old callbacks or let another process use a residual credential.
        try:
            with self._login_writer(name):
                pending = self.pins.changed_login(name, pending=True)
                with self.pins.db.tx():
                    if not pending or pending != self.pins.login_epoch(name):
                        raise McpLogoutError()
                    cleared = mcp_auth.FileTokenStorage(self.auth_file(name)).clear()
                    if self.pins.changed_login(name, expected=pending) is None:
                        raise McpLogoutError()
                    return cleared
        except (OSError, sqlite3.Error):
            raise McpLogoutError() from None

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
                state.connection_id = ""
                self._invalidate(state)
                state.catalog_grants = ()
                state.facts = ServerFacts()
                state.status = "stopped"
                state.tools = []
                state.calls = []
            self._unregister_all()
        self._loop = loop
        self._lock = asyncio.Lock()

    def _report(self, st: ServerState) -> ServerReport:
        ticket = secrets.token_hex(24) if self._current(st) else ""
        report = ServerReport(
            name=st.config.name,
            transport=st.config.transport,
            status=st.status,
            error=st.error,
            tools=deepcopy(st.tools),
            log_tail=self.log_tail(st.config.name) if st.config.transport == "stdio" else "",
            facts=st.facts,
            needs_login=st.needs_login,
            has_resources=st.has_resources,
            has_prompts=st.has_prompts,
            has_templates=st.has_templates,
            catalog_kinds=st.catalog_kinds,
            catalog_checked=st.catalog_checked,
            catalog_failed=st.catalog_failed,
            _ticket=ticket,
        )
        if ticket:
            if len(self._reviews) >= 64:
                del self._reviews[next(iter(self._reviews))]
            self._reviews[ticket] = _Review(
                st.catalog_epoch,
                self.clock.now(),
                st.target,
                st.policy,
                st.pins_seen,
                self._review_digest(report),
            )
        return report

    async def _ensure(self, st: ServerState, now: float) -> None:
        cfg = st.config
        authority = self._authority(cfg.name)
        first = cfg.pin == "auto" and not authority.revision
        approved = authority.tools or (authority.grants and cfg.resources)
        if not approved and not first:
            if st.conn is not None:
                await self._drop(st)
            st.status = "review"
            st.error = ""
            return
        if st.conn is not None and (
            st.target != self._target(cfg.name)
            or st.policy != self._policy(st)
            or st.inspecting_skills
        ):
            await self._drop(st)
        if st.status == "connected" and st.conn is not None:
            try:
                changed = st.conn.changes()
                # A CLI inspection is not a grant. Never share its unreviewed catalog
                # evidence or skill manifest with a runtime call.
                inspected, st.inspected = st.inspected, False
                if self._stale(st) or "tools" in changed:
                    st.pins_seen = authority.revision
                    await self._relist(st, now)
                elif changed or inspected or authority.revision != st.pins_seen:
                    self._invalidate(st)
                    st.pins_seen = authority.revision
                    self._classify(st, automatic=first)
                    await self._look_beyond(st)
            except asyncio.CancelledError:
                await self._drop(st)
                raise
            except Exception as exc:
                await self._fail(st, now, exc)
            return
        if now < st.retry_at and not self._signed_in_since(st):
            return
        await self._connect(st, now, expected=authority.revision)

    def _check_source(self, st: ServerState) -> None:
        if (
            st.conn is None
            or st.target != self._target(st.config.name)
            or (st.config.auth != "none" and self.logout_pending(st.config.name))
            or st.policy != self._policy(st)
            or st.pins_seen != self.pins.fingerprint(st.config.name)
        ):
            raise McpAccessError("stale")

    async def _connect(
        self,
        st: ServerState,
        now: float,
        *,
        inspect: bool = False,
        skills: bool = False,
        expected: str | None = None,
    ) -> None:
        cfg = st.config
        settings: Settings | None = None
        try:
            st.target = self._target(cfg.name)
            st.policy = self._policy(st)
            st.pins_seen = self.pins.fingerprint(cfg.name)
            if not inspect:
                authority = self._authority(cfg.name)
                if st.pins_seen != expected or not (
                    authority.tools
                    or (authority.grants and cfg.resources)
                    or (cfg.pin == "auto" and not authority.revision)
                ):
                    raise McpAccessError("stale")
            st.inspected, st.inspecting_skills = inspect, skills
            st.connection_id = secrets.token_hex(16)
            settings = self._resolve(cfg)
            conn = self._factory(cfg, settings, self._handlers(cfg, skills=skills))
            st.conn = conn
            self._check_source(st)
            await conn.start()
            self._check_source(st)
            st.facts = conn.facts
            await self._relist(st, now)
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
        if cfg.auth != "none" and self.logout_pending(cfg.name):
            raise McpLogoutError()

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
        if auth is not None:
            # SDK background GETs and session teardown have no model call guard.
            # Keep them on the exact account and connection which initiated them.
            st = self._state(cfg.name)
            connection = st.connection_id
            target, policy = self._target(cfg.name), self._policy(st)
            revision = self.pins.fingerprint(cfg.name)

            def current() -> None:
                if (
                    st.config is not cfg
                    or connection != st.connection_id
                    or target != self._target(cfg.name)
                    or policy != self._policy(st)
                    or self.logout_pending(cfg.name)
                    or self.pins.fingerprint(cfg.name) != (st.pins_seen if connection else revision)
                ):
                    raise McpAccessError("stale")

            bind = getattr(auth, "bind_authority", None)
            if not callable(bind):
                raise McpAccessError("unsupported")
            bind(current)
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
    def _handlers(self, cfg: McpServerConfig, *, skills: bool = False) -> Handlers:
        name = cfg.name
        st = self._state(name)
        connection_id = st.connection_id

        def find() -> ActiveCall | None:
            return (
                self.active_call(name)
                if connection_id and st.connection_id == connection_id
                else None
            )

        broker = Broker(
            cfg,
            find=find,
            asker=self.asker,
            sampler=self.sampler,
            log_path=self.log_path(name),
            environ=self._environ,
        )
        handlers = broker.handlers()
        handlers.skills = skills
        handlers.bind_call = lambda: self._bind_call(find())
        if cfg.tasks:
            handlers.extensions.append(
                TasksExtension(
                    server=name,
                    wait_s=cfg.task_wait_s,
                    extend=lambda seconds: self._extend(find(), seconds),
                )
            )
        return handlers

    def active_call(self, server: str) -> ActiveCall | None:
        """Only a live bound call, or a single unambiguous legacy callback."""
        st = self._states.get(server)
        if st is None:
            return None
        call = ACTIVE.get()
        if call is not None:
            return call if any(call is item for item in st.calls) else None
        if not st.facts.modern and len(st.calls) == 1:
            return st.calls[0]
        return None

    @staticmethod
    def _personal_web(rc: RunContext) -> bool:
        app = rc.app
        return (
            rc.origin.channel == "web"
            and rc.origin.interactive
            and rc.trust is Trust.OWNER
            and rc.profile == "full"
            and rc.principal_id == app.space_owner_id == OWNER_ID
            and app.space_id == OWNER_SPACE
            and (app.collaboration is None or app.collaboration.root is app)
        )

    def _end_progress(self, call: ActiveCall) -> None:
        binding = self._progress_keys.pop(id(call), None)
        if binding is not None and call.run is not None:
            call.run.app.live.mcp_progress_end(*binding)

    def _bind_call(self, call: ActiveCall | None) -> mcp_conn.CallHooks:
        if call is None:
            raise mcp_conn.McpOperationError("stale")
        call.require_current()
        binding, rc = self._progress_keys.get(id(call)), call.run
        if binding is None or rc is None or not self._personal_web(rc):
            return mcp_conn.CallHooks(call.require_current)
        last = -1.0

        def check() -> None:
            # The SDK checks this before forwarding a progress notification.
            # A stale run must disappear even when no more callbacks will arrive.
            try:
                call.require_current()
            except (Exception, asyncio.CancelledError):
                self._end_progress(call)
                raise

        def progress(value: float, total: float | None = None) -> None:
            nonlocal last
            if self._progress_keys.get(id(call)) != binding:
                return
            if not valid_progress(value, total) or value < last:
                return
            try:
                check()
            except Exception:
                return
            if self._personal_web(rc):
                last = value
                rc.app.live.mcp_progress(*binding, value, total)

        return mcp_conn.CallHooks(check, progress)

    @staticmethod
    def _extend(call: ActiveCall | None, seconds: float) -> None:
        if call is not None:
            call.require_current()
            call.extend(seconds)

    def extra_s(self, st: ServerState) -> float:
        """The most time a call may be given on top of its own limit: waiting for the owner, and
        waiting for a task the server started.

        一次调用在自己的时限之外，最多还可以得到多少时间：等主人，以及等服务器启动的任务。
        """
        cfg = st.config
        asks = self.asker is not None and (cfg.elicitation == "ask" or cfg.sampling == "ask")
        return (MAX_QUESTIONS * cfg.elicit_wait_s if asks else 0.0) + (
            cfg.task_wait_s if cfg.tasks and st.facts.tasks else 0.0
        )

    @staticmethod
    def _identity(
        target: str,
        revision: str,
        policy: str,
        name: str,
        digest: str,
        category: Category,
    ) -> str:
        return digest_of(
            {
                "target": target,
                "revision": revision,
                "policy": policy,
                "tool": name,
                "digest": digest,
                "category": category.value,
            }
        )

    def _definition_id(self, st: ServerState, info: ToolInfo) -> str:
        """Stable across a restart, unlike a registered function's live generation."""
        return self._identity(
            st.target, st.pins_seen, st.policy, info.name, info.digest, info.category
        )

    @staticmethod
    def _listed(st: ServerState, tool: str) -> ToolInfo:
        matches = [t for t in st.tools if t.name == tool]
        if (
            len(matches) != 1
            or not matches[0].offered
            or matches[0].filtered
            or matches[0].review is not Review.TRUSTED
            or digest_of(matches[0].definition) != matches[0].digest
        ):
            raise McpAccessError("review_required")
        return matches[0]

    def task_origin(self, st: ServerState, tool: str, rc: RunContext) -> TaskOrigin:
        actor = self._actor(rc)
        if not self.offers(st, "tasks", rc.profile):
            raise McpAccessError("unsupported")
        info = self._listed(st, tool)
        source = digest_of({"actor": actor, "definition": self._definition_id(st, info)})
        return TaskOrigin(source, tool, info.digest, deepcopy(info.definition.get("outputSchema")))

    def receipt_current(self, rc: RunContext, ref: str) -> bool:
        """Check a saved local receipt during recovery, without starting or using a connection.

        This proves only the local binding. It says nothing about the remote task's
        outcome and does not authorize polling or resubmission.
        """
        try:
            actor = self._actor(rc)
            record = self.task_store.lookup(ref)
            st = self._state(record.server)
            cfg = st.config
            if (
                not self.config.enabled
                or not cfg.enabled
                or not cfg.tasks
                or rc.profile not in cfg.profiles
                or st.needs_login
                or st.status not in ("connected", "stopped")
            ):
                return False
            authority = self._authority(record.server)
            if not authority.tools:
                return False
            pin = self.pins.for_server(record.server).get(record.tool)
            if not pin or pin.digest != record.digest or digest_of(pin.definition) != record.digest:
                return False
            if st.status == "connected" and (
                "tasks" not in self._capabilities(st, rc.profile)
                or self._listed(st, record.tool).digest != record.digest
                or st.pins_seen != authority.revision
            ):
                return False
            identity = self._identity(
                authority.target,
                authority.revision,
                self._policy(st),
                record.tool,
                pin.digest,
                self._category(cfg, pin.definition),
            )
            if digest_of({"actor": actor, "definition": identity}) != record.source:
                return False
            self.task_store.check(record)
            return self._actor(rc) == actor and self._authority(record.server) == authority
        except Exception:
            return False

    def new_call(
        self, st: ServerState, tool: str, context: Any, *, origin_tool: str | None = None
    ) -> ActiveCall:
        rc = getattr(context, "context", None)
        actor = self._actor(rc)
        if not isinstance(rc, RunContext) or not self._current(st):
            raise McpAccessError("disabled")
        caps = self._capabilities(st, rc.profile)
        if not caps:
            raise McpAccessError("disabled")
        conn, generation, run_id = st.conn, st.generation, rc.run_id
        lease, approval, origin = rc.lease, rc.approval_generation, rc.origin
        meta = tool.startswith(f"{mcp_tool.NAME}:") and origin_tool != tool
        selected = origin_tool if meta else tool
        info = self._listed(st, selected) if selected is not None else None
        if info is not None and "tools" not in caps:
            raise McpAccessError("review_required")
        if meta and origin_tool is not None and "tasks" not in caps:
            raise McpAccessError("unsupported")
        definition = self._definition_id(st, info) if info is not None else None
        call = ActiveCall(
            server=st.config.name,
            tool=tool,
            run=rc,
            call_id=str(getattr(context, "tool_call_id", "") or ""),
            task_store=self.task_store,
            task_origin=(
                self.task_origin(st, selected, rc)
                if selected is not None and "tasks" in caps
                else None
            ),
        )

        def require_current() -> None:
            if (
                not any(c is call for c in st.calls)
                or st.conn is not conn
                or generation != st.generation
                or rc.run_id != run_id
                or actor != self._actor(rc)
                or rc.lease is not lease
                or rc.approval_generation != approval
                or origin != rc.origin
                or not self._current(st)
                or caps != self._capabilities(st, rc.profile)
            ):
                raise McpAccessError("stale")
            if (
                selected is not None
                and self._definition_id(st, self._listed(st, selected)) != definition
            ):
                raise McpAccessError("review_required")

        call.require_current = require_current
        return call

    @asynccontextmanager
    async def running(self, st: ServerState, call: ActiveCall) -> AsyncIterator[ActiveCall]:
        """Time a call: its own limit, plus what it spends waiting for the owner (up to `extra_s`).

        给一次调用计时：它自己的时限，加上它等主人所花的时间（最多 `extra_s`）。
        """
        st.calls.append(call)
        token = ACTIVE.set(call)
        rc = call.run
        if rc is not None and self._personal_web(rc):
            self._progress_keys[id(call)] = (rc.run_id, secrets.token_hex(16))
        try:
            async with asyncio.timeout(st.config.call_timeout_s) as scope:
                call.require_current()
                call.extend = _extender(scope, self.extra_s(st))
                call.wait_scope = scope
                yield call
                call.require_current()
        finally:
            ACTIVE.reset(token)
            st.calls[:] = [item for item in st.calls if item is not call]
            self._end_progress(call)

    # ---- connections coming and going ------------------------------------------------------------
    async def _relist(self, st: ServerState, now: float) -> None:
        """Even a long peer TTL cannot prolong the owner's review interval."""
        assert st.conn is not None
        self._invalidate(st)
        st.refreshing = True
        try:
            st.raw_tools = []
            if not st.inspecting_skills and self._declares(st, "tools"):
                with mcp_conn.request_guard(lambda: self._check_source(st)):
                    tools = await asyncio.wait_for(
                        st.conn.list_tools(fresh=True), st.config.connect_timeout_s
                    )
                st.raw_tools = list(tools)
            self._classify(st, automatic=not st.inspected)
            st.listed_at = now
            st.suspect = False
            await self._look_beyond(st)
        finally:
            st.refreshing = False

    async def _look_beyond(self, st: ServerState) -> None:
        """Probe declared, authorized kinds independently. Only EOF proves an empty listing."""
        conn = st.conn
        if conn is None or not st.config.resources or st.inspecting_skills:
            return
        checked, found, failed = [], [], []
        st.refreshing = True
        try:
            for kind in CATALOG:
                if not self._declares(st, kind) or (
                    not st.inspected and kind not in st.catalog_grants
                ):
                    continue
                self._check_source(st)
                try:
                    async with asyncio.timeout(LOOK_S):
                        hit = await mcp_catalog.probe(conn, kind, lambda: self._check_source(st))
                except Exception:
                    self._check_source(st)
                    failed.append(kind)
                else:
                    checked.append(kind)
                    if hit:
                        found.append(kind)
            self._check_source(st)
            st.catalog_kinds = tuple(found)
            st.catalog_checked = tuple(checked)
            st.catalog_failed = tuple(failed)
            st.has_templates = "templates" in found
            st.has_resources = st.has_templates or "resources" in found
            st.has_prompts = "prompts" in found
        finally:
            st.refreshing = False

    async def _fail(
        self, st: ServerState, now: float, exc: BaseException, *, login: bool = False
    ) -> None:
        st.failures += 1
        st.needs_login = login or isinstance(unwrap(exc), NeedsLogin)
        if st.needs_login:
            st.login_mark = self._mark(st.config.name)
            # An OAuth challenge may interrupt discovery before the login callback.
            # Build the hint from the validated local name, never the response.
            text = f"Sign in with `pa mcp login {st.config.name}`."
        else:
            text = describe_error(exc, st.config.connect_timeout_s)
        st.error = redact(text, known_secret_values(self._environ))
        st.status = "failed"
        st.tools = []
        st.raw_tools = []
        st.retry_at = now + min(MAX_BACKOFF_S, self.config.retry_s * 2 ** (st.failures - 1))
        log.warning("MCP server unavailable (%s)", type(unwrap(exc)).__name__)
        await self._drop(st)

    async def _drop(self, st: ServerState, *, closing: bool = False) -> None:
        # A CLI command closes its connection before showing the confirmation.
        # A new listing, a notification or a failure supersedes that review.
        keep_review = closing and (st.conn is None or self._current(st))
        conn, st.conn = st.conn, None
        st.connection_id = ""
        self._invalidate(st, keep_review=keep_review)
        st.facts = ServerFacts()
        st.catalog_grants = ()
        st.inspected = st.inspecting_skills = False
        st.review_pending = False
        st.tools = []
        st.raw_tools = []
        st.calls.clear()
        if st.status == "connected":
            st.status = "stopped"
        if conn is not None:
            try:
                await conn.aclose()
            except Exception as exc:
                log.warning("Could not close an MCP server (%s)", type(unwrap(exc)).__name__)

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

    def _classify(self, st: ServerState, *, automatic: bool) -> None:
        cfg = st.config
        duplicates = Counter(t.name for t in st.raw_tools)
        infos: list[ToolInfo] = []
        for raw in st.raw_tools:
            try:
                definition = definition_of(raw)
                digest = digest_of(definition)
            except (TypeError, ValueError, RecursionError):
                # A malformed tool is not permission to invent a substitute.
                continue
            name = definition["name"]
            info = ToolInfo(
                name=name,
                definition=definition,
                digest=digest,
                review=Review.UNREVIEWED,
                category=self._category(cfg, definition),
            )
            if cfg.allow_tools and not matches_any(name, cfg.allow_tools):
                info.filtered = "not in allow_tools"
            elif matches_any(name, cfg.deny_tools):
                info.filtered = "in deny_tools"
            elif duplicates[name] != 1 or not name.strip():
                info.filtered = "ambiguous tool name"
            else:
                try:
                    parameters_schema(definition["inputSchema"])
                    if "outputSchema" in definition:
                        check_schema(definition["outputSchema"])
                except (UnsupportedSchema, TypeError, ValueError, RecursionError):
                    info.filtered = "unsupported schema"
            infos.append(info)
        wanted = [i.definition for i in infos if not i.filtered]
        with self.pins.db.tx():
            self._check_source(st)
            authority = self._authority(cfg.name)
            if automatic and cfg.pin == "auto" and not authority.revision and wanted:
                self.pins.replace(cfg.name, wanted, by="auto")
                authority = self._authority(cfg.name)
            pins = self.pins.for_server(cfg.name) if authority.tools else {}
            st.pins_seen = authority.revision
            st.catalog_grants = authority.grants
        for info in infos:
            info.review = self.pins.review(pins, info.definition)
            if info.filtered:
                continue
            if info.review is not Review.TRUSTED:
                info.withheld = {
                    Review.UNREVIEWED: "not reviewed yet",
                    Review.NEW: "new since your review",
                    Review.CHANGED: "changed since your review",
                }[info.review]
            else:
                info.offered = True
        st.tools = infos
        st.review_pending = False

    # ---- the tool registry --------------------------------------------------------------------
    # ---- 工具注册表 ----
    def _sync_registry(self) -> None:
        desired: dict[str, tuple[ServerState, ToolInfo]] = {}
        taken: set[str] = {n for n in self.registry.names() if n not in self._registered}
        for st in self._states.values():
            if not st.config.enabled or not self._current(st):
                continue
            for info in st.tools:
                if info.filtered or info.review is not Review.TRUSTED:
                    continue
                if len(desired) >= self.config.max_tools:
                    info.offered = False
                    info.withheld = f"over the limit of {self.config.max_tools} MCP tools"
                    continue
                info.public = public_name(st.config.name, info.name, taken | set(desired))
                info.offered = True
                info.withheld = ""
                desired[info.public] = (st, info)

        for name in list(self._registered):
            wanted = desired.get(name)
            if wanted is None or self._registered[name] != self._registration(*wanted):
                self.registry.unregister(name)
                del self._registered[name]
        for name, (st, info) in desired.items():
            if name in self._registered:
                continue
            try:
                self.registry.register(self._tool_def(st, info))
            except ValueError:
                log.warning("MCP tool skipped because of a name conflict")
                info.offered = False
                info.withheld = "its name clashes with another tool"
                continue
            self._registered[name] = self._registration(st, info)
        self._sync_meta()

    def _sync_meta(self) -> None:
        """The `mcp_hub` tool exists while some connected server has resources, prompts or tasks to
        offer, and is open to the kinds of run those servers are.

        只要有连着的服务器提供资源、提示模板或任务，`mcp_hub` 工具就存在，并且对这些服务器所对应的运
        行类型开放。
        """
        eligible = [st for st in self._states.values() if self.beyond_tools(st)]
        profiles = frozenset(p for st in eligible for p in st.config.profiles)
        identity = digest_of(
            {
                st.config.name: (
                    st.target,
                    st.pins_seen,
                    st.policy,
                    sorted(st.catalog_grants),
                    st.facts.tasks,
                    [i.digest for i in st.tools if i.offered],
                )
                for st in eligible
            }
        )
        wanted = (
            digest_of({"definition": identity, "active": [st.generation for st in eligible]})
            if profiles
            else None
        )
        if wanted == self._meta:
            return
        if self._meta is not None:
            self.registry.unregister(mcp_tool.NAME)
            self._meta = None
        if wanted is not None:
            definition = mcp_tool.build(self, profiles)
            invoke = definition.tool.on_invoke_tool

            async def guarded(context: Any, args: str) -> Any:
                if self._meta != wanted:
                    return self._refused()
                return await invoke(context, args)

            definition.tool.on_invoke_tool = guarded
            try:
                self.registry.register(replace(definition, definition_id=identity))
            except ValueError:
                log.warning("the %s tool clashes with another tool and is skipped", mcp_tool.NAME)
                return
            self._meta = wanted

    def beyond_tools(self, st: ServerState) -> bool:
        return any(
            self._capabilities(st, profile) - {"tools"} for profile in st.config.profiles
        ) and self._current(st)

    def _unregister_all(self) -> None:
        for name in self._registered:
            self.registry.unregister(name)
        self._registered.clear()
        if self._meta is not None:
            self.registry.unregister(mcp_tool.NAME)
            self._meta = None

    def _registration(self, st: ServerState, info: ToolInfo) -> str:
        return f"{st.generation}.{self._definition_id(st, info)}"

    def _tool_def(self, st: ServerState, info: ToolInfo) -> ToolDef:
        cfg = st.config
        hub, server_name, tool_name = self, cfg.name, info.name
        registration = self._registration(st, info)

        async def invoke(context: Any, raw_args: str) -> ToolResult:
            return await hub._call(context, server_name, tool_name, raw_args, expected=registration)

        def available(_app: Any) -> str | None:
            if self._registered.get(info.public) != registration or not self._current(st):
                return "MCP tool needs a current review."
            return None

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
            available=available,
            definition_id=self._definition_id(st, info),
            effect="read_only" if matches_any(info.name, cfg.read_only) else "may_write",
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
        local = isinstance(result, ProductResult)
        text = rendered.text
        if not local:
            if cfg.taints:
                text = wrap_untrusted(text, f"mcp:{cfg.name}")
            if rendered.is_error:
                text = f"The tool {label} reported a failure:\n{text}"
            elif text.startswith("Error"):
                text = f"Result: {text}"
        return ToolResult(
            self.with_notes(call, text),
            error=rendered.is_error,
            untrusted=cfg.taints and not local,
            effect_state=call.effect_state or "acknowledged",
            receipt_ref=call.receipt_ref,
            source_state="partial" if rendered.omitted or rendered.truncated else "complete",
        )

    def fenced(self, st: ServerState, call: ActiveCall, text: str) -> ToolResult:
        """Text a server wrote (a resource, a prompt, a listing), shown as outside content.

        服务器写的文字（一个资源、一个提示模板、一份清单），作为外部内容展示。
        """
        if st.config.taints:
            text = wrap_untrusted(text, f"mcp:{st.config.name}")
        return ToolResult(
            self.with_notes(call, text),
            untrusted=st.config.taints,
            source_state="complete",
            effect_state=call.effect_state or "acknowledged",
            receipt_ref=call.receipt_ref,
        )

    def failure(
        self, st: ServerState, label: str, call: ActiveCall, exc: BaseException
    ) -> ToolResult:
        """What the model hears when a call did not come back with a result.

        一次调用没有带回结果时，模型听到的内容。
        """
        failure = self._failure_text(st, label, call, exc)
        failure.effect_state = call.effect_state or "unknown"
        failure.receipt_ref = call.receipt_ref
        return failure

    def _failure_text(
        self, st: ServerState, label: str, call: ActiveCall, exc: BaseException
    ) -> ToolResult:
        cfg = st.config
        cause = unwrap(exc)
        if isinstance(cause, (McpAccessError, mcp_conn.McpOperationError)):
            if cause.code == "review_required":
                st.suspect = True
                self._invalidate(st)
            return ToolResult(
                "Error: MCP access changed or a resend was blocked. Verify the outcome before proceeding.",
                error=True,
            )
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
        log.warning("MCP call failed (%s)", type(unwrap(exc)).__name__)
        return ToolResult(
            self.with_notes(call, f"Error: the call to {label} failed ({type(exc).__name__})."),
            error=True,
        )

    @staticmethod
    def _refused(
        message: str = "MCP access is unavailable or needs a current review.",
    ) -> ToolResult:
        return ToolResult(f"Error: {message}", error=True, effect_state="not_started")

    async def _call(
        self,
        context: Any,
        server_name: str,
        tool_name: str,
        raw_args: str,
        *,
        expected: str | None = None,
    ) -> ToolResult:
        st = self._states.get(server_name)
        if st is None or st.conn is None or st.status != "connected":
            return self._refused(f"the MCP server {server_name!r} is not connected right now.")
        conn = st.conn
        try:
            args = loads_json(raw_args) if raw_args and raw_args.strip() else {}
        except ValueError:
            return self._refused("the arguments were not valid JSON.")
        if not isinstance(args, dict):
            return self._refused("the arguments must be a JSON object.")
        label = f"{server_name}/{tool_name}"
        try:
            info = self._listed(st, tool_name)
            registration = self._registration(st, info)
            if (expected is not None and registration != expected) or self._registered.get(
                info.public
            ) != registration:
                return self._refused()
            call = self.new_call(st, tool_name, context, origin_tool=tool_name)
        except McpAccessError:
            return self._refused()
        started = False
        try:
            async with self.running(st, call):
                # The SDK timeout includes time waiting for explicit input. The
                # outer timer is extended only for time actually spent waiting.
                started = True
                try:
                    result = await conn.call_tool(
                        tool_name, args, limit_s=st.config.call_timeout_s + self.extra_s(st)
                    )
                except TaskReceipt as receipt:
                    result = receipt.result
                call.require_current()
                return self.answer(st, label, call, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not started:
                return self._refused()
            return self.failure(st, label, call, exc)
