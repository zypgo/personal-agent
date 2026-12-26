"""Inspect the current workspace and prepare user-owned conversation action cards.

查看当前工作区，并准备好属于用户的对话操作卡片。
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from agents import RunContextWrapper, function_tool

from personal_agent.assistant import (
    AssistantError,
    _record,
    capability_catalog,
    inspect_workspace,
    prepare_action,
)
from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.events import Trust
from personal_agent.execution.models import ExecutionError
from personal_agent.harness.runctx import RunContext
from personal_agent.orchestration.models import OrchestrationError
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.tools.base import (
    FULL,
    SCHEDULED,
    Category,
    SourceState,
    ToolDef,
    ToolRegistry,
    ToolResult,
)

_ERRORS = (AssistantError, AccessDenied, ExecutionError, OrchestrationError)
_READ_PROFILES = frozenset({FULL, SCHEDULED})


def _check(rc: RunContext, *, interactive: bool = False) -> None:
    if rc.profile not in _READ_PROFILES:
        raise AccessDenied("Workspace management is unavailable in this run profile.")
    if interactive and (rc.profile != FULL or rc.trust != Trust.OWNER or not rc.origin.interactive):
        raise AccessDenied("Action cards require an interactive user conversation.")
    rc.require_authorized()


def _result(value: object, *, source_state: SourceState = "complete") -> ToolResult:
    return ToolResult(
        redact(json.dumps(value, ensure_ascii=False, allow_nan=False), known_secret_values()),
        untrusted=True,
        source_state=source_state,
    )


def proposal_current(rc: RunContext, ref: str) -> bool:
    """Validate only the saved proposal. Never open or execute its action."""
    _check(rc, interactive=True)
    try:
        saved = _record(rc.app, rc.principal_id, ref)
        if saved["id"] != ref:
            return False
        if saved["status"] == "proposed":
            return bool(saved["expires_at"] > rc.app.clock.now())
        return saved["status"] in {"executing", "succeeded", "failed", "uncertain", "dismissed"}
    except (*_ERRORS, KeyError, TypeError, ValueError):
        return False


def _coverage(topic: str, data: Any, limit: int) -> SourceState:
    """A full page alone cannot establish whether the next row exists."""
    if isinstance(data, list):
        if any(isinstance(row, dict) and row.get("truncated") for row in data):
            return "partial"
        if topic in {"agents", "agent_tasks", "tasks", "knowledge", "knowledge_history"}:
            return "unknown" if len(data) >= limit else "complete"
        if topic == "execution_logs" and len(data) >= 100:
            return "unknown"
    elif isinstance(data, dict):
        if "match_count" in data and data["match_count"] > len(data.get("matches", [])):
            return "partial"
        if topic == "overview" and any(
            len(data.get(k, [])) >= limit for k in ("tasks", "agent_tasks")
        ):
            return "unknown"
        if topic == "agent_events" and len(data.get("events", [])) >= 100:
            return "unknown"
    return "complete"


def _inspection(value: dict[str, Any], cap: int, *, limit: int = 20) -> ToolResult:
    """Keep the name decision or Swarm progress intact under the tool output limit."""
    result = _result(value, source_state=_coverage(value["topic"], value["data"], limit))
    if len(result) <= cap:
        return result
    # Only the display copy may lose names, members or rows.
    value = deepcopy(value)
    data = value["data"]
    if value["topic"] == "agents" and isinstance(data, dict) and "match_count" in data:
        # Never turn a partial page into a unique match. The full count and
        # decision came from the authorized directory before this display cut.
        # 仅缩短展示，沿用授权全集的匹配总数和判定。
        rows = data["matches"]
        for row in rows:
            row.pop("name", None)
    elif value["topic"] in {"agent_tasks", "overview"}:
        rows = data["agent_tasks"] if value["topic"] == "overview" else data
        if not isinstance(rows, list):
            return ToolResult(
                "Inspect a smaller workspace result.", error=True, source_state="partial"
            )
        for row in rows:
            if swarm := row.get("swarm"):
                if "members" in swarm:
                    swarm["member_count"] = len(swarm.pop("members"))
                swarm.pop("synthesis", None)
    elif isinstance(data, list):
        rows = data
    else:
        return ToolResult("Inspect a smaller workspace result.", error=True, source_state="partial")

    candidates = rows.copy()
    rows.clear()
    value.update(compact=True, omitted=len(candidates))
    remaining = cap - len(_result(value))
    if remaining < 0:
        return ToolResult(
            "Inspect one workspace topic at a time.", error=True, source_state="partial"
        )
    for row in candidates:
        remaining -= len(_result(row)) + (2 if rows else 0)
        if remaining < 0:
            break
        rows.append(row)
        value["omitted"] -= 1
    return _result(value, source_state="partial")


@function_tool(
    name_override="workspace_capabilities",
    description_override="What this workspace can do right now: what you can look at (the topics for inspect_workspace), which tools exist, and which changes the owner has to confirm on a card. Check it before you manage projects, members, devices, channels, the knowledge base, computer jobs or agent connections. What is offered depends on the owner's role.",
)
async def workspace_capabilities_tool(ctx: RunContextWrapper[RunContext]) -> str:
    rc = ctx.context
    try:
        _check(rc)
        data = capability_catalog(rc.app, rc.principal_id)
        cap = rc.app.config.runtime.tool_output_chars
        result = _result(data)
        if len(result) > cap:
            result = _result(
                {**data, "compact": True, "omitted": len(data["actions"]), "actions": []},
                source_state="partial",
            )
            if len(result) > cap:
                return ToolResult(
                    "Inspect a workspace topic instead.", error=True, source_state="partial"
                )
        return result
    except _ERRORS as exc:
        return ToolResult(str(exc), error=True)


@function_tool(
    name_override="inspect_workspace",
    description_override=(
        "Read a workspace topic. For agents, query the exact connection name. If ambiguous, "
        "ask the owner to choose a returned ID and repeat with that resource_id and name. "
        "Only a matched agent_id can be pinned. Check eligibility with list_agents. "
        "For knowledge, query searches notes. resource_id selects one record. Limit 1 to 50."
    ),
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
        return _inspection(
            inspect_workspace(
                rc.app,
                rc.principal_id,
                topic=topic,
                resource_id=resource_id,
                query=query,
                limit=limit,
            ),
            rc.app.config.runtime.tool_output_chars,
            limit=limit,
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
        card = prepare_action(
            rc.app,
            rc.principal_id,
            work_id=rc.work_id,
            action_key=action_key,
            action=action,
            target_id=target_id,
            draft=draft,
        )
        result = _result(card)
        if len(result) > rc.app.config.runtime.tool_output_chars:
            result = _result(
                {**{k: card[k] for k in ("id", "kind", "status")}, "compact": True},
                source_state="partial",
            )
        # Preparing a user-owned card does not execute the action on the card.
        return ToolResult(
            result,
            untrusted=True,
            source_state=result.source_state,
            effect_state="acknowledged",
            receipt_ref=card["id"],
        )
    except _ERRORS as exc:
        return ToolResult(str(exc), error=True, effect_state="not_started")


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
