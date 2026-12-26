"""Build V3 routes and their public schema from the same static contracts.

Generating the schema never constructs an App, opens a database, or reads a credential.
The live schema endpoint is authenticated by V3Api like other account-scoped endpoints.

用同样的静态契约，构建 V3 的路由和它们的公开 schema。

生成 schema 时，从不构造 App、不打开数据库、不读取任何凭据。实时的 schema 端点，和其他账号范围的端点
一样，由 V3Api 认证。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from functools import lru_cache
from typing import Any

from fastapi import APIRouter
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from personal_agent import __version__
from personal_agent.channels.web.contracts import ROUTES, ErrorResponse, RouteContract
from personal_agent.collaboration.models import OWNER_SPACE

VAULT_QUERIES = {
    "vault_notes": ("folder", "q", "tag", "kind", "status"),
    "vault_note": ("path",),
    "vault_history": ("path",),
}

Endpoint = Callable[[Request], Awaitable[Response]]
Resolver = Callable[[str], Endpoint]


def _extra(contract: RouteContract) -> dict[str, Any]:
    parameters: list[dict[str, Any]] = []
    for name, converter in re.findall(r"\{([a-z_]+)(?::([a-z]+))?\}", contract.path):
        schema: dict[str, Any] = {"type": "integer" if converter == "int" else "string"}
        if name == "action":
            schema["enum"] = ["status", "admit", "observe", "complete", "cleanup"]
        parameters.append({"name": name, "in": "path", "required": True, "schema": schema})
    if contract.authority == "owner":
        parameters.append(
            {
                "name": "space",
                "in": "query",
                "required": False,
                "description": "Only the instance owner's personal space. Required with page_context.",
                "schema": {"type": "string", "const": OWNER_SPACE},
            }
        )
    if contract.authority in ("space", "personal", "session"):
        description = {
            "personal": "The caller's own personal space from the same page as page_context.",
            "session": "Original page's space. Required with page_context.",
            "space": "An accessible space ID. Defaults to the caller's personal space unless page_context is present.",
        }[contract.authority]
        parameters.append(
            {
                "name": "space",
                "in": "query",
                "required": contract.authority == "personal",
                "description": description,
                "schema": {"type": "string"},
            }
        )
    if contract.authority not in ("node", "public"):
        parameters.append(
            {
                "name": "page_context",
                "in": "query",
                "required": contract.authority == "personal",
                "description": "Use with the original space from /api/v3/me or /api/session. A session cookie is still required.",
                "schema": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
            }
        )
    if contract.handler == "me":
        parameters.append(
            {
                "name": "switch_to",
                "in": "query",
                "required": False,
                "description": "Select a new space using the original space and page_context.",
                "schema": {"type": "string"},
            }
        )
    if contract.handler == "logs":
        parameters.append(
            {
                "name": "after",
                "in": "query",
                "schema": {"type": "integer", "minimum": -1, "maximum": 2**63 - 1, "default": -1},
            }
        )
    if contract.handler == "knowledge" and contract.method == "GET":
        parameters.append(
            {"name": "q", "in": "query", "schema": {"type": "string", "maxLength": 200}}
        )
    if contract.handler == "knowledge_history":
        parameters.append(
            {"name": "path", "in": "query", "required": True, "schema": {"type": "string"}}
        )
    if contract.method == "GET":
        for name in VAULT_QUERIES.get(contract.handler, ()):
            parameters.append(
                {
                    "name": name,
                    "in": "query",
                    "required": name == "path",
                    "schema": {"type": "string", "maxLength": 300},
                }
            )
    if contract.method == "POST" and contract.authority != "node":
        parameters.append(
            {
                "name": "X-PA",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "const": "1"},
            }
        )
    extra: dict[str, Any] = {
        "parameters": parameters,
        "security": []
        if contract.authority == "public"
        else [{"nodeBearer" if contract.authority == "node" else "browserSession": []}],
    }
    if contract.request is not None:
        extra["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {"$ref": f"#/components/schemas/{contract.request.__name__}"}
                }
            },
        }
    return extra


def router(resolve: Resolver) -> APIRouter:
    result = APIRouter(prefix="/api/v3")
    for contract in ROUTES:
        errors: tuple[int, ...] = (400, 401, 403, 404, 409, 413, 429, 500)
        if contract.authority == "personal" or contract.handler == "mcp_status":
            errors += (502,)
        elif contract.authority == "owner":
            errors += (502, 504)
        result.add_api_route(
            contract.path,
            resolve(contract.handler),
            methods=[contract.method],
            operation_id=f"v3_{contract.handler}_{contract.method.lower()}",
            response_class=JSONResponse,
            response_model=contract.response,
            status_code=contract.status,
            responses={code: {"model": ErrorResponse} for code in errors},
            openapi_extra=_extra(contract),
        )
        if contract.method == "GET":
            # Starlette's original GET routes also accepted HEAD. Keep that wire behavior
            # without advertising a second operation or generating duplicate operation IDs.
            # Starlette 原来的 GET 路由也接受 HEAD。保留这个线路上的行为，但不对外多宣告一个操作，也
            # 不生成重复的操作 ID。
            result.add_api_route(
                contract.path,
                resolve(contract.handler),
                methods=["HEAD"],
                response_model=contract.response,
                include_in_schema=False,
            )
    return result


async def _schema_only_endpoint(request: Request) -> Response:
    raise RuntimeError("Schema-only endpoints must never serve requests.")


@lru_cache(maxsize=1)
def document() -> dict[str, Any]:
    """Exportable OpenAPI 3.1, with no instance-specific data or live side effects.

    可导出的 OpenAPI 3.1，不含任何实例相关的数据，也没有实际的副作用。
    """
    schema = get_openapi(
        title="Qixu V3 API",
        version=__version__,
        description=(
            "Authenticated collaboration and durable execution. Browser writes also require "
            "an allowed Origin and X-PA: 1. Bodies are strictly validated only after authentication; "
            "the session and membership are checked again after the body is read. "
            "All responses are private and must not be cached persistently."
        ),
        routes=router(lambda _name: _schema_only_endpoint).routes,
    )
    # FastAPI inherits a different HTTP 413 phrase on Python 3.12 and 3.13.
    # 只统一导出契约的说明，保持响应行为与生成物字段顺序不变。
    for path in schema["paths"].values():
        for operation in path.values():
            if isinstance(operation, dict) and "413" in operation.get("responses", {}):
                operation["responses"]["413"]["description"] = "Content Too Large"
    components = schema.setdefault("components", {})
    schemas = components.setdefault("schemas", {})
    models: set[type[BaseModel]] = {c.request for c in ROUTES if c.request is not None}
    for model in sorted(models, key=lambda m: m.__name__):
        definition = model.model_json_schema(ref_template="#/components/schemas/{model}")
        schemas.update(definition.pop("$defs", {}))
        schemas[model.__name__] = definition
    components["securitySchemes"] = {
        "browserSession": {"type": "apiKey", "in": "cookie", "name": "pa_session"},
        "nodeBearer": {
            "type": "http",
            "scheme": "bearer",
            "description": "A registered node credential; it is not a browser or administrator session.",
        },
    }
    return schema
