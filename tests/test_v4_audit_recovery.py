"""Crash cut points at the tool body and the independent session commit."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext

from helpers import owner_message
from mcp_fakes import FakeServer, factory_for
from mcp_fakes import tool as fake_tool
from personal_agent.collaboration.models import AccessDenied
from personal_agent.config import Config, PolicyConfig, RuntimeConfig
from personal_agent.core.approvals import PendingCall
from personal_agent.core.sessions import INTERRUPTED_RESULT, SessionChanged
from personal_agent.harness.runctx import Origin, RunContext
from personal_agent.plugins.mcp_conn import ServerFacts
from personal_agent.plugins.mcp_tasks import (
    TASKS_EXTENSION,
    CreateTaskResult,
    ProductResult,
    TaskReceipt,
)
from personal_agent.security.policy import Policy
from personal_agent.tools.base import ToolResult
from personal_agent.tools.guard import ToolGuard
from test_v3_collaboration_http import group as group
from test_v3_guard_revocation import call as member_call
from tooling import Spy, drain, install, outputs


def setup(make_app, *, ask=False):
    app = make_app(config=Config(policy=PolicyConfig(allow=[] if ask else ["notes", "shell"])))
    spy = install(app, Spy())
    return app, spy


def context(app, events=(10,), prior=(), session="main"):
    run = app.runs.start(
        session_key=session,
        trigger="message",
        profile="full",
        model="offline",
        event_ids=list(events),
    )
    rc = RunContext(app, run, session, "full", Origin("cli"))
    rc.event_ids, rc.recovery_run_ids = events, prior
    return rc


def call(rc, call_id="c", text="draft", *, tool="notes", arguments=None):
    raw = json.dumps(arguments if arguments is not None else {"text": text})
    definition = rc.app.tools.get(tool)
    tc = ToolContext(rc, tool_name=tool, tool_call_id=call_id, tool_arguments=raw)
    return ToolGuard(rc.app).wrap(definition).on_invoke_tool(tc, raw)


def persist(rc, output="saved", *, call_id="c", text="draft"):
    return rc.app.sessions.append(
        rc.session_key,
        [
            {
                "type": "function_call",
                "name": "notes",
                "call_id": call_id,
                "arguments": json.dumps({"text": text}),
            },
            {"type": "function_call_output", "call_id": call_id, "output": output},
        ],
        run_id=rc.run_id,
    )[-1]


async def test_duplicate_call_without_approval_never_enters_the_body_twice(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    await asyncio.gather(call(rc), call(rc))
    assert spy.ran() == ["draft"]
    assert app.audit.outcome_of(rc.run_id, "c") == "ok"


async def test_approved_id_cannot_authorize_different_content(make_app):
    app, spy = setup(make_app, ask=True)
    rc = context(app)
    tool = app.tools.get("shell")
    await ToolGuard(app).decide(tool, {"command": "reviewed"}, rc, "c")
    [pending] = app.approvals.create(rc.run_id, "main", [PendingCall("c", "shell", "reviewed")])
    app.approvals.decide(pending.id, True, by="owner")
    await call(rc, tool="shell", arguments={"command": "replacement"})
    assert not spy.calls
    assert rc.tool_verify_reason


async def test_new_run_after_missing_output_cannot_resubmit_or_swallow_a_new_request(make_app):
    app, spy = setup(make_app)
    original = context(app)
    assert await call(original) == "saved"
    # The tool returned but the process died before the session wrote its result.
    retry = context(app, prior=(original.run_id,))
    await call(retry, "regenerated")
    assert spy.ran() == ["draft"]
    assert retry.tool_verify_reason
    await call(retry, "other", "unrelated write")
    assert spy.ran() == ["draft"]
    fresh = context(app, events=(11,))
    assert await call(fresh) == "saved"
    assert spy.ran() == ["draft", "draft"]


async def test_result_requires_a_unique_matching_durable_pair_and_never_replays(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    result = await call(rc)
    original_id = persist(rc, result)
    retry = context(app, prior=(rc.run_id,))
    reference = await call(retry, "other")
    assert await call(retry, "other") == reference and not retry.tool_verify_reason
    assert spy.ran() == ["draft"]
    [found] = app.audit.recovery_for(retry, (rc.run_id, rc.run_id))
    assert (found.state, found.result_id) == ("recorded", original_id)
    assert await call(rc) == result
    assert len(app.sessions.items("main")) == 2
    persist(rc, result)
    assert app.audit.recovery_of(retry, rc.run_id, "c").state == "verify"


async def test_terminal_outcome_is_immutable_under_late_cancellation_and_rejection(make_app):
    app, _ = setup(make_app)
    rc = context(app)
    await call(rc)
    for outcome in ("rejected", "expired", "superseded", "interrupted", "running"):
        app.audit.set_outcome(rc.run_id, "c", outcome, 10000)
    [row] = app.audit.recent()
    assert row.outcome == "ok" and row.duration_ms != 10000


async def test_cancellation_propagates_and_the_interrupted_write_needs_verification(make_app):
    app, spy = setup(make_app)
    started = asyncio.Event()

    async def until_cancelled(tc, raw):
        spy.calls.append(("notes", "started"))
        started.set()
        await asyncio.Event().wait()

    tool = app.tools.get("notes")
    app.tools.unregister("notes")
    app.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=until_cancelled)))
    rc = context(app)
    task = asyncio.create_task(call(rc))
    await asyncio.wait_for(started.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert app.audit.outcome_of(rc.run_id, "c") == "interrupted"
    retry = context(app, prior=(rc.run_id,))
    assert await call(retry, "next") == INTERRUPTED_RESULT
    assert retry.tool_verify_reason and spy.ran() == ["started"]


@pytest.mark.parametrize("output", [INTERRUPTED_RESULT, "different body", ""])
async def test_repair_placeholder_or_mismatched_output_is_not_a_receipt(make_app, output):
    app, _ = setup(make_app)
    rc = context(app)
    await call(rc)
    persist(rc, output)
    found = app.audit.recovery_of(rc, rc.run_id, "c")
    assert found.state == "verify" and found.result_id is None


async def test_actual_restart_does_not_confuse_missing_output_with_not_started(make_app):
    app, spy = setup(make_app)
    rc = context(app, events=(7, 8))
    await call(rc)
    app.close()
    restarted, second_spy = setup(make_app)
    restarted.recover()
    retry = context(restarted, events=(8,), prior=(rc.run_id,))
    [found] = restarted.audit.recovery_for(retry, retry.recovery_run_ids)
    assert found.state == "verify"
    await call(retry, "replacement")
    assert spy.ran() == ["draft"] and not second_spy.calls


async def test_transient_read_does_not_stop_a_retry(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    await call(rc, tool="fetch", arguments={"url": "sample"})
    retry = context(app, prior=(rc.run_id,))
    [read] = app.audit.recovery_for(retry, (rc.run_id,))
    assert read.state != "verify" and read.tainted
    await call(retry, "second", tool="fetch", arguments={"url": "sample"})
    assert spy.ran("fetch") == ["sample", "sample"]


@pytest.mark.parametrize("body", ["Accepted", ""])
async def test_explicit_transport_outcomes_are_independent_of_text_and_taint(make_app, body):
    app, spy = setup(make_app)
    tool = app.tools.get("notes")

    async def send(tc, raw):
        spy.calls.append(("notes", "once"))
        return ToolResult(body, untrusted=True, effect_state="unknown")

    app.tools.unregister("notes")
    app.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=send)))
    rc = context(app)
    await call(rc)
    assert rc.tool_verify_reason and rc.tainted
    assert app.audit.recovery_of(rc, rc.run_id, "c").state == "verify"
    await call(rc, "different", "something else")
    assert spy.ran() == ["once"]


async def test_unresolved_success_blocks_even_a_different_followup_before_claim(make_app):
    app, spy = setup(make_app)
    first = context(app)
    assert await call(first) == "saved"
    retry = context(app, prior=(first.run_id,))
    assert await call(retry, "changed", "follow up") == INTERRUPTED_RESULT
    assert retry.tool_verify_reason and spy.ran() == ["draft"]


async def test_late_policy_change_cannot_use_a_cached_allow(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    await ToolGuard(app).decide(app.tools.get("notes"), {"text": "draft"}, rc, "c")
    app.policy = Policy(PolicyConfig(deny=["notes"]))
    assert (await call(rc)).startswith("Denied:")
    assert not spy.calls
    assert app.audit.recovery_of(rc, rc.run_id, "c").state == "not_started"


async def test_clear_during_execution_can_only_update_the_original_receipt(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    tool = app.tools.get("notes")

    async def clear(tc, raw):
        spy.calls.append(("notes", "once"))
        app.sessions.clear(rc.session_key)
        return "old result"

    app.tools.unregister("notes")
    app.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=clear)))
    with pytest.raises(SessionChanged):
        await call(rc)
    assert app.audit.outcome_of(rc.run_id, "c") == "ok"
    assert not app.sessions.items(rc.session_key)
    with pytest.raises(SessionChanged):
        app.audit.recovery_of(rc, rc.run_id, "c")
    assert spy.ran() == ["once"]


async def test_crash_after_effect_before_audit_commit_blocks_replay_after_restart(
    make_app, monkeypatch
):
    class Crash(BaseException):
        pass

    def crash(*args, **kwargs):
        raise Crash

    app, spy = setup(make_app)
    rc = context(app)
    monkeypatch.setattr(app.audit, "finish_call", crash)
    with pytest.raises(Crash):
        await call(rc)
    assert app.audit.outcome_of(rc.run_id, "c") == "running"
    app.close()
    restarted, second_spy = setup(make_app)
    restarted.recover()
    restarted.recover()
    assert restarted.audit.outcome_of(rc.run_id, "c") == "interrupted"
    retry = context(restarted, prior=(rc.run_id,))
    assert await call(retry, "next") == INTERRUPTED_RESULT
    assert spy.ran() == ["draft"] and not second_spy.calls


async def test_pure_read_timeout_can_still_be_reported_by_the_model(make_app):
    model = ScriptedModel(
        [
            [function_call("fetch", {"url": "fake"}, call_id="f")],
            [assistant_message("This lookup timed out.")],
        ]
    )
    app = make_app(model, config=Config(runtime=RuntimeConfig(tool_timeout_s=0.05)))
    spy = install(app, Spy())
    tool = app.tools.get("fetch")

    async def delayed(tc, raw):
        spy.calls.append(("fetch", "fake"))
        await asyncio.Event().wait()

    app.tools.unregister("fetch")
    app.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=delayed)))
    app.inbox.add(owner_message("look up"))
    [result] = await drain(app)
    assert result.outcome.status == "completed" and len(model.calls) == 2
    assert spy.ran("fetch") == ["fake"]
    assert "did not finish within" in outputs(app)["f"]
    assert app.audit.recent()[0].outcome == "timeout"


async def test_other_connection_cannot_finish_or_reenter_a_live_claim(make_app):
    first, spy = setup(make_app)
    other, other_spy = setup(make_app)
    rc = context(first)
    peer = RunContext(other, rc.run_id, "main", "full", Origin("cli"), event_ids=rc.event_ids)
    started, release = asyncio.Event(), asyncio.Event()
    tool = first.tools.get("notes")

    async def delayed(tc, raw):
        spy.calls.append(("notes", "entered"))
        started.set()
        await release.wait()
        return "saved"

    first.tools.unregister("notes")
    first.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=delayed)))
    original = asyncio.create_task(call(rc))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert other.audit.outcome_of(rc.run_id, "c") == "running"
        for attempted in ("expired", "timeout", "error", "ok", "denied"):
            assert not other.audit.set_outcome(rc.run_id, "c", attempted)
        assert not other.audit.finish_call(rc.run_id, "c", "ok", 1, claim="different-owner")
        assert not other.audit.mark_interrupted()
        assert await call(peer) == INTERRUPTED_RESULT and peer.tool_verify_reason
    finally:
        release.set()
        await original
    assert other.audit.outcome_of(rc.run_id, "c") == "ok"
    assert spy.ran() == ["entered"] and not other_spy.calls


async def test_a_second_connection_can_stop_an_unstarted_committed_claim(make_app, monkeypatch):
    app, spy = setup(make_app)
    other, _ = setup(make_app)
    rc = context(app)
    peer = RunContext(other, rc.run_id, "main", "full", Origin("cli"), event_ids=rc.event_ids)
    check = app.audit.before_call

    def stop_after_claim(*args, **kwargs):
        result = check(*args, **kwargs)
        if kwargs.get("claim") and result is None:
            app.db.after_commit(lambda: peer.latch_verification("binding_changed"))
        return result

    monkeypatch.setattr(app.audit, "before_call", stop_after_claim)
    result = await call(rc)
    assert peer.tool_verify_reason == "binding_changed"
    assert not spy.calls
    assert rc.tool_verify_reason == peer.tool_verify_reason and result == INTERRUPTED_RESULT


async def test_rolled_back_claim_leaves_an_unstarted_decision(make_app, monkeypatch):
    class Crash(BaseException):
        pass

    app, spy = setup(make_app)
    rc = context(app)
    set_outcome = app.audit.set_outcome

    def fail_commit(*args):
        assert set_outcome(*args)
        raise Crash

    monkeypatch.setattr(app.audit, "set_outcome", fail_commit)
    with pytest.raises(Crash):
        await call(rc)
    assert not spy.calls
    app.close()
    restarted, second_spy = setup(make_app)
    restarted.recover()
    retry = context(restarted, prior=(rc.run_id,))
    [found] = restarted.audit.recovery_for(retry, retry.recovery_run_ids)
    assert found.state == "not_started"
    assert await call(retry, "fresh") == "saved"
    assert second_spy.ran() == ["draft"]


async def test_replaced_definition_cannot_use_old_approval_even_with_identical_schema(make_app):
    app, spy = setup(make_app, ask=True)
    rc = context(app)
    tool = app.tools.get("shell")
    app.tools.unregister("shell")
    approved = replace(tool, source="mcp:synthetic", definition_id="original")
    app.tools.register(approved)
    await ToolGuard(app).decide(approved, {"command": "reviewed"}, rc, "c")
    [pending] = app.approvals.create(rc.run_id, "main", [PendingCall("c", "shell", "reviewed")])
    app.approvals.decide(pending.id, True, by="owner")
    app.tools.unregister("shell")
    app.tools.register(replace(approved, definition_id="replacement"))
    assert await call(rc, tool="shell", arguments={"command": "reviewed"}) == INTERRUPTED_RESULT
    assert not spy.calls and rc.tool_verify_reason == "binding_changed"


async def test_only_original_events_can_see_a_prior_receipt(make_app):
    app, _ = setup(make_app)
    first = context(app, events=(1, 2))
    persist(first, await call(first))
    unrelated = context(app, events=(3,))
    with pytest.raises(AccessDenied):
        app.audit.recovery_for(unrelated, (first.run_id,))
    app.db.execute("UPDATE runs SET event_ids = '[3]' WHERE id = ?", (first.run_id,))
    with pytest.raises(AccessDenied):
        app.audit.recovery_for(unrelated, (first.run_id,))


async def test_a_body_fault_cannot_hide_cancellation_if_audit_settlement_fails(
    make_app, monkeypatch
):
    app, _ = setup(make_app)
    rc = context(app)
    tool = app.tools.get("notes")

    async def cancelled(tc, raw):
        raise asyncio.CancelledError

    def storage_error(*args, **kwargs):
        raise OSError("storage unavailable")

    app.tools.unregister("notes")
    app.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=cancelled)))
    monkeypatch.setattr(app.audit, "finish_call", storage_error)
    with pytest.raises(asyncio.CancelledError):
        await call(rc)
    assert rc.tool_verify_reason and app.audit.outcome_of(rc.run_id, "c") == "running"


@pytest.mark.parametrize("when", ["before", "after_claim"])
async def test_approved_but_expired_permit_cannot_start_a_tool(make_app, clock, monkeypatch, when):
    app, spy = setup(make_app, ask=True)
    rc = context(app)
    await ToolGuard(app).decide(app.tools.get("shell"), {"command": "reviewed"}, rc, "c")
    [pending] = app.approvals.create(rc.run_id, "main", [PendingCall("c", "shell", "reviewed")])
    app.approvals.decide(pending.id, True, by="owner")

    def expire():
        clock.advance(pending.expires_at - clock.now() + 1)

    if when == "before":
        expire()
    else:
        check = app.audit.before_call

        def change_after_commit(*args, **kwargs):
            result = check(*args, **kwargs)
            if kwargs.get("claim") and result is None:
                app.db.after_commit(expire)
            return result

        monkeypatch.setattr(app.audit, "before_call", change_after_commit)
    await call(rc, tool="shell", arguments={"command": "reviewed"})
    assert clock.now() > pending.expires_at
    assert not spy.ran()
    assert app.audit.recovery_of(rc, rc.run_id, "c").state == "not_started"


async def test_reusing_a_request_key_with_another_plan_stops_before_effect(make_app):
    app, spy = setup(make_app)
    app.policy = Policy(PolicyConfig(allow=["submit_job"]))
    template = app.tools.get("notes")
    app.tools.unregister("submit_job")
    app.tools.register(
        replace(template, name="submit_job", tool=replace(template.tool, name="submit_job"))
    )
    rc = context(app)
    first = {"task_key": "stable", "text": "plan"}
    output = await call(rc, tool="submit_job", arguments=first)
    app.sessions.append(
        "main",
        [
            {
                "type": "function_call",
                "call_id": "c",
                "name": "submit_job",
                "arguments": json.dumps(first),
            },
            {"type": "function_call_output", "call_id": "c", "output": output},
        ],
        run_id=rc.run_id,
    )
    retry = context(app, prior=(rc.run_id,))
    await call(retry, "regenerated", tool="submit_job", arguments={**first, "text": "different"})
    assert retry.tool_verify_reason == "binding_changed" and spy.ran() == ["plan"]


async def test_secrets_and_raw_remote_handles_never_become_receipt_metadata(make_app, monkeypatch):
    secret = 'offline"synthetic\\marker'
    monkeypatch.setenv("AUDIT_TEST_TOKEN", secret)
    app, _ = setup(make_app)
    rc = context(app)
    tool = app.tools.get("notes")

    async def send(tc, raw):
        return ToolResult(
            secret, untrusted=True, effect_state="unknown", receipt_ref="raw-remote-identifier"
        )

    app.tools.unregister("notes")
    app.tools.register(
        replace(tool, source="mcp:fake", tool=replace(tool.tool, on_invoke_tool=send))
    )
    await call(rc, text=secret)
    [record] = app.audit.recent()
    assert "synthetic" not in record.args and "REDACTED" in record.args
    metadata = app.db.query("SELECT value FROM kv WHERE key GLOB 'audit:tool:v1:*'")
    assert len(metadata) == 2  # the tool and the independent verification stop
    assert all("synthetic" not in r[0] and "raw-remote-identifier" not in r[0] for r in metadata)
    assert app.audit.recovery_of(rc, rc.run_id, "c").receipt_ref is None


@pytest.mark.parametrize("effect", ["acknowledged", "unknown"])
async def test_task_acceptance_requires_a_current_local_receipt_and_never_proves_completion(
    make_app, monkeypatch, effect
):
    app, spy = setup(make_app)
    rc = context(app)
    tool = app.tools.get("notes")
    local = "t_" + "a" * 32
    valid = True

    def current(scope, ref):
        assert ref == local and scope is rc
        return valid

    async def send(tc, raw):
        spy.calls.append(("notes", "sent"))
        return ToolResult("Accepted", untrusted=True, effect_state=effect, receipt_ref=local)

    monkeypatch.setattr(app.mcp, "receipt_current", current)
    app.tools.unregister("notes")
    app.tools.register(
        replace(tool, source="mcp:fake", tool=replace(tool.tool, on_invoke_tool=send))
    )
    await call(rc)
    prior = app.audit.recovery_of(rc, rc.run_id, "c")
    assert prior.receipt_ref == local and prior.result_id is None
    assert prior.state == ("recorded" if effect == "acknowledged" else "verify")
    pair_id = persist(rc, "Accepted")
    if effect == "acknowledged":
        assert app.audit.recovery_of(rc, rc.run_id, "c").result_id == pair_id
    valid = False
    stale = app.audit.recovery_of(rc, rc.run_id, "c")
    assert stale.state == "verify" and stale.receipt_ref is None
    await call(rc, "changed")
    assert spy.ran() == ["sent"] and rc.tool_verify_reason


@pytest.mark.parametrize("stored", [False, True])
async def test_a_proposed_card_is_a_local_receipt_until_it_expires(make_app, clock, stored):
    app = make_app()
    rc = context(app)
    args = {"action": "create_space", "action_key": "one", "target_id": "", "draft_json": "{}"}
    output = await call(rc, tool="prepare_workspace_action", arguments=args)
    card = json.loads(output)
    if stored:
        app.sessions.append(
            rc.session_key,
            [
                {
                    "type": "function_call",
                    "name": "prepare_workspace_action",
                    "call_id": "c",
                    "arguments": json.dumps(args),
                },
                {"type": "function_call_output", "call_id": "c", "output": output},
            ],
            run_id=rc.run_id,
        )
    assert card["status"] == "proposed"
    receipt = app.audit.recovery_of(rc, rc.run_id, "c")
    assert receipt.state == "recorded" and receipt.receipt_ref == card["id"]
    assert (receipt.result_id is not None) == stored
    clock.advance(365 * 86400)
    assert app.audit.recovery_of(rc, rc.run_id, "c").state == "verify"


async def test_cold_mcp_receipt_can_be_verified_and_expire_without_rediscovery(make_app, clock):
    peer = FakeServer(
        tools=[fake_tool("work")],
        facts=ServerFacts(
            protocol="2026-07-28",
            tools=True,
            extensions=(TASKS_EXTENSION,),
            client_extensions=(TASKS_EXTENSION,),
        ),
    )
    factory, discovered = factory_for(peer)
    cfg = Config.model_validate(
        {
            "policy": {"allow": ["mcp__fake__work"]},
            "mcp": {"servers": [{"name": "fake", "command": "unused", "pin": "auto"}]},
        }
    )
    app = make_app(config=cfg, mcp_factory=factory)
    await app.mcp.prepare()
    rc = context(app)

    def acknowledge(_):
        active = app.mcp.active_call("fake")
        result = CreateTaskResult(
            task_id="synthetic-remote-id",
            ttl_ms=30_000,
            created_at=datetime.fromtimestamp(clock.now(), UTC).isoformat(),
        )
        local = app.mcp.task_store.register("fake", result, active.task_origin)
        active.receipt_ref = local.ref
        active.effect_state = "acknowledged"
        raise TaskReceipt(ProductResult(content=[]))

    peer.answers["work"] = acknowledge
    try:
        await call(rc, tool="mcp__fake__work", arguments={})
        assert len(peer.calls) == 1 and not rc.tool_verify_reason
    finally:
        await app.stop_services()
    app.close()
    reopened = make_app(config=cfg, mcp_factory=factory)
    retry = context(reopened, prior=(rc.run_id,))
    before = reopened.db.scalar("SELECT total_changes()")
    [ack] = reopened.audit.recovery_for(retry, retry.recovery_run_ids)
    assert ack.state == "recorded" and ack.receipt_ref.startswith("t_") and ack.result_id is None
    clock.advance(31)
    [expired] = reopened.audit.recovery_for(retry, retry.recovery_run_ids)
    assert expired.state == "verify" and expired.receipt_ref is None
    assert reopened.db.scalar("SELECT total_changes()") == before
    assert len(discovered) == len(peer.calls) == peer.connects == 1


async def test_policy_permission_to_cancel_a_schedule_does_not_make_it_a_read(make_app):
    app = make_app()
    rc = context(app)
    schedule = app.tools.get("schedule")
    assert not schedule.may_write(rc, {"action": "list"})
    assert schedule.may_write(rc, {"action": "cancel", "name": "reminder"})


@pytest.mark.parametrize("started", [False, True])
async def test_write_failure_without_preflight_evidence_blocks_followup_in_same_turn(
    make_app, started
):
    app, spy = setup(make_app)
    rc = context(app)
    tool = app.tools.get("notes")

    async def fail(tc, raw):
        spy.calls.append(("notes", "error"))
        return ToolResult(
            "Could not finish", error=True, effect_state=None if started else "not_started"
        )

    app.tools.unregister("notes")
    app.tools.register(replace(tool, tool=replace(tool.tool, on_invoke_tool=fail)))
    await call(rc)
    await call(rc, "next", tool="shell", arguments={"command": "followup"})
    assert bool(rc.tool_verify_reason) is started
    assert spy.ran("shell") == ([] if started else ["followup"])


async def test_interleaved_history_cannot_hide_the_earlier_copy_of_a_result(make_app):
    app, _ = setup(make_app)
    rc = context(app)
    body = await call(rc)
    result_id = persist(rc, body)
    app.sessions.append(
        "main", [{"role": "assistant", "content": "padding"}] * 2100, run_id="elsewhere"
    )
    assert app.audit.recovery_of(rc, rc.run_id, "c").result_id == result_id
    persist(rc, body)
    assert app.audit.recovery_of(rc, rc.run_id, "c").state == "verify"


@pytest.mark.parametrize("raw", ["[1]", "null", "{bad", ""])
async def test_malformed_arguments_cannot_become_an_approved_empty_object(make_app, raw):
    app, spy = setup(make_app, ask=True)
    rc = context(app)
    template = app.tools.get("shell")

    async def send(tc, text):
        spy.calls.append(("shell", "unexpected"))
        return "side effect"

    app.tools.unregister("shell")
    tool = replace(template, tool=replace(template.tool, on_invoke_tool=send))
    app.tools.register(tool)
    guard = ToolGuard(app)
    await guard.decide(tool, {}, rc, "c")
    [request] = app.approvals.create(rc.run_id, "main", [PendingCall("c", "shell", "{}")])
    app.approvals.decide(request.id, True, by="owner")
    tc = ToolContext(rc, tool_name="shell", tool_call_id="c", tool_arguments=raw)
    result = await guard.wrap(tool).on_invoke_tool(tc, raw)
    assert result.startswith("Error:") and not spy.calls
    assert app.audit.outcome_of(rc.run_id, "c") == "invalid"


async def test_guard_rejects_a_different_app_before_recording_or_starting_a_call(make_app):
    app, spy = setup(make_app)
    rc = context(make_app())
    guard = ToolGuard(app)
    tool = app.tools.get("notes")
    raw = '{"text":"different scope"}'
    tc = ToolContext(rc, tool_name=tool.name, tool_call_id="c", tool_arguments=raw)
    with pytest.raises(AccessDenied):
        await guard.decide(tool, {"text": "different scope"}, rc, "c")
    with pytest.raises(AccessDenied):
        await guard.wrap(tool).on_invoke_tool(tc, raw)
    assert not spy.calls
    assert not app.db.one("SELECT 1 FROM audit WHERE run_id = ?", (rc.run_id,))


@pytest.mark.parametrize("raw", ['{"command":"synthetic"}', "{broken"])
async def test_revocation_precedes_argument_parsing_audit_and_recovery(group, monkeypatch, raw):
    root, shared, _, member, _, _ = group
    actor = member.principal.id
    spy = install(shared, Spy())
    rc, tool, tc = member_call(shared, actor)
    root.identities.revoke_member("owner", shared.space_id, actor)

    def unexpected(*args, **kwargs):
        pytest.fail("A revoked call reached argument parsing or a receipt lookup")

    monkeypatch.setattr("personal_agent.tools.guard._argument_object", unexpected)
    monkeypatch.setattr(shared.audit, "before_call", unexpected)
    monkeypatch.setattr(shared.audit, "record", unexpected)
    with pytest.raises(AccessDenied):
        await ToolGuard(shared).invoke(tool, tool.tool, tc, raw)
    assert not spy.calls and not rc.decisions and not shared.approvals.pending()
    assert not shared.db.one("SELECT 1 FROM audit WHERE run_id = ?", (rc.run_id,))


async def test_unavailable_definition_is_rechecked_after_the_policy_decision(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    active = True
    template = app.tools.get("notes")
    app.tools.unregister("notes")
    tool = replace(template, available=lambda _: None if active else "not available")
    app.tools.register(tool)
    await ToolGuard(app).decide(tool, {"text": "draft"}, rc, "c")
    active = False
    assert (await call(rc)).startswith("Error:") and not spy.calls
    assert app.audit.recovery_of(rc, rc.run_id, "c").state == "not_started"


async def test_first_verification_survives_a_failed_settlement_without_changing_the_receipt(
    make_app,
):
    app, _ = setup(make_app)
    rc = context(app)
    persist(rc, await call(rc))
    assert app.audit.latch_verification(rc, "binding_changed") == "binding_changed"
    with pytest.raises(RuntimeError), app.db.tx():
        app.runs.finish(rc.run_id, "failed")
        raise RuntimeError("failed settlement")
    app.close()
    restarted, spy = setup(make_app)
    restarted.recover()
    old = RunContext(restarted, rc.run_id, "main", "full", Origin("cli"), event_ids=rc.event_ids)
    assert restarted.audit.latch_verification(old, "effect_unknown") == "binding_changed"
    assert restarted.audit.outcome_of(rc.run_id, "c") == "ok"
    retry = context(restarted, prior=(rc.run_id,))
    result, stopped = restarted.audit.recovery_for(retry, retry.recovery_run_ids)
    assert result.state == "recorded" and result.result_id is not None
    assert (stopped.state, stopped.reason_code) == ("verify", "binding_changed")
    assert stopped.result_id is stopped.receipt_ref is None
    assert await call(retry, "derived", "another action") == INTERRUPTED_RESULT
    assert not spy.calls and retry.tool_verify_reason == "binding_changed"
    assert await call(context(restarted, events=(11,))) == "saved"
    assert spy.ran() == ["draft"]


@pytest.mark.parametrize(
    "changes",
    [
        {"session_key": "elsewhere"},
        {"event_ids": (999,)},
        {"profile": "scheduled"},
    ],
)
def test_verification_cannot_read_or_stop_another_work_item(make_app, changes):
    app, _ = setup(make_app)
    rc = context(app)
    other = replace(rc, **changes)
    with pytest.raises(AccessDenied):
        app.audit.latch_verification(other, "receipt_lost")
    assert not app.audit.recovery_for(rc, (rc.run_id,))
    assert app.audit.latch_verification(rc, "binding_changed") == "binding_changed"
    with pytest.raises(AccessDenied):
        app.audit.latch_verification(other, "receipt_lost")
    with pytest.raises(AccessDenied):
        app.audit.recovery_for(other, (rc.run_id,))
    with pytest.raises(AccessDenied):
        app.audit.verification_stop(other)


@pytest.mark.parametrize("separate", [False, True])
async def test_verification_probe_sees_late_stop_without_replaying_results(
    make_app, monkeypatch, separate
):
    app, spy = setup(make_app)
    other = setup(make_app)[0] if separate else app
    rc = context(app)
    peer = replace(rc, app=other) if separate else rc
    persist(rc, await call(rc))

    def no_materialization(*args):
        pytest.fail("a stop check must not materialize tool history or invoke a connector")

    monkeypatch.setattr(app.audit, "_result_ids", no_materialization)
    monkeypatch.setattr(app.audit, "_current_receipt", no_materialization)
    statements = []
    app.db._conn.set_trace_callback(statements.append)
    try:
        rc.require_authorized()
        baseline = len(statements)
        statements.clear()
        assert app.audit.verification_stop(rc) is None
        assert len(statements) == baseline + 1
        assert all(s.lstrip().upper().startswith("SELECT") for s in statements)
        assert sum("FROM audit " in s for s in statements) == 1
    finally:
        app.db._conn.set_trace_callback(None)
    assert peer.latch_verification("binding_changed") == "binding_changed"
    assert peer.latch_verification("receipt_lost") == "binding_changed"
    before = app.db.scalar("SELECT total_changes()")
    assert app.audit.verification_stop(rc) == "binding_changed"
    assert bool(rc.tool_verify_reason) != separate
    assert app.db.scalar("SELECT total_changes()") == before
    assert app.audit.outcome_of(rc.run_id, "c") == "ok" and spy.ran() == ["draft"]
    assert app.audit.verification_stop(context(app, events=(11,))) is None
    app.sessions.clear("main")
    with pytest.raises(SessionChanged):
        app.audit.verification_stop(rc)


def test_verification_probe_never_returns_foreign_or_untrusted_text(make_app):
    app, _ = setup(make_app)
    rc = context(app)
    rc.latch_verification("binding_changed")
    with pytest.raises(AccessDenied):
        app.audit.verification_stop(replace(rc, origin=Origin("web")))
    app.db.execute("UPDATE audit SET reason = 'private content' WHERE layer = 'verification'")
    assert app.audit.verification_stop(rc) == "effect_unknown"
    app.db.execute("DELETE FROM kv WHERE key GLOB 'audit:tool:v1:*'")
    with pytest.raises(AccessDenied):
        app.audit.verification_stop(rc)


def test_verification_probe_authorizes_before_querying_even_without_a_stop(make_app, monkeypatch):
    app, _ = setup(make_app)
    rc = context(app)

    def revoked():
        raise AccessDenied("revoked")

    def unexpected_query(*args, **kwargs):
        pytest.fail("a revoked caller must not query for verification markers")

    monkeypatch.setattr(rc, "require_authorized", revoked)
    monkeypatch.setattr(app.db, "one", unexpected_query)
    with pytest.raises(AccessDenied, match="revoked"):
        app.audit.verification_stop(rc)


def test_verification_marker_is_local_minimal_and_can_exist_without_a_tool_call(make_app):
    app, _ = setup(make_app)
    rc = context(app)
    assert app.audit.latch_verification(rc, "sensitive fictional content") == "effect_unknown"
    assert not app.audit.recent() and not app.audit.counts(0)
    [stopped] = app.audit.recovery_for(rc, (rc.run_id,))
    assert (stopped.state, stopped.reason_code) == ("verify", "effect_unknown")
    assert "sensitive fictional content" not in str(
        [tuple(r) for r in app.db.query("SELECT * FROM audit")]
    )
    assert "sensitive fictional content" not in str(
        [tuple(r) for r in app.db.query("SELECT value FROM kv")]
    )
    with pytest.raises(AccessDenied):
        app.audit.recovery_for(context(app, events=(11,)), (rc.run_id,))
    app.sessions.clear("main")
    with pytest.raises(SessionChanged):
        app.audit.latch_verification(rc, "approval_changed")
