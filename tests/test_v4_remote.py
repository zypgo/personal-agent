"""SDK peer checks in memory. No network or child processes."""

from __future__ import annotations

from contextlib import asynccontextmanager

import mcp_types as types
import pytest
from mcp.shared.exceptions import MCPError

from mcp_servers import MODERN, Demo
from personal_agent.plugins import mcp_conn
from personal_agent.plugins.mcp_tasks import TASKS_EXTENSION


@asynccontextmanager
async def connected(server, **options):
    conn = mcp_conn.ClientConnection(server, name="demo", listen=False, **options)
    await conn.start()
    try:
        yield conn
    finally:
        await conn.aclose()


async def test_header_mismatch_does_not_relist_or_replay_an_approved_call():
    demo = Demo()

    async def mismatch(message, send):
        if message.method == "tools/call":
            raise MCPError(types.HEADER_MISMATCH, "changed-private-definition")
        return await send(message)

    demo.server.middleware.append(mismatch)
    async with connected(demo.server) as conn:
        await conn.list_tools()
        demo.requests.clear()
        with pytest.raises(mcp_conn.McpOperationError) as caught:
            await conn.call_tool("add", {"a": 3, "b": 4}, limit_s=2)
        assert demo.requests == ["tools/call"]
        assert caught.value.code == "review_required"
        assert "changed-private-definition" not in str(caught.value)


def test_server_extension_alone_does_not_authorize_tasks():
    facts = mcp_conn.ServerFacts(protocol=MODERN, extensions=(TASKS_EXTENSION,))
    assert not facts.tasks


async def test_pinned_revision_without_discovery_is_not_capability_evidence():
    demo = Demo()
    async with connected(demo.server, mode=MODERN) as conn:
        assert not demo.requests
        assert conn.facts.modern and not conn.facts.capabilities_known


@pytest.mark.parametrize("revoked", ["before", "answer", "after", "never"])
async def test_an_input_round_revalidates_the_original_binding(revoked):
    demo = Demo()
    current = revoked != "before"
    bindings = 0

    def check():
        if not current:
            raise ValueError("private stale origin")

    def bind():
        nonlocal bindings
        bindings += 1
        return mcp_conn.CallHooks(check)

    async def elicit(ctx, params):
        nonlocal current
        current = revoked != "answer"
        return types.ElicitResult(action="accept", content={"project": "beta"})

    async def revoke(message, send):
        nonlocal current
        result = await send(message)
        if message.method == "tools/call" and demo.answers and revoked == "after":
            current = False
        return result

    demo.server.middleware.append(revoke)
    handlers = mcp_conn.Handlers(bind_call=bind, elicitation=elicit)
    async with connected(demo.server, handlers=handlers) as conn:
        request = conn.call_tool("deploy", {"title": "v2"}, limit_s=1)
        if revoked == "never":
            assert not (await request).is_error
        else:
            with pytest.raises(mcp_conn.McpOperationError, match=r"^stale$"):
                await request
    assert bindings == 1
    assert (
        demo.requests.count("tools/call")
        == {"before": 0, "answer": 1, "after": 2, "never": 2}[revoked]
    )


async def test_foreign_task_handles_never_open_a_task_request():
    from mcp_servers import task_server, working

    server, calls = task_server([working()])
    async with connected(server) as conn:
        assert TASKS_EXTENSION in conn.facts.extensions and not conn.facts.tasks
        with pytest.raises(mcp_conn.McpOperationError, match="unsupported"):
            await conn.follow_task("other", tool="slow", wait_s=0)
        with pytest.raises(mcp_conn.McpOperationError, match="unsupported"):
            await conn.cancel_task("other")
    assert not calls.looks and not calls.cancelled


async def test_tool_cursor_cycle_stops_even_when_an_empty_page_has_a_cursor():
    from mcp.server import Server

    cursors = []

    async def page(ctx, params):
        cursors.append(params.cursor if params else None)
        return types.ListToolsResult(tools=[], next_cursor="again")

    async with connected(Server("empty", on_list_tools=page)) as conn:
        with pytest.raises(mcp_conn.McpOperationError, match="invalid_cursor"):
            await conn.list_tools(fresh=True)
    assert cursors == [None, "again"]


def completing(seen, values, *, has_more=None, total=None, prompts=True, resources=True):
    from mcp.server import Server

    async def complete(ctx, params):
        seen.append(params.model_dump(mode="json", by_alias=True, exclude_none=True))
        return types.CompleteResult(
            completion=types.Completion(values=values, has_more=has_more, total=total)
        )

    async def list_prompts(ctx, params):
        return types.ListPromptsResult(prompts=[])

    async def list_resources(ctx, params):
        return types.ListResourcesResult(resources=[])

    return Server(
        "choices",
        on_completion=complete,
        on_list_prompts=list_prompts if prompts else None,
        on_list_resources=list_resources if resources else None,
    )


@pytest.mark.parametrize("kind", ["prompt", "template"])
@pytest.mark.parametrize("legacy", [False, True])
async def test_only_explicit_completion_values_are_sent_once(kind, legacy):
    seen = []
    target = "greet" if kind == "prompt" else "demo://items/{id}"
    values = ["one", "<untrusted>"]
    async with connected(
        completing(seen, values, has_more=True), mode="legacy" if legacy else "auto"
    ) as conn:
        with pytest.raises(mcp_conn.McpOperationError, match="disabled"):
            await conn.complete(kind, target, "id", "")
        with mcp_conn.request_guard(lambda: None):
            page = await conn.complete(kind, target, "id", "")
    assert page == mcp_conn.CompletionPage(tuple(values), True)
    [raw] = seen
    raw.pop("_meta", None)
    ref = (
        {"type": "ref/prompt", "name": target}
        if kind == "prompt"
        else {"type": "ref/resource", "uri": target}
    )
    assert raw == {"ref": ref, "argument": {"name": "id", "value": ""}}


async def test_completion_needs_both_capabilities_and_rejects_oversize_results():
    seen = []
    async with connected(completing(seen, [], resources=False)) as conn:
        with mcp_conn.request_guard(lambda: None):
            with pytest.raises(mcp_conn.McpOperationError, match="unsupported"):
                await conn.complete("template", "demo://items/{id}", "id", "")
            with pytest.raises(mcp_conn.McpOperationError, match="invalid"):
                await conn.complete("prompt", "greet", "", "")
        assert not seen
    async with connected(completing(seen, ["x"] * 101)) as conn:
        with mcp_conn.request_guard(lambda: None), pytest.raises(mcp_conn.McpOperationError):
            await conn.complete("prompt", "greet", "name", "A")
    assert len(seen) == 1


@pytest.mark.parametrize("values,total", [(["abc", "字" * 6000], None), (["abc"], 4)])
async def test_completion_preserves_local_or_remote_truncation(values, total):
    seen = []
    async with connected(completing(seen, values, total=total)) as conn:
        with mcp_conn.request_guard(lambda: None):
            page = await conn.complete("prompt", "greet", "name", "A")
    assert page == mcp_conn.CompletionPage(("abc",), True)
    assert len(seen) == 1


async def test_wrapping_a_hub_connection_cannot_bypass_a_catalog_guard():
    demo = Demo(hints=True)
    handlers = mcp_conn.Handlers(bind_call=lambda: mcp_conn.CallHooks(lambda: None))
    async with connected(demo.server, handlers=handlers) as conn:
        with mcp_conn.request_guard(lambda: None):
            await conn.list_tools()
        demo.requests.clear()
        handlers.bind_call = None
        for operation in (
            conn.list_tools(),
            conn.list_resources(),
            conn.list_resource_templates(),
            conn.list_prompts(),
            conn.get_prompt("greet", {"name": "x"}),
            conn.read_resource("notes://one"),
        ):
            with pytest.raises(mcp_conn.McpOperationError, match="disabled"):
                await operation
    assert not demo.requests


async def test_changed_arguments_cannot_be_attached_to_an_answer():
    demo = Demo()
    args = {"title": "original"}

    async def elicit(ctx, params):
        args["title"] = "changed"
        return types.ElicitResult(action="accept", content={"project": "beta"})

    async with connected(demo.server, handlers=mcp_conn.Handlers(elicitation=elicit)) as conn:
        with pytest.raises(mcp_conn.McpOperationError, match="review_required"):
            await conn.call_tool("deploy", args, limit_s=1)
    assert demo.requests.count("tools/call") == 1
    assert not demo.answers


async def test_an_opaque_state_alone_cannot_initiate_a_second_write():
    demo = Demo()

    async def poll_only(message, send):
        if message.method == "tools/call":
            return {"resultType": "input_required", "requestState": "opaque"}
        return await send(message)

    demo.server.middleware.append(poll_only)
    async with connected(demo.server) as conn:
        with pytest.raises(mcp_conn.McpOperationError, match="review_required"):
            await conn.call_tool("add", {"a": 3, "b": 4}, limit_s=1)
    assert demo.requests.count("tools/call") == 1
