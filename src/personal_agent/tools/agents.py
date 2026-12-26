"""Lets the model propose work for remote agents and look at its progress.

The model never gets the powers of a remote worker.

让模型为远程 agent 提出工作，并查看它的进度。

模型永远拿不到远程工作者的权力。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from itertools import chain
from typing import Any, Literal
from urllib.parse import urlencode

from agents import RunContextWrapper, function_tool
from typing_extensions import TypedDict

from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.budget import BudgetExceeded
from personal_agent.db import loads
from personal_agent.harness.runctx import RunContext
from personal_agent.orchestration.models import OrchestrationConflict, OrchestrationError, digest
from personal_agent.orchestration.store import OrchestrationStore
from personal_agent.security.redact import known_secret_values
from personal_agent.tools.agent_routing import (
    CostLimit,
    RoutingPolicy,
    RoutingSeat,
    TaskKind,
    agent_label,
    bind_preview,
    route,
)
from personal_agent.tools.agent_status import StatusView, read_status
from personal_agent.tools.base import FULL, SCHEDULED, Category, ToolDef, ToolRegistry, ToolResult

PROFILES = frozenset({FULL, SCHEDULED})
_CHOICE_FIELDS = (
    "id",
    "name",
    "kind",
    "specialties",
    "cost",
    "contact",
    "wake_mode",
    "blocked",
    "availability",
    "shared_environment",
)


class AgentStep(TypedDict):
    """One agent doing one job: who, what to do, and what has to be done before it."""

    id: str
    agent_id: str
    prompt: str
    depends_on: list[str]
    acceptance: str


def _store(rc: RunContext) -> OrchestrationStore:
    if rc.profile not in PROFILES:
        raise AccessDenied("Agent collaboration is unavailable in this run profile.")
    rc.require_authorized()
    if rc.app.orchestration is None:
        raise OrchestrationError("Agent collaboration is not enabled.")
    return rc.app.orchestration


def _failure(exc: OrchestrationError | AccessDenied) -> ToolResult:
    return ToolResult(f"Error: {exc}", error=True)


def _selection(
    rc: RunContext,
    store: OrchestrationStore,
    policy: RoutingPolicy,
    visibility: str,
    steps: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rc.require_authorized()
    try:
        rc.app.budget.check_run(rc.run_id, rc.cost_cap_usd)
    except BudgetExceeded as exc:
        raise OrchestrationError("The run or daily budget is exhausted.") from exc
    agents = store.routing_agents(rc.principal_id)
    catalog, selection = route(
        agents,
        actor=rc.principal_id,
        visibility=visibility,
        now=rc.app.clock.now(),
        policy=policy,
        steps=steps,
    )
    if policy.seats:
        if steps is None:
            # The seat picker needs the declared fit, never the worker's raw report.
            secrets = known_secret_values()
            catalog = [{key: agent[key] for key in _CHOICE_FIELDS} for agent in catalog]
            for agent in catalog:
                agent["name"] = agent_label(agent["name"], agent["id"], secrets)
        bind_preview(
            selection,
            agents,
            actor=rc.principal_id,
            space_id=rc.app.space_id,
            authority=rc.app.actor_snapshot(rc.principal_id),
            conditions=policy.conditions(visibility),
        )
    return catalog, selection


def _routing_output(message: dict[str, Any], cap: int) -> str:
    """Preserve whole JSON records, the routing decision and any existing approval receipt."""
    # Stop encoding the full catalog at the budget, even with thousands of connections.
    # 候选再多也只编码到输出上限。先保住回执与完整选择，再按剩余空间放候选。
    parts = []
    size = 0
    for part in json.JSONEncoder(ensure_ascii=False).iterencode(message):
        size += len(part)
        if size > cap:
            break
        parts.append(part)
    else:
        return "".join(parts)

    def encode(data: Any) -> str:
        return json.dumps(data, ensure_ascii=False, separators=(",", ":"))

    routing = message.get("routing", {})
    agents = message.get("agents", [])
    base = {k: v for k, v in message.items() if k not in {"routing", "notice", "agents"}}
    base["compact"] = True
    if "agents" in message:
        base.update(agents=[], agent_count=len(agents))
    keys = ("task_kind", "preview_id", "reasons", "requires_human_approval")
    essentials = {k: routing[k] for k in keys if k in routing}
    steps = routing.get("steps", [])
    core = ("id", "agent_id", "depends_on")
    base["routing"] = routing
    for extras in (("role", "pinned", "agent_name", "warnings"), ("role", "pinned"), ()):
        if len(encode(base)) <= cap:
            break
        reduced = {
            **essentials,
            "steps": [{k: step[k] for k in (*core, *extras) if k in step} for step in steps],
        }
        if extras and routing.get("blocked_steps"):
            reduced["blocked_steps"] = routing["blocked_steps"]
        base["routing"] = reduced
    if len(encode(base)) > cap:
        # A long custom plan has already been saved. The task ID still opens every step.
        base["routing"] = essentials
    left = cap - len(encode(base))
    selected = {step["agent_id"] for step in steps}
    for agent in chain(
        (a for a in agents if a["id"] in selected),
        (a for a in agents if a["id"] not in selected),
    ):
        row = {k: agent[k] for k in _CHOICE_FIELDS}
        left -= len(encode(row)) + int(bool(base["agents"]))
        if left < 0:
            break
        base["agents"].append(row)
    return encode(base)


def _receipt(rc: RunContext, task: dict[str, Any], routing: dict[str, Any] | None = None) -> str:
    planned = task["state"] == "planned"
    return _routing_output(
        {
            "task_id": task["id"],
            "state": task["state"],
            "visibility": task["visibility"],
            "review_path": "/?" + urlencode({"space": rc.app.space_id}) + "#assistant-inbox",
            "approval_required": planned,
            **({"routing": routing} if routing is not None else {}),
            "notice": (
                "Saved. It waits for the owner's OK on the card in the chat; nothing has started. "
                "Tell them in a sentence or two who would do what, any fallback or manual start, "
                "and that the card is waiting. Don't poll: they hear when an agent asks something, "
                "hands in a result or fails."
                if planned
                else "Existing task. The routing snapshot is from the original proposal. "
                "Report its current state. Don't poll or submit a duplicate."
            ),
        },
        rc.app.config.runtime.tool_output_chars,
    )


@function_tool(
    name_override="list_agents",
    description_override=(
        "Preview without waking anyone. For single use one seat with id=single and an exact "
        "agent_id. For swarm use 2-5 parallel member_1, member_2, ... and a final synthesis "
        "seat (default 2+1). Only omit synthesis if the owner will combine the results. "
        "Set each role and agent_id (exact or auto). Keep named choices, clarify ambiguous names. "
        "Use routing.steps for ids and dependencies. "
        "For research → synthesis → verification or review, choose the corresponding task_kind. "
        "independent_review uses separate draft and review agents. Specialties and per-step "
        "cost tiers (cost:included/low/standard/high) come from owner declarations only. "
        "max_cost excludes unknown costs unless any. require_recent needs contact within 120s, "
        "never a promise of pickup. Manual agents need the owner to start them. "
        "Keep the same constraints and preview_id for delegate_agents. Explain blocked options. "
        "compact=true can omit candidates. Resolve named agents by exact authorized ID."
    ),
)
async def list_agents_tool(
    ctx: RunContextWrapper[RunContext],
    task_kind: TaskKind = "general",
    max_cost: CostLimit = "any",
    require_recent: bool = False,
    required_capabilities: list[str] | None = None,
    visibility: Literal["private", "space"] = "private",
    seats: list[RoutingSeat] | None = None,
) -> str:
    rc = ctx.context
    try:
        store = _store(rc)
        policy = RoutingPolicy.from_args(
            task_kind, max_cost, require_recent, required_capabilities, seats
        )
        agents, routing = _selection(rc, store, policy, visibility)
    except (OrchestrationError, AccessDenied) as exc:
        return _failure(exc)
    return ToolResult(
        _routing_output(
            {"routing": routing, "agents": agents}, rc.app.config.runtime.tool_output_chars
        ),
        untrusted=True,
    )


def _proposal_key(actor: str, request_id: str) -> str:
    return "agent_delegate:" + hashlib.sha256(f"{actor}:{request_id}".encode()).hexdigest()


def _proposal_ref(request: str, saved: dict[str, Any], plan_hash: str) -> str:
    # The marker contains the original payload hash, task id and chosen routing.
    return f"proposal:{request.removeprefix('tool:')}:{digest([saved, plan_hash])}"


def delegate_receipt(rc: RunContext, ref: str) -> str | None:
    """Re-read an existing proposal without running task reconciliation, adoption or dispatch."""
    if not re.fullmatch(r"proposal:[a-f0-9]{64}:[a-f0-9]{64}", ref):
        return None
    request = "tool:" + ref.split(":")[1]
    try:
        store = _store(rc)
        with rc.app.db.tx():
            saved = loads(rc.app.db.kv_get(_proposal_key(rc.principal_id, request)))
            if not isinstance(saved, dict):
                return None
            task = rc.app.db.one(
                """SELECT id, state, revision, title, visibility, deadline_at, plan, plan_hash
                   FROM orchestration_tasks WHERE id=? AND actor_id=? AND request_id=?""",
                (saved["task_id"], rc.principal_id, request),
            )
            if not task or _proposal_ref(request, saved, task["plan_hash"]) != ref:
                return None
            if not store.authorized(task["id"]):
                return None
            # The approval covers the original plan, including every named
            # recipient, dependency and generation. Recheck the live steps too.
            plan = loads(task["plan"])
            if not isinstance(plan, dict) or digest(plan) != task["plan_hash"]:
                return None
            if any(
                task[k] != plan.get(k) for k in ("revision", "title", "visibility", "deadline_at")
            ):
                return None
            if task["state"] == "planned" and task["deadline_at"] <= rc.app.clock.now():
                return None
            steps = rc.app.db.query(
                """SELECT id, agent_id, agent_generation, prompt, acceptance, depends_on, required
                   FROM orchestration_steps WHERE task_id=? ORDER BY position""",
                (task["id"],),
            )
            current = [
                {
                    **step,
                    "depends_on": loads(step["depends_on"]),
                    "required": bool(step["required"]),
                }
                for step in steps
            ]
            if current != plan["steps"]:
                return None
            rc.require_authorized()
            return _receipt(rc, dict(task), saved.get("routing"))
    except (OrchestrationError, KeyError, ValueError, TypeError):
        return None


@function_tool(
    name_override="delegate_agents",
    description_override=(
        "Propose a plan for human approval. Keep the owner's choices, seats and preview_id "
        "from list_agents. Never replace a named recipient. In swarm give parallel members "
        "different assignments (e.g. check sources and challenge assumptions). Only synthesis "
        "depends on all members, and gets their results after each was accepted. "
        "Use exact agent ids or auto for a single step or a named workflow. Use research → "
        "synthesis → verify (or review) or draft → review with those exact step ids and each "
        "step depending only on the previous one. Use general for custom plans with explicit ids.\n"
        "Each step is one agent doing one job. prompt: the job in a few sentences, the way you'd "
        "say it to a capable colleague who didn't see this conversation: the goal and the "
        "background it can't know, in the owner's language. Say what you want, not how to go "
        "about it, and leave out cautions or formats the owner didn't ask for. acceptance: the result you expect, one short sentence, or empty if the job "
        "speaks for itself. A plain text reply is a fine result: ask for a file only when the job "
        "is to make one. depends_on: steps that must be done and accepted first, whose results "
        "are passed on; steps without it run side by side.\n"
        "Send the same task_key if you retry the same plan. Once it is handed over, carry on with "
        "the owner: don't wait or poll, you are told when something happens. visibility: private "
        "(default) or space (project members see it too). timeout_s: 60 to 604800."
    ),
)
async def delegate_agents_tool(
    ctx: RunContextWrapper[RunContext],
    task_key: str,
    title: str,
    steps: list[AgentStep],
    timeout_s: float = 86400,
    visibility: Literal["private", "space"] = "private",
    task_kind: TaskKind = "general",
    max_cost: CostLimit = "any",
    require_recent: bool = False,
    required_capabilities: list[str] | None = None,
    seats: list[RoutingSeat] | None = None,
    preview_id: str | None = None,
) -> str:
    rc = ctx.context
    try:
        store = _store(rc)
        if not task_key.strip() or len(task_key) > 128:
            raise OrchestrationError("Give a stable task_key of 1 to 128 characters.")
        if not math.isfinite(timeout_s) or not 60 <= timeout_s <= 604800:
            raise OrchestrationError("timeout_s must be between 60 and 604800 seconds.")
        if not 1 <= len(steps) <= 16:
            raise OrchestrationError("A plan needs 1 to 16 steps.")
        if len(title) > 200 or any(
            len(step["prompt"]) > 16000 or len(step.get("acceptance") or "") > 4000
            for step in steps
        ):
            raise OrchestrationError(
                "Keep the title under 200 characters, each prompt under 16000 and each expected "
                "result (acceptance) under 4000."
            )
        policy = RoutingPolicy.from_args(
            task_kind, max_cost, require_recent, required_capabilities, seats
        )
        if preview_id is not None and (not policy.seats or len(preview_id) != 64):
            raise OrchestrationError("Use the preview_id and seats from list_agents.")
        planned_steps: list[dict[str, Any]] = [
            {**step, "acceptance": (step.get("acceptance") or "").strip(), "required": True}
            for step in steps
        ]
        # JSON encoding keeps work/key boundaries unambiguous. The actor and space are checked
        # separately by the store and by this space's database, not supplied by the model.
        # 用 JSON 编码，让工作和键的边界不会含混。执行者和空间，由存储和这个空间的数据库分别检查，不
        # 由模型提供。
        request_id = "tool:" + digest([rc.work_id, task_key])
        payload_hash = digest(
            {
                "title": title,
                "steps": planned_steps,
                "timeout_s": timeout_s,
                "visibility": visibility,
                # Preserve hashes for retries of proposals saved before routing existed.
                **({"routing": policy.fields()} if policy != RoutingPolicy() else {}),
                **({"preview_id": preview_id} if preview_id is not None else {}),
            }
        )
        marker = _proposal_key(rc.principal_id, request_id)
        with rc.app.db.tx():
            rc.require_authorized()
            # Persist the relative deadline with the first accepted proposal. Recomputing
            # now+timeout on a lost-response retry would conflict with the immutable plan.
            # 随第一个被接受的提议，持久保存相对的期限。丢了响应而重试时，重新计算 now+timeout，会和
            # 不可变的计划冲突。
            previous = rc.app.db.kv_get(marker)
            if previous is not None:
                saved = json.loads(previous)
                if saved["payload_hash"] != payload_hash:
                    raise OrchestrationConflict(
                        "This task_key already identifies a different plan. Use the original inputs or a new task_key."
                    )
                task = store.get_task(saved["task_id"], rc.principal_id)
                routing = saved.get("routing")
            else:
                # Re-evaluate after any policy interruption, in the same transaction as
                # saving the concrete recipients. A preview is never an admission ticket.
                if preview_id is None:
                    policy = policy.pin_steps(planned_steps)
                _, routing = _selection(rc, store, policy, visibility, planned_steps)
                if preview_id is not None and preview_id != routing["preview_id"]:
                    raise OrchestrationConflict("Routing changed. Check list_agents again.")
                for step, decision in zip(planned_steps, routing["steps"], strict=True):
                    if step["agent_id"] not in ("auto", decision["agent_id"]):
                        raise OrchestrationConflict("A step conflicts with its selected recipient.")
                    step["agent_id"] = decision["agent_id"]
                task = store.create_task(
                    rc.principal_id,
                    request_id=request_id,
                    title=title,
                    steps=planned_steps,
                    deadline_at=rc.app.clock.now() + timeout_s,
                    visibility=visibility,
                    swarm=policy.swarm(),
                )
                saved = {"payload_hash": payload_hash, "task_id": task["id"], "routing": routing}
                rc.app.db.kv_set(marker, json.dumps(saved), now=rc.app.clock.now())
    except (OrchestrationError, AccessDenied) as exc:
        return _failure(exc)
    if rc.app.threads is not None:
        # Remember where it was handed out from, so what comes of it is said there.
        # 记住它是从哪里发出去的，这样由它产生的结果，就在那里说。
        rc.app.threads.adopt(
            task["id"],
            channel=rc.origin.channel,
            recipient=rc.origin.recipient,
            session_key=rc.session_key,
        )
    if previous is None:
        rc.app.live.publish({"type": "agents_changed"})
    receipt = _receipt(rc, task, routing)
    # Seat receipts include owner-supplied connection names.
    return ToolResult(
        receipt,
        untrusted=bool(policy.seats),
        effect_state="acknowledged",
        receipt_ref=_proposal_ref(request_id, saved, task["plan_hash"]),
        source_state="partial" if json.loads(receipt).get("compact") else "complete",
    )


@function_tool(
    name_override="agent_task_status",
    description_override=(
        "Check once, never poll. Prefer view=summary for stage, next action, dependencies, wake "
        "mode and evidence references without long text. For swarm check members, blocking_step_ids, "
        "synthesis and synthesis_ready. Without task_id, the latest twenty. "
        "For long summaries pass next_offset as offset (tasks, or steps within one task). "
        "For compact references request a task by id. With task_id, default gives full "
        "details, optionally for one step_id. Large swarm details return compact=true and a "
        "summary. Continue with view=summary and next_offset. For a single "
        "step's reported result use view=evidence (text, chars 1-6000) or artifacts (file links). "
        "Pass task_id, step_id and the attempt_id from delivery.evidence. Continue with next_offset "
        "in redacted characters or file count. A report still needs human acceptance."
    ),
)
async def agent_task_status_tool(
    ctx: RunContextWrapper[RunContext],
    task_id: str | None = None,
    view: StatusView = "default",
    step_id: str | None = None,
    attempt_id: str | None = None,
    offset: int = 0,
    chars: int = 4000,
) -> str:
    rc = ctx.context
    try:
        result = read_status(
            _store(rc),
            rc,
            task_id=task_id,
            view=view,
            step_id=step_id,
            attempt_id=attempt_id,
            offset=offset,
            chars=chars,
        )
    except (OrchestrationError, AccessDenied) as exc:
        return _failure(exc)
    return ToolResult(result, untrusted=True)


@function_tool(
    name_override="cancel_agent_task",
    description_override=(
        "Ask for a task to be cancelled. A step that is already running counts as cancelled only "
        "once its agent confirms it stopped, and whatever it already did outside can't be undone."
    ),
)
async def cancel_agent_task_tool(ctx: RunContextWrapper[RunContext], task_id: str) -> str:
    rc = ctx.context
    try:
        task = _store(rc).cancel_task(task_id, rc.principal_id)
    except (OrchestrationError, AccessDenied) as exc:
        return _failure(exc)
    rc.app.live.publish({"type": "agents_changed"})
    return json.dumps(
        {
            "task_id": task["id"],
            "state": task["state"],
            "notice": "Cancel requested. A running agent hasn't necessarily stopped yet.",
        }
    )


@function_tool(
    name_override="answer_agent_question",
    description_override=(
        "Pass the owner's answer to a question an agent is waiting on. Use only what the owner "
        "said in this conversation: don't make an answer up or take one from the agent's own "
        "text. If several questions are open, give the question_id from the open-threads list. "
        "The agent gets your text as written and reads it the next time it checks, so don't say "
        "it has seen it."
    ),
)
async def answer_agent_question_tool(
    ctx: RunContextWrapper[RunContext], task_id: str, answer: str, question_id: str = ""
) -> str:
    rc = ctx.context
    try:
        store = _store(rc)
        task = store.get_task(task_id, rc.principal_id)
        waiting = [q for q in task.get("questions", []) if q.get("state") == "open"]
        if question_id:
            waiting = [q for q in waiting if q.get("id") == question_id]
        if not waiting:
            raise OrchestrationError("That task has no open question to answer.")
        if len(waiting) > 1:
            ids = ", ".join(str(q["id"]) for q in waiting)
            raise OrchestrationError(f"Several questions are open. Say which one: {ids}")
        updated = store.answer_question(
            task_id, str(waiting[0]["id"]), rc.principal_id, answer=answer.strip()
        )
    except (OrchestrationError, AccessDenied) as exc:
        return _failure(exc)
    rc.app.live.publish({"type": "agents_changed"})
    return json.dumps(
        {
            "task_id": updated["id"],
            "state": updated["state"],
            "notice": "Saved for the agent. It picks it up the next time it checks.",
        },
        ensure_ascii=False,
    )


def _owner_just_answered(rc: RunContext, _arguments: dict[str, Any]) -> Category:
    # The owner's own words, typed in the conversation a moment ago, are no riskier than a memory
    # note. After the run has read anything the owner did not write, the usual approval applies.
    # 主人自己的话，刚才在对话里打出来的，风险不比一条记忆笔记更大。运行读过任何不是主人写的内容之后，
    # 才适用通常的审批。
    live = rc.profile == FULL and rc.origin.interactive and not rc.tainted
    return Category.MEMORY if live else Category.WRITE


def _delegate_category(_rc: RunContext, arguments: dict[str, Any]) -> Category:
    # A private proposal is a reversible local save. Sharing it publishes its prompt to members
    # immediately, before execution approval, so the existing write policy applies to that case.
    # 私有提议是一次可逆的本地保存。共享它，会在执行审批之前就把它的提示词立刻发布给成员，所以这种情
    # 况适用现有的写入策略。
    return Category.WRITE if arguments.get("visibility") == "space" else Category.MEMORY


def _review_delegate(arguments: dict[str, Any]) -> str:
    keys = (
        "title",
        "visibility",
        "task_kind",
        "max_cost",
        "require_recent",
        "required_capabilities",
        "seats",
        "preview_id",
        "steps",
        "timeout_s",
    )
    return json.dumps({key: arguments.get(key) for key in keys}, ensure_ascii=False)


def _review_answer(arguments: dict[str, Any]) -> str:
    return json.dumps(
        {key: arguments.get(key) for key in ("task_id", "question_id", "answer")},
        ensure_ascii=False,
    )


def _available(app: Any) -> str | None:
    return None if app.orchestration is not None else "agent collaboration is not enabled"


def register_agents(registry: ToolRegistry) -> None:
    registry.register(
        ToolDef(
            name="list_agents",
            tool=list_agents_tool,
            category=Category.READ,
            profiles=PROFILES,
            taints=True,
            available=_available,
        )
    )
    registry.register(
        ToolDef(
            name="delegate_agents",
            tool=delegate_agents_tool,
            category=Category.WRITE,
            category_for=_delegate_category,
            detail=lambda arguments: str(arguments.get("title", "")),
            review=_review_delegate,
            profiles=PROFILES,
            available=_available,
        )
    )
    registry.register(
        ToolDef(
            name="agent_task_status",
            tool=agent_task_status_tool,
            category=Category.READ,
            profiles=PROFILES,
            taints=True,
            available=_available,
        )
    )
    registry.register(
        ToolDef(
            name="cancel_agent_task",
            tool=cancel_agent_task_tool,
            category=Category.MEMORY,
            profiles=PROFILES,
            available=_available,
        )
    )
    registry.register(
        ToolDef(
            name="answer_agent_question",
            tool=answer_agent_question_tool,
            category=Category.WRITE,
            category_for=_owner_just_answered,
            detail=lambda arguments: str(arguments.get("task_id", "")),
            review=_review_answer,
            profiles=frozenset({FULL}),
            available=_available,
        )
    )
