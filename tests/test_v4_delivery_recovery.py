"""Faults between run settlement, inbox acknowledgement and approval recovery."""

from __future__ import annotations

import asyncio
import sqlite3
from dataclasses import replace

import pytest
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from helpers import owner_message, timer, usage
from personal_agent.config import AgentConfig, BudgetConfig, Config
from personal_agent.core.worker import Worker
from personal_agent.harness.runner import Harness
from tooling import Spy, install


@pytest.mark.parametrize("budget", [False, True])
@pytest.mark.parametrize("restart", [False, True])
async def test_stop_commit_survives_death_before_inbox_ack(make_app, clock, budget, restart):
    step = ModelStep(
        output=[function_call("memory", {"command": "view", "path": "/memories"}, call_id="c")],
        usage=usage(1000, 100),
    )
    config = (
        Config(budget=BudgetConfig(per_run_usd=0.001))
        if budget
        else Config(agent=AgentConfig(max_turns=1))
    )
    model = ScriptedModel([step, [assistant_message("unexpected replay")]])
    app = make_app(model, config=config)
    event_id = app.inbox.add(owner_message("look")).id
    batch = app.inbox.claim("dead-worker")
    outcome = await Harness(app).run(batch)
    assert outcome.status == "failed"
    assert app.inbox.heartbeat(batch)
    if restart:
        app.recover()
    else:
        clock.advance(app.inbox.lease_s + 1)
    await Worker(app).run_once()
    assert len(model.calls) == 1
    assert app.inbox.get(event_id)["status"] == "done"
    [notice] = app.outbox.recent()
    assert ("费用上限" if budget else "我做了 1 步") in notice.text


async def test_no_abandonment_after_last_attempt_success(make_app, clock):
    app = make_app(ScriptedModel([[assistant_message("received")]]))
    app.inbox.max_attempts = 1
    event_id = app.inbox.add(owner_message("hello")).id
    await Harness(app).run(app.inbox.claim("last"))
    clock.advance(app.inbox.lease_s + 1)
    assert await Worker(app).run_once() is None
    assert app.inbox.get(event_id)["status"] == "done"
    assert [m.text for m in app.outbox.recent()] == ["received"]


@pytest.mark.parametrize("takeover", [False, True])
async def test_late_response_after_clear_or_takeover(make_app, monkeypatch, takeover):
    model = ScriptedModel([ModelStep(output=[assistant_message("stale")], usage=usage())])
    app = make_app(model)
    event_id = app.inbox.add(owner_message("old")).id
    respond = model.get_response

    async def change(*args, **kwargs):
        result = await respond(*args, **kwargs)
        if takeover:
            app.db.execute("UPDATE events SET lease_owner='other' WHERE id=?", (event_id,))
        else:
            app.sessions.clear("main")
            app.sessions.append("main", [{"role": "user", "content": "new"}])
        return result

    monkeypatch.setattr(model, "get_response", change)
    result = await Worker(app).run_once()
    assert not app.outbox.recent()
    assert all(item.get("role") != "assistant" for item in app.sessions.items("main"))
    assert app.runs.recent()[0].requests == 1
    event = app.inbox.get(event_id)
    if takeover:
        assert result.batch.lost and event["lease_owner"] == "other"
    else:
        assert event["status"] == "done"
        assert app.sessions.items("main") == [{"role": "user", "content": "new"}]


async def test_unknown_approved_write_stops_before_model_or_repetition(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="pending")],
            [assistant_message("unexpected")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.add(owner_message("try"))
    first = await Worker(app).run_once()
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    app.audit.set_outcome(first.outcome.run_id, "pending", "running")
    app.recover()
    await Worker(app).run_once()
    assert not spy.ran() and len(model.calls) == 1
    assert [m.kind for m in app.outbox.recent()].count("notice") == 1
    assert app.inbox.counts()["done"] == 2
    assert app.approvals.load_run(first.outcome.run_id) is None


async def test_receipt_is_unique_across_repeated_approval_resumes(make_app, clock):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="known")],
            RuntimeError("transient first"),
            RuntimeError("transient second"),
            [assistant_message("final")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.add(owner_message("try"))
    worker = Worker(app)
    first = await worker.run_once()
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    for _ in range(2):
        step = await worker.run_once()
        pairs = [
            item["type"] for item in app.sessions.items("main") if item.get("call_id") == "known"
        ]
        assert pairs == ["function_call", "function_call_output"]
        assert step.failure is not None
        assert app.approvals.load_run(first.outcome.run_id) is not None
        clock.advance(100)
    last = await worker.run_once()
    assert last.outcome.final_text == "final"
    assert spy.ran() == ["synthetic"]
    assert len([i for i in app.sessions.items("main") if i.get("call_id") == "known"]) == 2


def _interrupted_write(app):
    event = app.inbox.add(owner_message("do this once")).id
    claim = app.inbox.claim("original")
    run_id = app.runs.start(
        session_key="main",
        trigger="message",
        profile="full",
        model="synthetic",
        event_ids=[event],
    )
    app.sessions.append(
        "main", [{"role": "user", "content": "do this once"}], event_id=event, run_id=run_id
    )
    app.audit.record(
        run_id=run_id,
        session_key="main",
        call_id="uncertain",
        tool="notes",
        category="write",
        verdict="allow",
        layer="policy",
        reason="test",
        args={},
        outcome="running",
    )
    return event, claim, run_id


@pytest.mark.parametrize("restart", [True, False])
async def test_last_attempt_recovery_has_no_execution_right(make_app, clock, monkeypatch, restart):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model)
    app.inbox.max_attempts = 1
    event, claim, run = _interrupted_write(app)
    if restart:
        app.recover()
    else:
        clock.advance(app.inbox.lease_s + 1)
    recover = app.audit.recovery_for
    observed = []

    def inspect(scope, ids):
        scope.require_authorized()
        row = app.inbox.get(event)
        assert row["lease_owner"] != claim.owner and row["attempts"] == 1
        assert row["status"] == "leased"
        assert not app.inbox.has_unreported_dead()
        observed.append(tuple(ids))
        return recover(scope, ids)

    monkeypatch.setattr(app.audit, "recovery_for", inspect)
    assert await Worker(app).run_once() is None
    assert await Worker(app).run_once() is None
    assert observed == [(run,)]
    assert app.inbox.get(event)["status"] == "done"
    [notice] = app.outbox.recent()
    assert "核实" in notice.text and "放弃" not in notice.text
    assert not model.calls


async def test_ordinary_new_event_is_not_consumed_with_an_unknown_write(make_app):
    model = ScriptedModel([[assistant_message("new work")]])
    app = make_app(model)
    event, _, _ = _interrupted_write(app)
    app.recover()
    fresh = app.inbox.add(owner_message("do this once")).id
    result = await Worker(app).run_once()
    assert result.batch.ids == [event, fresh]
    assert result.outcome.final_text == "new work"
    assert len(model.calls) == 1
    assert app.inbox.counts()["done"] == 2
    assert len([m for m in app.outbox.recent() if "核实" in m.text]) == 1


async def test_approval_after_clear_cannot_run_in_new_conversation(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="ask")],
            [assistant_message("stale")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.add(owner_message("please act"))
    first = await Worker(app).run_once()
    [approval] = app.approvals.pending()
    app.sessions.clear("main")
    app.approvals.decide(approval.id, True, by="owner")
    await Worker(app).run_once()
    assert not spy.ran() and len(model.calls) == 1
    assert app.sessions.is_blank("main")
    assert app.approvals.load_run(first.outcome.run_id) is None
    assert len(app.outbox.recent()) == 1
    assert app.inbox.counts()["done"] == 2


async def test_clear_separates_messages_already_in_the_inbox(make_app):
    model = ScriptedModel([[assistant_message("ok")]])
    app = make_app(model)
    app.inbox.add(owner_message("old request"))
    app.sessions.clear("main")
    app.inbox.add(owner_message("new request"))
    await Worker(app).run_once()
    assert "old request" not in str(model.calls[0].input)
    assert "new request" in str(model.calls[0].input)
    assert not app.db.query("SELECT key FROM kv WHERE key GLOB 'inbox:g:*'")
    assert app.inbox.counts()["done"] == 2


@pytest.mark.parametrize("approval", [False, True])
async def test_a_later_failure_cannot_kill_a_settled_sibling(make_app, approval):
    output = (
        [function_call("shell", {"command": "synthetic"}, call_id="one")]
        if approval
        else [assistant_message("first reply")]
    )
    model = ScriptedModel([output, RuntimeError("second failure")])
    app = make_app(model)
    if approval:
        install(app, Spy())
    app.inbox.max_attempts = 1
    first = app.inbox.add(owner_message("first", recipient="a")).id
    second = app.inbox.add(owner_message("second", recipient="b")).id
    result = await Worker(app).run_once()
    assert result.failure is not None
    assert app.inbox.get(first)["status"] == "done"
    assert app.inbox.get(second)["status"] == "dead"
    assert [m.recipient for m in app.outbox.recent() if "放弃" in m.text] == ["b"]


async def test_pending_inbox_events_cannot_be_executed_as_a_synthetic_batch(make_app):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model)
    app.inbox.add(owner_message("hello"))
    first = app.inbox.claim("old")
    app.inbox.release(first)
    first.events = [replace(first.events[0], attempts=0)]
    with pytest.raises(asyncio.CancelledError):
        await Harness(app).run(first)
    assert not model.calls and app.inbox.counts()["pending"] == 1


async def test_recovery_with_clock_rollback_still_checks_old_receipts(make_app, clock):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model)
    event, _, run = _interrupted_write(app)
    app.db.execute("UPDATE runs SET started_at=started_at-60 WHERE id=?", (run,))
    app.recover()
    await Worker(app).run_once()
    assert not model.calls
    assert app.inbox.get(event)["status"] == "done"
    [notice] = app.outbox.recent()
    assert "核实" in notice.text


async def test_a_timer_retry_cannot_continue_in_a_cleared_conversation(make_app, clock):
    model = ScriptedModel([RuntimeError("transient"), [assistant_message("late")]])
    app = make_app(model)
    event = app.inbox.add(timer("one", "old task", session="main")).id
    first = await Worker(app).run_once()
    assert first.failure is not None
    app.sessions.clear("main")
    clock.advance(10)
    await Worker(app).run_once()
    assert len(model.calls) == 1 and app.sessions.is_blank("main")
    assert app.inbox.get(event)["status"] == "done"
    assert not app.outbox.recent()


async def test_recovery_after_billing_cannot_reset_the_work_allowance(make_app):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model, config=Config(budget=BudgetConfig(per_run_usd=0.25)))
    event = app.inbox.add(owner_message("one task")).id
    app.inbox.claim("lost")
    run = app.runs.start(
        session_key="main", trigger="message", profile="full", model="synthetic", event_ids=[event]
    )
    app.sessions.append(
        "main", [{"role": "user", "content": "one task"}], run_id=run, event_id=event
    )
    app.runs.add_usage(run, cost_usd=0.3, source="agent")
    app.recover()
    result = await Worker(app).run_once()
    assert result.outcome.status == "failed" and not model.calls
    [notice] = app.outbox.recent()
    assert "费用上限" in notice.text
    assert app.inbox.get(event)["status"] == "done"


async def test_plugin_prepare_and_notes_are_scoped_to_the_scheduled_profile(make_app, monkeypatch):
    model = ScriptedModel([[assistant_message("ok")]])
    app = make_app(model)
    seen = []

    async def prepare(profile=None):
        seen.append(("prepare", profile))

    def notes(profile=None):
        seen.append(("notes", profile))
        return []

    monkeypatch.setattr(app.mcp, "prepare", prepare)
    monkeypatch.setattr(app.mcp, "notes", notes)
    app.inbox.add(timer("one", "brief"))
    await Worker(app).run_once()
    assert seen == [("prepare", "scheduled"), ("notes", "scheduled")]


class _PowerLoss(BaseException):
    pass


@pytest.mark.parametrize("restart", [False, True])
async def test_verification_commits_before_the_final_notice(make_app, monkeypatch, clock, restart):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model)
    app.inbox.max_attempts = 1
    event, claim, _ = _interrupted_write(app)
    clock.advance(app.inbox.lease_s + 1)
    enqueue = app.outbox.enqueue

    def lose_power(*args, **kwargs):
        enqueue(*args, **kwargs)
        raise _PowerLoss

    with monkeypatch.context() as damage:
        damage.setattr(app.outbox, "enqueue", lose_power)
        with pytest.raises(_PowerLoss):
            await Worker(app).run_once()
    review = app.inbox.get(event)
    assert review["lease_owner"] != claim.owner and review["lease_owner"].startswith("review-")
    assert review["attempts"] == 1 and review["done_at"] is None
    assert not app.outbox.recent() and not app.inbox.has_unreported_dead()
    other = make_app(model)
    other.inbox.max_attempts = 1
    assert other.db is not app.db
    assert other.db.scalar("SELECT count(*) FROM audit WHERE layer='verification'") == 1
    assert await Worker(other).run_once() is None
    assert other.inbox.get(event)["lease_owner"] == review["lease_owner"]
    assert not other.outbox.recent() and not model.calls
    if restart:
        other.recover()
    else:
        clock.advance(other.inbox.lease_s + 1)
    assert await Worker(other).run_once() is None
    assert await Worker(app).run_once() is None
    assert app.db.scalar("SELECT count(*) FROM audit WHERE layer='verification'") == 1
    [notice] = app.outbox.recent()
    assert "核实" in notice.text
    assert app.inbox.get(event)["status"] == "done"
    assert app.inbox.get(event)["attempts"] == 1 and not model.calls


@pytest.mark.parametrize("on_failure", ["retry", "drop"])
async def test_a_failed_actor_cannot_consume_an_unstarted_sibling(make_app, on_failure):
    model = ScriptedModel([RuntimeError("first failure"), [assistant_message("second reply")]])
    app = make_app(model)
    app.inbox.max_attempts = 1
    first = app.inbox.add(owner_message("first", recipient="a")).id
    second = app.inbox.add(owner_message("second", recipient="b")).id
    worker = Worker(app)
    assert (await worker.run_once(on_failure=on_failure)).failure
    assert app.inbox.get(first)["status"] == "dead"
    assert app.inbox.get(second)["status"] == "pending"
    assert app.inbox.get(second)["attempts"] == 0
    assert not [m for m in app.outbox.recent() if m.recipient == "b"]
    assert (await worker.run_once()).outcome.final_text == "second reply"
    assert app.inbox.get(second)["status"] == "done"


async def test_same_worker_reclaim_still_fences_the_old_context(make_app):
    model = ScriptedModel([[assistant_message("new")]])
    app = make_app(model)
    app.inbox.add(owner_message("work"))
    original = app.inbox.claim("worker")
    app.inbox.release(original)
    replacement = app.inbox.claim("worker")
    assert replacement.events[0].attempts == original.events[0].attempts == 1
    assert not app.inbox.owns(original)
    app.inbox.complete(original)
    assert app.inbox.owns(replacement)
    with pytest.raises(asyncio.CancelledError):
        await Harness(app).run(original)
    assert not model.calls


@pytest.mark.parametrize("scenario", ["current", "reset", "missing", "old_generation"])
async def test_legacy_approval_requires_the_original_conversation(make_app, scenario):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="ask")],
            [assistant_message("done")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    if scenario != "old_generation":
        app.sessions.clear("main")
    app.inbox.add(owner_message("act"))
    first = await Worker(app).run_once()
    run_id = first.outcome.run_id
    [approval] = app.approvals.pending()
    app.db.execute(
        """UPDATE run_states
        SET meta=json_remove(meta,'$.session_generation','$.event_ids') WHERE run_id=?""",
        (run_id,),
    )
    if scenario == "missing":
        app.db.execute("DELETE FROM session_events WHERE event_id=?", (first.batch.ids[0],))
    if scenario == "reset":
        app.sessions.clear("main")
    app.approvals.decide(approval.id, True, by="owner")
    app.db.execute("""UPDATE events SET payload=json_remove(payload,'$.generation')
        WHERE kind='approval_response'""")
    await Worker(app).run_once()
    assert app.approvals.load_run(run_id) is None
    assert app.inbox.counts()["done"] == 2
    if scenario in {"current", "old_generation"}:
        assert spy.ran() == ["synthetic"] and len(model.calls) == 2
    else:
        assert not spy.ran() and len(model.calls) == 1
        assert len(app.outbox.recent()) == 1


async def test_recorded_effect_at_failure_limit_never_invites_blind_repetition(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="known")],
            RuntimeError("no final answer"),
        ]
    )
    app = make_app(model, config=Config(policy={"allow": ["shell"]}))
    app.inbox.max_attempts = 1
    spy = install(app, Spy())
    app.inbox.add(owner_message("act"))
    await Worker(app).run_once()
    assert spy.ran() == ["synthetic"]
    [notice] = app.outbox.recent()
    assert "核实" in notice.text and "再发一次" not in notice.text


async def test_stale_delivery_of_a_failure_notice_keeps_actor_versions(make_app):
    app = make_app(ScriptedModel([RuntimeError("temporary")]))
    who = {"principal_id": app.space_owner_id, **app.actor_snapshot(app.space_owner_id)}
    app.inbox.add(owner_message("act", **who))
    await Worker(app).run_once()
    [notice] = app.outbox.recent()
    assert all(notice.payload.get(k) == v for k, v in who.items())


def test_attempts_lookup_uses_inbox_anchors_instead_of_reading_every_old_run(make_app):
    app = make_app()
    app.db.execute("""
        WITH RECURSIVE seq(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM seq WHERE i<4000)
        INSERT INTO runs(id,session_key,trigger,profile,status,event_ids,started_at)
        SELECT 'old-'||i,'main','message','full','completed',json_array(i+100),'1' FROM seq
    """)
    event = app.inbox.add(owner_message("new")).id
    instructions = 0

    def count():
        nonlocal instructions
        instructions += 50
        return 0

    def measure():
        nonlocal instructions
        instructions = 0
        app.db._conn.set_progress_handler(count, 50)
        try:
            return app.runs.attempts_for("main", [event], since=app.clock.now()), instructions
        finally:
            app.db._conn.set_progress_handler(None, 0)

    fresh, cold = measure()
    assert fresh == (set(), {})
    run = app.runs.start(
        session_key="main", trigger="message", profile="full", model="test", event_ids=[event]
    )
    app.sessions.append("main", [{"role": "user", "content": "new"}], event_id=event, run_id=run)
    app.db.execute("UPDATE runs SET started_at=1 WHERE id=?", (run,))
    prior, retried = measure()
    print(f"4000 old runs: SQLite steps (rounded down to 50) fresh={cold} retry={retried}")
    assert prior == (set(), {event: (run,)})
    assert max(cold, retried) < 2000


async def test_lost_worker_can_only_verify_an_exhausted_approval_response(make_app, clock):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="initial")],
            [assistant_message("never")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.max_attempts = 1
    original = app.inbox.add(owner_message("act")).id
    run = (await Worker(app).run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    [response] = app.inbox.claim("lost").ids
    app.audit.set_outcome(run, "initial", "running")
    clock.advance(app.inbox.lease_s + 1)
    assert await Worker(app).run_once() is None
    assert [app.inbox.get(i)["status"] for i in (original, response)] == ["done", "done"]
    assert app.inbox.get(response)["attempts"] == 1
    assert app.approvals.load_run(run) is None and not spy.ran()
    assert len(model.calls) == 1
    [notice] = [m for m in app.outbox.recent() if m.kind == "notice"]
    assert "核实" in notice.text and "放弃" not in notice.text


@pytest.mark.parametrize("stale", ["clear", "revoke"])
async def test_deferred_dead_notice_cannot_cross_an_authority_change(make_app, stale):
    app = make_app()
    app.sessions.clear("main")
    who = {"principal_id": app.space_owner_id, **app.actor_snapshot(app.space_owner_id)}
    app.inbox.max_attempts = 1
    app.inbox.add(owner_message("old", **who))
    app.inbox.fail(app.inbox.claim("worker"), "failed")
    assert app.inbox.has_unreported_dead()
    if stale == "clear":
        app.sessions.clear("main")
    else:
        app.db.execute(
            "UPDATE principals SET authz_version=authz_version+1 WHERE id=?", (app.space_owner_id,)
        )
    assert await Worker(app).run_once() is None
    assert not app.outbox.recent()
    assert not app.inbox.has_unreported_dead()
    assert not app.db.query("SELECT key FROM kv WHERE key GLOB 'inbox:g:*'")


async def test_reentering_a_settled_claim_before_ack_is_silent(make_app):
    model = ScriptedModel(
        [
            [function_call("memory", {"command": "view", "path": "/memories"}, call_id="read")],
            [assistant_message("never")],
        ]
    )
    app = make_app(model, config=Config(agent=AgentConfig(max_turns=1)))
    app.inbox.add(owner_message("one"))
    batch = app.inbox.claim("worker")
    assert (await Harness(app).run(batch)).status == "failed"
    assert app.inbox.heartbeat(batch)
    assert (await Harness(app).run(batch)).status == "silent"
    assert len(model.calls) == 1 and len(app.outbox.recent()) == 1


async def test_a_clear_during_recovery_cannot_convert_a_stop_to_a_retry(make_app, monkeypatch):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model)
    event, _, _ = _interrupted_write(app)
    app.recover()
    stop = Harness._stop_unverified

    def reset_before_commit(self, ctx):
        app.sessions.clear("main")
        return stop(self, ctx)

    monkeypatch.setattr(Harness, "_stop_unverified", reset_before_commit)
    result = await Worker(app).run_once()
    assert app.inbox.get(event)["status"] == "done"
    assert result.outcome.status == "cancelled"
    assert not model.calls and not app.outbox.recent() and app.sessions.is_blank("main")


async def test_approval_meta_cannot_change_original_event_ids(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="initial")],
            [assistant_message("never")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.add(owner_message("act"))
    run_id = (await Worker(app).run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    app.db.execute(
        "UPDATE run_states SET meta=json_set(meta,'$.event_ids',json_array(100)) WHERE run_id=?",
        (run_id,),
    )
    result = await Worker(app).run_once()
    assert result.outcome.status == "cancelled"
    assert app.approvals.load_run(run_id) is None
    assert not spy.ran() and len(model.calls) == 1


async def test_a_timer_binds_before_plugin_or_model_initialization(make_app, clock, monkeypatch):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(model)
    event = app.inbox.add(timer("one", "old", session="main")).id

    def unavailable(name):
        raise RuntimeError("not initialized")

    with monkeypatch.context() as failure:
        failure.setattr(app, "model_factory", unavailable)
        assert (await Worker(app).run_once()).failure
    assert app.sessions.is_blank("main")
    app.sessions.clear("main")
    clock.advance(10)
    await Worker(app).run_once()
    assert not model.calls and app.inbox.get(event)["status"] == "done"
    assert not app.db.query("SELECT key FROM kv WHERE key GLOB 'inbox:g:*'")


async def test_approval_response_only_acts_under_its_own_claim_and_generation(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="initial")],
            [assistant_message("confirmed")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.add(owner_message("act"))
    run_id = (await Worker(app).run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    lease = app.inbox.claim("one")
    [event] = lease.events
    saved = app.approvals.load_run(run_id)
    assert not saved.accepts(replace(event, external_id="resume:other:1"))
    assert not saved.accepts(replace(event, external_id=f"resume:{run_id}:2"))
    assert not saved.accepts(replace(event, payload={"run_id": run_id, "generation": True}))
    outcome = await Harness(app)._resume(event)
    assert outcome.status == "silent" and not spy.ran()
    assert (await Harness(app).run(lease)).status == "completed"
    assert spy.ran() == ["synthetic"]


async def test_two_db_connections_cannot_review_the_same_expired_write(
    make_app, clock, monkeypatch
):
    model = ScriptedModel([[assistant_message("never")]])
    app, other = make_app(model), make_app(model)
    app.inbox.max_attempts = other.inbox.max_attempts = 1
    event, _, run = _interrupted_write(app)
    clock.advance(app.inbox.lease_s + 1)
    other.db.execute("PRAGMA busy_timeout = 0")
    recovery_for = app.audit.recovery_for
    seen = []

    def simultaneous_claim(ctx, ids):
        ctx.require_authorized()
        seen.append(tuple(ids))
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            other.inbox.claim("other")
        assert not other.outbox.recent() and not other.inbox.has_unreported_dead()
        return recovery_for(ctx, ids)

    monkeypatch.setattr(app.audit, "recovery_for", simultaneous_claim)
    assert await Worker(app).run_once() is None
    assert await Worker(other).run_once() is None
    assert seen == [(run,)] and not model.calls
    [notice] = other.outbox.recent()
    assert "核实" in notice.text and "放弃" not in notice.text
    assert other.inbox.get(event)["status"] == "done"
    assert not other.inbox.has_unreported_dead()


async def test_expired_resume_notice_does_not_cross_a_reset(make_app):
    model = ScriptedModel([[function_call("shell", {"command": "synthetic"}, call_id="initial")]])
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.max_attempts = 1
    app.inbox.add(owner_message("act"))
    run = (await Worker(app).run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    app.inbox.fail(app.inbox.claim("worker"), "interrupted")
    assert app.inbox.has_unreported_dead()
    app.sessions.clear("main")
    assert await Worker(app).run_once() is None
    assert app.approvals.load_run(run) is None
    assert app.sessions.is_blank("main") and not spy.ran()
    assert not any(m.kind == "notice" for m in app.outbox.recent())


async def test_unbound_legacy_approval_cannot_authorize_a_different_operation(make_app):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "synthetic"}, call_id="initial")],
            [assistant_message("never")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    app.inbox.add(owner_message("act"))
    run_id = (await Worker(app).run_once()).outcome.run_id
    [approval] = app.approvals.pending()
    app.db.execute("DELETE FROM kv WHERE key GLOB 'audit:tool:v1:*'")
    app.db.execute(
        """UPDATE run_states
        SET meta=json_remove(meta,'$.session_generation','$.event_ids') WHERE run_id=?""",
        (run_id,),
    )
    app.approvals.decide(approval.id, True, by="owner")
    result = await Worker(app).run_once()
    assert not spy.ran() and len(model.calls) == 1
    assert app.approvals.load_run(run_id) is None
    assert result.outcome.status == "failed" and app.inbox.counts()["done"] == 2
    [notice] = [m for m in app.outbox.recent() if m.kind == "notice"]
    assert "核实" in notice.text


async def test_a_later_expired_lease_cannot_rollback_an_earlier_verification(
    make_app, monkeypatch, clock
):
    app = make_app(ScriptedModel([]))
    app.inbox.max_attempts = 1
    first, _, run = _interrupted_write(app)
    second = app.inbox.add(owner_message("already answered", session="other")).id
    app.inbox.claim("other", session_key="other")
    other = app.runs.start(
        session_key="other",
        trigger="message",
        profile="full",
        model="synthetic",
        event_ids=[second],
    )
    app.runs.finish(other, "completed")
    clock.advance(app.inbox.lease_s + 1)
    complete = app.inbox.complete

    def crash(batch):
        if batch.ids == [second]:
            raise _PowerLoss
        complete(batch)

    with monkeypatch.context() as failure:
        failure.setattr(app.inbox, "complete", crash)
        with pytest.raises(_PowerLoss):
            await Worker(app).run_once()
    assert (
        app.db.scalar("SELECT COUNT(*) FROM audit WHERE run_id=? AND layer='verification'", (run,))
        == 1
    )
    app.recover()
    assert await Worker(app).run_once() is None
    assert all(app.inbox.get(i)["status"] == "done" for i in (first, second))
    [notice] = app.outbox.recent()
    assert "核实" in notice.text and not app.inbox.has_unreported_dead()


def test_claim_does_not_load_every_backlogged_payload(make_app, monkeypatch, clock):
    app = make_app()
    app.inbox.max_age_s = 10
    for index in range(80):
        app.inbox.add(owner_message(f"expired {index}"))
    clock.advance(11)
    fresh = [app.inbox.add(owner_message(f"pending {index}")).id for index in range(100)]
    reads = []
    query = app.db.query

    def measure(sql, *args, **kwargs):
        rows = query(sql, *args, **kwargs)
        if rows and "events" in sql and "payload" in dict(rows[0]):
            reads.append(len(rows))
        return rows

    monkeypatch.setattr(app.db, "query", measure)
    claim = app.inbox.claim("w", max_batch=3)
    assert claim.ids == fresh[:3] and app.inbox.counts()["dead"] == 80
    print(f"80 expired + 100 queued: largest event page = {max(reads)}")
    assert max(reads) <= 32


async def test_review_reacquires_a_lease_that_expires_between_commits(make_app, clock, monkeypatch):
    model = ScriptedModel([])
    app = make_app(model)
    app.inbox.max_attempts = 1
    event, _, run = _interrupted_write(app)
    clock.advance(app.inbox.lease_s + 1)
    owners = []
    latch = app.audit.latch_verification
    settle = app.inbox.settle

    def jump(ctx, reason):
        result = latch(ctx, reason)
        owners.append(ctx.lease.owner)
        if len(owners) == 1:
            app.db.after_commit(lambda: clock.advance(app.inbox.lease_s + 1))
        return result

    def authorized(batch, ids):
        assert batch.lease_expires_at > clock.now() and batch.owner != owners[0]
        settle(batch, ids)

    monkeypatch.setattr(app.audit, "latch_verification", jump)
    monkeypatch.setattr(app.inbox, "settle", authorized)
    assert await Worker(app).run_once() is None
    assert len(set(owners)) == 2 and app.inbox.get(event)["attempts"] == 1
    assert app.inbox.get(event)["status"] == "done" and not model.calls
    assert (
        app.db.scalar("SELECT COUNT(*) FROM audit WHERE run_id=? AND layer='verification'", (run,))
        == 1
    )
    [notice] = app.outbox.recent()
    assert "核实" in notice.text
