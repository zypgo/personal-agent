"""Offline MCP trust, catalog and projection boundaries. No network or child processes."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

import mcp_types as types
import pytest
from pydantic import ValidationError

from mcp_fakes import FakeServer, factory_for, tool
from personal_agent.config import Config, McpServerConfig, ModelCapabilities
from personal_agent.harness.runctx import Origin, RunContext
from personal_agent.plugins import mcp_auth
from personal_agent.plugins.mcp import McpAccessError, McpLoginUnverified, McpLogoutError
from personal_agent.plugins.mcp_conn import (
    SKILLS_EXTENSION,
    CompletionPage,
    McpOperationError,
    ServerFacts,
)
from personal_agent.plugins.mcp_convert import (
    UnsupportedSchema,
    model_view,
    parameters_schema,
    render_result,
)
from personal_agent.plugins.mcp_skills import SkillItem, SkillPage, SkillPreview
from personal_agent.plugins.mcp_tasks import (
    TASKS_EXTENSION,
    CreateTaskResult,
    ProductResult,
    TaskReceipt,
)


@pytest.fixture
async def wired(make_app):
    apps = []

    def build(fake, *, pin="auto", refresh_s=5, **config):
        factory, _ = factory_for(fake)
        entry = {"name": fake.name, "command": "unused", "pin": pin, **config}
        cfg = Config.model_validate({"mcp": {"servers": [entry], "refresh_s": refresh_s}})
        app = make_app(config=cfg, mcp_factory=factory)
        apps.append(app)
        return app

    yield build
    for app in apps:
        await app.stop_services()


def context(app, profile="full"):
    rc = RunContext(app, "run-1", "chat-1", profile, Origin("web"))
    return SimpleNamespace(context=rc, tool_call_id="call-1")


@pytest.mark.parametrize("value", [False, 0, "", [], {}, None])
def test_present_json_is_not_an_empty_result(value):
    result = types.CallToolResult.model_validate({"content": [], "structuredContent": value})
    assert render_result(result, room=100).text == json.dumps(value)
    assert "nothing" in render_result(types.CallToolResult(content=[]), room=100).text


async def test_catalog_without_tools_never_calls_tools_list(wired):
    fake = FakeServer(facts=ServerFacts(protocol="2026-07-28", resources=True))
    fake.list_error = AssertionError("tools not advertised")
    app = wired(fake, pin="ask")
    report = await app.mcp.inspect(fake.name)
    assert fake.listings == 0
    assert report.status == "connected"


async def test_revoked_pin_rejects_old_function_before_send(wired):
    fake = FakeServer(tools=[tool("write")])
    app = wired(fake)
    await app.mcp.prepare()
    fn = app.tools.get("mcp__fake__write").tool.on_invoke_tool
    app.mcp.pins.forget(fake.name)
    result = await fn(context(app), "{}")
    assert fake.calls == []
    assert result.error


async def test_refresh_deadline_overrides_long_sdk_cache(wired, clock):
    fake = FakeServer(tools=[tool("read")])
    app = wired(fake)
    await app.mcp.prepare()
    clock.advance(4)
    await app.mcp.prepare()
    assert fake.fresh_listings == 1
    clock.advance(2)
    await app.mcp.prepare()
    assert fake.fresh_listings == 2


def test_model_window_and_skills_require_explicit_settings():
    assert ModelCapabilities().context_window is None
    assert ModelCapabilities(context_window=8192).context_window == 8192
    for invalid in (True, False, -1, 0, 1.5, "1024"):
        with pytest.raises(ValidationError):
            ModelCapabilities(context_window=invalid)
    assert not McpServerConfig(name="test", command="unused").skills
    with pytest.raises(ValidationError):
        McpServerConfig(name="test", command="unused", skills="yes")


class Catalog(FakeServer):
    def __init__(self, **caps):
        super().__init__(facts=ServerFacts(protocol="2026-07-28", **caps))
        self.packets = []
        self.pages = {}
        self.preview = None

    def fetch(self, kind, cursor):
        self.packets.append((kind, cursor))
        result = self.pages[kind, cursor]
        if isinstance(result, BaseException):
            raise result
        return result

    async def list_resources(self, cursor=None):
        return self.fetch("resources", cursor)

    async def list_resource_templates(self, cursor=None):
        return self.fetch("templates", cursor)

    async def list_prompts(self, cursor=None):
        return self.fetch("prompts", cursor)

    async def list_skills(self, cursor=None):
        return self.fetch("skills", cursor)

    async def preview_skill(self, uri):
        self.packets.append(("preview", uri))
        return self.preview

    async def read_resource(self, uri):
        self.packets.append(("read", uri))
        return types.ReadResourceResult(contents=[types.TextResourceContents(uri=uri, text="ok")])

    async def get_prompt(self, name, arguments=None):
        self.packets.append(("prompt", name, arguments))
        return types.GetPromptResult(messages=[])

    async def complete(self, kind, target, argument, value):
        self.packets.append(("complete", kind, target, argument, value))
        return CompletionPage(("first", "second"), True)


RESOURCE = types.Resource(name="one", uri="notes://one")
TEMPLATE = types.ResourceTemplate(name="template", uri_template="notes://items/{id}")
PROMPT = types.Prompt(name="hello", arguments=[types.PromptArgument(name="who", required=True)])


def resources(*items, cursor=None):
    return types.ListResourcesResult(resources=list(items), next_cursor=cursor)


def templates(*items, cursor=None):
    return types.ListResourceTemplatesResult(resource_templates=list(items), next_cursor=cursor)


def prompts(*items, cursor=None):
    return types.ListPromptsResult(prompts=list(items), next_cursor=cursor)


async def test_only_the_reviewed_kind_is_granted_even_after_new_content(wired):
    fake = Catalog(resources=True, prompts=True, completions=True)
    fake.pages["resources", None] = resources(cursor="secret-cursor")
    fake.pages["resources", "secret-cursor"] = resources()
    fake.pages["templates", None] = templates(TEMPLATE)
    for i in range(20):
        fake.pages["prompts", str(i) if i else None] = prompts(cursor=str(i + 1))
    app = wired(fake, pin="ask")
    hub = app.mcp
    await hub.prepare()
    assert fake.connects == 0
    report = await hub.inspect("fake")
    assert report.has_resources and report.has_templates and not report.has_prompts
    assert report.catalog_kinds == ("templates",)
    assert report.catalog_checked == ("resources", "templates")
    assert report.catalog_failed == ("prompts",)
    assert fake.packets[:3] == [
        ("resources", None),
        ("resources", "secret-cursor"),
        ("templates", None),
    ]
    assert len(fake.packets) == 23
    await hub.stop()
    assert not hub.report("fake").catalog_checked
    assert hub.pin_catalog("fake", report) == 1
    assert not hub.pins.count("fake")
    assert hub.summaries()[0].catalog_grants == ("templates",)

    fake.pages["resources", None] = resources(RESOURCE)
    fake.pages["prompts", None] = prompts(PROMPT)
    again = await hub.inspect("fake")
    assert again.catalog_kinds == ("resources", "templates", "prompts")
    fake.packets.clear()
    await hub.prepare()
    assert fake.packets == [("templates", None)]
    rc = context(app).context
    assert not hub.offers(hub.state_of("fake"), "resources", "full")
    with pytest.raises(McpAccessError):
        await hub.read_resource("fake", str(RESOURCE.uri), rc=rc)
    with pytest.raises(McpAccessError):
        await hub.get_prompt("fake", "hello", {"who": "x"}, rc=rc)
    with pytest.raises(McpAccessError):
        await hub.complete("fake", "prompt", "hello", "who", "", rc=rc)
    with pytest.raises(McpAccessError):
        await hub.complete("fake", "template", "notes://other/{id}", "id", "", rc=rc)
    assert not any(
        p[0] in {"read", "prompt", "complete", "skills", "preview"} for p in fake.packets
    )
    await hub.read_resource("fake", "notes://items/42", rc=rc)
    assert fake.packets[-1] == ("read", "notes://items/42")
    page = await hub.complete("fake", "template", TEMPLATE.uri_template, "id", "", rc=rc)
    assert page.values == ("first", "second") and page.has_more
    assert [p for p in fake.packets if p[0] == "complete"] == [
        ("complete", "template", TEMPLATE.uri_template, "id", "")
    ]


@pytest.mark.parametrize(
    "change",
    [
        "wrong-server",
        "mutated",
        "expanded",
        "duplicate",
        "contradiction",
        "expired",
        "target",
        "source",
        "revoked",
    ],
)
async def test_review_ticket_is_limited_to_the_actual_snapshot(wired, clock, change):
    fake = Catalog(prompts=True, tools=True)
    fake.tools = [tool("one")]
    fake.pages["prompts", None] = prompts(PROMPT)
    app = wired(fake, pin="ask")
    hub = app.mcp
    report = await hub.inspect("fake")
    await hub.stop()
    if change == "wrong-server":
        report = replace(report, name="other")
    elif change == "mutated":
        report.tools[0].definition["description"] = "not shown"
    elif change == "expanded":
        report = replace(report, catalog_kinds=("resources", "prompts"))
    elif change == "duplicate":
        report = replace(report, catalog_kinds=("prompts", "prompts"))
    elif change == "contradiction":
        report = replace(report, catalog_failed=("prompts",))
    elif change == "expired":
        clock.advance(301)
    elif change == "target":
        state = hub.state_of("fake")
        state.config = state.config.model_copy(update={"command": "elsewhere"})
    elif change == "source":
        hub = wired(fake, pin="ask").mcp
    elif change == "revoked":
        hub.pins.forget("fake")
    before = hub.pins.fingerprint("fake")
    with pytest.raises(McpAccessError):
        hub.pin_catalog("fake", report)
    with pytest.raises(McpAccessError):
        hub.pin("fake", report)
    assert before == hub.pins.fingerprint("fake")
    assert hub.catalog_revision("fake") is None
    assert not hub.pins.count("fake")


async def test_new_listing_invalidates_catalog_review_but_cannot_replace_a_shown_tool(wired):
    fake = Catalog(prompts=True, tools=True)
    fake.tools = [tool("original")]
    fake.pages["prompts", None] = prompts(PROMPT)
    hub = wired(fake, pin="ask").mcp
    report = await hub.inspect("fake")
    await hub.stop()
    fake.pages["prompts", None] = prompts()
    fake.tools = [tool("new")]
    assert (await hub.inspect("fake")).catalog_kinds == ()
    await hub.stop()
    with pytest.raises(McpAccessError, match="stale"):
        hub.pin_catalog("fake", report)
    assert hub.pin("fake", report) == 1
    assert list(hub.pins.for_server("fake")) == ["original"]
    await hub.prepare()
    assert not hub.offers(hub.state_of("fake"), "tools", "full")
    assert hub.catalog_revision("fake") is None


async def test_competing_review_and_revocation_are_atomic(wired):
    fake = Catalog(prompts=True)
    fake.pages["prompts", None] = prompts(PROMPT)
    first = wired(fake, pin="ask").mcp
    second = wired(fake, pin="ask").mcp
    a = await first.inspect("fake")
    b = await second.inspect("fake")
    await first.stop()
    await second.stop()
    assert first.pin_catalog("fake", a) == 1
    rev = first.catalog_revision("fake")
    with pytest.raises(McpAccessError, match="stale"):
        second.pin_catalog("fake", b)
    assert rev == second.catalog_revision("fake")
    fresh = await second.inspect("fake")
    await second.stop()
    assert second.pin_catalog("fake", fresh) == 1
    assert not first.forget_catalog("fake", expected_revision=rev)
    current = first.catalog_revision("fake")
    assert current and current != rev
    assert first.forget_catalog("fake", expected_revision=current)
    assert not first.forget_catalog("fake", expected_revision=current)
    assert not second.catalog_revision("fake")
    fake.packets.clear()
    await first.prepare()
    await second.prepare()
    assert not fake.packets and fake.connects == 3


async def test_auto_cannot_inherit_a_changed_source_or_revoked_access(wired):
    fake = FakeServer(tools=[tool("read")])
    app = wired(fake, args=["one"])
    await app.mcp.prepare()
    assert app.mcp.pins.count("fake") == 1
    await app.mcp.stop()
    other = wired(fake, args=["two"])
    await other.mcp.prepare()
    assert fake.connects == 1
    assert not other.mcp.summaries()[0].reviewed_tools
    assert other.mcp.diagnostics()["status"] == "review"
    other.mcp.pins.forget("fake")
    await app.mcp.prepare()
    assert fake.connects == 1
    assert not app.mcp.pins.count("fake")


async def test_effective_target_change_and_legacy_rows_require_review(wired):
    fake = FakeServer(tools=[tool("read")])
    app = wired(fake, args=["$" + "{MCP_SYNTHETIC}"])
    app.mcp._environ = {"MCP_SYNTHETIC": "synthetic-A"}
    await app.mcp.prepare()
    original = app.tools.get("mcp__fake__read").tool.on_invoke_tool
    app.mcp._environ["MCP_SYNTHETIC"] = "synthetic-B"
    result = await original(context(app), "{}")
    assert result.effect_state == "not_started" and not fake.calls
    await app.mcp.prepare()
    assert fake.connects == 1
    value = app.db.kv_get("mcp.auth.v1:fake")
    assert "synthetic-A" not in value and "synthetic-B" not in value
    app.db.execute("DELETE FROM kv WHERE key = ?", ("mcp.auth.v1:fake",))
    app.mcp._environ["MCP_SYNTHETIC"] = "synthetic-A"
    await app.mcp.prepare()
    assert app.mcp.diagnostics()["status"] == "review"
    assert fake.connects == 1


async def reviewed(wired, fake, **kwargs):
    app = wired(fake, pin="ask", **kwargs)
    report = await app.mcp.inspect(fake.name)
    await app.mcp.stop()
    assert app.mcp.pin_catalog(fake.name, report) == len(report.catalog_kinds)
    await app.mcp.prepare()
    return app


async def test_cursor_never_leaves_its_actor_connection_or_domain(wired):
    fake = Catalog(resources=True, prompts=True)
    fake.pages["resources", None] = resources(RESOURCE, cursor="private-wire-token")
    fake.pages["resources", "private-wire-token"] = resources(cursor="next")
    fake.pages["resources", "next"] = resources(RESOURCE)
    fake.pages["templates", None] = templates(TEMPLATE)
    fake.pages["prompts", None] = prompts(PROMPT)
    app = await reviewed(wired, fake)
    hub = app.mcp
    rc = context(app).context
    page = await hub.page("fake", "resources", rc=rc)
    token = page.next_cursor
    assert token and "private-wire-token" not in repr(page)
    fake.packets.clear()
    other = RunContext(app, "run-2", "chat-2", "full", Origin("web"))
    for kind, who, ref in (
        ("templates", rc, token),
        ("prompts", rc, token),
        ("resources", other, token),
        ("resources", rc, "private-wire-token"),
    ):
        with pytest.raises(McpAccessError, match="invalid_cursor"):
            await hub.page("fake", kind, cursor=ref, rc=who)
    assert fake.packets == []
    end = await hub.page("fake", "resources", cursor=token, rc=rc)
    assert end.items == (RESOURCE,) and end.next_cursor is None
    assert fake.packets == [("resources", "private-wire-token"), ("resources", "next")]
    with pytest.raises(McpAccessError, match="invalid_cursor"):
        await hub.page("fake", "resources", cursor=token, rc=rc)
    token = (await hub.page("fake", "resources", rc=rc)).next_cursor
    await hub.stop()
    await hub.prepare()
    fake.packets.clear()
    with pytest.raises(McpAccessError, match="invalid_cursor"):
        await hub.page("fake", "resources", cursor=token, rc=rc)
    assert fake.packets == []


async def test_catalog_capped_pages_are_partial_and_never_used_as_unique_proof(wired):
    fake = Catalog(prompts=True)
    fake.pages["prompts", None] = prompts(*(types.Prompt(name=f"p{i}") for i in range(61)))
    app = await reviewed(wired, fake)
    rc = context(app).context
    page = await app.mcp.page("fake", "prompts", rc=rc)
    assert len(page.items) == 60 and page.truncated
    with pytest.raises(McpAccessError, match="limit"):
        await app.mcp.get_prompt("fake", "p1", rc=rc)
    assert not any(op[0] == "prompt" for op in fake.packets)


async def test_loop_failure_and_undeclared_capabilities_do_not_mean_empty(wired):
    fake = Catalog(prompts=True, resources=True)
    fake.pages["resources", None] = resources(cursor="opaque")
    fake.pages["resources", "opaque"] = resources(cursor="opaque")
    fake.pages["templates", None] = RuntimeError("do not display")
    fake.pages["prompts", None] = prompts(cursor="later")
    fake.pages["prompts", "later"] = prompts(PROMPT)
    app = wired(fake, pin="ask")
    report = await app.mcp.inspect("fake")
    assert report.catalog_failed == ("resources", "templates")
    assert report.catalog_checked == report.catalog_kinds == ("prompts",)
    assert not report.error and "do not display" not in repr(report)
    fake.facts = replace(fake.facts, capabilities_known=False)
    fake.packets.clear()
    unknown = await app.mcp.inspect("fake")
    assert not any((unknown.catalog_checked, unknown.catalog_kinds, unknown.catalog_failed))
    assert not fake.packets and not fake.listings


async def test_failed_and_unknown_operations_are_not_retried_or_exposed(wired):
    fake = Catalog(prompts=True)
    fake.pages["prompts", None] = prompts(PROMPT)
    app = await reviewed(wired, fake)
    rc = context(app).context
    fake.packets.clear()
    for why in (
        RuntimeError("private-address-in-error"),
        TimeoutError("secret"),
        McpOperationError("stale"),
    ):
        fake.pages["prompts", None] = why
        with pytest.raises(McpAccessError) as error:
            await app.mcp.page("fake", "prompts", rc=rc)
        assert str(error.value) in ("unavailable", "stale")
        assert error.value.timed_out is isinstance(why, TimeoutError)
    assert len(fake.packets) == 3
    fake.pages["prompts", None] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await app.mcp.page("fake", "prompts", rc=rc)
    assert len(fake.packets) == 4


async def test_no_implicit_model_or_owner_access_and_no_unknown_prompt_arguments(wired):
    fake = Catalog(prompts=True, completions=True)
    fake.pages["prompts", None] = prompts(PROMPT)
    app = await reviewed(wired, fake)
    hub = app.mcp
    rc = context(app).context
    fake.packets.clear()
    for kwargs in (
        {},
        {"owner_cli": True},
        {"rc": rc, "owner_cli": True},
        {"rc": context(app, "untrusted").context},
        {"rc": SimpleNamespace(profile="full")},
    ):
        with pytest.raises(McpAccessError):
            await hub.page("fake", "prompts", **kwargs)
    assert not fake.packets
    with pytest.raises(McpAccessError):
        await hub.get_prompt("fake", "hello", {"other": "new content"}, rc=rc)
    with pytest.raises(McpAccessError):
        await hub.complete("fake", "prompt", "hello", "unknown", "", rc=rc)
    assert not any(p[0] in {"complete", "prompt"} for p in fake.packets)
    await hub.get_prompt("fake", "hello", {"who": "someone"}, rc=rc)
    assert fake.packets[-1] == ("prompt", "hello", {"who": "someone"})
    await hub.complete("fake", "prompt", "hello", "who", "", rc=rc)
    assert fake.packets[-1] == ("complete", "prompt", "hello", "who", "")
    app.sessions.clear(rc.session_key)
    fake.packets.clear()
    with pytest.raises(McpAccessError, match="stale"):
        await hub.page("fake", "prompts", rc=rc)
    assert not fake.packets


async def test_legacy_task_claim_is_not_a_negotiation(wired):
    fake = FakeServer(
        tools=[tool("work")],
        facts=ServerFacts(protocol="2026-07-28", tools=True, extensions=(TASKS_EXTENSION,)),
    )
    app = wired(fake)
    await app.mcp.prepare()
    assert not app.mcp.offers(app.mcp.state_of("fake"), "tasks", "full")
    assert "mcp_hub" not in app.tools.names()
    assert not app.mcp.diagnostics()["capabilities"]["tasks"]


async def test_stale_or_unidentified_function_cannot_send_even_after_reapproval(wired):
    fake = FakeServer(tools=[tool("write")])
    app = wired(fake)
    hub = app.mcp
    await hub.prepare()
    definition = app.tools.get("mcp__fake__write")
    old = definition.tool.on_invoke_tool
    for who in (None, SimpleNamespace(context=None), context(app, "untrusted")):
        assert (await old(who, "{}")).effect_state == "not_started"
    assert definition.effect == "may_write" and definition.definition_id
    hub.pins.forget("fake")
    assert (await old(context(app), "{}")).effect_state == "not_started"
    current = await hub.inspect("fake")
    assert hub.pin("fake", current) == 1
    await hub.prepare()
    assert (await old(context(app), "{}")).effect_state == "not_started"
    assert not fake.calls
    new = app.tools.get("mcp__fake__write")
    assert new.definition_id != definition.definition_id
    result = await new.tool.on_invoke_tool(context(app), "{}")
    assert not result.error and result.effect_state == "acknowledged"
    assert fake.calls == [("write", {})]


async def test_generation_expiry_and_tool_change_invalidate_active_functions(wired, clock):
    fake = FakeServer(tools=[tool("one")])
    app = wired(fake)
    hub = app.mcp
    await hub.prepare()
    original = app.tools.get("mcp__fake__one")
    clock.advance(5)
    assert (await original.tool.on_invoke_tool(context(app), "{}")).effect_state == "not_started"
    assert hub.diagnostics()["status"] == "stale"
    await hub.prepare()
    assert (await original.tool.on_invoke_tool(context(app), "{}")).effect_state == "not_started"
    new = app.tools.get("mcp__fake__one")
    assert new.definition_id == original.definition_id
    fake.announced.add("tools")
    assert (await new.tool.on_invoke_tool(context(app), "{}")).effect_state == "not_started"
    assert not fake.calls
    await hub.prepare()
    assert fake.fresh_listings == 3
    assert not (await app.mcp._call(context(app), "fake", "one", "{}")).error


async def test_tool_output_only_change_is_reviewable_and_old_closure_is_unusable(wired):
    original = tool("job", properties={"q": {"type": "string", "x-mcp-header": "Query"}})
    original.output_schema = {"type": "string"}
    fake = FakeServer(tools=[original])
    app = wired(fake)
    await app.mcp.prepare()
    fn = app.tools.get("mcp__fake__job").tool.on_invoke_tool
    before = app.mcp.report("fake").tools[0]
    assert any("x-mcp-header" in line for line in model_view(before.definition))
    assert any("output schema:" in line for line in model_view(before.definition))
    original.output_schema = {"type": "integer"}
    fake.announced.add("tools")
    await app.mcp.prepare()
    after = app.mcp.report("fake").tools[0]
    assert before.definition["outputSchema"] == {"type": "string"}
    assert before.digest != after.digest and not after.offered
    assert app.mcp.diagnostics()["status"] == "review"
    assert "mcp__fake__job" not in app.tools.names()
    assert (await fn(context(app), "{}")).effect_state == "not_started"
    assert not fake.calls


async def test_no_result_or_progress_crosses_a_session_clear(wired):
    fake = FakeServer(tools=[tool("write")])
    app = wired(fake)
    ctx = context(app)
    rc = ctx.context
    hub = app.mcp
    await hub.prepare()
    hooks = []

    async def send(_):
        hook = fake.handlers.bind_call()
        hooks.append(hook)
        hook.progress(2, 10)
        assert app.live.mcp_progress_snapshot(rc.run_id) == {"progress": 2, "total": 10}
        app.sessions.clear(rc.session_key)
        with pytest.raises(McpAccessError, match="stale"):
            hook.require_current()
        assert app.live.mcp_progress_run() is None
        hook.progress(3, 10)
        return types.CallToolResult(content=[types.TextContent(text="must not appear")])

    fake.answers["write"] = send
    result = await hub._call(ctx, "fake", "write", "{}")
    assert result.error and result.effect_state == "unknown"
    assert "must not appear" not in result
    assert len(fake.calls) == 1
    assert app.live.mcp_progress_snapshot(rc.run_id) is None
    hooks[0].progress(10, 10)
    assert app.live.mcp_progress_run() is None
    with pytest.raises(McpAccessError, match="stale"):
        hooks[0].require_current()
    assert (await hub._call(ctx, "fake", "write", "{}")).effect_state == "not_started"
    assert len(fake.calls) == 1


async def test_numeric_progress_only_while_the_exact_personal_web_call_is_active(wired):
    fake = FakeServer(tools=[tool("one")])
    app = wired(fake)
    await app.mcp.prepare()
    ctx = context(app)
    late = []

    def answer(_):
        hooks = fake.handlers.bind_call()
        late.append(hooks.progress)
        for n, total in (
            (True, 1),
            (-1, 2),
            (float("nan"), 2),
            (float("inf"), None),
            (1, False),
            (1, 0),
            (20, 10),
            (2, float("nan")),
            (2**53, None),
            (1, 2**53),
            (10**500, None),
        ):
            hooks.progress(n, total)
        assert app.live.mcp_progress_run() is None
        hooks.progress(3, None)
        hooks.progress(2, 10)
        assert app.live.mcp_progress_snapshot("run-1") == {"progress": 3}
        return types.CallToolResult(content=[])

    fake.answers["one"] = answer
    assert not (await app.mcp._call(ctx, "fake", "one", "{}")).error
    assert app.live.mcp_progress_run() is None
    late[0](4, 10)
    assert app.live.mcp_progress_run() is None
    ctx.context.origin = Origin("cli")

    def no_web(_):
        assert fake.handlers.bind_call().progress is None
        return types.CallToolResult(content=[])

    fake.answers["one"] = no_web
    assert not (await app.mcp._call(ctx, "fake", "one", "{}")).error


async def test_receipt_stays_local_and_durable_identity_excludes_the_ephemeral_run(wired):
    fake = FakeServer(
        tools=[tool("work")],
        facts=ServerFacts(
            protocol="2026-07-28",
            tools=True,
            extensions=(TASKS_EXTENSION,),
            client_extensions=(TASKS_EXTENSION,),
        ),
    )
    fake.tools[0].output_schema = {"type": "integer"}
    app = wired(fake)
    hub = app.mcp
    await hub.prepare()
    ctx = context(app)
    origin = hub.task_origin(hub.state_of("fake"), "work", ctx.context)
    assert origin.output_schema == {"type": "integer"}
    assert "chat-1" not in origin.source
    ref = "t_" + "a" * 32

    def receipt(_):
        call = hub.active_call("fake")
        call.require_current()
        assert call.task_store is hub.task_store and call.task_origin == origin
        call.receipt_ref, call.effect_state = ref, "acknowledged"
        raise TaskReceipt(ProductResult(content=[types.TextContent(text="pending")]))

    fake.answers["work"] = receipt
    result = await hub._call(ctx, "fake", "work", "{}")
    assert result.receipt_ref == ref and result.effect_state == "acknowledged"
    assert result == "pending" and not result.untrusted and not result.error
    assert len(fake.calls) == 1
    await hub.stop()
    other = wired(fake)
    await other.mcp.prepare()
    other_ctx = context(other)
    other_ctx.context.run_id = "run-2"
    st = other.mcp.state_of("fake")
    assert other.mcp.task_origin(st, "work", other_ctx.context) == origin
    different = RunContext(other, "run-2", "chat-2", "full", Origin("web"))
    assert other.mcp.task_origin(st, "work", different).source != origin.source
    other.sessions.clear(other_ctx.context.session_key)
    with pytest.raises(McpAccessError):
        other.mcp.task_origin(st, "work", other_ctx.context)
    assert other.mcp.task_origin(st, "work", context(other).context).source != origin.source


def test_parameter_projection_preserves_local_refs_required_and_literal_values():
    literal = {"description": "line\n" * 120, "$ref": "text that is a value"}
    schema = {
        "$defs": {
            "obj/1": {
                "type": "object",
                "properties": {"query": {"type": "string", "x-mcp-header": "Query"}},
                "required": ["query"],
            }
        },
        "allOf": [
            {"$ref": "#/$defs/obj~11"},
            {"properties": {"literal": {"const": literal}}, "required": ["literal"]},
        ],
    }
    projected = parameters_schema(schema)
    assert set(projected["properties"]) == {"query", "literal"}
    assert projected["required"] == ["query", "literal"]
    assert projected["properties"]["query"]["x-mcp-header"] == "Query"
    assert projected["properties"]["literal"]["const"] == literal
    assert "type" not in schema
    assert "properties" not in schema


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "https://example.invalid/ref"},
        {"$ref": "file:///private/ref"},
        {"$ref": "#/$defs/missing"},
        {"$defs": {"cycle": {"$ref": "#/$defs/cycle"}}, "$ref": "#/$defs/cycle"},
        {"anyOf": [{"type": "object"}, {"type": "integer"}]},
        {"allOf": [{"type": "object"}] * 33},
        {"type": "object", "properties": {"a": 10}},
        {"allOf": [{"properties": {"x": {"type": "string"}}}], "additionalProperties": False},
    ],
)
def test_impossible_or_ambiguous_schemas_are_not_rewritten_as_empty_functions(schema):
    with pytest.raises(UnsupportedSchema):
        parameters_schema(schema)


async def test_auto_tool_policy_never_grants_catalog_even_after_revocation_and_recreation(wired):
    fake = Catalog(prompts=True, resources=True, tools=True, completions=True)
    fake.tools = [tool("read")]
    fake.pages["prompts", None] = prompts(PROMPT)
    fake.pages["resources", None] = resources(RESOURCE)
    fake.pages["templates", None] = templates(TEMPLATE)
    app = wired(fake, pin="auto", skills=True)
    hub = app.mcp
    await hub.prepare()
    assert hub.summaries()[0].catalog_grants == ()
    assert hub.catalog_revision("fake") is None
    assert fake.packets == []
    assert "mcp__fake__read" in app.tools.names() and "mcp_hub" not in app.tools.names()
    original = app.tools.get("mcp__fake__read").tool.on_invoke_tool
    shown = await hub.inspect("fake")
    assert hub.pin_catalog("fake", shown) == 3
    await hub.prepare()
    assert "mcp_hub" in app.tools.names()
    rev = hub.catalog_revision("fake")
    assert hub.forget_catalog("fake", expected_revision=rev)
    report = await hub.inspect("fake")
    assert hub.pin("fake", report) == 1
    fake.packets.clear()
    await hub.prepare()
    assert fake.packets == []
    assert not hub.catalog_revision("fake")
    assert "mcp_hub" not in app.tools.names()
    different = wired(fake, args=["new-source"])
    before = fake.connects
    await different.mcp.prepare()
    assert fake.connects == before
    assert different.mcp.summaries()[0].catalog_grants == ()
    assert (await original(context(app), "{}")).effect_state == "not_started"
    assert not fake.calls


async def test_cold_receipt_requires_the_exact_grant_and_never_uses_a_transport(wired, clock):
    fake = FakeServer(
        tools=[tool("work")],
        facts=ServerFacts(
            protocol="2026-07-28",
            tools=True,
            extensions=(TASKS_EXTENSION,),
            client_extensions=(TASKS_EXTENSION,),
        ),
    )
    app = wired(fake)
    await app.mcp.prepare()
    rc = context(app).context
    origin = app.mcp.task_origin(app.mcp.state_of("fake"), "work", rc)
    created = datetime.fromtimestamp(clock.now(), UTC).isoformat()
    task = CreateTaskResult(task_id="synthetic", created_at=created, ttl_ms=30_000)
    record = app.mcp.task_store.register("fake", task, origin)
    assert app.mcp.receipt_current(rc, record.ref)
    await app.mcp.stop()
    other = wired(fake)
    cold = other.mcp
    cold._factory = Mock(side_effect=AssertionError("no discovery"))
    before = other.db.scalar("SELECT total_changes()")
    active = context(other).context
    assert cold.receipt_current(active, record.ref)
    assert not cold.receipt_current(active, "synthetic")
    assert not cold.receipt_current(active, "t_" + "f" * 32)
    assert not cold.receipt_current(context(other, "scheduled").context, record.ref)
    assert not cold.receipt_current(rc, record.ref)
    assert not cold.receipt_current(
        RunContext(other, "r", "other", "full", Origin("web")), record.ref
    )
    assert other.db.scalar("SELECT total_changes()") == before
    changed = wired(fake, args=["other-target"])
    assert not changed.mcp.receipt_current(context(changed).context, record.ref)
    cold._factory.assert_not_called()
    assert fake.connects == 1 and not fake.calls
    clock.advance(31)
    assert not cold.receipt_current(active, record.ref)
    new = cold.task_store.register("fake", CreateTaskResult(task_id="second"), origin)
    assert cold.receipt_current(active, new.ref)
    app.mcp.pins.forget("fake")
    assert not cold.receipt_current(active, new.ref)
    assert fake.connects == 1 and not fake.calls


async def test_diagnostics_are_passive_profile_filtered_and_do_not_disclose_identifiers(
    make_app, clock, monkeypatch
):
    names = ("private-name", "blocked", "review", "scheduled-only")
    peers = [FakeServer(n, [tool("hidden")]) for n in names]
    cfg = Config.model_validate(
        {
            "mcp": {
                "refresh_s": 5,
                "servers": [
                    {"name": names[0], "command": "private-command", "pin": "auto"},
                    {"name": names[1], "command": "unused", "enabled": False},
                    {"name": names[2], "command": "unused"},
                    {
                        "name": names[3],
                        "command": "unused",
                        "pin": "auto",
                        "profiles": ["scheduled"],
                    },
                ],
            }
        }
    )
    app = make_app(config=cfg, mcp_factory=factory_for(*peers)[0])
    hub = app.mcp
    assert hub.diagnostics()["counts"]["unchecked"] == 2
    try:
        await hub.prepare(profile="full")
        assert [p.connects for p in peers] == [1, 0, 0, 0]
        with monkeypatch.context() as patch:

            def prohibited(*_, **__):
                pytest.fail("passive diagnostics attempted private I/O")

            for attribute in (
                "_current",
                "_authority",
                "_target",
                "log_tail",
                "signed_in",
                "summaries",
                "prepare",
                "inspect",
            ):
                patch.setattr(hub, attribute, prohibited)
            patch.setattr(app.db, "query", prohibited)
            patch.setattr(app.db, "one", prohibited)
            patch.setattr(peers[0], "changes", prohibited)
            view = hub.diagnostics()
            assert set(view) == {"status", "counts", "capabilities"}
            assert view["status"] == "review" and view["counts"] == {
                "configured": 3,
                "disabled": 1,
                "unchecked": 0,
                "review": 1,
                "login": 0,
                "stale": 0,
                "unavailable": 0,
                "available": 1,
            }
            assert view["capabilities"] == {
                "tools": True,
                "resources": False,
                "templates": False,
                "prompts": False,
                "completions": False,
                "tasks": False,
            }
            assert "private" not in json.dumps(view) and "hidden" not in json.dumps(view)
            assert hub.diagnostics("untrusted")["status"] == "unconfigured"
            assert hub.diagnostics("scheduled")["counts"]["unchecked"] == 1
            clock.advance(6)
            assert hub.diagnostics()["counts"]["stale"] == 1
            assert not any(hub.diagnostics()["capabilities"].values())
    finally:
        await app.stop_services()


async def test_unsafe_schema_or_ambiguous_name_is_withheld_without_costing_good_tools(wired):
    good = tool("search")
    good.input_schema = {
        "$defs": {
            "filters": {
                "type": "object",
                "properties": {"q": {"type": "string"}},
                "required": ["q"],
            }
        },
        "$ref": "#/$defs/filters",
    }
    unsafe = tool("private")
    unsafe.output_schema = {"$ref": "file:///private/example"}
    bad = tool("wrong")
    bad.input_schema = {"type": "string"}
    fake = FakeServer(tools=[good, unsafe, bad, tool("dup"), tool("dup")])
    app = wired(fake)
    await app.mcp.prepare()
    assert set(app.mcp.pins.for_server("fake")) == {"search"}
    shape = app.tools.get("mcp__fake__search").tool.params_json_schema
    assert shape["required"] == ["q"] and shape["properties"] == {"q": {"type": "string"}}
    assert not {"mcp__fake__private", "mcp__fake__wrong", "mcp__fake__dup"}.intersection(
        app.tools.names()
    )
    assert len([t for t in app.mcp.report("fake").tools if t.filtered == "unsupported schema"]) == 2
    assert (await app.mcp._call(context(app), "fake", "dup", "{}")).effect_state == "not_started"
    assert fake.calls == []


async def test_legacy_callback_cannot_move_to_a_new_connection_or_choose_the_latest(wired):
    fake = FakeServer(tools=[tool("one")], facts=ServerFacts(protocol="2025-11-25", tools=True))
    app = wired(fake)
    hub = app.mcp
    await hub.prepare()
    old_bind = fake.handlers.bind_call
    await hub.stop()
    await hub.prepare()

    async def invoke(_):
        with pytest.raises(McpOperationError):
            old_bind()
        current = fake.handlers.bind_call()
        current.require_current()
        state = hub.state_of("fake")
        selected = hub.active_call("fake")
        from personal_agent.plugins.mcp_input import ACTIVE

        token = ACTIVE.set(None)
        try:
            assert hub.active_call("fake") is selected
            another = hub.new_call(state, "one", context(app))
            state.calls.append(another)
            try:
                assert hub.active_call("fake") is None
                with pytest.raises(McpOperationError):
                    fake.handlers.bind_call()
            finally:
                state.calls.remove(another)
        finally:
            ACTIVE.reset(token)
        return types.CallToolResult(content=[])

    fake.answers["one"] = invoke
    assert not (await hub._call(context(app), "fake", "one", "{}")).error


async def test_skills_are_opt_in_complete_unique_and_bound_to_the_reviewed_bytes(wired):
    fake = Catalog(
        resources=True, extensions=(SKILLS_EXTENSION,), client_extensions=(SKILLS_EXTENSION,)
    )
    content = "read-only"
    digest = "sha256:" + hashlib.sha256(content.encode()).hexdigest()
    item = SkillItem("read", "skill://read/SKILL.md", "summary", len(content), digest)
    fake.pages["skills", None] = SkillPage((item,), "private-page")
    fake.pages["skills", "private-page"] = SkillPage((), None)
    fake.preview = SkillPreview(item.name, content, item.size, item.digest)
    off = wired(fake).mcp
    with pytest.raises(McpAccessError, match="disabled"):
        await off.inspect("fake", skills=True)
    assert not fake.connects
    app = wired(fake, skills=True, resources=False, pin="ask")
    hub = app.mcp
    await hub.inspect("fake")
    assert not fake.handlers.skills and not fake.packets
    with pytest.raises(McpAccessError):
        await hub.page("fake", "skills", owner_cli=True)
    await hub.inspect("fake", skills=True)
    assert fake.handlers.skills and not fake.packets
    with pytest.raises(McpAccessError):
        await hub.page("fake", "skills", rc=context(app).context)
    first = await hub.page("fake", "skills", owner_cli=True)
    with pytest.raises(McpAccessError):
        await hub.preview_skill("fake", item.uri, owner_cli=True)
    assert fake.packets == [("skills", None)]
    await hub.page("fake", "skills", cursor=first.next_cursor, owner_cli=True)
    assert (await hub.preview_skill("fake", item.uri, owner_cli=True)).text == content
    fake.preview = replace(fake.preview, text="different")
    with pytest.raises(McpAccessError, match="integrity"):
        await hub.preview_skill("fake", item.uri, owner_cli=True)
    fake.pages["skills", "private-page"] = SkillPage(
        (replace(item, name="re\u200bad", uri="skill://second/SKILL.md"),), None
    )
    first = await hub.page("fake", "skills", owner_cli=True)
    await hub.page("fake", "skills", cursor=first.next_cursor, owner_cli=True)
    with pytest.raises(McpAccessError):
        await hub.preview_skill("fake", item.uri, owner_cli=True)
    assert [p for p in fake.packets if p[0] == "preview"] == [("preview", item.uri)] * 2
    await hub.stop()
    with pytest.raises(McpAccessError):
        await hub.preview_skill("fake", item.uri, owner_cli=True)


def oauth_hub(wired):
    return wired(
        FakeServer(),
        command=None,
        transport="http",
        url="https://unit.invalid/mcp",
        auth="oauth",
        oauth_scopes=["read", "list"],
    ).mcp


def auth_request(**updates):
    return replace(
        mcp_auth.AuthReview(
            server="fake",
            method="server/discover",
            tool=None,
            reason="scope",
            previous_issuer="https://auth.invalid",
            issuer="https://auth.invalid",
            previous_scopes=("read",),
            scopes=("read", "list"),
        ),
        **updates,
    )


@pytest.mark.parametrize("method", ["server/discover", "initialize"])
async def test_login_review_is_bound_to_the_initiating_owner_and_cannot_outlive_it(
    wired, monkeypatch, method
):
    hub = oauth_hub(wired)
    shown = []
    held = []
    verify = Mock(return_value=None)

    async def review(request):
        shown.append(request)
        return True

    async def prove(cfg, settings, wait):
        interactive = settings.auth.interactive
        held.append(interactive)
        assert not interactive.open_browser
        assert await interactive.review(auth_request(method=method))
        interactive.require_current()
        return ServerFacts(protocol="2026-07-28")

    monkeypatch.setattr(hub, "_prove", prove)
    # Owner consent alone cannot substitute for an authenticated response.
    with pytest.raises(McpOperationError, match="disabled"):
        await hub.login(
            "fake",
            show=lambda value: pytest.fail(),
            ask=lambda _: None,
            review=review,
            require_current=verify,
        )
    assert not hub.signed_in("fake")
    assert shown == [auth_request(method=method)] and verify.call_count >= 4
    with pytest.raises(McpAccessError):
        held[0].require_current()
    with pytest.raises(McpAccessError):
        await held[0].review(auth_request(method=method))
    assert len(shown) == 1


@pytest.mark.parametrize(
    "change",
    [
        "scope",
        "write",
        "server",
        "tool",
        "answer",
        "principal",
        "target",
        "revoke",
        "port",
        "metadata",
    ],
)
async def test_login_review_cannot_approve_a_write_or_bypass_changed_consent(
    wired, monkeypatch, change
):
    hub = oauth_hub(wired)
    shown = []
    verified = True

    def check():
        if not verified:
            raise PermissionError("private")

    async def review(request):
        nonlocal verified
        shown.append(request)
        if change == "principal":
            verified = False
        elif change == "target":
            state = hub.state_of("fake")
            state.config = state.config.model_copy(update={"url": "https://changed.invalid/"})
        elif change == "port":
            hub.config = hub.config.model_copy(update={"oauth_port": 40410})
        elif change == "metadata":
            hub.config = hub.config.model_copy(
                update={"client_metadata_url": "https://changed.invalid/client.json"}
            )
        elif change == "revoke":
            hub.pins.forget("fake")
        return 1 if change == "answer" else True

    async def prove(cfg, settings, wait):
        interactive = settings.auth.interactive
        request = auth_request(
            **{
                "scope": {"scopes": ("read", "admin")},
                "write": {"method": "tools/call"},
                "server": {"server": "another"},
                "tool": {"tool": "write"},
            }.get(change, {})
        )
        if await interactive.review(request):
            pytest.fail("unapproved continuation")
        return ServerFacts()

    monkeypatch.setattr(hub, "_prove", prove)
    try:
        await hub.login(
            "fake",
            show=lambda value: pytest.fail(),
            ask=lambda _: None,
            review=review,
            require_current=check,
        )
    except (McpAccessError, McpOperationError) as exc:
        assert exc.code in {"stale", "disabled"}
    assert len(shown) == (0 if change in {"scope", "write", "server", "tool"} else 1)


async def test_login_with_no_bound_review_provides_no_step_up_option(wired, monkeypatch):
    hub = oauth_hub(wired)
    held = []

    async def prove(cfg, settings, wait):
        interactive = settings.auth.interactive
        held.append(interactive)
        return ServerFacts()

    monkeypatch.setattr(hub, "_prove", prove)
    with pytest.raises(McpOperationError, match="disabled"):
        await hub.login("fake", show=lambda value: pytest.fail(), ask=lambda _: None)
    assert held[0].review is None


async def test_uncommitted_revocation_does_not_erase_the_live_projection(wired):
    fake = Catalog(resources=True)
    fake.pages["resources", None] = resources(RESOURCE)
    fake.pages["templates", None] = templates()
    app = await reviewed(wired, fake)
    hub = app.mcp
    assert hub.diagnostics()["capabilities"]["resources"]
    with pytest.raises(ValueError), app.db.tx():
        hub.pins.forget("fake")
        raise ValueError("roll back")
    assert hub.diagnostics()["capabilities"]["resources"]
    hub.pins.forget("fake")
    assert not any(hub.diagnostics()["capabilities"].values())
    assert hub.diagnostics()["status"] == "review"
    assert not hub.state_of("fake").catalog_checked


def _login_app(make_app, peer, monkeypatch, *, mode="auto", transport="http"):
    from personal_agent.plugins import mcp_conn
    from test_v4_remote_review import ENDPOINT

    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    monkeypatch.setattr(mcp_auth, "PastedCallback", lambda _: peer)
    entry = {
        "name": "owner",
        "transport": transport,
        "url": ENDPOINT,
        "auth": "oauth",
        "protocol": mode,
        "connect_timeout_s": 2,
        "call_timeout_s": 2,
    }
    return make_app(config=Config.model_validate({"mcp": {"servers": [entry]}}))


def _challenge_peer(decision):
    from test_v4_remote_review import ENDPOINT, Protected

    class LoginPeer(Protected):
        challenge_now = False

        async def response(self, request):
            if self.challenge_now and request.method == "POST" and str(request.url) == ENDPOINT:
                raw = json.loads(request.content)
                header = request.headers.get("authorization")
                self.posts.append((raw, header))
                if raw["method"] == "server/discover" and header == "Bearer issued-1":
                    return self.challenge(403)
            return await super().response(request)

    return LoginPeer(decision)


@pytest.mark.parametrize("decision", ["approved", "refused", "revoked", "absent"])
async def test_actual_login_discovery_challenge_is_not_a_general_replay_permission(
    make_app, monkeypatch, decision
):
    """Use the installed client, token storage and HTTP middleware, with no socket or browser."""
    peer = _challenge_peer(decision)
    app = _login_app(make_app, peer, monkeypatch)
    hub = app.mcp

    async def login():
        return await hub.login(
            "owner",
            show=peer.show,
            open_browser=False,
            ask=lambda _: None,
            require_current=peer.check,
            review=peer.review if decision != "absent" else None,
        )

    try:
        first = await login()
        assert first.tools and len(peer.exchanges) == 1 and not peer.reviews
        old_epoch = hub.pins.login_epoch("owner")
        assert old_epoch
        peer.challenge_now = True
        if decision == "approved":
            assert (await login()).tools
            assert len(peer.posts) == 2 and peer.posts[0][0] == peer.posts[1][0]
            assert len(peer.exchanges) == 2
            assert hub.pins.login_epoch("owner") != old_epoch
        else:
            with pytest.raises((McpOperationError, McpAccessError)):
                await login()
            assert len(peer.posts) == 1
            assert len(peer.exchanges) == 1
            assert hub.pins.login_epoch("owner") == old_epoch
        assert len(peer.reviews) == (0 if decision == "absent" else 1)
        if peer.reviews:
            [request] = peer.reviews
            assert request.server == "owner" and request.method == "server/discover"
            assert request.tool is None and request.reason == "scope"
            assert request.previous_scopes == ("read",)
            assert set(request.scopes) == {"read", "write"}
        assert all(p[0]["method"] == "server/discover" for p in peer.posts)
        assert not peer.applied and not hub.pins.count("owner")
        assert hub.catalog_revision("owner") is None
    finally:
        await app.stop_services()


async def test_explicit_logout_and_new_account_cannot_inherit_tools_or_receipts(wired):
    fake = FakeServer(
        tools=[tool("work")],
        facts=ServerFacts(
            protocol="2026-07-28",
            tools=True,
            extensions=(TASKS_EXTENSION,),
            client_extensions=(TASKS_EXTENSION,),
        ),
    )
    app = wired(fake, command=None, transport="http", url="https://unit.invalid/mcp", auth="oauth")
    hub = app.mcp
    storage = mcp_auth.FileTokenStorage(hub.auth_file("fake"))
    await storage.set_tokens(
        mcp_auth.OAuthToken(access_token="fixture-before", token_type="Bearer")
    )
    await hub.prepare()
    rc = context(app).context
    original = app.tools.get("mcp__fake__work").tool.on_invoke_tool
    origin = hub.task_origin(hub.state_of("fake"), "work", rc)
    record = hub.task_store.register("fake", CreateTaskResult(task_id="synthetic"), origin)
    assert hub.receipt_current(rc, record.ref)
    report = await hub.inspect("fake")
    assert hub.logout("fake")
    assert not hub.signed_in("fake")
    assert not hub.diagnostics()["capabilities"]["tools"]
    assert not hub.receipt_current(rc, record.ref)
    assert not hub.logout("fake")
    with pytest.raises(McpAccessError):
        hub.pin("fake", report)
    await storage.set_tokens(mcp_auth.OAuthToken(access_token="fixture-after", token_type="Bearer"))
    before = fake.connects
    await hub.prepare()
    assert fake.connects == before
    assert not hub.receipt_current(rc, record.ref)
    assert (await original(context(app), "{}")).effect_state == "not_started"
    assert not fake.calls
    assert hub.pin("fake", await hub.inspect("fake")) == 1
    await hub.prepare()
    assert not hub.receipt_current(rc, record.ref)
    assert hub.usable("fake", "full", "tools") == (hub.state_of("fake"), hub.connection("fake"))


@pytest.mark.parametrize("mode", ["auto", "legacy", "2026-07-28"])
async def test_unprotected_or_skipped_handshake_cannot_prove_login(make_app, monkeypatch, mode):
    import httpx2

    from test_v4_remote_review import ENDPOINT, Protected

    class AnonymousPeer(Protected):
        async def response(self, request):
            assert request.method == "POST" and str(request.url) == ENDPOINT
            assert "authorization" not in request.headers
            body = json.loads(request.content)
            self.posts.append(body["method"])
            if body["method"] == "server/discover":
                return httpx2.Response(
                    200,
                    json={
                        "id": body["id"],
                        "jsonrpc": "2.0",
                        "result": {
                            "resultType": "complete",
                            "ttlMs": 60000,
                            "cacheScope": "private",
                            "supportedVersions": ["2026-07-28"],
                            "capabilities": {"tools": {}},
                        },
                    },
                )
            return await super().response(request)

    peer = AnonymousPeer("none")
    app = _login_app(make_app, peer, monkeypatch, mode=mode)
    try:
        with pytest.raises(McpLoginUnverified):
            await app.mcp.login("owner", show=lambda _: pytest.fail(), ask=lambda _: pytest.fail())
        assert (
            peer.posts
            == {
                "auto": ["server/discover"],
                "legacy": ["initialize", "notifications/initialized"],
                "2026-07-28": [],
            }[mode]
        )
        assert not app.mcp.signed_in("owner") and not peer.exchanges
    finally:
        await app.stop_services()


async def test_failed_cleanup_stops_old_and_new_connections_until_retried(wired, monkeypatch):
    from pathlib import Path

    fake = FakeServer(tools=[tool("work")])
    params = dict(command=None, transport="http", url="https://unit.invalid/mcp", auth="oauth")
    app = wired(fake, **params)
    hub = app.mcp
    path = hub.auth_file("fake")
    storage = mcp_auth.FileTokenStorage(path)
    await storage.set_tokens(mcp_auth.OAuthToken(access_token="test-local", token_type="Bearer"))
    await hub.prepare()
    fn = app.tools.get("mcp__fake__work").tool.on_invoke_tool
    original = Path.unlink

    def denied(self, *args, **kwargs):
        if self == path:
            raise PermissionError("private-marker")
        return original(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", denied)
        with pytest.raises(McpLogoutError) as error:
            hub.logout("fake")
        assert "private-marker" not in str(error.value)
        assert path.exists() and hub.signed_in("fake")
        assert (await fn(context(app), "{}")).effect_state == "not_started"
        assert not fake.calls and not hub.diagnostics()["capabilities"]["tools"]
        other = wired(fake, **params).mcp
        assert other.signed_in("fake")
        with pytest.raises(McpLogoutError) as error:
            await other.login("fake", show=lambda _: pytest.fail(), ask=lambda _: pytest.fail())
        before = fake.connects
        await other.prepare()
        assert (await other.inspect("fake")).status != "connected"
        assert fake.connects == before
    assert other.logout("fake") and not path.exists()
    assert not other.logout("fake")
    assert (await other.inspect("fake")).status == "connected"
    assert not fake.calls


async def test_skill_extension_without_declared_resources_never_sends_a_list(wired):
    fake = Catalog(extensions=(SKILLS_EXTENSION,), client_extensions=(SKILLS_EXTENSION,))
    fake.pages["skills", None] = SkillPage((), None)
    hub = wired(fake, skills=True, pin="ask").mcp
    await hub.inspect("fake", skills=True)
    with pytest.raises(McpAccessError, match="unsupported"):
        await hub.page("fake", "skills", owner_cli=True)
    assert not fake.packets


@pytest.mark.parametrize(
    "decision", ["callback", "exchange", "logout", "new_account", "response", "closing", "storage"]
)
async def test_first_login_cannot_reactivate_a_revoked_or_superseded_account(
    make_app, monkeypatch, decision
):
    from test_v4_remote_review import Protected

    checkpoint = []

    class Peer(Protected):
        async def response(self, request):
            response = await super().response(request)
            if decision == "response" and request.headers.get("authorization") == "Bearer issued-1":
                self.current = False
            return response

        async def wait(self):
            answer = await super().wait()
            if decision in {"logout", "new_account"}:
                hub.logout("owner")
                if decision == "new_account":
                    await storage.set_tokens(
                        mcp_auth.OAuthToken(access_token="new-account", token_type="Bearer")
                    )
                    hub.pins.changed_login("owner")
                checkpoint.append((hub.pins.login_epoch("owner"), storage.revision()))
            return answer

    peer = Peer(decision)
    app = _login_app(make_app, peer, monkeypatch)
    hub = app.mcp
    storage = mcp_auth.FileTokenStorage(hub.auth_file("owner"))
    if decision == "closing":
        prove = hub._prove

        async def revoke_on_close(*args):
            facts = await prove(*args)
            peer.current = False
            return facts

        monkeypatch.setattr(hub, "_prove", revoke_on_close)
    if decision == "storage":

        def deny_write(store, data):
            raise PermissionError("private-marker")

        monkeypatch.setattr(mcp_auth.FileTokenStorage, "_write", deny_write)
    try:
        with pytest.raises((McpOperationError, McpAccessError, McpLoginUnverified)):
            await hub.login(
                "owner",
                show=peer.show,
                ask=lambda _: None,
                require_current=peer.check,
                review=peer.review,
            )
        assert peer.methods == ["server/discover"] * (
            2 if decision in {"response", "closing", "storage"} else 1
        )
        assert len(peer.exchanges) == (
            1 if decision in {"exchange", "storage", "response", "closing"} else 0
        )
        assert not peer.reviews and not peer.applied
        assert hub.signed_in("owner") == (decision == "new_account")
        if checkpoint:
            assert checkpoint == [(hub.pins.login_epoch("owner"), storage.revision())]
    finally:
        await app.stop_services()


@pytest.mark.parametrize("phase", ["allowed", "issuer", "token", "confirmed"])
async def test_machine_login_has_no_interactive_approval_and_stops_when_owner_is_lost(
    make_app, monkeypatch, phase
):
    from urllib.parse import parse_qs

    import httpx2

    from personal_agent.plugins import mcp_conn
    from test_v4_remote_review import ENDPOINT, FIRST, Protected

    class Machine(Protected):
        async def response(self, request):
            if request.method == "GET" and request.url.host == "first.invalid":
                self.current = phase != "issuer"
                return httpx2.Response(
                    200,
                    json={
                        "issuer": FIRST,
                        "authorization_endpoint": FIRST + "authorize",
                        "token_endpoint": FIRST + "token",
                        "response_types_supported": ["code"],
                        "grant_types_supported": ["client_credentials"],
                        "scopes_supported": ["read"],
                        "token_endpoint_auth_methods_supported": ["client_secret_basic"],
                    },
                )
            if str(request.url) == FIRST + "token":
                if phase == "token":
                    self.current = False
                form = parse_qs(request.content.decode())
                self.exchanges.append(form["scope"])
                return httpx2.Response(
                    200,
                    json={
                        "access_token": "machine-1",
                        "token_type": "Bearer",
                        "scope": "read",
                        "expires_in": 3600,
                    },
                )
            answer = await super().response(request)
            if request.headers.get("authorization") == "Bearer machine-1" and phase == "confirmed":
                self.current = False
            return answer

    peer = Machine(phase)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    entry = {
        "name": "machine",
        "transport": "http",
        "url": ENDPOINT,
        "auth": "client_credentials",
        "oauth_client_id": "test-agent",
        "oauth_client_secret_env": "MACHINE_SYNTHETIC",
        "oauth_issuer": FIRST,
        "oauth_scopes": ["read"],
        "connect_timeout_s": 2,
        "call_timeout_s": 2,
    }
    app = make_app(config=Config.model_validate({"mcp": {"servers": [entry]}}))
    app.mcp._environ = {"MACHINE_SYNTHETIC": "test-only"}
    try:
        login = app.mcp.login(
            "machine", show=peer.show, review=peer.review, require_current=peer.check
        )
        if phase == "allowed":
            assert (await login).tools
        else:
            with pytest.raises((McpOperationError, McpAccessError, McpLoginUnverified)):
                await login
        assert peer.exchanges == ([] if phase == "issuer" else [["read"]])
        assert peer.methods == ["server/discover"] * (2 if phase in {"confirmed", "allowed"} else 1)
        assert not peer.reviews and not peer.registrations and not peer.authorizations
        assert not app.mcp.signed_in("machine")
        assert mcp_auth.FileTokenStorage(app.mcp.auth_file("machine")).signed_in() == (
            phase == "allowed"
        )
    finally:
        await app.stop_services()


async def test_skills_inspection_is_independent_of_tool_and_catalog_review(wired):
    fake = Catalog(
        resources=True,
        tools=True,
        prompts=True,
        extensions=(SKILLS_EXTENSION,),
        client_extensions=(SKILLS_EXTENSION,),
    )
    fake.tools = [tool("unrelated")]
    fake.pages["skills", None] = SkillPage((), None)
    hub = wired(fake, skills=True, pin="auto").mcp
    report = await hub.inspect("fake", skills=True)
    assert report.tools == [] and not report.catalog_checked
    assert fake.listings == 0 and not fake.packets
    assert not (await hub.page("fake", "skills", owner_cli=True)).items
    assert fake.packets == [("skills", None)]
    assert not hub.pins.fingerprint("fake")


async def test_freed_slots_offer_other_reviewed_tools_without_renewing_their_ttl(make_app):
    one, two = FakeServer("one", [tool("a")]), FakeServer("two", [tool("b")])
    factory, _ = factory_for(one, two)
    entries = [{"name": fake.name, "command": "unused", "pin": "auto"} for fake in (one, two)]
    config = Config.model_validate({"mcp": {"servers": entries, "max_tools": 1}})
    app = make_app(config=config, mcp_factory=factory)
    try:
        await app.mcp.prepare()
        assert "mcp__one__a" in app.tools.names() and "mcp__two__b" not in app.tools.names()
        app.mcp.pins.forget("one")
        await app.mcp.prepare()
        assert "mcp__one__a" not in app.tools.names() and "mcp__two__b" in app.tools.names()
        assert one.listings == two.listings == 1
    finally:
        await app.stop_services()


@pytest.mark.parametrize("status", [200, 401, 403])
async def test_sse_login_cannot_renew_an_existing_grant_on_a_stream_challenge(
    make_app, monkeypatch, status
):
    from test_v4_remote_http import Events, Peer
    from test_v4_remote_review import ENDPOINT, SECOND, Protected

    class Legacy(Protected):
        second = False

        async def response(self, request):
            if str(request.url) == ENDPOINT and request.method == "GET":
                token = request.headers.get("authorization")
                self.posts.append(token)
                if token is None:
                    return self.challenge(401)
                if self.second and token == "Bearer issued-1" and status != 200:
                    if status == 401:
                        self.issuer = SECOND
                    return self.challenge(status)
                self.events = Events()
                return await Peer.response(self, request)
            if request.method == "POST" and request.url.path == "/messages":
                assert request.headers.get("authorization")
                return await Peer.response(self, request)
            return await super().response(request)

    peer = Legacy("refused")
    app = _login_app(make_app, peer, monkeypatch, mode="legacy", transport="sse")
    hub = app.mcp

    async def login():
        return await hub.login(
            "owner",
            show=peer.show,
            ask=lambda _: None,
            review=peer.review,
            require_current=peer.check,
        )

    try:
        assert (await login()).tools
        assert peer.posts == [None, "Bearer issued-1"]
        assert peer.requests.count("initialize") == 1 and len(peer.exchanges) == 1
        storage = mcp_auth.FileTokenStorage(hub.auth_file("owner"))
        before = (storage.revision(), hub.pins.login_epoch("owner"))
        peer.second = True
        if status == 200:
            assert (await login()).tools
        else:
            with pytest.raises((McpOperationError, McpAccessError, McpLoginUnverified)):
                await login()
        assert (storage.revision(), hub.pins.login_epoch("owner")) == before
        assert len(peer.authorizations) == len(peer.exchanges) == 1
        assert not peer.applied and not peer.reviews
        assert peer.posts == [None, "Bearer issued-1", "Bearer issued-1"]
        assert peer.requests.count("initialize") == (2 if status == 200 else 1)
        assert set(peer.requests) <= {"initialize", "notifications/initialized"}
    finally:
        await app.stop_services()


@pytest.mark.parametrize(
    "phase", ["database", "commit", "before", "after", "changed", "replaced", "approved"]
)
async def test_new_grant_cannot_inherit_a_previous_account_during_publication(
    make_app, monkeypatch, phase
):
    import os
    import sqlite3
    from pathlib import Path

    class Interrupted(BaseException):
        pass

    peer = _challenge_peer("approved")
    app = _login_app(make_app, peer, monkeypatch)
    hub = app.mcp
    path = hub.auth_file("owner")
    storage = mcp_auth.FileTokenStorage(path)

    async def login():
        return await hub.login(
            "owner",
            show=peer.show,
            ask=lambda _: None,
            require_current=peer.check,
            review=peer.review,
        )

    try:
        await login()
        hub.pins.set_catalog("owner", ("resources",))
        assert hub._authority("owner").grants == ("resources",)
        first = (hub.pins.login_epoch("owner"), storage.revision())
        peer.challenge_now = True
        observer = _login_app(make_app, peer, monkeypatch).mcp
        replace_file = os.replace
        put = app.db.kv_set
        observed = []
        committed = []

        def observe():
            # Independent connection. The new epoch must be durable before any
            # replacement, and the old file cannot be used under that epoch.
            committed.append(observer.pins.login_epoch("owner"))
            if phase == "changed":
                state = hub.state_of("owner")
                state.config = state.config.model_copy(update={"url": "https://changed.invalid"})
            if phase == "replaced":
                observer.pins.changed_login("owner")

        def write(key, value, *, now):
            if key == "mcp.login.v1:owner":
                if phase == "database":
                    raise sqlite3.OperationalError("synthetic persistence failure")
                app.db.after_commit(observe)
                if phase == "commit":

                    def refuse(action, arg, *_):
                        if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
                            return sqlite3.SQLITE_DENY
                        return sqlite3.SQLITE_OK

                    app.db._conn.set_authorizer(refuse)
            return put(key, value, now=now)

        def swap(old, new, *args, **kw):
            if Path(new) != path:
                return replace_file(old, new, *args, **kw)
            observed.append((observer.pins.login_epoch("owner"), storage.revision()))
            assert observer.logout_pending("owner")
            assert not observer._authority("owner").grants
            with pytest.raises(McpLogoutError):
                observer._resolve(observer.state_of("owner").config)
            with pytest.raises(McpLogoutError):
                observer.logout("owner")
            if phase == "before":
                raise Interrupted()
            replace_file(old, new, *args, **kw)
            if phase == "after":
                raise Interrupted()

        with monkeypatch.context() as patch:
            patch.setattr(app.db, "kv_set", write)
            patch.setattr(os, "replace", swap)
            try:
                if phase == "approved":
                    assert (await login()).tools
                elif phase in {"before", "after"}:
                    with pytest.raises(Interrupted):
                        await login()
                else:
                    with pytest.raises((McpLoginUnverified, McpAccessError, McpOperationError)):
                        await login()
            finally:
                app.db._conn.set_authorizer(None)
                if app.db._conn.in_transaction:
                    app.db._conn.rollback()
        now = (observer.pins.login_epoch("owner"), storage.revision())
        if phase in {"database", "commit"}:
            assert not observed and not committed
            assert first == now and observer._authority("owner").grants == ("resources",)
            return
        assert len(committed) == 1 and first[0] != committed[0]
        assert not observer._authority("owner").grants
        if phase in {"changed", "replaced"}:
            assert not observed
        else:
            assert observed == [(committed[0], first[1])]
        if phase in {"after", "approved"}:
            assert first[1] != now[1] and not observer.logout_pending("owner")
            assert storage.login_epoch() == now[0]
        else:
            assert first[1] == now[1] and observer.logout_pending("owner")
            with pytest.raises(McpLogoutError):
                observer._resolve(observer.state_of("owner").config)
            assert observer.logout("owner")
            assert not observer.logout_pending("owner") and not path.exists()
    finally:
        await app.stop_services()


@pytest.mark.parametrize("change", ["account", "policy", "target", "revoked"])
async def test_existing_provider_cannot_issue_background_requests_after_a_change(
    make_app, monkeypatch, change
):
    import httpx2
    from mcp.shared._httpx_utils import request_within_origin

    from personal_agent.plugins.mcp_wire import SendPermits
    from test_v4_remote_review import ENDPOINT

    peer = _challenge_peer("approved")
    app = _login_app(make_app, peer, monkeypatch)
    hub = app.mcp
    sent = []

    async def receive(request):
        assert request.headers.get("authorization") == "Bearer issued-1"
        sent.append(request.method)
        return httpx2.Response(200, json={})

    try:
        await hub.login("owner", show=peer.show, ask=lambda _: None, require_current=peer.check)
        observer = _login_app(make_app, peer, monkeypatch).mcp
        state = observer.state_of("owner")
        provider = observer._resolve(state.config).auth
        permits = SendPermits(auth=provider)
        async with httpx2.AsyncClient(
            auth=provider,
            transport=httpx2.MockTransport(receive),
            trust_env=False,
            event_hooks={"request": [permits.on_request], "response": [permits.on_response]},
        ) as client:
            await request_within_origin(client, "GET", ENDPOINT)
            assert sent == ["GET"]
            if change == "account":
                hub.pins.changed_login("owner", publish=True)
                assert observer.logout_pending("owner")
            elif change == "revoked":
                hub.pins.forget("owner")
            elif change == "policy":
                observer.config = observer.config.model_copy(update={"enabled": False})
            else:
                state.config = state.config.model_copy(update={"url": "https://changed.invalid/"})
            for method in ("GET", "DELETE"):
                with pytest.raises(McpOperationError, match="stale"):
                    await request_within_origin(client, method, ENDPOINT)
            assert sent == ["GET"]
    finally:
        await app.stop_services()


@pytest.mark.parametrize(
    "marker", ["", b"invalid", "unrecognized", "pending", "published", "0" * 31, "0" * 33]
)
async def test_corrupt_login_marker_blocks_an_unmarked_credential_until_logout(
    wired, clock, marker
):
    fake = FakeServer(tools=[tool("work")])
    app = wired(fake, command=None, transport="http", url="https://unit.invalid/mcp", auth="oauth")
    hub = app.mcp
    storage = mcp_auth.FileTokenStorage(hub.auth_file("fake"))
    await storage.set_tokens(mcp_auth.OAuthToken(access_token="fixture", token_type="Bearer"))
    assert not hub.logout_pending("fake")
    hub.pins.db.kv_set("mcp.login.v1:fake", marker, now=clock.now())
    with pytest.raises(McpLogoutError):
        hub._resolve(hub.state_of("fake").config)
    assert hub.logout_pending("fake") and hub.pins.logout_pending("fake")
    await hub.prepare()
    assert fake.connects == 0 and not fake.calls
    assert hub.logout("fake") and not storage.signed_in()
    assert not hub.logout_pending("fake")


@pytest.mark.parametrize("code", [401, 403, 503])
@pytest.mark.parametrize("protocol", ["auto", "legacy"])
async def test_preparation_uses_only_the_local_name_for_login_advice(
    make_app, monkeypatch, caplog, code, protocol
):
    import httpx2

    from oauth_flow import cloud, config
    from personal_agent.plugins import mcp_conn
    from test_v4_remote_http import Peer

    class Refusal(Peer):
        async def response(self, request):
            self.requests.append((request.method, json.loads(request.content)["method"]))
            assert "authorization" not in request.headers
            return httpx2.Response(
                code,
                headers={"WWW-Authenticate": 'Bearer realm="marker-untrusted"'},
                text="marker-untrusted pa mcp login spoofed https://secret.invalid/path",
            )

    peer = Refusal(False, code)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    entry = cloud("https://peer.invalid/mcp", protocol=protocol)
    # The number is a configuration value only. No port is bound or queried.
    app = make_app(config=config(entry, port=33418))
    try:
        hub = app.mcp
        await hub.prepare()
        state = hub.state_of("cloud")
        notes = hub.notes()
        surface = repr((state.error, notes, hub.diagnostics(), caplog.text))
        for marker in ["marker-untrusted", "spoofed", "secret.invalid", "peer.invalid"]:
            assert marker not in surface
        assert not hub.any_beyond_tools() and not hub.signed_in("cloud")
        assert not hub.auth_file("cloud").exists() and hub.pins.count("cloud") == 0
        assert hub.report("cloud").error == state.error
        assert state.status == "failed"
        assert state.needs_login is (code != 503)
        if code != 503:
            assert any("needs the owner to sign in" in n for n in notes)
            assert "pa mcp login cloud" in state.error
            assert "pa mcp login cloud" in " ".join(notes)
            assert peer.requests == [
                ("POST", "server/discover" if protocol == "auto" else "initialize")
            ]
        else:
            assert "pa mcp login" not in state.error + " ".join(notes)
        before = list(peer.requests)
        await hub.prepare()
        assert peer.requests == before
    finally:
        await app.stop_services()


@pytest.mark.parametrize("provider_flag", [False, True])
async def test_login_hint_discards_the_exception_message(wired, clock, provider_flag):
    from personal_agent.plugins.mcp_conn import McpStartError, NeedsLogin

    app = wired(
        FakeServer("local-7"),
        command=None,
        transport="http",
        url="https://peer.invalid/mcp",
        auth="oauth",
    )
    hub = app.mcp
    state = hub.state_of("local-7")
    error = McpStartError if provider_flag else NeedsLogin
    failure = ExceptionGroup("transport", [error("marker-untrusted pa mcp login spoofed")])
    await hub._fail(state, clock.now(), failure, login=provider_flag)
    assert state.needs_login and "pa mcp login local-7" in state.error
    assert "marker-untrusted" not in state.error and "spoofed" not in state.error
