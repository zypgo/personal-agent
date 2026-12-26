"""MCP send authorization, progress filtering and version-specific result repair.

The 2026-07-28 spec tells a client to take a result with no `resultType` as "complete". The SDK
turns such a result away instead, so a server that forgets the word (an easy thing to forget, early
in the rollout of a new protocol version) could not be used at all. `AssumeComplete` wraps a
transport and puts the word in before the SDK sees the answer: only into the answer to a request
that itself spoke 2026-07-28, and only where the word is missing.

服务器可能漏掉的词，在入口处补回去。

2026-07-28 的规范要求客户端把没有 `resultType` 的结果当作 "complete"。SDK 却会拒绝这样的结果，于是一个
忘了这个词的服务器（在新协议版本刚铺开的时候，这很容易忘）就完全没法用。`AssumeComplete` 包住一个传输
层，在 SDK 看到回答之前把这个词补上。每次发送都要重新检查权限，HTTP 还要防止底层重发。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import zlib
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import AbstractAsyncContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import TracebackType
from typing import Any, TypeGuard

import httpx2
import mcp_types as types
from mcp.client import MCPMessage, SendNext
from mcp.shared._per_request_error import PerRequestError
from mcp.shared.exceptions import MCPError
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

WAITING_MAX = 2_000
"""How many unanswered requests are remembered at once. A request whose answer never comes must not
make the memory grow for as long as the connection lives."""


class McpOperationError(PerRequestError):
    """Only a local code can cross a trust boundary, even when a remote error quotes secrets."""

    def __init__(self, code: str) -> None:
        self.code = (
            code
            if isinstance(code, str)
            and code
            in {
                "disabled",
                "unsupported",
                "review_required",
                "stale",
                "invalid",
                "invalid_cursor",
                "limit",
                "too_large",
                "integrity",
                "unavailable",
            }
            else "unavailable"
        )
        super().__init__(self.code)


Guard = Callable[[], None]
_current: ContextVar[Guard | None] = ContextVar("mcp_current", default=None)


class _TransportLog(logging.Filter):
    """Retain severity and category, without remote data, URLs or parser tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.msg if isinstance(record.msg, str) else ""
        if message.startswith(("Error parsing", "Failed to parse", "Unexpected content type")):
            event = "parse failure"
        elif message.startswith(("Sending", "Failed to send", "Error in post_writer")):
            event = "send"
        elif message.startswith(("Received", "SSE message", "Error in sse_reader")):
            event = "receive"
        else:
            event = "failure" if record.levelno >= logging.WARNING else "event"
        record.msg = f"MCP transport {event}"
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


for _source in (
    "mcp.client.streamable_http",
    "mcp.client.sse",
    "mcp.client.stdio",
    "mcp.shared.jsonrpc_dispatcher",
    "mcp.client.session",
):
    logging.getLogger(_source).addFilter(_TransportLog())


@contextmanager
def request_guard(require_current: Guard) -> Iterator[None]:
    """Bind to the original operation. Child tasks can outlive the context that created them."""
    parent = _current.get()
    active = True

    def check() -> None:
        if not active:
            raise McpOperationError("stale")
        if parent is not None:
            parent()
        try:
            require_current()
        except McpOperationError:
            raise
        except Exception as exc:
            raise McpOperationError(getattr(exc, "code", "stale")) from None

    token = _current.set(check)
    try:
        check()
        yield
        check()
    finally:
        active = False
        _current.reset(token)


def check_current(*, required: bool = False) -> None:
    if check := _current.get():
        check()
    elif required:
        raise McpOperationError("disabled")


def _digest(value: object) -> bytes:
    try:
        encoded = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
        return hashlib.sha256(encoded.encode()).digest()
    except (TypeError, ValueError, RecursionError):
        raise McpOperationError("invalid") from None


@dataclass
class _Rounds:
    original: bytes
    sent: bool = False
    responses: frozenset[str] | None = None
    state: str | None = None

    def sending(self, params: Mapping[str, Any]) -> None:
        if _digest([params.get("name"), params.get("arguments", {})]) != self.original:
            raise McpOperationError("review_required")
        answers = params.get("inputResponses")
        if self.sent:
            if (
                not self.responses
                or not isinstance(answers, dict)
                or answers.keys() != self.responses
                or params.get("requestState") != self.state
            ):
                raise McpOperationError("review_required")
        elif answers is not None or params.get("requestState") is not None:
            raise McpOperationError("invalid")
        self.sent = True
        self.responses = None

    def received(self, result: dict[str, Any]) -> None:
        if result.get("resultType") == "input_required":
            requests = result.get("inputRequests")
            if not isinstance(requests, dict) or not requests:
                # A state-only poll would resend a write without a single new answer.
                raise McpOperationError("review_required")
            self.responses = frozenset(requests)
            self.state = result.get("requestState")


_rounds: ContextVar[_Rounds | None] = ContextVar("mcp_rounds", default=None)


@contextmanager
def tool_rounds(name: str, arguments: dict[str, Any]) -> Iterator[None]:
    token = _rounds.set(_Rounds(_digest([name, arguments])))
    try:
        yield
    finally:
        _rounds.reset(token)


def _controlled(method: str) -> bool:
    return method in {
        "tools/list",
        "tools/call",
        "completion/complete",
        "resources/list",
        "resources/templates/list",
        "resources/read",
        "prompts/list",
        "prompts/get",
    } or method.startswith(("tasks/", "skills/"))


HANDSHAKE = frozenset({"server/discover", "initialize"})


@dataclass
class ReplyBudget:
    """One solicited response, including unsolicited metadata and framing."""

    limit: int
    decoded: int = 0
    received: int = 0
    failure: str | None = None

    def count(self, chunk: bytes) -> None:
        self.decoded += len(chunk)
        if self.decoded > self.limit:
            raise McpOperationError("too_large")

    def check_object(self, result: dict[str, Any]) -> None:
        if self.decoded:
            return
        # The stdio and in-process SDK transports expose parsed messages only.
        try:
            encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            for part in encoder.iterencode(result):
                self.count(part.encode())
        except (TypeError, ValueError, RecursionError):
            raise McpOperationError("integrity") from None


_budget: ContextVar[ReplyBudget | None] = ContextVar("mcp_reply_budget", default=None)


@contextmanager
def reply_budget(limit: int) -> Iterator[ReplyBudget]:
    if limit <= 0:
        raise McpOperationError("too_large")
    budget = ReplyBudget(limit)
    token = _budget.set(budget)
    try:
        yield budget
    finally:
        _budget.reset(token)


class _BoundedStream(httpx2.AsyncByteStream):
    """Bound both the wire and the decompressed bytes before HTTPX or MCP buffers them."""

    def __init__(
        self, stream: httpx2.AsyncByteStream, budget: ReplyBudget, verify: Guard, encoding: str
    ) -> None:
        self.stream = stream
        self.budget = budget
        self.verify = verify
        self.encoding = encoding

    async def __aiter__(self) -> AsyncIterator[bytes]:
        budget = self.budget
        decoder = None
        if self.encoding != "identity":
            decoder = zlib.decompressobj(31 if self.encoding == "gzip" else zlib.MAX_WBITS)
        try:
            async for chunk in self.stream:
                self.verify()
                budget.received += len(chunk)
                if budget.received > budget.limit:
                    raise McpOperationError("too_large")
                if decoder is not None:
                    chunk = decoder.decompress(chunk, budget.limit - budget.decoded + 1)
                    if decoder.unused_data:
                        raise McpOperationError("integrity")
                budget.count(chunk)
                if chunk:
                    yield chunk
            if decoder is not None and not decoder.eof:
                raise McpOperationError("integrity")
        except zlib.error:
            budget.failure = "integrity"
            raise McpOperationError("integrity") from None
        except McpOperationError as exc:
            # SDK SSE wraps a stream failure as a generic connection closure.
            budget.failure = exc.code
            raise

    async def aclose(self) -> None:
        await self.stream.aclose()


def _bound_body(response: httpx2.Response, budget: ReplyBudget, verify: Guard) -> None:
    verify()
    length = response.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length) > 20:
            raise McpOperationError("integrity")
        if int(length) > budget.limit:
            raise McpOperationError("too_large")
    if response.is_stream_consumed:
        budget.count(response.content)
        return
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"identity", "gzip", "deflate"}:
        raise McpOperationError("unsupported")
    if not isinstance(response.stream, httpx2.AsyncByteStream):
        raise McpOperationError("invalid")
    if encoding != "identity":
        del response.headers["content-encoding"]
        response.headers.pop("content-length", None)
    response.stream = _BoundedStream(response.stream, budget, verify, encoding)


async def read_bounded(response: httpx2.Response, limit: int, verify: Guard) -> bytes:
    """HTTPX reads an auth response again before advancing the flow. Preserve its cache."""
    _bound_body(response, ReplyBudget(limit), verify)
    return await response.aread()


@dataclass
class _Dispatch:
    """One SDK dispatch can create only one HTTP POST, even via auth or a 307/308."""

    method: str
    check: Guard | None
    budget: ReplyBudget | None = None
    release: Callable[[], None] | None = None
    closed: bool = False

    def verify(self) -> None:
        if self.closed:
            raise McpOperationError("stale")
        if self.check is not None:
            self.check()


_dispatch: ContextVar[_Dispatch | None] = ContextVar("mcp_dispatch", default=None)

_POST = "personal_agent.mcp.post"
_PROOF = "personal_agent.mcp.login"
_LIMIT = "personal_agent.mcp.limit"
_SSE_OPEN = "personal_agent.mcp.sse_open"


def first_sse_open(request: httpx2.Request) -> bool:
    """Only the original legacy SSE URL may start a first anonymous login."""
    return request.method == "GET" and request.extensions.get(_SSE_OPEN) == (
        id(request),
        request.url,
    )


@dataclass(repr=False)
class SentPost:
    """The only request an interactive OAuth grant may resume. Redirects get a new object."""

    owner: SendPermits
    identity: int
    url: httpx2.URL
    digest: bytes
    dispatch: _Dispatch
    tool: str | None
    resume: Guard | None = None
    used: bool = False

    @property
    def method(self) -> str:
        return self.dispatch.method

    def check(self) -> None:
        if self.used:
            raise McpOperationError("unavailable")
        self.dispatch.verify()


def sent_post(request: httpx2.Request) -> SentPost | None:
    post = request.extensions.get(_POST)
    if isinstance(post, SentPost) and post.identity == id(request) and post.url == request.url:
        return post
    return None


async def checked_send(
    message: MCPMessage, call_next: SendNext, *, managed: bool = False
) -> dict[str, Any]:
    if message.is_notification or not _controlled(message.method):
        return await call_next(message)
    dispatch = _Dispatch(message.method, _current.get(), _budget.get())
    if managed and dispatch.check is None:
        raise McpOperationError("disabled")
    rounds = _rounds.get() if message.method == "tools/call" else None
    if message.method == "tools/call" and rounds is None:
        raise McpOperationError("disabled")
    token = _dispatch.set(dispatch)
    try:
        dispatch.verify()
        if rounds is not None:
            rounds.sending(message.params)
        try:
            result = await call_next(message)
        except MCPError as exc:
            if dispatch.budget is not None and dispatch.budget.failure:
                raise McpOperationError(dispatch.budget.failure) from None
            if isinstance(exc.__cause__, McpOperationError):
                raise exc.__cause__ from None
            if dispatch.budget is not None and exc.code == types.PARSE_ERROR:
                raise McpOperationError("integrity") from None
            if rounds is not None and exc.code == types.HEADER_MISMATCH:
                # The SDK catches MCPError here to refresh the schema and retry automatically.
                raise McpOperationError("review_required") from None
            raise
        dispatch.verify()
        if dispatch.budget is not None:
            dispatch.budget.check_object(result)
        if rounds is not None:
            rounds.received(result)
        return result
    finally:
        dispatch.closed = True
        if dispatch.release is not None:
            dispatch.release()
        dispatch.release = dispatch.check = None
        _dispatch.reset(token)


class SendPermits:
    """One instance per connection. The SDK's HTTP writer runs in another task."""

    def __init__(self, *, auth: httpx2.Auth | None = None, sse_url: str | None = None) -> None:
        self._pending: dict[int | str, tuple[bytes, _Dispatch]] = {}
        self._login = getattr(auth, "interactive", None) is not None
        self._opening = httpx2.URL(sse_url) if sse_url else None
        self._verified_by: Callable[[httpx2.Request], bool] | None = getattr(
            auth, "authorizes", None
        )
        self._current: Guard | None = getattr(auth, "check_credentials", None)
        self.login_verified = False
        self._rejected = False

    def allow(self, message: types.JSONRPCRequest) -> None:
        dispatch: _Dispatch | None
        if message.method in HANDSHAKE and self._rejected:
            raise McpOperationError("disabled")
        if self._login and message.method in HANDSHAKE:
            # SDK negotiation precedes regular middleware. A rejected probe cannot be
            # treated as evidence that the service only supports the legacy protocol.
            dispatch = _Dispatch(message.method, _current.get())
        elif not _controlled(message.method):
            return
        else:
            dispatch = _dispatch.get()
        key = message.id
        if (
            dispatch is None
            or dispatch.method != message.method
            or dispatch.release is not None
            or key in self._pending
            or len(self._pending) >= WAITING_MAX
        ):
            raise McpOperationError("unavailable")
        dispatch.verify()
        raw = message.model_dump(mode="json", by_alias=True, exclude_unset=True)
        self._pending[key] = (_digest(raw), dispatch)

        def release() -> None:
            entry = self._pending.get(key)
            if entry and entry[1] is dispatch:
                del self._pending[key]

        dispatch.release = release

    async def on_request(self, request: httpx2.Request) -> None:
        if self._current:
            self._current()
        if self._opening is not None and request.method == "GET" and request.url == self._opening:
            self._opening = None
            request.extensions[_SSE_OPEN] = (id(request), request.url)
        if request.method != "POST":
            return
        kind = request.extensions.get("mcp.message_kind")
        try:
            # A redirect may construct a new Request backed by the previous byte stream.
            body = await request.aread()
            if kind != "request" and not body.lstrip().startswith((b"{", b"[")):
                return  # OAuth token exchange uses form data.
            raw = json.loads(body)
        except (ValueError, RecursionError, httpx2.StreamError):
            raise McpOperationError("unavailable") from None
        if not isinstance(raw, dict):
            raise McpOperationError("invalid")
        if not isinstance(raw.get("method"), str):
            if kind == "request":
                raise McpOperationError("invalid")
            return
        key = raw.get("id")
        if self._verified_by and raw["method"] in HANDSHAKE:
            self.login_verified = False
            request.extensions[_PROOF] = (id(self), id(request))
        handshake = self._login and raw["method"] in HANDSHAKE
        if (
            not handshake
            and not _controlled(raw["method"])
            and (type(key) not in (int, str) or key not in self._pending)
        ):
            return
        if isinstance(key, bool) or not isinstance(key, (int, str)):
            raise McpOperationError("invalid")
        post = sent_post(request)
        if post is not None:
            guard, post.resume = post.resume, None
            if guard is None or post.owner is not self or post.digest != _digest(raw):
                raise McpOperationError("unavailable")
            post.check()
            guard()
            post.used = True
            return
        if handshake and self._rejected:
            raise McpOperationError("disabled")
        entry = self._pending.pop(key, None)
        if entry is None:
            raise McpOperationError("unavailable")
        if entry[0] != _digest(raw):
            raise McpOperationError("review_required")
        entry[1].verify()
        if entry[1].budget is not None:
            request.extensions[_LIMIT] = entry[1]
            request.headers["accept-encoding"] = "gzip, deflate, identity"
        params = raw.get("params") or {}
        method = raw["method"]
        if (
            handshake
            or method == "tools/list"
            or (
                method == "tools/call"
                and isinstance(params, dict)
                and not {"inputResponses", "requestState"}.intersection(params)
            )
        ):
            request.extensions[_POST] = SentPost(
                self,
                id(request),
                request.url,
                entry[0],
                entry[1],
                params.get("name") if method == "tools/call" else None,
            )

    async def on_response(self, response: httpx2.Response) -> None:
        if self._current:
            self._current()
        request = response.request
        if (
            self._verified_by
            and request.method != "POST"
            and response.status_code in (401, 403)
            and ("authorization" in request.headers or not first_sse_open(request))
            and ("mcp.server_url" in request.extensions or first_sse_open(request))
        ):
            raise McpOperationError("disabled")
        dispatch = request.extensions.get(_LIMIT)
        if isinstance(dispatch, _Dispatch) and dispatch.budget is not None:
            _bound_body(response, dispatch.budget, dispatch.verify)
        if self._verified_by and request.extensions.get(_PROOF) == (id(self), id(request)):
            # A successful exact continuation may still get a genuine legacy reply.
            self._rejected = response.status_code in (401, 403)
            self.login_verified = response.is_success and self._verified_by(request)

    def close(self) -> None:
        self._pending.clear()


def valid_progress(progress: object, total: object) -> bool:
    def number(value: object) -> TypeGuard[int | float]:
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and 0 <= value <= 2**53 - 1
            and math.isfinite(value)
        )

    return number(progress) and (
        total is None or (number(total) and total > 0 and progress <= total)
    )


def filter_progress(message: MCPMessage) -> MCPMessage | None:
    # The SDK would otherwise turn an invalid total (e.g. true) into an absent total.
    if message.method == "notifications/progress":
        params = message.params
        if (
            type(params.get("progressToken")) not in (str, int)
            or ("total" in params and params["total"] is None)
            or not valid_progress(params.get("progress"), params.get("total"))
        ):
            return None
    return message


def speaks_modern(params: object) -> bool:
    """Whether a request's own `_meta` says it speaks 2026-07-28 (each request of that version says so).

    一个请求自己的 `_meta` 是否说它用的是 2026-07-28（这个版本的每个请求都会这么说）。
    """
    meta = params.get("_meta") if isinstance(params, dict) else None
    version = meta.get(types.PROTOCOL_VERSION_META_KEY) if isinstance(meta, dict) else None
    return isinstance(version, str) and version in MODERN_PROTOCOL_VERSIONS


class Waiting:
    """The requests that spoke 2026-07-28 and have not been answered yet; both ends of the transport
    share one.

    说了 2026-07-28 而还没得到回答的请求；传输层的两端共用一份。
    """

    def __init__(self) -> None:
        self._ids: dict[Any, None] = {}

    def __len__(self) -> int:
        return len(self._ids)

    def note(self, item: Any) -> None:
        """A message on its way out: remember it if it is a request of that version."""
        message = getattr(item, "message", None)
        if isinstance(message, types.JSONRPCRequest) and speaks_modern(message.params):
            self._ids[message.id] = None
            while len(self._ids) > WAITING_MAX:
                del self._ids[next(iter(self._ids))]

    def mend(self, item: Any) -> Any:
        """A message that has just arrived: put `resultType: "complete"` into the answer to one of
        those requests if it left the word out. Everything else is handed on as it is.

        刚到的一条消息：如果它是对那类请求的回答、又漏了这个词，就把 `resultType: "complete"` 放进去。
        其他的原样交出去。
        """
        message = getattr(item, "message", None)
        if isinstance(message, types.JSONRPCResponse | types.JSONRPCError):
            asked = message.id in self._ids
            self._ids.pop(message.id, None)
            if (
                asked
                and isinstance(message, types.JSONRPCResponse)
                and isinstance(message.result, dict)
                and "resultType" not in message.result
            ):
                message.result["resultType"] = "complete"
        return item


class _Reads:
    """The read end: what the transport read, handed on after `Waiting.mend`.

    读的这一端：传输层读到的东西，经过 `Waiting.mend` 之后交出去。
    """

    def __init__(self, inner: Any, waiting: Waiting) -> None:
        self._inner = inner
        self._waiting = waiting

    @property
    def last_context(self) -> Any:
        """The sender's context, for a transport that keeps one (the dispatcher asks for it by
        name).

        发送方的上下文，给那些会保存它的传输层用（调度器按这个名字来要）。
        """
        return getattr(self._inner, "last_context", None)

    async def receive(self) -> Any:
        return self._waiting.mend(await self._inner.receive())

    def __aiter__(self) -> _Reads:
        return self

    async def __anext__(self) -> Any:
        return self._waiting.mend(await self._inner.__anext__())

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> _Reads:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class _Writes:
    """The write end: what goes out is noted first, so that an answer cannot arrive ahead of it.

    写的这一端：发出去的东西先记一笔，这样回答就不可能跑到记录前面。
    """

    def __init__(self, inner: Any, waiting: Waiting, permits: SendPermits | None) -> None:
        self._inner = inner
        self._waiting = waiting
        self._permits = permits

    async def send(self, item: Any, /) -> None:
        message = getattr(item, "message", None)
        if isinstance(message, types.JSONRPCRequest):
            if self._permits is not None:
                self._permits.allow(message)
            elif _controlled(message.method):
                check_current()
        self._waiting.note(item)
        await self._inner.send(item)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> _Writes:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class AssumeComplete(AbstractAsyncContextManager[Any]):
    """A transport that behaves like the one it wraps, apart from the word it puts back.

    一个行为和它所包住的传输层一样的传输层，只除了它会把那个词放回去。
    """

    def __init__(
        self, inner: AbstractAsyncContextManager[Any], permits: SendPermits | None = None
    ) -> None:
        self._inner = inner
        self._permits = permits

    @property
    def login_verified(self) -> bool:
        return self._permits is not None and self._permits.login_verified

    async def __aenter__(self) -> tuple[_Reads, _Writes]:
        read, write = await self._inner.__aenter__()
        waiting = Waiting()
        return _Reads(read, waiting), _Writes(write, waiting, self._permits)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool | None:
        if self._permits is not None:
            self._permits.close()
        return await self._inner.__aexit__(exc_type, exc, tb)
