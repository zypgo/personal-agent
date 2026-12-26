"""Passive, owner-only MCP summaries and ephemeral Web progress.

仅实例主人可看的匿名 MCP 状态与即时进度，不触发远端访问。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from starlette.requests import Request
from starlette.responses import Response

from personal_agent.channels.web.collaboration import V3Api, answer
from personal_agent.channels.web.contracts import McpDiagnostics
from personal_agent.channels.web.memory_views import PersonalAccess, failure, verified_runs
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE
from personal_agent.plugins.mcp import PRIORITY

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.channels.web.auth import WebSession


def diagnostics(api: V3Api, request: Request) -> Response:
    try:
        access = PersonalAccess.for_route(api, request, root_only=True)
        try:
            data = McpDiagnostics.model_validate(
                access.app.mcp.diagnostics(profile="full"), strict=True
            )
            counts = data.counts.model_dump()
            status = next((key for key in PRIORITY if counts[key]), "unconfigured")
            enabled = any(data.capabilities.model_dump().values())
            if (
                data.status != status
                or counts["configured"] != min(999, sum(counts[k] for k in PRIORITY))
                or (counts["available"] and not enabled)
                or (
                    enabled
                    and not (counts["review"] or counts["available"] or counts["unavailable"])
                )
            ):
                raise ValueError("Inconsistent MCP summary.")
        finally:
            access.verify()
        return answer(data.model_dump())
    except Exception as exc:
        return failure(exc)


def progress(app: App, request: Request, session: WebSession, key: str) -> dict[str, float] | None:
    """A signal contains no values. Only a current, unique call may populate a frame.

    信号本身不含数值。只在发帧时仍能确认唯一来源的情况下取数。
    """
    if app.space_id != OWNER_SPACE or session.principal_id != OWNER_ID:
        return None
    try:
        access = PersonalAccess(app, request, session, key=key, root_only=True)
        run_id = app.live.mcp_progress_run()
        if not run_id or not verified_runs(access, {run_id}, live=True):
            return {}
        snapshot = app.live.mcp_progress_snapshot(run_id)
        if (
            not snapshot
            or set(snapshot) not in ({"progress"}, {"progress", "total"})
            or any(
                type(n) not in (int, float) or not math.isfinite(n) or n < 0
                for n in snapshot.values()
            )
            or (
                "total" in snapshot
                and (snapshot["total"] <= 0 or snapshot["progress"] > snapshot["total"])
            )
        ):
            return {}
        access.verify()
        if not verified_runs(access, {run_id}, live=True) or app.live.mcp_progress_run() != run_id:
            return {}
        return dict(snapshot)
    except Exception:
        # A missed frame is recoverable. Never substitute data from a neighbouring run.
        # 漏帧可以恢复，不能用相邻运行的数据填补。
        return {}
