"""Delivery is a view of durable receipts, never a new execution or approval."""

from __future__ import annotations

import pytest

from personal_agent.orchestration.models import (
    OrchestrationAccessDenied,
    OrchestrationConflict,
    OrchestrationError,
    OrchestrationNotFound,
    canonical,
    digest,
)
from test_orchestration_store import accept, agent, approve, credentials, report, step, task
from test_orchestration_store import store as store
from test_orchestration_store import versions as versions


def read(store, plan, actor="alice"):
    single = store.get_task(plan["id"], actor)
    listed = next(t for t in store.list_tasks(actor) if t["id"] == plan["id"])
    assert listed == single
    summary = store.get_task(plan["id"], actor, summary=True)
    assert summary["delivery"] == single["delivery"]
    for key in ("can_approve", "can_accept", "can_manage"):
        assert summary[key] == single[key]
    for step_view, step_summary in zip(single["steps"], summary["steps"], strict=True):
        for key in (
            "can_accept",
            "can_reject",
            "can_confirm_stopped",
            "can_record_stop",
            "delivery_stage",
        ):
            assert step_view[key] == step_summary[key]
    return single


def deadlines(store, plan):
    return [
        event["data"]
        for event in store.events(plan["id"], "alice")["events"]
        if event["event_type"] == "task.deadline_elapsed"
    ]


def test_routed_creation_only_rechecks_new_plans_and_cannot_extend_or_restart_a_retry(store, clock):
    a = agent(store, wake_mode="grok_routine")["agent"]["id"]
    validations = []

    def validate():
        assert store.db._conn.in_transaction
        [candidate] = store.routing_agents("alice")
        validations.append(candidate["id"])
        if len(validations) > 1:
            raise OrchestrationConflict("Route no longer available.")

    options = {"routing_hash": digest({"cost": "low"}), "validate_routing": validate}
    plan = task(store, a, deadline_at=clock.now() + 60, **options)
    assert validations == [a] and plan["state"] == "planned"
    assert not store.wake_candidates()
    assert task(store, a, deadline_at=clock.now() + 3600, **options) == plan
    approve(store, plan)
    before = store.db._conn.total_changes
    for changed in ({}, {**options, "routing_hash": digest({"cost": "high"})}):
        with pytest.raises(OrchestrationConflict, match="Request ID"):
            task(store, a, **changed)
    assert store.db._conn.total_changes == before
    clock.set(plan["deadline_at"])
    expired = task(store, a, deadline_at=clock.now() + 60, **options)
    assert expired["id"] == plan["id"] and expired["deadline_at"] == plan["deadline_at"]
    assert expired["delivery"]["stage"] == "claim_timeout"
    assert task(store, a, **options) == expired and validations == [a]
    with pytest.raises(OrchestrationConflict, match="Route no longer available"):
        task(store, a, request_id="fresh", **options)
    assert validations == [a, a]
    assert store.db.scalar("SELECT count(*) FROM orchestration_tasks") == 1
    assert store.db.scalar("SELECT count(*) FROM orchestration_wakes") == 0
    assert store.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0
    assert not store.wake_candidates() and store.claim(a, "again")["attempt"] is None
    events = store.events(plan["id"], "alice")["events"]
    assert sum(e["event_type"] == "task.created" for e in events) == 1
    assert len(deadlines(store, plan)) == 1


def test_routing_fingerprint_and_validator_are_optional_only_as_a_pair(store):
    a = agent(store)["agent"]["id"]
    for options in (
        {"routing_hash": digest("sample")},
        {"validate_routing": lambda: None},
        {"validate_routing": lambda: None, "routing_hash": "not-a-digest"},
    ):
        with pytest.raises(OrchestrationError, match="both a digest and a validator"):
            task(store, a, **options)
    original = task(store, a)
    assert original == task(store, a)
    with pytest.raises(OrchestrationConflict, match="Request ID"):
        task(store, a, routing_hash=digest("sample"), validate_routing=lambda: None)
    assert store.db.scalar("SELECT count(*) FROM orchestration_tasks") == 1


@pytest.mark.parametrize("approved", [False, True])
def test_plan_and_pickup_timeouts_are_distinct_and_final(store, clock, approved):
    a = agent(store)["agent"]["id"]
    plan = task(store, a, deadline_at=clock.now() + 60)
    assert plan["delivery"]["next_action"] == "approve"
    assert plan["delivery"]["needs_you"]
    if approved:
        ready = approve(store, plan)
        assert ready["delivery"]["stage"] == "unclaimed"
        assert ready["delivery"]["next_action"] == "wait"
    clock.advance(60)
    stage = "claim_timeout" if approved else "approval_timeout"
    closed = read(store, plan)
    assert closed["state"] == "expired" and closed["stop_reason"] == "deadline_elapsed"
    assert closed["delivery"]["stage"] == closed["steps"][0]["delivery_stage"] == stage
    assert closed["delivery"]["evidence"] == []
    assert not closed["delivery"]["needs_you"] and not closed["can_approve"]
    assert closed["delivery"]["next_action"] == "view_timeline"
    assert deadlines(store, plan) == [{"state": "expired", "stage": stage}]
    assert store.claim(a, "late")["attempt"] is None
    assert store.reserve_wake(a, plan["id"]) is None
    assert store.reconcile()["tasks_expired"] == 0


def test_delivery_before_lease_end_can_be_reviewed_until_task_deadline(store, clock):
    a, b = [agent(store)["agent"]["id"] for _ in range(2)]
    plan = task(
        store,
        a,
        deadline_at=clock.now() + 30,
        visibility="space",
        steps=[step(a), step(b, "verify", depends_on=["research"])],
    )
    approve(store, plan)
    run = store.claim(a, "first", lease_seconds=2)["attempt"]
    clock.advance(1)
    receipt = report(store, run, artifacts=[{"id": "file", "name": "sample.txt"}])
    clock.advance(5)
    pending = read(store, plan)
    evidence = [
        {
            "step_id": "research",
            "attempt_id": run["id"],
            "received_at": receipt["result_received_at"],
            "outcome": "succeeded",
            "artifact_count": 1,
            "late": False,
        }
    ]
    assert pending["delivery"] == {
        "stage": "awaiting_acceptance",
        "needs_you": True,
        "next_action": "review_result",
        "step_id": "research",
        "evidence": evidence,
    }
    assert pending["can_accept"] and pending["steps"][0]["can_accept"]
    assert pending["steps"][0]["can_reject"] and not pending["steps"][1]["can_reject"]
    assert pending["steps"][1]["delivery_stage"] == "blocked"
    assert store.claim(b, "before")["attempt"] is None
    for actor in ("bob", "viewer"):
        visible = read(store, plan, actor)
        assert not visible["delivery"]["needs_you"] and not visible["can_manage"]
        assert not visible["steps"][0]["can_accept"] and not visible["steps"][0]["can_reject"]
        assert visible["delivery"]["next_action"] == "view_evidence"
    assert read(store, plan, "owner")["delivery"]["needs_you"]

    clock.set(plan["deadline_at"])
    expired = read(store, plan)
    assert expired["state"] == "expired" and expired["desired_state"] == "cancel"
    assert expired["delivery"] == {
        "stage": "acceptance_timeout",
        "needs_you": False,
        "next_action": "view_evidence",
        "step_id": "research",
        "evidence": evidence,
    }
    assert expired["steps"][0]["attempt"]["result"] == receipt["result"]
    assert not expired["steps"][0]["attempt"]["result_eligible"]
    assert not expired["can_accept"] and not expired["steps"][0]["can_reject"]
    assert "lease_token" not in canonical(expired)
    assert "Evidence supplied." not in canonical(expired["delivery"])
    assert deadlines(store, plan) == [{"state": "expired", "stage": "acceptance_timeout"}]
    assert (
        report(store, run, artifacts=[{"id": "file", "name": "sample.txt"}])["state"] == "expired"
    )
    with pytest.raises(OrchestrationConflict):
        accept(store, plan, run)
    with pytest.raises(OrchestrationConflict):
        store.reject_result(
            plan["id"],
            "research",
            "alice",
            attempt_id=run["id"],
            revision=1,
            plan_hash=plan["plan_hash"],
        )
    assert not store.wake_candidates()
    assert store.claim(b, "after")["attempt"] is None
    # Simulate an old deadline event without stage metadata and a missing receipt time.
    store.db.execute(
        "UPDATE orchestration_events SET data=? WHERE event_type='task.deadline_elapsed'",
        (canonical({"state": "expired"}),),
    )
    store.db.execute("UPDATE orchestration_attempts SET result_received_at=NULL")
    before = store.db._conn.total_changes
    legacy = read(store, plan)
    assert legacy["delivery"]["stage"] == "acceptance_timeout"
    assert legacy["delivery"]["evidence"][0]["late"] is None
    assert not legacy["can_accept"] and store.db._conn.total_changes == before


def test_timeout_after_accepted_input_identifies_the_unclaimed_next_step(store, clock):
    a, b = [agent(store)["agent"]["id"] for _ in range(2)]
    plan = task(
        store,
        a,
        deadline_at=clock.now() + 10,
        steps=[step(a), step(b, "next", depends_on=["research"])],
    )
    approve(store, plan)
    run = store.claim(a, "first", lease_seconds=2)["attempt"]
    report(store, run)
    clock.advance(3)
    after = accept(store, plan, run)
    assert after["delivery"]["stage"] == "unclaimed"
    assert after["delivery"]["step_id"] == "next"
    assert after["steps"][0]["can_record_stop"]
    assert not after["delivery"]["needs_you"]
    clock.set(plan["deadline_at"])
    closed = read(store, plan)
    assert closed["delivery"]["stage"] == "claim_timeout"
    assert [s["delivery_stage"] for s in closed["steps"]] == ["accepted", "claim_timeout"]
    assert deadlines(store, plan) == [{"state": "expired", "stage": "claim_timeout"}]


@pytest.mark.parametrize(("lease", "stage"), [(5, "execution_risk"), (30, "execution_timeout")])
def test_unresolved_execution_keeps_occupancy_and_late_evidence(store, clock, lease, stage):
    a = agent(store, "bob", allowed_actor_ids=["alice"])["agent"]["id"]
    plan = task(store, a, deadline_at=clock.now() + 30, visibility="space")
    approve(store, plan)
    run = store.claim(a, "first", lease_seconds=lease)["attempt"]
    clock.advance(lease)
    pending = read(store, plan, "bob")
    assert pending["state"] == "uncertain"
    assert pending["delivery"]["stage"] == stage
    assert pending["delivery"]["next_action"] == "verify_execution"
    assert pending["delivery"]["needs_you"] and not pending["can_manage"]
    for actor in ("alice", "owner", "viewer"):
        assert not read(store, plan, actor)["delivery"]["needs_you"]
    assert store.claim(a, "another")["attempt"] is None
    late = report(store, run)
    assert not late["result_eligible"]
    assert report(store, run) == late
    with pytest.raises(OrchestrationConflict):
        accept(store, plan, run)
    clock.set(plan["deadline_at"] + 10)
    before = store.db._conn.total_changes
    current = read(store, plan)
    assert current["delivery"]["stage"] == stage
    assert current["delivery"]["evidence"][0]["late"] is True
    assert current["delivery"]["next_action"] == "view_evidence"
    assert store.db._conn.total_changes == before
    assert current["updated_at"] == pending["updated_at"]
    assert store.routing_agents("alice")[0]["occupied"]
    assert store.reserve_wake(a, plan["id"]) is None
    stopped = store.confirm_stopped(plan["id"], "research", "bob", run["id"], "Checked locally")
    assert not stopped["delivery"]["needs_you"] and not stopped["can_accept"]
    assert stopped["delivery"]["evidence"] == current["delivery"]["evidence"]
    assert not store.routing_agents("alice")[0]["occupied"]
    assert store.claim(a, "retry")["attempt"] is None


def test_parallel_question_then_result_then_unresolved_branch(store, clock):
    a, b = [agent(store)["agent"]["id"] for _ in range(2)]
    plan = task(store, a, steps=[step(a), step(b, "peer")], deadline_at=clock.now() + 60)
    approve(store, plan)
    first, peer = [store.claim(i, "turn")["attempt"] for i in (a, b)]
    report(store, first)
    pending = read(store, plan)
    assert pending["state"] == "running"
    assert pending["delivery"]["stage"] == "awaiting_acceptance"
    store.ask_question(peer["id"], b, **credentials(peer), question_id="format", text="Format?")
    asking = read(store, plan)
    assert asking["delivery"]["next_action"] == "answer"
    assert asking["delivery"]["step_id"] == "peer"
    assert asking["questions"][0]["can_answer"]
    answered = store.answer_question(plan["id"], "format", "alice", answer="Plain text")
    assert answered["delivery"]["next_action"] == "review_result"
    assert answered["delivery"]["step_id"] == "research"
    assert not answered["questions"][0]["can_answer"]
    clock.advance(60)
    expired = read(store, plan)
    assert expired["delivery"]["stage"] == "execution_timeout"
    assert expired["delivery"]["next_action"] == "verify_execution"
    assert expired["delivery"]["step_id"] == "peer"
    assert [s["delivery_stage"] for s in expired["steps"]] == [
        "acceptance_timeout",
        "execution_timeout",
    ]
    assert not expired["can_accept"]
    assert deadlines(store, plan) == [{"state": "uncertain", "stage": "execution_timeout"}]
    assert expired["delivery"]["evidence"] == pending["delivery"]["evidence"]


def test_answer_requires_the_live_generation_and_the_viewers_own_grant(store):
    a = agent(store)["agent"]["id"]
    plan = approve(store, task(store, a, visibility="space"))
    run = store.claim(a, "once")["attempt"]
    store.ask_question(run["id"], a, **credentials(run), question_id="format", text="Format?")
    for actor in ("alice", "owner", "bob", "viewer"):
        allowed = actor in {"alice", "owner"}
        view = read(store, plan, actor)
        assert view["questions"][0]["can_answer"] == allowed
        assert view["delivery"]["needs_you"] == allowed
        assert view["delivery"]["stage"] == "waiting_input"
        if not allowed:
            with pytest.raises(OrchestrationAccessDenied):
                store.answer_question(plan["id"], "format", actor, answer="Plain text")
    store.db.execute("UPDATE orchestration_steps SET generation=generation+1")
    changed = read(store, plan)
    assert not changed["questions"][0]["can_answer"]
    assert not changed["delivery"]["needs_you"]
    with pytest.raises(OrchestrationConflict, match="current attempt"):
        store.answer_question(plan["id"], "format", "alice", answer="Plain text")
    assert not store.db.scalar(
        "SELECT count(*) FROM orchestration_questions WHERE answer IS NOT NULL"
    )


@pytest.mark.parametrize("read_early", [True, False])
@pytest.mark.parametrize("parallel", [True, False])
def test_earlier_lease_wins_even_when_the_first_read_is_after_the_deadline(
    store, clock, read_early, parallel
):
    a, b = [agent(store)["agent"]["id"] for _ in range(2)]
    steps = ([step(a, "capped")] if parallel else []) + [step(b, "short")]
    plan = task(store, b, steps=steps, deadline_at=clock.now() + 60)
    approve(store, plan)
    if parallel:
        store.claim(a, "first", lease_seconds=60)
    store.claim(b, "second", lease_seconds=10)
    clock.advance(10)
    if read_early:
        assert read(store, plan)["delivery"]["stage"] == "execution_risk"
    clock.advance(50)
    observed = read(store, plan)
    assert observed["state"] == "uncertain" and observed["stop_reason"] == "lease_expired"
    assert observed["delivery"]["stage"] == "execution_risk"
    assert observed["delivery"]["step_id"] == "short"
    assert observed["steps"][-1]["delivery_stage"] == "execution_risk"
    if parallel:
        assert observed["steps"][0]["delivery_stage"] == "execution_timeout"
    reasons = [
        (e["step_id"], e["data"]["reason"])
        for e in store.events(plan["id"], "alice")["events"]
        if e["event_type"] == "attempt.uncertain"
    ]
    assert reasons == [("short", "lease_expired")] + (
        [("capped", "deadline_elapsed")] if parallel else []
    )
    before = store.db._conn.total_changes
    clock.advance(120)
    assert read(store, plan) == observed
    assert store.db._conn.total_changes == before
    assert store.claim(b, "no-repeat")["attempt"] is None


def test_failed_receipt_only_allows_rejection_and_cannot_be_replayed_as_success(store):
    a = agent(store)["agent"]["id"]
    plan = task(store, a)
    approve(store, plan)
    run = store.claim(a, "turn")["attempt"]
    report(store, run, outcome="failed")
    view = read(store, plan)
    assert view["delivery"]["next_action"] == "review_result"
    assert not view["can_accept"] and view["steps"][0]["can_reject"]
    with pytest.raises(OrchestrationConflict):
        accept(store, plan, run)
    with pytest.raises(OrchestrationConflict):
        report(store, run)
    rejected = store.reject_result(
        plan["id"],
        "research",
        "alice",
        attempt_id=run["id"],
        revision=1,
        plan_hash=plan["plan_hash"],
    )
    assert rejected["delivery"]["stage"] == "failed"
    assert not rejected["delivery"]["needs_you"]
    assert report(store, run, outcome="failed")["state"] == "rejected"
    assert store.claim(a, "again")["attempt"] is None
    events = store.events(plan["id"], "alice")["events"]
    assert sum(e["event_type"] == "attempt.result_reported" for e in events) == 1


def test_wake_occupancy_is_separate_from_execution_and_delivery(store, clock):
    a = agent(store, wake_mode="grok_routine")["agent"]["id"]
    plan = task(store, a, deadline_at=clock.now() + 60)
    approve(store, plan)
    wake = store.reserve_wake(a, plan["id"], timeout_seconds=3)
    assert store.routing_agents("alice")[0]["wake_pending"]
    assert read(store, plan)["delivery"]["next_action"] == "wait"
    clock.advance(3)
    pending = read(store, plan)
    assert pending["delivery"]["stage"] == "unclaimed"
    assert pending["delivery"]["next_action"] == "verify_wake"
    clock.advance(60)
    expired = read(store, plan)
    assert expired["delivery"]["stage"] == "claim_timeout"
    assert expired["delivery"]["needs_you"] and expired["delivery"]["evidence"] == []
    assert not store.wake_candidates() and store.reserve_wake(a, plan["id"]) is None
    cleared = store.confirm_wake_stopped(plan["id"], wake["id"], "alice", note="Checked")
    assert not cleared["delivery"]["needs_you"]
    assert not store.routing_agents("alice")[0]["wake_pending"]
    assert not store.wake_candidates()
    assert store.db.scalar("SELECT COUNT(*) FROM orchestration_wakes") == 1


@pytest.mark.parametrize("detail", ["dispatch_receipt_timeout", "Unstructured diagnostic"])
def test_inbox_prioritizes_only_the_resource_owners_unresolved_wake(store, clock, detail):
    a = agent(store, "bob", allowed_actor_ids=["alice"], wake_mode="grok_routine")["agent"]["id"]
    plan = approve(store, task(store, a, visibility="space"))
    wake = store.reserve_wake(a, plan["id"])
    store.finish_wake(wake["id"], outcome="uncertain", detail=detail)
    clock.advance(1)
    other = approve(store, task(store, a, visibility="space", request_id="recent"))
    [first] = store.inbox_tasks("bob", limit=1)
    assert first["id"] == plan["id"] and first["delivery"]["next_action"] == "verify_wake"
    assert first["wakes"][0]["detail"] == detail
    summary = store.get_task(plan["id"], "bob", summary=True)
    assert summary["wakes"][0]["detail"] == (
        detail if detail == "dispatch_receipt_timeout" else None
    )
    assert "stop_note" not in summary["wakes"][0]
    for actor in ("owner", "alice", "viewer"):
        assert store.inbox_tasks(actor, limit=1)[0]["id"] == other["id"]
    assert not store.wake_candidates()


def test_suggestion_view_rechecks_authority_and_forgets_prior_generation_signals(store, versions):
    a = agent(
        store,
        "bob",
        allowed_actor_ids=["alice", "owner"],
        capabilities=["research"],
        secret_env={"webhook_key": "TEST_HOOK"},
    )["agent"]["id"]
    store.hello(a, capabilities=["untrusted"], runtime_version="sample")
    plan = task(store, a)
    approve(store, plan)
    run = store.claim(a, "original")["attempt"]
    [hint] = store.routing_agents("alice")
    assert hint["occupied"] and not hint["wake_pending"]
    assert hint["last_seen_at"] and hint["observed_capabilities"] == ["untrusted"]
    for private in ("token_hash", "allowed_actor_ids", "secret_env", plan["id"], run["id"]):
        assert private not in canonical(hint)
    with pytest.raises(OrchestrationAccessDenied):
        store.routing_agents("viewer")
    store.rotate_agent_token(a, "bob")
    [rotated] = store.routing_agents("alice")
    assert rotated["generation"] == hint["generation"] + 1
    assert rotated["occupied"] and rotated["last_seen_at"] is None
    assert rotated["availability"] == "unknown" and not rotated["observed_capabilities"]
    assert rotated["runtime_version"] is None
    assert store.claim(a, "rotated")["attempt"] is None
    store.hello(a, capabilities=["new"])
    store.update_agent(a, "bob", name="Updated")
    assert store.routing_agents("alice")[0]["observed_capabilities"] == []
    versions["bob"] += 1
    assert not store.routing_agents("alice") and not store.routing_agents("bob")
    with pytest.raises(OrchestrationNotFound):
        store.get_task(plan["id"], "bob")
