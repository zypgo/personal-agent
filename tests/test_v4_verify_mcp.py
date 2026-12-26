"""Memory-transport SDK end to end, from an owner request to Web frames and tool output.

用 MCP SDK 的内存对端连接本人 Web 请求、临时进度与工具结果，不开监听。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing, closing

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call
from mcp.server.mcpserver import Context, MCPServer
from starlette.requests import Request

from mcp_servers import real_factory
from personal_agent.channels.ingress import Ingress
from personal_agent.channels.web.api import WebApi
from personal_agent.channels.web.channel import WebChannel
from personal_agent.config import Config
from personal_agent.core.dispatcher import Dispatcher
from personal_agent.core.worker import Worker
from web_fake import Web

PRIVATE = "private-progress-text"
RESULT = "synthetic-reading-719"
TOOL = "mcp__sample__measure"


async def subscribe(web):
    app = web.app
    api = WebApi(app, Ingress(app), stop=asyncio.Event(), secure=False)
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/stream",
            "headers": [(b"cookie", f"pa_session={web.token()}".encode())],
            "query_string": f"after={app.transcript.last_id()}".encode(),
        },
        receive=asyncio.Queue().get,
    )
    stream = (await api.stream(request)).body_iterator
    assert b"retry:" in await anext(stream)
    hello = await anext(stream)
    assert b"event: hello" in hello and b"progress" not in hello
    return stream


async def next_progress(stream):
    async with asyncio.timeout(3):
        async for frame in stream:
            assert all(v.encode() not in frame for v in (PRIVATE, TOOL, RESULT))
            if b"event: mcp_progress" in frame:
                assert b"id:" not in frame
                return json.loads(frame.split(b"data: ", 1)[1])
    raise AssertionError("The stream closed before the progress update.")


def receipt(items):
    (result,) = [i for i in items if i.get("type") == "function_call_output"]
    assert result["call_id"] == "reading"
    assert RESULT in result["output"] and PRIVATE not in result["output"]
    return result["output"]


@pytest.mark.parametrize("protocol", ["auto", "legacy"])
async def test_real_tool_progress_stays_ephemeral_and_the_receipt_reaches_the_model_once(
    protocol, make_app
):
    server = MCPServer("sample")
    release = asyncio.Event()
    calls = []

    @server.tool()
    async def measure(ctx: Context) -> str:
        calls.append("measure")
        await ctx.report_progress(2, 5, message=PRIVATE)
        await release.wait()
        return RESULT

    settings = {
        "name": "sample",
        "command": "unused",
        "protocol": protocol,
        "pin": "auto",
        "read_only": ["measure"],
    }
    config = Config.model_validate({"mcp": {"servers": [settings]}})
    model = ScriptedModel(
        [[function_call(TOOL, {}, call_id="reading")], [assistant_message("合成测量已完成。")]]
    )
    app = make_app(model, config=config, mcp_factory=real_factory(("sample", server)))
    try:
        web = Web(app)
        with closing(web.client):
            web.pair()
            assert (
                web.send("测量样本", client_id="sample-measure-0001").json()["status"] == "queued"
            )
            async with aclosing(await subscribe(web)) as stream:
                worker = asyncio.create_task(Worker(app).run_once())
                try:
                    assert await next_progress(stream) == {"progress": 2, "total": 5}
                    assert calls == ["measure"] and len(model.calls) == 1
                    assert not app.outbox.recent()
                    async with aclosing(await subscribe(web)):
                        pass  # A new subscription cannot replay a live frame in hello.
                finally:
                    release.set()
                    finished = await asyncio.wait_for(worker, timeout=5)
                assert finished and finished.failure is None
                assert app.live.mcp_progress_run() is None
                assert await next_progress(stream) == {}

            assert calls == ["measure"] and len(model.calls) == 2
            assert receipt(model.calls[1].input) == receipt(app.sessions.items("main"))
            report = await Dispatcher(app, {"web": WebChannel(app)}).deliver_once()
            assert len(report.sent) == 1
            history = web.client.get("/api/history")
            assert [t["text"] for t in history.json()["turns"]] == ["测量样本", "合成测量已完成。"]
            assert all(v not in history.text for v in (PRIVATE, RESULT, TOOL, "mcp_progress"))
    finally:
        await app.stop_services()
