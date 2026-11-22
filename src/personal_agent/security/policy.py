"""Layered tool policy: decide, for one tool call, whether to allow it, ask the owner, or refuse.

Layers, first match wins:

1. `deny` rules: never, in any mode (a floor no mode can lower).
2. Profile: a tool outside the run's profile is refused (it is normally not even offered).
3. `read_only` mode: anything that is not harmless is refused.
4. `always_ask` rules: ask, even in `auto` and `autonomous` mode.
5. Taint: once a run has read content the owner did not write, actions that change the world
   ask first, unless an `allow_when_tainted` rule says otherwise. (Not applied in `autonomous`.)
6. `allow` rules: pre-approved.
7. Mode default: `supervised` asks for anything that is not harmless, `auto` hands the call to a
   reviewer model, `autonomous` allows.

Rules are glob patterns over the tool name, or `tool:detail` where "detail" is a short summary
the tool provides (a shell command, a URL host, a file path). Unknown or odd input never makes
a decision more permissive than the layers above. Rules that stop a call (`deny`, `always_ask`)
are tried on every view a tool offers of it, for a shell line each command inside it; rules that
let a call through (`allow`, `allow_when_tainted`) only on its detail, which marks a chained or
very long command so that no narrow rule fits it.

分层的工具策略：对一次工具调用，决定放行、询问主人，还是拒绝。

各层，先匹配到的生效：

1. `deny` 规则：任何模式下都绝不允许（没有哪个模式能降低的底线）。
2. Profile：不在这次运行的 profile 里的工具会被拒绝（通常连提供都不提供）。
3. `read_only` 模式：任何不是无害的，都拒绝。
4. `always_ask` 规则：即使在 `auto` 和 `autonomous` 模式下也要问。
5. 污点：一次运行一旦读过不是主人写的内容，会改变外部世界的操作就要先问，除非有一条
   `allow_when_tainted` 规则另有说法。
（在 `autonomous` 下不适用。）
6. `allow` 规则：预先批准。
7. 模式的默认值：`supervised` 对任何不是无害的都问，`auto` 把调用交给一个审阅模型，`autonomous` 放行。

规则是对工具名的 glob 模式，或者 `tool:detail`，其中“detail”是工具提供的一小段摘要（一条 shell 命令、
一个 URL 主机、一个文件路径）。未知的或古怪的输入，绝不会让决定比上面几层更宽松。会拦下调用的规则
（`deny`、`always_ask`），会对工具提供的每一种视图都试一遍，对一行 shell，则是对其中的每条命令；放行
调用的规则（`allow`、`allow_when_tainted`）只对它的 detail 试，这会把串联的、或很长的命令标记出来，
让任何窄规则都套不上它。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase

from personal_agent.config import PolicyConfig
from personal_agent.tools.base import Category

HARMLESS = frozenset({Category.READ, Category.MEMORY, Category.NOTIFY, Category.REMIND})
"""Never ask in `supervised` mode: they only look, tidy the agent's own notes, talk to the owner,
or set a one-off reminder for itself."""

ESCALATE_WHEN_TAINTED = frozenset(
    {Category.SCHEDULE, Category.WRITE, Category.EXEC, Category.NET_WRITE, Category.CONFIG}
)


class Verdict(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"
    REVIEW = "review"
    """Internal: `auto` mode wants the reviewer model's opinion before deciding."""


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    layer: str
    reason: str


@dataclass(frozen=True)
class ToolCall:
    tool: str
    category: Category
    detail: str
    profile: str
    tainted: bool
    allowed_profiles: frozenset[str]
    views: tuple[str, ...] = ()
    """Further texts `deny` and `always_ask` rules are also tried on (`ToolDef.views`)."""


def matches(rule: str, tool: str, detail: str) -> bool:
    if ":" in rule:
        tool_pattern, detail_pattern = rule.split(":", 1)
        return fnmatchcase(tool, tool_pattern) and fnmatchcase(detail, detail_pattern)
    return fnmatchcase(tool, rule)


class Policy:
    def __init__(self, cfg: PolicyConfig) -> None:
        self.cfg = cfg

    def blocks_entirely(self, tool: str, category: Category, *, can_vary: bool = False) -> bool:
        """True when every call of this tool would be refused, so it need not be offered.

        `can_vary` marks tools whose category depends on the arguments (their base category is
        the strictest one, so a read-only mode must still offer the harmless variants).

        这个工具的每次调用都会被拒绝时返回 True，这样就不必提供它。

        `can_vary` 标记那些类别取决于参数的工具（它们的基础类别是最严的那个，所以只读模式仍然必须提
        供无害的那些变体）。
        """
        for rule in self.cfg.deny:
            tool_pattern, _, detail_pattern = rule.partition(":")
            if fnmatchcase(tool, tool_pattern) and (":" not in rule or detail_pattern == "*"):
                return True
        return self.cfg.mode == "read_only" and category not in HARMLESS and not can_vary

    def _hit(self, rules: list[str], call: ToolCall, *, wide: bool = False) -> str | None:
        """The first rule that fits the call. `wide` also tries the call's further views: only
        rules that stop things use it, so that a rule which only ever lets things through
        (`allow`) is still tried on the detail alone.

        第一条适用于这次调用的规则。`wide` 还会试这次调用的其他视图：只有拦截性的规则才用它，这样一
        条只会放行的规则（`allow`），仍然只对 detail 单独试。
        """
        texts = (call.detail, *call.views) if wide else (call.detail,)
        return next((r for r in rules if any(matches(r, call.tool, t) for t in texts)), None)

    def evaluate(self, call: ToolCall) -> Decision:
        cfg = self.cfg

        if rule := self._hit(cfg.deny, call, wide=True):
            return Decision(Verdict.DENY, "deny_rule", f"blocked by your rule {rule!r}")

        if call.profile not in call.allowed_profiles:
            return Decision(
                Verdict.DENY, "profile", f"{call.tool} is not available in {call.profile} runs"
            )

        if cfg.mode == "read_only" and call.category not in HARMLESS:
            return Decision(Verdict.DENY, "read_only", "the agent is in read-only mode")

        if rule := self._hit(cfg.always_ask, call, wide=True):
            return Decision(Verdict.ASK, "always_ask", f"your rule {rule!r} always asks")

        if call.tainted and call.category in ESCALATE_WHEN_TAINTED and cfg.mode != "autonomous":
            if rule := self._hit(cfg.allow_when_tainted, call):
                return Decision(
                    Verdict.ALLOW, "allow_when_tainted", f"allowed by your rule {rule!r}"
                )
            return Decision(
                Verdict.ASK,
                "taint",
                "this run has read content you did not write, so it asks before acting",
            )

        if rule := self._hit(cfg.allow, call):
            return Decision(Verdict.ALLOW, "allow_rule", f"allowed by your rule {rule!r}")

        if call.category in HARMLESS:
            return Decision(
                Verdict.ALLOW, "mode", f"{call.category.value} actions need no approval"
            )
        if cfg.mode == "autonomous":
            return Decision(Verdict.ALLOW, "mode", "autonomous mode")
        if cfg.mode == "auto":
            return Decision(Verdict.REVIEW, "mode", "auto mode: a reviewer decides")
        return Decision(Verdict.ASK, "mode", f"{call.category.value} actions need your approval")
