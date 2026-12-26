"""Tool metadata. Every tool declares a *category* and which run *profiles* may use it.

Capability narrowing beats approval and approval beats prompting: a run that has no business
touching the network is simply never given a network tool.

工具的元数据。每个工具都声明一个*类别*，以及哪些运行 *profile* 可以用它。

收窄能力，胜过审批；审批，胜过提示：一次本来就不该碰网络的运行，干脆永远拿不到网络工具。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from agents import FunctionTool

from personal_agent.security.sanitize import clipped, strip_invisible

DETAIL_CHARS = 400
"""The most of a call's `detail` that rules and the audit log see. A tool whose detail can be
longer says so itself (`...[+N more characters]`), and `detail_of` does it for the rest."""


class Category(StrEnum):
    # 读取本地或远程的数据，不改变任何东西
    READ = "read"  # reads local or remote data without changing anything
    MEMORY = "memory"  # reads/writes the agent's own memory / 读写 agent 自己的记忆
    NOTIFY = "notify"  # talks to the owner / 和主人说话
    REMIND = "remind"  # sets a one-off reminder for itself / 给自己设一个一次性的提醒
    SCHEDULE = "schedule"  # creates recurring wake-ups / 创建周期性的唤醒
    WRITE = "write"  # changes files or external state / 修改文件或外部状态
    EXEC = "exec"  # runs commands / 运行命令
    NET_WRITE = "net_write"  # sends data to the outside world / 把数据发到外部世界
    # 修改 agent 自己的配置或能力
    CONFIG = "config"  # changes the agent's own configuration or capabilities


# Run profiles, from most to least capable.
# 运行 profile，从能力最强到最弱。
FULL = "full"  # the owner is talking to the agent / 主人在和 agent 说话
# 定时器唤醒了 agent；没有人在等
SCHEDULED = "scheduled"  # a timer woke the agent; no human is waiting
# 被不是主人写的内容（webhook、第三方邮件）唤醒
UNTRUSTED = "untrusted"  # woken by content the owner did not write (webhook, third-party mail)
DREAM = "dream"  # nightly memory maintenance / 夜间的记忆整理

ALL_PROFILES = frozenset({FULL, SCHEDULED, UNTRUSTED, DREAM})

ToolEffect = Literal["read_only", "may_write"]
EffectState = Literal["not_started", "acknowledged", "unknown"]
SourceState = Literal["complete", "partial", "unknown"]


@dataclass(frozen=True)
class WriteIntent:
    """An operation after built-in argument parsing, used only to prevent replay.

    Only digests are saved. Empty targets mean a separate destination cannot be proved.
    A matching destination alone is never evidence that two operations are equivalent.
    """

    operation: Any
    targets: tuple[str, ...] = ()


class ToolResult(str):
    """Text plus explicit outcome and provenance at the tool/guard boundary.

    A failed remote call can still return untrusted text; a successful result can begin with
    "Error". Those are independent facts. Being a string keeps existing tool callers compatible;
    the guard consumes this metadata before storing or returning the cleaned text to the SDK.
    Plain strings from existing tools keep their previous behavior.

    文本，加上工具与守卫边界上明确的结果和来源。

    一次失败的远程调用，仍然可能返回不可信的文本；一次成功的结果，也可能以 "Error" 开头。这是两件互
    相独立的事实。保持为字符串，让现有的工具调用方继续兼容；守卫在存储清理后的文本、或把它返回给 SDK
    之前，会先消费这些元数据。现有工具返回的普通字符串，行为和以前一样。
    """

    error: bool
    untrusted: bool
    effect_state: EffectState | None
    receipt_ref: str | None
    source_state: SourceState
    exit_code: int | None

    def __new__(
        cls,
        text: str,
        *,
        error: bool = False,
        untrusted: bool = False,
        effect_state: EffectState | None = None,
        receipt_ref: str | None = None,
        source_state: SourceState = "unknown",
        exit_code: int | None = None,
    ) -> ToolResult:
        result = super().__new__(cls, text)
        result.error = error
        result.untrusted = untrusted
        # Receipt of a request, its eventual outcome and the coverage of this text
        # are independent. None identifies a legacy tool that made no effect claim.
        result.effect_state = effect_state
        result.receipt_ref = receipt_ref
        result.source_state = source_state
        result.exit_code = exit_code
        return result


@dataclass(frozen=True)
class ToolDef:
    name: str
    category: Category
    tool: FunctionTool
    profiles: frozenset[str] = ALL_PROFILES
    taints: bool = False
    """The tool returns content the owner did not write (web pages, mail, files from outside)."""
    source: str = "builtin"
    detail: Callable[[dict[str, Any]], str] | None = None
    """Short summary of one call for `tool:detail` rules and the audit log (a command, a host)."""
    review: Callable[[dict[str, Any]], str] | None = None
    """What the owner reads when asked to approve a call: everything the call would send, write or
    run, not only its `detail`. A tool whose approval hangs on something its short detail leaves
    out (the body of a request, the content of a file, the prompt of a recurring job) says it here;
    without one the owner is shown the detail."""
    views: Callable[[dict[str, Any]], Sequence[str]] | None = None
    """Further texts that `deny` and `always_ask` rules are tried on, besides the detail: for a
    shell line, each command inside it. A rule written for `rm -rf *` then also catches
    `cd build && rm -rf .`, which the detail alone (one text for the whole line) would not."""
    category_for: Callable[[Any, dict[str, Any]], Category] | None = None
    """Called with (run context, arguments): lets one tool change category by what it is asked to
    do (a reminder is lighter than a recurring job) or by what the run has already seen."""
    validate: Callable[[Any, dict[str, Any]], str | None] | None = None
    """Called with (run context, arguments) before policy: returns why the call cannot work, so
    the model hears about a mistake at once instead of the owner being asked to approve it."""
    floor: Callable[[Any, dict[str, Any]], str | None] | None = None
    """Called with (run context, arguments) before everything else: returns why this call must
    never run. Unlike `validate` this is a safety rule: no mode, rule or approval overrides it,
    and a check that crashes counts as a refusal."""
    available: Callable[[Any], str | None] | None = None
    """Called with the app: returns why the tool cannot be offered right now (no sandbox, say)."""
    timeout: Callable[[Any, dict[str, Any]], float] | None = None
    """Called with (app, arguments): how long one call may run, for tools that know better than
    the global tool timeout (a shell command that was given ten minutes)."""
    detail_for: Callable[[Any, dict[str, Any]], str] | None = None
    """Context-dependent policy detail, e.g. a path relative to this app's workspace. The
    callback must be side-effect free. `detail` remains the context-free display fallback."""
    views_for: Callable[[Any, dict[str, Any]], Sequence[str]] | None = None
    """Context-dependent extra deny/always-ask views, added to `views`. Must not perform I/O."""
    effect: ToolEffect | Callable[[Any, dict[str, Any]], ToolEffect] | None = None
    """Local replay classification. Remote annotations and policy allow rules confer no guarantee."""
    definition_id: str | None = None
    """Opaque identity of the reviewed definition, including its source and permission scope."""
    write_intent: Callable[[Any, dict[str, Any]], WriteIntent] | None = None
    """Built-in recovery comparison. Never substitutes for policy or full approval arguments."""

    def may_write(self, ctx: Any, args: dict[str, Any]) -> bool:
        if self.effect is not None:
            try:
                value = self.effect(ctx, args) if callable(self.effect) else self.effect
                return value != "read_only"
            except Exception:
                return True
        # Only the trusted local definition can exempt a connector from write
        # recovery. Remote names and read-only hints are not evidence.
        if self.source != "builtin":
            return True
        return self.category_of(ctx, args) != Category.READ

    def category_of(self, ctx: Any, args: dict[str, Any]) -> Category:
        """The category of this call. A category function that crashes gives the tool's own
        (strictest) category, never a lighter one.

        这次调用的类别。一个崩溃的类别函数，给出的是工具自己的（最严的）类别，绝不是更轻的。
        """
        if self.category_for is not None:
            try:
                return self.category_for(ctx, args)
            except Exception:
                return self.category
        return self.category

    def problem_with(self, ctx: Any, args: dict[str, Any]) -> str | None:
        """Why this call cannot work, if the tool can tell in advance. A validator that crashes
        says nothing: this is a convenience for the owner, never a security check.

        这次调用为什么行不通，如果工具能提前知道的话。一个崩溃的校验器什么也不说：这是给主人的方便，
        绝不是安全检查。
        """
        if self.validate is None:
            return None
        try:
            return self.validate(ctx, args)
        except Exception:
            return None

    def floor_of(self, ctx: Any, args: dict[str, Any]) -> str | None:
        """Why this call is forbidden outright. Fails closed: a broken check blocks the call.

        这次调用为什么被彻底禁止。失败即关闭：一个坏掉的检查会拦下调用。
        """
        if self.floor is None:
            return None
        try:
            return self.floor(ctx, args)
        except Exception:
            return "this call could not be checked against the safety rules"

    def unavailable(self, app: Any) -> str | None:
        """Why the tool cannot be offered right now. Fails closed: a broken check hides it.

        这个工具现在为什么不能提供。失败即关闭：一个坏掉的检查会把它藏起来。
        """
        if self.available is None:
            return None
        try:
            return self.available(app)
        except Exception:
            return "its availability could not be determined"

    def timeout_of(self, app: Any, args: dict[str, Any]) -> float | None:
        if self.timeout is None:
            return None
        try:
            seconds = float(self.timeout(app, args))
        except Exception:
            return None
        return seconds if seconds > 0 else None

    def detail_of(self, args: dict[str, Any], ctx: Any = None) -> str:
        """The short summary for rules and the audit log: invisible characters removed, and cut
        with a note when it is long.

        给规则和审计日志用的简短摘要：去掉了不可见字符，太长时截断并加一句说明。
        """
        if self.detail is None and (self.detail_for is None or ctx is None):
            return ""
        try:
            value = (
                self.detail_for(ctx, args)
                if self.detail_for is not None and ctx is not None
                else self.detail(args)
                if self.detail is not None
                else ""
            )
            return clipped(strip_invisible(str(value), formatting=True), DETAIL_CHARS)
        except Exception:
            return ""

    def review_of(self, args: dict[str, Any]) -> str:
        """What the owner is shown to approve this call (see `review`), or "" for the detail.

        展示给主人、让他批准这次调用的内容（见 `review`），没有就是 ""，用 detail。
        """
        if self.review is None:
            return ""
        try:
            return strip_invisible(str(self.review(args)), formatting=True)
        except Exception:
            return ""

    def views_of(self, args: dict[str, Any], ctx: Any = None) -> tuple[str, ...]:
        """The further texts a `deny` or `always_ask` rule is tried on (see `views`).

        `deny` 或 `always_ask` 规则要拿去试的其他文本（见 `views`）。
        """
        try:
            views = list(self.views(args)) if self.views is not None else []
            if self.views_for is not None and ctx is not None:
                views.extend(self.views_for(ctx, args))
            return tuple(strip_invisible(str(v), formatting=True) for v in views)
        except Exception:
            return ()


@dataclass
class ToolRegistry:
    _tools: dict[str, ToolDef] = field(default_factory=dict)

    def register(self, tool: ToolDef) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool {tool.name!r} is already registered")
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> bool:
        return self._tools.pop(name, None) is not None

    def get(self, name: str) -> ToolDef | None:
        return self._tools.get(name)

    def for_profile(self, profile: str) -> list[ToolDef]:
        return [t for t in self._tools.values() if profile in t.profiles]

    def names(self) -> list[str]:
        return list(self._tools)

    def extend(self, tools: Iterable[ToolDef]) -> None:
        for tool in tools:
            self.register(tool)
