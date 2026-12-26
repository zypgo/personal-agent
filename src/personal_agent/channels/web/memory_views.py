"""Browser-only memory management, grounded in one authorized personal space.

同一主体、个人空间和会话代次下的记忆管理。只有认证后的 Web 入口能出具消息凭据。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from personal_agent.channels.web import contracts as dto
from personal_agent.channels.web.collaboration import COOKIE, V3Api, answer, check_page
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, AccessDenied, IdentityError
from personal_agent.core.sessions import DEFAULT_SESSION, SessionChanged
from personal_agent.memory.manager import ManagementError, MemoryManager, Preference, Ref

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.channels.web.auth import WebSession
    from personal_agent.core.transcript import Turn

_STATUS = {
    "invalid": 400,
    "not_signed_in": 401,
    "forbidden": 403,
    "not_found": 404,
    "conflict": 409,
    "too_large": 413,
    "unconfirmed": 500,
    "unavailable": 502,
}


def failure(exc: Exception, *, writing: bool = False) -> Response:
    # Never echo a validation context, adapter exception, remote identifier or file path.
    # 响应中不回传校验上下文、底层异常、远端标识或文件路径。
    code = "unconfirmed" if writing else "unavailable"
    if isinstance(exc, IdentityError):
        code = "forbidden"
    elif isinstance(exc, HTTPException):
        code = {400: "invalid", 401: "not_signed_in", 403: "forbidden", 413: "too_large"}.get(
            exc.status_code, code
        )
    elif isinstance(exc, SessionChanged):
        code = "unconfirmed" if writing else "conflict"
    elif isinstance(exc, ManagementError) and exc.code in _STATUS:
        code = exc.code
    return answer({"error": code}, _STATUS[code])


class PersonalAccess:
    """Pin the original caller before an await and recheck before each effect or disclosure.

    等待前固定请求者，执行和展示前重新核验。MCP 还需要根实例主人权限。
    """

    def __init__(
        self,
        app: App,
        request: Request,
        session: WebSession,
        *,
        root_only: bool = False,
        key: str = DEFAULT_SESSION,
    ) -> None:
        if app.identities is None or app.collaboration is None:
            raise AccessDenied()
        self.app = app
        self.directory = app.identities
        self.spaces = app.collaboration
        self.root = self.spaces.root
        self.auth = app.web_auth
        self.token = request.cookies.get(COOKIE, "")
        self.session = session
        self.actor = session.principal_id
        self.space = app.space_id
        self.root_only = root_only
        self.key = key
        self.membership = self.directory.require_access(self.actor, self.space, manage=True).version
        self.generation = app.sessions.generation(key)
        self.verify()

    @classmethod
    def for_route(cls, api: V3Api, request: Request, *, root_only: bool = False) -> PersonalAccess:
        session = api.session(request)
        for header in ("host", "origin", "x-pa", "sec-fetch-site", "content-length"):
            if len(request.headers.getlist(header)) > 1:
                raise HTTPException(400)
        actor = session.principal_id
        if root_only and actor != OWNER_ID:
            raise AccessDenied()
        # Resolve only the caller's own account, never instantiate a supplied space ID.
        # 只按当前身份解析个人空间，不能用请求里提供的编号创建应用。
        space = api.identities.personal_space(actor)
        if (
            space.kind != "personal"
            or space.owner_id != actor
            or (root_only and space.id != OWNER_SPACE)
            or request.query_params.getlist("space") not in ([], [space.id])
        ):
            raise AccessDenied()
        if any(k not in ("space", "page_context") for k in request.query_params):
            raise HTTPException(400)
        membership = api.identities.require_access(actor, space.id, manage=True)
        check_page(request, session, space.id, membership.version, required=not root_only)
        app = api.root if space.id == OWNER_SPACE else api.spaces.get(space.id)
        access = cls(app, request, session, root_only=root_only)
        if (
            access.root is not api.root
            or access.directory is not api.identities
            or access.space != space.id
            or access.membership != membership.version
        ):
            raise AccessDenied()
        return access

    def verify(self) -> None:
        fresh = self.auth.lookup(self.token)
        if (
            fresh is None
            or fresh.id != self.session.id
            or fresh.principal_id != self.actor
            or fresh.authz_version != self.session.authz_version
        ):
            raise HTTPException(401)
        space = self.directory.space(self.space)
        if (
            self.app.identities is not self.directory
            or self.root.identities is not self.directory
            or self.root.web_auth is not self.auth
            or self.app.web_auth is not self.auth
            or self.app.collaboration is not self.spaces
            or self.root.collaboration is not self.spaces
            or self.spaces.root is not self.root
            or self.spaces.apps.get(self.space) is not self.app
            or self.app.space_id != self.space
            or self.app.space_owner_id != self.actor
            or space.kind != "personal"
            or space.owner_id != self.actor
            or self.directory.principal(self.actor).authz_version != self.session.authz_version
        ):
            raise AccessDenied()
        if self.root_only:
            if self.app is not self.root or self.space != OWNER_SPACE or self.actor != OWNER_ID:
                raise AccessDenied()
            self.directory.require_admin(self.actor)
        self.directory.require_access(self.actor, self.space, manage=True, version=self.membership)
        self.app.sessions.require_generation(self.key, self.generation)

    def manager(self) -> MemoryManager:
        return MemoryManager(
            self.app,
            principal_id=self.actor,
            membership_version=self.membership,
            principal_version=self.session.authz_version,
            guard=self.verify,
        )

    def recall_version(self) -> int | None:
        version = None
        try:
            preference = self.manager().preference()
            if (
                preference.enabled is True
                and type(preference.version) is int
                and preference.version > 0
            ):
                version = preference.version
        except Exception:
            # Optional lookup failures must not turn a normal chat into an implicit opt-in.
            # 无法确认偏好时仍可发言，本次不新增召回。
            version = None
        self.verify()
        return version


def personal_chat(
    app: App, request: Request, session: WebSession, key: str = DEFAULT_SESSION
) -> PersonalAccess | None:
    if app.space_owner_id != session.principal_id or app.collaboration is None:
        return None
    try:
        return PersonalAccess(app, request, session, key=key)
    except (IdentityError, HTTPException, SessionChanged):
        return None


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate field.")
    return value


async def _body(
    request: Request, access: PersonalAccess, *, write: bool
) -> dto.MemoryQuery | dto.MemoryWrite:
    mime = request.headers.getlist("content-type")
    if len(mime) != 1 or mime[0].partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(400)
    raw = await request.body()
    access.verify()
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(obj, dict):
            raise ValueError("Expected an object.")
        if write:
            for key in ("text", "expected", "replacement"):
                part = obj.get(key)
                if isinstance(part, str) and len(part.encode("utf-8")) > 65536:
                    raise HTTPException(413)
            return dto.MemoryWrite.model_validate(obj, strict=True)
        return dto.MemoryQuery.model_validate(obj, strict=True)
    except (ValueError, RecursionError):
        raise HTTPException(400) from None


def _event_matches(access: PersonalAccess, raw: str, external_id: str, *, live: bool) -> bool:
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
    except (TypeError, ValueError, RecursionError):
        return False
    if not isinstance(data, dict):
        return False
    expected = {
        "membership_version": access.membership,
        "principal_version": access.session.authz_version,
        "session_generation": access.generation,
    }
    device = data.get("web_session_id")
    client = data.get("client_request_id")
    return (
        data.get("principal_id") == access.actor
        and isinstance(data.get("text"), str)
        and bool(data["text"].strip())
        and isinstance(client, str)
        and bool(client)
        and external_id == f"web:{access.actor}:{client}"
        and type(device) is int
        and device > 0
        and (not live or device == access.session.id)
        and type(data.get("skip_memory")) is bool
        and data.get("recipient") is None
        and not any(key in data for key in ("forwarded", "voice", "attachments", "reply_to"))
        and all(type(data.get(k)) is int and data[k] == v for k, v in expected.items())
    )


def verified_runs(access: PersonalAccess, run_ids: set[str], *, live: bool = False) -> set[str]:
    """Require every originating event. A run name or a nearby turn is not a proof.

    按运行批量核验全部原始消息，不能靠时间相近或同名猜测归属。
    """
    if not run_ids:
        return set()
    rows = access.app.db.query(
        """SELECT r.id, e.id AS event_id, e.source, e.kind, e.trust, e.session_key,
                  e.payload, e.external_id, e.attempts, e.done_at, e.status, e.lease_owner,
                  e.lease_expires_at, j.type AS id_type
           FROM runs r JOIN json_each(r.event_ids) j LEFT JOIN events e ON e.id=j.value
           WHERE r.id IN (SELECT value FROM json_each(?)) AND r.session_key=?
             AND r.trigger='message' AND r.profile='full' AND r.status=?
             AND json_type(r.event_ids)='array'
             AND json_array_length(r.event_ids) BETWEEN 1 AND 64""",
        (json.dumps(sorted(run_ids)), access.key, "running" if live else "completed"),
    )
    valid = set()
    invalid = set()
    seen = set()
    leases: dict[str, str] = {}
    for row in rows:
        pair = row["id"], row["event_id"]
        if (
            row["id_type"] != "integer"
            or pair in seen
            or row["session_key"] != access.key
            or (row["source"], row["kind"], row["trust"]) != ("web", "message", "owner")
            or (
                live
                and (
                    row["status"] != "leased"
                    or row["attempts"] != 1
                    or row["done_at"] is not None
                    or not row["lease_owner"]
                    or leases.setdefault(row["id"], row["lease_owner"]) != row["lease_owner"]
                    or (row["lease_expires_at"] or 0) <= access.app.clock.now()
                )
            )
            or not _event_matches(access, row["payload"], row["external_id"], live=live)
        ):
            invalid.add(row["id"])
        else:
            valid.add(row["id"])
        seen.add(pair)
    return valid - invalid


def _sources(access: PersonalAccess, ids: set[int], text: str | None = None) -> set[int]:
    """Verify an exact selection on creation. Recheck the original association on display.

    保存时校验所选原文，展示时批量复核原关联。不能确认就省略定位入口。
    """
    if not ids:
        return set()
    rows = access.app.db.query(
        """SELECT t.id, e.payload, e.external_id, o.run_id
           FROM transcript t
           LEFT JOIN events e ON t.direction='in' AND e.source='web'
             AND e.external_id='web:'||?||':'||json_extract(t.meta,'$.client_request_id')
             AND e.kind='message' AND e.trust='owner' AND e.session_key=?
             AND json_valid(e.payload)
             AND json_extract(e.payload,'$.text')=t.text
           LEFT JOIN outbox o ON t.direction='out' AND t.outbox_id=o.id
             AND o.channel='web' AND o.status='sent' AND o.kind='message' AND o.session_key=?
             AND o.recipient IS NULL AND o.dedupe_key='run:' || o.run_id || ':final'
             AND json_valid(o.payload)
             AND json_extract(o.payload,'$.principal_id')=?
             AND json_type(o.payload,'$.membership_version')='integer'
             AND json_extract(o.payload,'$.membership_version')=?
             AND json_type(o.payload,'$.principal_version')='integer'
             AND json_extract(o.payload,'$.principal_version')=?
             AND json_extract(o.payload,'$.text')=t.text
             AND json_type(o.payload,'$.final_response')='true'
             AND json_type(t.meta,'$.final_response')='true'
             AND json_extract(t.meta,'$.run_id')=o.run_id
           WHERE t.id IN (SELECT value FROM json_each(?)) AND t.kind='message'
             AND t.channel='web' AND (? IS NULL OR instr(t.text,?)>0)
             AND (t.direction='out' OR json_extract(t.meta,'$.principal_id')=?)""",
        (
            access.actor,
            access.key,
            access.key,
            access.actor,
            access.membership,
            access.session.authz_version,
            json.dumps(sorted(ids)),
            text,
            text,
            access.actor,
        ),
    )
    runs = verified_runs(access, {row["run_id"] for row in rows if row["run_id"]})
    return {
        row["id"]
        for row in rows
        if row["run_id"] in runs
        or (
            row["payload"]
            and _event_matches(access, row["payload"], row["external_id"], live=False)
        )
    }


def _project(access: PersonalAccess, value: dto.MemoryDetail | dto.MemoryPage) -> dict[str, Any]:
    if isinstance(value, dto.MemoryDetail) and len(value.text.encode("utf-8")) > 65536:
        raise ValueError("Oversized note.")
    items = value.items if isinstance(value, dto.MemoryPage) else [value]
    visible = _sources(access, {it.source.turn_id for it in items if it.source.turn_id is not None})
    for item in items:
        if item.source.kind != "chat" or item.source.turn_id not in visible:
            item.source.turn_id = None
    result = value.model_dump(exclude_none=True)
    if isinstance(value, dto.MemoryPage):
        result["next_cursor"] = value.next_cursor
    return result


def receipt_counts(access: PersonalAccess | None, turns: list[Turn]) -> dict[int, dict[str, int]]:
    if access is None:
        return {}
    candidates = [
        t.id
        for t in turns
        if t.direction == "out"
        and t.channel == "web"
        and t.kind == "message"
        and t.meta.get("final_response") is True
    ]
    if not candidates:
        return {}
    try:
        from personal_agent.harness.recall import receipts_for

        receipts = receipts_for(
            access.app, candidates, principal_id=access.actor, guard=access.verify
        )
        result = {
            key: dto.MemoryCount.model_validate(value, strict=True).model_dump()
            for key, value in receipts.items()
            if type(key) is int and key in candidates
        }
        access.verify()
        return result
    except Exception:
        # A missing or malformed proof cannot add a badge or hide the ordinary transcript.
        # 缺少可靠凭据时不显示标记，不影响原有对话。
        return {}


def _preference(pref: Preference) -> dict[str, Any]:
    return dto.MemoryPreference(enabled=pref.enabled, version=pref.version).model_dump()


def _ref(value: dto.MemoryRef) -> Ref:
    return Ref(id=value.id, generation=value.generation, revision=value.revision)


def _query(access: PersonalAccess, query: dto.MemoryQuery) -> dict[str, Any]:
    data = query.root
    if isinstance(data, dto.MemoryReceiptRequest):
        from personal_agent.harness.recall import receipts_for

        receipts = receipts_for(
            access.app, [data.turn_id], principal_id=access.actor, guard=access.verify, detail=True
        )
        if list(receipts) != [data.turn_id] or type(next(iter(receipts))) is not int:
            raise ManagementError("not_found")
        return dto.MemoryReceipt.model_validate(receipts[data.turn_id], strict=True).model_dump()
    manager = access.manager()
    if isinstance(data, dto.MemoryList):
        page = dto.MemoryPage.model_validate(
            manager.list_notes(**data.model_dump(exclude={"action"})), strict=True
        )
        if (
            len(page.items) > data.limit
            or len({item.id for item in page.items}) != len(page.items)
            or (page.next_cursor is not None and page.next_cursor in ("", data.cursor))
        ):
            raise ValueError("Mismatched page.")
        return _project(access, page)
    item = dto.MemoryDetail.model_validate(manager.open(_ref(data)), strict=True)
    if _ref(item) != _ref(data):
        raise ManagementError("conflict")
    return _project(access, item)


def _write(access: PersonalAccess, change: dto.MemoryWrite) -> dict[str, Any]:
    manager = access.manager()
    data = change.root
    if isinstance(data, dto.SetMemoryPreference):
        pref = manager.set_preference(enabled=data.enabled, version=data.version)
        if pref.enabled is not data.enabled or pref.version not in (data.version, data.version + 1):
            raise ManagementError("unconfirmed")
        return _preference(pref)
    if isinstance(data, dto.DeleteMemory):
        removed = dto.MemoryRemoved.model_validate(
            manager.delete(_ref(data), confirm=data.confirm), strict=True
        )
        if _ref(removed) != _ref(data):
            raise ManagementError("unconfirmed")
        return removed.model_dump()
    if isinstance(data, dto.CreateMemory):
        source = None
        if data.source and _sources(access, {data.source.turn_id}, data.text):
            source = {"turn_id": data.source.turn_id}
        created = manager.create(
            title=data.title, text=data.text, request_id=data.request_id, source=source
        )
        item = dto.MemoryDetail.model_validate(created, strict=True)
        if (
            item.title != data.title
            or item.text != data.text
            or (item.source.turn_id is not None and source != {"turn_id": item.source.turn_id})
        ):
            raise ManagementError("unconfirmed")
    elif isinstance(data, dto.CorrectMemory):
        corrected = manager.correct(
            _ref(data),
            line_start=data.line_start,
            line_end=data.line_end,
            expected=data.expected,
            replacement=data.replacement,
        )
        item = dto.MemoryDetail.model_validate(corrected, strict=True)
        if (
            item.id != data.id
            or item.generation != data.generation
            or item.revision <= data.revision
        ):
            raise ManagementError("unconfirmed")
    else:
        changed = manager.pause(_ref(data), paused=data.paused)
        item = dto.MemoryDetail.model_validate(changed, strict=True)
        if (
            item.id != data.id
            or item.paused != data.paused
            or item.generation not in (data.generation, data.generation + 1)
            or item.revision != data.revision
        ):
            raise ManagementError("unconfirmed")
    return _project(access, item)


async def serve(
    api: V3Api, request: Request, operation: Literal["status", "query", "write"]
) -> Response:
    writing = False
    receipt = False
    try:
        access = PersonalAccess.for_route(api, request)
        try:
            if operation == "status":
                result = _preference(access.manager().preference())
            else:
                data = await _body(request, access, write=operation == "write")
                access.verify()
                if isinstance(data, dto.MemoryWrite):
                    writing = True
                    result = _write(access, data)
                else:
                    receipt = isinstance(data.root, dto.MemoryReceiptRequest)
                    result = _query(access, data)
        finally:
            access.verify()
        return answer(result)
    except Exception as exc:
        if receipt and isinstance(exc, SessionChanged):
            return failure(ManagementError("not_found"))
        return failure(exc, writing=writing)
