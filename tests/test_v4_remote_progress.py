"""Progress is a transient numeric signal for one authorized call."""

from __future__ import annotations

import asyncio
from contextvars import ContextVar

import mcp_types as types
import pytest
from mcp.server.mcpserver import Context, MCPServer

from personal_agent.plugins import mcp_conn
from test_v4_remote import connected


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_progress_is_numeric_monotone_and_does_not_complete_the_tool(mode, caplog):
    peer = MCPServer("meter")
    events = []
    done = asyncio.Event()
    finish = asyncio.Event()

    @peer.tool()
    async def measure(ctx: Context) -> str:
        for current, total in (
            (0, None),
            (True, 3),
            (-1, 1),
            (1, True),
            (1, "bad"),
            (1, 0),
            (8, 3),
            (1, float("nan")),
            (float("inf"), 8),
            (2, 3),
            (1, 3),
            (3, 3),
        ):
            await ctx.report_progress(current, total, "private-progress-marker")
        await finish.wait()
        return "done"

    def receive(*values):
        events.append(values)
        if values == (3, 3):
            done.set()

    def bind():
        return mcp_conn.CallHooks(lambda: None, receive)

    async with connected(peer, handlers=mcp_conn.Handlers(bind_call=bind), mode=mode) as conn:
        call = asyncio.create_task(conn.call_tool("measure", {}, limit_s=2))
        try:
            await asyncio.wait_for(done.wait(), 1)
            assert events == [(0.0, None), (2.0, 3.0), (3.0, 3.0)]
            assert not call.done()
        finally:
            finish.set()
            await call
    assert "private-progress-marker" not in caplog.text


async def test_two_runs_do_not_share_current_or_late_callbacks(monkeypatch):
    owner = ContextVar("owner")
    events = {"a": [], "b": []}
    started = {key: asyncio.Event() for key in events}
    finish = {key: asyncio.Event() for key in events}
    revoked = set()
    held = {}
    bindings = []

    def bind():
        key = owner.get()
        bindings.append(key)

        def check():
            if key in revoked:
                raise PermissionError("private-run")

        return mcp_conn.CallHooks(check, lambda *values: events[key].append(values))

    async def call_tool(self, name, arguments, *, progress_callback, **kw):
        key = arguments["key"]
        held[key] = progress_callback
        started[key].set()
        await finish[key].wait()
        return types.CallToolResult(content=[])

    async def invoke(conn, key):
        owner.set(key)
        return await conn.call_tool("measure", {"key": key}, limit_s=1)

    monkeypatch.setattr(mcp_conn.Client, "call_tool", call_tool)
    async with connected(MCPServer("meter"), handlers=mcp_conn.Handlers(bind_call=bind)) as conn:
        a, b = (asyncio.create_task(invoke(conn, key)) for key in events)
        await asyncio.wait_for(asyncio.gather(*(x.wait() for x in started.values())), 1)
        await held["b"](1, 2, "hidden")
        await held["a"](7, None, "hidden")
        finish["a"].set()
        await a
        await held["a"](9, None, "late")
        revoked.add("b")
        await held["b"](2, 2, "revoked")
        finish["b"].set()
        with pytest.raises(mcp_conn.McpOperationError, match="stale"):
            await b
    assert sorted(bindings) == ["a", "b"]
    assert events == {"a": [(7.0, None)], "b": [(1.0, 2.0)]}


async def test_no_opt_in_means_no_progress_token():
    peer = MCPServer("silent")
    calls = []

    @peer.tool()
    async def measure(ctx: Context) -> str:
        calls.append((ctx.request_context.meta or {}).get("progressToken"))
        return "done"

    async with connected(peer) as conn:
        assert not (await conn.call_tool("measure", {}, limit_s=1)).is_error
    assert calls == [None]
