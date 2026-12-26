"""V3 browser and runner endpoints, all behind the existing HTTP security Guard.

V3 的浏览器端点和 runner 端点，全都挡在现有的 HTTP 安全 Guard 后面。
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from ipaddress import ip_address
from typing import TYPE_CHECKING, Any, TypeVar, cast

from fastapi import FastAPI
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from personal_agent.channels.ingress import Ingress
from personal_agent.channels.web import contracts as dto
from personal_agent.channels.web import vault_views as views
from personal_agent.channels.web.openapi import Endpoint, document, router
from personal_agent.channels.web.security import hostname
from personal_agent.collaboration.models import AccessDenied, IdentityError, InvalidInvite
from personal_agent.core.sessions import DEFAULT_SESSION
from personal_agent.execution.models import ExecutionConflict, ExecutionError, ExecutionNotFound
from personal_agent.execution.workspaces import snapshot
from personal_agent.memory.store import Actor
from personal_agent.vault.legacy import mirror
from personal_agent.vault.store import Vault, VaultConflict, VaultMissing, clean_path

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.channels.web.api import WebApi
    from personal_agent.channels.web.auth import WebSession
    from personal_agent.nodes.registry import Node

COOKIE = "pa_session"
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


def page_context(session: WebSession, space: str, membership: int | None) -> str:
    """An equality check for a page opened before a login change. Never authenticates.

    比较页面最初核准的身份与空间。标记不使用登录密钥，也不授予权限。
    """
    fields = (
        "qixu-page-v1",
        session.id,
        session.created_at,
        session.principal_id,
        session.authz_version,
        space,
        membership,
    )
    return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()[:32]


def page_markers(
    app: App, session: WebSession, membership: int | None, key: str = DEFAULT_SESSION
) -> dict[str, str]:
    page = page_context(session, app.space_id, membership)
    current = f"qixu-chat-v1:{page}:{app.sessions.generation(key)}"
    return {
        "page_context": page,
        "chat_generation": hashlib.sha256(current.encode()).hexdigest()[:32],
    }


def check_page(
    request: Request,
    session: WebSession,
    space: str,
    membership: int | None,
    *,
    required: bool = False,
) -> None:
    params = request.query_params
    if not required and "page_context" not in params:
        return
    if params.getlist("space") != [space] or params.getlist("page_context") != [
        page_context(session, space, membership)
    ]:
        raise HTTPException(403, "forbidden")


def answer(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers={"Cache-Control": "private, no-store"})


async def error_response(_request: Request, exc: Exception) -> Response:
    if isinstance(exc, HTTPException):
        return answer({"error": exc.detail}, exc.status_code)
    if isinstance(exc, AccessDenied):
        return answer({"error": str(exc)}, 403)
    if isinstance(exc, ExecutionNotFound | VaultMissing):
        return answer({"error": str(exc)}, 404)
    if isinstance(exc, ExecutionConflict | VaultConflict):
        return answer({"error": str(exc)}, 409)
    if isinstance(exc, IdentityError | ExecutionError | ValueError):
        return answer({"error": str(exc)}, 400)
    if isinstance(exc, OSError):
        return answer({"error": "The requested file is unavailable."}, 404)
    return answer({"error": "The operation could not be completed."}, 500)


BodyT = TypeVar("BodyT", bound=dto.RequestModel)


async def body(request: Request, model: type[BodyT]) -> BodyT:
    """Read only after authentication; fence authority before validating or doing work.

    认证之后才读；先隔离授权，再校验或干活。
    """
    try:
        value = await request.json()
    except (ValueError, RecursionError):
        raise HTTPException(400, "Send a JSON object.") from None
    revalidate = request.scope.get("state", {}).get("v3_revalidate")
    if callable(revalidate):
        revalidate()
    if not isinstance(value, dict):
        raise HTTPException(400, "Send a JSON object.")
    try:
        return model.model_validate(value, strict=True)
    except ValidationError as exc:
        # Neither the input nor Pydantic's context can enter an HTTP error or exception chain.
        # 输入内容和 Pydantic 的上下文，都不能进入 HTTP 错误或异常链。
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        location = errors[0]["loc"] if errors else ()
        field = str(location[0]) if location else "request"
        if issubclass(model, dto.NodeAttempt) and field == "generation":
            raise ExecutionConflict("Stale attempt generation.") from None
        if field not in model.model_fields and field not in model.errors:
            field = "request"
        raise HTTPException(400, model.errors.get(field, f"Invalid {field}.")) from None


class V3Api:
    def __init__(self, root: App, *, secure: bool) -> None:
        self.root = root
        self.secure = secure
        assert (
            root.identities is not None
            and root.collaboration is not None
            and root.nodes is not None
        )
        self.identities = root.identities
        self.spaces = root.collaboration
        self.nodes = root.nodes
        # Shared across all unauthenticated enrollment/recovery/node-pair routes.
        # 由所有无需认证的注册、找回、节点配对路由共用。
        from personal_agent.channels.web.api import Strikes

        self.strikes = Strikes(10, 60)

    def session(self, request: Request) -> WebSession:
        token = request.cookies.get(COOKIE, "")
        session = self.root.web_auth.lookup(token)
        if session is None:
            raise HTTPException(401, "Not signed in.")
        page_check = request.scope.get("state", {}).get("check_page")

        def revalidate() -> None:
            current = self.root.web_auth.lookup(token)
            if current is None or current.id != session.id:
                raise HTTPException(401, "Not signed in.")
            if page_check is not None:
                page_check()

        request.scope.setdefault("state", {})["v3_revalidate"] = revalidate
        return session

    def bind_page(self, request: Request) -> None:
        """Check an explicit browser context before dispatch, including downloads and logout.

        在分发前核对浏览器显式绑定，下载和注销也必须来自原页面的登录。
        """
        session = self.session(request)
        spaces = request.query_params.getlist("space")
        if len(spaces) != 1 or not spaces[0]:
            raise HTTPException(403, "forbidden")
        space = spaces[0]
        member = self.identities.require_access(session.principal_id, space)
        check_page(request, session, space, member.version, required=True)
        check_login = request.state.v3_revalidate

        def verify() -> None:
            check_login()
            self.identities.require_access(session.principal_id, space, version=member.version)

        request.state.check_page = verify
        request.state.v3_revalidate = verify

    def selected(
        self, request: Request, *, write: bool = False, manage: bool = False
    ) -> tuple[App, WebSession]:
        session = self.session(request)
        space_id = (
            request.query_params.get("space")
            or self.identities.personal_space(session.principal_id).id
        )
        membership = self.identities.require_access(
            session.principal_id, space_id, write=write, manage=manage
        )
        check_page(request, session, space_id, membership.version)
        session_check = request.scope["state"]["v3_revalidate"]

        def revalidate() -> None:
            session_check()
            self.identities.require_access(
                session.principal_id,
                space_id,
                write=write,
                manage=manage,
                version=membership.version,
            )

        request.scope["state"]["v3_revalidate"] = revalidate
        return self.spaces.get(space_id), session

    def signed(self, principal_id: str, request: Request, data: dict[str, Any]) -> Response:
        signed = self.root.web_auth.create_session(
            principal_id, agent=request.headers.get("user-agent", "")
        )
        response = answer(data)
        response.set_cookie(
            COOKIE,
            signed.token,
            max_age=int(self.root.web_auth.session_s),
            httponly=True,
            secure=self.secure,
            samesite="strict",
            path="/",
        )
        return response

    def throttle(self, request: Request, *, count: bool = True) -> None:
        """Make a source that tried too often wait. By default this attempt counts too.

        让尝试得太频繁的来源去等。默认情况下，这一次尝试也计入。
        """
        source = request.client.host if request.client else ""
        now = self.root.clock.now()
        if self.strikes.wait(source, now) is not None:
            raise HTTPException(429, "Too many attempts; try again later.")
        if count:
            self.strikes.fail(source, now)

    def strike(self, request: Request) -> None:
        self.strikes.fail(request.client.host if request.client else "", self.root.clock.now())

    async def me(self, request: Request) -> Response:
        app, session = self.selected(request)
        principal = self.identities.principal(session.principal_id)
        targets = request.query_params.getlist("switch_to")
        if targets:
            if len(targets) != 1 or not targets[0] or "page_context" not in request.query_params:
                raise HTTPException(403, "forbidden")
            self.identities.require_access(principal.id, targets[0])
            app = self.spaces.get(targets[0])
        membership = self.identities.require_access(principal.id, app.space_id)
        request.state.v3_revalidate()
        return answer(
            {
                **page_markers(app, session, membership.version),
                "principal": asdict(principal),
                "spaces": [asdict(s) for s in self.identities.spaces_for(principal.id)],
                "space_id": app.space_id,
                "role": membership.role,
            }
        )

    async def create_space(self, request: Request) -> Response:
        session = self.session(request)
        data = await body(request, dto.CreateSpace)
        space = self.identities.create_project(session.principal_id, data.name)
        self.spaces.get(space.id)
        return answer({"space": asdict(space)}, 201)

    async def members(self, request: Request) -> Response:
        app, session = self.selected(request, manage=request.method == "POST")
        if request.method == "POST":
            data = await body(request, dto.ChangeMember)
            target = data.principal_id
            if data.revoke:
                self.identities.revoke_member(session.principal_id, app.space_id, target)
            else:
                assert data.role is not None
                self.identities.set_role(session.principal_id, app.space_id, target, data.role)
            if app.jobs is not None:
                app.jobs.revoke_actor(target)
            app.live.publish({"type": "authorization_changed"})
            if data.revoke and target == session.principal_id:
                return answer({"members": []})
        return answer({"members": self.identities.members(session.principal_id, app.space_id)})

    async def invite(self, request: Request) -> Response:
        app, session = self.selected(request, manage=True)
        data = await body(request, dto.InviteMember)
        invitation = self.identities.create_member_invite(
            session.principal_id,
            app.space_id,
            data.role,
            data.label,
        )
        return answer(asdict(invitation), 201)

    async def invites_revoke(self, request: Request) -> Response:
        """Take back the project invitations nobody has used yet.  收回那些还没人用过的项目邀请。"""
        app, session = self.selected(request, manage=True)
        revoked = self.identities.revoke_invites(
            session.principal_id, space_id=app.space_id, kind="member"
        )
        return answer({"revoked": revoked})

    async def invite_preview(self, request: Request) -> Response:
        """Say what an invitation is for before anyone accepts it. Reads only, so only the
        attempts that fail count against the caller.

        在有人接受之前，说明一个邀请是做什么用的。只读，所以只有失败的尝试才会计入调用方的次数。
        """
        self.throttle(request, count=False)
        token = request.cookies.get(COOKIE, "")
        data = await body(request, dto.RedeemCode)
        session = self.root.web_auth.lookup(token)
        try:
            seen = self.identities.preview_member_invite(
                data.code, principal_id=session.principal_id if session else None
            )
        except InvalidInvite:
            self.strike(request)
            raise
        return answer(asdict(seen))

    async def enroll(self, request: Request) -> Response:
        self.throttle(request)
        token = request.cookies.get(COOKIE, "")
        initial = self.root.web_auth.lookup(token)
        data = await body(request, dto.Enroll)

        def existing_principal_id() -> str | None:
            current = self.root.web_auth.lookup(token)
            if data.require_existing_session and (
                initial is None
                or current is None
                or (current.id, current.principal_id, current.authz_version)
                != (initial.id, initial.principal_id, initial.authz_version)
            ):
                raise HTTPException(401, "Sign in again before joining this project.")
            return current.principal_id if current else None

        existing = existing_principal_id()
        with self.root.db.tx():
            if data.require_existing_session:
                # Recheck under the same lock as invitation redemption and session
                # creation: losing the current identity must never register a new one.
                # 在和邀请兑换、会话创建同一把锁下再检查一遍：丢掉当前的身份，绝不能顺带注册一个新的。
                existing = existing_principal_id()
            enrolled = self.identities.redeem_member(
                data.code,
                existing_principal_id=existing,
                label=data.display_name,
            )
            landed = {
                "ok": True,
                "recovery_code": enrolled.recovery_code,
                "created": enrolled.created,
                "joined": enrolled.joined,
                "space": asdict(enrolled.space),
                "role": enrolled.role,
            }
            if existing is not None:
                # Already signed in as this person: they keep their session. A second one would
                # sit in their device list as a device nobody holds.
                # 已经以这个人的身份登录了：保留他的会话。再来一个，会在他的设备列表里成为一台没人持
                # 有的设备。
                return answer(landed)
            return self.signed(enrolled.principal.id, request, landed)

    async def recover(self, request: Request) -> Response:
        self.throttle(request)
        data = await body(request, dto.RedeemCode)
        with self.root.db.tx():
            principal_id = self.identities.recover(data.code)
            return self.signed(principal_id, request, {"ok": True})

    async def recovery(self, request: Request) -> Response:
        session = self.session(request)
        return answer({"code": self.identities.issue_recovery(session.principal_id)})

    async def devices(self, request: Request) -> Response:
        session = self.session(request)
        return answer(
            {
                "devices": [
                    asdict(x)
                    for x in self.root.web_auth.sessions(principal_id=session.principal_id)
                ]
            }
        )

    async def device_pair(self, request: Request) -> Response:
        session = self.session(request)
        data = await body(request, dto.PairDevice)
        return answer(
            asdict(self.identities.create_device_invite(session.principal_id, data.label))
        )

    async def device_revoke(self, request: Request) -> Response:
        session = self.session(request)
        changed = self.root.web_auth.revoke(
            int(request.path_params["device_id"]), principal_id=session.principal_id
        )
        if not changed:
            raise HTTPException(404, "Device is unavailable.")
        return answer({"ok": True})

    async def channel_pair(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        return answer(
            asdict(self.identities.create_channel_binding(session.principal_id, app.space_id))
        )

    async def channel_bindings(self, request: Request) -> Response:
        app, session = self.selected(request)
        return answer(
            {"bindings": self.identities.channel_bindings(session.principal_id, app.space_id)}
        )

    async def channel_revoke(self, request: Request) -> Response:
        app, session = self.selected(request)
        data = await body(request, dto.RevokeChannel)
        changed = self.identities.revoke_channel(
            session.principal_id,
            data.channel,
            data.account_id,
            data.sender_id,
            space_id=app.space_id,
        )
        if not changed:
            raise HTTPException(404, "Channel binding is unavailable.")
        return answer({"ok": True})

    async def tasks(self, request: Request) -> Response:
        app, session = self.selected(request, write=request.method == "POST")
        assert app.jobs is not None
        if request.method == "POST":
            data = await body(request, dto.CreateTask)
            inputs = snapshot(app.paths.workspace_dir, data.input_paths)
            task = app.jobs.create_task(
                title=data.title,
                command=data.command,
                actor_id=session.principal_id,
                request_id=data.client_request_id,
                timeout_s=data.timeout_s,
                input_manifest=inputs,
                output_paths=data.output_paths,
                channel="web",
            )
            return answer({"task": task}, 201)
        return answer({"tasks": app.jobs.list_tasks(summaries=True)})

    async def task(self, request: Request) -> Response:
        app, _ = self.selected(request)
        assert app.jobs is not None
        task = app.jobs.get_task(request.path_params["task_id"])
        return answer({"task": task, "jobs": task.get("jobs", [])})

    async def cancel(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        assert app.jobs is not None
        membership = self.identities.require_access(session.principal_id, app.space_id)
        return answer(
            {
                "task": app.jobs.cancel_task(
                    request.path_params["task_id"],
                    actor_id=session.principal_id,
                    authorized=membership.can_manage,
                )
            }
        )

    async def revise(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        assert app.jobs is not None
        data = await body(request, dto.ReviseTask)
        member = self.identities.require_access(session.principal_id, app.space_id)
        return answer(
            {
                "task": app.jobs.revise_task(
                    request.path_params["task_id"],
                    actor_id=session.principal_id,
                    expected_revision=data.revision,
                    title=data.title,
                    authorized=member.can_manage,
                )
            }
        )

    async def step(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        assert app.jobs is not None
        data = await body(request, dto.AddStep)
        revision = data.expected_revision
        member = self.identities.require_access(session.principal_id, app.space_id)
        inputs = snapshot(app.paths.workspace_dir, data.input_paths)
        return answer(
            {
                "job": app.jobs.add_step(
                    request.path_params["task_id"],
                    actor_id=session.principal_id,
                    expected_revision=revision,
                    step_id=data.step_id,
                    command=data.command,
                    timeout_s=data.timeout_s,
                    input_manifest=inputs,
                    output_paths=data.output_paths,
                    authorized=member.can_manage,
                )
            },
            201,
        )

    async def question(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        assert app.jobs is not None
        data = await body(request, dto.AskQuestion)
        revision = data.expected_revision
        member = self.identities.require_access(session.principal_id, app.space_id)
        return answer(
            {
                "question": app.jobs.request_input(
                    request.path_params["task_id"],
                    actor_id=session.principal_id,
                    expected_revision=revision,
                    question=data.question,
                    choices=data.choices,
                    request_id=data.request_id,
                    authorized=member.can_manage,
                )
            },
            201,
        )

    async def answer_question(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        assert app.jobs is not None
        data = await body(request, dto.AnswerQuestion)
        revision = data.expected_revision
        return answer(
            {
                "question": app.jobs.answer_input(
                    request.path_params["task_id"],
                    request.path_params["question_id"],
                    actor_id=session.principal_id,
                    expected_revision=revision,
                    answer=data.answer,
                    authorized=True,
                )
            }
        )

    async def approve(self, request: Request) -> Response:
        app, session = self.selected(request, write=True)
        self.identities.require_admin(session.principal_id)
        assert app.jobs is not None
        data = await body(request, dto.ApproveJob)
        job = app.jobs.approve_job(
            request.path_params["job_id"],
            actor_id=session.principal_id,
            plan_hash=data.plan_hash,
            allowed=data.allowed,
        )
        return answer({"job": job})

    async def review(self, request: Request) -> Response:
        """Resource owner reviews execution plans, without access to private space history.

        资源的所有者审阅执行计划，但不能访问私人空间的历史。
        """
        session = self.session(request)
        self.identities.require_admin(session.principal_id)
        if request.method == "POST":
            data = await body(request, dto.ReviewJob)
            app = self.spaces.get(data.space_id)
            assert app.jobs is not None
            return answer(
                {
                    "job": app.jobs.approve_job(
                        data.job_id,
                        actor_id=session.principal_id,
                        plan_hash=data.plan_hash,
                        allowed=data.allowed,
                    )
                }
            )
        pending = []
        for app in self.spaces.all_apps():
            assert app.jobs is not None
            for task in app.jobs.list_tasks():
                for job in task.get("jobs", []):
                    if (
                        job["state"] == "awaiting_approval"
                        and job["approver_id"] == session.principal_id
                    ):
                        pending.append(
                            {"space_id": app.space_id, "title": task["title"], "job": job}
                        )
        return answer({"pending": pending})

    async def logs(self, request: Request) -> Response:
        app, _ = self.selected(request)
        assert app.jobs is not None
        try:
            after = int(request.query_params.get("after", "-1"))
        except ValueError:
            raise HTTPException(400, "Invalid log cursor.") from None
        if after < -1 or after > 2**63 - 1:
            raise HTTPException(400, "Invalid log cursor.")
        return answer(
            {
                "logs": app.jobs.logs(request.path_params["attempt_id"], after=after),
                "snapshots": True,
            }
        )

    async def diagnostics(self, request: Request) -> Response:
        app, _ = self.selected(request)
        spent = sum(space.budget.spent_today() for space in self.spaces.all_apps())
        limit = self.root.budget.daily_limit()
        nodes = [
            {
                "id": node.id,
                "label": node.label,
                "last_seen_at": node.last_seen_at,
                "online": node.last_seen_at is not None
                and self.root.clock.now() - node.last_seen_at < 60,
            }
            for node in self.nodes.list()
            if self.nodes.authorize(node.id, app.space_id)
        ]
        counts = {
            row["state"]: row["count"]
            for row in app.db.query(
                "SELECT state,COUNT(*) AS count FROM execution_tasks GROUP BY state"
            )
        }
        pending = app.db.scalar(
            "SELECT COUNT(*) FROM execution_attempts WHERE cleanup_state != 'released' AND state IN ('succeeded','failed','cancelled','expired')",
            default=0,
        )
        return answer(
            {
                "budget": {
                    "space_spent_usd": app.budget.spent_today(),
                    "instance_remaining_usd": max(0, limit - spent),
                    "instance_limit_usd": limit,
                },
                "tasks": counts,
                "outbox": app.outbox.counts(),
                "nodes": nodes,
                "cleanup_pending": pending,
            }
        )

    async def knowledge_history(self, request: Request) -> Response:
        import re

        app, _ = self.selected(request)
        name = request.query_params.get("path", "")
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,90}\.md", name):
            raise HTTPException(400, "Use a simple Markdown filename.")
        versions = []
        for version in app.memory.history("/memories/state/knowledge/" + name, limit=20):
            value = version.get("new_content") or ""
            versions.append(
                {
                    "id": version["id"],
                    "action": version["action"],
                    "actor": version["actor"],
                    "created_at": version["created_at"],
                    "text": bytes(value).decode() if isinstance(value, bytes) else str(value),
                }
            )
        return answer({"versions": versions})

    async def knowledge(self, request: Request) -> Response:
        app, _ = self.selected(request, write=request.method == "POST")
        prefix = "/memories/state/knowledge/"
        if request.method == "POST":
            data = await body(request, dto.WriteKnowledge)
            name = data.path
            import re

            if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,90}\.md", name):
                raise HTTPException(400, "Use a simple Markdown filename.")
            path = prefix + name
            content = data.text
            with app.db.tx():
                row = app.db.one(
                    "SELECT revision,content FROM memory_documents WHERE path=?", (path,)
                )
                revision = int(row["revision"]) if row else 0
                if data.revision != revision:
                    raise ExecutionConflict("Document changed; reload before editing.")
                from personal_agent.memory.store import PathError

                try:
                    app.memory.write_text(path, content, actor=Actor.USER)
                except PathError as exc:
                    raise HTTPException(400, str(exc)) from exc
            if app.vault is not None:
                mirror(app.vault, name, content)
        documents = []
        for row in app.db.query(
            "SELECT path,revision,content FROM memory_documents WHERE path LIKE ? AND content IS NOT NULL ORDER BY path",
            (prefix + "%",),
        ):
            value = row["content"]
            documents.append(
                {
                    "path": str(row["path"])[len(prefix) :],
                    "revision": row["revision"],
                    "text": bytes(value).decode() if isinstance(value, bytes) else str(value),
                }
            )
        query = request.query_params.get("q", "")[:200].casefold()
        if query:
            documents = [
                doc
                for doc in documents
                if query in doc["path"].casefold() or query in doc["text"].casefold()
            ]
        return answer({"documents": documents})

    # ---- the knowledge base ----------------------------------------------------------
    # ---- 知识库 ----
    def _desktop_vault(self, request: Request, app: App) -> bool:
        """Only a directly accessed loopback deployment can offer a desktop file URI.

        根空间也可能在云端。只有直接访问本机回环服务时，才给出本机路径和桌面链接。
        """
        web = app.config.web
        if request.client is None:
            return False
        try:
            if not ip_address(request.client.host).is_loopback:
                return False
        except ValueError:
            # An in-process ASGI transport may provide a name instead of a network peer.
            # 进程内传输可能只有名字，此时还要核对 ASGI 服务地址。
            server = request.scope.get("server")
            if not server or server[0] not in _LOOPBACK:
                return False
        return (
            app is self.root
            and not self.secure
            and not web.public_url
            and web.host.lower() in _LOOPBACK
            and hostname(request.headers.get("host")) in _LOOPBACK
            and not any(
                key in request.headers
                for key in (
                    "forwarded",
                    "x-forwarded-for",
                    "x-forwarded-host",
                    "x-forwarded-proto",
                    "x-real-ip",
                )
            )
            and os.environ.get("PA_CONTROL_ONLY") != "1"
            and not any(
                key in os.environ
                for key in (
                    "RAILWAY_SERVICE_ID",
                    "RAILWAY_PROJECT_ID",
                    "RAILWAY_ENVIRONMENT_ID",
                    "RAILWAY_ENVIRONMENT_NAME",
                    "RAILWAY_DEPLOYMENT_ID",
                    "RAILWAY_PUBLIC_DOMAIN",
                    "RAILWAY_PRIVATE_DOMAIN",
                    "RAILWAY_VOLUME_MOUNT_PATH",
                    "PA_WEB_PUBLIC_URL",
                )
            )
        )

    def vault_for(self, request: Request, *, write: bool = False) -> tuple[App, Vault]:
        app, _ = self.selected(request, write=write)
        if app.vault is None:
            raise HTTPException(404, "知识库没有打开。")
        return app, app.vault

    async def vault_status(self, request: Request) -> Response:
        app, _ = self.selected(request)
        if app.vault is None:
            return answer({"enabled": False})
        return answer(
            views.status_view(
                app.vault,
                max_note_bytes=app.config.vault.max_note_bytes,
                local=self._desktop_vault(request, app),
            )
        )

    async def vault_notes(self, request: Request) -> Response:
        _, vault = self.vault_for(request)
        query = request.query_params

        def param(name: str) -> str:
            return query.get(name, "")[:300].strip()

        return answer(
            views.notes_view(
                vault,
                folder=param("folder").strip("/"),
                query=param("q"),
                tag=param("tag").lstrip("#"),
                kind=param("kind"),
                status=param("status"),
            )
        )

    async def vault_note(self, request: Request) -> Response:
        app, vault = self.vault_for(request, write=request.method == "POST")
        local = self._desktop_vault(request, app)
        if request.method == "GET":
            note = vault.read(request.query_params.get("path", ""), actor=Actor.USER)
            return answer({"note": views.note_view(vault, note, local=local), "notice": ""})
        data = await body(request, dto.WriteNote)
        path = clean_path(data.path, strict=data.mode == "create")
        if views.is_generated(vault, path):
            raise ValueError("这个文件是系统自动生成的，写进去的内容会被覆盖。请写在别的笔记里。")
        written = vault.write(
            path,
            data.text,
            mode=data.mode,
            actor=Actor.USER,
            rev=data.rev or None,
        )
        note = vault.read(written.path, actor=Actor.USER)
        app.live.publish({"type": "vault_changed", "path": written.path})
        return answer({"note": views.note_view(vault, note, local=local), "notice": written.notice})

    async def vault_history(self, request: Request) -> Response:
        _, vault = self.vault_for(request)
        return answer(views.history_view(vault, clean_path(request.query_params.get("path", ""))))

    async def vault_restore(self, request: Request) -> Response:
        app, vault = self.vault_for(request, write=True)
        data = await body(request, dto.RestoreNote)
        path = vault.restore(data.version_id, actor=Actor.USER)
        app.live.publish({"type": "vault_changed", "path": path})
        return answer({"path": path})

    async def vault_lint(self, request: Request) -> Response:
        _, vault = self.vault_for(request)
        return answer(views.issues_view(vault))

    async def memory_status(self, request: Request) -> Response:
        from personal_agent.channels.web.memory_views import serve

        return await serve(self, request, "status")

    async def memory_query(self, request: Request) -> Response:
        from personal_agent.channels.web.memory_views import serve

        return await serve(self, request, "query")

    async def memory_write(self, request: Request) -> Response:
        from personal_agent.channels.web.memory_views import serve

        return await serve(self, request, "write")

    async def mcp_status(self, request: Request) -> Response:
        from personal_agent.channels.web.mcp_views import diagnostics

        return diagnostics(self, request)

    async def obsidian_status(self, request: Request) -> Response:
        from personal_agent.channels.web.obsidian_views import serve

        return await serve(self, request, "status")

    async def obsidian_query(self, request: Request) -> Response:
        from personal_agent.channels.web.obsidian_views import serve

        return await serve(self, request, "query")

    async def obsidian_write(self, request: Request) -> Response:
        from personal_agent.channels.web.obsidian_views import serve

        return await serve(self, request, "write")

    async def node_list(self, request: Request) -> Response:
        app, _ = self.selected(request)
        return answer(
            {
                "nodes": [
                    n.to_dict()
                    for n in self.nodes.list()
                    if self.nodes.authorize(n.id, app.space_id)
                ]
            }
        )

    async def node_invite(self, request: Request) -> Response:
        session = self.session(request)
        self.identities.require_admin(session.principal_id)
        data = await body(request, dto.InviteNode)
        space_ids = data.space_ids
        for key in space_ids:
            self.identities.space(key)
        invitation = self.nodes.create_invite(session.principal_id, space_ids, label=data.label)
        return answer(asdict(invitation), 201)

    async def node_revoke(self, request: Request) -> Response:
        session = self.session(request)
        self.identities.require_admin(session.principal_id)
        return answer(
            {"ok": self.nodes.revoke(request.path_params["node_id"], session.principal_id)}
        )

    def node(self, request: Request) -> Node:
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            raise HTTPException(401, "Node authentication required.")
        node = self.nodes.authenticate(auth[7:])
        if node is None:
            raise HTTPException(401, "Node credential is invalid or revoked.")
        self.identities.principal(node.owner_id)

        def revalidate() -> None:
            current = self.nodes.authenticate(auth[7:])
            if current is None or current.id != node.id:
                raise HTTPException(401, "Node credential is invalid or revoked.")
            self.identities.principal(current.owner_id)

        request.scope.setdefault("state", {})["v3_revalidate"] = revalidate
        return node

    async def node_pair(self, request: Request) -> Response:
        self.throttle(request)
        data = await body(request, dto.PairNode)
        registered = self.nodes.redeem(data.code, data.capabilities)
        if registered is None:
            raise HTTPException(403, "Node pairing code expired or was used.")
        return answer({"node": registered.node.to_dict(), "token": registered.token})

    async def node_claim(self, request: Request) -> Response:
        node = self.node(request)
        data = await body(request, dto.ClaimNode)
        refreshed = self.nodes.heartbeat(
            node.id, data.capabilities if "capabilities" in data.model_fields_set else None
        )
        if refreshed is None:
            raise HTTPException(401, "Node credential is invalid or revoked.")
        node = refreshed
        approvers = {node.owner_id, "owner"}
        apps = self.spaces.all_apps()
        # One node runs one attempt across ALL spaces, including after a lost response.
        # 一个节点在所有空间里一次只跑一个尝试，丢了响应之后也一样。
        for app in apps:
            assert app.jobs is not None
            active = [
                a
                for a in app.jobs.attempts_for_node(node.id)
                if a["state"] in ("submitting", "admitted", "running", "collecting", "uncertain")
            ]
            if active:
                attempt_record = active[0]
                if not self.node_authorized(node, app, attempt_record):
                    task = app.jobs.get_task(attempt_record["task_id"])
                    app.jobs.cancel_task(task["id"], actor_id=task["actor_id"])
                    # Existing node receipts poll /status and receive cancellation. A lost
                    # receipt is uncertain, never permission to start a replacement workload.
                    # 已有的节点回执轮询 /status，并接收取消。丢了的回执只是不确定，绝不是允许另起一
                    # 份工作负载。
                    return answer({"attempt": None})
                attempt = app.jobs.claim(
                    node.id,
                    node.effective_capabilities,
                    allowed_approver_ids=approvers,
                    node_version=node.credential_version,
                )
                if attempt is not None:
                    attempt["space_id"] = app.space_id
                    return answer({"attempt": attempt})
                return answer({"attempt": None})
        for app in apps:
            if not self.nodes.authorize(node.id, app.space_id):
                continue
            assert app.jobs is not None
            actors = [
                m["principal_id"]
                for m in self.root.db.query(
                    "SELECT m.principal_id FROM memberships m JOIN principals p ON p.id=m.principal_id WHERE m.space_id=? AND m.revoked_at IS NULL AND m.role!='viewer' AND p.disabled_at IS NULL",
                    (app.space_id,),
                )
            ]
            attempt = app.jobs.claim(
                node.id,
                node.effective_capabilities,
                allowed_actor_ids=actors,
                allowed_approver_ids=approvers,
                node_version=node.credential_version,
            )
            if attempt is not None:
                attempt["space_id"] = app.space_id
                return answer({"attempt": attempt})
        return answer({"attempt": None})

    def node_authorized(self, node: Node, app: App, attempt: dict[str, Any]) -> bool:
        assert app.jobs is not None
        job = app.jobs.get_job(attempt["job_id"])
        task = app.jobs.get_task(attempt["task_id"])
        return (
            self.nodes.authorize(node.id, app.space_id)
            and attempt["node_version"] == node.credential_version
            and set(job["plan"]["required_capabilities"]).issubset(node.effective_capabilities)
            and job["approved_by"] in {node.owner_id, "owner"}
            and self.identities.authorized(task["actor_id"], app.space_id, write=True)
            and app.jobs.authorized(task["id"])
        )

    async def node_attempt(self, request: Request) -> Response:
        node = self.node(request)
        method = request.path_params["action"]
        data = await body(request, dto.NODE_ACTIONS.get(method, dto.NodeAttempt))
        # 正文到达的这段时间里，当前的授权可能已经变了。
        node = self.node(request)  # Current grants may have changed while the body was arriving.
        app = self.spaces.get(data.space_id)
        assert app.jobs is not None
        attempt_id = request.path_params["attempt_id"]
        attempt = app.jobs.get_attempt(attempt_id)
        if attempt["node_id"] != node.id:
            raise HTTPException(403, "Attempt belongs to another node.")
        generation = data.generation
        if type(generation) is not int or generation != attempt["generation"]:
            raise ExecutionConflict("Stale attempt generation.")
        if data.plan_hash != attempt["plan_hash"]:
            raise ExecutionConflict("Attempt plan hash differs from the approved plan.")
        task = app.jobs.get_task(attempt["task_id"])
        allowed = self.node_authorized(node, app, attempt)
        if not allowed:
            app.jobs.cancel_task(task["id"], actor_id=task["actor_id"])
        self.nodes.heartbeat(node.id)
        if method == "status":
            return answer(
                {
                    "authorized": allowed,
                    "desired_state": attempt.get("desired_state", "run") if allowed else "cancel",
                    "state": attempt["state"],
                    "generation": generation,
                }
            )
        if method == "admit":
            if not allowed:
                raise HTTPException(403, "Task authorization revoked.")
            admitted = cast(dto.AdmitAttempt, data)
            result = app.jobs.admit(
                attempt_id,
                generation,
                node_id=node.id,
                plan_hash=data.plan_hash,
                resource_id=admitted.resource_id,
            )
        elif method == "observe":
            observed = cast(dto.ObserveAttempt, data)
            result = app.jobs.observe(
                attempt_id,
                generation,
                node_id=node.id,
                state=observed.state,
                sequence=observed.sequence,
                stdout=observed.stdout,
                stderr=observed.stderr,
            )
        elif method == "complete":
            completed = cast(dto.CompleteAttempt, data)
            result = app.jobs.complete(
                attempt_id,
                generation,
                node_id=node.id,
                status=completed.status,
                exit_code=completed.exit_code,
                stdout=completed.stdout,
                stderr=completed.stderr,
                artifacts=[item.model_dump() for item in completed.artifacts or []],
                deliver=allowed,
            )
            return answer({"accepted": True, "attempt": result})
        elif method == "cleanup":
            cleaned = cast(dto.CleanupAttempt, data)
            result = app.jobs.cleanup(
                attempt_id, generation, node_id=node.id, released=cleaned.released
            )
        else:
            raise HTTPException(404, "Unknown node operation.")
        return answer({"accepted": True, "attempt": result})

    async def openapi(self, request: Request) -> Response:
        self.session(request)
        return answer(document())

    def routes(self) -> list[BaseRoute]:
        routes = router(lambda name: cast(Endpoint, getattr(self, name))).routes
        return [*routes, Route("/api/v3/openapi.json", self.openapi)]


class SpaceRouter:
    def __init__(self, fallback: ASGIApp, root: App, api: WebApi) -> None:
        from personal_agent.channels.web.agents import AgentApi

        self.fallback, self.root, self.api = fallback, root, api
        self.agents_asgi = AgentApi(root, secure=api.secure).asgi()
        self.v3 = V3Api(root, secure=api.secure)
        self.v3_asgi = FastAPI(
            routes=self.v3.routes(),
            openapi_url=None,
            docs_url=None,
            redoc_url=None,
            exception_handlers={
                Exception: error_response,
                HTTPException: error_response,
                IdentityError: error_response,
                ExecutionError: error_response,
                ValueError: error_response,
            },
        )
        self.children: dict[str, ASGIApp] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.fallback(scope, receive, send)
            return
        path = scope["path"]
        if path.startswith("/api/"):
            request = Request(scope)
            if "page_context" in request.query_params:
                try:
                    self.v3.bind_page(request)
                except (HTTPException, IdentityError) as exc:
                    unauthenticated = isinstance(exc, HTTPException) and exc.status_code == 401
                    await answer(
                        {"error": "not_signed_in" if unauthenticated else "forbidden"},
                        401 if unauthenticated else 403,
                    )(scope, receive, send)
                    return
            if "switch_to" in request.query_params and path != "/api/v3/me":
                await answer({"error": "invalid"}, 400)(scope, receive, send)
                return
        if path.startswith("/api/v4/"):
            await self.agents_asgi(scope, receive, send)
            return
        if path.startswith("/api/v3/"):
            if path.startswith(
                ("/api/v3/obsidian/", "/api/v3/memory/", "/api/v3/mcp/")
            ) and path.endswith("/"):
                # A slash redirect would ask clients to replay a private request body.
                # 不让末尾斜杠触发携带笔记正文的重定向。
                await answer({"error": "invalid_request"}, 400)(scope, receive, send)
                return
            await self.v3_asgi(scope, receive, send)
            return
        if path == "/workspace":
            response = self.api._asset(Request(scope), "workbench.html")
            await response(scope, receive, send)
            return
        if not path.startswith("/api/") or path in ("/api/pair", "/api/health", "/api/logout"):
            await self.fallback(scope, receive, send)
            return
        request = Request(scope)
        try:
            app, session = self.v3.selected(
                request,
                write=scope["method"] not in ("GET", "HEAD", "OPTIONS"),
            )
            if path.startswith("/api/approvals/"):
                app.require_approval_actor(session.principal_id)
            scope.setdefault("state", {})["principal_id"] = session.principal_id
            if app is self.root:
                await self.fallback(scope, receive, send)
                return
            if app.space_id not in self.children:
                from personal_agent.channels.web.api import WebApi, _error

                def wake() -> None:
                    self.v3.spaces.wake(app.space_id)

                api = WebApi(
                    app,
                    Ingress(app, wake=wake),
                    stop=self.api.stop,
                    secure=self.api.secure,
                    wake=wake,
                    assets=(self.api.assets, self.api.version),
                )
                self.children[app.space_id] = Starlette(
                    routes=api.routes(),
                    exception_handlers={HTTPException: _error, Exception: _error},
                )
            await self.children[app.space_id](scope, receive, send)
        except (HTTPException, IdentityError) as exc:
            response = await error_response(request, exc)
            await response(scope, receive, send)
