"""Authenticated, attachment-only artifact downloads. Mount behind the existing Web Guard.

需要认证的、只能作为附件下载的产物。挂在现有的 Web Guard 后面。
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from personal_agent.core.artifacts import ArtifactError, ArtifactExpired

if TYPE_CHECKING:
    from personal_agent.app import App


def artifact_routes(app: App) -> list[Route]:
    async def download(request: Request) -> Response:
        # Check independently: the outer Guard checks hosts/CSRF, not the session cookie.
        # 独立检查：外层 Guard 检查的是主机名和 CSRF，不检查会话 cookie。
        session = app.web_auth.lookup(request.cookies.get("pa_session", ""))
        if session is None:
            return JSONResponse(
                {"error": "Not signed in."}, status_code=401, headers={"Cache-Control": "no-store"}
            )
        if app.identities is not None and not app.identities.authorized(
            session.principal_id, app.space_id, write=False
        ):
            return JSONResponse(
                {"error": "Space is unavailable."},
                status_code=403,
                headers={"Cache-Control": "private, no-store"},
            )
        membership_version = (
            app.identities.require_access(session.principal_id, app.space_id).version
            if app.identities is not None
            else None
        )
        try:
            artifact, data = await asyncio.to_thread(
                app.artifacts.read, request.path_params["artifact_id"]
            )
        except ArtifactError as exc:
            return JSONResponse(
                {"error": str(exc)},
                status_code=410 if isinstance(exc, ArtifactExpired) else 404,
                headers={"Cache-Control": "no-store"},
            )
        # Snapshot hashing runs on another thread. Revocation while reading must prevent the
        # already-read bytes from leaving the server, including a remove-and-rejoin generation.
        # 快照哈希在另一个线程上算。读取期间如果授权被撤销，必须让已经读到的字节也出不了服务器，包括
        # 先移除再重新加入的那一代。
        if app.web_auth.lookup(request.cookies.get("pa_session", "")) is None:
            return JSONResponse(
                {"error": "Not signed in."},
                status_code=401,
                headers={"Cache-Control": "private, no-store"},
            )
        if app.identities is not None and not app.identities.authorized(
            session.principal_id,
            app.space_id,
            write=False,
            version=membership_version,
            principal_version=session.authz_version,
        ):
            return JSONResponse(
                {"error": "Space is unavailable."},
                status_code=403,
                headers={"Cache-Control": "private, no-store"},
            )
        fallback = re.sub(r"[^A-Za-z0-9._-]", "_", artifact.name)
        return Response(
            data,
            # Even HTML, SVG and PDF are downloads, never executable same-origin documents.
            # 即使是 HTML、SVG 和 PDF，也只作为下载，绝不是同源下可执行的文档。
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{fallback}"; '
                    f"filename*=UTF-8''{quote(artifact.name, safe='')}"
                ),
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox; default-src 'none'",
            },
        )

    return [Route("/api/artifacts/{artifact_id}", download, methods=["GET"])]
