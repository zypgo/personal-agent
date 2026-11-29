"""The MCP tasks extension (`io.modelcontextprotocol/tasks`, SEP-2663): long-running tool calls.

A server that finds a tool call will take a while may answer it with a task handle instead of a
result. The client then asks `tasks/get` until the task is done, answers anything the server needs
meanwhile (`tasks/update`), and can give up with `tasks/cancel`. The SDK carries the wire types of
the older, incompatible design only, so the extension is built here against the specification.

What this module does:

* A call that turns into a task is followed for up to `wait_s`. A task that finishes in that time
  gives the model its ordinary result, as if the call had been quick.
* A task that is still going at that point is not abandoned or waited for: the model gets its id
  and can ask again (`mcp_hub` tool, action `task`), cancel it, or carry on with something else. The id
  is all the state there is, so a restart loses nothing.
* What a task asks of the owner (`input_required`) goes through the same handlers as any other
  request a server makes, not around them.

MCP tasks 扩展（`io.modelcontextprotocol/tasks`，SEP-2663）：耗时很长的工具调用。

服务器发现一次工具调用要花一阵子时，可以不给结果，而是回一个任务句柄。客户端然后用 `tasks/get` 去问，
直到任务结束；期间服务器需要什么就回答（`tasks/update`）；也可以用 `tasks/cancel` 放弃。SDK 里只带着旧
的、不兼容的那一版设计的线路类型，所以这个扩展按规范在这里自己实现。

这个模块做的事：

* 变成任务的调用，最多跟进 `wait_s`。在这段时间里完成的任务，给模型的是普通结果，就像这次调用很快一样。
* 到那时还没结束的任务，既不放弃、也不干等：模型拿到它的 id，之后可以再问（`mcp_hub` 工具，action 为
  `task`）、取消它，或者先去做别的。id 就是全部状态，所以重启也不会丢东西。
* 任务向主人要的东西（`input_required`），和服务器提的其他请求走同样的处理函数，不绕开它们。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from mcp.client.extension import ClaimContext, ClientExtension, ResultClaim
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CallToolResult,
    EmptyResult,
    ErrorData,
    InputRequests,
    InputResponses,
    Request,
    RequestParams,
    Result,
    TextContent,
)
from pydantic import ValidationError

if TYPE_CHECKING:
    from mcp.client.session import ClientSession

log = logging.getLogger(__name__)

TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
"""The label a client and a server declare to say they both speak this extension."""

TaskStatus = Literal["working", "input_required", "completed", "cancelled", "failed"]
TERMINAL: frozenset[str] = frozenset({"completed", "cancelled", "failed"})

MIN_POLL_S = 0.05
MAX_POLL_S = 10.0
DEFAULT_POLL_S = 2.0
MAX_STATUS_MESSAGE = 400
_TASK_ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")


class ProductResult(CallToolResult):
    """A result this client wrote itself (a task still running, a task it had to cancel). Unlike a
    result that came over the wire, its text is not the server's, so it is not fenced as outside
    content. The type cannot be produced by parsing what a server sent.

    这个客户端自己写的结果（一个仍在运行的任务，一个它不得不取消的任务）。和从线路上来的结果不同，它
    的文字不是服务器的，所以不会被当作外部内容围起来。这个类型没法通过解析服务器发来的东西得到。
    """


# ---- the wire shapes ---------------------------------------------------------------------------
# ---- 线路上的形状 ----
class CreateTaskResult(Result):
    """What a server answers a call with, instead of its result."""

    result_type: Literal["task"] = "task"
    task_id: str
    status: TaskStatus = "working"
    status_message: str | None = None
    created_at: str | None = None
    last_updated_at: str | None = None
    ttl_ms: int | None = None
    poll_interval_ms: int | None = None


class GetTaskResult(Result):
    """A task as `tasks/get` reports it. `result`, `error` and `input_requests` appear with the
    status they belong to."""

    result_type: str | None = "complete"
    task_id: str
    status: TaskStatus
    status_message: str | None = None
    created_at: str | None = None
    last_updated_at: str | None = None
    ttl_ms: int | None = None
    poll_interval_ms: int | None = None
    input_requests: InputRequests | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class TaskIdParams(RequestParams):
    task_id: str


class UpdateTaskParams(RequestParams):
    task_id: str
    input_responses: InputResponses


class GetTaskRequest(Request[TaskIdParams, Literal["tasks/get"]]):
    method: Literal["tasks/get"] = "tasks/get"
    params: TaskIdParams
    name_param = "taskId"


class UpdateTaskRequest(Request[UpdateTaskParams, Literal["tasks/update"]]):
    method: Literal["tasks/update"] = "tasks/update"
    params: UpdateTaskParams
    name_param = "taskId"


class CancelTaskRequest(Request[TaskIdParams, Literal["tasks/cancel"]]):
    method: Literal["tasks/cancel"] = "tasks/cancel"
    params: TaskIdParams
    name_param = "taskId"


# ---- talking to the server -----------------------------------------------------------------------
# ---- 和服务器交谈 ----
async def fetch_task(session: ClientSession, task_id: str) -> GetTaskResult:
    return await session.send_request(
        GetTaskRequest(params=TaskIdParams(task_id=task_id)), GetTaskResult
    )


async def cancel_task(session: ClientSession, task_id: str) -> None:
    await session.send_request(CancelTaskRequest(params=TaskIdParams(task_id=task_id)), EmptyResult)


async def _update_task(session: ClientSession, task_id: str, responses: InputResponses) -> None:
    await session.send_request(
        UpdateTaskRequest(params=UpdateTaskParams(task_id=task_id, input_responses=responses)),
        EmptyResult,
    )


def poll_delay(task: GetTaskResult) -> float:
    """How long to wait before asking again: what the server suggests, kept within sane bounds.

    再问之前等多久：服务器建议的值，限制在合理范围内。
    """
    hint = task.poll_interval_ms
    seconds = DEFAULT_POLL_S if hint is None else hint / 1000
    return min(MAX_POLL_S, max(MIN_POLL_S, seconds))


@dataclass(frozen=True)
class Pending:
    """A task that was still running when the call stopped waiting for it."""

    server: str
    task_id: str
    tool: str
    status: str
    message: str


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())[:MAX_STATUS_MESSAGE]


def pending_text(pending: Pending) -> str:
    """What the model is told about a task that is still going. Only what this client knows for
    sure goes in: the server's own words about the task (its status message) are not repeated here.

    告诉模型的、关于一个仍在进行的任务的话。只写这个客户端确定知道的：服务器自己对这个任务说的话
    （它的状态消息）不在这里重复。
    """
    what = f"{pending.server}/{pending.tool}" if pending.tool else f"A task on {pending.server}"
    return (
        f"{what} is still running on the server as task {pending.task_id} ({pending.status}). "
        "It carries on without us. Ask again with the mcp_hub tool "
        f'(action "task", server "{pending.server}", task_id "{pending.task_id}"), or cancel it '
        'with action "cancel_task". Do not call the tool again to get the same result.'
    )


def valid_task_id(task_id: str) -> bool:
    """A task id is the server's text and ends up in what the model reads: plain characters only.

    任务 id 是服务器的文字，最后会出现在模型读到的内容里：只允许普通字符。
    """
    return bool(_TASK_ID.match(task_id))


def _failure(error: dict[str, Any] | None, fallback: str) -> str:
    message = _one_line(str((error or {}).get("message") or "")) or fallback
    code = (error or {}).get("code")
    return f"{message} (code {code})" if code is not None else message


async def follow(
    session: ClientSession,
    task_id: str,
    *,
    server: str,
    tool: str,
    wait_s: float,
    on_pending: Callable[[Pending], None] | None = None,
) -> CallToolResult:
    """Ask about a task until it is finished or `wait_s` has passed; answer what it asks.

    Returns the tool's own result when it completed. A task that failed or was cancelled comes
    back as an error result (a task failing is a failure of the call, and says so); a task still
    running comes back as a result that names it. The time spent waiting for the owner to answer a
    question is not counted against `wait_s`.

    问一个任务，直到它结束或者 `wait_s` 过去；它问什么就答什么。

    任务完成时，返回工具自己的结果。失败或被取消的任务，以错误结果的形式返回（任务失败就是这次调用
    失败，并且如实说明）；仍在运行的任务，返回一个点出它的结果。等主人回答一个问题所花的时间，不算
    在 `wait_s` 里。
    """
    if not valid_task_id(task_id):
        return _product(
            "The server gave a task id that cannot be used, so the task was left alone."
        )
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    answered: set[str] = set()
    # The server has made the task durable before it answered, so the first look need not wait.
    # 服务器在回答之前已经把任务持久化了，所以第一次查看不必等。
    current = await fetch_task(session, task_id)
    while True:
        if current.status == "completed":
            return _completed(current)
        if current.status == "failed":
            return _error(f"The task failed: {_failure(current.error, 'no reason was given')}")
        if current.status == "cancelled":
            return _error("The task was cancelled" + _because(current.status_message))
        if current.status == "input_required":
            spent = await _answer_inputs(session, current, answered)
            if spent is None:
                await _try_cancel(session, current.task_id)
                return _error(
                    "The task asked for something that was not given, so it was cancelled."
                )
            deadline += spent
        remaining = deadline - loop.time()
        if remaining <= 0:
            pending = Pending(
                server,
                current.task_id,
                tool,
                current.status,
                "",
            )
            if on_pending is not None:
                on_pending(pending)
            return _product(pending_text(pending))
        await asyncio.sleep(min(poll_delay(current), max(MIN_POLL_S, remaining)))
        current = await fetch_task(session, task_id)


def _because(message: str | None) -> str:
    text = _one_line(message)
    return f": {text}" if text else "."


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(text=text)], is_error=True)


def _product(text: str, *, error: bool = False) -> ProductResult:
    return ProductResult(content=[TextContent(text=text)], is_error=error)


def _completed(task: GetTaskResult) -> CallToolResult:
    """The tool's own result, carried inside a finished task.

    装在已完成任务里的、工具自己的结果。
    """
    try:
        return CallToolResult.model_validate(task.result or {})
    except ValidationError:
        log.warning("a finished MCP task carried a result that is not a tool result")
        return _error("The task finished, but its result could not be read.")


async def _answer_inputs(
    session: ClientSession, task: GetTaskResult, answered: set[str]
) -> float | None:
    """Answer what a task is waiting for, through the client's own handlers. Returns the seconds it
    took (spent mostly on the owner), or None when something was refused.

    通过客户端自己的处理函数，回答任务在等的东西。返回花了多少秒（主要花在主人身上）；有任何东西被
    拒绝，就返回 None。
    """
    from mcp.client.session import ClientRequestContext

    started = time.monotonic()
    responses: InputResponses = {}
    for key, request in (task.input_requests or {}).items():
        if key in answered:
            continue
        ctx = ClientRequestContext(session=session, request_id=key)
        reply = await session.dispatch_input_request(ctx, request)
        if isinstance(reply, ErrorData):
            return None
        responses[key] = reply
    if responses:
        await _update_task(session, task.task_id, responses)
        answered.update(responses)
    return time.monotonic() - started


async def _try_cancel(session: ClientSession, task_id: str) -> None:
    try:
        await cancel_task(session, task_id)
    except (MCPError, OSError, TimeoutError):
        log.info("could not cancel MCP task %s", task_id, exc_info=True)


# ---- the extension --------------------------------------------------------------------------------
# ---- 扩展本身 ----
class TasksExtension(ClientExtension):
    """Declares the extension and finishes a `tools/call` the server turned into a task."""

    identifier = TASKS_EXTENSION

    def __init__(
        self,
        *,
        server: str,
        wait_s: float,
        on_pending: Callable[[Pending], None] | None = None,
        extend: Callable[[float], None] | None = None,
    ) -> None:
        self._server = server
        self._wait_s = wait_s
        self._on_pending = on_pending
        self._extend = extend

    def claims(self) -> Sequence[ResultClaim[Any]]:
        return [
            ResultClaim(result_type="task", model=CreateTaskResult, resolve=self._resolve),
        ]

    async def _resolve(self, created: CreateTaskResult, ctx: ClaimContext) -> CallToolResult:
        if self._extend is not None:
            # The call's own time limit is for the request, not for the task it started.
            # 调用自己的时限是给这个请求的，不是给它启动的那个任务的。
            self._extend(self._wait_s)
        return await follow(
            ctx.session,
            created.task_id,
            server=self._server,
            tool=ctx.tool_name,
            wait_s=self._wait_s,
            on_pending=self._on_pending,
        )
