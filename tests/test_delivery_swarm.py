"""Two independent executors, one human decision per result, no dispatcher."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from personal_agent.db import open_database
from personal_agent.orchestration.models import (
    OrchestrationAccessDenied,
    OrchestrationConflict,
    OrchestrationError,
    OrchestrationNotFound,
    canonical,
)
from personal_agent.orchestration.store import OrchestrationStore
from test_orchestration_store import accept, agent, approve, credentials, report, step, task
from test_orchestration_store import store as store
from test_orchestration_store import versions as versions
from test_threads import said


def team(store, count=2, *, synthesis=True, actor="alice"):
    workers = [agent(store, actor)["agent"]["id"] for _ in range(count + int(synthesis))]
    ids = [f"member_{idx + 1}" for idx in range(count)]
    steps = [
        step(workers[idx], sid, prompt=f"Private instructions for {sid}.")
        for idx, sid in enumerate(ids)
    ]
    members = [
        {"id": sid, "role": "research", "pinned": index == 0} for index, sid in enumerate(ids)
    ]
    last = None
    if synthesis:
        steps.append(step(workers[-1], "synthesis", depends_on=ids))
        last = {"id": "synthesis", "role": "synthesis", "pinned": True}
    return workers, {"steps": steps, "swarm": {"members": members, "synthesis": last}}


def view(store, plan, actor="alice"):
    detail = store.get_task(plan["id"], actor)
    summary = store.get_task(plan["id"], actor, summary=True)
    assert summary["swarm"] == detail["swarm"]
    assert summary["delivery"] == detail["delivery"]
    assert "Private instructions" not in canonical(summary)
    return detail["swarm"]


def ask(store, run, key="choice"):
    return store.ask_question(
        run["id"],
        run["agent_id"],
        **credentials(run),
        question_id=key,
        text=f"Question from {run['step_id']}",
    )


def test_two_connections_ask_and_report_independently_then_restart(tmp_path, clock):
    path = tmp_path / "team.sqlite"
    with closing(open_database(path)) as db, closing(open_database(path)) as other:
        stores = OrchestrationStore(db, clock), OrchestrationStore(other, clock)
        first = stores[0]
        (a, b, final), options = team(first)
        plan = task(first, a, **options)
        assert plan["swarm"]["phase"] == "awaiting_approval"
        assert plan["swarm"]["blocked_reason"] == "approval_required"
        assert [seat["agent_id"] for seat in plan["swarm"]["members"]] == [a, b]
        assert first.wake_candidates() == []
        for worker in (a, b, final):
            assert not first.claim(worker, "same")["attempt"]
            assert not first.reserve_wake(worker, plan["id"])
        approve(first, plan)
        assert [row["agent_id"] for row in first.wake_candidates()] == [a, b]

        def parallel(action):
            barrier = Barrier(2)

            def apply(index):
                barrier.wait(timeout=5)
                return action(stores[index], index)

            with ThreadPoolExecutor(max_workers=2) as pool:
                return list(pool.map(apply, [0, 1]))

        attempts = parallel(lambda service, i: service.claim((a, b)[i], "same")["attempt"])
        assert all(run["payload"]["dependencies"] == [] for run in attempts)
        ids = ["member_1", "member_2"]
        assert view(first, plan)["running_step_ids"] == ids
        assert first.wake_candidates() == []
        local_key = "q" * 128
        requests = parallel(lambda service, i: ask(service, attempts[i], local_key))
        assert all(reply["questions"][0]["id"] == local_key for reply in requests)
        seats = view(first, plan)["members"]
        assert [seat["waiting_for"] for seat in seats] == ["answer", "answer"]
        question_ids = [seat["question_ids"][0] for seat in seats]
        assert len(set(question_ids)) == 2
        assert all(len(q) <= 128 for q in question_ids)

    with closing(open_database(path)) as db, closing(open_database(path)) as other:
        stores = OrchestrationStore(db, clock), OrchestrationStore(other, clock)
        first = stores[0]
        for i in [1, 0]:
            assert ask(first, attempts[i], local_key)["questions"] == requests[i]["questions"]
            first.answer_question(plan["id"], question_ids[i], "alice", answer=f"answer-{i}")
            if i == 1:
                assert view(first, plan)["members"][0]["question_ids"] == [question_ids[0]]
        for i, run in enumerate(attempts):
            [question] = first.claim(run["agent_id"], "same")["attempt"]["questions"]
            assert question["id"] == local_key and question["answer"] == f"answer-{i}"
            assert first.claim(run["agent_id"], "new")["attempt"] is None

        def deliver(service, i):
            run = attempts[i]
            return service.report_result(
                run["id"], run["agent_id"], **credentials(run), text=f"Answer {i}"
            )

        parallel(deliver)
        parallel(deliver)
        waiting = view(first, plan)
        assert waiting["received_step_ids"] == waiting["blocking_step_ids"] == ids
        assert waiting["blocked_reason"] == "waiting_acceptance"
        assert not first.claim(final, "early")["attempt"]
        accept(first, plan, attempts[1])
        assert view(first, plan)["accepted_step_ids"] == ids[1:]
        assert first.wake_candidates() == []
        assert not first.reserve_wake(final, plan["id"])
        accept(first, plan, attempts[0])
        ready = view(first, plan)
        assert ready["phase"] == "synthesis"
        assert ready["synthesis_unlocked"] and ready["synthesis_ready"]
        assert ready["blocking_step_ids"] == []
        assert first.db.scalar("SELECT count(*) FROM orchestration_wakes") == 0
        assert (
            first.db.scalar(
                "SELECT count(*) FROM orchestration_events WHERE event_type='attempt.result_reported'"
            )
            == 2
        )
        claimed = parallel(lambda service, i: service.claim(final, f"final-{i}")["attempt"])
        [winner] = [r for r in claimed if r]
        assert winner["payload"]["dependencies"] == [
            {"step_id": sid, "text": f"Answer {index}", "artifacts": []}
            for index, sid in enumerate(ids)
        ]
        assert "Private instructions" not in canonical(winner)
        assert not view(first, plan)["synthesis_ready"]
        report(first, winner)
        assert view(first, plan)["synthesis"]["next_action"] == "review_result"
        assert accept(first, plan, winner)["swarm"]["phase"] == "succeeded"
        assert first.db.scalar("SELECT count(*) FROM orchestration_attempts") == 3


@pytest.mark.parametrize("count", [2, 5])
def test_manual_collection_and_unmarked_lookalike_are_distinct(store, count):
    workers, options = team(store, count, synthesis=False)
    plan = task(store, workers[0], **options)
    assert task(store, workers[0], **options) == plan
    lookalike = task(store, workers[0], steps=options["steps"], request_id="legacy")
    assert "swarm" not in lookalike and "swarm" not in store.get_task(
        lookalike["id"], "alice", summary=True
    )
    assert plan["plan_hash"] != lookalike["plan_hash"]
    with pytest.raises(OrchestrationConflict):
        task(store, workers[0], steps=options["steps"])
    options["swarm"]["members"][0]["pinned"] = False
    with pytest.raises(OrchestrationConflict):
        task(store, workers[0], **options)
    approve(store, plan)
    for i, worker in enumerate(reversed(workers)):
        run = store.claim(worker, "work")["attempt"]
        report(store, run)
        accepted = accept(store, plan, run)["swarm"]
        assert not accepted["synthesis_unlocked"] and not accepted["synthesis_ready"]
        assert accepted["synthesis"] is None
        assert len(accepted["accepted_step_ids"]) == i + 1
    assert accepted["phase"] == "succeeded"
    assert not store.wake_candidates()


@pytest.mark.parametrize(
    "case",
    [
        "too_few",
        "too_many",
        "same_agent",
        "serial",
        "missing_edge",
        "optional",
        "role",
        "order",
        "pin",
        "unknown_field",
    ],
)
def test_invalid_swarm_cannot_be_approved_or_silently_become_manual(store, case):
    workers, options = team(store, {"too_few": 1, "too_many": 6}.get(case, 2))
    steps, layout = options["steps"], options["swarm"]
    if case == "same_agent":
        steps[-1]["agent_id"] = workers[0]
    if case == "serial":
        steps[1]["depends_on"] = ["member_1"]
    if case == "missing_edge":
        steps[-1]["depends_on"] = ["member_1"]
    if case == "optional":
        steps[1]["required"] = False
    if case == "role":
        layout["synthesis"]["role"] = "research"
    if case == "order":
        layout["members"].reverse()
    if case == "pin":
        layout["members"][0]["pinned"] = 1
    if case == "unknown_field":
        layout["members"][0]["prompt"] = "extra"
    with pytest.raises(OrchestrationError):
        task(store, workers[0], **options)
    assert not store.list_tasks("alice")
    assert not store.db.scalar("SELECT count(*) FROM orchestration_events")


def test_only_authorized_viewers_get_their_own_actions(store, versions):
    (a, b, final), options = team(store)
    private = task(store, a, **options)
    for actor in ("owner", "viewer", "bob"):
        assert not store.list_tasks(actor, summary=True)
        with pytest.raises(OrchestrationNotFound):
            store.get_task(private["id"], actor)
    shared = task(store, a, request_id="shared", visibility="space", **options)
    viewer = view(store, shared, "viewer")
    assert all(s["next_action"] == "wait" for s in viewer["members"])
    with pytest.raises(OrchestrationAccessDenied):
        approve(store, shared, "viewer")
    approve(store, shared, "owner")
    left, right = [store.claim(worker, "one")["attempt"] for worker in (a, b)]
    ask(store, left)
    report(store, right)
    owner = view(store, shared, "owner")
    assert [s["next_action"] for s in owner["members"]] == ["answer", "review_result"]
    assert owner["members"][0]["question_ids"] == ["choice"]
    observer = view(store, shared, "viewer")
    assert [s["next_action"] for s in observer["members"]] == ["wait", "view_evidence"]
    assert not observer["members"][0]["question_ids"]
    versions["owner"] += 1
    assert view(store, shared)["phase"] == "revoked"
    assert not store.claim(final, "never")["attempt"]
    assert not store.reserve_wake(final, shared["id"])
    with pytest.raises(OrchestrationConflict):
        accept(store, shared, right)


def test_unlocked_synthesis_waits_for_other_execution_without_disclosing_it(store):
    (a, b, final), options = team(store)
    plan = approve(store, task(store, a, **options))
    other = approve(store, task(store, final, request_id="unrelated", title="Separate task"))
    elsewhere = store.claim(final, "other")["attempt"]
    for worker in (a, b):
        run = store.claim(worker, "work")["attempt"]
        report(store, run)
        accept(store, plan, run)
    board = view(store, plan)
    assert board["phase"] == "synthesis" and board["synthesis_unlocked"]
    assert not board["synthesis_ready"] and board["blocked_reason"] == "agent_busy"
    assert board["synthesis"]["waiting_for"] == "availability"
    assert other["id"] not in canonical(board) and elsewhere["id"] not in canonical(board)
    assert not store.claim(final, "new")["attempt"] and not store.wake_candidates()
    assert not store.reserve_wake(final, plan["id"])
    report(store, elsewhere)
    assert view(store, plan)["synthesis_ready"]
    assert store.claim(final, "new")["attempt"]["task_id"] == plan["id"]


@pytest.mark.parametrize(
    "missing", ["member_1", "member_2", "synthesis", "changed_edges", "swap_agents"]
)
@pytest.mark.parametrize("approved", [True, False])
def test_an_incomplete_plan_cannot_release_work_or_break_the_list(store, missing, approved):
    (a, b, final), options = team(store)
    plan = task(store, a, **options)
    if approved:
        approve(store, plan)
    healthy = approve(store, task(store, final, request_id="intact"))
    if missing == "changed_edges":
        store.db.execute(
            "UPDATE orchestration_steps SET depends_on='[]' WHERE task_id=? AND id='synthesis'",
            (plan["id"],),
        )
    elif missing == "swap_agents":
        store.db.execute(
            "UPDATE orchestration_steps SET agent_id=CASE agent_id WHEN ? THEN ? ELSE ? END WHERE task_id=? AND id!='synthesis'",
            (a, b, a, plan["id"]),
        )
    else:
        store.db.execute(
            "DELETE FROM orchestration_steps WHERE task_id=? AND id=?", (plan["id"], missing)
        )
    for summary in (True, False):
        tasks = {r["id"]: r for r in store.list_tasks("alice", summary=summary)}
        broken = tasks[plan["id"]]
        assert not broken["can_approve"]
        assert broken["swarm"]["blocked_reason"] == "incomplete_plan"
        assert broken["swarm"]["phase"] == "blocked"
        assert not broken["swarm"]["synthesis_unlocked"] and not broken["swarm"]["synthesis_ready"]
        assert tasks[healthy["id"]]["state"] == "queued"
    with pytest.raises(OrchestrationConflict):
        approve(store, plan)
    for worker in (a, b, final):
        assert not store.claim(worker, "blocked", task_id=plan["id"])["attempt"]
        assert not store.reserve_wake(worker, plan["id"])
    assert [r["task_id"] for r in store.wake_candidates()] == [healthy["id"]]
    assert store.claim(final, "new")["attempt"]["task_id"] == healthy["id"]


@pytest.mark.parametrize("stop", ["rejected", "lost", "cancelled", "expired", "rotated"])
def test_each_failure_path_keeps_evidence_and_fences_fan_in(store, clock, stop):
    (a, b, final), options = team(store)
    plan = approve(store, task(store, a, **options, deadline_at=clock.now() + 60))
    left = store.claim(a, "first")["attempt"]
    right = store.claim(b, "second", lease_seconds=5)["attempt"]
    report(store, left)
    accept(store, plan, left)
    if stop == "rejected":
        report(store, right, outcome="failed")
        assert view(store, plan)["blocked_reason"] == "member_failed"
        with pytest.raises(OrchestrationConflict):
            accept(store, plan, right)
        store.reject_result(
            plan["id"],
            "member_2",
            "alice",
            attempt_id=right["id"],
            revision=1,
            plan_hash=plan["plan_hash"],
        )
    if stop == "lost":
        clock.advance(5)
        assert not report(store, right)["result_eligible"]
    if stop == "cancelled":
        store.cancel_task(plan["id"], "alice")
        report(store, right, outcome="cancelled")
    if stop == "expired":
        report(store, right)
        clock.set(plan["deadline_at"])
    if stop == "rotated":
        store.rotate_agent_token(b, "alice")
    board = view(store, plan)
    assert board["accepted_step_ids"] == ["member_1"]
    assert (
        board["blocked_reason"]
        == {
            "rejected": "member_failed",
            "lost": "execution_risk",
            "cancelled": "cancel_requested",
            "expired": "expired",
            "rotated": "revoked",
        }[stop]
    )
    assert not board["synthesis_ready"] and not board["synthesis_unlocked"]
    assert not store.claim(final, "never")["attempt"]
    assert not store.wake_candidates() and not store.reserve_wake(final, plan["id"])
    assert store.db.scalar("SELECT count(*) FROM orchestration_attempts") == 2


@pytest.fixture
def active_team(make_app):
    app = make_app()
    app.threads.follow()
    store = app.orchestration
    (a, b, _), options = team(store, actor="owner")
    plan = approve(store, task(store, a, actor_id="owner", **options), "owner")
    runs = [store.claim(worker, "work", lease_seconds=3600)["attempt"] for worker in (a, b)]
    return app, plan, runs


def review(store, plan, run, *, reject=False):
    method = store.reject_result if reject else store.accept_result
    return method(
        plan["id"],
        run["step_id"],
        "owner",
        attempt_id=run["id"],
        revision=1,
        plan_hash=plan["plan_hash"],
    )


def test_simultaneous_questions_keep_the_right_name_text_and_reminder(active_team, clock):
    app, plan, (left, right) = active_team
    store = app.orchestration
    ask(store, left, "z")
    ask(store, right, "a")
    assert app.threads.follow() == 2
    first, second = [m["text"] for m in said(app)]
    assert "第 1 步" in first and "Question from member_1" in first
    assert "第 2 步" in second and "Question from member_2" in second
    assert "直接回我" not in first + second
    clock.advance(46 * 60)
    for n, key in enumerate(["z", "a"], 1):
        [line] = app.threads.digest("owner")
        assert f"第 {n} 步" in line and f"question_id={key}" in line
        assert f"Question from member_{n}" in line
        assert app.threads.patrol() == 1 and app.threads.patrol() == 0
        assert f"第 {n} 步" in said(app)[-1]["text"]
        store.answer_question(plan["id"], key, "owner", answer=f"For {n}")
    assert "等你回答" not in "".join(app.threads.digest("owner"))
    assert app.threads.follow() == 0
    assert len([p for p in app.vault.entries() if p.startswith("raw/agents/")]) == 2


@pytest.mark.parametrize("failed", [True, False])
def test_same_name_receipts_have_independent_notices_and_durable_copies(active_team, clock, failed):
    app, plan, runs = active_team
    store = app.orchestration
    for n, run in enumerate(runs, 1):
        store.report_result(
            run["id"],
            run["agent_id"],
            **credentials(run),
            text=f"Receipt {n}",
            outcome="failed" if failed else "succeeded",
        )
    assert app.threads.follow() == 2
    assert app.threads.follow() == 0
    for n, message in enumerate(said(app), 1):
        text = message["text"]
        assert f"第 {n} 步" in text and f"Receipt {n}" in text
        assert "就算完成" not in text
    assert len([p for p in app.vault.entries() if p.startswith("raw/agents/")]) == 2
    clock.advance(46 * 60)
    if failed:
        assert "处理失败回报" in app.threads.digest("owner")[0]
        assert app.threads.patrol() == 1 and "验收" not in said(app)[-1]["text"]
        review(store, plan, runs[0], reject=True)
        assert app.threads.follow() == 0 and app.threads.patrol() == 0
        assert len(said(app)) == 3
    else:
        for run in runs:
            assert app.threads.patrol() == 1 and app.threads.patrol() == 0
            review(store, plan, run)
        assert not app.threads.patrol() and not app.threads.follow()
        assert view(store, plan, "owner")["synthesis_ready"]


def test_follow_ignores_a_reviewed_sibling_and_closed_questions(active_team):
    app, plan, (left, right) = active_team
    store = app.orchestration
    ask(store, right)
    report(store, left)
    review(store, plan, left)
    report(store, right)
    assert app.threads.follow() == 1
    [notice] = said(app)
    assert "第 2 步" in notice["text"] and "Question" not in notice["text"]
    assert "第 2 步" in app.threads.digest("owner")[0]
    assert not app.threads.follow()


@pytest.mark.parametrize("marked", [True, False])
def test_reported_failure_holds_only_new_swarm_admissions(store, marked):
    (left, right, rest, woken, final), options = team(store, 4)
    if not marked:
        options.pop("swarm")
    plan = approve(store, task(store, left, **options))
    running = store.claim(left, "one")["attempt"]
    failed = store.claim(right, "failure")["attempt"]
    wake = store.reserve_wake(woken, plan["id"])
    assert wake
    store.finish_wake(wake["id"], outcome="sent")
    report(store, failed, outcome="failed")
    assert store.claim(left, "one")["attempt"]["id"] == running["id"]
    assert store.claim(right, "failure")["attempt"]["id"] == failed["id"]
    assert not store.claim(final, "never")["attempt"]
    if not marked:
        assert [c["agent_id"] for c in store.wake_candidates()] == [rest]
        assert store.claim(woken, "prior-wake")["attempt"]
        return
    assert not store.wake_candidates()
    assert not store.reserve_wake(rest, plan["id"])
    assert not store.claim(rest, "hold")["attempt"]
    assert not store.claim(woken, "prior-wake")["attempt"]
    report(store, running)
    snapshot = store.get_task(plan["id"], "alice")
    assert snapshot["delivery"]["step_id"] == "member_2"
    assert snapshot["steps"][0]["can_accept"] and not snapshot["steps"][1]["can_accept"]
    assert snapshot["steps"][1]["can_reject"]
    assert snapshot["swarm"]["members"][2]["waiting_for"] == "acceptance"
    assert snapshot["swarm"]["members"][3]["waiting_for"] == "verification"
    assert snapshot["swarm"]["members"][3]["next_action"] == "verify_wake"
    assert snapshot["wakes"][0]["can_confirm_stopped"]
    assert len(snapshot["delivery"]["evidence"]) == 2
    accept(store, plan, running)
    assert not store.claim(final, "still-fenced")["attempt"]
    assert not store.claim(rest, "still-held")["attempt"]
    assert not store.wake_candidates()
    stopped = store.confirm_wake_stopped(plan["id"], wake["id"], "alice", note="Stopped in test")
    assert stopped["wakes"][0]["state"] == "stopped"
    assert len(stopped["delivery"]["evidence"]) == 2


def test_patrol_targets_the_failed_seat_and_rechecks_same_second_events(
    active_team, clock, monkeypatch
):
    app, plan, (left, right) = active_team
    store = app.orchestration
    report(store, left)
    report(store, right, outcome="failed")
    [card] = app.threads.decorate(store.list_tasks("owner", summary=True))
    assert card["thread"]["label"] == "等你处理失败回报"
    assert card["delivery"]["step_id"] == "member_2"
    [line] = app.threads.digest("owner")
    assert "第 2 步" in line and "等你处理失败回报" in line
    clock.advance(46 * 60)
    original = app.threads._owned_tasks

    def reviewed_during_patrol(keys):
        review(store, plan, right, reject=True)
        return original(keys)

    monkeypatch.setattr(app.threads, "_owned_tasks", reviewed_during_patrol)
    assert app.threads.patrol() == 0 and not said(app)


def test_answer_during_a_patrol_does_not_nudge_the_wrong_sibling(active_team, clock, monkeypatch):
    app, plan, (left, right) = active_team
    store = app.orchestration
    ask(store, left, "first")
    ask(store, right, "second")
    clock.advance(46 * 60)
    original = app.threads._owned_tasks

    def answer_during_patrol(keys):
        store.answer_question(plan["id"], "first", "owner", answer="First")
        return original(keys)

    with monkeypatch.context() as patch:
        patch.setattr(app.threads, "_owned_tasks", answer_during_patrol)
        assert app.threads.patrol() == 0
    assert app.threads.patrol() == 1
    [notice] = said(app)
    assert "第 2 步" in notice["text"]


def test_patrol_does_not_call_a_busy_synthesis_agent_offline(active_team, clock):
    app, plan, runs = active_team
    store = app.orchestration
    final = plan["swarm"]["synthesis"]["agent_id"]
    other = approve(
        store,
        task(store, final, actor_id="owner", title="Unrelated work", request_id="other"),
        "owner",
    )
    store.claim(final, "busy", lease_seconds=3600)
    app.threads.snooze(other["id"], hours=2)
    for run in runs:
        report(store, run)
        review(store, plan, run)
    clock.advance(31 * 60)
    [line] = [line for line in app.threads.digest("owner") if plan["id"] in line]
    assert "等汇总助手空闲" in line and other["id"] not in line
    assert app.threads.patrol() == 0 and not said(app)


@pytest.mark.parametrize("damage", ["generation", "eligibility", "reported_late", "cross_step"])
def test_synthesis_download_rechecks_the_current_direct_receipts(store, damage):
    (a, b, final), options = team(store)
    plan = approve(store, task(store, a, **options))
    left, right = [store.claim(worker, "work")["attempt"] for worker in (a, b)]
    report(store, left, artifacts=[{"artifact_id": "input-a"}])
    assert not store.allowed_artifact(right["id"], b, "input-a")
    accept(store, plan, left)
    assert not store.allowed_artifact(right["id"], b, "input-a")
    report(store, right, artifacts=[{"id": "input-b"}])
    accept(store, plan, right)
    run = store.claim(final, "join")["attempt"]
    assert store.allowed_artifact(run["id"], final, "input-a")
    assert store.allowed_artifact(run["id"], final, "input-b")
    if damage == "generation":
        store.db.execute(
            "UPDATE orchestration_attempts SET generation=generation+1 WHERE id=?", (left["id"],)
        )
    if damage == "eligibility":
        store.db.execute(
            "UPDATE orchestration_attempts SET result_eligible=0 WHERE id=?", (left["id"],)
        )
    if damage == "reported_late":
        store.db.execute(
            "UPDATE orchestration_attempts SET result_received_at=lease_expires_at WHERE id=?",
            (left["id"],),
        )
    if damage == "cross_step":
        store.db.execute(
            "UPDATE orchestration_steps SET current_attempt=? WHERE task_id=? AND id='member_1'",
            (right["id"], plan["id"]),
        )
    assert not store.allowed_artifact(run["id"], final, "input-a")
    assert not store.allowed_artifact(run["id"], final, "input-b")
    assert not view(store, plan)["synthesis_unlocked"]
    with pytest.raises(OrchestrationConflict):
        store.claim(final, "join")


@pytest.mark.parametrize("raw", ["null", "broken", "[[]]", '{"dep":2}'])
def test_malformed_dependencies_cannot_break_other_swarms(store, raw):
    (a, b, final), options = team(store)
    broken = approve(store, task(store, a, **options))
    good = approve(store, task(store, a, **options, request_id="good"))
    store.db.execute(
        "UPDATE orchestration_steps SET depends_on=? WHERE task_id=? AND id='member_2'",
        (raw, broken["id"]),
    )
    assert view(store, broken)["blocked_reason"] == "incomplete_plan"
    assert len(store.list_tasks("alice", summary=True)) == 2
    assert store.claim(a, "new")["attempt"]["task_id"] == good["id"]
    [candidate] = store.wake_candidates()
    assert (candidate["task_id"], candidate["agent_id"]) == (good["id"], b)
    assert not store.claim(final, "never")["attempt"]


def test_replayed_creation_can_be_the_first_read_after_an_early_lease_loss(store, clock):
    (a, b, final), options = team(store)
    plan = approve(store, task(store, a, **options))
    store.claim(a, "lost", lease_seconds=5)
    report(store, store.claim(b, "reported")["attempt"])
    clock.advance(6)
    recovered = task(store, a, **options)
    assert recovered == store.get_task(plan["id"], "alice")
    assert recovered["delivery"]["next_action"] == "verify_execution"
    assert recovered["swarm"]["blocked_reason"] == "execution_risk"
    assert not recovered["can_accept"] and len(recovered["delivery"]["evidence"]) == 1
    assert not store.claim(final, "new")["attempt"]
    assert store.db.scalar("SELECT count(*) FROM orchestration_tasks") == 1
    assert store.db.scalar("SELECT count(*) FROM orchestration_wakes") == 0
