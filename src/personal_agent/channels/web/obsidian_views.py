"""A browser's private, explicitly addressed Obsidian operations.

浏览器仅代实例主人对明确选定的来源操作，任何失败都不切换来源或重试。
"""

from __future__ import annotations

import json
from typing import Any, Literal

from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from personal_agent.channels.web import contracts as dto
from personal_agent.channels.web.collaboration import COOKIE, V3Api, answer, check_page
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, IdentityError
from personal_agent.obsidian import cloud

Operation = Literal["status", "query", "write"]

_STATUS = {
    "invalid_request": 400,
    "unsafe": 400,
    "unsupported": 400,
    "not_signed_in": 401,
    "forbidden": 403,
    "not_found": 404,
    "disabled": 409,
    "unconfigured": 409,
    "incomplete": 409,
    "read_only": 409,
    "conflict": 409,
    "too_large": 413,
    "write_unknown": 500,
    "unavailable": 502,
    "timeout": 504,
}


def _error(code: str) -> Response:
    if code not in _STATUS:
        code = "unavailable"
    return answer({"error": code}, _STATUS[code])


class _Owner:
    """Pin both generations before awaiting the body. Never open a requested child app.

    读取正文前固定身份和成员关系代次，不构造其他空间的应用。
    """

    def __init__(self, api: V3Api, request: Request) -> None:
        self.session = api.session(request)
        if self.session.principal_id != OWNER_ID:
            raise cloud.CloudError("forbidden")
        # Guard already checked the first value. Reject ambiguous origin or framing.
        # 外层已校验首个值。重复的来源或报文头不得触发操作。
        for name in ("host", "origin", "x-pa", "sec-fetch-site", "content-length"):
            if len(request.headers.getlist(name)) > 1:
                raise cloud.CloudError("invalid_request")
        if request.query_params.getlist("space") not in ([], [OWNER_SPACE]):
            raise cloud.CloudError("forbidden")
        if any(key not in ("space", "page_context") for key in request.query_params):
            raise cloud.CloudError("invalid_request")
        self.root = api.root
        self.directory = api.identities
        self.auth = self.root.web_auth
        self.spaces = api.spaces
        self.token = request.cookies[COOKIE]
        self.version = self._membership_version()
        check_page(request, self.session, OWNER_SPACE, self.version)

    def _membership_version(self) -> int:
        if (
            self.root.web_auth is not self.auth
            or self.root.identities is not self.directory
            or self.root.collaboration is not self.spaces
            or self.spaces.root is not self.root
            or self.root.space_id != OWNER_SPACE
            or self.root.space_owner_id != OWNER_ID
        ):
            raise cloud.CloudError("forbidden")
        owner = self.directory.require_admin(OWNER_ID)
        space = self.directory.space(OWNER_SPACE)
        if (
            owner.authz_version != self.session.authz_version
            or space.kind != "personal"
            or space.owner_id != OWNER_ID
        ):
            raise cloud.CloudError("forbidden")
        return self.directory.require_access(OWNER_ID, OWNER_SPACE, manage=True).version

    def verify(self) -> None:
        current = self.auth.lookup(self.token)
        if (
            current is None
            or current.id != self.session.id
            or current.principal_id != OWNER_ID
            or current.authz_version != self.session.authz_version
        ):
            raise HTTPException(401)
        if self._membership_version() != self.version:
            raise cloud.CloudError("forbidden")

    def guard(self) -> bool:
        # Passed into the adapter for its last check just before each irreversible operation.
        # 交给适配器，在不可逆操作前最后复查一次。
        try:
            self.verify()
        except Exception:
            return False
        return True


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated JSON field.")
    return fields


async def _body(
    request: Request, owner: _Owner, *, write: bool
) -> dto.ObsidianQuery | dto.ObsidianWrite:
    types = request.headers.getlist("content-type")
    if len(types) != 1 or types[0].partition(";")[0].strip().lower() != "application/json":
        raise cloud.CloudError("invalid_request")
    raw = await request.body()
    owner.verify()
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        if not isinstance(data, dict):
            raise ValueError("Missing JSON object.")
        text = data.get("text")
        if write and isinstance(text, str) and len(text.encode("utf-8")) > cloud.MAX_WRITE_BYTES:
            raise cloud.CloudError("too_large")
        if write:
            change = dto.ObsidianWrite.model_validate(data, strict=True)
            change.path = cloud.validate_path(change.path)
            return change
        query = dto.ObsidianQuery.model_validate(data, strict=True)
        query.path = cloud.validate_path(
            query.path, folder=query.action not in ("read", "backlinks")
        )
        return query
    except (ValueError, RecursionError):
        raise cloud.CloudError("invalid_request") from None


def _response_path(path: str, *, folder: bool = False) -> None:
    try:
        if not path:
            raise ValueError("Missing path.")
        cloud.validate_path(path, folder=folder)
    except cloud.CloudError:
        raise ValueError("Unsafe response path.") from None


def _query_result(data: dto.ObsidianQuery, value: dict[str, Any]) -> dict[str, Any]:
    result = dto.ObsidianQueryResult.model_validate(value, strict=True).root
    if (result.source, result.action) != (data.source, data.action):
        raise ValueError("Mismatched response.")
    if isinstance(result, dto.ObsidianNote):
        if data.action == "read" and result.path != data.path:
            raise ValueError("Mismatched note.")
        _response_path(result.path)
        for path in (*result.links, *result.backlinks):
            _response_path(path)
        if (
            result.truncated
            or not result.writable
            or not result.rev.strip()
            or not result.rev.isprintable()
        ):
            result.writable = False
            result.rev = ""
    if isinstance(result, dto.ObsidianPage):
        if len(result.items) > data.limit or (
            result.next_offset is not None
            and (result.next_offset <= data.offset or not result.truncated)
        ):
            raise ValueError("Invalid page.")
        for item in result.items:
            if not isinstance(item, dto.ObsidianTag):
                _response_path(item.path, folder=item.kind == "folder")
    return result.model_dump(exclude_unset=True)


async def serve(api: V3Api, request: Request, operation: Operation) -> Response:
    sent = False
    try:
        owner = _Owner(api, request)
        if operation == "status":
            info = cloud.CloudVault(owner.root).status()
            owner.verify()
            status = dto.ObsidianStatus.model_validate(info)
            if {entry.source for entry in status.sources} != {"local", "remote"}:
                return _error("unavailable")
            return answer(status.model_dump())

        data = await _body(request, owner, write=operation == "write")
        vault = cloud.CloudVault(owner.root)
        owner.verify()
        try:
            if isinstance(data, dto.ObsidianWrite):
                sent = True
                value = await vault.write(**data.model_dump(), guard=owner.guard)
            else:
                value = await vault.query(**data.model_dump(), guard=owner.guard)
        except cloud.CloudError as exc:
            # A note or gateway denial must not reset a still-authorized browser's workspace.
            # 单篇笔记或网关拒绝访问时，保留仍有权限的工作台。下方身份复核优先。
            if exc.code == "forbidden":
                return _error("unsafe")
            raise
        finally:
            # Drop even a successful upstream reply if the browser lost authorization.
            # 等待期间若授权失效，即使上游成功也不得向旧会话返回内容。
            owner.verify()
        if isinstance(data, dto.ObsidianWrite):
            receipt = dto.ObsidianReceipt.model_validate(value)
            if (receipt.source, receipt.action, receipt.path) != (
                data.source,
                data.action,
                data.path,
            ) or receipt.created != (data.action == "create"):
                return _error("write_unknown")
            return answer(receipt.model_dump())
        return answer(_query_result(data, value))
    except HTTPException as exc:
        if exc.status_code == 401:
            return _error("not_signed_in")
        if exc.status_code == 413:
            return _error("too_large")
        return _error("write_unknown" if sent else "unavailable")
    except IdentityError:
        return _error("forbidden")
    except cloud.CloudError as exc:
        return _error(exc.code)
    except Exception:
        # Never propagate remote details, request input, paths or validation context.
        # 不回传或记录远端详情、输入、路径或校验上下文。
        return _error("write_unknown" if sent else "unavailable")
