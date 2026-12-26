"""Follow MCP tasks (SEP-2663) without replaying a tool call.

Each managed task has a local, scoped receipt. The private record holds the remote handle
and hashes for deduplication. Answers and results live only for the duration of a request.
A cancellation acknowledgement confirms the request. Only tasks/get can confirm a stop.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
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
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError

from personal_agent.plugins.mcp_convert import check_schema

if TYPE_CHECKING:
    from mcp.client.session import ClientSession

    from personal_agent.clock import Clock
    from personal_agent.db import Database
    from personal_agent.plugins.mcp_input import ActiveCall

TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
"""The label a client and a server declare to say they both speak this extension."""

TaskStatus = Literal["working", "input_required", "completed", "cancelled", "failed"]
TERMINAL: frozenset[str] = frozenset({"completed", "cancelled", "failed"})

MIN_POLL_S = 1.0
MAX_POLL_S = 86_400.0
MAX_POLLS = 120
MAX_RECEIPTS = 128
MAX_INPUTS = 32
MAX_RECORD_BYTES = 16 * 1024
_MAX_AGE = 86_400
_PREFIX = "mcp:task:v1:"
_REF = re.compile(r"t_[a-f0-9]{32}")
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


class TaskReceipt(Exception):
    """A local acknowledgement, caught outside the SDK's final output validator."""

    def __init__(self, result: ProductResult) -> None:
        super().__init__("Local MCP task receipt")
        self.result = result


@dataclass(frozen=True)
class TaskOrigin:
    """Reviewed definition and caller scope, captured before the tool is invoked."""

    source: str
    tool: str
    digest: str
    output_schema: dict[str, Any] | None


# ---- the wire shapes ---------------------------------------------------------------------------
# ---- 线路上的形状 ----
class CreateTaskResult(Result):
    """What a server answers a call with, instead of its result."""

    model_config = ConfigDict(extra="forbid")
    result_type: Literal["task"] = "task"
    task_id: str
    status: TaskStatus = "working"
    status_message: str | None = None
    created_at: str | None = None
    last_updated_at: str | None = None
    ttl_ms: StrictInt | None = Field(None, ge=0, le=2**53 - 1)
    poll_interval_ms: StrictInt | None = Field(None, ge=0, le=2**53 - 1)


class GetTaskResult(Result):
    """A task as `tasks/get` reports it. `result`, `error` and `input_requests` appear with the
    status they belong to."""

    model_config = ConfigDict(extra="forbid")
    result_type: Literal["complete"] = "complete"
    task_id: str
    status: TaskStatus
    status_message: str | None = None
    created_at: str | None = None
    last_updated_at: str | None = None
    ttl_ms: StrictInt | None = Field(None, ge=0, le=2**53 - 1)
    poll_interval_ms: StrictInt | None = Field(None, ge=0, le=2**53 - 1)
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


class TaskUnavailable(ValueError):
    """The original task cannot be proven, or a concurrent operation won the receipt."""


def _stamp(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None and "T" in value and len(value) <= 40:
            return stamp.timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    raise TaskUnavailable


class TaskRecord(BaseModel):
    """A single generation of a receipt. Never hold a DB transaction over an await."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)
    ref: str = Field(pattern=r"^t_[a-f0-9]{32}$")
    server: str = Field(min_length=1, max_length=256)
    remote: str = Field(repr=False, pattern=r"^[A-Za-z0-9_.:\-]{1,128}$")
    source: str = Field(min_length=1, max_length=512)
    tool: str = Field(min_length=1, max_length=256)
    digest: str = Field(min_length=1, max_length=512)
    expires: float
    created: float | None
    updated: float | None
    status: TaskStatus
    revision: int = Field(default=0, ge=0)
    next_poll: float = 0.0
    poll_s: float = Field(default=DEFAULT_POLL_S, ge=0, le=MAX_POLL_S)
    awaiting_status: bool = False
    inputs: dict[str, str] = Field(default_factory=dict, max_length=MAX_INPUTS, repr=False)
    phase: Literal[
        "idle",
        "answering",
        "updating",
        "blocked",
        "cancelling",
        "cancel_requested",
        "cancel_failed",
        "conflict",
    ] = "idle"

    def matches(self, origin: TaskOrigin) -> bool:
        return (self.source, self.tool, self.digest) == (origin.source, origin.tool, origin.digest)

    @property
    def can_cancel(self) -> bool:
        return self.status not in TERMINAL and self.phase in ("idle", "answering", "blocked")

    def observation(self, task: CreateTaskResult | GetTaskResult, now: float) -> dict[str, Any]:
        if task.task_id != self.remote or (self.status in TERMINAL and task.status != self.status):
            raise TaskUnavailable
        created = _stamp(task.created_at)
        updated = _stamp(task.last_updated_at)
        if self.created is not None:
            if created is not None and created != self.created:
                raise TaskUnavailable
            created = self.created
        if updated is not None and (
            (self.updated is not None and updated < self.updated)
            or (created is not None and updated < created)
        ):
            raise TaskUnavailable
        expires = self.expires
        if task.ttl_ms is not None:
            if created is None:
                raise TaskUnavailable
            expires = min(expires, created + task.ttl_ms / 1000)
        if expires <= now:
            raise TaskUnavailable
        return dict(
            status=task.status,
            expires=expires,
            created=created,
            updated=self.updated if updated is None else updated,
            poll_s=self.poll_s if task.poll_interval_ms is None else poll_delay(task),
        )


@dataclass(frozen=True)
class TaskStore:
    """Private receipts in this space's kv. Each write compares the last observed version."""

    db: Database
    clock: Clock

    def _read(self, ref: str, raw: str | None) -> TaskRecord:
        if not isinstance(raw, str) or not raw or len(raw) > MAX_RECORD_BYTES:
            raise TaskUnavailable
        # A truncated or accidentally edited handle must never point a cancel at another job.
        checksum, _, body = raw.partition(".")
        if hashlib.sha256(body.encode()).hexdigest() != checksum:
            raise TaskUnavailable
        try:
            record = TaskRecord.model_validate_json(body)
        except ValidationError:
            raise TaskUnavailable from None
        if record.ref != ref or any(
            not re.fullmatch("[0-9a-f]{64}", value)
            for pair in record.inputs.items()
            for value in pair
        ):
            raise TaskUnavailable
        return record

    def _save(self, record: TaskRecord) -> TaskRecord:
        body = record.model_dump_json()
        raw = hashlib.sha256(body.encode()).hexdigest() + "." + body
        if len(raw.encode()) > MAX_RECORD_BYTES:
            raise TaskUnavailable
        self._read(record.ref, raw)
        self.db.kv_set(_PREFIX + record.ref, raw, now=self.clock.now())
        return record

    def register(self, server: str, task: CreateTaskResult, origin: TaskOrigin) -> TaskRecord:
        now = self.clock.now()
        if not valid_task_id(task.task_id):
            raise TaskUnavailable
        record = TaskRecord(
            ref="t_" + uuid.uuid4().hex,
            server=server,
            remote=task.task_id,
            source=origin.source,
            tool=origin.tool,
            digest=origin.digest,
            status=task.status,
            expires=now + _MAX_AGE,
            created=None,
            updated=None,
        )
        record = record.model_copy(update=record.observation(task, now))
        conflict = False
        with self.db.tx():
            rows = self.db.query(
                "SELECT key, substr(value, 1, ?) AS value FROM kv WHERE key GLOB ? LIMIT ?",
                (MAX_RECORD_BYTES + 1, _PREFIX + "*", MAX_RECEIPTS + 1),
            )
            count = 0
            for row in rows:
                old = self._read(row["key"][len(_PREFIX) :], row["value"])
                if old.expires <= now:
                    self.db.execute("DELETE FROM kv WHERE key = ?", (row["key"],))
                    continue
                count += 1
                if (old.server, old.remote) == (server, record.remote):
                    self._save(old.model_copy(update={"phase": "conflict"}))
                    conflict = True
                if old.ref == record.ref:
                    conflict = True
            if not conflict and count < MAX_RECEIPTS and len(rows) <= MAX_RECEIPTS:
                return self._save(record)
        # A duplicate handle makes the previous binding ambiguous too. Commit that fact.
        raise TaskUnavailable

    def lookup(self, ref: str) -> TaskRecord:
        """Read a private receipt without discovery. Its caller must still prove the origin."""
        if not valid_task_ref(ref):
            raise TaskUnavailable
        row = self.db.one(
            "SELECT substr(value, 1, ?) FROM kv WHERE key = ?",
            (MAX_RECORD_BYTES + 1, _PREFIX + ref),
        )
        record = self._read(ref, row[0] if row else None)
        now = self.clock.now()
        if record.phase == "conflict" or not now < record.expires <= now + _MAX_AGE:
            raise TaskUnavailable
        return record

    def load(self, server: str, ref: str) -> TaskRecord:
        record = self.lookup(ref)
        if record.server != server:
            raise TaskUnavailable
        return record

    def check(self, record: TaskRecord) -> None:
        if self.load(record.server, record.ref) != record:
            raise TaskUnavailable

    def advance(self, record: TaskRecord, **changes: Any) -> TaskRecord:
        with self.db.tx():
            self.check(record)
            return self._save(record.model_copy(update=dict(changes, revision=record.revision + 1)))


# ---- talking to the server -----------------------------------------------------------------------
# ---- 和服务器交谈 ----
async def fetch_task(session: ClientSession, task_id: str) -> GetTaskResult:
    if not valid_task_id(task_id):
        raise TaskUnavailable
    return await session.send_request(
        GetTaskRequest(params=TaskIdParams(task_id=task_id)), GetTaskResult
    )


class _TaskAck(EmptyResult):
    """Reject replies carrying a different task ID, a result or a status."""

    model_config = ConfigDict(extra="forbid")


def _ack(result: EmptyResult) -> None:
    # The SDK also models an empty acknowledgement as {} with result_type omitted.
    if (
        not isinstance(result, EmptyResult)
        or ("result_type" in result.model_fields_set and result.result_type != "complete")
        or result.model_extra
    ):
        raise TaskUnavailable


async def cancel_task(session: ClientSession, task_id: str) -> None:
    if not valid_task_id(task_id):
        raise TaskUnavailable
    ack = await session.send_request(
        CancelTaskRequest(params=TaskIdParams(task_id=task_id)), _TaskAck
    )
    _ack(ack)


async def _update_task(session: ClientSession, task_id: str, responses: InputResponses) -> None:
    ack = await session.send_request(
        UpdateTaskRequest(params=UpdateTaskParams(task_id=task_id, input_responses=responses)),
        _TaskAck,
    )
    _ack(ack)


def poll_delay(task: CreateTaskResult | GetTaskResult) -> float:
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


def valid_task_ref(ref: str) -> bool:
    return isinstance(ref, str) and _REF.fullmatch(ref) is not None


def valid_task_id(task_id: str) -> bool:
    """An opaque server handle, matched verbatim before it enters a protocol request."""
    return isinstance(task_id, str) and _TASK_ID.fullmatch(task_id) is not None


def _failure(error: dict[str, Any] | None, fallback: str) -> str:
    message = _one_line(str((error or {}).get("message") or "")) or fallback
    code = (error or {}).get("code")
    return f"{message} (code {code})" if code is not None else message


def _error(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(text=text)], is_error=True)


def _product(text: str, *, error: bool = False) -> ProductResult:
    return ProductResult(content=[TextContent(text=text)], is_error=error)


def _encoded(value: object, limit: int) -> bytes:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if len(raw) > limit:
        raise TaskUnavailable
    return raw


def checked_result(result: CallToolResult, schema: dict[str, Any] | None) -> CallToolResult:
    """Validate the reviewed output contract, without another tools/list or URI retrieval."""
    if isinstance(result, ProductResult):
        return result
    if result.result_type != "complete":
        return _product("The task finished, but its result could not be read.", error=True)
    if result.is_error or schema is None:
        return result
    try:
        from jsonschema.validators import validator_for  # type: ignore[import-untyped]
        from referencing import Registry

        if "structured_content" not in result.model_fields_set:
            raise TaskUnavailable
        check_schema(schema)
        _encoded(result.structured_content, 1024 * 1024)
        validator = validator_for(schema)
        valid = validator(schema, registry=Registry()).is_valid(result.structured_content)
    except Exception:
        # Never show a validation error containing the schema, a data fragment or a URL.
        valid = False
    if valid:
        return result
    return _product(
        "The task finished, but its result failed output validation. Do not repeat the tool call.",
        error=True,
    )


def _completed(task: GetTaskResult, schema: dict[str, Any] | None) -> CallToolResult:
    try:
        if task.result and task.result.keys() & {
            "taskId",
            "task_id",
            "inputRequests",
            "input_requests",
        }:
            raise TaskUnavailable
        result = CallToolResult.model_validate(task.result, strict=True)
    except (TaskUnavailable, ValidationError):
        return _product("The task finished, but its result could not be read.", error=True)
    return checked_result(result, schema)


def _check_shape(task: GetTaskResult, task_id: str) -> None:
    if (
        task.task_id != task_id
        or task.result_type != "complete"
        or (task.status == "input_required") != bool(task.input_requests)
        or (task.input_requests is not None and task.status != "input_required")
        or (task.result is not None and task.status != "completed")
        or (task.error is not None and task.status != "failed")
    ):
        raise TaskUnavailable


def _input_keys(task: GetTaskResult) -> dict[str, tuple[str, str]]:
    requests = task.input_requests or {}
    if len(requests) > MAX_INPUTS:
        raise TaskUnavailable
    keys = {}
    for key, request in requests.items():
        if not key or len(key) > 1024:
            raise TaskUnavailable
        payload = request.model_dump(mode="json", by_alias=True, exclude_unset=True)
        keys[key] = (
            hashlib.sha256(key.encode()).hexdigest(),
            hashlib.sha256(_encoded(payload, 128 * 1024)).hexdigest(),
        )
    return keys


@dataclass
class _Follow:
    session: ClientSession
    server: str
    tool: str
    task_id: str
    call: ActiveCall | None
    store: TaskStore | None = None
    record: TaskRecord | None = None
    schema: dict[str, Any] | None = None

    def start(self, created: CreateTaskResult | None) -> None:
        if hasattr(self.session, "server_capabilities"):
            caps = self.session.server_capabilities
            if (
                not caps
                or TASKS_EXTENSION not in (caps.extensions or {})
                or self.session.protocol_version != "2026-07-28"
            ):
                raise TaskUnavailable
        if self.call is None:
            return
        call = self.call
        call.require_current()
        store, origin = call.task_store, call.task_origin
        if (
            not store
            or not origin
            or self.server != call.server
            or not self.tool
            or origin.tool != self.tool
        ):
            raise TaskUnavailable
        if created is not None:
            if call.receipt_ref is not None:
                raise TaskUnavailable
            record = store.register(self.server, created, origin)
            call.receipt_ref = record.ref
        else:
            record = store.load(self.server, call.receipt_ref or "")
        if not record.matches(origin) or record.remote != self.task_id:
            raise TaskUnavailable
        self.store, self.record, self.schema = store, record, origin.output_schema
        call.effect_state = "acknowledged"

    def check_receipt(self) -> None:
        if self.call is not None:
            if (
                self.store is None
                or self.record is None
                or self.call.receipt_ref != self.record.ref
            ):
                raise TaskUnavailable
            self.store.check(self.record)

    def check(self) -> None:
        if self.call is not None:
            self.call.require_current()
            self.check_receipt()

    def advance(self, **changes: Any) -> None:
        if self.store is not None and self.record is not None:
            self.record = self.store.advance(self.record, **changes)

    def pending(self, status: str, notify: Callable[[Pending], None] | None) -> ProductResult:
        self.check()
        ref = self.record.ref if self.record else self.task_id
        item = Pending(self.server, ref, "" if self.record else self.tool, status, "")
        if notify is not None:
            notify(item)
        if self.record and self.record.phase.startswith("cancel"):
            return _product(
                f"Last task state: {status}. Cancellation has not been confirmed. "
                f'Check with action "task", server "{self.server}", task_id "{ref}".'
            )
        return _product(pending_text(item))

    def unknown(self) -> ProductResult:
        hint = ""
        if self.call is not None:
            self.call.effect_state = "unknown"
            if self.record is not None:
                hint = f' Check with action "task", server "{self.server}", task_id "{self.record.ref}".'
        return _product(
            "The task outcome is unknown. Do not repeat the tool call." + hint, error=True
        )

    async def poll(self, wait_s: float, notify: Callable[[Pending], None] | None) -> CallToolResult:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait_s
        answered = dict(self.record.inputs) if self.record else {}
        if self.store and self.record and self.record.next_poll > self.store.clock.now():
            if self.record.awaiting_status or self.record.phase in ("updating", "answering"):
                return self.unknown()
            if self.record.status in TERMINAL:
                return _product(
                    f"The last confirmed task state was {self.record.status}. No new result is available yet.",
                    error=True,
                )
            return self.pending(self.record.status, notify)
        for attempt in range(MAX_POLLS):
            self.check()
            # Creation is durable. A zero wait allows just the first, bounded observation.
            budget = deadline - loop.time()
            if attempt and budget <= 0:
                break
            if self.store:
                self.advance(next_poll=self.store.clock.now() + MIN_POLL_S, awaiting_status=True)
            if self.call is not None:
                self.call.effect_state = "unknown"
            async with asyncio.timeout(min(30.0, budget if wait_s else 1.0)):
                current = await fetch_task(self.session, self.task_id)
            self.check()
            try:
                _check_shape(current, self.task_id)
                delay = poll_delay(current)
                if self.store and self.record:
                    now = self.store.clock.now()
                    state = self.record.observation(current, now)
                    delay = state["poll_s"]
                    self.advance(**state, next_poll=now + delay, awaiting_status=False)
                if self.call is not None:
                    self.call.effect_state = "acknowledged"
            except TaskUnavailable:
                self.advance(phase="conflict")
                raise
            if current.status == "completed":
                return _completed(current, self.schema)
            if current.status == "failed":
                return _error(f"The task failed: {_failure(current.error, 'no reason was given')}")
            if current.status == "cancelled":
                return _error("The task was cancelled" + _because(current.status_message))
            if current.status == "input_required":
                if self.record and self.record.phase != "idle":
                    if self.record.phase.startswith("cancel"):
                        return self.pending(current.status, notify)
                    return self.unknown()
                answered_at = await self.inputs(current, answered, deadline)
                if isinstance(answered_at, ProductResult):
                    return answered_at
                deadline = answered_at
            if (
                attempt + 1 == MAX_POLLS
                or loop.time() + delay >= deadline
                or (
                    self.store
                    and self.record
                    and self.store.clock.now() + delay >= self.record.expires
                )
            ):
                break
            await asyncio.sleep(delay)
            if loop.time() >= deadline:
                break
        return self.pending(current.status, notify)

    async def inputs(
        self, task: GetTaskResult, answered: dict[str, str], deadline: float
    ) -> float | ProductResult:
        from mcp.client.session import ClientRequestContext

        keys = _input_keys(task)
        if any(key in answered and answered[key] != digest for key, digest in keys.values()):
            raise TaskUnavailable
        needed = [k for k, (digest, _) in keys.items() if digest not in answered]
        if not needed:
            return deadline
        answered.update(keys.values())
        if len(answered) > MAX_INPUTS:
            raise TaskUnavailable
        self.advance(phase="answering", inputs=dict(answered))
        responses: InputResponses = {}
        loop = asyncio.get_running_loop()
        for key in needed:
            self.check()
            ctx = ClientRequestContext(session=self.session, request_id=key)
            started = self.call.owner_wait_s if self.call else loop.time()
            ttl = (
                self.record.expires - self.store.clock.now() if self.record and self.store else None
            )
            async with asyncio.timeout(ttl):
                reply = await self.session.dispatch_input_request(
                    ctx, (task.input_requests or {})[key]
                )
            self.check()
            deadline += (self.call.owner_wait_s if self.call else loop.time()) - started
            if isinstance(reply, ErrorData):
                if self.record:
                    self.advance(phase="blocked")
                    return _product(
                        f"No input was sent. The task may still be running. To request cancellation "
                        f'use action "cancel_task", server "{self.server}", task_id "{self.record.ref}".',
                        error=True,
                    )
                # Direct protocol clients have no approval layer or managed receipt.
                try:
                    await cancel_task(self.session, self.task_id)
                except Exception:
                    return _product(
                        "No input was sent. The cancellation outcome is unknown.", error=True
                    )
                return _product(
                    "No input was sent. Cancellation was requested. Stopping is not confirmed.",
                    error=True,
                )
            responses[key] = reply
        self.check()
        if loop.time() >= deadline:
            self.advance(phase="blocked")
            return self.unknown()
        self.advance(phase="updating")
        if self.call is not None:
            self.call.effect_state = "unknown"
        async with asyncio.timeout_at(deadline):
            await _update_task(self.session, self.task_id, responses)
        self.check()
        self.advance(phase="idle")
        if self.call is not None:
            self.call.effect_state = "acknowledged"
        return deadline


async def follow(
    session: ClientSession,
    task_id: str,
    *,
    server: str,
    tool: str,
    wait_s: float,
    on_pending: Callable[[Pending], None] | None = None,
    created: CreateTaskResult | None = None,
) -> CallToolResult:
    """Follow exactly the task we started, pausing the wait budget for owner questions."""
    from personal_agent.plugins.mcp_conn import request_guard
    from personal_agent.plugins.mcp_input import ACTIVE

    flow = _Follow(session, server, tool, task_id, ACTIVE.get())
    if not valid_task_id(task_id):
        if flow.call is not None:
            return flow.unknown()
        return _product("The server gave a task id that cannot be used.", error=True)
    try:
        if not math.isfinite(wait_s) or wait_s < 0:
            raise TaskUnavailable
        flow.start(created)
        if flow.call is not None:
            flow.call.check_task = flow.check_receipt
        try:
            with request_guard(flow.check_receipt):
                return await flow.poll(wait_s, on_pending)
        finally:
            if flow.call is not None:
                flow.call.check_task = None
    except asyncio.CancelledError:
        if flow.call is not None:
            flow.call.effect_state = "unknown"
        raise
    except (TaskUnavailable, MCPError, TimeoutError, OSError, ValueError, RecursionError):
        return flow.unknown()
    except Exception:
        if flow.call is not None:
            flow.call.effect_state = "unknown"
        raise


def _because(message: str | None) -> str:
    text = _one_line(message)
    return f": {text}" if text else "."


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
            ResultClaim(result_type="task", model=CreateTaskResult, resolve=self._claim),
        ]

    async def _claim(self, created: CreateTaskResult, ctx: ClaimContext) -> CallToolResult:
        result = await self._resolve(created, ctx)
        if isinstance(result, ProductResult):
            raise TaskReceipt(result)
        return result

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
            created=created,
        )
