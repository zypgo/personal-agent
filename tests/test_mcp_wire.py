"""A server that leaves `resultType` out of an answer is still understood, as the spec tells a client
to understand it ("complete"): the word is put back at the door, into the answers to requests that
spoke 2026-07-28 and nowhere else.

一个在回答里漏了 `resultType` 的服务器仍然能被理解，就像规范要求客户端理解的那样（"complete"）：这个词
在入口处被补回去，只补在对 2026-07-28 请求的回答里，别处都不补。
"""

from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager

import anyio
import mcp_types as types
import pytest
from mcp import StdioServerParameters
from mcp.shared.message import SessionMessage

from personal_agent.plugins.mcp_conn import (
    ClientConnection,
    http_transport,
    sse_transport,
    stdio_transport,
)
from personal_agent.plugins.mcp_wire import (
    WAITING_MAX,
    AssumeComplete,
    Waiting,
    speaks_modern,
)

KEY = types.PROTOCOL_VERSION_META_KEY
MODERN = "2026-07-28"


def request(id_: int = 1, method: str = "tools/call", version: str | None = MODERN):
    meta = {KEY: version} if version else {}
    return SessionMessage(
        message=types.JSONRPCRequest(
            jsonrpc="2.0", id=id_, method=method, params={"_meta": meta, "name": "t"}
        )
    )


def answer(id_: int = 1, **result):
    result = result or {"content": [{"type": "text", "text": "hi"}]}
    return SessionMessage(message=types.JSONRPCResponse(jsonrpc="2.0", id=id_, result=result))


def failure(id_: int = 1):
    error = types.ErrorData(code=-32601, message="no")
    return SessionMessage(message=types.JSONRPCError(jsonrpc="2.0", id=id_, error=error))


def result_of(item):
    return item.message.result


# ---- which requests count ---------------------------------------------------------------------
# ---- 哪些请求算数 ----
@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"_meta": {KEY: MODERN}}, True),
        ({"_meta": {KEY: "2025-11-25"}}, False),
        ({"_meta": {KEY: 20260728}}, False),
        ({"_meta": {KEY: ["2026-07-28"]}}, False),
        ({"_meta": {}}, False),
        ({"_meta": "2026-07-28"}, False),
        ({}, False),
        (None, False),
        ("2026-07-28", False),
    ],
)
def test_only_a_request_that_says_it_speaks_2026_07_28_counts(params, expected):
    assert speaks_modern(params) is expected


# ---- what is mended ---------------------------------------------------------------------------
# ---- 补什么 ----
def test_an_answer_with_no_result_type_is_taken_as_complete():
    waiting = Waiting()
    waiting.note(request(5))
    mended = waiting.mend(answer(5))
    assert result_of(mended) == {
        "content": [{"type": "text", "text": "hi"}],
        "resultType": "complete",
    }


@pytest.mark.parametrize("given", ["complete", "input_required", "task", "something-new"])
def test_a_result_type_the_server_did_give_is_left_alone(given):
    waiting = Waiting()
    waiting.note(request(5))
    assert result_of(waiting.mend(answer(5, resultType=given)))["resultType"] == given


def test_an_answer_to_a_request_of_an_older_version_is_left_alone():
    waiting = Waiting()
    waiting.note(request(5, version="2025-11-25"))
    waiting.note(request(6, version=None))
    assert "resultType" not in result_of(waiting.mend(answer(5)))
    assert "resultType" not in result_of(waiting.mend(answer(6)))
    assert len(waiting) == 0


def test_an_answer_to_nothing_we_asked_is_left_alone():
    assert "resultType" not in result_of(Waiting().mend(answer(9)))


def test_each_request_is_answered_once():
    waiting = Waiting()
    waiting.note(request(5))
    waiting.mend(answer(5))
    assert len(waiting) == 0
    assert "resultType" not in result_of(waiting.mend(answer(5)))


def test_an_error_is_not_given_a_result_and_the_request_is_forgotten():
    waiting = Waiting()
    waiting.note(request(5))
    item = failure(5)
    assert waiting.mend(item) is item
    assert not hasattr(item.message, "result")
    assert len(waiting) == 0


def test_what_is_not_an_answer_is_handed_on_as_it_is():
    waiting = Waiting()
    waiting.note(request(5))
    oops = ConnectionResetError("gone")
    note = SessionMessage(
        message=types.JSONRPCNotification(jsonrpc="2.0", method="notifications/x", params={})
    )
    for thing in (oops, note, request(5), "text", None):
        assert waiting.mend(thing) is thing
    assert len(waiting) == 1  # still waiting for its answer / 还在等它的回答


def test_only_requests_going_out_are_noted():
    waiting = Waiting()
    waiting.note(answer(1))
    waiting.note(
        SessionMessage(
            message=types.JSONRPCNotification(
                jsonrpc="2.0", method="notifications/x", params={"_meta": {KEY: MODERN}}
            )
        )
    )
    waiting.note(ConnectionResetError())
    assert len(waiting) == 0


def test_a_request_that_is_never_answered_does_not_make_the_memory_grow_for_ever():
    waiting = Waiting()
    for number in range(WAITING_MAX + 25):
        waiting.note(request(number))
    assert len(waiting) == WAITING_MAX
    assert "resultType" not in result_of(waiting.mend(answer(0)))  # the oldest was let go
    assert result_of(waiting.mend(answer(WAITING_MAX + 24)))["resultType"] == "complete"


# ---- the transport around it -------------------------------------------------------------------
# ---- 它外面的那层传输 ----
class Far(AbstractAsyncContextManager):
    """A transport whose other end is the test."""

    def __init__(self):
        self.out_send, self.out_recv = anyio.create_memory_object_stream(32)  # server -> client
        self.in_send, self.in_recv = anyio.create_memory_object_stream(32)  # client -> server
        self.left: tuple | None = None

    async def __aenter__(self):
        return self.out_recv, self.in_send

    async def __aexit__(self, *exc):
        self.left = exc
        for stream in (self.out_send, self.out_recv, self.in_send, self.in_recv):
            stream.close()
        return None


async def test_what_is_written_arrives_unchanged_and_what_is_read_is_mended():
    far = Far()
    async with AssumeComplete(far) as (read, write):
        sent = request(7)
        await write.send(sent)
        assert await far.in_recv.receive() is sent
        await far.out_send.send(answer(7))
        assert result_of(await read.receive())["resultType"] == "complete"

        await write.send(request(8))
        await far.out_send.send(answer(8))
        async for item in read:
            assert result_of(item)["resultType"] == "complete"
            break


async def test_the_end_of_the_stream_is_still_the_end():
    far = Far()
    async with AssumeComplete(far) as (read, _write):
        far.out_send.close()
        assert [item async for item in read] == []
        with pytest.raises(anyio.EndOfStream):
            await read.receive()


class Source:
    """A read stream that keeps the sender's context, as the SDK's own streams do."""

    def __init__(self, last_context="ctx"):
        self.last_context = last_context
        self.closed = False
        self.seen = "something"
        self._hidden = "private to the stream underneath"

    async def receive(self):
        return "item"

    async def aclose(self):
        self.closed = True

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration


class Sink:
    def __init__(self):
        self.sent: list = []
        self.closed = False
        self._hidden = "private to the stream underneath"

    async def send(self, item, /):
        self.sent.append(item)

    async def aclose(self):
        self.closed = True


class Inner(AbstractAsyncContextManager):
    def __init__(self, read, write, verdict=None):
        self.streams = (read, write)
        self.verdict = verdict
        self.left: tuple | None = None

    async def __aenter__(self):
        return self.streams

    async def __aexit__(self, *exc):
        self.left = exc
        return self.verdict


async def test_the_senders_context_is_passed_on_for_a_transport_that_keeps_one():
    async with AssumeComplete(Inner(Source("here"), Sink())) as (read, _write):
        assert read.last_context == "here"
    async with AssumeComplete(Inner(Source(), Sink())) as (read, _write):
        assert read.last_context == "ctx"


async def test_a_transport_that_keeps_no_context_has_none_to_pass_on():
    async with AssumeComplete(Far()) as (read, _write):
        assert read.last_context is None


async def test_closing_either_end_closes_the_one_underneath():
    source, sink = Source(), Sink()
    async with AssumeComplete(Inner(source, sink)) as (read, write):
        await read.aclose()
        assert source.closed and not sink.closed
        await write.aclose()
    assert sink.closed


async def test_leaving_the_with_block_closes_both_ends_and_tells_the_transport_why():
    sink = Sink()
    inner = Inner(Source(), sink, verdict=True)
    boom = RuntimeError("boom")
    transport = AssumeComplete(inner)
    read, write = await transport.__aenter__()
    async with write:
        pass
    assert sink.closed
    assert await transport.__aexit__(RuntimeError, boom, None) is True  # the inner's own verdict
    assert inner.left == (RuntimeError, boom, None)
    del read


async def test_anything_else_the_streams_offer_is_still_there_but_nothing_private_leaks():
    source = Source()
    async with AssumeComplete(Inner(source, Sink())) as (read, write):
        assert read.seen == "something"
        with pytest.raises(AttributeError):
            read.nothing_like_it  # noqa: B018
        with pytest.raises(AttributeError):
            read._hidden  # noqa: B018
        with pytest.raises(AttributeError):
            write._hidden  # noqa: B018


async def test_every_transport_the_hub_opens_has_the_door(tmp_path):
    assert isinstance(
        stdio_transport(StdioServerParameters(command="nothing"), tmp_path / "log"), AssumeComplete
    )
    assert isinstance(
        http_transport("https://example.com/mcp", headers=None, timeout_s=1), AssumeComplete
    )
    assert isinstance(
        sse_transport("https://example.com/sse", headers=None, timeout_s=1), AssumeComplete
    )


# ---- the whole way, through a connection ------------------------------------------------------
# ---- 走完全程，通过一个连接 ----
async def test_a_server_that_forgets_the_word_can_still_be_called():
    far = Far()
    asked: list[str] = []

    async def peer():
        async for item in far.in_recv:
            message = item.message
            if not isinstance(message, types.JSONRPCRequest):
                continue
            asked.append(message.method)
            if message.method == "tools/list":
                result = {
                    "tools": [{"name": "t", "inputSchema": {"type": "object"}}],
                    "ttlMs": 0,
                    "cacheScope": "private",
                }
            else:
                result = {"content": [{"type": "text", "text": "hello"}]}  # no resultType
            await far.out_send.send(answer(message.id, **result))

    task = asyncio.create_task(peer())
    conn = ClientConnection(AssumeComplete(far), name="forgetful", mode=MODERN, connect_timeout_s=5)
    try:
        await conn.start()
        result = await conn.call_tool("t", {}, limit_s=5)
        assert result.content[0].text == "hello" and not result.is_error  # type: ignore[union-attr]
        assert "tools/call" in asked
    finally:
        await conn.aclose()
        task.cancel()
