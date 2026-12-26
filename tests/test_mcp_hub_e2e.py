"""The hub and whole runs against real MCP servers, in both protocol eras.

`test_mcp_runs.py` uses stand-ins for the server; here the server is the SDK's own, reached through
the SDK's own client, so what a run does about a question in the middle of a call, a model request,
a change announcement or a long-running task is what really happens over the wire.

用真实的 MCP 服务器、在两个协议时代里，测中枢和完整的运行。

`test_mcp_runs.py` 用的是服务器的替身；这里的服务器是 SDK 自己的，用 SDK 自己的客户端去连，所以一次
运行对调用中途的提问、模型请求、变化通知或长时间任务做了什么，就是线路上真实发生的事。
"""

from __future__ import annotations

import asyncio
import json
import re

import pytest
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call
from mcp.server.mcpserver import MCPServer

from helpers import owner_message, text_of, timer
from mcp_servers import Demo, asking, finished, real_factory, task_server, working
from personal_agent.config import Config
from tooling import drain, outputs

EVERY_TOOL = ["add", "fail", "deploy", "summarize", "folders", "chatty", "poke", "grow", "slow"]
"""What the owner marked as reads, so a call is not itself an approval and the only thing that
asks the owner in these tests is the server."""


def server(name: str = "demo", **extra) -> dict:
    return {
        "name": name,
        "command": "unused",
        "pin": "auto",
        "read_only": EVERY_TOOL,
        "elicit_wait_s": 10,
        "connect_timeout_s": 10,
        "call_timeout_s": 10,
        **extra,
    }


def config(*servers: dict, policy: dict | None = None, **mcp) -> Config:
    return Config.model_validate({"mcp": {"servers": list(servers), **mcp}, "policy": policy or {}})


def call(name: str, args: dict | None = None, call_id: str = "c1", server_name: str = "demo"):
    return function_call(f"mcp__{server_name}__{name}", args or {}, call_id=call_id)


def hub_call(args: dict, call_id: str = "c1"):
    return function_call("mcp_hub", args, call_id=call_id)


@pytest.fixture(params=["auto", "legacy"])
def era(request) -> str:
    """The `protocol` setting: the newest era the server speaks, or the one before it."""
    return request.param


@pytest.fixture
async def build(make_app):
    apps = []

    def make(model: ScriptedModel, cfg: Config, *servers):
        app = make_app(model, config=cfg, mcp_factory=real_factory(*servers))
        apps.append(app)
        return app

    yield make
    for app in apps:
        await app.stop_services()


async def run(app, text: str = "go"):
    app.inbox.add(owner_message(text))
    return await drain(app)


def offered(model: ScriptedModel, call_index: int = 0) -> set[str]:
    return {t.name for t in model.calls[call_index].tools if t.name.startswith("mcp__")}


async def waiting(app):
    """The question that has reached the owner, once it has.  问题到达主人那里之后，就是它。"""
    for _ in range(500):
        found = [a for a in app.approvals.pending("main") if a.inline]
        if found:
            return found[0]
        await asyncio.sleep(0.01)
    raise AssertionError("the question never reached the owner")


async def owner_answers(app, text: str = "", *, yes: bool = True):
    """What the owner does when asked: `/approve N text`, or `/deny N`.

    主人被问到时做的事：`/approve N 文字`，或 `/deny N`。
    """
    approval = await waiting(app)
    app.approvals.decide(approval.id, yes, by="owner", note=text)
    return approval


async def run_and_answer(app, text: str = "", *, yes: bool = True, said: str = "go"):
    """One run during which the owner is asked once and answers.  一次运行，期间主人被问一次并回答。"""
    app.inbox.add(owner_message(said))
    results, approval = await asyncio.gather(drain(app), owner_answers(app, text, yes=yes))
    return results, approval


# ---- a question in the middle of a call -------------------------------------------------------------
# ---- 调用中途的提问 ----
async def test_a_question_in_the_middle_of_a_call_reaches_the_owner_and_the_answer_goes_back(
    build, era
):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("Deployed.")]])
    app = build(model, config(server(protocol=era)), demo)
    [result], approval = await run_and_answer(app, "beta", said="deploy v2")

    assert result.outcome.status == "completed"
    assert demo.answers == ["accept:beta"]
    out = outputs(app)["c1"]
    assert "v2 -> beta" in out and "The owner answered demo's question." in out
    # 它按审批的方式走：同一张表、同一个标签、同一条消息
    assert approval.inline and approval.tool == "demo/deploy"  # it travelled as an approval does
    [message] = [m for m in app.outbox.recent() if m.kind == "approval_request"]
    assert message.text.startswith("demo/deploy is asking you something while it works:")
    assert f"/approve {approval.id}" in message.text
    # 审计里留下了问了什么，没有留下答了什么
    [asked] = [r for r in app.audit.recent() if r.tool == "mcp:demo"]
    assert (asked.layer, asked.reason, asked.outcome) == ("mcp", "form", "answered")
    assert "beta" not in json.dumps(asked.args)


async def test_a_question_the_owner_declines_goes_back_as_a_decline(build, era):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("Left it.")]])
    app = build(model, config(server(protocol=era)), demo)
    [result], _ = await run_and_answer(app, yes=False)

    assert result.outcome.status == "completed"
    assert demo.answers == ["decline"]
    out = outputs(app)["c1"]
    assert "v2 -> decline" in out and "The owner declined demo's question." in out


async def test_an_answer_that_does_not_fit_is_asked_for_again(build, era):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("Deployed.")]])
    app = build(model, config(server(protocol=era)), demo)
    app.inbox.add(owner_message("deploy"))

    async def clumsy_then_clear():
        first = await owner_answers(app, "")  # a bare yes, with nothing written
        for _ in range(500):  # the same question comes back, as a new one
            later = [a for a in app.approvals.pending("main") if a.inline and a.id != first.id]
            if later:
                app.approvals.decide(later[0].id, True, by="owner", note="gamma")
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the question was not asked again")

    [result], _ = await asyncio.gather(drain(app), clumsy_then_clear())
    assert result.outcome.status == "completed" and demo.answers == ["accept:gamma"]
    assert len([m for m in app.outbox.recent() if m.kind == "approval_request"]) == 2


async def test_nobody_is_asked_in_a_run_nobody_is_watching(build, era):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("Could not.")]])
    app = build(model, config(server(protocol=era)), demo)
    app.inbox.add(timer("nightly", "deploy v2"))
    [result] = await drain(app)

    # 后台运行除非主动发消息，否则什么也不投递
    assert result.failure is None and result.outcome.status == "silent"  # a background run
    assert demo.answers == ["cancel"] and app.approvals.pending() == []
    assert not [m for m in app.outbox.recent() if m.kind == "approval_request"]
    session = app.runs.get(result.outcome.run_id).session_key
    assert "nobody was there to answer" in outputs(app, session)["c1"]


async def test_a_new_message_from_the_owner_closes_a_question_nobody_answered(build, era):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("Never mind.")]])
    app = build(model, config(server(protocol=era)), demo)
    app.inbox.add(owner_message("deploy"))

    async def owner_writes_instead():
        await waiting(app)
        app.approvals.supersede_inline("main")  # what the channel does for the next message

    [result], _ = await asyncio.gather(drain(app), owner_writes_instead())
    assert result.outcome.status == "completed" and demo.answers == ["cancel"]
    assert (
        "The owner wrote something else instead of answering demo's question."
        in (outputs(app)["c1"])
    )


async def test_an_unanswered_question_expires_and_the_call_carries_on(build, era, clock):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("Timed out.")]])
    app = build(model, config(server(protocol=era, elicit_wait_s=30)), demo)
    app.inbox.add(owner_message("deploy"))

    async def time_passes():
        await waiting(app)
        clock.advance(31)

    [result], _ = await asyncio.gather(drain(app), time_passes())
    assert result.outcome.status == "completed" and demo.answers == ["cancel"]
    assert "did not answer demo's question in time" in outputs(app)["c1"]


async def test_the_owner_can_switch_questions_off(build, era):
    demo = Demo()
    model = ScriptedModel([[call("deploy", {"title": "v2"})], [assistant_message("It failed.")]])
    app = build(model, config(server(protocol=era, elicitation="off")), demo)
    [result] = await run(app, "deploy")

    assert result.outcome.status == "completed"
    assert demo.answers == [] and app.approvals.pending() == []
    assert outputs(app)["c1"].startswith("Error")  # the server cannot ask, so its tool cannot work


# ---- asking for the model ---------------------------------------------------------------------------
# ---- 要模型 ----
async def test_sampling_is_off_until_the_owner_turns_it_on(build, era):
    model = ScriptedModel([[call("summarize", {"text": "long text"})], [assistant_message("No.")]])
    app = build(model, config(server(protocol=era)), Demo())
    [result] = await run(app, "summarize")

    assert result.outcome.status == "completed"
    assert len(model.calls) == 2  # the agent's two steps; nothing was written for the server
    assert outputs(app)["c1"].startswith("Error")


async def test_a_server_may_use_the_model_once_the_owner_has_said_yes(build, era):
    model = ScriptedModel(
        [
            [call("summarize", {"text": "a very long text"})],
            [assistant_message("In short.")],  # what the server's request gets back
            [assistant_message("Summarised.")],
        ]
    )
    app = build(model, config(server(protocol=era, sampling="ask")), Demo())
    [result], approval = await run_and_answer(app, said="summarize it")

    assert result.outcome.status == "completed" and len(model.calls) == 3
    assert approval.summary.startswith("wants me to write something with my model")
    out = outputs(app)["c1"]
    assert "In short." in out and "demo used the owner's model once." in out
    # 它没有拿到 agent 的上下文、工具，也没有拿到主人的对话
    sampled = model.calls[1]
    assert sampled.tools == [] and "summarize it" not in json.dumps(
        [text_of(i) for i in sampled.input]
    )
    # 它的花费算进这次运行
    assert app.runs.get(result.outcome.run_id).requests >= 3


async def test_a_refused_model_request_costs_nothing_and_the_call_fails_cleanly(build, era):
    model = ScriptedModel([[call("summarize", {"text": "x"})], [assistant_message("Refused.")]])
    app = build(model, config(server(protocol=era, sampling="ask")), Demo())
    [result], _ = await run_and_answer(app, yes=False)

    assert result.outcome.status == "completed" and len(model.calls) == 2
    out = outputs(app)["c1"]
    assert "The owner did not allow demo to use the model." in out
    assert "Error: the server demo/summarize reported a protocol error" in out


# ---- folders and log lines ----------------------------------------------------------------------------
# ---- 文件夹和日志行 ----
async def test_a_server_is_told_only_the_folders_the_owner_named(build, era, tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    model = ScriptedModel([[call("folders")], [assistant_message("Got them.")]])
    app = build(model, config(server(protocol=era, roots=[str(shared)])), Demo())
    await run(app, "where")

    assert shared.resolve().as_uri() in outputs(app)["c1"]
    assert str(tmp_path.parent) not in outputs(app)["c1"].replace(str(shared.resolve()), "")


async def test_a_server_without_folders_configured_is_told_none(build, era):
    model = ScriptedModel([[call("folders")], [assistant_message("None.")]])
    app = build(model, config(server(protocol=era)), Demo())
    await run(app, "where")
    assert outputs(app)["c1"].startswith("Error")


@pytest.mark.filterwarnings("ignore::mcp.MCPDeprecationWarning")
async def test_a_servers_log_lines_go_to_its_private_file_never_to_the_model(build, era):
    model = ScriptedModel([[call("chatty")], [assistant_message("Done.")]])
    app = build(model, config(server(protocol=era, log_level="info")), Demo())
    await run(app, "talk")

    log = app.mcp.log_path("demo")
    assert "hello from the server" in log.read_text()
    assert log.stat().st_mode & 0o777 == 0o600
    assert "hello from the server" not in outputs(app)["c1"]
    assert "hello from the server" not in json.dumps(
        [text_of(i) for call_ in model.calls for i in call_.input]
    )


# ---- the server says its tools changed ------------------------------------------------------------
# ---- 服务器说它的工具变了 ----
async def relisted(app, demo: Demo, before: int) -> bool:
    for _ in range(300):
        await app.mcp.prepare()
        if demo.requests.count("tools/list") > before:
            return True
        await asyncio.sleep(0.01)
    return False


async def test_a_server_that_says_its_tools_changed_is_listed_again_without_waiting(build, era):
    demo = Demo()
    model = ScriptedModel([[call("poke")], [assistant_message("Poked.")]])
    app = build(model, config(server(protocol=era), refresh_s=3600), demo)
    await run(app, "poke it")
    listings = demo.requests.count("tools/list")
    assert listings >= 1

    assert await relisted(app, demo, listings), "the announcement was never acted on"


async def test_a_server_that_stays_quiet_is_not_listed_again_before_it_is_due(build, era):
    demo = Demo()
    model = ScriptedModel([[assistant_message("one")], [assistant_message("two")]])
    app = build(model, config(server(protocol=era), refresh_s=3600), demo)
    await run(app, "first")
    listings = demo.requests.count("tools/list")
    await run(app, "second")
    assert demo.requests.count("tools/list") == listings


async def test_a_tool_the_server_adds_later_is_not_offered_until_the_owner_has_seen_it(build, era):
    demo = Demo()
    model = ScriptedModel(
        [[call("grow")], [assistant_message("Grew.")], [assistant_message("Looked.")]]
    )
    app = build(model, config(server(protocol=era), refresh_s=3600), demo)
    await run(app, "grow")
    assert "mcp__demo__extra" not in offered(model, 0)
    listings = demo.requests.count("tools/list")
    assert await relisted(app, demo, listings)

    await run(app, "what do you have now")
    assert "mcp__demo__extra" not in offered(model, 2)
    assert "1 tool(s) are new or changed since the owner reviewed them" in text_of(
        model.calls[2].input[-1]
    )


# ---- what a server has besides tools ---------------------------------------------------------------
# ---- 服务器除了工具还有什么 ----
def beyond(model: ScriptedModel, call_index: int = 0) -> bool:
    return "mcp_hub" in {t.name for t in model.calls[call_index].tools}


async def review_demo_catalog(app):
    await app.mcp.prepare()
    report = await app.mcp.inspect("demo")
    assert set(report.catalog_kinds) == {"resources", "templates", "prompts"}
    assert app.mcp.pin_catalog("demo", report) == 3
    await app.mcp.prepare()


async def test_the_hub_tool_is_there_only_while_a_server_offers_something_beyond_tools(build, era):
    plain = MCPServer("plain")

    @plain.tool()
    def ping() -> str:
        return "pong"

    first = ScriptedModel([[assistant_message("ok")]])
    await run(build(first, config(server("plain", protocol=era)), ("plain", plain)))
    assert not beyond(first)

    second = ScriptedModel([[assistant_message("ok")]])
    app = build(second, config(server(protocol=era)), Demo())
    await review_demo_catalog(app)
    await run(app)
    assert beyond(second)


async def test_the_model_can_see_and_read_what_a_server_exposes(build, era):
    model = ScriptedModel(
        [
            [hub_call({"action": "servers"}, "c1")],
            [hub_call({"action": "resources", "server": "demo"}, "c2")],
            [hub_call({"action": "read", "server": "demo", "uri": "notes://zed"}, "c3")],
            [assistant_message("The note says: note zed.")],
        ]
    )
    app = build(model, config(server(protocol=era)), Demo())
    await review_demo_catalog(app)
    [result] = await run(app, "what notes are there")

    assert result.outcome.status == "completed"
    seen = outputs(app)
    assert "demo: resources, prompts" in seen["c1"]
    assert "notes://one" in seen["c2"] and "notes://{name}" in seen["c2"]
    assert seen["c3"].startswith('<untrusted source="mcp:demo">') and "note zed" in seen["c3"]
    assert app.runs.get(result.outcome.run_id).tainted  # what a server says is outside text


async def test_the_model_can_fill_in_a_prompt_a_server_offers(build, era):
    model = ScriptedModel(
        [
            [hub_call({"action": "prompts", "server": "demo"}, "c1")],
            [
                hub_call(
                    {
                        "action": "prompt",
                        "server": "demo",
                        "name": "greet",
                        "arguments": {"name": "Ann"},
                    },
                    "c2",
                )
            ],
            [assistant_message("Hello, Ann.")],
        ]
    )
    app = build(model, config(server(protocol=era)), Demo())
    await review_demo_catalog(app)
    await run(app, "greet Ann")

    seen = outputs(app)
    assert "greet" in seen["c1"] and "Say hello to Ann" in seen["c2"]


async def test_a_resource_that_is_not_there_is_an_error_the_model_can_read(build, era):
    model = ScriptedModel(
        [
            [hub_call({"action": "read", "server": "demo", "uri": "other://nothing"})],
            [assistant_message("It is not there.")],
        ]
    )
    app = build(model, config(server(protocol=era)), Demo())
    await review_demo_catalog(app)
    [result] = await run(app, "read it")
    assert result.outcome.status == "completed"
    assert outputs(app)["c1"].startswith("Error")


async def test_the_owner_can_switch_resources_and_prompts_off(build, era):
    model = ScriptedModel([[assistant_message("ok")]])
    await run(build(model, config(server(protocol=era, resources=False)), Demo()))
    assert not beyond(model)


# ---- a long job the server carries on with ----------------------------------------------------------
# ---- 服务器继续做的长时间工作 ----
def jobs(script, **extra):
    served, tasks = task_server(script)
    return ("jobs", served), tasks, server("jobs", **extra)


async def test_a_call_that_became_a_task_is_followed_to_its_result(build):
    served, tasks, cfg = jobs([working(), finished("all done")], task_wait_s=5)
    model = ScriptedModel([[call("slow", server_name="jobs")], [assistant_message("Done.")]])
    app = build(model, config(cfg), served)
    [result] = await run(app, "run the job")

    assert result.outcome.status == "completed"
    assert (
        "all done" in outputs(app)["c1"]
        and "this is never what comes back" not in outputs(app)["c1"]
    )
    assert tasks.looks == 2


async def test_a_task_that_needs_an_answer_asks_the_owner_and_carries_on(build):
    served, tasks, cfg = jobs([asking("Which flavour?"), finished("all done")], task_wait_s=5)
    model = ScriptedModel([[call("slow", server_name="jobs")], [assistant_message("Done.")]])
    app = build(model, config(cfg), served)
    [result], approval = await run_and_answer(app, said="run the job")

    assert result.outcome.status == "completed"
    assert approval.tool == "jobs/slow" and approval.summary.startswith("Which flavour?")
    assert "all done" in outputs(app)["c1"]
    assert [u["k1"]["action"] for u in tasks.updates] == ["accept"]


async def test_a_task_still_going_is_handed_back_and_the_model_can_ask_after_it_and_stop_it(build):
    served, tasks, cfg = jobs([working()], task_wait_s=0.05)

    def continue_from(previous, action, call_id):
        def respond(received):
            [receipt] = [
                item["output"]
                for item in received.input
                if isinstance(item, dict)
                and item.get("type") == "function_call_output"
                and item.get("call_id") == previous
            ]
            [ref] = re.findall(r'task_id "(t_[a-f0-9]{32})"', receipt)
            return [hub_call({"action": action, "server": "jobs", "task_id": ref}, call_id)]

        return ModelStep.respond(respond)

    model = ScriptedModel(
        [
            [call("slow", server_name="jobs")],
            continue_from("c1", "task", "c2"),
            continue_from("c2", "cancel_task", "c3"),
            [assistant_message("Cancellation requested.")],
        ]
    )
    app = build(model, config(cfg), served)
    [first] = await run(app, "run the job")

    # 它还在做：模型被告知任务 id，以及怎么回头问
    seen = outputs(app)
    [ref] = re.findall(r'task_id "(t_[a-f0-9]{32})"', seen["c1"])
    assert "t-1" not in seen["c1"] and "mcp_hub" in seen["c1"]
    assert "still running" in seen["c2"] and ref in seen["c2"] and "t-1" not in seen["c2"]
    assert tasks.looks == 1
    # 停掉它是对服务器采取行动，所以要先问主人
    assert first.outcome.status == "awaiting_approval" and tasks.cancelled == []
    [approval] = app.approvals.pending()
    assert approval.tool == "mcp_hub"
    app.approvals.decide(approval.id, True, by="owner")
    [second] = await drain(app)

    assert second.outcome.status == "completed" and tasks.cancelled == ["t-1"]
    reply = outputs(app)["c3"]
    assert "Cancellation requested" in reply and ref in reply and "t-1" not in reply
    assert "Stopping is not confirmed" in reply and tasks.looks == 1


@pytest.mark.parametrize("action", ["task", "cancel_task"])
async def test_a_remote_task_id_is_never_accepted_as_a_local_receipt(build, action):
    served, tasks, cfg = jobs([working()], task_wait_s=0.05)
    model = ScriptedModel(
        [
            [call("slow", server_name="jobs")],
            [hub_call({"action": action, "server": "jobs", "task_id": "t-1"}, "c2")],
            [assistant_message("Unknown reference.")],
        ]
    )
    app = build(model, config(cfg), served)
    [result] = await run(app, "check")
    assert result.outcome.status == "completed" and app.approvals.pending() == []
    assert "cannot be verified" in outputs(app)["c2"]
    assert tasks.looks == 1 and tasks.cancelled == [] and tasks.updates == []


async def test_a_task_id_that_is_not_one_is_refused_before_anyone_is_asked(build):
    served, tasks, cfg = jobs([working()])
    model = ScriptedModel(
        [
            [hub_call({"action": "task", "server": "jobs", "task_id": "../etc/passwd"})],
            [assistant_message("That was not valid.")],
        ]
    )
    app = build(model, config(cfg), served)
    [result] = await run(app, "check")
    assert result.outcome.status == "completed" and tasks.looks == 0
    assert "not a task id" in outputs(app)["c1"]


async def test_a_server_that_does_not_do_tasks_is_never_asked_about_them(build):
    model = ScriptedModel(
        [
            [hub_call({"action": "task", "server": "demo", "task_id": "t-1"})],
            [assistant_message("No tasks there.")],
        ]
    )
    app = build(model, config(server()), Demo())
    await review_demo_catalog(app)
    await run(app, "check")
    assert beyond(model)
    assert outputs(app)["c1"].startswith("Error")


async def test_the_owner_can_switch_tasks_off(build):
    served, tasks, cfg = jobs([finished("all done")], tasks=False)
    model = ScriptedModel([[call("slow", server_name="jobs")], [assistant_message("Done.")]])
    app = build(model, config(cfg), served)
    [result] = await run(app, "run the job")

    # 没有声明这个扩展，服务器就按普通调用来回应
    assert result.outcome.status == "completed" and tasks.looks == 0
    assert "t-1" not in outputs(app)["c1"] or "all done" not in outputs(app)["c1"]
