"""Protocol-level acceptance checks through Hub, the official SDK and in-memory peers."""

from __future__ import annotations

from types import SimpleNamespace

import mcp_types as types
import pytest
from mcp.server import Server
from mcp.server.mcpserver import Context, MCPServer
from mcp.shared.exceptions import MCPError

from mcp_servers import real_factory
from personal_agent.config import Config
from personal_agent.harness.runctx import Origin, RunContext
from personal_agent.plugins.mcp_catalog import McpAccessError
from personal_agent.plugins.mcp_conn import CompletionPage
from test_v4_remote_skills import TEXT, URI, SkillsPeer


@pytest.fixture
async def at_hub(make_app):
    apps = []

    def connect(server, **options):
        cfg = Config.model_validate(
            {
                "mcp": {
                    "servers": [
                        {
                            "name": "demo",
                            "command": "never-started",
                            "listen": False,
                            "resources": True,
                            **options,
                        }
                    ]
                }
            }
        )
        app = make_app(config=cfg, mcp_factory=real_factory(("demo", server)))
        apps.append(app)
        rc = RunContext(app, "test-run", "test-session", "full", Origin("web"))
        return app, SimpleNamespace(context=rc, tool_call_id="first")

    yield connect
    for app in apps:
        await app.stop_services()


async def test_a_review_of_the_template_alone_authorizes_exactly_one_completion(at_hub):
    packets = []
    changed = False
    template = "demo://items/{id}"

    async def resources(ctx, params):
        cursor = params.cursor if params else None
        packets.append(("resources", cursor))
        if changed:
            return types.ListResourcesResult(
                resources=[types.Resource(uri="demo://other", name="new")]
            )
        return types.ListResourcesResult(resources=[], next_cursor=None if cursor else "second")

    async def templates(ctx, params):
        packets.append(("templates", None))
        return types.ListResourceTemplatesResult(
            resource_templates=[types.ResourceTemplate(uri_template=template, name="item")]
        )

    async def prompts(ctx, params):
        cursor = params.cursor if params else None
        packets.append(("prompts", cursor))
        if changed:
            return types.ListPromptsResult(prompts=[types.Prompt(name="new")])
        return types.ListPromptsResult(prompts=[], next_cursor=str(int(cursor or "0") + 1))

    async def complete(ctx, params):
        packets.append(("complete", (params.ref.uri, params.argument.name, params.argument.value)))
        return types.CompleteResult(completion=types.Completion(values=["accepted"], has_more=True))

    server = Server(
        "demo",
        on_list_resources=resources,
        on_list_resource_templates=templates,
        on_list_prompts=prompts,
        on_completion=complete,
    )
    app, ctx = at_hub(server)
    hub = app.mcp
    report = await hub.inspect("demo")
    assert report.catalog_kinds == ("templates",)
    assert report.catalog_checked == ("resources", "templates")
    assert report.catalog_failed == ("prompts",)
    assert packets[:3] == [("resources", None), ("resources", "second"), ("templates", None)]
    assert len(packets) == 23
    await hub.stop()
    assert hub.pin_catalog("demo", report) == 1
    changed = True
    await hub.prepare()
    packets.clear()
    rc = ctx.context
    with pytest.raises(McpAccessError):
        await hub.read_resource("demo", "demo://other", rc=rc)
    with pytest.raises(McpAccessError):
        await hub.get_prompt("demo", "new", rc=rc)
    with pytest.raises(McpAccessError):
        await hub.complete("demo", "prompt", "new", "id", "", rc=rc)
    assert not [p for p in packets if p[0] != "templates"]
    page = await hub.complete("demo", "template", template, "id", "", rc=rc)
    assert page == CompletionPage(("accepted",), True)
    assert [p for p in packets if p[0] == "complete"] == [("complete", (template, "id", ""))]


async def test_only_an_opted_in_owner_inspection_can_fetch_the_preview(at_hub):
    peer = SkillsPeer()
    app, ctx = at_hub(peer.server, skills=True)
    hub = app.mcp
    await hub.inspect("demo")
    with pytest.raises(McpAccessError):
        await hub.page("demo", "skills", owner_cli=True)
    assert not peer.requests
    report = await hub.inspect("demo", skills=True)
    assert report.facts.skills
    with pytest.raises(McpAccessError):
        await hub.page("demo", "skills", rc=ctx.context)
    [item] = (await hub.page("demo", "skills", owner_cli=True)).items
    assert item.uri == URI
    assert (await hub.preview_skill("demo", URI, owner_cli=True)).text == TEXT
    await hub.stop()
    with pytest.raises(McpAccessError):
        await hub.preview_skill("demo", URI, owner_cli=True)
    assert peer.requests == [("skills/list", None), ("skills/get", URI)]
    assert peer.reads == [URI]


async def test_header_mismatch_marks_hub_for_review_without_second_packet(at_hub):
    peer = MCPServer("demo")
    calls = []

    @peer.tool()
    def write() -> str:
        raise AssertionError("the peer rejects the outdated schema")

    async def mismatch(message, send):
        calls.append(message.method)
        if message.method == "tools/call":
            raise MCPError(types.HEADER_MISMATCH, "private-schema")
        return await send(message)

    peer.middleware.append(mismatch)
    app, ctx = at_hub(peer, pin="auto")
    await app.mcp.prepare()
    calls.clear()
    result = await app.mcp._call(ctx, "demo", "write", "{}")
    assert result.error and result.effect_state == "unknown" and "private-schema" not in result
    assert calls == ["tools/call"]
    assert app.mcp.state_of("demo").suspect


async def test_real_progress_is_visible_only_during_its_original_run(at_hub):
    peer = MCPServer("demo")
    snapshots = []

    @peer.tool()
    async def measure(ctx: Context) -> str:
        await ctx.report_progress(2, 10, "private-message")
        snapshots.append(app.live.mcp_progress_snapshot("test-run"))
        return "ok"

    app, owner = at_hub(peer, pin="auto")
    await app.mcp.prepare()
    result = await app.mcp._call(owner, "demo", "measure", "{}")
    assert not result.error
    assert snapshots == [{"progress": 2, "total": 10}]
    assert app.live.mcp_progress_snapshot("test-run") is None
