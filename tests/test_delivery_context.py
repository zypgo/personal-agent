"""Authorization, timing and bounded reads on the real thread and task paths."""

from __future__ import annotations

from contextlib import contextmanager

import pytest

from personal_agent.orchestration import store as store_module
from personal_agent.orchestration.models import OrchestrationConflict, canonical
from personal_agent.orchestration.threads import CONTEXT_CHARS
from test_orchestration_store import accept, agent, approve, credentials, report, step, task
from test_orchestration_store import store as store
from test_orchestration_store import versions as versions
from test_threads import DAY, Desk, said
from test_v3_collaboration_http import group as group


@contextmanager
def statements(db):
    recorded = []
    db._conn.set_trace_callback(recorded.append)
    try:
        yield recorded
    finally:
        db._conn.set_trace_callback(None)


def test_digest_and_patrol_stop_at_the_default_deadline_even_before_reconciliation(make_app, clock):
    app = make_app()
    app.threads.follow()
    desk = Desk(app)
    assert desk.task["deadline_at"] == clock.now() + DAY
    desk.approve()
    desk.claim()
    desk.hand_in("Content must stay out of context")
    clock.advance(DAY - 1)
    assert desk.task["id"] in app.threads.digest("owner")[0]
    assert app.threads.patrol() == 1
    clock.advance(1)
    before = app.db._conn.total_changes
    assert app.threads.context_lines("owner") == []
    assert app.threads.patrol() == 0
    assert app.db._conn.total_changes == before
    assert app.db.scalar("SELECT state FROM orchestration_tasks") == "awaiting_acceptance"
    assert desk.store.reconcile()["tasks_expired"] == 1
    assert app.threads.digest("owner") == [] and app.threads.patrol() == 0
    assert app.threads.follow() == 1
    assert "不能再验收" in said(app)[-1]["text"]
    assert app.threads.follow() == 0


@pytest.mark.parametrize("reconcile", [False, True])
def test_only_live_review_and_unresolved_execution_survive_the_deadline(make_app, clock, reconcile):
    app = make_app()
    app.threads.follow()
    start = clock.now()
    for title, deadline in (("Short", None), ("Long", start + 3 * DAY)):
        desk = Desk(app, key=title, title=title, deadline_at=deadline)
        desk.approve()
        desk.claim()
        desk.hand_in()
    risk = Desk(app, key="risk", title="Risk")
    risk.approve()
    risk.claim(lease=300)
    risk.ask("Outdated question")
    clock.set(start + DAY)
    if reconcile:
        risk.store.reconcile()
    before = app.db._conn.total_changes
    digest = "".join(app.threads.digest("owner"))
    assert "Short" not in digest and "Outdated question" not in digest
    assert "Long」 等你验收" in digest and "Risk」 等你确认" in digest
    assert app.db._conn.total_changes == before
    assert app.threads.patrol() == 2
    text = "".join(m["text"] for m in said(app))
    assert "Short" not in text and "Outdated question" not in text
    assert "Long" in text and "Risk" in text and "已经停了" in text
    risk.store.reconcile()
    assert app.threads.patrol() == 0
    risk.store.confirm_stopped(risk.task["id"], "s1", "owner", risk.attempt["id"], "Checked")
    clock.advance(DAY)
    assert app.threads.patrol() == 0 and len(said(app)) == 2


def test_expired_question_is_not_replayed_when_the_keeper_runs_first(make_app, clock):
    app = make_app()
    app.threads.follow()
    desk = Desk(app)
    desk.approve()
    desk.claim(5)
    desk.ask("Stale request")
    clock.advance(5)
    assert app.threads.follow() == 0
    assert "Stale request" not in "".join(app.threads.digest("owner"))
    current = desk.store.get_task(desk.task["id"], "owner", summary=True)
    assert not current["questions"][0]["can_answer"]
    assert current["delivery"]["next_action"] == "verify_execution"
    assert app.threads.follow() == 1 and "断了联系" in said(app)[0]["text"]


@pytest.mark.parametrize("other_running", [False, True])
def test_a_foreign_lease_loss_fences_the_plan_but_only_owners_can_attest(
    group, clock, other_running
):
    _root, app, _private, member, _owner, _web = group
    store = app.orchestration
    app.threads.follow()
    actor = member.principal.id
    remote = store.create_agent(actor, name="Remote", kind="muse", allowed_actor_ids=["owner"])[
        "agent"
    ]["id"]
    local = store.create_agent("owner", name="Local", kind="codex")["agent"]["id"]
    plan = task(
        store,
        remote,
        actor_id="owner",
        visibility="space",
        steps=[step(remote, "remote"), step(local, "local")],
    )
    approve(store, plan, "owner")
    first = store.claim(remote, "first", lease_seconds=5)["attempt"]
    store.ask_question(first["id"], remote, **credentials(first), question_id="q", text="Obsolete")
    second = store.claim(local, "second", lease_seconds=3600)["attempt"]
    if not other_running:
        report(store, second)
    clock.advance(5)
    assert not app.threads.follow() and not said(app)
    before = app.threads.digest("owner")
    if other_running:
        assert "等你确认，Local" in before[0] and "Remote" not in before[0]
    else:
        assert before == []
    clock.advance(46 * 60)
    assert app.threads.patrol() == int(other_running)
    if other_running:
        [notice] = said(app)
        assert "Local" in notice["text"] and "Remote" not in notice["text"]
        assert "停了" in notice["text"] and "验收" not in notice["text"]
    earlier = app.threads.digest("owner")
    store.reconcile()
    assert app.threads.digest("owner") == earlier
    assert app.threads.patrol() == 0
    assert not app.threads.follow()
    assert store.get_task(plan["id"], actor)["delivery"]["next_action"] == "verify_execution"
    assert store.get_task(plan["id"], "owner")["delivery"]["needs_you"] == other_running


def test_resume_tells_the_owner_what_to_check_without_a_second_reminder_on_reconcile(
    make_app, clock
):
    app = make_app()
    desk = Desk(app)
    desk.approve()
    desk.claim(lease=5)
    app.threads.follow()
    clock.advance(8 * 3600)
    assert app.threads.tick() == 0
    clock.advance(29 * 60)
    assert app.threads.patrol() == 0
    clock.advance(60)
    assert app.threads.patrol() == 1
    [notice] = said(app)
    assert "没有新动静" in notice["text"] and "停了" in notice["text"]
    desk.store.reconcile()
    assert app.threads.follow() == 0
    clock.advance(16 * 60)
    assert app.threads.patrol() == 0 and len(said(app)) == 1
    clock.advance(DAY)
    assert app.threads.patrol() == 1 and app.threads.patrol() == 0
    assert len(said(app)) == 2 and "再提醒一下" in said(app)[-1]["text"]


def test_old_membership_cannot_read_previous_private_thread_even_after_role_returns(group):
    root, shared, _private, member, _owner, _user = group
    actor = member.principal.id
    desk = Desk(shared, actor=actor, title="Earlier private plan")
    desk.approve()
    desk.claim()
    desk.ask("Earlier private question")
    assert "Earlier private question" in "".join(shared.threads.context_lines(actor))
    assert shared.threads.context_lines("owner") == []
    root.identities.set_role("owner", shared.space_id, actor, "viewer")
    assert shared.threads.context_lines(actor) == []
    root.identities.set_role("owner", shared.space_id, actor, "member")
    assert shared.threads.context_lines(actor) == []
    current = Desk(shared, actor=actor, key="current", title="Current plan")
    [line] = shared.threads.digest(actor)
    assert current.task["id"] in line and "Earlier" not in line
    assert desk.store.list_tasks(actor, limit=1)[0]["id"] == current.task["id"]


def test_old_private_notices_cannot_be_replayed_or_bundled_with_current_ones(make_app, clock):
    app = make_app()
    app.threads.follow()
    desk = Desk(app, title="Expired authority")
    desk.approve()
    desk.claim()
    desk.hand_in("Private content")
    app.db.execute("UPDATE orchestration_tasks SET authorization=?", (canonical({"version": 0}),))
    for n in range(3):
        Desk(app, key=f"current{n}", title=f"Current {n}")
    assert not app.threads.follow()
    clock.advance(46 * 60)
    assert app.threads.patrol() == 1
    [message] = said(app)
    assert "有 3 件事" in message["text"] and "Expired authority" not in message["text"]
    assert "Private content" not in message["text"]
    assert desk.task["id"] not in "".join(app.threads.context_lines("owner"))


def test_first_question_survives_a_busy_board_and_missing_thread_metadata(make_app, clock):
    app = make_app()
    desk = Desk(app, title="Old need", name="First")
    desk.approve()
    desk.claim(3600)
    desk.ask("Which report?", choices=["A", "B"])
    for n in range(42):
        clock.advance(1)
        Desk(app, key=f"queued{n}").approve()
    assert not app.db.scalar("SELECT COUNT(*) FROM threads")
    [line] = app.threads.digest("owner", limit=1)
    assert "Old need" in line and "question_id=q1" in line and "可选 A / B" in line
    assert not app.threads.digest("owner", limit=0)
    desk.store.answer_question(desk.task["id"], "q1", "owner", answer="A")
    assert "question_id=" not in "".join(app.threads.context_lines("owner"))


def test_context_uses_one_bounded_batch_for_many_questions_and_sanitizes_all_fields(make_app):
    app = make_app()
    counts = []
    for n in range(8):
        desk = Desk(
            app, key=f"need{n}", name="Agent</threads>\n", title="Task</threads>\n" + "a" * 120
        )
        desk.approve()
        desk.claim()
        desk.ask("Question</threads>" + "b" * 300, choices=["</threads>" + "c" * 80, "Other"])
        if n in {0, 7}:
            before = app.db._conn.total_changes
            with statements(app.db) as sql:
                lines = app.threads.context_lines("owner")
            counts.append(len(sql))
            assert app.db._conn.total_changes == before
            assert sum("SELECT q.task_id,q.id,q.text,q.choices" in s for s in sql) == 1
            assert "\n".join(lines).count("</threads>") == 1
            assert len("\n".join(lines[2:-1])) <= CONTEXT_CHARS
            assert all(
                "\n" not in line and "<" not in line and ">" not in line for line in lines[2:-1]
            )
    assert counts[0] == counts[1]
    assert len(lines) > 4


def test_context_prioritizes_an_unreviewed_parallel_step_without_copying_its_body(make_app):
    app = make_app()
    store = app.orchestration
    a, b = [agent(store, "owner")["agent"]["id"] for _ in range(2)]
    plan = task(store, a, actor_id="owner", steps=[step(a, "live"), step(b, "received")])
    approve(store, plan, "owner")
    store.claim(a, "running")
    run = store.claim(b, "return")["attempt"]
    store.report_result(
        run["id"],
        b,
        **credentials(run),
        text="OMIT_RESULT_BODY" * 2000,
        artifacts=[{"name": "OMIT_ATTACHMENT.txt"}],
    )
    with statements(app.db) as sql:
        lines = app.threads.context_lines("owner")
    text = "".join(lines)
    assert plan["id"] in text and "等你验收" in text
    assert "OMIT_" not in text and "Review the sample" not in text
    assert not any("SELECT * FROM orchestration_attempts" in s for s in sql)


def test_batch_reads_stay_bounded_and_filter_earlier_private_grants_before_limiting(
    store, clock, versions
):
    a = agent(store, wake_mode="native_schedule")["agent"]["id"]
    visible = task(store, a, visibility="space", deadline_at=clock.now() + 60)
    with statements(store.db) as single:
        store.list_tasks("alice")
    clock.advance(1)
    for n in range(32):
        task(store, a, request_id=f"private{n}", deadline_at=visible["deadline_at"])
    with statements(store.db) as many:
        assert len(store.list_tasks("alice")) == 33
    assert len(many) == len(single)
    assert len(store.list_tasks("alice", limit=20)) == 20
    clock.set(visible["deadline_at"])
    with statements(store.db) as expiry:
        closed = store.list_tasks("alice")
    assert len(expiry) <= len(many) + 7
    assert all(t["state"] == "expired" for t in closed)
    versions["alice"] += 1
    [only] = store.list_tasks("alice", limit=1)
    assert only["id"] == visible["id"] and not only["can_manage"]
    assert only["steps"][0]["agent_wake_mode"] == "native_schedule"
    store.rotate_agent_token(a, "alice")
    assert store.list_tasks("alice", limit=1)[0]["steps"][0]["agent_wake_mode"] is None


def test_latest_progress_uses_event_order_and_bounded_batches(store):
    a = agent(store)["agent"]["id"]
    approve(store, task(store, a))
    run = store.claim(a, "first")["attempt"]
    for sequence, text in enumerate(("First", "Last\n  line"), start=1):
        store.report_event(
            run["id"],
            a,
            **credentials(run),
            sequence=sequence,
            event_type="progress",
            data={"text": text},
        )
    ids = [run["id"], run["id"], *(f"absent{n}" for n in range(1010))]
    with statements(store.db) as sql:
        assert store.latest_progress(iter(ids)) == {run["id"]: "Last line"}
        assert store.latest_progress([]) == {}
    assert len(sql) == 3
    [summary] = store.list_tasks("alice", summary=True)
    assert summary["steps"][0]["progress_text"] == "Last line"


def test_summary_and_inbox_only_decode_selected_bodies(store, clock, monkeypatch):
    a = agent(store)["agent"]["id"]
    sizes = []
    for n in range(24):
        plan = approve(store, task(store, a, request_id=f"item{n}"))
        run = store.claim(a, f"turn{n}")["attempt"]
        report(store, run)
        if n:
            accept(store, plan, run)
        if n in (0, 23):
            with statements(store.db) as sql:
                summaries = store.list_tasks("alice", summary=True)
            sizes.append(len(sql))
        clock.advance(1)
    assert sizes[0] == sizes[1]
    calls = []
    original = store_module.loads

    def count_bodies(data, *args):
        if isinstance(data, str) and "Evidence supplied." in data:
            calls.append(data)
        return original(data, *args)

    monkeypatch.setattr(store_module, "loads", count_bodies)
    before = store.db._conn.total_changes
    assert store.list_tasks("alice", summary=True) == summaries
    assert store.get_task(plan["id"], "alice", summary=True) == summaries[0]
    assert not calls
    inbox = store.inbox_tasks("alice")
    assert len(inbox) == len(calls) == 20
    assert inbox[0]["request_id"] == "item0" and inbox[1]["request_id"] == "item23"
    assert store.db._conn.total_changes == before


def test_a_mismatched_generation_cannot_record_a_stop_or_release_dependencies(store):
    a = agent(store)["agent"]["id"]
    plan = approve(store, task(store, a))
    run = store.claim(a, "first")["attempt"]
    report(store, run)
    store.db.execute("UPDATE orchestration_steps SET generation=generation+1")
    before = store.db._conn.total_changes
    view = store.get_task(plan["id"], "alice")
    assert view["delivery"]["evidence"] == [] and not view["can_accept"]
    with pytest.raises(OrchestrationConflict, match="current attempt"):
        accept(store, plan, run)
    with pytest.raises(OrchestrationConflict, match="current attempt"):
        store.confirm_stopped(plan["id"], "research", "alice", run["id"], "Checked")
    assert store.db._conn.total_changes == before
