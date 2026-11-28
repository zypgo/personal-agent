"""Submit and check background jobs without tying up a chat worker.

提交和查看后台任务，而不占住一个聊天的工作线程。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from agents import RunContextWrapper, function_tool

from personal_agent.execution.models import ExecutionError
from personal_agent.execution.workspaces import snapshot
from personal_agent.harness.runctx import RunContext
from personal_agent.tools.base import FULL, SCHEDULED, Category, ToolDef, ToolRegistry, ToolResult


@function_tool(
    name_override="submit_job",
    description_override="Run a command on one of the owner's computers in the background. It reaches the owner as a card in the chat and runs once they approve it. input_paths: workspace files the command needs (only these are sent over). output_paths: files you want back. The command has no network. Send the same task_key if you retry. Don't poll: carry on with the owner, you are told when it is done.",
)
async def submit_job_tool(
    ctx: RunContextWrapper[RunContext],
    task_key: str,
    title: str,
    command: str,
    input_paths: list[str] | None = None,
    output_paths: list[str] | None = None,
    timeout_s: float = 900,
) -> str:
    rc = ctx.context
    store = rc.app.jobs
    if store is None:
        return ToolResult("Background jobs are not enabled.", error=True)
    if not task_key.strip() or len(task_key) > 128:
        return ToolResult("Give a stable task_key of 1 to 128 characters.", error=True)
    request_id = "tool:" + hashlib.sha256(f"{rc.work_id}:{task_key}".encode()).hexdigest()
    try:
        inputs = await asyncio.to_thread(snapshot, rc.app.paths.workspace_dir, input_paths or [])
        task = store.create_task(
            title=title,
            command=command,
            actor_id=rc.principal_id,
            request_id=request_id,
            session_key=rc.session_key,
            channel=rc.origin.channel,
            recipient=rc.origin.recipient,
            timeout_s=timeout_s,
            input_manifest=inputs,
            output_paths=output_paths,
        )
    except (ExecutionError, OSError) as exc:
        return ToolResult(f"Cannot submit background plan: {exc}", error=True)
    return f"Task {task['id']} saved; job {task['jobs'][0]['id']} awaits its resource owner's approval. No command has started. The resource owner can review the plan and approve or decline its card in the chat; cancellation is also available through the assistant."


@function_tool(
    name_override="job_status",
    description_override="Where a background job stands, and its final output. Without task_id, the twenty most recent. A computer that dropped off or an unclear result isn't proof the job failed: don't run it again, wait or ask the owner.",
)
async def job_status_tool(ctx: RunContextWrapper[RunContext], task_id: str | None = None) -> str:
    store = ctx.context.app.jobs
    if store is None:
        return ToolResult("Background jobs are not enabled.", error=True)
    try:
        result: Any = (
            store.get_task(task_id) if task_id else store.list_tasks(limit=20, summaries=True)
        )
    except ExecutionError as exc:
        return ToolResult(str(exc), error=True)
    return ToolResult(json.dumps(result, ensure_ascii=False), untrusted=True)


@function_tool(
    name_override="cancel_job",
    description_override="Cancel a background job. A running one counts as cancelled once its computer confirms it stopped, and what it already did can't be undone.",
)
async def cancel_job_tool(ctx: RunContextWrapper[RunContext], task_id: str) -> str:
    rc = ctx.context
    if rc.app.jobs is None:
        return ToolResult("Background jobs are not enabled.", error=True)
    try:
        result = rc.app.jobs.cancel_task(task_id, actor_id=rc.principal_id)
    except ExecutionError as exc:
        return ToolResult(str(exc), error=True)
    return f"Task {task_id}: {result['state']}."


@function_tool(
    name_override="ask_task_input",
    description_override="Pause a job before it runs to ask the owner something. Give the task's current revision and a stable question_key (for retries). choices: up to ten options, or empty for free text. They answer on a card in the chat; the answer doesn't change or approve the command, so check job_status afterwards and, if the command has to change, propose a new one.",
)
async def ask_task_input_tool(
    ctx: RunContextWrapper[RunContext],
    task_id: str,
    expected_revision: int,
    question_key: str,
    question: str,
    choices: list[str] | None = None,
) -> str:
    rc = ctx.context
    if rc.app.jobs is None:
        return ToolResult("Background jobs are not enabled.", error=True)
    if not question_key.strip() or len(question_key) > 128:
        return ToolResult("Give a stable question_key of 1 to 128 characters.", error=True)
    request_id = "tool:" + hashlib.sha256(f"{rc.work_id}:{question_key}".encode()).hexdigest()
    try:
        result = rc.app.jobs.request_input(
            task_id,
            actor_id=rc.principal_id,
            expected_revision=expected_revision,
            question=question,
            choices=choices or [],
            request_id=request_id,
        )
    except ExecutionError as exc:
        return ToolResult(str(exc), error=True)
    return f"Task {task_id} input request {result['id']}: {result['state']}. Await the user's answer; no command or approval changed."


def register_jobs(registry: ToolRegistry, cfg: Any = None) -> None:
    """Saving a plan is a reversible state write; execution has a separate durable approval.

    保存一份计划是一次可逆的状态写入；执行另有一次持久的批准。
    """
    for name, tool, category, taints in [
        ("submit_job", submit_job_tool, Category.MEMORY, False),
        ("job_status", job_status_tool, Category.READ, True),
        ("cancel_job", cancel_job_tool, Category.MEMORY, False),
        ("ask_task_input", ask_task_input_tool, Category.MEMORY, False),
    ]:
        registry.register(
            ToolDef(
                name=name,
                tool=tool,
                category=category,
                profiles=frozenset({FULL, SCHEDULED}),
                taints=taints,
                available=lambda app: (
                    None if app.jobs is not None else "background jobs are not enabled"
                ),
            )
        )
