"""Derive delivery and the viewer's next action from an authorized task view.

Only the stored state machine can admit work or accept a result. These fields
are rebuilt on every read, including for tasks saved before they existed.

从获准查看的任务中推导交付进度和当前用户的下一步。领取与验收仍由原状态机决定。
"""

from __future__ import annotations

from typing import Any

from personal_agent.orchestration.models import ACTIVE_ATTEMPTS, TASK_TERMINAL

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
    live = (
        authorized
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
    accepted = {s["id"] for s in task["steps"] if s["state"] == "accepted"}
    evidence = []
    stages: dict[str, str] = {}
    for step in task["steps"]:
        attempt = step["attempt"]
        receipt = _evidence(attempt, task["deadline_at"], stats) if attempt else None
        if receipt:
            evidence.append(receipt)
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
            blocked=any(dep not in accepted for dep in step["depends_on"]),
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
            and (w["state"] == "uncertain" or task["desired_state"] == "cancel")
        ),
        None,
    )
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
    elif stage in {"awaiting_approval", "unclaimed", "running", "waiting_input"}:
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
