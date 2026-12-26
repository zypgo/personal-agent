"""The MCP protocol itself, against real servers: the SDK's own server on one end and our connection
on the other, in the 2026-07-28 (stateless) era and the older (handshake) one. What the connection
learns, lists, reads and calls; what a server may ask in the middle of a call; how it hears that its
lists changed; how long-running calls (tasks) are followed.

MCP 协议本身，对着真实的服务器：一端是 SDK 自己的服务器，另一端是我们的连接，分别在 2026-07-28（无状
态）时代和更老的（握手）时代。连接了解到什么、列出什么、读到什么、调用什么；服务器在一次调用中途可以问
什么；它怎么知道自己的列表变了；耗时很长的调用（任务）怎么被跟进。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import mcp_types as types
import pytest
from mcp.server import Server
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError

from mcp_servers import (
    LEGACY,
    MODERN,
    Demo,
    asking,
    finished,
    task_server,
    working,
)
from personal_agent.plugins import mcp_conn, mcp_tasks
from personal_agent.plugins.mcp_conn import (
    MAX_LIST_PAGES,
    ClientConnection,
    Handlers,
    McpStartError,
    NeedsLogin,
    ServerFacts,
    describe_error,
    unwrap,
)
from personal_agent.plugins.mcp_tasks import ProductResult, TasksExtension

ERAS = [
    pytest.param(("auto", MODERN), id="2026-07-28"),
    pytest.param(("legacy", LEGACY), id="2025-11-25"),
]


@pytest.fixture(params=ERAS)
def era(request):
    """(the mode the connection is asked to use, the protocol version that ends up spoken)"""
    return request.param


@asynccontextmanager
async def connected(server, mode="auto", **options):
    options.setdefault("name", "demo")
    conn = ClientConnection(getattr(server, "server", server), mode=mode, **options)
    await conn.start()
    try:
        yield conn
    finally:
        await conn.aclose()


def text_of(result: types.CallToolResult) -> str:
    return "".join(c.text for c in result.content if isinstance(c, types.TextContent))


async def called(conn, name, **args):
    return await conn.call_tool(name, args, limit_s=10)


# ---- what the connection learns when it opens -------------------------------------------------
# ---- 连接打开时了解到的 ----
async def test_the_newest_protocol_both_sides_speak_is_used(era):
    mode, version = era
    async with connected(Demo(), mode) as conn:
        facts = conn.facts
        assert facts.protocol == version
        assert facts.modern is (version == MODERN)
        assert (facts.name, facts.version, facts.instructions) == ("demo", "1.2.3", "Be nice.")
        assert facts.tools and facts.resources and facts.prompts
        assert not facts.tasks  # nobody asked for the extension / 没人要求这个扩展


async def test_a_version_can_be_pinned_without_asking_the_server_what_it_speaks():
    async with connected(Demo(), MODERN) as conn:
        assert conn.facts.protocol == MODERN and conn.facts.modern


async def test_change_announcements_are_only_expected_where_the_server_promised_them():
    async with connected(Demo()) as conn:
        assert conn.facts.list_changed == {"tools", "prompts", "resources"}
        assert conn.facts.subscribe
    async with connected(Demo(), "legacy") as conn:
        assert conn.facts.list_changed == frozenset()  # older sessions promise none here


# ---- tools --------------------------------------------------------------------------------------
# ---- 工具 ----
async def test_tools_are_listed_and_called(era):
    async with connected(Demo(), era[0]) as conn:
        names = sorted(t.name for t in await conn.list_tools())
        assert names == ["add", "chatty", "deploy", "fail", "folders", "grow", "poke", "summarize"]
        result = await called(conn, "add", a=2, b=3)
        assert text_of(result) == "5" and not result.is_error
        assert result.structured_content == {"result": 5}


async def test_a_tool_that_fails_or_does_not_exist_is_a_result_not_an_exception(era):
    async with connected(Demo(), era[0]) as conn:
        failed = await called(conn, "fail")
        assert failed.is_error and "kaput" in text_of(failed)
        missing = await called(conn, "nope")
        assert missing.is_error and "Unknown tool" in text_of(missing)


async def test_a_listing_the_server_says_stays_fresh_is_not_fetched_again_until_refreshed():
    demo = Demo(hints=True)  # "this list is good for a minute"
    async with connected(demo) as conn:
        await conn.list_tools()
        await conn.list_tools()
        assert demo.requests.count("tools/list") == 1
        await conn.list_tools(fresh=True)
        assert demo.requests.count("tools/list") == 2


async def test_a_server_that_gives_no_hints_is_asked_every_time():
    demo = Demo()
    async with connected(demo) as conn:
        await conn.list_tools()
        await conn.list_tools()
        assert demo.requests.count("tools/list") == 2


async def test_the_older_era_has_no_cache_to_serve_from():
    demo = Demo(hints=True)
    async with connected(demo, "legacy") as conn:
        await conn.list_tools()
        await conn.list_tools()
        assert demo.requests.count("tools/list") == 2


# ---- paging -------------------------------------------------------------------------------------
# ---- 翻页 ----
def pages(count: int | None) -> Server:
    """A server that lists one tool per page, `count` pages (or for ever).

    一个每页列一个工具、共 `count` 页（或者永远列下去）的服务器。
    """

    async def on_list_tools(ctx, params):
        page = int(params.cursor) if params and params.cursor else 0
        more = count is None or page + 1 < count
        return types.ListToolsResult(
            tools=[types.Tool(name=f"t{page}", input_schema={"type": "object"})],
            next_cursor=str(page + 1) if more else None,
        )

    return Server("pages", on_list_tools=on_list_tools)


async def test_every_page_of_a_listing_is_followed():
    async with connected(pages(3)) as conn:
        assert [t.name for t in await conn.list_tools()] == ["t0", "t1", "t2"]


async def test_a_listing_that_never_ends_is_refused_rather_than_followed_for_ever():
    async with connected(pages(None)) as conn:
        with pytest.raises(McpStartError, match=f"more than {MAX_LIST_PAGES} pages"):
            await conn.list_tools()


# ---- resources and prompts ----------------------------------------------------------------------
# ---- 资源和提示模板 ----
async def test_resources_templates_and_prompts_read_alike_in_both_eras(era):
    async with connected(Demo(), era[0]) as conn:
        resources = await conn.list_resources()
        assert [str(r.uri) for r in resources.resources] == ["notes://one"]
        templates = await conn.list_resource_templates()
        assert [t.uri_template for t in templates.resource_templates] == ["notes://{name}"]
        one = (await conn.read_resource("notes://one")).contents[0]
        assert isinstance(one, types.TextResourceContents) and one.text == "the first note"
        named = (await conn.read_resource("notes://abc")).contents[0]
        assert isinstance(named, types.TextResourceContents) and named.text == "note abc"
        prompts = await conn.list_prompts()
        assert [(p.name, [a.name for a in p.arguments or []]) for p in prompts.prompts] == [
            ("greet", ["name"])
        ]
        got = await conn.get_prompt("greet", {"name": "Ann"})
        content = got.messages[0].content
        assert isinstance(content, types.TextContent) and content.text == "Say hello to Ann"


async def test_a_resource_that_does_not_exist_is_a_protocol_error(era):
    async with connected(Demo(), era[0]) as conn:
        with pytest.raises(MCPError, match="Unknown resource"):
            await conn.read_resource("other://nothing")


# ---- what a server may ask in the middle of a call -----------------------------------------------
# ---- 服务器在一次调用中途可以问什么 ----
async def test_a_question_in_the_middle_of_a_call_is_put_to_the_handler(era):
    seen: list[types.ElicitRequestParams] = []

    async def elicit(ctx, params):
        seen.append(params)
        return types.ElicitResult(action="accept", content={"project": "beta"})

    demo = Demo()
    async with connected(demo, era[0], handlers=Handlers(elicitation=elicit)) as conn:
        result = await called(conn, "deploy", title="v2")
    assert text_of(result) == "v2 -> beta" and demo.answers == ["accept:beta"]
    [asked] = seen
    assert isinstance(asked, types.ElicitRequestFormParams)
    assert asked.message == "Which project?"
    assert asked.requested_schema["properties"]["project"]["type"] == "string"


@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_a_refused_question_reaches_the_server_as_what_it_was(era, action):
    async def elicit(ctx, params):
        return types.ElicitResult(action=action)

    demo = Demo()
    async with connected(demo, era[0], handlers=Handlers(elicitation=elicit)) as conn:
        result = await called(conn, "deploy", title="v2")
    assert text_of(result) == f"v2 -> {action}" and demo.answers == [action]


async def test_a_server_is_not_invited_to_ask_what_no_handler_would_answer(era):
    async with connected(Demo(), era[0]) as conn:  # no handlers at all
        with pytest.raises(MCPError, match="did not declare the form elicitation capability"):
            await called(conn, "deploy", title="v2")
        with pytest.raises(MCPError, match="sampling"):
            await called(conn, "summarize", text="x")
        with pytest.raises(MCPError, match="roots"):
            await called(conn, "folders")


async def test_a_model_reply_is_asked_of_the_handler_and_goes_back_to_the_server(era):
    seen: list[types.CreateMessageRequestParams] = []

    async def sample(ctx, params):
        seen.append(params)
        return types.CreateMessageResult(
            role="assistant",
            content=types.TextContent(text="in short"),
            model="the-model",
            stop_reason="endTurn",
        )

    async with connected(Demo(), era[0], handlers=Handlers(sampling=sample)) as conn:
        result = await called(conn, "summarize", text="a long text")
    assert text_of(result) == "the-model: in short"
    [asked] = seen
    assert (asked.system_prompt, asked.max_tokens) == ("Be brief.", 500)
    assert asked.messages[0].content.text == "a long text"
    assert asked.tools is None


async def test_the_folders_a_server_may_look_at_come_from_the_handler(era):
    async def roots(ctx):
        return types.ListRootsResult(
            roots=[types.Root(uri="file:///tmp/a", name="a"), types.Root(uri="file:///tmp/b")]
        )

    async with connected(Demo(), era[0], handlers=Handlers(roots=roots)) as conn:
        result = await called(conn, "folders")
    assert text_of(result) == "file:///tmp/a,file:///tmp/b"


@pytest.mark.filterwarnings("ignore::mcp.MCPDeprecationWarning")  # logging: the server's choice
async def test_a_servers_log_lines_go_to_the_handler(era):
    lines: list[tuple[str, object]] = []

    async def log(params):
        lines.append((params.level, params.data))

    handlers = Handlers(logging=log)
    async with connected(Demo(), era[0], handlers=handlers, log_level="info") as conn:
        await called(conn, "chatty")
        for _ in range(100):
            if lines:
                break
            await asyncio.sleep(0.01)
    assert lines == [("info", "hello from the server")]


# ---- hearing that a list changed ------------------------------------------------------------
# ---- 听说一个列表变了 ----
async def heard(conn, *, wait_s: float = 3.0) -> set[str]:
    for _ in range(int(wait_s / 0.02)):
        found = conn.changes()
        if found:
            return found
        await asyncio.sleep(0.02)
    return set()


async def test_a_server_that_says_its_tools_changed_is_noted_once(era):
    async with connected(Demo(), era[0]) as conn:
        assert conn.changes() == set()
        await called(conn, "poke")
        assert await heard(conn) == {"tools"}
        assert conn.changes() == set()  # taken: it is told once / 取走了：只说一次


async def test_the_new_tool_is_there_when_the_list_is_looked_at_again(era):
    async with connected(Demo(), era[0]) as conn:
        before = {t.name for t in await conn.list_tools()}
        await called(conn, "grow")
        assert await heard(conn) == {"tools"}
        after = {t.name for t in await conn.list_tools(fresh=True)}
    assert after - before == {"extra"}


async def test_a_connection_that_does_not_listen_hears_nothing_in_the_new_era():
    async with connected(Demo(), "auto", listen=False) as conn:
        await called(conn, "poke")
        await asyncio.sleep(0.2)
        assert conn.changes() == set()


async def test_a_change_stream_that_was_lost_leaves_every_list_it_covered_to_be_looked_at_again(
    monkeypatch,
):
    """The stream has no replay: whatever happened while it was down is unknown.

    流没有重放：它断开的那段时间里发生了什么，是不知道的。
    """
    monkeypatch.setattr(mcp_conn, "RELISTEN_START_S", 0.01)
    opened = 0

    class Cut:
        def __aiter__(self):
            return self

        async def __anext__(self):
            raise ConnectionResetError("cut")

    class Fake:
        @asynccontextmanager
        async def listen(self, **_):
            nonlocal opened
            opened += 1
            yield Cut()

    conn = ClientConnection(Demo().server, name="demo")
    conn.facts = ServerFacts(protocol=MODERN, list_changed=frozenset({"tools", "prompts"}))
    task = asyncio.create_task(conn._keep_listening(Fake()))
    for _ in range(500):
        if opened >= 2:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert opened >= 2  # it came back
    assert conn.changes() == {"tools", "prompts"}


def test_the_tasks_extension_is_used_only_on_the_newer_protocol():
    tasks = (mcp_tasks.TASKS_EXTENSION,)
    both = ServerFacts(protocol=MODERN, extensions=tasks, client_extensions=tasks)
    assert both.tasks
    assert not ServerFacts(protocol=LEGACY, extensions=tasks, client_extensions=tasks).tasks
    assert not ServerFacts(protocol=MODERN, extensions=tasks).tasks
    assert not ServerFacts(protocol=MODERN, client_extensions=tasks).tasks
    assert not ServerFacts(
        protocol=MODERN, extensions=tasks, client_extensions=tasks, capabilities_known=False
    ).tasks
    assert not ServerFacts(protocol=MODERN).tasks


def logs_to(levels: list[str]) -> Server:
    """A server that takes a log level, and says which ones it was asked for.

    一个接受日志级别的服务器，并记下它被要求过哪些。
    """

    async def on_set_logging_level(ctx, params):
        levels.append(params.level)
        return types.EmptyResult()

    return Server("logs", on_set_logging_level=on_set_logging_level)


@pytest.mark.filterwarnings("ignore::mcp.MCPDeprecationWarning")  # logging: the server's choice
async def test_the_log_level_is_a_request_to_an_older_server_and_not_to_a_newer_one(era):
    mode, version = era
    levels: list[str] = []

    async def log(params):
        pass

    async with connected(
        logs_to(levels), mode, handlers=Handlers(logging=log), log_level="warning"
    ) as conn:
        assert conn.facts.logging and conn.facts.protocol == version
    assert levels == ([] if version == MODERN else ["warning"])


async def cut() -> types.CallToolResult:
    raise MCPError(types.CONNECTION_CLOSED, "Connection closed")


async def test_a_connection_cut_under_a_request_is_called_a_sign_in_problem_only_if_it_was():
    async with connected(Demo()) as conn:
        assert not conn.login_needed
        with pytest.raises(MCPError, match="Connection closed"):
            await conn._through(cut())
        conn._ended = ExceptionGroup("ended", [NeedsLogin("sign in")])  # what ended it
        assert conn.login_needed
        with pytest.raises(NeedsLogin, match="pa mcp login demo"):
            await conn._through(cut())
        # only a cut connection is explained that way: another error is the server's own
        # 只有被切断的连接才这样解释：别的错误是服务器自己的
        with pytest.raises(MCPError, match="Method not found"):
            await conn._through(raises_other())
        conn._ended = RuntimeError("something else ended it")
        assert not conn.login_needed
        with pytest.raises(MCPError, match="Connection closed"):
            await conn._through(cut())


async def test_a_task_cut_under_the_owner_is_explained_like_any_other_request(monkeypatch):
    async def follow_cut(*_a, **_k):
        raise MCPError(types.CONNECTION_CLOSED, "Connection closed")

    async def cancel_cut(*_a, **_k):
        raise MCPError(types.CONNECTION_CLOSED, "Connection closed")

    monkeypatch.setattr(mcp_conn, "follow", follow_cut)
    monkeypatch.setattr(mcp_conn, "cancel_task", cancel_cut)
    server, _ = task_server([working()])
    async with connected(server, handlers=with_tasks()) as conn:
        with pytest.raises(MCPError, match="Connection closed"):
            await conn.follow_task("t-1", tool="x", wait_s=1)
        with pytest.raises(MCPError, match="Connection closed"):
            await conn.cancel_task("t-1")
        conn._ended = ExceptionGroup("ended", [NeedsLogin("sign in")])
        with pytest.raises(NeedsLogin, match="pa mcp login demo"):
            await conn.follow_task("t-1", tool="x", wait_s=1)
        with pytest.raises(NeedsLogin, match="pa mcp login demo"):
            await conn.cancel_task("t-1")


async def test_a_connection_that_is_already_closed_says_why_when_it_was_a_sign_in():
    async with connected(Demo()) as conn:
        pass
    with pytest.raises(ConnectionError, match="the connection to demo is closed"):
        await conn.list_tools()
    conn._ended = ExceptionGroup("ended", [NeedsLogin("sign in")])
    with pytest.raises(NeedsLogin, match="pa mcp login demo"):
        await conn.list_tools()
    conn._ended = RuntimeError("something else ended it")
    with pytest.raises(ConnectionError, match="the connection to demo is closed"):
        await conn.list_tools()


async def raises_other() -> types.CallToolResult:
    raise MCPError(types.METHOD_NOT_FOUND, "Method not found")


# ---- lifecycle ----------------------------------------------------------------------------------
# ---- 生命周期 ----
async def test_a_server_that_does_not_answer_in_time_is_a_start_error_not_a_hang():
    slow = MCPServer("slow")

    async def nap(ctx, call_next):
        if ctx.method in ("server/discover", "initialize"):
            await asyncio.sleep(5)
        return await call_next(ctx)

    slow.middleware.append(nap)
    conn = ClientConnection(slow, name="slow", connect_timeout_s=0.3)
    with pytest.raises(TimeoutError):
        await conn.start()
    assert describe_error(TimeoutError(), 0.3) == "it did not answer within 0.3 seconds"
    # a failed start leaves nothing running behind it
    # 失败的启动，不会在身后留下还在运行的东西
    assert [t for t in asyncio.all_tasks() if t.get_name() == "mcp:slow" and not t.done()] == []


async def test_a_closed_connection_says_so_and_closing_twice_is_harmless():
    conn = ClientConnection(Demo().server, name="demo")
    await conn.start()
    await conn.aclose()
    await conn.aclose()
    with pytest.raises(ConnectionError, match="the connection to demo is closed"):
        await called(conn, "add", a=1, b=1)


async def test_the_server_is_told_who_is_asking():
    seen: list[dict] = []
    demo = Demo()

    async def watch(ctx, call_next):
        if ctx.method == "initialize":
            seen.append(ctx.params["clientInfo"])
        return await call_next(ctx)

    demo.server.middleware.append(watch)
    async with connected(demo, "legacy"):
        pass
    [who] = seen
    assert who["name"] == "personal-agent" and who["title"] == "Qixu 栖序" and who["version"]


def test_what_an_error_group_wraps_is_found_and_described():
    inner = FileNotFoundError("no such program")
    wrapped = BaseExceptionGroup("tasks", [ExceptionGroup("more", [inner])])
    assert unwrap(wrapped) is inner
    assert unwrap(None) is None
    assert describe_error(wrapped, 30) == "the MCP program was not found"
    assert describe_error(None, 30) == "it could not be started"
    assert (
        describe_error(asyncio.CancelledError(), 30)
        == "it did not finish starting within 30 seconds"
    )
    assert describe_error(McpStartError("sign in first"), 30) == "sign in first"
    assert describe_error(RuntimeError("private\nsecond line"), 30) == "MCP operation unavailable"


def test_facts_of_an_unopened_connection_are_empty():
    facts = ServerFacts()
    assert not facts.modern and not facts.tasks and facts.list_changed == frozenset()


# ---- long-running calls (tasks) ------------------------------------------------------------------
# ---- 耗时很长的调用（任务） ----
@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(mcp_tasks, "MIN_POLL_S", 0.001)


def with_tasks(*, wait_s: float = 5.0, on_pending=None, **handlers) -> Handlers:
    extension = TasksExtension(server="demo", wait_s=wait_s, on_pending=on_pending)
    return Handlers(extensions=[extension], **handlers)


async def test_a_call_that_became_a_task_is_followed_to_its_result(quick):
    server, tasks = task_server([working(), working(), finished("built it")])
    async with connected(server, handlers=with_tasks()) as conn:
        assert conn.facts.tasks and conn.facts.extensions == (mcp_tasks.TASKS_EXTENSION,)
        result = await called(conn, "slow")
    assert text_of(result) == "built it" and not isinstance(result, ProductResult)
    assert tasks.looks == 3 and tasks.cancelled == []


async def test_what_a_task_asks_while_it_runs_goes_through_the_same_handlers(quick):
    server, tasks = task_server([working(), asking("Which?"), asking("Which?"), finished("done")])

    async def elicit(ctx, params):
        assert params.message == "Which?"
        return types.ElicitResult(action="accept", content={"x": "alpha"})

    async with connected(server, handlers=with_tasks(elicitation=elicit)) as conn:
        result = await called(conn, "slow")
    assert text_of(result) == "done"
    [update] = tasks.updates
    assert update["k1"]["action"] == "accept" and update["k1"]["content"] == {"x": "alpha"}


async def test_refusing_input_requests_cancellation_without_claiming_the_task_stopped(quick):
    server, tasks = task_server([asking()])

    async def elicit(ctx, params):
        return types.ErrorData(code=-1, message="no")  # type: ignore[return-value]

    async with connected(server, handlers=with_tasks(elicitation=elicit)) as conn:
        result = await called(conn, "slow")
    assert result.is_error and "Cancellation was requested" in text_of(result)
    assert "Stopping is not confirmed" in text_of(result)
    assert tasks.cancelled == ["t-1"]


async def test_a_task_that_is_still_going_is_handed_back_and_can_be_asked_about_and_cancelled(
    quick,
):
    server, tasks = task_server([working()])
    seen: list[mcp_tasks.Pending] = []
    async with connected(server, handlers=with_tasks(wait_s=0.05, on_pending=seen.append)) as conn:
        result = await called(conn, "slow")
        assert isinstance(result, ProductResult)
        assert "demo/slow is still running on the server as task t-1 (working)" in text_of(result)
        assert [(p.server, p.task_id, p.tool) for p in seen] == [("demo", "t-1", "slow")]

        again = await conn.follow_task("t-1", tool="slow", wait_s=0.05)
        assert isinstance(again, ProductResult) and "task t-1" in text_of(again)

        await conn.cancel_task("t-1")
    assert tasks.cancelled == ["t-1"]


async def test_a_task_that_finishes_later_is_collected_by_asking_again(quick):
    server, _ = task_server([working()] * 3 + [finished("late but whole")])
    async with connected(server, handlers=with_tasks(wait_s=0.001)) as conn:
        first = await called(conn, "slow")
        assert isinstance(first, ProductResult)
        collected = await conn.follow_task("t-1", tool="slow", wait_s=5)
    assert text_of(collected) == "late but whole"


async def test_the_older_era_has_no_tasks_even_if_the_client_would_speak_them():
    server, _ = task_server([finished("x")])
    async with connected(server, "legacy", handlers=with_tasks()) as conn:
        assert conn.facts.protocol == LEGACY and not conn.facts.tasks
