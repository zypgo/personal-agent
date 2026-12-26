"""Derive delivery and the viewer's next action from an authorized task view.

Only the stored state machine can admit work or accept a result. These fields
are rebuilt on every read, including for tasks saved before they existed.

从获准查看的任务中推导交付进度和当前用户的下一步。领取与验收仍由原状态机决定。
"""

from __future__ import annotations

from typing import Any

from personal_agent.orchestration.models import ACTIVE_ATTEMPTS, TASK_TERMINAL, OrchestrationError

# Only fixed diagnostics belong in a list. A worker's free text stays in the detail.
# 列表只展示固定诊断码，执行端的自由文本仅留在详情。
WAKE_CODES = frozenset(
    {
        "unsupported_provider",
        "manual_start",
        "native_schedule",
        "unsupported_wake_mode",
        "hook_not_verified",
        "invalid_acceptance_contract",
        "invalid_identity",
        "invalid_secret_reference",
        "missing_secret",
        "invalid_secret",
        "https_required",
        "invalid_endpoint",
        "network_policy_or_redirect",
        "delivery_unconfirmed",
        "accepted_not_completed",
        "unexpected_status",
        "dispatch_receipt_timeout",
    }
)

ReceiptStats = dict[str, tuple[str | None, int]]

# The existing thread vocabulary also works for older clients.
# 沿用旧版线索的待办类型。
ACTION_NEEDS = {
    "approve": "approve",
    "answer": "answer",
    "review_result": "accept",
    "verify_execution": "check",
    "verify_wake": "check",
}

_MEMBER_ROLES = ("general", "research", "synthesis", "verify", "review", "coding")


def swarm_plan(value: dict[str, Any], steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Bind each seat to one required step in a parallel plan, before hashing it.

    在计划校验值生成前，核对每个席位与并行计划的必需步骤一一对应。
    """
    if not isinstance(value, dict) or set(value) != {"members", "synthesis"}:
        raise OrchestrationError("Specify Swarm members and a synthesis seat or null.")
    members, synthesis = value["members"], value["synthesis"]
    if not isinstance(members, list) or not 2 <= len(members) <= 5:
        raise OrchestrationError("A Swarm requires two to five parallel members.")
    if (
        len(steps) != len(members) + int(synthesis is not None)
        or len({s["agent_id"] for s in steps}) != len(steps)
        or not all(s["required"] for s in steps)
    ):
        raise OrchestrationError("Each Swarm seat requires a distinct, required agent step.")
    seats: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        last = index == len(members)
        seat = synthesis if last else members[index]
        expected = "synthesis" if last else f"member_{index + 1}"
        if (
            not isinstance(seat, dict)
            or set(seat) != {"id", "role", "pinned"}
            or seat["id"] != expected
            or step["id"] != expected
            or type(seat["pinned"]) is not bool
            or seat["role"] not in (("synthesis",) if last else _MEMBER_ROLES)
            or step["depends_on"] != ([s["id"] for s in seats] if last else [])
        ):
            raise OrchestrationError("The Swarm seat or its dependencies do not match the plan.")
        seats.append(dict(seat))
    return {
        "members": seats[: len(members)],
        "synthesis": seats[-1] if synthesis is not None else None,
    }


def intact_swarm(plan: object, steps: list[dict[str, Any]]) -> bool:
    """Recheck the saved seat order, grants and edges even if a step row is missing."""
    if not isinstance(plan, dict) or set(plan) != {"members", "synthesis", "agents"}:
        return False
    try:
        swarm_plan({"members": plan.get("members"), "synthesis": plan.get("synthesis")}, steps)
    except OrchestrationError:
        return False
    return plan.get("agents") == [[s["agent_id"], s["agent_generation"]] for s in steps]


def _evidence(
    attempt: dict[str, Any], deadline: float, stats: ReceiptStats | None
) -> dict[str, Any] | None:
    """Point to the existing receipt without copying agent text, URLs or files."""
    if stats is not None:
        if attempt["id"] not in stats:
            return None
        outcome, count = stats[attempt["id"]]
    else:
        result = attempt["result"]
        if not isinstance(result, dict):
            return None
        outcome = result.get("outcome")
        artifacts = result.get("artifacts")
        count = len(artifacts) if isinstance(artifacts, list) else 0
    received = attempt["result_received_at"]
    return {
        "step_id": attempt["step_id"],
        "attempt_id": attempt["id"],
        "received_at": received,
        "outcome": outcome if outcome in ("succeeded", "failed", "cancelled") else None,
        "artifact_count": count,
        "late": None
        if received is None
        else received >= min(deadline, attempt["lease_expires_at"]),
    }


def _step_stage(
    task: dict[str, Any],
    step: dict[str, Any],
    receipt: dict[str, Any] | None,
    *,
    blocked: bool,
    asking: bool,
    now: float,
) -> str:
    state, attempt = step["state"], step["attempt"]
    if state == "expired":
        # Expiry invalidates eligibility and overwrites result_reported. The
        # receipt survives. An accepted prerequisite does not date the next step.
        # 过期会撤销验收资格并覆盖已回报状态，原回执仍在。前序通过不代表后续已领取。
        if attempt:
            if receipt and not receipt["late"] and receipt["outcome"] != "cancelled":
                return "acceptance_timeout"
            return "execution_timeout"
        if task["approved_at"] is None:
            return "approval_timeout"
        return "blocked" if blocked else "claim_timeout"
    if state == "uncertain" or (state in ACTIVE_ATTEMPTS and task["desired_state"] == "cancel"):
        # One branch may have lost its lease while another ran to the task
        # deadline. The task's first stop reason alone cannot describe both.
        if (
            state == "uncertain"
            and attempt
            and task["stop_reason"] in {"deadline_elapsed", "lease_expired"}
            and now >= task["deadline_at"]
            and attempt["lease_expires_at"] >= task["deadline_at"]
        ):
            return "execution_timeout"
        return "execution_risk"
    if (
        task["state"] == "expired"
        and attempt
        and attempt["state"] in {"stopped", "cancelled"}
        and attempt["finished_at"] is not None
        and attempt["finished_at"] >= task["deadline_at"]
    ):
        return "execution_timeout"
    if state == "planned":
        return "awaiting_approval"
    if state == "queued":
        return "blocked" if blocked else "unclaimed"
    if state in ACTIVE_ATTEMPTS:
        return "waiting_input" if asking else "running"
    if state == "result_reported":
        return "awaiting_acceptance"
    return str(state)


def _task_stage(task: dict[str, Any], stages: dict[str, str]) -> str:
    state = task["state"]
    if state in TASK_TERMINAL and state != "expired":
        return str(state)
    # Multiple branches may be at different stages. An outstanding execution
    # takes precedence over its siblings' receipts, then actionable decisions
    # take precedence over healthy background work.
    # 并行分支先核对未停的执行，再看待回答和待验收的步骤，最后看正常进行的工作。
    for stage in (
        "execution_risk",
        "execution_timeout",
        "acceptance_timeout",
        "approval_timeout",
        "claim_timeout",
        "awaiting_approval",
        "waiting_input",
        "awaiting_acceptance",
        "running",
        "unclaimed",
    ):
        if stage in stages:
            return stage
    if state == "expired":
        return "approval_timeout" if task["approved_at"] is None else "claim_timeout"
    return "execution_risk" if state in {"uncertain", "cancelling"} else "running"


def project_delivery(
    task: dict[str, Any], *, authorized: bool, now: float, stats: ReceiptStats | None = None
) -> None:
    """Annotate a fresh view. No I/O, new grants, wake calls or state transitions."""
    incomplete = "swarm" in task and not intact_swarm(task["swarm"], task["steps"])
    live = (
        authorized
        and not incomplete
        and task["desired_state"] == "run"
        and task["state"] not in TASK_TERMINAL
        and now < task["deadline_at"]
    )
    task["can_approve"] = live and task["state"] == "planned"
    open_attempts = set()
    if task["questions"]:
        current = {
            (s["id"], a["id"])
            for s in task["steps"]
            if (a := s["attempt"])
            and s["current_attempt"] == a["id"]
            and s["state"] in ACTIVE_ATTEMPTS
            and a["state"] in ACTIVE_ATTEMPTS
            and a["desired_state"] == "run"
            and a["lease_expires_at"] > now
        }
        for q in task["questions"]:
            asking = q["state"] == "open" and (q["step_id"], q["attempt_id"]) in current
            q["can_answer"] = live and asking
            if asking:
                open_attempts.add(q["attempt_id"])
    receipts = {
        step["id"]: _evidence(step["attempt"], task["deadline_at"], stats)
        for step in task["steps"]
        if step["attempt"]
    }
    evidence = [r for r in receipts.values() if r]
    accepted = {
        step["id"]
        for step in task["steps"]
        if step["state"] == "accepted"
        and step["attempt"]
        and step["attempt"]["state"] == "accepted"
        and step["attempt"]["result_eligible"]
        and (receipt := receipts.get(step["id"]))
        and not receipt["late"]
        and receipt["outcome"] == "succeeded"
    }
    failed = {
        step["id"]
        for step in task["steps"]
        if "swarm" in task
        and step["state"] == "result_reported"
        and (receipt := receipts.get(step["id"]))
        and receipt["outcome"] == "failed"
    }
    stages: dict[str, str] = {}
    for step in task["steps"]:
        attempt = step["attempt"]
        receipt = receipts.get(step["id"])
        # Eligibility was decided on receipt. A worker lease may end while
        # a timely result is waiting for its human reviewer.
        # 按收件时的租约判定是否及时。交回后等待人工验收期间，租约可以自然结束。
        step["can_reject"] = bool(
            live
            and step["state"] == "result_reported"
            and attempt
            and attempt["state"] == "result_reported"
            and attempt["result_eligible"]
            and receipt
            and not receipt["late"]
        )
        step["can_accept"] = bool(
            step["can_reject"] and receipt and receipt["outcome"] == "succeeded"
        )
        stage = _step_stage(
            task,
            step,
            receipt,
            blocked=bool(failed) or any(dep not in accepted for dep in step["depends_on"]),
            asking=step["current_attempt"] in open_attempts,
            now=now,
        )
        step["delivery_stage"] = stage
        stages.setdefault(stage, step["id"])

    task["can_accept"] = any(s["can_accept"] for s in task["steps"])
    stage = _task_stage(task, stages)
    target = stages.get(stage)
    check = next(
        (s for s in task["steps"] if s["can_confirm_stopped"] and s["id"] == target),
        None,
    ) or next((s for s in task["steps"] if s["can_confirm_stopped"]), None)
    wake = next(
        (
            w
            for w in task["wakes"]
            if w["can_confirm_stopped"]
            and (bool(failed) or w["state"] == "uncertain" or task["desired_state"] == "cancel")
        ),
        None,
    )
    review = next((s for s in task["steps"] if s["id"] in failed and s["can_reject"]), None)
    if review is None:
        review = next((s for s in task["steps"] if s["can_reject"]), None)
    if check:
        action, target = "verify_execution", check["id"]
    elif task["can_approve"]:
        action, target = "approve", None
    elif live and "waiting_input" in stages:
        action, target = "answer", stages["waiting_input"]
    elif review:
        action, target = "review_result", review["id"]
    elif wake:
        action, target = "verify_wake", wake["step_id"]
    elif not incomplete and stage in {"awaiting_approval", "unclaimed", "running", "waiting_input"}:
        action = "wait"
    elif evidence:
        action = "view_evidence"
        if not any(item["step_id"] == target for item in evidence):
            target = evidence[-1]["step_id"]
    else:
        action = "view_timeline"
    task["delivery"] = {
        "stage": stage,
        "needs_you": action in ACTION_NEEDS,
        "next_action": action,
        "step_id": target,
        "evidence": evidence,
    }
    if "swarm" in task:
        task["swarm"] = _swarm_view(
            task, now=now, incomplete=incomplete, failed=bool(failed), accepted_ids=accepted
        )


_WAITS = {
    "awaiting_approval": "approval",
    "unclaimed": "claim",
    "running": "execution",
    "waiting_input": "answer",
    "awaiting_acceptance": "acceptance",
    "blocked": "dependencies",
    "execution_risk": "verification",
}


def _swarm_view(
    task: dict[str, Any], *, now: float, incomplete: bool, failed: bool, accepted_ids: set[str]
) -> dict[str, Any]:
    """Use only this task's authorized views. Seat order is independent of receipt order.

    只引用本任务已授权的视图。各席顺序不受回报先后影响。
    """
    plan = task["swarm"]
    busy = task.pop("_synthesis_busy", False)
    steps = {s["id"]: s for s in task["steps"]}
    evidence = {r["step_id"]: r for r in task["delivery"]["evidence"]}
    questions: dict[str, list[str]] = {}
    for q in task["questions"]:
        if q["can_answer"]:
            questions.setdefault(q["step_id"], []).append(q["id"])
    checks = {
        w["step_id"]
        for w in task["wakes"]
        if w["can_confirm_stopped"]
        and (failed or w["state"] == "uncertain" or task["desired_state"] == "cancel")
    }

    def seat(spec: dict[str, Any]) -> dict[str, Any]:
        sid = spec["id"]
        step = steps[sid]
        stage = step["delivery_stage"]
        waiting = _WAITS.get(stage)
        if sid == "synthesis" and busy and stage == "unclaimed":
            waiting = "availability"
        if failed and sid != "synthesis" and stage == "blocked":
            waiting = "acceptance"
        if step["can_confirm_stopped"]:
            action, waiting = "verify_execution", "verification"
        elif sid in checks:
            action, waiting = "verify_wake", "verification"
        elif task["can_approve"]:
            action = "approve"
        elif sid in questions:
            action = "answer"
        elif step["can_reject"]:
            action = "review_result"
        elif sid in evidence:
            action = "view_evidence"
        elif waiting:
            action = "wait"
        else:
            action = "view_timeline"
        return {
            "id": sid,
            "role": spec["role"],
            "pinned": spec["pinned"],
            "agent_id": step["agent_id"],
            "agent_name": step["agent_name"],
            "stage": stage,
            "waiting_for": waiting,
            "next_action": action,
            "question_ids": questions.get(sid, []),
        }

    if incomplete:
        # Do not invent identities for missing seats or copy unchecked event fields.
        # 缺失席位不猜测身份，也不透传未校验的事件字段。
        return {
            "phase": "blocked",
            "members": [],
            "synthesis": None,
            "running_step_ids": [],
            "received_step_ids": [],
            "accepted_step_ids": [],
            "blocking_step_ids": [],
            "synthesis_unlocked": False,
            "synthesis_ready": False,
            "blocked_reason": "incomplete_plan",
        }
    members = [seat(spec) for spec in plan["members"]]
    synthesis = seat(plan["synthesis"]) if plan["synthesis"] else None
    running = []
    received = []
    accepted = []
    blocking = []
    for member in members:
        sid = member["id"]
        attempt = steps[sid]["attempt"]
        if member["stage"] == "running" and attempt and attempt["lease_expires_at"] > now:
            running.append(sid)
        receipt = evidence.get(sid)
        if receipt and receipt["outcome"] == "succeeded" and not receipt["late"]:
            received.append(sid)
        if sid in accepted_ids:
            accepted.append(sid)
        else:
            blocking.append(sid)
    unlocked = synthesis is not None and not blocking
    ready = bool(
        unlocked
        and synthesis
        and not busy
        and synthesis["stage"] == "unclaimed"
        and task["approved_at"] is not None
        and task["desired_state"] == "run"
        and task["state"] not in TASK_TERMINAL
        and task["deadline_at"] > now
    )
    state = task["state"]
    reason: str | None = None
    if state in TASK_TERMINAL:
        phase = state
        reason = {
            "expired": "expired",
            "revoked": "revoked",
            "failed": "member_failed",
            "cancelled": "cancel_requested",
        }.get(state)
    elif state == "planned":
        phase, reason = "awaiting_approval", "approval_required"
    elif state == "uncertain":
        phase, reason = "blocked", "execution_risk"
    elif task["desired_state"] == "cancel":
        phase = "blocked"
        reason = (
            "member_failed" if task["stop_reason"] == "required_step_failed" else "cancel_requested"
        )
    elif failed:
        phase, reason = "blocked", "member_failed"
    elif unlocked:
        phase = "synthesis"
        if synthesis and synthesis["waiting_for"] == "availability":
            reason = "agent_busy"
    else:
        phase = "parallel"
        reason = "waiting_results" if len(received) < len(members) else "waiting_acceptance"
    return {
        "phase": phase,
        "members": members,
        "synthesis": synthesis,
        "running_step_ids": running,
        "received_step_ids": received,
        "accepted_step_ids": accepted,
        "blocking_step_ids": blocking,
        "synthesis_unlocked": unlocked,
        "synthesis_ready": ready,
        "blocked_reason": reason,
    }
