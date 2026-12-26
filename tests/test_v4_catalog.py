"""MCP client boundaries. Only synthetic inputs and in-process SDK transports."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

import mcp_types as types
import pytest
from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from mcp_servers import Tasks, working
from personal_agent.db import open_database
from personal_agent.plugins import mcp_tasks
from personal_agent.plugins.mcp_conn import ClientConnection, Handlers
from personal_agent.plugins.mcp_form import Form, FormProblem, parse_form
from personal_agent.plugins.mcp_input import ACTIVE, ActiveCall, Answer
from personal_agent.plugins.mcp_tasks import (
    CreateTaskResult,
    ProductResult,
    TaskOrigin,
    TasksExtension,
    TaskStore,
    TaskUnavailable,
    follow,
)
from test_mcp_input import Asker, Sampler, broker, form_params, sampling_params
from test_mcp_tasks import FakeSession, done_with, follow_it, question, task, text_of


def multi(default, **fields):
    return {
        "type": "array",
        "items": {"type": "string", "enum": [f"v{i}" for i in range(41)]},
        "default": default,
        **fields,
    }


@pytest.mark.parametrize("default", [["v40"], ["v1", "v1"], ["v1", 0], ["v1"] * 1001])
def test_invisible_or_invalid_default_cannot_be_approved(default):
    with pytest.raises(FormProblem):
        parse_form({"properties": {"choice": multi(default)}})


def test_id_is_matched_verbatim():
    assert not mcp_tasks.valid_task_id("t-1\n")


async def test_mismatched_id_is_stopped_before_input_and_never_retargeted():
    other = task("input_required", input_requests=question()).model_copy(update={"task_id": "t-2"})
    session = FakeSession([other])
    result = await follow_it(session, wait_s=0)
    assert session.methods() == ["tasks/get"]
    assert session.dispatched == []
    assert result.is_error and "t-2" not in text_of(result)


async def test_cancel_timeout_is_not_reported_as_stopped(monkeypatch):
    async def lost(*args):
        raise TimeoutError

    monkeypatch.setattr(mcp_tasks, "cancel_task", lost)
    session = FakeSession(
        [task("input_required", input_requests=question())],
        reply=types.ErrorData(code=-1, message="refused"),
    )
    result = await follow_it(session)
    assert result.is_error and "unknown" in text_of(result)
    assert "was cancelled" not in text_of(result)


async def test_waiting_receipt_does_not_have_to_match_the_final_output_schema():
    tasks = Tasks([working()])
    server = MCPServer("structured", extensions=[tasks])

    @server.tool()
    def slow() -> int:
        return 5

    conn = ClientConnection(
        server,
        name="structured",
        mode="auto",
        handlers=Handlers(extensions=[TasksExtension(server="structured", wait_s=0.01)]),
    )
    await conn.start()
    try:
        [tool] = await conn.list_tools()
        assert tool.output_schema
        result = await conn.call_tool("slow", {}, limit_s=2)
        assert isinstance(result, ProductResult) and not result.is_error
        assert "still running" in text_of(result)
        assert "structured_content" not in result.model_fields_set
        assert tasks.looks == 1 and not tasks.cancelled
    finally:
        await conn.aclose()


@pytest.mark.parametrize("defaults", [[], ["v0", "v39"]])
async def test_explicitly_approved_defaults_are_disclosed_and_submitted_exactly(defaults):
    asker = Asker(Answer("answered"))
    handler, _ = broker(asker=asker)
    reply = await handler.elicit(None, form_params(x=multi(defaults)))
    assert reply.action == "accept" and reply.content == {"x": defaults}
    [asked] = asker.asked
    assert "default " + (", ".join(defaults) or "[]") in asked.summary
    assert "v40" not in asked.summary


@pytest.mark.parametrize(
    "spec",
    [
        multi(["v0", "v1"], maxItems=1),
        multi([], minItems=1),
        multi(["v1"], minItems=True),
        multi(["v0"], maxItems=1.0),
        multi(None),
        multi(["v0"], minItems=2, maxItems=1),
        multi(["v0"], minItems=41),
        multi(["v40"]),
        multi(["v0", "v0"]),
        multi(["v0", 1]),
        multi(["Label"], items={"anyOf": [{"const": "v0", "title": "Label"}]}),
        multi(["v0"], items={"enum": ["v0", "V0"]}),
        multi(["v0"], items={"type": "number", "enum": ["v0"]}),
        multi(["a"], items={"enum": ["a", "b"], "enumNames": ["same", "same"]}),
    ],
)
async def test_bad_defaults_and_ambiguous_choices_open_no_question(spec):
    asker = Asker()
    handler, call = broker(asker=asker)
    result = await handler.elicit(None, form_params(x=spec))
    assert result.action == "decline" and not asker.asked and result.content is None
    assert not any("owner answered" in note for note in call.notes)


async def test_typed_choices_obey_limits_after_deduplication_and_retry():
    asker = Asker(Answer("answered", "v0, v0"), Answer("answered", "v0, v0, v1"))
    handler, _ = broker(asker=asker)
    result = await handler.elicit(None, form_params(x=multi(["v2", "v3"], minItems=2, maxItems=2)))
    assert result.action == "accept" and result.content == {"x": ["v0", "v1"]}
    assert len(asker.asked) == 2


async def test_defaults_cannot_be_cut_off_by_the_approval_summary():
    asker = Asker()
    handler, _ = broker(asker=asker)
    options = [f"item{i}-" + "x" * 72 for i in range(40)]
    reply = await handler.elicit(
        None,
        form_params(message="q" * 600, x=multi(options, items={"enum": options})),
    )
    assert reply.action == "decline" and asker.asked == []


def test_sdk_wire_limit_is_separate_from_the_visible_product_limit():
    values = [str(i) for i in range(1_000)]
    assert types.ElicitResult(action="accept", content={"x": values}).content == {"x": values}
    with pytest.raises(ValidationError):
        types.ElicitResult(action="accept", content={"x": [*values, "1000"]})
    with pytest.raises(FormProblem):
        parse_form({"properties": {"x": multi(values, items={"enum": values})}})


async def test_no_answer_or_model_call_when_the_original_owner_is_revoked_while_waiting():
    allowed = True

    def check():
        if not allowed:
            raise PermissionError

    class Revoke(Asker):
        async def ask(self, call, question):
            nonlocal allowed
            allowed = False
            return Answer("answered", "private-value")

    sampler = Sampler()
    handler, call = broker(asker=Revoke(), sampler=sampler, sampling="ask")
    call.require_current = check
    result = await handler.elicit(None, form_params(x={"type": "string"}))
    assert result.action == "cancel" and result.content is None
    allowed = True
    assert isinstance(await handler.sample(None, sampling_params()), types.ErrorData)
    assert not sampler.jobs
    assert not any("private-value" in note for note in call.notes)


ORIGIN = TaskOrigin("space-user-session-server", "compile", "tool-v1", None)


@contextmanager
def managed(store, *, ref=None, origin=ORIGIN, check=lambda: None):
    call = ActiveCall(
        "build",
        "compile",
        task_store=store,
        task_origin=origin,
        require_current=check,
        receipt_ref=ref,
    )
    token = ACTIVE.set(call)
    try:
        yield call
    finally:
        ACTIVE.reset(token)


async def start(session, **fields):
    return await follow(
        session,
        "t-1",
        server="build",
        tool="compile",
        wait_s=0.05,
        created=CreateTaskResult(task_id="t-1", **fields),
    )


@pytest.mark.parametrize("value", [None, False, 0, "", [], {}])
async def test_falsey_structured_outputs_are_preserved_when_resumed_after_reopening(
    tmp_path, clock, value
):
    schema = {"const": value}
    origin = replace(ORIGIN, output_schema=schema)
    path = tmp_path / "receipts.db"
    session = FakeSession(
        [
            task("working", status_message="PRIVATE"),
            task("completed", result={"content": [], "structuredContent": value}),
        ]
    )
    db = open_database(path)
    try:
        with managed(TaskStore(db, clock), origin=origin) as call:
            ack = await start(session)
            ref = call.receipt_ref
            assert ref and ref in text_of(ack) and "t-1" not in text_of(ack)
            assert call.effect_state == "acknowledged" and "PRIVATE" not in text_of(ack)
    finally:
        db.close()
    db = open_database(path)
    try:
        clock.advance(2)
        with managed(TaskStore(db, clock), ref=ref, origin=origin):
            result = await follow_it(session, wait_s=0.05)
        assert not result.is_error and "structured_content" in result.model_fields_set
        assert result.structured_content == value
        assert type(result.structured_content) is type(value)
        assert session.methods() == ["tasks/get", "tasks/get"]
        assert all(p.task_id == "t-1" for _, p in session.sent)
    finally:
        db.close()


@pytest.mark.parametrize(
    ("schema", "body"),
    [
        ({"type": "integer"}, {"structuredContent": False}),
        ({"type": "null"}, {}),
        ({"type": "string"}, {"structuredContent": "x", "resultType": "task"}),
        ({"$ref": "https://example.invalid/never"}, {"structuredContent": "x"}),
        ({"$ref": "file:///never"}, {"structuredContent": "x"}),
        ({"type": "integer"}, {"structuredContent": 1, "inputRequests": {}}),
    ],
)
async def test_invalid_schema_or_result_is_not_delivered_or_retried(db, clock, schema, body):
    result = {"content": [{"type": "text", "text": "PRIVATE"}], **body}
    session = FakeSession([task("completed", result=result)])
    with managed(TaskStore(db, clock), origin=replace(ORIGIN, output_schema=schema)):
        out = await start(session)
    assert isinstance(out, ProductResult) and out.is_error and "PRIVATE" not in text_of(out)
    assert session.methods() == ["tasks/get"]


async def test_remote_error_stays_external_and_does_not_need_structured_output(db, clock):
    session = FakeSession([task("completed", result={"content": [], "isError": True})])
    with managed(TaskStore(db, clock), origin=replace(ORIGIN, output_schema={"type": "number"})):
        out = await start(session)
    assert out.is_error and not isinstance(out, ProductResult)


@pytest.mark.parametrize("field", ["source", "tool", "digest"])
async def test_matching_the_handle_never_substitutes_for_matching_the_origin(db, clock, field):
    store = TaskStore(db, clock)
    record = store.register("build", CreateTaskResult(task_id="t-1"), ORIGIN)
    session = FakeSession([done_with("private-result")])
    with managed(store, ref=record.ref, origin=replace(ORIGIN, **{field: "changed"})) as call:
        assert (await follow_it(session)).is_error and call.effect_state == "unknown"
    assert not session.sent
    with pytest.raises(TaskUnavailable):
        store.load("other", record.ref)


def test_duplicate_handles_invalidate_both_and_local_refs_never_rebind(db, clock):
    store = TaskStore(db, clock)
    first = store.register("build", CreateTaskResult(task_id="t-1"), ORIGIN)
    with pytest.raises(TaskUnavailable):
        store.register("build", CreateTaskResult(task_id="t-1"), replace(ORIGIN, source="new"))
    with pytest.raises(TaskUnavailable):
        store.load("build", first.ref)
    other = store.register("other", CreateTaskResult(task_id="t-1"), ORIGIN)
    assert store.load("other", other.ref) == other


def test_database_compare_and_swap_is_cross_connection_and_bounded(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(mcp_tasks, "MAX_RECEIPTS", 1)
    path = tmp_path / "receipts.db"
    first, second = open_database(path), open_database(path)
    try:
        a, b = TaskStore(first, clock), TaskStore(second, clock)
        original = a.register("build", CreateTaskResult(task_id="t-1"), ORIGIN)
        other = b.load("build", original.ref)
        a.advance(original, phase="cancelling")
        with pytest.raises(TaskUnavailable):
            b.advance(other, phase="answering")
        with pytest.raises(TaskUnavailable):
            b.register("build", CreateTaskResult(task_id="t-2"), ORIGIN)
        assert b.load("build", original.ref).phase == "cancelling"
        clock.advance(86_400)
        assert b.register("build", CreateTaskResult(task_id="t-2"), ORIGIN).ref != original.ref
        with pytest.raises(TaskUnavailable):
            a.load("build", original.ref)
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("raw", ["{", "{}", "x" * 16_385])
def test_damaged_receipts_fail_closed(db, clock, raw):
    store = TaskStore(db, clock)
    record = store.register("build", CreateTaskResult(task_id="t-1"), ORIGIN)
    db.kv_set(mcp_tasks._PREFIX + record.ref, raw)
    with pytest.raises(TaskUnavailable):
        store.load("build", record.ref)


async def test_ttl_and_poll_floor_survive_a_new_call(db, clock):
    store = TaskStore(db, clock)
    stamp = datetime.fromtimestamp(clock.now(), UTC).isoformat()
    session = FakeSession(
        [
            mcp_tasks.GetTaskResult(task_id="t-1", status="working", poll_interval_ms=80_000),
            done_with("should never arrive"),
        ]
    )
    with managed(store) as call:
        result = await start(session, created_at=stamp, ttl_ms=70_000)
        assert not result.is_error
    clock.advance(60)
    with managed(store, ref=call.receipt_ref):
        assert "still running" in text_of(await follow_it(session, wait_s=0.05))
    clock.advance(10)
    with managed(store, ref=call.receipt_ref):
        assert (await follow_it(session)).is_error
    assert session.methods() == ["tasks/get"]


async def test_malformed_or_unprovable_ttl_blocks_before_the_first_poll(db, clock):
    for value in (None, "bad", "2026-07-28T10:00:00"):
        session = FakeSession([done_with("never")])
        with managed(TaskStore(db, clock)):
            assert (await start(session, created_at=value, ttl_ms=1000)).is_error
        assert not session.sent


async def test_update_ack_loss_never_repeats_the_question_or_the_write(db, clock):
    class Lost(FakeSession):
        async def send_request(self, request, result_type):
            result = await super().send_request(request, result_type)
            if request.method == "tasks/update":
                raise TimeoutError
            return result

    session = Lost(
        [task("input_required", input_requests=question("private-key"))],
        reply=types.ElicitResult(action="accept", content={"x": "private-value"}),
    )
    with managed(TaskStore(db, clock)) as call:
        assert "unknown" in text_of(await start(session)) and call.effect_state == "unknown"
    clock.advance(3)
    with managed(TaskStore(db, clock), ref=call.receipt_ref):
        assert (await follow_it(session, wait_s=0.05)).is_error
    assert session.methods() == ["tasks/get", "tasks/update", "tasks/get"]
    assert session.dispatched == ["private-key"]
    stored = db.kv_get(mcp_tasks._PREFIX + call.receipt_ref)
    assert all(
        token not in stored
        for token in ("private-key", "private-value", "Which?", "requestedSchema")
    )


@pytest.mark.parametrize("action", ["decline", "cancel"])
async def test_owner_decline_or_cancel_is_an_input_reply_not_a_job_cancellation(db, clock, action):
    first = task("input_required", input_requests=question())
    changed = task("input_required", input_requests=question())
    changed.input_requests["ask-1"].params.message = "changed"
    session = FakeSession([first, first, changed], reply=types.ElicitResult(action=action))
    store = TaskStore(db, clock)
    with managed(store) as call:
        await start(session)
    clock.advance(3)
    with managed(store, ref=call.receipt_ref):
        await follow_it(session, wait_s=0.05)
    clock.advance(3)
    with managed(store, ref=call.receipt_ref):
        assert (await follow_it(session, wait_s=0.05)).is_error
    assert session.dispatched == ["ask-1"]
    assert session.methods() == ["tasks/get", "tasks/update", "tasks/get", "tasks/get"]
    assert session.sent[1][1].input_responses["ask-1"].action == action


async def test_managed_error_does_not_bypass_cancel_approval(db, clock):
    session = FakeSession(
        [task("input_required", input_requests=question())],
        reply=types.ErrorData(code=-1, message="private-error"),
    )
    with managed(TaskStore(db, clock)):
        reply = await start(session)
    assert reply.is_error and "cancel_task" in text_of(reply)
    assert "private-error" not in text_of(reply) and session.methods() == ["tasks/get"]


async def test_cancellation_during_the_owner_wait_prevents_late_answer(db, clock):
    started, finish = asyncio.Event(), asyncio.Event()

    class Waiting(FakeSession):
        async def dispatch_input_request(self, ctx, request):
            started.set()
            await finish.wait()
            return await super().dispatch_input_request(ctx, request)

    session = Waiting([task("input_required", input_requests=question())])
    store = TaskStore(db, clock)
    with managed(store) as call:
        pending = asyncio.create_task(start(session))
        await asyncio.wait_for(started.wait(), 1)
        record = store.load("build", call.receipt_ref)
        assert record.can_cancel
        store.advance(record, phase="cancelling")
        finish.set()
        assert (await pending).is_error
    assert session.methods() == ["tasks/get"]


async def test_cancelling_a_python_wait_still_propagates(db, clock):
    started = asyncio.Event()

    class Waiting(FakeSession):
        async def send_request(self, request, result_type):
            started.set()
            await asyncio.Event().wait()

    with managed(TaskStore(db, clock)) as call:
        pending = asyncio.create_task(start(Waiting([])))
        await asyncio.wait_for(started.wait(), 1)
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
        assert call.receipt_ref and call.effect_state == "unknown"


async def test_bad_sdk_answer_is_never_recorded_as_accepted(monkeypatch):
    asker = Asker(Answer("answered", "v1"))
    handler, call = broker(asker=asker)
    monkeypatch.setattr(Form, "read", lambda *_: {"x": ["private"] * 1001})
    result = await handler.elicit(None, form_params(x=multi(["v0"])))
    assert result.action == "cancel" and result.content is None
    assert not any("private" in note or "owner answered" in note for note in call.notes)


async def test_retry_cannot_push_initially_visible_defaults_past_the_summary_limit():
    options = [f"v{i:02d}" + "x" * 35 for i in range(40)]
    spec = multi(options[:1], items={"enum": options})
    fields = parse_form({"properties": {"x": spec}}).describe()
    message = "Q" * (1990 - len(fields) - 3)
    asker = Asker(Answer("answered", "missing"))
    handler, _ = broker(asker=asker)
    reply = await handler.elicit(None, form_params(message=message, x=spec))
    assert len(asker.asked) == 1 and len(asker.asked[0].summary) == 1990
    assert reply.action == "decline" and reply.content is None


def test_an_edited_but_syntactically_valid_handle_is_not_sent_to_another_job(db, clock):
    store = TaskStore(db, clock)
    original = store.register("build", CreateTaskResult(task_id="t-1"), ORIGIN)
    key = mcp_tasks._PREFIX + original.ref
    db.kv_set(key, db.kv_get(key).replace("t-1", "t-2"))
    with pytest.raises(TaskUnavailable):
        store.load("build", original.ref)


async def test_creation_interval_is_kept_when_later_hints_are_omitted(db, clock):
    store = TaskStore(db, clock)
    session = FakeSession(
        [
            mcp_tasks.GetTaskResult(task_id="t-1", status="working"),
            done_with("ready"),
        ]
    )
    with managed(store) as call:
        await start(session, poll_interval_ms=80_000)
    clock.advance(40)
    with managed(store, ref=call.receipt_ref):
        assert "still running" in text_of(await follow_it(session, wait_s=0.05))
    assert session.looks == 1
    clock.advance(40)
    with managed(store, ref=call.receipt_ref):
        assert text_of(await follow_it(session, wait_s=0.05)) == "ready"
    assert session.looks == 2


async def test_get_timeout_does_not_become_a_working_receipt_on_immediate_retry(db, clock):
    class Lost(FakeSession):
        async def send_request(self, request, result_type):
            await super().send_request(request, result_type)
            await asyncio.sleep(0.5)
            pytest.fail("single get exceeded its budget")

    store = TaskStore(db, clock)
    session = Lost([task("working")])
    with managed(store) as call:
        assert "unknown" in text_of(await start(session))
    with managed(store, ref=call.receipt_ref):
        assert "unknown" in text_of(await follow_it(session, wait_s=0.05))
    assert session.looks == 1


@pytest.mark.parametrize("changed", ["clock", "id", "payload", "creation"])
async def test_damaged_get_cannot_be_followed_by_an_input_or_cancellation(db, clock, changed):
    stamp = datetime.fromtimestamp(clock.now(), UTC).isoformat()
    store = TaskStore(db, clock)
    values = {
        "clock": {"ttl_ms": 0},
        "id": {"task_id": "other-job"},
        "payload": {"result": {"content": []}},
        "creation": {"created_at": datetime.fromtimestamp(clock.now() + 1, UTC).isoformat()},
    }
    bad = task("input_required", input_requests=question()).model_copy(update=values[changed])
    session = FakeSession([bad])
    with managed(store) as call:
        assert (await start(session, created_at=stamp)).is_error
    with pytest.raises(TaskUnavailable):
        store.load("build", call.receipt_ref)
    assert session.methods() == ["tasks/get"] and session.dispatched == []


@pytest.mark.parametrize(
    "payload", [{"resultType": "task"}, {"resultType": None}, {"taskId": "another"}]
)
async def test_malformed_cancel_reply_is_never_an_ack(payload):
    class Broken:
        async def send_request(self, request, result_type):
            assert request.method == "tasks/cancel" and request.params.task_id == "t-1"
            return result_type.model_validate(payload)

    with pytest.raises((ValidationError, TaskUnavailable)):
        await mcp_tasks.cancel_task(Broken(), "t-1")
