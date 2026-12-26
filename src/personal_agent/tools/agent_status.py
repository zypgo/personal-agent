"""Allowlisted task views and bounded access to one reported result at a time.

授权由现有任务查询执行。摘要只保留证据引用，按需读取某一步的结果，不复制到记忆。
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal
from urllib.parse import quote, urlencode

from personal_agent.harness.runctx import RunContext
from personal_agent.orchestration.delivery import WAKE_CODES
from personal_agent.orchestration.models import (
    OrchestrationConflict,
    OrchestrationError,
    identifier,
)
from personal_agent.orchestration.store import OrchestrationStore
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import strip_invisible
from personal_agent.tools.agent_routing import agent_label

StatusView = Literal["default", "summary", "evidence", "artifacts"]
MAX_PAGE_CHARS = 6000


def _json(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _only(row: dict[str, Any], *fields: str) -> dict[str, Any]:
    return {key: row[key] for key in fields if key in row}


def _artifacts(result: dict[str, Any]) -> list[Any]:
    items = result.get("artifacts")
    return items if isinstance(items, list) else []


def _files(result: dict[str, Any], space_id: str) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for artifact in _artifacts(result):
        # Preserve positions even for malformed legacy records, without relaying a path or URL.
        # 旧数据缺字段时仍保留分页位置。只为与网页 artifactPath 相同的安全标识生成下载路径。
        if not isinstance(artifact, dict):
            files.append({})
            continue
        file = {
            key: artifact[key]
            for key in ("name", "mime", "sha256")
            if isinstance(artifact.get(key), str)
        }
        if type(artifact.get("size")) is int and artifact["size"] >= 0:
            file["size"] = artifact["size"]
        ref = artifact.get("id")
        if ref in (None, "", False):
            ref = artifact.get("artifact_id")
        if (
            isinstance(ref, str)
            and ref not in (".", "..")
            and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", ref)
        ):
            file["id"] = ref
            file["download_path"] = f"/api/v4/artifacts/{quote(ref, safe='')}?" + urlencode(
                {"space": space_id}
            )
        files.append(file)
    return files


def _step_view(step: dict[str, Any], space_id: str, *, summary: bool) -> dict[str, Any]:
    view = _only(
        step,
        "id",
        "agent_id",
        "agent_name",
        "agent_kind",
        "agent_owner_id",
        "shared_environment",
        "state",
        "depends_on",
        "required",
        "delivery_stage",
    )
    view["wake_mode"] = step.get("agent_wake_mode")
    if summary:
        return view
    view.update(_only(step, "prompt", "acceptance", "rejection_reason"))
    attempt = step.get("attempt")
    if attempt:
        view["attempt"] = _only(attempt, "id", "state", "last_seen_at", "finished_at")
        result = attempt.get("result")
        if result:
            view["result"] = {
                **_only(result, "text", "outcome"),
                "artifacts": _files(result, space_id),
            }
    return view


def _swarm_view(swarm: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    """Project only coordination state. Never forward an unreviewed body or worker metadata."""

    def seat(value: dict[str, Any]) -> dict[str, Any]:
        selected = _only(
            value,
            "id",
            "role",
            "pinned",
            "agent_id",
            "stage",
            "waiting_for",
            "next_action",
            "question_ids",
        )
        if value.get("agent_id") and isinstance(value.get("agent_name"), str):
            selected["agent_name"] = agent_label(value["agent_name"], value["agent_id"], secrets)
        return selected

    output = _only(
        swarm,
        "phase",
        "running_step_ids",
        "received_step_ids",
        "accepted_step_ids",
        "blocking_step_ids",
        "synthesis_unlocked",
        "synthesis_ready",
        "blocked_reason",
    )
    output["members"] = [seat(item) for item in swarm["members"]]
    output["synthesis"] = seat(swarm["synthesis"]) if swarm.get("synthesis") else None
    return output


def _task_view(
    task: dict[str, Any],
    space_id: str,
    *,
    summary: bool,
    step_id: str | None = None,
) -> dict[str, Any]:
    output = _only(
        task,
        "id",
        "title",
        "state",
        "visibility",
        "actor_id",
        "deadline_at",
        "created_at",
        "updated_at",
    )
    output["steps"] = [
        _step_view(step, space_id, summary=summary)
        for step in task["steps"]
        if step_id is None or step["id"] == step_id
    ]
    if task.get("swarm"):
        secrets = known_secret_values()
        output["swarm"] = _swarm_view(task["swarm"], secrets)
        for step in output["steps"]:
            step["agent_name"] = agent_label(step["agent_name"], step["agent_id"], secrets)
    output["wakes"] = [
        {
            **_only(wake, "agent_id", "step_id", "state"),
            "claimed": wake.get("claimed_at") is not None,
            "diagnostic_code": wake.get("detail") if wake.get("detail") in WAKE_CODES else None,
        }
        for wake in task.get("wakes", [])
        if step_id is None or wake.get("step_id") == step_id
    ]
    delivery = task.get("delivery")
    if delivery:
        safe = _only(delivery, "stage", "needs_you", "next_action", "step_id")
        safe["evidence"] = [
            _only(item, "step_id", "attempt_id", "received_at", "outcome", "artifact_count", "late")
            for item in delivery.get("evidence", [])
            if step_id is None or item.get("step_id") == step_id
        ]
        output["delivery"] = safe
    if task["state"] == "waiting_input":
        output["waiting_on"] = (
            "user_answer"
            if any(q["state"] == "open" for q in task.get("questions", []))
            else "executor_resume"
        )
    if not summary:
        output["questions"] = [
            _only(question, "id", "step_id", "state", "text", "choices", "answer")
            for question in task.get("questions", [])
            if step_id is None or question.get("step_id") == step_id
        ]
    return output


def _summary_page(
    views: list[dict[str, Any]], *, single: bool, offset: int, cap: int, abridged: bool = False
) -> str:
    """Split on complete tasks or steps, keeping references with the steps they describe."""
    rows = views[0]["steps"] if single else views
    if offset and offset >= len(rows):
        raise OrchestrationError("Offset is past the end of this summary.")
    end = len(rows)
    while True:
        group = rows[offset:end]
        partial = offset > 0 or end < len(rows)
        page: dict[str, Any] = {"compact": True} if abridged else {}
        if partial:
            page.update(offset=offset, next_offset=end if end < len(rows) else None)
        if single:
            task = dict(views[0])
            if partial:
                selected = {step["id"] for step in group}
                task["steps"] = group
                task["wakes"] = [w for w in task["wakes"] if w["step_id"] in selected]
                task["delivery"] = {
                    **task["delivery"],
                    "evidence": [
                        e for e in task["delivery"]["evidence"] if e["step_id"] in selected
                    ],
                }
            page["task"] = task
        else:
            page["tasks"] = group
        encoded = _json(page)
        if len(encoded) <= cap:
            return encoded
        if len(group) <= 1:
            break
        end = offset + len(group) // 2

    # One unusually large task can exceed the budget on its own. Keep an addressable
    # reference so a caller can read that task's steps or the specific result next.
    # 单项仍超限时，保留能继续取证的标识，避免返回被截断的 JSON。
    item = page["task"] if single else group[0]
    compact = _only(item, "id", "state")
    if "swarm" in item:
        swarm = item["swarm"]
        compact["swarm"] = {
            **_only(
                swarm,
                "phase",
                "blocking_step_ids",
                "synthesis_unlocked",
                "synthesis_ready",
                "blocked_reason",
            ),
            "member_count": len(swarm["members"]),
            "synthesis": _only(swarm["synthesis"], "id", "agent_id", "stage")
            if swarm["synthesis"]
            else None,
        }
    delivery = _only(item["delivery"], "stage", "needs_you", "next_action", "step_id")
    compact["delivery"] = delivery
    if single:
        compact["steps"] = [
            _only(step, "id", "agent_id", "state", "wake_mode", "delivery_stage") for step in group
        ]
        delivery["evidence"] = [
            _only(e, "step_id", "attempt_id", "outcome", "late")
            for e in item["delivery"]["evidence"]
        ]
        page["task"] = compact
    else:
        compact["title"] = item["title"]
        compact["step_count"] = len(item["steps"])
        page["tasks"] = [compact]
    page["compact"] = True
    if len(_json(page)) > cap:
        compact.pop("title", None)
    encoded = _json(page)
    if len(encoded) > cap:
        raise OrchestrationError("This summary item exceeds the tool output limit.")
    return encoded


def _evidence_page(
    rc: RunContext, task_id: str, step: dict[str, Any], *, files: bool, offset: int, chars: int
) -> str:
    attempt = step.get("attempt") or {}
    result = attempt.get("result")
    if not result:
        raise OrchestrationError("This step has no reported result.")
    page = {
        "task_id": task_id,
        "step_id": step["id"],
        "attempt_id": attempt["id"],
        "state": step["state"],
        "delivery_stage": step.get("delivery_stage"),
        "outcome": result.get("outcome"),
        "received_at": attempt.get("result_received_at"),
        "artifact_count": len(_artifacts(result)),
        "offset": offset,
    }
    content: str | list[dict[str, Any]]
    if files:
        content = _files(result, rc.app.space_id)
        end = len(content)
    else:
        # Redact the whole result first. Splitting first would leak a secret across pages.
        # 整段打码后再分页，防止一条敏感信息被分成两段绕过打码。
        content = redact(strip_invisible(result.get("text", "")), known_secret_values())
        page["total_chars"] = len(content)
        end = min(offset + chars, len(content))
    if offset > len(content):
        raise OrchestrationError("Offset is past the end of the requested evidence.")
    # JSON escaping can expand a page. Leave a valid cursor even under a small ToolGuard cap.
    while True:
        page["next_offset"] = end if end < len(content) else None
        page["artifacts" if files else "text"] = content[offset:end]
        encoded = _json({"evidence": page})
        if len(encoded) <= rc.app.config.runtime.tool_output_chars:
            return encoded
        if end - offset <= 1:
            raise OrchestrationError("This evidence item exceeds the tool output limit.")
        end = offset + (end - offset) // 2


def read_status(
    store: OrchestrationStore,
    rc: RunContext,
    *,
    task_id: str | None,
    view: StatusView,
    step_id: str | None,
    attempt_id: str | None,
    offset: int,
    chars: int,
) -> str:
    """Every read goes through the space-scoped task API, including subsequent pages."""
    paged = view in ("evidence", "artifacts")
    if paged and (not task_id or not step_id):
        raise OrchestrationError("Provide task_id and step_id for evidence.")
    if attempt_id is not None and not step_id:
        raise OrchestrationError("An attempt_id requires a step_id.")
    if task_id:
        identifier(task_id, "task ID")
    if step_id is not None:
        identifier(step_id, "step ID")
    if attempt_id is not None:
        identifier(attempt_id, "attempt ID")
    if offset < 0 or not 1 <= chars <= MAX_PAGE_CHARS:
        raise OrchestrationError("Use a non-negative offset and chars between 1 and 6000.")
    if not paged and (chars != 4000 or (offset and (step_id or (task_id and view != "summary")))):
        raise OrchestrationError("Use a summary, evidence or artifacts for paging.")
    cap = rc.app.config.runtime.tool_output_chars
    if not task_id:
        if step_id is not None:
            raise OrchestrationError("A step_id requires a task_id.")
        tasks = [
            _task_view(task, rc.app.space_id, summary=True)
            for task in store.list_tasks(rc.principal_id, limit=20, summary=True)
        ]
        return _summary_page(tasks, single=False, offset=offset, cap=cap)
    task = store.get_task(task_id, rc.principal_id, summary=view == "summary")
    if step_id is not None:
        step = next((s for s in task["steps"] if s["id"] == step_id), None)
        if step is None:
            raise OrchestrationError("Step not found in this task.")
        if attempt_id is not None and (step.get("attempt") or {}).get("id") != attempt_id:
            raise OrchestrationConflict("The evidence reference is stale. Check the summary.")
        if paged:
            return _evidence_page(
                rc, task_id, step, files=view == "artifacts", offset=offset, chars=chars
            )
    result = _task_view(task, rc.app.space_id, summary=view == "summary", step_id=step_id)
    if view == "summary":
        return _summary_page([result], single=True, offset=offset, cap=cap)
    detail = _json({"task": result})
    if task.get("swarm") and len(detail) > cap:
        # A full plan can contain six long reports. Preserve the real evidence references
        # and the acceptance gate instead of letting the guard split a JSON record.
        summary = _task_view(task, rc.app.space_id, summary=True, step_id=step_id)
        return _summary_page([summary], single=True, offset=0, cap=cap, abridged=True)
    return detail
