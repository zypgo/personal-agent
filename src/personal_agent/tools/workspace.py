"""Inspect the current workspace and prepare user-owned conversation action cards.

查看当前工作区，并准备好属于用户的对话操作卡片。
"""

from __future__ import annotations

import json

from agents import RunContextWrapper, function_tool

from personal_agent.assistant import (
    AssistantError,
    capability_catalog,
    inspect_workspace,
    prepare_action,
)
from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.events import Trust
from personal_agent.execution.models import ExecutionError
from personal_agent.harness.runctx import RunContext
from personal_agent.orchestration.models import OrchestrationError
from personal_agent.tools.base import FULL, SCHEDULED, Category, ToolDef, ToolRegistry, ToolResult

_ERRORS = (AssistantError, AccessDenied, ExecutionError, OrchestrationError)
_READ_PROFILES = frozenset({FULL, SCHEDULED})


def _check(rc: RunContext, *, interactive: bool = False) -> None:
    if rc.profile not in _READ_PROFILES:
        raise AccessDenied("Workspace management is unavailable in this run profile.")
    if interactive and (rc.profile != FULL or rc.trust != Trust.OWNER or not rc.origin.interactive):
        raise AccessDenied("Action cards require an interactive user conversation.")
    rc.require_authorized()


def _result(value: object) -> ToolResult:
    return ToolResult(json.dumps(value, ensure_ascii=False, allow_nan=False), untrusted=True)


@function_tool(
    name_override="workspace_capabilities",
    description_override="What this workspace can do right now: what you can look at (the topics for inspect_workspace), which tools exist, and which changes the owner has to confirm on a card. Check it before you manage projects, members, devices, channels, the knowledge base, computer jobs or agent connections. What is offered depends on the owner's role.",
)
async def workspace_capabilities_tool(ctx: RunContextWrapper[RunContext]) -> str:
    rc = ctx.context
    try:
        _check(rc)
        return _result(capability_catalog(rc.app, rc.principal_id))
    except _ERRORS as exc:
        return ToolResult(str(exc), error=True)


@function_tool(
    name_override="inspect_workspace",
    description_override="Look something up in the workspace (read-only). topic: one from workspace_capabilities. resource_id: one task, agent, execution attempt or knowledge note. query: search the knowledge base. limit: 1 to 50.",
)
async def inspect_workspace_tool(
    ctx: RunContextWrapper[RunContext],
    topic: str = "overview",
    resource_id: str = "",
    query: str = "",
    limit: int = 20,
) -> str:
    rc = ctx.context
    try:
        _check(rc)
        return _result(
            inspect_workspace(
                rc.app,
                rc.principal_id,
                topic=topic,
                resource_id=resource_id,
                query=query,
                limit=limit,
            )
        )
    except _ERRORS as exc:
        return ToolResult(str(exc), error=True)


@function_tool(
    name_override="prepare_workspace_action",
    description_override="Put a change on a card in the chat for the owner to fill in and confirm; nothing happens until they do. Use an action from workspace_capabilities, the target_id of what it applies to, a stable action_key (so a retry doesn't make a second card), and draft_json: an object with only the fields listed for that action. Leave secrets out: the owner enters those on the card. To hand work out, use delegate_agents or submit_job.",
)
async def prepare_workspace_action_tool(
    ctx: RunContextWrapper[RunContext],
    action: str,
    action_key: str,
    target_id: str = "",
    draft_json: str = "{}",
) -> str:
    rc = ctx.context
    try:
        _check(rc, interactive=True)
        if len(draft_json) > 40000:
            raise AssistantError("The proposed form is too large.")
        try:
            draft = json.loads(draft_json)
        except (ValueError, RecursionError) as exc:
            raise AssistantError("draft_json must be a bounded JSON object.") from exc
        if not isinstance(draft, dict):
            raise AssistantError("draft_json must be a JSON object.")
        return _result(
            prepare_action(
                rc.app,
                rc.principal_id,
                work_id=rc.work_id,
                action_key=action_key,
                action=action,
                target_id=target_id,
                draft=draft,
            )
        )
    except _ERRORS as exc:
        return ToolResult(str(exc), error=True)


def register_workspace(registry: ToolRegistry) -> None:
    for name, tool in (
        ("workspace_capabilities", workspace_capabilities_tool),
        ("inspect_workspace", inspect_workspace_tool),
    ):
        registry.register(
            ToolDef(
                name=name, tool=tool, category=Category.READ, profiles=_READ_PROFILES, taints=True
            )
        )
    registry.register(
        ToolDef(
            name="prepare_workspace_action",
            tool=prepare_workspace_action_tool,
            category=Category.NOTIFY,
            profiles=frozenset({FULL}),
            taints=True,
            detail=lambda args: str(args.get("action", "")),
        )
    )
