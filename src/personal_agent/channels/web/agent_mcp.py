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
from collections.abc import Callable
from functools import wraps
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.types import Receive, Scope, Send

from personal_agent.channels.web import agent_contracts as dto
from personal_agent.channels.web.agents import store_for
from personal_agent.orchestration.models import OrchestrationError
from personal_agent.security.redact import known_secret_values, redact

if TYPE_CHECKING:
    from personal_agent.channels.web.agents import AgentApi

P = ParamSpec("P")
T = TypeVar("T")


class WorkerMCP:
    def __init__(self, api: AgentApi) -> None:
        self.api = api

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        app, agent = self.api.worker(request)
        store = store_for(app)
        token = request.headers["authorization"][7:]
        revalidate = request.state.v3_revalidate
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

        def checked() -> None:
            revalidate()

        def atomic(function: Callable[P, T]) -> Callable[P, T]:
            @wraps(function)
            def guarded(*args: P.args, **kwargs: P.kwargs) -> T:
                try:
                    with app.db.tx():
                        checked()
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
            checked()
            data = dto.ClaimInput(worker_id=worker_id, task_id=task_id)
            result = store.claim(agent["id"], data.worker_id, task_id=data.task_id)
            changed()
            return result

        @server.tool()
        @atomic
        def task_status(attempt_id: str | None = None) -> dict[str, Any]:
            """Read cancellation, lease, questions and recorded outcome for your own attempt."""
            checked()
            return (
                store.attempt_status(attempt_id, agent["id"])
                if attempt_id
                else store.worker_status(agent["id"])
            )

        @server.tool()
        @atomic
        def heartbeat(attempt_id: str, generation: int, lease_token: str) -> dict[str, Any]:
            """Keep an attempt alive. If the answer says cancel, stop what you are doing."""
            checked()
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
            checked()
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
            checked()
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
            checked()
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
            checked()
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
