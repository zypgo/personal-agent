"""Queue-wide checks for parallel plans sharing a single synthesis connection."""

from __future__ import annotations

from personal_agent.orchestration.store import OrchestrationStore
from test_swarm_verification import revision, step


def _queue(db, clock):
    store = OrchestrationStore(db, clock)
    worker = store.create_agent("author", name="Worker", kind="muse")["agent"]["id"]
    final = store.create_agent("author", name="Final", kind="grok", wake_mode="grok_routine")[
        "agent"
    ]["id"]

    def put(index, blocked=True):
        clock.advance(0.01)
        steps = [step("synthesis", final)]
        if blocked:
            steps = [step("member_1", worker), step("synthesis", final, ["member_1"])]
        task = store.create_task("author", request_id=f"sample-{index}", title="Plan", steps=steps)
        return store.approve_task(task["id"], "author", **revision(task))

    return store, final, put


def _idle_reads(store, final):
    count = 0

    def trace(_sql):
        nonlocal count
        count += 1

    db = store.db
    before = db._conn.total_changes
    db._conn.set_trace_callback(trace)
    try:
        assert store.claim(final, "blocked")["attempt"] is None
        assert not store.wake_candidates(kind="grok", wake_mode="grok_routine", limit=10)
    finally:
        db._conn.set_trace_callback(None)
    assert db._conn.total_changes == before
    return count


def test_blocked_queue_costs_a_batch_and_keeps_first_ready_order(db, clock):
    store, final, put = _queue(db, clock)
    put(0)
    small = _idle_reads(store, final)
    for index in range(1, 32):
        put(index)
    assert _idle_reads(store, final) <= small + 4

    first, second = put(32, blocked=False), put(33, blocked=False)
    choices = store.wake_candidates(kind="grok", wake_mode="grok_routine")
    assert [item["task_id"] for item in choices] == [first["id"]]
    run = store.claim(final, "one")["attempt"]
    assert run["task_id"] == first["id"]
    assert store.claim(final, "two", task_id=second["id"])["attempt"] is None
    assert not store.wake_candidates(kind="grok")


def test_one_missing_predecessor_cannot_unlock_or_starve_another_plan(db, clock):
    store, final, put = _queue(db, clock)
    old = put(0)
    # Simulate a historical row whose referenced predecessor is missing. The normal
    # create API rejects a dangling dependency. Only the temporary fixture is changed.
    db.execute("DELETE FROM orchestration_steps WHERE task_id=? AND id='member_1'", (old["id"],))
    ready = put(1, blocked=False)
    assert [row["task_id"] for row in store.wake_candidates()] == [ready["id"]]
    assert store.claim(final, "missing", task_id=old["id"])["attempt"] is None
    assert not store.reserve_wake(final, old["id"])

    # A candidate read never grants the worker the right to execute after rotation.
    store.rotate_agent_token(final, "author")
    assert store.claim(final, "rotated")["attempt"] is None
    assert not store.reserve_wake(final, ready["id"])
    assert db.scalar("SELECT count(*) FROM orchestration_attempts") == 0
    assert db.scalar("SELECT count(*) FROM orchestration_wakes") == 0
