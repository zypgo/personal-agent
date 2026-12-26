"""Recover real Web runs against synthetic, counted tools. No listener or external calls.

用真实工作者和进程内工具验证同一事件的领取、回执与终态。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import closing

import pytest
from agents import RunContextWrapper, function_tool
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from personal_agent.channels.web.channel import WebChannel
from personal_agent.config import AgentConfig, Config
from personal_agent.core.activity import activity_snapshot
from personal_agent.core.dispatcher import Dispatcher
from personal_agent.core.events import Kind, NewEvent
from personal_agent.core.worker import Worker
from personal_agent.harness.runctx import RunContext
from personal_agent.tools.base import Category, ToolDef
from web_fake import Web


class LostAcknowledgement(BaseException):
    """The harness committed the result, but the worker never acknowledged its lease."""


def queued(web, key):
    result = web.send("合成请求", client_id=key)
    assert result.json()["status"] == "queued"
    return web.events()[-1]["id"]


@pytest.mark.parametrize("last_attempt", [False, True], ids=["retryable", "exhausted"])
@pytest.mark.parametrize("outcome", ["completed", "step_limit"])
@pytest.mark.parametrize("restart", [True, False], ids=["startup", "expired-lease"])
async def test_lost_worker_ack_does_not_repeat_a_settled_answer_or_stop(
    make_app, monkeypatch, clock, outcome, restart, last_attempt
):
    first = (
        assistant_message("唯一合成回复")
        if outcome == "completed"
        else function_call("memory", {"command": "view", "path": "/memories"}, call_id="read_1")
    )
    model = ScriptedModel([[first], [assistant_message("意外重放")]])
    app = make_app(model, config=Config(agent=AgentConfig(max_turns=1)))
    if last_attempt:
        app.inbox.max_attempts = 1
    web = Web(app)
    with closing(web.client):
        web.pair()
        event = queued(web, "sample-lost-ack-001")

        def disappear(batch):
            assert list(batch.ids) == [event]
            raise LostAcknowledgement

        with monkeypatch.context() as crash:
            crash.setattr(app.inbox, "complete", disappear)
            with pytest.raises(LostAcknowledgement):
                await Worker(app).run_once()

        (reply,) = app.outbox.recent()
        if outcome == "completed":
            assert reply.text == "唯一合成回复"
        else:
            assert reply.kind == "notice" and app.runs.get(reply.run_id).status == "failed"
        if restart:
            app.recover()
        else:
            clock.advance(app.inbox.lease_s + 1)
        worker = Worker(app)
        await worker.run_once()
        assert await worker.run_once() is None
        assert app.inbox.get(event)["status"] == "done"
        if last_attempt:
            assert app.inbox.get(event)["attempts"] == 1
            assert not app.inbox.has_unreported_dead()
        assert len(model.calls) == 1
        assert [m.id for m in app.outbox.recent()] == [reply.id]
        dispatcher = Dispatcher(app, {"web": WebChannel(app)})
        assert (await dispatcher.deliver_once()).sent == [reply.id]
        app.recover()
        assert not (await dispatcher.deliver_once()).sent
        turns = web.client.get("/api/history").json()["turns"]
        assert [t["text"] for t in turns if t["direction"] == "out"] == [reply.text]


@pytest.mark.parametrize("clear_at", ["queued", "answer"])
async def test_session_clear_fences_queued_and_inflight_replies(make_app, clear_at):
    def reset():
        app.sessions.clear("main")
        app.sessions.append("main", [{"role": "user", "content": "新会话保留行"}])

    def return_old(_call):
        if clear_at == "answer":
            reset()
        return [assistant_message("迟到的旧会话结果")]

    model = ScriptedModel([ModelStep.respond(return_old)])
    app = make_app(model)
    web = Web(app)
    with closing(web.client):
        web.pair()
        event = queued(web, "sample-old-session-001")
        if clear_at == "queued":
            reset()
        worker = Worker(app)
        await worker.run_once()
        assert len(model.calls) == int(clear_at == "answer")
        assert app.sessions.items("main") == [{"role": "user", "content": "新会话保留行"}]
        assert not app.outbox.recent()
        assert app.inbox.get(event)["status"] == "done"
        assert await worker.run_once() is None
        assert "迟到的旧会话结果" not in web.client.get("/api/history").text


def test_activity_groups_event_reads_instead_of_querying_each_run(make_app):
    app = make_app()
    counts = {}
    started = set()
    selects = []

    def trace(statement):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(1)

    for index in range(1, 51):
        event = app.inbox.add(
            NewEvent(
                source="web",
                kind=Kind.MESSAGE,
                session_key="main",
                payload={"text": f"任务 {index}"},
            )
        )
        started.add(
            app.runs.start(
                session_key="main",
                trigger="message",
                profile="full",
                model="test",
                event_ids=[event.id],
            )
        )
        if index not in (1, 20, 50):
            continue
        selects.clear()
        app.db._conn.set_trace_callback(trace)
        try:
            items = activity_snapshot(app, limit=index)["items"]
        finally:
            app.db._conn.set_trace_callback(None)
        assert len(items) == index
        assert {item["id"] for item in items} == started
        assert {item["title"] for item in items} == {f"任务 {i}" for i in range(1, index + 1)}
        counts[index] = len(selects)
    assert counts[1] > 0
    assert max(counts.values()) == min(counts.values()), counts


def request_write(call_id):
    return [function_call("record_sample", {"text": "一次合成写入"}, call_id=call_id)]


def register_writer(app, action):
    @function_tool(name_override="record_sample", description_override="Record one sample.")
    async def write(ctx: RunContextWrapper[RunContext], text: str) -> str:
        return await action(ctx.context, text)

    app.tools.register(ToolDef(name="record_sample", category=Category.WRITE, tool=write))


async def approve(web):
    result = await Worker(web.app).run_once()
    assert result and result.outcome.status == "awaiting_approval"
    (pending,) = web.app.approvals.pending()
    assert pending.tool == "record_sample"
    response = web.client.post(
        f"/api/approvals/{pending.id}", headers=web.write, json={"decision": "approve"}
    )
    assert response.status_code == 200
    event = web.events()[-1]
    assert event["kind"] == "approval_response"
    return event["id"]


@pytest.mark.parametrize("lost", ["during_write", "after_result"])
async def test_a_retry_cannot_repeat_a_write_but_a_new_request_can(make_app, clock, lost):
    calls = []
    started = asyncio.Event()

    async def store(context, text):
        calls.append((context.run_id, text))
        if len(calls) == 1 and lost == "during_write":
            started.set()
            await asyncio.Event().wait()
        return "合成写入已记账"

    model = ScriptedModel(
        [
            request_write("initial"),
            *([RuntimeError("synthetic interruption")] if lost == "after_result" else []),
            request_write("changed_call_id"),
            [assistant_message("合成结果")],
            request_write("new_request"),
            [assistant_message("独立请求结果")],
        ]
    )
    app = make_app(model)
    register_writer(app, store)
    web = Web(app)
    with closing(web.client):
        web.pair()
        original = queued(web, "sample-write-0001")
        event = await approve(web)
        assert not calls and app.inbox.get(original)["status"] == "done"
        worker = Worker(app)
        if lost == "during_write":
            interrupted = asyncio.create_task(worker.run_once())
            try:
                await asyncio.wait_for(started.wait(), timeout=3)
                interrupted.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await interrupted
            finally:
                if not interrupted.done():
                    interrupted.cancel()
                await asyncio.gather(interrupted, return_exceptions=True)
        else:
            result = await worker.run_once()
            assert result.failure is not None
            assert len(model.calls) == 2
        assert len(calls) == 1
        old_run, text = calls[0]
        assert text == "一次合成写入"

        def outputs(call_id="initial"):
            return [
                row.get("output")
                for row in app.sessions.items("main")
                if row.get("type") == "function_call_output" and row.get("call_id") == call_id
            ]

        before = outputs()
        app.recover()
        recovered = outputs()
        clock.advance(app.inbox.lease_s + 60)
        await worker.run_once()
        assert len(calls) == 1
        assert app.inbox.get(event)["status"] == "done"
        assert await worker.run_once() is None
        rows = app.db.query(
            "SELECT call_id, outcome, layer FROM audit "
            "WHERE run_id=? AND tool='record_sample' ORDER BY id",
            (old_run,),
        )
        if lost == "during_write":
            assert len(rows) == 1 and rows[0]["call_id"] == "initial"
            assert rows[0]["outcome"] in {"cancelled", "interrupted"}
            assert len(model.calls) == 1
            assert not any(m.payload.get("final_response") for m in app.outbox.recent())
            assert len([m for m in app.outbox.recent() if m.kind == "notice"]) == 1
        else:
            assert [(r["call_id"], r["outcome"]) for r in rows] == [
                ("initial", "ok"),
                ("changed_call_id", "reused"),
            ]
            assert rows[1]["layer"] == "recovery"
            assert before == ["合成写入已记账"]
            assert recovered == before
            assert outputs() == before
            (reference,) = outputs("changed_call_id")
            assert reference and before[0] not in reference
            assert len([m for m in app.outbox.recent() if m.payload.get("final_response")]) == 1
            assert not app.approvals.pending()
        # A distinct user request with the same arguments must still be executable.
        # 新事件使用相同参数，不能被上一次的防重逻辑误伤。
        fresh = ScriptedModel([request_write("explicit_new"), [assistant_message("独立请求结果")]])
        app.model_factory = lambda _name: fresh
        new_event = queued(web, "sample-write-0002")
        assert new_event != original
        await approve(web)
        assert len(calls) == 1
        later = await worker.run_once()
        assert later and later.outcome.status == "completed"
        assert len(calls) == 2 and calls[-1] == (later.outcome.run_id, text)
        assert later.outcome.run_id != old_run


@pytest.mark.parametrize("cancel", [False, True])
async def test_web_run_releases_progress_even_when_a_tool_never_reports_its_end(make_app, cancel):
    started = asyncio.Event()
    release = asyncio.Event()
    active = []
    key = object()

    async def gate(context, _text):
        active.append(context.run_id)
        app.live.mcp_progress(context.run_id, key, 2, 4)
        started.set()
        await release.wait()
        return "合成进度已结束"

    model = ScriptedModel([request_write("progress"), [assistant_message("合成回复")]])
    app = make_app(model)
    register_writer(app, gate)
    web = Web(app)
    with closing(web.client), app.live.subscribe() as listener:
        web.pair()
        queued(web, "sample-progress-001")
        await approve(web)
        worker = asyncio.create_task(Worker(app).run_once())
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            (run_id,) = active
            assert app.live.mcp_progress_run() == run_id
            assert app.live.mcp_progress_snapshot(run_id) == {"progress": 2, "total": 4}
            assert app.live.mcp_progress_snapshot("unrelated") is None
            second = object()
            app.live.mcp_progress(run_id, second, 1)
            assert app.live.mcp_progress_run() is None
            assert app.live.mcp_progress_snapshot(run_id) is None
            app.live.mcp_progress_end(run_id, second)
            app.live.mcp_progress(run_id, second, 2)
            assert app.live.mcp_progress_snapshot(run_id) == {"progress": 2, "total": 4}
            if cancel:
                worker.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await worker
            else:
                release.set()
                assert (await worker).outcome.status == "completed"
        finally:
            release.set()
            if not worker.done():
                worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        app.live.mcp_progress(run_id, key, 3, 4)
        assert not app.live.busy and app.live.mcp_progress_run() is None
        assert app.live.mcp_progress_snapshot(run_id) is None
        await asyncio.sleep(0)
        notices = [event for event in listener.drain() if event["type"] == "mcp_progress"]
        assert notices and all(event == {"type": "mcp_progress"} for event in notices)
        assert "mcp_progress" not in json.dumps(activity_snapshot(app))
        assert "mcp_progress" not in web.client.get("/api/history").text
    assert app.live.listeners == 0


async def test_rejoining_a_project_mid_reply_cannot_revive_the_old_turn(make_app):
    root = make_app()
    identities = root.identities
    project = identities.create_project("owner", "合成项目").id
    invite = identities.create_member_invite("owner", project)
    actor = identities.redeem_member(invite.code, label="合成成员").principal.id
    shared = root.collaboration.get(project)
    web = Web(root)

    def rejoin(_):
        identities.revoke_member("owner", project, actor)
        identities.redeem_member(
            identities.create_member_invite("owner", project).code, existing_principal_id=actor
        )
        return [assistant_message("旧权限下的回复")]

    def submit(key):
        response = web.client.post(
            "/api/messages",
            headers=web.write,
            params={"space": project},
            files={"text": (None, "合成请求"), "client_id": (None, key)},
        )
        assert response.status_code == 200 and response.json()["status"] == "queued"

    model = ScriptedModel([ModelStep.respond(rejoin), [assistant_message("新授权下的回复")]])
    shared.model_factory = lambda _: model
    with closing(web.client):
        web.client.cookies.set("pa_session", root.web_auth.create_session(actor).token)
        submit("sample-rejoin-old-0001")
        worker = Worker(shared)
        await worker.run_once()
        assert len(model.calls) == 1 and not shared.outbox.recent()
        assert "旧权限下的回复" not in json.dumps(shared.sessions.items("main"), ensure_ascii=False)
        assert await worker.run_once() is None

        submit("sample-rejoin-new-0002")
        result = await worker.run_once()
        assert result and result.failure is None
        assert len(model.calls) == 2
        assert "旧权限下的回复" not in json.dumps(model.calls[1].input, ensure_ascii=False)
        report = await Dispatcher(shared, {"web": WebChannel(shared)}).deliver_once()
        assert len(report.sent) == 1
        history = web.client.get("/api/history", params={"space": project})
        replies = [t["text"] for t in history.json()["turns"] if t["direction"] == "out"]
        assert replies == ["新授权下的回复"]
        assert not root.outbox.recent() and not root.sessions.items("main")


async def test_an_approved_but_unclaimed_write_cannot_cross_a_conversation_reset(make_app):
    calls = []

    async def record(ctx, text):
        calls.append(text)
        return "旧会话的写入"

    model = ScriptedModel([request_write("approved"), [assistant_message("旧回复")]])
    app = make_app(model)
    register_writer(app, record)
    web = Web(app)
    with closing(web.client):
        web.pair()
        queued(web, "sample-reset-approval-0001")
        response = await approve(web)
        sent_before = [m.id for m in app.outbox.recent()]
        app.sessions.clear("main")
        app.sessions.append("main", [{"role": "user", "content": "新会话保留行"}])
        worker = Worker(app)
        await worker.run_once()
        assert not calls and len(model.calls) == 1
        assert app.inbox.get(response)["status"] == "done" and await worker.run_once() is None
        assert app.sessions.items("main") == [{"role": "user", "content": "新会话保留行"}]
        assert [m.id for m in app.outbox.recent()] == sent_before
