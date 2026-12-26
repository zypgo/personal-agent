"""The standard MCP transport around the same scoped worker operations as HTTP.

Each HTTP request uses a stateless SDK session. Authentication and tenant selection happen
before SDK parsing, and every tool revalidates authorization after that asynchronous boundary.
There is no protocol session capable of retaining another agent's credentials or workspace.

标准的 MCP 传输，包着和 HTTP 相同的、限定范围的 worker 操作。

每个 HTTP 请求用一个无状态的 SDK 会话。认证和租户选择，发生在 SDK 解析之前；每个工具在跨过那道异步边
界之后，会再校验一遍授权。不存在能够保留别的 agent 的凭据或工作区的协议会话。
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.inbound import (
    MCP_METHOD_HEADER,
    MCP_NAME_HEADER,
    MCP_PROTOCOL_VERSION_HEADER,
    decode_header_value,
    find_duplicated_routing_header,
)
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY, PROTOCOL_VERSION_META_KEY
from mcp_types.jsonrpc import HEADER_MISMATCH, INVALID_PARAMS, INVALID_REQUEST, PARSE_ERROR
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS
from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import JSONResponse, Response
from starlette.types import Message, Receive, Scope, Send

from personal_agent.channels.web import agent_contracts as dto
from personal_agent.channels.web.agents import store_for
from personal_agent.orchestration.models import OrchestrationError
from personal_agent.security.redact import known_secret_values, redact

if TYPE_CHECKING:
    from personal_agent.channels.web.agents import AgentApi

P = ParamSpec("P")
T = TypeVar("T")


def _protocol_error(request: Request, body: bytes) -> Response | None:
    """Keep a per-request envelope out of the SDK's header-selected handshake path.

    SDK 先按版本头选择传输，带有现代协议声明的请求不能由旧握手路径执行。
    """
    request_id: str | int | None = None
    duplicate = False

    def unique(entries: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal duplicate
        obj = dict(entries)
        duplicate |= len(obj) != len(entries)
        return obj

    def reject(code: int, message: str) -> Response:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}},
            status_code=400,
            headers={"Cache-Control": "no-store"},
        )

    try:
        obj = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return reject(PARSE_ERROR, "Parse error")
    if duplicate:
        return reject(INVALID_REQUEST, "Ambiguous JSON-RPC request.")
    if not isinstance(obj, dict) or not isinstance(obj.get("method"), str):
        return None  # Let the SDK handle an invalid JSON-RPC message. / 由 SDK 处理无效消息。
    key = obj.get("id")
    if type(key) is int or (isinstance(key, str) and key.isprintable()):
        request_id = key
    headers = request.headers
    params = obj.get("params")
    params = params if isinstance(params, dict) else {}
    version = headers.get(MCP_PROTOCOL_VERSION_HEADER)
    metadata = params.get("_meta")
    meta = metadata if isinstance(metadata, dict) else {}
    # A regular legacy _meta with a progress token is legal, as is a headerless initialize.
    # 旧式 _meta 可单独带进度令牌，initialize 也可以没有协议头。
    envelope = any(
        field in meta
        for field in (PROTOCOL_VERSION_META_KEY, CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY)
    )
    if (
        find_duplicated_routing_header(headers.items()) is not None
        or (MCP_METHOD_HEADER in headers and headers[MCP_METHOD_HEADER] != obj["method"])
        or (
            MCP_NAME_HEADER in headers
            and decode_header_value(headers[MCP_NAME_HEADER]) != params.get("name")
        )
        or (
            envelope
            and (
                not version
                or version in HANDSHAKE_PROTOCOL_VERSIONS
                or version != meta.get(PROTOCOL_VERSION_META_KEY)
            )
        )
    ):
        return reject(HEADER_MISMATCH, "MCP routing headers do not match the message.")
    if envelope and not isinstance(meta.get(CLIENT_CAPABILITIES_META_KEY), dict):
        return reject(INVALID_PARAMS, "Invalid MCP client capabilities.")
    # Matched unknown versions must still reach SDK negotiation, including supportedVersions.
    # 一致但未知的版本仍交给 SDK 协商，保留所支持的版本列表。
    return None


def _once(body: bytes, receive: Receive) -> Receive:
    pending = True

    async def read() -> Message:
        nonlocal pending
        if pending:
            pending = False
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    return read


class WorkerMCP:
    def __init__(self, api: AgentApi) -> None:
        self.api = api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        app, agent = self.api.worker(request)
        store = store_for(app)
        token = request.headers["authorization"][7:]
        revalidate = request.state.v3_revalidate
        if request.method == "POST":
            # Guard bounds the original stream even without Content-Length. Hand the SDK
            # those exact bytes once, retaining the underlying disconnect channel.
            # 外层 Guard 也限制无长度声明的请求。原字节只向 SDK 交付一次，断开信号仍可传递。
            try:
                body = await request.body()
            except ClientDisconnect:
                await Response(status_code=400)(scope, receive, send)
                return
            if (error := _protocol_error(request, body)) is not None:
                await error(scope, receive, send)
                return
            receive = _once(body, receive)
        server = MCPServer(
            "Qixu task connector",
            instructions=(
                "Claim a task you have been given before you start on it. Reuse the same worker_id "
                "when you retry the same turn, and use a new one only for a new turn. Keep "
                "attempt_id, generation and lease_token to yourself, heartbeat at least every 60 "
                "seconds, and stop if desired_state turns to cancel or the lease can't be renewed. "
                "Hand the result in once, as plain text, short, the answer first (files only if the "
                "task is about files); the owner looks at it before anything that depends on it "
                "can start. If you can't tell whether something finished, say so with "
                "report_uncertainty instead of running it again."
            ),
        )

        def atomic(function: Callable[P, T]) -> Callable[P, T]:
            @wraps(function)
            def guarded(*args: P.args, **kwargs: P.kwargs) -> T:
                try:
                    with app.db.tx():
                        revalidate()
                        return function(*args, **kwargs)
                except ValidationError:
                    raise ToolError("Invalid worker arguments.") from None
                except HTTPException:
                    raise ToolError("Agent authorization failed.") from None
                except OrchestrationError as exc:
                    raise ToolError(str(exc)) from None

            return guarded

        def changed() -> None:
            self.api.changed(app)

        @server.tool()
        @atomic
        def claim_task(worker_id: str, task_id: str | None = None) -> dict[str, Any]:
            """Claim one eligible task, or recover the original receipt using the same worker_id."""
            data = dto.ClaimInput(worker_id=worker_id, task_id=task_id)
            result = store.claim(agent["id"], data.worker_id, task_id=data.task_id)
            changed()
            return result

        @server.tool()
        @atomic
        def task_status(attempt_id: str | None = None) -> dict[str, Any]:
            """Read cancellation, lease, questions and recorded outcome for your own attempt."""
            return (
                store.attempt_status(attempt_id, agent["id"])
                if attempt_id
                else store.worker_status(agent["id"])
            )

        @server.tool()
        @atomic
        def heartbeat(attempt_id: str, generation: int, lease_token: str) -> dict[str, Any]:
            """Keep an attempt alive. If the answer says cancel, stop what you are doing."""
            data = dto.HeartbeatInput(generation=generation, lease_token=lease_token)
            return store.heartbeat(attempt_id, agent["id"], **data.model_dump())

        @server.tool()
        @atomic
        def report_progress(
            attempt_id: str,
            generation: int,
            lease_token: str,
            sequence: int,
            text: str,
        ) -> dict[str, Any]:
            """Say briefly how it is going. Number the updates upward, and reuse the number if you retry."""
            data = dto.EventInput(
                generation=generation, lease_token=lease_token, sequence=sequence, text=text
            )
            result = store.report_event(
                attempt_id,
                agent["id"],
                generation=data.generation,
                lease_token=data.lease_token,
                sequence=data.sequence,
                event_type="progress",
                data={"text": redact(data.text, (token, *known_secret_values()))},
            )
            changed()
            return result

        @server.tool()
        @atomic
        def submit_result(
            attempt_id: str,
            generation: int,
            lease_token: str,
            text: str,
            status: str = "succeeded",
            artifacts: list[dto.FileInput] | None = None,
        ) -> dict[str, Any]:
            """Hand in the final result: text, and files only if the task is about files. The owner reviews it afterwards."""
            data = dto.ResultInput.model_validate(
                {
                    "generation": generation,
                    "lease_token": lease_token,
                    "status": status,
                    "text": text,
                    "artifacts": artifacts or [],
                }
            )
            result = self.api.report_result(app, agent, attempt_id, data, token)
            changed()
            return result

        @server.tool()
        @atomic
        def report_uncertainty(
            attempt_id: str,
            generation: int,
            lease_token: str,
            reason: str,
        ) -> dict[str, Any]:
            """Say so when you cannot tell how your own run ended or whether it stopped, instead of running it again."""
            data = dto.UncertainInput(generation=generation, lease_token=lease_token, reason=reason)
            result = store.mark_uncertain(
                attempt_id,
                agent["id"],
                generation=data.generation,
                lease_token=data.lease_token,
                reason=redact(data.reason, (token, *known_secret_values())),
            )
            changed()
            return result

        @server.tool()
        @atomic
        def fetch_artifact(attempt_id: str, artifact_id: str) -> dict[str, Any]:
            """Fetch a file from an accepted direct dependency of your current live attempt."""
            if not store.allowed_artifact(attempt_id, agent["id"], artifact_id):
                return {"error": "File unavailable to this attempt."}
            record = app.db.one("SELECT * FROM orchestration_artifacts WHERE id=?", (artifact_id,))
            if record is None:
                return {"error": "File unavailable."}
            return {
                "id": artifact_id,
                "name": record["name"],
                "mime": record["mime"],
                "sha256": record["sha256"],
                "size": record["size"],
                "content_base64": base64.b64encode(record["content"]).decode(),
            }

        @server.tool()
        @atomic
        def ask_question(
            attempt_id: str,
            generation: int,
            lease_token: str,
            request_id: str,
            text: str,
            choices: list[str] | None = None,
        ) -> dict[str, Any]:
            """Ask whoever gave you the task for what you need to go on."""
            data = dto.QuestionInput(
                generation=generation,
                lease_token=lease_token,
                request_id=request_id,
                text=text,
                choices=choices or [],
            )
            result = store.ask_question(
                attempt_id,
                agent["id"],
                generation=data.generation,
                lease_token=data.lease_token,
                question_id=data.request_id,
                text=redact(data.text, (token, *known_secret_values())),
                choices=[
                    redact(choice, (token, *known_secret_values())) for choice in data.choices
                ],
            )
            changed()
            return result

        # Host/Origin protection already ran in the outer Guard. Reusing its exact validated
        # values keeps the SDK's second check enabled without guessing a proxy's public port.
        # Host/Origin 的保护已经在外层 Guard 里跑过了。直接复用它校验过的值，就能让 SDK 的第二道检查
        # 保持开启，又不用去猜代理的公开端口。
        transport = server.streamable_http_app(
            streamable_http_path=request.url.path,
            json_response=True,
            stateless_http=True,
            max_request_body_size=16 * 1024 * 1024,
            transport_security=TransportSecuritySettings(
                allowed_hosts=[request.headers["host"]],
                allowed_origins=[request.headers["origin"]] if "origin" in request.headers else [],
            ),
        )
        async with transport.router.lifespan_context(transport):
            await transport(scope, receive, send)
