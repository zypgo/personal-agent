"""Cancellation ownership, mixed work and verification decisions before final settlement."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from helpers import owner_message, timer
from personal_agent.config import Config, RetentionConfig
from personal_agent.core.events import Kind, NewEvent
from personal_agent.core.worker import Worker
from personal_agent.harness.runner import Harness
from personal_agent.maintenance import Janitor
from tooling import Spy, install


@pytest.mark.parametrize("after_write", [False, True])
@pytest.mark.parametrize("cancel_me", [False, True])
async def test_model_cancellation_is_bounded_and_the_worker_continues(
    make_app, after_write, cancel_me
):
    async def interrupt(_):
        if cancel_me:
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
        raise asyncio.CancelledError()

    steps = (
        [[function_call("notes", {"text": "write-once"}, call_id="write")]] if after_write else []
    )
    model = ScriptedModel([*steps, ModelStep(responder=interrupt), [assistant_message("next")]])
    app = make_app(model, config=Config(policy={"allow": ["notes"]}))
    app.inbox.max_attempts = 1
    spy = install(app, Spy())
    worker = Worker(app)
    first = app.inbox.add(owner_message("one")).id
    second = app.inbox.add(owner_message("two", session="independent")).id
    result = await worker.run_once()
    assert asyncio.current_task().cancelling() == 0 and not result.batch.lost
    assert app.inbox.get(first)["attempts"] == 1
    if after_write:
        assert result.outcome.status == "failed"
        assert app.inbox.get(first)["status"] == "done"
        assert "核实" in app.outbox.recent()[0].text
    else:
        assert result.failure and not result.failure.environmental
        assert app.inbox.get(first)["status"] == "dead"
    assert (await worker.run_once()).outcome.final_text == "next"
    assert app.inbox.get(second)["status"] == "done"
    assert await worker.run_once() is None
    assert spy.ran() == (["write-once"] if after_write else [])


async def test_a_parent_cancellation_still_returns_the_lease_and_propagates(make_app):
    ready = asyncio.Event()

    async def pause(_):
        ready.set()
        await asyncio.Event().wait()

    app = make_app(ScriptedModel([ModelStep(responder=pause)]))
    first = app.inbox.add(owner_message("one")).id
    task = asyncio.create_task(Worker(app).run_once())
    await asyncio.wait_for(ready.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = app.inbox.get(first)
    assert row["status"] == "pending" and row["attempts"] == 0
    assert app.runs.recent()[0].status == "cancelled"
    assert not app.outbox.recent()


@pytest.mark.parametrize("order", ["timer-first", "message-first"])
async def test_mixed_timer_and_owner_input_are_one_continuing_turn(make_app, order):
    model = ScriptedModel([[assistant_message("first")], [assistant_message("one reply")]])
    app = make_app(model)
    worker = Worker(app)
    key = "timer:odd"
    app.inbox.add(owner_message("EARLIER", session=key))
    await worker.run_once()
    events = [timer("odd", "TICK"), owner_message("LATER", session=key, recipient="personal")]
    if order == "message-first":
        events.reverse()
    for event in events:
        app.inbox.add(event)
    result = await worker.run_once()
    assert len(model.calls) == 2 and not result.failure
    assert all(piece in str(model.calls[-1].input) for piece in ["EARLIER", "TICK", "LATER"])
    assert app.sessions.generation(key) == 0 and app.inbox.counts()["done"] == 3
    [answer] = [m for m in app.outbox.recent() if m.text == "one reply"]
    assert answer.recipient == "personal"


async def test_no_history_materialization_for_empty_supersession(make_app, monkeypatch):
    model = ScriptedModel([[assistant_message("answer")] for _ in range(24)])
    app = make_app(model)
    entered = False
    reads = 0
    projection = app.sessions.projection
    supersede = Harness._supersede

    def observe(key):
        nonlocal reads
        reads += int(entered)
        return projection(key)

    def during(self, ctx):
        nonlocal entered
        entered = True
        try:
            return supersede(self, ctx)
        finally:
            entered = False

    monkeypatch.setattr(app.sessions, "projection", observe)
    monkeypatch.setattr(Harness, "_supersede", during)
    worker = Worker(app)
    for index in range(24):
        app.inbox.add(owner_message(f"new {index}"))
        assert (await worker.run_once()).outcome.status == "completed"
    print(f"24 ordinary turns: {reads} projections for empty supersession")
    assert not reads


class _PowerLoss(BaseException):
    pass


@pytest.mark.parametrize("last", [False, True])
@pytest.mark.parametrize("prune", [False, True])
async def test_a_verification_decision_survives_a_crash_before_settlement(
    make_app, monkeypatch, clock, last, prune
):
    model = ScriptedModel(
        [
            [
                function_call(
                    "send_message",
                    {"text": "one local output", "urgency": "normal"},
                    call_id="first",
                )
            ],
            [
                function_call(
                    "send_message",
                    {"text": "one local output", "urgency": "urgent"},
                    call_id="conflict",
                )
            ],
            [function_call("notes", {"text": "unexpected downstream write"}, call_id="derived")],
            [assistant_message("unexpected")],
        ]
    )
    app = make_app(model, config=Config(policy={"allow": ["send_message", "notes"]}))
    app.inbox.max_attempts = 1 if last else 3
    app.inbox.max_age_s = 5 * 86400
    spy = install(app, Spy())
    event = app.inbox.add(owner_message("one work item")).id
    settle = app.inbox.settle

    def crash(*args, **kwargs):
        settle(*args, **kwargs)
        raise _PowerLoss

    with monkeypatch.context() as failure:
        failure.setattr(app.inbox, "settle", crash)
        with pytest.raises(_PowerLoss):
            await Worker(app).run_once()
    [run] = app.runs.recent()
    assert app.audit.outcome_of(run.id, "first") == "ok" and len(model.calls) == 2
    assert app.inbox.get(event)["done_at"] is None
    assert [m.text for m in app.outbox.recent()] == ["one local output"]
    app.recover()
    janitor = Janitor(
        app.db,
        RetentionConfig(records_days=1, runs_days=1, audit_days=1, memory_history_days=0),
        clock,
    )
    if prune:
        clock.advance(2 * 86400)
        janitor.prune()
        assert app.audit.outcome_of(run.id, "first") == "ok"
    worker = Worker(app)
    await worker.run_once()
    assert not spy.ran() and len(model.calls) == 2
    assert app.inbox.get(event)["status"] == "done"
    assert app.inbox.get(event)["attempts"] == (1 if last else 2)
    assert await worker.run_once() is None
    notices = [m.text for m in app.outbox.recent() if m.kind == "notice"]
    assert len(notices) == 1 and "没有可靠回执" in notices[0]
    assert [m.text for m in app.outbox.recent() if m.kind == "message"] == ["one local output"]
    if prune:
        clock.advance(2 * 86400)
        janitor.prune()
        assert not app.db.query("SELECT 1 FROM audit WHERE run_id=?", (run.id,))


@pytest.mark.parametrize("mode", ["drop", "interrupt"])
async def test_explicit_abandonment_retires_only_the_answered_checkpoint(make_app, clock, mode):
    ready = asyncio.Event()

    async def after_write(_):
        if mode == "drop":
            raise RuntimeError("transient")
        ready.set()
        await asyncio.Event().wait()

    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="approved")],
            ModelStep(responder=after_write),
            [assistant_message("new")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    worker = Worker(app)
    app.inbox.add(owner_message("write once"))
    run = (await worker.run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    if mode == "drop":
        assert (await worker.run_once(on_failure="drop")).failure
    else:
        task = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(ready.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert app.inbox.drop_pending("main", "owner interrupted") == 1

    assert spy.ran() == ["synthetic"] and app.audit.outcome_of(run, "approved") == "ok"
    assert app.inbox.counts()["dead"] == 1
    assert app.approvals.load_run(run) is None
    assert app.runs.get(run).status == "cancelled"
    assert app.approvals.get(approval.id).status == "approved"
    app.recover()
    assert await worker.run_once() is None
    assert all(m.kind == "approval_request" for m in app.outbox.recent())
    app.sessions.clear("main")
    app.inbox.add(owner_message("next"))
    assert (await worker.run_once()).outcome.final_text == "new"
    assert spy.ran() == ["synthetic"]
    clock.advance(2 * 86400)
    app.approvals.expire_due()
    Janitor(
        app.db,
        RetentionConfig(records_days=1, runs_days=1, audit_days=1, memory_history_days=0),
        clock,
    ).prune()
    assert app.runs.get(run) is None and not app.audit.outcome_of(run, "approved")


@pytest.mark.parametrize("mode", ["discard", "drop_pending"])
@pytest.mark.parametrize("scenario", ["pending", "old", "stamped", "mismatched", "rollback"])
async def test_abandonment_respects_approval_round_and_settlement(
    make_app, monkeypatch, mode, scenario
):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "original"}, call_id="one")],
            [function_call("shell", {"command": "new"}, call_id="two")],
            [assistant_message("done")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    worker = Worker(app)
    app.inbox.add(owner_message("first"))
    run = (await worker.run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    if scenario == "old":
        app.approvals.decide(approval.id, True, by="owner")
        assert (await worker.run_once()).outcome.status == "awaiting_approval"
        [approval] = app.approvals.pending()
    if scenario in {"pending", "old"}:
        app.inbox.add(
            NewEvent("approval", Kind.APPROVAL_RESPONSE, "main", {"run_id": run, "generation": 1})
        )
    else:
        app.approvals.decide(approval.id, True, by="owner")
    if scenario == "mismatched":
        app.db.execute(
            "UPDATE run_states SET meta=json_set(meta,'$.event_ids',json('[123456]')) WHERE run_id=?",
            (run,),
        )
    before = app.approvals.load_run(run)
    batch = app.inbox.claim("explicit")
    if scenario == "stamped":
        app.inbox.settle(batch, batch.ids)

    def abandon():
        if mode == "discard":
            app.inbox.discard(batch, "gave up")
        else:
            app.inbox.drop_pending("main", "gave up")

    if scenario == "rollback":

        def crash(_):
            raise _PowerLoss

        monkeypatch.setattr(app.approvals, "drop_run", crash)
        with pytest.raises(_PowerLoss):
            abandon()
        assert app.inbox.get(batch.ids[0])["status"] == "leased"
    else:
        abandon()
        assert app.inbox.get(batch.ids[0])["status"] == (
            "done" if scenario == "stamped" else "dead"
        )
    assert app.approvals.load_run(run) == before and app.runs.get(run).status == "awaiting_approval"
    if scenario in {"old", "pending"}:
        app.approvals.decide(approval.id, True, by="owner")
        assert (await worker.run_once()).outcome.status == (
            "completed" if scenario == "old" else "awaiting_approval"
        )
        assert spy.ran() == (["original", "new"] if scenario == "old" else ["original"])


async def test_discard_does_not_retire_a_checkpoint_with_another_live_response(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "only once"}, call_id="one")],
            [assistant_message("done")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    worker = Worker(app)
    app.inbox.add(owner_message("first"))
    run = (await worker.run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    batch = app.inbox.claim("first-response")
    app.inbox.add(
        NewEvent("approval", Kind.APPROVAL_RESPONSE, "main", {"run_id": run, "generation": 1})
    )
    app.inbox.discard(batch, "gave up")
    assert app.approvals.load_run(run) is not None
    assert (await worker.run_once()).outcome.final_text == "done" and spy.ran() == ["only once"]


@pytest.mark.parametrize("source", ["cli", "web"])
@pytest.mark.parametrize("stop", ["none", "local", "peer"])
async def test_stop_during_approved_tool_blocks_the_next_request(
    make_app, monkeypatch, source, stop
):
    """Synthetic interleaving: two contexts share one valid lease, not two claimants."""
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="c")],
            [assistant_message("normal")],
        ]
    )
    app = make_app(model, config=Config(web={"enabled": True, "stream_responses": True}))
    peer = make_app()
    spy = install(app, Spy())
    shell = app.tools.get("shell").tool
    invoke = shell.on_invoke_tool
    seen = []

    async def delayed_receipt(tc, raw):
        result = await invoke(tc, raw)
        ctx = tc.context
        assert ctx.lease and ctx.approval_generation is not None
        if stop != "none":
            writer = replace(ctx, app=peer) if stop == "peer" else ctx
            assert writer.app.audit.outcome_of(ctx.run_id, "c") == "running"
            writer.latch_verification("binding_changed")
        ctx.require_authorized()
        seen.append(ctx.tool_verify_reason)
        return result

    monkeypatch.setattr(shell, "on_invoke_tool", delayed_receipt)
    worker = Worker(app)
    app.inbox.add(owner_message("one", source=source))
    first = await worker.run_once()
    run = first.outcome.run_id
    assert first.outcome.status == "awaiting_approval" and not spy.ran()
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    result = await worker.run_once()
    assert seen == ["binding_changed" if stop == "local" else None]
    assert not result.failure and app.audit.outcome_of(run, "c") == "ok"
    app.recover()
    assert await worker.run_once() is None
    assert spy.ran() == ["synthetic"] and app.inbox.counts()["done"] == 2
    assert app.approvals.load_run(run) is None
    assert app.runs.get(run).requests == len(model.calls) == (2 if stop == "none" else 1)
    [reply] = [m for m in app.outbox.recent() if m.kind in ("message", "notice")]
    if stop == "none":
        assert result.outcome.status == "completed"
        assert reply.kind == "message" and reply.text == "normal"
    else:
        assert result.outcome.error == "tool outcome needs verification"
        assert reply.kind == "notice" and "核实" in reply.text
        assert app.db.scalar("SELECT count(*) FROM audit WHERE layer='verification'") == 1


@pytest.mark.parametrize("ending", ["_finish", "_suspend", "_stop"])
async def test_peer_verification_just_before_the_terminal_transaction(
    make_app, monkeypatch, ending
):
    """The last read before the write transaction may already be out of date."""
    output = {
        "_finish": assistant_message("stale"),
        "_suspend": function_call("shell", {"command": "not approved"}, call_id="pending"),
        "_stop": function_call("notes", {"text": "once"}, call_id="written"),
    }[ending]
    model = ScriptedModel([[output]])
    config = Config(agent={"max_turns": 1}, policy={"allow": ["notes"]})
    app = make_app(model, config=config)
    peer = make_app()
    spy = install(app, Spy())
    original = getattr(Harness, ending)
    stopped = []

    def commit(self, ctx, *args, **kwargs):
        if not stopped:
            assert ctx.lease and not ctx.tool_verify_reason
            stopped.append(replace(ctx, app=peer).latch_verification("binding_changed"))
        return original(self, ctx, *args, **kwargs)

    monkeypatch.setattr(Harness, ending, commit)
    app.inbox.add(owner_message("one"))
    worker = Worker(app)
    result = await worker.run_once()
    assert stopped == ["binding_changed"]
    assert result.outcome.error == "tool outcome needs verification"
    app.recover()
    assert await worker.run_once() is None
    assert len(model.calls) == 1 and spy.ran() == (["once"] if ending == "_stop" else [])
    assert not app.approvals.pending() and app.approvals.load_run(result.outcome.run_id) is None
    [notice] = app.outbox.recent()
    assert notice.kind == "notice" and "核实" in notice.text
    assert app.inbox.counts()["done"] == 1


async def test_peer_stop_after_failure_snapshot_prevents_retry(make_app, monkeypatch):
    model = ScriptedModel([RuntimeError("transient")])
    app = make_app(model)
    peer = make_app()
    recover = Harness._check_recovery
    stopped = []

    def interleave(self, ctx, **kwargs):
        receipts = recover(self, ctx, **kwargs)
        if kwargs.get("include_current") and not stopped:
            stopped.append(replace(ctx, app=peer).latch_verification("binding_changed"))
        return receipts

    monkeypatch.setattr(Harness, "_check_recovery", interleave)
    event = app.inbox.add(owner_message("one")).id
    result = await Worker(app).run_once()
    assert stopped == ["binding_changed"]
    assert not result.failure and result.outcome.error == "tool outcome needs verification"
    assert app.inbox.get(event)["status"] == "done" and len(model.calls) == 1
    [notice] = app.outbox.recent()
    assert notice.kind == "notice" and "核实" in notice.text


@pytest.mark.parametrize("invalidate", ["clear", "lease", "revoke"])
async def test_peer_stop_does_not_grant_authority_to_notify(
    make_app, monkeypatch, clock, invalidate
):
    app = make_app(ScriptedModel([[assistant_message("stale")]]))
    peer = make_app()
    finish = Harness._finish
    event = app.inbox.add(owner_message("one")).id

    def invalidate_after_stop(self, ctx, text):
        replace(ctx, app=peer).latch_verification("binding_changed")
        if invalidate == "clear":
            peer.sessions.clear(ctx.session_key)
        elif invalidate == "lease":
            clock.advance(app.inbox.lease_s + 1)
            assert peer.inbox.claim("next").ids == [event]
        else:
            peer.db.execute(
                "UPDATE principals SET authz_version=authz_version+1 WHERE id=?",
                (peer.space_owner_id,),
            )
        return finish(self, ctx, text)

    monkeypatch.setattr(Harness, "_finish", invalidate_after_stop)
    result = await Worker(app).run_once()
    assert not app.outbox.recent()
    if invalidate == "lease":
        assert result.batch.lost and app.inbox.get(event)["lease_owner"] == "next"
    else:
        assert app.inbox.get(event)["status"] == "done"


@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("last", [False, True])
@pytest.mark.parametrize("crash", [False, True])
async def test_a_late_receipt_cannot_override_an_earlier_verification_stop(
    make_app, clock, monkeypatch, approved, last, crash
):
    """A loses the lease while returning a local draft. B may die while settling."""
    tool_name = "prepare_workspace_action"
    args = {"action": "create_space", "action_key": "one", "target_id": "", "draft_json": "{}"}
    model = ScriptedModel(
        [
            [function_call(tool_name, args, call_id="inflight")],
            [assistant_message("independent")],
        ]
    )
    policy = {"always_ask": [tool_name]} if approved else {"allow": [tool_name]}
    app = make_app(model, config=Config(policy=policy))
    app.inbox.max_attempts = 1 if last else 4
    event = app.inbox.add(owner_message("draft only")).id
    if approved:
        assert (await Worker(app).run_once()).outcome.status == "awaiting_approval"
        [approval] = app.approvals.pending()
        app.approvals.decide(approval.id, True, by="owner")
    first = app.inbox.claim("previous")
    ready = asyncio.Event()
    release = asyncio.Event()
    tool = app.tools.get(tool_name).tool
    invoke = tool.on_invoke_tool
    drafts = []

    async def delay(ctx, raw):
        result = await invoke(ctx, raw)
        drafts.append(result.receipt_ref)
        ready.set()
        await release.wait()
        return result

    monkeypatch.setattr(tool, "on_invoke_tool", delay)
    old = asyncio.create_task(Harness(app).run(first))
    try:
        await asyncio.wait_for(ready.wait(), 2)
        [original] = app.runs.recent()
        assert drafts[0] and app.audit.outcome_of(original.id, "inflight") == "running"
        clock.advance(app.inbox.lease_s + 1)
        if crash:
            settle = app.inbox.settle

            def power_loss(*args, **kwargs):
                settle(*args, **kwargs)
                raise _PowerLoss

            with monkeypatch.context() as failure:
                failure.setattr(app.inbox, "settle", power_loss)
                with pytest.raises(_PowerLoss):
                    await Worker(app).run_once()
            assert app.inbox.get(first.ids[0])["done_at"] is None
            assert all(m.kind != "notice" for m in app.outbox.recent())
        else:
            await Worker(app).run_once()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await old

    assert app.audit.outcome_of(original.id, "inflight") == "ok"
    if last and not crash:
        assert app.runs.get(original.id).error == "tool outcome needs verification"
    app.recover()
    worker = Worker(app)
    await worker.run_once()
    assert len(model.calls) == 1 and len(drafts) == 1
    assert all(app.inbox.get(i)["status"] == "done" for i in (event, *first.ids))
    [notice] = [m for m in app.outbox.recent() if m.kind == "notice"]
    assert "没有可靠回执" in notice.text
    assert app.approvals.load_run(original.id) is None
    assert app.db.scalar("SELECT count(*) FROM audit WHERE layer='verification'") >= 1
    app.inbox.add(owner_message("another request"))
    assert (await worker.run_once()).outcome.final_text == "independent"
    assert len(drafts) == 1 and await worker.run_once() is None


async def test_internal_cancel_retries_only_the_unfinished_work(make_app, clock):
    async def interrupt(_):
        asyncio.current_task().cancel()
        await asyncio.sleep(0)

    model = ScriptedModel(
        [
            [function_call("notes", {"text": "once"}, call_id="one")],
            ModelStep(responder=interrupt),
            [assistant_message("independent done")],
            [function_call("notes", {"text": "once"}, call_id="new-id")],
            [assistant_message("resumed")],
        ]
    )
    app = make_app(model, config=Config(policy={"allow": ["notes"]}))
    spy = install(app, Spy())
    worker = Worker(app)
    event = app.inbox.add(owner_message("initial")).id
    app.inbox.add(owner_message("independent", session="other"))
    assert (await worker.run_once()).failure and app.inbox.get(event)["attempts"] == 1
    assert (await worker.run_once()).outcome.final_text == "independent done"
    clock.advance(100)
    assert (await worker.run_once()).outcome.final_text == "resumed"
    assert app.inbox.get(event)["attempts"] == 2 and app.inbox.counts()["done"] == 2
    assert spy.ran() == ["once"] and await worker.run_once() is None


@pytest.mark.parametrize("conflict", ["result", "failure"])
async def test_unverified_replay_or_failure_is_latched_before_a_crash(
    make_app, monkeypatch, clock, conflict
):
    from personal_agent.core.sessions import SdkSession
    from personal_agent.harness.errors import ToolVerificationRequired

    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="approved")],
            RuntimeError("temporary"),
            [assistant_message("never")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    worker = Worker(app)
    app.inbox.add(owner_message("one"))
    run = (await worker.run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    if conflict == "result":
        assert (await worker.run_once()).failure
        clock.advance(100)
    settle = app.inbox.settle

    def crash(*args, **kwargs):
        settle(*args, **kwargs)
        raise _PowerLoss

    def interrupted(*_):
        raise ToolVerificationRequired()

    with monkeypatch.context() as failure:
        failure.setattr(app.inbox, "settle", crash)
        if conflict == "result":
            failure.setattr(SdkSession, "_unrecorded", interrupted)
        else:

            async def fail_append(*_):
                raise RuntimeError("failed to save response")

            failure.setattr(SdkSession, "add_items", fail_append)
        with pytest.raises(_PowerLoss):
            await worker.run_once()
    assert app.approvals.load_run(run) is not None
    assert (
        app.db.scalar("SELECT COUNT(*) FROM audit WHERE layer='verification' AND run_id=?", (run,))
        == 1
    )
    before = len(model.calls)
    app.recover()
    assert (await worker.run_once()).outcome.status == "failed"
    assert app.approvals.load_run(run) is None and spy.ran() == ["synthetic"]
    assert len(model.calls) == before and app.inbox.counts()["done"] == 2
    [notice] = [m for m in app.outbox.recent() if m.kind == "notice" and "核实" in m.text]
    assert "没有可靠回执" in notice.text


@pytest.mark.parametrize("last", [False, True])
async def test_failed_verification_ack_neither_discards_nor_retries_a_sibling(
    make_app, clock, monkeypatch, last
):
    import sqlite3

    model = ScriptedModel(
        [
            [function_call("send_message", {"text": "local", "urgency": "normal"}, call_id="one")],
            [
                function_call(
                    "send_message", {"text": "local", "urgency": "urgent"}, call_id="conflict"
                )
            ],
            [assistant_message("other work")],
        ]
    )
    app = make_app(model, config=Config(policy={"allow": ["send_message"]}))
    app.inbox.max_attempts = 1 if last else 3
    first = app.inbox.add(owner_message("one", recipient="a")).id
    other = app.inbox.add(owner_message("two", recipient="b")).id
    worker = Worker(app)
    settle = app.inbox.settle

    def fail_ack(*args, **kwargs):
        settle(*args, **kwargs)
        raise sqlite3.OperationalError("simulated commit failure")

    with monkeypatch.context() as fault:
        fault.setattr(app.inbox, "settle", fail_ack)
        result = await worker.run_once()
    assert result.failure and app.inbox.get(first)["status"] == "pending"
    assert app.inbox.get(first)["attempts"] == 1
    assert app.inbox.get(other)["status"] == "pending" and app.inbox.get(other)["attempts"] == 0
    assert [m.text for m in app.outbox.recent()] == ["local"]
    clock.advance(120)
    assert (await worker.run_once()).outcome.final_text == "other work"
    assert await worker.run_once() is None
    assert len(model.calls) == 3 and app.inbox.counts()["done"] == 2
    assert sorted((m.text, m.recipient) for m in app.outbox.recent() if m.kind == "message") == [
        ("local", "a"),
        ("other work", "b"),
    ]
    [notice] = [m for m in app.outbox.recent() if m.kind == "notice"]
    assert notice.recipient == "a" and "没有可靠回执" in notice.text
    assert not app.runs.summary().get("running")
