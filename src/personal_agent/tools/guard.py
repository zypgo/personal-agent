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
import uuid
from typing import TYPE_CHECKING, Any

from agents import FunctionTool, RunContextWrapper
from agents.tool_context import ToolContext

from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.budget import BudgetExceeded
from personal_agent.core.sessions import INTERRUPTED_RESULT
from personal_agent.db import loads
from personal_agent.harness.runctx import RunContext
from personal_agent.parsing import loads_json
from personal_agent.security.audit import ToolRecovery, bind_call, safe_args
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


def _argument_object(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    try:
        data = loads_json(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def parse_args(raw: Any) -> dict[str, Any]:
    """Best-effort display arguments. Execution requires an actual JSON object.

    展示时解析失败可退回空字典。执行必须取得真实的 JSON 对象。
    """
    return _argument_object(raw) or {}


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

    def _authorize(self, rc: RunContext) -> None:
        if rc.app is not self.app:
            raise AccessDenied("Tool access is unavailable.")
        rc.require_authorized()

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
            guard._authorize(rc)
            if rc.tool_verify_reason or not isinstance(args, dict):
                return False
            if guard.app.approvals.is_approved(rc.run_id, call_id):
                return False
            if tool.may_write(rc, args) and guard.app.audit.before_call(
                rc, call_id, tool.name, bind_call(rc, tool, args)
            ):
                # Invocation handles reuse/verification. Do not open a second approval.
                return False
            decision = await guard.decide(tool, args, rc, call_id)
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
        self._authorize(rc)
        cached = rc.decisions.get(call_id)
        if cached is not None:
            return cached
        app = self.app
        call = self._call(tool, args, rc)
        binding = bind_call(rc, tool, args)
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
            binding=binding,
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
        self._authorize(rc)
        call_id = tool_context.tool_call_id
        if not call_id or tool_context.tool_name != tool.name:
            rc.latch_verification("binding_changed")
            return INTERRUPTED_RESULT
        if rc.tool_verify_reason:
            return INTERRUPTED_RESULT
        args = _argument_object(raw_args)
        if args is None:
            # A corrupt approval snapshot must not acquire the authority of a
            # previously approved call with empty arguments.
            with self.app.db.tx():
                self.app.audit.record(
                    run_id=rc.run_id,
                    session_key=rc.session_key,
                    call_id=call_id,
                    tool=tool.name,
                    category=tool.category.value,
                    verdict="deny",
                    layer="invalid",
                    reason="invalid arguments",
                    args={},
                    outcome="invalid",
                    tainted=rc.tainted,
                )
                self.app.audit.set_outcome(rc.run_id, call_id, "invalid")
            return "Error: tool arguments must be a JSON object."
        binding = bind_call(rc, tool, args)
        approved = self.app.approvals.is_approved(rc.run_id, call_id)
        if binding["write"] or approved:
            existing = self.app.audit.before_call(
                rc, call_id, tool.name, binding, approved=approved
            )
            if existing and existing.state != "not_started":
                return self._recovered(tool, args, rc, call_id, existing)
        if not approved:
            decision = await self.decide(tool, args, rc, call_id)
            if decision.verdict is not Verdict.ALLOW:
                return self._refusal(decision, rc, call_id)
        # 远程的策略审阅，可能比执行者的授权存在得更久。
        rc.require_authorized()  # A remote policy review may have outlived the actor's grant.
        decision = self._recheck(tool, args, rc, call_id, approved=approved)
        if decision.verdict is not Verdict.ALLOW:
            return self._refusal(decision, rc, call_id)
        try:
            return await self._run(tool, original, tool_context, raw_args, args, approved=approved)
        except (Exception, asyncio.CancelledError):
            # A failure while cleaning or persisting a successful result is just
            # as ambiguous as a transport failure. Keep the first cause.
            if binding["write"] and not rc.tool_verify_reason:
                try:
                    rc.latch_verification("effect_unknown")
                except Exception:
                    # Keep the original exception, especially cancellation or lease loss.
                    # The committed claim remains evidence if storage failed.
                    log.warning("Unable to record the tool verification stop.")
            raise

    def _recovered(
        self, tool: ToolDef, args: dict[str, Any], rc: RunContext, call_id: str, found: ToolRecovery
    ) -> str:
        rc.require_authorized()
        if found.state == "verify":
            rc.latch_verification(found.reason_code)
            return INTERRUPTED_RESULT
        if found.state == "not_started":
            return NOT_APPROVED_TEXT
        if (
            not self.offered(tool, rc.profile)
            or self._recheck(tool, args, rc, call_id, approved=True).verdict is Verdict.DENY
        ):
            return NOT_APPROVED_TEXT
        if found.tainted:
            rc.taint("recovered untrusted tool output")
        proposal = None
        if tool.name == "delegate_agents" and found.receipt_ref:
            from personal_agent.tools.agents import delegate_receipt

            proposal = delegate_receipt(rc, found.receipt_ref)
            if proposal is None:
                rc.latch_verification("receipt_lost")
                return INTERRUPTED_RESULT
        if (found.run_id, found.call_id) != (rc.run_id, call_id):
            # A new model call may point back to an earlier operation. Keep the
            # original output in its own exchange and report only a reference.
            self.app.audit.record(
                run_id=rc.run_id,
                session_key=rc.session_key,
                call_id=call_id,
                tool=tool.name,
                category=tool.category_of(rc, args).value,
                verdict="allow",
                layer="recovery",
                reason="existing receipt",
                args={},
                outcome="reused",
                tainted=rc.tainted,
                binding=bind_call(rc, tool, args),
            )
        elif found.result_id is not None:
            item = self.app.db.scalar(
                """SELECT item FROM session_events
                   WHERE id = ? AND session_key = ? AND run_id = ? AND kind = 'item'""",
                (found.result_id, rc.session_key, rc.run_id),
            )
            original = loads(item, {})
            if isinstance(original.get("output"), str) and original.get("call_id") == call_id:
                rc.require_authorized()
                return self._clean(original["output"])
        if proposal is not None:
            rc.require_authorized()
            return self._clean(proposal)
        where = ""
        if found.result_id is not None and self.app.audit.can_read_result(rc, found.result_id):
            where = f" (result_id={found.result_id})"
        return f"An earlier call has a recorded receipt{where}. Nothing was sent again. Check its status before assuming completion."

    def _recheck(
        self, tool: ToolDef, args: dict[str, Any], rc: RunContext, call_id: str, *, approved: bool
    ) -> Decision:
        """A prior review cannot bypass a changed definition, floor, policy or trust level."""
        if self.app.tools.get(tool.name) is not tool:
            return Decision(Verdict.DENY, "definition", "the tool definition changed")
        base = self.app.policy.evaluate(self._call(tool, args, rc))
        if floor := tool.floor_of(rc, args):
            return Decision(Verdict.DENY, "floor", floor)
        if base.verdict is Verdict.DENY:
            return base
        if approved:
            return Decision(Verdict.ALLOW, "approval", "approved by the owner")
        cached = rc.decisions.get(call_id)
        if base.verdict is Verdict.REVIEW and cached and cached.layer == "guardian":
            return cached
        return base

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
        *,
        approved: bool,
    ) -> Any:
        app = self.app
        rc: RunContext = tool_context.context
        call_id = tool_context.tool_call_id
        started = time.monotonic()
        outcome = "ok"
        binding = bind_call(rc, tool, args)
        claim = uuid.uuid4().hex
        committed = False

        def claimed() -> None:
            nonlocal committed
            committed = True

        with app.db.tx():
            rc.require_authorized()
            if rc.tool_verify_reason:
                return INTERRUPTED_RESULT
            existing = app.audit.before_call(
                rc, call_id, tool.name, binding, claim=claim, approved=approved
            )
            if existing is not None:
                return self._recovered(tool, args, rc, call_id, existing)
            app.db.after_commit(claimed)
        if not committed:
            # A surrounding transaction would allow the durable marker to roll back.
            raise RuntimeError("A tool cannot run inside a transaction.")
        limit = tool.timeout_of(app, args) or app.config.runtime.tool_timeout_s

        async def authorized_call() -> Any:
            # wait_for schedules a separate task. Recheck when that task actually starts.
            # wait_for 会另外安排一个任务。在那个任务真正开始时，再检查一遍。
            rc.require_authorized()
            if rc.tool_verify_reason:
                return ToolResult(INTERRUPTED_RESULT, error=True, effect_state="not_started")
            decision = self._recheck(tool, args, rc, call_id, approved=approved)
            if decision.verdict is not Verdict.ALLOW:
                return ToolResult(
                    DENIED_TEXT.format(reason=decision.reason),
                    error=True,
                    effect_state="not_started",
                )
            if reason := tool.unavailable(app):
                return ToolResult(f"Error: {reason}", error=True, effect_state="not_started")
            if tool.write_intent is not None and bind_call(rc, tool, args) != binding:
                rc.latch_verification("binding_changed")
                return ToolResult(INTERRUPTED_RESULT, error=True, effect_state="not_started")
            if problem := app.audit.start_problem(rc, call_id, tool.name, claim, approved=approved):
                if problem == "expired":
                    return ToolResult(NOT_APPROVED_TEXT, error=True, effect_state="not_started")
                rc.latch_verification(problem)
                return ToolResult(INTERRUPTED_RESULT, error=True, effect_state="not_started")
            return await original.on_invoke_tool(tool_context, raw_args)

        try:
            result = await asyncio.wait_for(authorized_call(), limit)
        except TimeoutError:
            outcome = "timeout"
            result = (
                f"Error: {tool.name} did not finish within {limit:.0f} seconds. It may have partly "
                "run; check the current state before trying again."
            )
        except (Exception, asyncio.CancelledError) as exc:
            try:
                app.audit.finish_call(
                    rc.run_id,
                    call_id,
                    "interrupted" if isinstance(exc, asyncio.CancelledError) else "error",
                    int((time.monotonic() - started) * 1000),
                    claim=claim,
                    effect_state="unknown",
                )
            except Exception:
                # Leave the durable running marker for recovery. Never replace a
                # cancellation with a storage exception or log private arguments.
                log.warning("Unable to record the interrupted tool outcome.")
            raise

        info = result if isinstance(result, ToolResult) else None
        clipped_output = False
        if info is not None:
            # Outcome and provenance are independent: a remote protocol error may contain just
            # as much outside text as a successful response, and must not bypass the taint gate.
            # 结果和来源是互相独立的：一个远程的协议错误，可能含有和一次成功的响应同样多的外部文本，
            # 不能绕过污点关卡。
            untrusted = info.untrusted
            if info.error and outcome == "ok":
                outcome = "error"
        else:
            untrusted = tool.taints
        if isinstance(result, str):
            result, clipped_output = self._clean_with_limit(result)
            if info is None and result.startswith("Error") and outcome == "ok":
                outcome = "error"
        effect = info.effect_state if info is not None else None
        if binding["write"] and outcome == "error" and effect is None:
            effect = "unknown"
        settled = app.audit.finish_call(
            rc.run_id,
            call_id,
            outcome,
            int((time.monotonic() - started) * 1000),
            claim=claim,
            output=result,
            untrusted=untrusted,
            effect_state=effect,
            receipt_ref=info.receipt_ref if info is not None else None,
            source_state=info.source_state if info is not None else "unknown",
            clipped_output=clipped_output,
            exit_code=info.exit_code if info is not None else None,
        )
        rc.require_authorized()
        if not settled:
            rc.latch_verification("receipt_lost")
            return INTERRUPTED_RESULT
        if binding["write"] and (outcome == "timeout" or effect == "unknown"):
            rc.latch_verification("effect_unknown")
        if untrusted:
            rc.taint(f"tool:{tool.name}")
        return result

    def _clean(self, text: str) -> str:
        return self._clean_with_limit(text)[0]

    def _clean_with_limit(self, text: str) -> tuple[str, bool]:
        text = redact(scrub_surrogates(text), known_secret_values(os.environ))
        cap = self.app.config.runtime.tool_output_chars
        if len(text) > cap:
            keep = max(0, cap - len(f"\n[... {len(text)} more characters omitted]"))
            return f"{text[:keep]}\n[... {len(text) - keep} more characters omitted]", True
        return text, False
