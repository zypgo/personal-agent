"""Independent offline checks across routing, durable receipts and viewer-specific evidence."""

from __future__ import annotations

import json
from contextlib import closing

import pytest

from personal_agent.db import open_database
from personal_agent.orchestration.models import (
    OrchestrationAccessDenied,
    OrchestrationConflict,
    OrchestrationNotFound,
)
from personal_agent.orchestration.store import OrchestrationStore
from personal_agent.tools.agents import (
    agent_task_status_tool,
    delegate_agents_tool,
    list_agents_tool,
)
from personal_agent.tools.base import ToolResult
from test_v4_agent_tools import context, invoke, shared_member


def revision(task):
    return {"revision": task["revision"], "plan_hash": task["plan_hash"]}


def submit(store, attempt, text, **fields):
    return store.report_result(
        attempt["id"],
        attempt["agent_id"],
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
        text=text,
        **fields,
    )


def step(name, agent="auto", dependencies=()):
    return {
        "id": name,
        "agent_id": agent,
        "prompt": f"Check the {name} sample.",
        "depends_on": list(dependencies),
        "acceptance": "Report the outcome.",
    }


@pytest.mark.parametrize(
    ("lease", "receipt_at", "expected_stage", "late"),
    [
        (10, 9, "acceptance_timeout", False),
        (10, 10, "execution_risk", True),
        (10, 60, "execution_risk", True),
        (60, 60, "execution_timeout", True),
    ],
)
def test_restart_at_lease_and_deadline_boundaries_never_releases_an_unreviewed_input(
    tmp_path, clock, lease, receipt_at, expected_stage, late
):
    path = tmp_path / "sample.sqlite"
    with closing(open_database(path)) as db:
        store = OrchestrationStore(db, clock)
        writer, reviewer = [
            store.create_agent("author", name=kind, kind=kind)["agent"]["id"]
            for kind in ("muse", "codex")
        ]
        task = store.create_task(
            "author",
            request_id="example",
            title="Draft and review",
            deadline_at=clock.now() + 60,
            steps=[step("draft", writer), step("review", reviewer, ["draft"])],
        )
        store.approve_task(task["id"], "author", **revision(task))
        attempt = store.claim(writer, "once", lease_seconds=lease)["attempt"]
        assert store.claim(writer, "once")["attempt"]["id"] == attempt["id"]
        clock.advance(receipt_at)
        result = submit(store, attempt, "Draft evidence")
        assert result["result_eligible"] is not late
        if not late:
            clock.advance(1)
            assert store.get_task(task["id"], "author")["can_accept"]
        assert store.claim(reviewer, "early")["attempt"] is None

    clock.set(task["deadline_at"])
    with closing(open_database(path)) as reopened:
        store = OrchestrationStore(reopened, clock)
        [view] = store.list_tasks("author")
        assert view["delivery"]["stage"] == expected_stage
        [ref] = view["delivery"]["evidence"]
        assert ref["late"] is late and ref["attempt_id"] == attempt["id"]
        assert not view["can_accept"] and not view["steps"][0]["can_reject"]
        events = store.events(task["id"], "author")
        for _ in range(2):
            assert submit(store, attempt, "Draft evidence")["result"] == result["result"]
            assert store.get_task(task["id"], "author") == view
            assert not store.wake_candidates()
            assert store.claim(reviewer, "after-restart")["attempt"] is None
        with pytest.raises(OrchestrationConflict):
            submit(store, attempt, "Replacement")
        with pytest.raises(OrchestrationConflict):
            store.accept_result(
                task["id"], "draft", "author", attempt_id=attempt["id"], **revision(task)
            )
        assert store.events(task["id"], "author") == events
        assert reopened.scalar("SELECT count(*) FROM orchestration_attempts") == 1
        assert reopened.scalar("SELECT count(*) FROM orchestration_wakes") == 0


async def test_same_work_key_in_two_spaces_never_resolves_a_foreign_receipt(make_app, clock):
    root = make_app()
    project, member = shared_member(root)
    constraints = {"task_kind": "research", "max_cost": "low", "require_recent": True}
    proposal = {
        **constraints,
        "steps": [step("research")],
        "title": "Review the example",
        "task_key": "same-key",
        "timeout_s": 60,
    }
    records = []
    for app in (root, project):
        store = app.orchestration
        rc = context(app, work="same-work")
        created = store.create_agent(
            "owner", name="Candidate", kind="muse", capabilities=["research", "cost:low"]
        )
        agent = created["agent"]["id"]
        store.hello(agent)
        preview = await invoke(list_agents_tool, rc, **constraints)
        assert json.loads(preview)["routing"]["steps"][0]["agent_id"] == agent
        clock.advance(120)
        refused = await invoke(delegate_agents_tool, rc, **proposal)
        assert refused.error and "no_recent_contact" in refused
        assert store.list_tasks("owner") == []
        store.hello(agent)
        saved = json.loads(await invoke(delegate_agents_tool, rc, **proposal))
        assert saved["approval_required"] and saved["routing"]["steps"][0]["agent_id"] == agent
        assert store.claim(agent, "before-approval")["attempt"] is None
        task = store.get_task(saved["task_id"], "owner")
        store.approve_task(task["id"], "owner", **revision(task))
        attempt = store.claim(agent, "same-claim")["attempt"]
        text = f"Evidence only in {app.space_id}"
        submit(store, attempt, text)
        retried = json.loads(await invoke(delegate_agents_tool, rc, **proposal))
        assert retried["task_id"] == task["id"] and not retried["approval_required"]
        assert app.db.scalar("SELECT count(*) FROM orchestration_tasks") == 1
        assert app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 1
        assert app.db.scalar("SELECT count(*) FROM orchestration_wakes") == 0
        records.append((rc, task["id"], attempt["id"], text))

    clock.advance(60)
    for index, (rc, task_id, attempt_id, text) in enumerate(records):
        other, foreign_id, foreign_attempt, foreign_text = records[1 - index]
        args = {"task_id": task_id, "step_id": "research", "attempt_id": attempt_id}
        summary = await invoke(agent_task_status_tool, rc, view="summary", task_id=task_id)
        assert json.loads(summary)["task"]["delivery"]["stage"] == "acceptance_timeout"
        assert text not in summary and foreign_id not in summary
        own = await invoke(agent_task_status_tool, rc, **args, view="evidence")
        assert own.untrusted and json.loads(own)["evidence"]["text"] == text
        assert foreign_text not in own
        for actor, query in (
            (other, args),
            (rc, {**args, "attempt_id": foreign_attempt}),
            (context(project, member), args),
        ):
            for view in ("summary", "evidence", "artifacts"):
                denied = await invoke(agent_task_status_tool, actor, **query, view=view)
                assert isinstance(denied, ToolResult) and denied.error
                assert text not in denied and foreign_text not in denied


def test_stop_receipt_for_private_work_cannot_affect_a_new_run_of_the_same_agent(make_app):
    project, member = shared_member(make_app())
    store = project.orchestration
    agent = store.create_agent(
        member, name="Shared helper", kind="muse", allowed_actor_ids=["owner"]
    )["agent"]["id"]

    def start(key):
        plan = store.create_task(
            "owner", request_id=key, title="Private example", steps=[step("draft", agent)]
        )
        store.approve_task(plan["id"], "owner", **revision(plan))
        return plan, store.claim(agent, key)["attempt"]

    task, older = start("original")
    submit(store, older, "Private result")
    store.accept_result(task["id"], "draft", "owner", attempt_id=older["id"], **revision(task))
    store.rotate_agent_token(agent, member)
    newer, live = start("newer")
    for method in (store.get_task, store.events):
        with pytest.raises(OrchestrationNotFound):
            method(task["id"], member)
    with pytest.raises(OrchestrationAccessDenied):
        store.confirm_stopped(task["id"], "draft", "owner", older["id"], "Checked")
    with pytest.raises(OrchestrationConflict):
        store.confirm_stopped(task["id"], "draft", member, live["id"], "Checked")
    for _ in range(2):
        stopped = store.confirm_stopped(task["id"], "draft", member, older["id"], "Checked")
        assert stopped["redacted"] and stopped["state"] == "accepted"
        assert "Private" not in json.dumps(stopped)
    assert store.stop_receipt(older["id"], agent)["agent_generation"] == older["agent_generation"]
    assert store.stop_receipt(live["id"], agent)["stopped_at"] is None
    assert store.get_task(newer["id"], "owner")["state"] == "running"
    assert store.routing_agents("owner")[0]["occupied"]
    assert store.claim(agent, "duplicate")["attempt"] is None
    old = store.get_task(task["id"], "owner")
    assert old["state"] == "succeeded" and not old["delivery"]["needs_you"]
    assert old["steps"][0]["attempt"]["result"]["text"] == "Private result"
    events = store.events(task["id"], "owner")["events"]
    assert sum(event["event_type"] == "attempt.stop_confirmed" for event in events) == 1


def test_unknown_wake_does_not_reopen_on_a_late_transport_acknowledgement(make_app, clock):
    project, member = shared_member(make_app())
    store = project.orchestration
    resource = store.create_agent(
        member, name="Connection", kind="muse", allowed_actor_ids=["owner"]
    )
    agent = resource["agent"]["id"]
    task = store.create_task(
        "owner",
        request_id="wake",
        title="Example",
        steps=[step("draft", agent)],
        deadline_at=clock.now() + 60,
        visibility="space",
    )
    store.approve_task(task["id"], "owner", **revision(task))
    wake = store.reserve_wake(agent, task["id"], timeout_seconds=10)
    clock.advance(10)
    for stage in ("unclaimed", "claim_timeout"):
        owner_view = store.get_task(task["id"], member)["delivery"]
        assert owner_view["stage"] == stage and owner_view["next_action"] == "verify_wake"
        assert owner_view["needs_you"] and not owner_view["evidence"]
        requester = store.get_task(task["id"], "owner")
        assert not requester["delivery"]["needs_you"]
        assert not requester["wakes"][0]["can_confirm_stopped"]
        assert store.reserve_wake(agent, task["id"]) is None
        assert not store.wake_candidates()
        clock.set(task["deadline_at"])
    with pytest.raises(OrchestrationAccessDenied):
        store.confirm_wake_stopped(task["id"], wake["id"], "owner", note="Checked")
    for _ in range(2):
        store.confirm_wake_stopped(task["id"], wake["id"], member, note="Checked")
    with pytest.raises(OrchestrationConflict):
        store.finish_wake(wake["id"], outcome="sent")
    assert not store.routing_agents("owner")[0]["wake_pending"]
    assert store.get_task(task["id"], member)["delivery"]["stage"] == "claim_timeout"
    assert store.claim(agent, "late")["attempt"] is None
    assert project.db.scalar("SELECT count(*) FROM orchestration_wakes") == 1
    events = store.events(task["id"], "owner")["events"]
    assert sum(event["event_type"] == "wake.stop_confirmed" for event in events) == 1


def test_batched_views_filter_old_private_grants_before_applying_the_limit(db, clock):
    versions = {"author": 1, "peer": 1}
    store = OrchestrationStore(
        db, clock, lambda actor: {"version": versions[actor]}, space_id="project"
    )
    agent = store.create_agent("peer", name="Helper", kind="codex", allowed_actor_ids=["author"])
    for index in range(64):
        clock.advance(1)
        visible = index < 24
        store.create_task(
            "peer" if visible else "author",
            request_id=f"sample-{index}",
            title="Shared" if visible else "Old private work",
            steps=[step("draft", agent["agent"]["id"])],
            visibility="space" if visible else "private",
        )
    versions["author"] += 1
    assert store.reconcile()["tasks_revoked"] == 40
    before = db._conn.total_changes
    counts = []
    kinds = []
    for limit in (1, 20, None):
        kinds.clear()
        db._conn.set_trace_callback(lambda sql: kinds.append(sql.split(None, 1)[0]))
        try:
            rows = store.list_tasks("author", limit=limit)
        finally:
            db._conn.set_trace_callback(None)
        counts.append(len(kinds))
        assert [r["request_id"] for r in rows] == [
            f"sample-{i}" for i in range(23, 23 - (limit or 24), -1)
        ]
        assert not any(row["can_manage"] or row["delivery"]["needs_you"] for row in rows)
        assert "Old private work" not in json.dumps(rows)
    assert len(set(counts)) == 1
    assert before == db._conn.total_changes


@pytest.mark.parametrize("read_on_loss", [False, True])
def test_parallel_leases_are_classified_by_time_even_if_the_first_read_is_late(
    db, clock, read_on_loss
):
    store = OrchestrationStore(db, clock)
    agents = [
        store.create_agent("author", name=kind, kind=kind)["agent"]["id"]
        for kind in ("muse", "codex", "grok")
    ]
    task = store.create_task(
        "author",
        request_id="parallel",
        title="Parallel sample",
        steps=[step(f"part-{i}", agent) for i, agent in enumerate(agents)],
        deadline_at=clock.now() + 60,
    )
    store.approve_task(task["id"], "author", **revision(task))
    for agent, lease in zip(agents, (10, 60, 120), strict=True):
        assert store.claim(agent, "once", lease_seconds=lease)["attempt"]
    clock.advance(10)
    if read_on_loss:
        assert store.list_tasks("author")[0]["delivery"]["stage"] == "execution_risk"
    clock.advance(50)
    view = store.get_task(task["id"], "author")
    assert view["state"] == "uncertain" and view["stop_reason"] == "lease_expired"
    assert [s["delivery_stage"] for s in view["steps"]] == [
        "execution_risk",
        "execution_timeout",
        "execution_timeout",
    ]
    assert view["delivery"]["next_action"] == "verify_execution"
    events = store.events(task["id"], "author")["events"]
    losses = [e for e in events if e["event_type"] == "attempt.uncertain"]
    assert len(losses) == 3
    assert {e["step_id"]: e["data"]["reason"] for e in losses} == {
        "part-0": "lease_expired",
        "part-1": "deadline_elapsed",
        "part-2": "deadline_elapsed",
    }
    before = db._conn.total_changes
    for _ in range(2):
        assert store.list_tasks("author") == [view]
        assert not store.wake_candidates()
        assert all(store.claim(agent, "retry")["attempt"] is None for agent in agents)
    assert db._conn.total_changes == before


@pytest.mark.parametrize("reconcile", [False, True])
def test_second_reminder_at_24h_excludes_only_the_expired_receipt(make_app, clock, reconcile):
    app = make_app()
    store = app.orchestration
    start = clock.now()
    app.threads.follow()
    for title, deadline in (("Short", None), ("Long", start + 3 * 86400)):
        agent = store.create_agent("owner", name=title, kind="muse")["agent"]["id"]
        task = store.create_task(
            "owner",
            request_id=title,
            title=title,
            steps=[step("draft", agent)],
            deadline_at=deadline,
        )
        assert task["deadline_at"] == (deadline or start + 86400)
        store.approve_task(task["id"], "owner", **revision(task))
        submit(store, store.claim(agent, "once")["attempt"], "Sample")
    app.threads.follow()
    clock.advance(46 * 60)
    assert app.threads.patrol() == 2
    clock.set(start + 86400 - 1)
    assert app.threads.patrol() == 0
    clock.advance(1)
    if reconcile:
        store.reconcile()
    last = app.db.scalar("SELECT max(id) FROM outbox")
    assert app.threads.patrol() == 1
    [message] = app.db.query("SELECT payload FROM outbox WHERE id>?", (last,))
    text = json.loads(message["payload"])["text"]
    assert "Long" in text and "Short" not in text
    assert app.threads.patrol() == 0
    assert not any(t["state"] == "succeeded" for t in store.list_tasks("owner"))


@pytest.mark.parametrize("reconcile", [False, True])
@pytest.mark.parametrize("parallel", [False, True])
def test_lost_lease_takes_priority_over_an_old_question_and_a_live_receipt(
    make_app, clock, reconcile, parallel
):
    app = make_app()
    store = app.orchestration
    app.threads.follow()
    agent = store.create_agent("owner", name="Question", kind="muse")["agent"]["id"]
    steps = [step("check", agent)]
    if parallel:
        writer = store.create_agent("owner", name="Draft", kind="codex")["agent"]["id"]
        steps.append(step("draft", writer))
    task = store.create_task("owner", request_id="example", title="Mixed work", steps=steps)
    store.approve_task(task["id"], "owner", **revision(task))
    attempt = store.claim(agent, "first", lease_seconds=5)["attempt"]
    store.ask_question(
        attempt["id"],
        agent,
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
        question_id="choice",
        text="Expired question",
    )
    if parallel:
        submit(store, store.claim(writer, "second")["attempt"], "Separate receipt")
    clock.advance(5)
    if reconcile:
        store.reconcile()
    # The keeper sees both old events for the first time at the instant of lease loss.
    app.threads.follow()
    for message in app.db.query("SELECT payload FROM outbox"):
        text = json.loads(message["payload"])["text"]
        assert "Expired question" not in text and "Separate receipt" not in text
        assert "验收" not in text
    last = app.db.scalar("SELECT coalesce(max(id), 0) FROM outbox")
    clock.advance(46 * 60 - 5)
    before = app.db._conn.total_changes
    [line] = app.threads.digest("owner")
    assert "等你确认" in line and "Expired question" not in line and "等你验收" not in line
    assert app.db._conn.total_changes == before
    assert app.threads.patrol() == 1
    [notice] = app.db.query("SELECT payload FROM outbox WHERE id>?", (last,))
    text = json.loads(notice["payload"])["text"]
    assert "停了" in text and "验收" not in text and "Expired question" not in text
    assert store.get_task(task["id"], "owner")["delivery"]["next_action"] == "verify_execution"
    assert app.threads.patrol() == 0
