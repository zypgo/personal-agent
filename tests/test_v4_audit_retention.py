"""Only settled work may age out of a recovery window."""

from __future__ import annotations

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from helpers import owner_message
from personal_agent.config import Config, PolicyConfig, RetentionConfig
from personal_agent.core.sessions import SessionChanged
from personal_agent.core.worker import Worker
from personal_agent.maintenance import DAY_S, Janitor
from personal_agent.security import audit
from test_v4_audit_recovery import call, context, persist, setup
from tooling import Spy, install


def janitor(app):
    return Janitor(app.db, RetentionConfig(records_days=1, runs_days=1, audit_days=1), app.clock)


def counts(app):
    return (
        app.db.scalar("SELECT count(*) FROM runs"),
        app.db.scalar("SELECT count(*) FROM usage_events"),
        app.db.scalar("SELECT count(*) FROM audit"),
        app.db.scalar("SELECT count(*) FROM kv WHERE key GLOB 'audit:tool:v1:*'"),
    )


def test_unsettled_run_keeps_its_verification_after_the_audit_retention_deadline(make_app, clock):
    app, _ = setup(make_app)
    app.inbox.max_age_s = 4 * DAY_S
    event = app.inbox.add(owner_message("keep the stop")).id
    lost = app.inbox.claim("old")
    rc = context(app, events=(event,))
    app.audit.latch_verification(rc, "binding_changed")
    app.runs.finish(rc.run_id, "failed")
    app.inbox.release(lost)
    clock.advance(2 * DAY_S)
    assert janitor(app).prune()["audit"] == 0
    assert counts(app) == (1, 0, 1, 1)
    replacement = app.inbox.claim("new")
    retry = context(app, events=(event,), prior=(rc.run_id,))
    [record] = app.audit.recovery_for(retry, retry.recovery_run_ids)
    assert (record.state, record.reason_code) == ("verify", "binding_changed")
    app.runs.finish(retry.run_id, "failed")
    app.inbox.complete(replacement)
    assert janitor(app).prune()["audit"] == 1
    assert counts(app) == (1, 0, 0, 0)


@pytest.mark.parametrize("pending", [False, True])
async def test_budget_pause_is_terminal_for_retention_only_when_its_work_settles(
    make_app, clock, pending
):
    app, _ = setup(make_app)
    app.inbox.max_age_s = 4 * DAY_S
    event = app.inbox.add(owner_message("work near the daily budget")).id
    claimed = app.inbox.claim("original")
    rc = context(app, events=(event,))
    app.runs.add_usage(rc.run_id, requests=1, cost_usd=0.05)
    persist(rc, await call(rc))
    app.runs.finish(rc.run_id, "paused_budget")
    app.inbox.release(claimed)
    if not pending:
        retry = app.inbox.claim("retry")
        second = context(app, events=(event,), prior=(rc.run_id,))
        app.runs.finish(second.run_id, "completed")
        app.inbox.complete(retry)
    clock.advance(2 * DAY_S)
    tidy = janitor(app)
    assert tidy.eligible()["runs"] == (0 if pending else 2)
    tidy.prune()
    assert counts(app) == ((1, 1, 1, 1) if pending else (0, 0, 0, 0))


@pytest.mark.parametrize("partial", [False, True])
async def test_retention_never_detaches_an_unsettled_attempt_but_releases_it_when_done(
    make_app, clock, partial
):
    app, spy = setup(make_app)
    app.inbox.max_age_s = 4 * DAY_S  # Keep these retries live beyond the one-day retention window.
    ids = tuple(app.inbox.add(owner_message(text)).id for text in ("first", "second"))
    batch = app.inbox.claim("first-worker")
    rc = context(app, events=ids)
    app.runs.add_usage(rc.run_id, requests=1, cost_usd=0.2)
    persist(rc, await call(rc))
    app.runs.finish(rc.run_id, "failed")
    if partial:
        app.inbox.settle(batch, (ids[0],))
        app.inbox.release(batch)
    tidy = janitor(app)
    assert not any(tidy.prune().values())
    clock.advance(2 * DAY_S)
    for check in (tidy.eligible, tidy.prune):
        result = check()
        assert result["runs"] == result["usage_events"] == result["audit"] == 0
    assert counts(app) == (1, 1, 1, 1)
    remaining = app.inbox.claim("next-worker")
    assert remaining.ids == ([ids[1]] if partial else list(ids))
    retry = context(app, events=tuple(remaining.ids), prior=(rc.run_id,))
    await call(retry, "replacement")
    assert spy.ran() == ["draft"] and not retry.tool_verify_reason
    app.runs.finish(retry.run_id, "completed")
    app.inbox.settle(remaining, remaining.ids)
    assert tidy.eligible()["audit"] == 1
    app.inbox.complete(remaining)
    clock.advance(2 * DAY_S)
    removed = tidy.prune()
    assert removed["audit"] == 2 and counts(app) == (0, 0, 0, 0)
    writes = app.db.scalar("SELECT total_changes()")
    assert not any(tidy.prune().values())
    assert app.db.scalar("SELECT total_changes()") == writes


@pytest.mark.parametrize("hold", ["running", "awaiting_approval", "snapshot", "dream"])
async def test_live_or_suspended_run_keeps_evidence_without_preventing_clear(make_app, clock, hold):
    app, _ = setup(make_app)
    rc = context(app, events=())
    app.runs.add_usage(rc.run_id, requests=1, cost_usd=0.05)
    persist(rc, await call(rc))
    if hold == "awaiting_approval":
        app.runs.set_status(rc.run_id, hold)
    if hold in ("snapshot", "dream"):
        app.runs.finish(rc.run_id, "failed")
        if hold == "snapshot":
            app.approvals.save_run(rc.run_id, "main", "{}", rc.to_meta())
        else:
            app.db.kv_set("dream:pending:" + rc.run_id, "{}", now=clock.now())
    clock.advance(2 * DAY_S)
    tidy = janitor(app)
    assert not tidy.prune()["audit"] and counts(app) == (1, 1, 1, 1)
    app.sessions.clear("main")
    assert app.sessions.is_blank("main")
    with pytest.raises(SessionChanged):
        app.audit.recovery_of(rc, rc.run_id, "c")
    app.approvals.drop_run(rc.run_id)
    app.db.execute("DELETE FROM kv WHERE key = ?", ("dream:pending:" + rc.run_id,))
    app.runs.finish(rc.run_id, "cancelled")
    clock.advance(2 * DAY_S)
    assert tidy.prune()["audit"] == 1
    assert counts(app) == (0, 0, 0, 0)


async def test_recovery_of_expired_work_checks_the_retained_receipt_before_closing(make_app, clock):
    app, spy = setup(make_app)
    event = app.inbox.add(owner_message("check before giving up")).id
    app.inbox.claim("lost")
    rc = context(app, events=(event,))
    app.sessions.append(
        "main", [{"role": "user", "content": "check"}], event_id=event, run_id=rc.run_id
    )
    await call(rc)
    app.runs.finish(rc.run_id, "failed")
    clock.advance(2 * DAY_S)
    assert janitor(app).prune()["audit"] == 0
    assert await Worker(app).run_once() is None
    [notice] = app.outbox.recent()
    assert "核实" in notice.text and app.inbox.get(event)["status"] == "done"
    assert spy.ran() == ["draft"]
    assert janitor(app).prune()["audit"] == 1


async def test_approval_preserves_the_prior_write_trust_and_cost_only_for_this_session(
    make_app, clock
):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "check"}, call_id="ask")],
            [function_call("notes", {"text": "draft"}, call_id="again")],
            [assistant_message("done")],
        ]
    )
    app = make_app(model, config=Config(policy=PolicyConfig(allow=["shell", "notes"])))
    spy = install(app, Spy())
    app.inbox.max_age_s = 4 * DAY_S
    event = app.inbox.add(owner_message("write and check")).id
    batch = app.inbox.claim("worker")
    original = context(app, events=(event,))
    app.sessions.append(
        "main",
        [{"role": "user", "content": "write and check"}],
        event_id=event,
        run_id=original.run_id,
    )
    persist(original, await call(original))
    original.taint("untrusted source")
    app.runs.add_usage(original.run_id, requests=1, cost_usd=0.20)
    app.runs.finish(original.run_id, "failed")
    app.inbox.fail(batch, "lost", retry_in=1)
    other = context(app, events=(event,), session="elsewhere")
    await call(other, text="other session")
    app.runs.finish(other.run_id, "failed")

    clock.advance(2 * DAY_S)
    tidy = janitor(app)
    assert tidy.prune()["audit"] == 1 and app.runs.get(other.run_id) is None
    worker = Worker(app)
    result = await worker.run_once()
    assert result.outcome.status == "awaiting_approval"
    saved = app.approvals.load_run(result.outcome.run_id)
    assert saved.meta["tainted"] and saved.meta["cost_cap_usd"] == pytest.approx(0.80)
    assert app.inbox.get(event)["status"] == "done"
    assert tidy.prune()["audit"] == 0
    assert app.runs.prior_usage("main", [original.run_id]) == (0.20, True)
    [pending] = app.approvals.pending()
    app.approvals.decide(pending.id, True, by="owner")
    finished = await worker.run_once()
    assert finished.outcome.status == "completed"
    assert spy.ran() == ["draft", "other session", "check"]
    assert app.audit.outcome_of(result.outcome.run_id, "again") == "reused"
    clock.advance(2 * DAY_S)
    tidy.prune()
    assert counts(app) == (0, 0, 0, 0) and not app.approvals.recent()


async def test_recovery_of_an_approval_keeps_receipts_of_the_original_attempt(make_app, clock):
    app, _ = setup(make_app)
    event = app.inbox.add(owner_message("old request")).id
    batch = app.inbox.claim("worker")
    original = context(app, events=(event,))
    app.runs.add_usage(original.run_id, requests=1, cost_usd=0.05)
    await call(original)
    app.runs.finish(original.run_id, "failed")
    suspended = context(app, events=(event,), prior=(original.run_id,))
    app.approvals.save_run(suspended.run_id, "main", "{}", suspended.to_meta())
    app.runs.set_status(suspended.run_id, "awaiting_approval")
    app.inbox.complete(batch)
    clock.advance(2 * DAY_S)
    tidy = janitor(app)
    tidy.prune()
    assert counts(app) == (2, 1, 1, 1)
    assert app.audit.recovery_of(suspended, original.run_id, "c").state == "verify"
    app.approvals.drop_run(suspended.run_id)
    app.runs.finish(suspended.run_id, "cancelled")
    clock.advance(2 * DAY_S)
    tidy.prune()
    assert counts(app) == (0, 0, 0, 0)


def only_audit(app):
    limits = RetentionConfig(records_days=0, runs_days=0, audit_days=1, memory_history_days=0)
    return Janitor(app.db, limits, app.clock)


async def test_audit_pruning_and_its_binding_roll_back_together(make_app, clock, monkeypatch):
    app, _ = setup(make_app)
    rc = context(app, events=())
    row_id = persist(rc, await call(rc))
    app.runs.finish(rc.run_id, "completed")
    clock.advance(2 * DAY_S)
    tidy = only_audit(app)
    detach = audit.remove_detached_bindings

    def interrupt(db, ids):
        detach(db, ids)
        raise OSError("simulated interrupted commit")

    with monkeypatch.context() as failure:
        failure.setattr(audit, "remove_detached_bindings", interrupt)
        with pytest.raises(OSError, match="interrupted commit"):
            tidy.prune()
    assert counts(app) == (1, 0, 1, 1)
    assert app.audit.recovery_of(rc, rc.run_id, "c").result_id == row_id
    assert tidy.prune() == {"audit": 1}
    assert counts(app) == (1, 0, 0, 0)


async def test_a_batch_rechecks_every_record_before_deleting_its_binding(
    make_app, clock, monkeypatch
):
    app, _ = setup(make_app)
    first, other = context(app, events=()), context(app, events=())
    for rc in (first, other):
        persist(rc, await call(rc))
        app.runs.finish(rc.run_id, "failed")
    clock.advance(2 * DAY_S)
    tidy = only_audit(app)
    assert tidy.eligible() == {"audit": 2}
    execute = app.db.execute

    def changed(sql, params=()):
        if sql.startswith("DELETE FROM audit "):
            app.approvals.save_run(first.run_id, "main", "{}", first.to_meta())
        return execute(sql, params)

    with monkeypatch.context() as change:
        change.setattr(app.db, "execute", changed)
        assert tidy.prune() == {"audit": 1}
    assert counts(app) == (2, 0, 1, 1)
    assert app.audit.recovery_of(first, first.run_id, "c").state == "recorded"
    assert app.audit.recovery_of(other, other.run_id, "c") is None
    app.approvals.drop_run(first.run_id)
    assert tidy.prune() == {"audit": 1}
    assert counts(app) == (2, 0, 0, 0)
