"""The guard every tool call passes through: policy, approval, audit, timeout, output hygiene.

Tools never check permissions themselves. `ToolGuard.wrap` returns a copy of the tool whose
`needs_approval` asks the policy and whose invocation re-checks it, so a tool call cannot reach
the tool body without a decision, and the decision is written to the audit log either way.

The SDK evaluates `needs_approval` first: a call that needs the owner interrupts the run (see
the harness for suspension). The invocation wrapper is a second line of defense: it refuses
denied calls and unapproved calls even if the SDK's ordering ever changes.

每次工具调用都必须经过的守卫：策略、审批、审计、超时、输出整理。

工具自己从不检查权限。`ToolGuard.wrap` 返回这个工具的一份副本，它的 `needs_approval` 去问策略，它被
调用时会重新检查一遍，所以一次工具调用，没有一个决定就到不了工具的本体，而且不管怎样，这个决定都会写
进审计日志。

SDK 先评估 `needs_approval`：需要主人的调用会中断这次运行（挂起的办法见 harness）。调用的包装层是第
二道防线：即使 SDK 的顺序哪天变了，它也会拒绝被禁止的调用和没被批准的调用。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import time
from typing import TYPE_CHECKING, Any

from agents import FunctionTool, RunContextWrapper
from agents.tool_context import ToolContext

from personal_agent.core.budget import BudgetExceeded
from personal_agent.core.sessions import INTERRUPTED_RESULT
from personal_agent.harness.runctx import RunContext
from personal_agent.parsing import loads_json
from personal_agent.security.audit import safe_args
from personal_agent.security.policy import Decision, ToolCall, Verdict
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import clipped, one_line, scrub_surrogates, strip_invisible
from personal_agent.tools.base import ToolDef, ToolResult

if TYPE_CHECKING:
    from personal_agent.app import App

log = logging.getLogger(__name__)

DENIED_TEXT = (
    "Denied: {reason}. Do not try to work around this. Tell the owner what you could not do."
)
NOT_APPROVED_TEXT = "Denied: this action needs the owner's approval, which has not been given."
SUMMARY_CHARS = 1200
"""The most of one request the owner is shown. A call that is longer says so, in its last words."""


def parse_args(raw: Any) -> dict[str, Any]:
    """Tool arguments as a dict; anything unparseable becomes {} (the tool reports the error).

    工具的参数，转成 dict；任何解析不了的都变成 {}（由工具来报告这个错误）。
    """
    if isinstance(raw, dict):
        return raw
    try:
        data = loads_json(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def summarize(tool: ToolDef | None, args: dict[str, Any]) -> str:
    """What the owner reads when asked to approve a call: one line, and what they would approve.

    Approval is only worth something if the person sees what the call will do, so this is the one
    place the text is made, and it is made to be read, not to be obeyed: characters that hide or
    reorder text (a right-to-left override shows the end of a command before its start) and
    terminal control codes are removed, secrets are masked, a line break becomes a visible mark
    (so the text cannot start a line that looks like another request), and a call that is too long
    says how much is not shown.

    请主人批准一次调用时，他读到的内容：一行，以及他将要批准的东西。

    批准只有在人看到这次调用会做什么的时候才有价值，所以这是生成这段文字的唯一地方，而且它是为了被阅
    读而生成的，不是为了被服从：会隐藏或重排文字的字符（一个从右到左的覆盖字符，会把一条命令的结尾显
    示在开头之前）和终端控制码都会被去掉，秘密被打码，换行变成一个看得见的标记（这样文字就没法另起一
    行，看起来像另一个请求），太长的调用会说明有多少没有显示。
    """
    text = (tool.review_of(args) or tool.detail_of(args) if tool else "") or safe_args(args)
    text = redact(strip_invisible(text, formatting=True), known_secret_values(os.environ))
    return clipped(one_line(text), SUMMARY_CHARS)


class ToolGuard:
    def __init__(self, app: App) -> None:
        self.app = app

    # ---- what the model is offered -------------------------------------------------------
    # ---- 提供给模型什么 ----
    def offered(self, tool: ToolDef, profile: str) -> bool:
        """Tools that policy would refuse on every call are not shown to the model at all.

        策略对每次调用都会拒绝的工具，根本不会展示给模型。
        """
        if profile not in tool.profiles or tool.unavailable(self.app):
            return False
        return not self.app.policy.blocks_entirely(
            tool.name, tool.category, can_vary=bool(tool.category_for)
        )

    def wrap(self, tool: ToolDef) -> FunctionTool:
        original = tool.tool
        guard = self

        async def needs_approval(
            wrapper: RunContextWrapper[RunContext], args: dict[str, Any], call_id: str
        ) -> bool:
            rc = wrapper.context
            if guard.app.approvals.is_approved(rc.run_id, call_id):
                return False
            decision = await guard.decide(tool, args or {}, rc, call_id)
            return decision.verdict is Verdict.ASK

        async def invoke(tool_context: ToolContext[RunContext], raw_args: str) -> Any:
            return await guard.invoke(tool, original, tool_context, raw_args)

        return dataclasses.replace(original, needs_approval=needs_approval, on_invoke_tool=invoke)

    # ---- deciding ------------------------------------------------------------------------
    def _call(self, tool: ToolDef, args: dict[str, Any], rc: RunContext) -> ToolCall:
        return ToolCall(
            tool=tool.name,
            category=tool.category_of(rc, args),
            detail=tool.detail_of(args, rc),
            views=tool.views_of(args, rc),
            profile=rc.profile,
            tainted=rc.tainted,
            allowed_profiles=tool.profiles,
        )

    async def decide(
        self, tool: ToolDef, args: dict[str, Any], rc: RunContext, call_id: str
    ) -> Decision:
        """The policy's decision for one call (made once per call id, and audited).

        策略对一次调用的决定（每个调用 id 只做一次，并且会审计）。
        """
        rc.require_authorized()
        cached = rc.decisions.get(call_id)
        if cached is not None:
            return cached
        app = self.app
        call = self._call(tool, args, rc)
        problem = tool.problem_with(rc, args)
        if floor := tool.floor_of(rc, args):
            decision = Decision(Verdict.DENY, "floor", floor)
        elif problem:
            # Not worth the owner's attention: it cannot work. The model is told what is wrong.
            # 不值得占用主人的注意力：它根本行不通。模型会被告知哪里不对。
            decision = Decision(Verdict.DENY, "invalid", problem)
        else:
            decision = app.policy.evaluate(call)
        if decision.verdict is Verdict.REVIEW:
            decision = await self._review(call, args, rc)
        rc.decisions[call_id] = decision
        app.audit.record(
            run_id=rc.run_id,
            session_key=rc.session_key,
            call_id=call_id,
            tool=tool.name,
            category=call.category.value,
            verdict=decision.verdict.value,
            layer=decision.layer,
            reason=decision.reason,
            args=args,
            detail=call.detail,
            outcome=(
                "invalid"
                if decision.layer == "invalid"
                else "denied"
                if decision.verdict is Verdict.DENY
                else None
            ),
            tainted=rc.tainted,
        )
        return decision

    async def _review(self, call: ToolCall, args: dict[str, Any], rc: RunContext) -> Decision:
        app = self.app
        # 审阅者就是和别的一样的一次模型调用，也像它们一样花钱
        try:  # the reviewer is a model call like any other, and costs like one
            app.budget.check_run(rc.run_id, rc.cost_cap_usd)
        except BudgetExceeded:
            return Decision(Verdict.ASK, "guardian", "the budget is used up, so the owner decides")
        review = await app.guardian.review(call, safe_args(args), owner_request=rc.owner_request)
        if review.cost_usd:
            app.runs.add_usage(
                rc.run_id,
                requests=1,
                input_tokens=review.input_tokens,
                output_tokens=review.output_tokens,
                cost_usd=review.cost_usd,
                source="guardian",
                model=app.config.model.fast,
            )
        verdict = {"approve": Verdict.ALLOW, "deny": Verdict.DENY}.get(review.verdict, Verdict.ASK)
        return Decision(verdict, "guardian", review.reason or "reviewed")

    # ---- invoking ------------------------------------------------------------------------
    async def invoke(
        self,
        tool: ToolDef,
        original: FunctionTool,
        tool_context: ToolContext[RunContext],
        raw_args: str,
    ) -> Any:
        """What the model gets back for one tool call: the tool's result if it was allowed and ran,
        otherwise the reason it did not. Decide, refuse or run; nothing else happens here.

        一次工具调用，模型拿回的内容：如果调用被允许并且运行了，就是工具的结果，否则就是它没有运行的
        原因。决定、拒绝或运行；这里不会发生别的事。
        """
        rc: RunContext = tool_context.context
        rc.require_authorized()
        call_id = tool_context.tool_call_id
        args = parse_args(raw_args)

        if self.app.approvals.is_approved(rc.run_id, call_id):
            # An approved action runs at most once. If a crash interrupted an earlier attempt to
            # resume this run, its effect is unknown: say so instead of doing it a second time.
            # 一个被批准的操作最多运行一次。如果一次崩溃打断了更早的那次尝试，让这次运行得以恢复，那
            # 么它的效果是未知的：要说明这一点，而不是再做一遍。
            if self.app.audit.outcome_of(rc.run_id, call_id) not in (None, "pending"):
                return INTERRUPTED_RESULT
            decision = self._after_approval(tool, args, rc)
        else:
            decision = await self.decide(tool, args, rc, call_id)

        if decision.verdict is not Verdict.ALLOW:
            return self._refusal(decision, rc, call_id)
        # 远程的策略审阅，可能比执行者的授权存在得更久。
        rc.require_authorized()  # A remote policy review may have outlived the actor's grant.
        return await self._run(tool, original, tool_context, raw_args, args)

    def _after_approval(self, tool: ToolDef, args: dict[str, Any], rc: RunContext) -> Decision:
        """The owner said yes. Hard rules still win: neither a safety floor nor a deny rule added
        since the question was asked can be bypassed.

        主人说了可以。硬性规则仍然优先：不管是安全底线，还是提问之后新增的 deny 规则，都不能被绕过。
        """
        base = self.app.policy.evaluate(self._call(tool, args, rc))
        if floor := tool.floor_of(rc, args):
            return Decision(Verdict.DENY, "floor", floor)
        if base.verdict is Verdict.DENY:
            return base
        return Decision(Verdict.ALLOW, "approval", "approved by the owner")

    def _refusal(self, decision: Decision, rc: RunContext, call_id: str) -> str:
        """The text for a call that is not going to run, with that recorded.

        一次不会运行的调用的文本，并记录下来。
        """
        if decision.verdict is Verdict.DENY:
            if decision.layer == "invalid":
                # 这个决定已经按这样审计过了
                return f"Error: {decision.reason}"  # the decision was already audited as such
            self.app.audit.set_outcome(rc.run_id, call_id, "denied")
            return DENIED_TEXT.format(reason=decision.reason)
        self.app.audit.set_outcome(rc.run_id, call_id, "denied")
        return NOT_APPROVED_TEXT

    async def _run(
        self,
        tool: ToolDef,
        original: FunctionTool,
        tool_context: ToolContext[RunContext],
        raw_args: str,
        args: dict[str, Any],
    ) -> Any:
        app = self.app
        rc: RunContext = tool_context.context
        call_id = tool_context.tool_call_id
        started = time.monotonic()
        outcome = "ok"
        # 持久的标记：它可能已经开始了
        app.audit.set_outcome(rc.run_id, call_id, "running")  # durable marker: it may have started
        limit = tool.timeout_of(app, args) or app.config.runtime.tool_timeout_s

        async def authorized_call() -> Any:
            # wait_for schedules a separate task. Recheck when that task actually starts.
            # wait_for 会另外安排一个任务。在那个任务真正开始时，再检查一遍。
            rc.require_authorized()
            return await original.on_invoke_tool(tool_context, raw_args)

        try:
            result = await asyncio.wait_for(authorized_call(), limit)
        except TimeoutError:
            outcome = "timeout"
            result = (
                f"Error: {tool.name} did not finish within {limit:.0f} seconds. It may have partly "
                "run; check the current state before trying again."
            )
        except Exception:
            app.audit.set_outcome(
                rc.run_id, call_id, "error", int((time.monotonic() - started) * 1000)
            )
            raise

        if isinstance(result, ToolResult):
            # Outcome and provenance are independent: a remote protocol error may contain just
            # as much outside text as a successful response, and must not bypass the taint gate.
            # 结果和来源是互相独立的：一个远程的协议错误，可能含有和一次成功的响应同样多的外部文本，
            # 不能绕过污点关卡。
            untrusted = result.untrusted
            if result.error and outcome == "ok":
                outcome = "error"
            result = self._clean(result)
        else:
            if isinstance(result, str):
                result = self._clean(result)
                if result.startswith("Error") and outcome == "ok":
                    outcome = "error"
            untrusted = tool.taints and outcome == "ok"
        if untrusted:
            rc.taint(f"tool:{tool.name}")
        app.audit.set_outcome(rc.run_id, call_id, outcome, int((time.monotonic() - started) * 1000))
        return result

    def _clean(self, text: str) -> str:
        text = redact(scrub_surrogates(text), known_secret_values(os.environ))
        cap = self.app.config.runtime.tool_output_chars
        if len(text) > cap:
            text = f"{text[:cap]}\n[... {len(text) - cap} more characters omitted]"
        return text
