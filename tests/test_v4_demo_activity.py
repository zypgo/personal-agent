"""Synthetic activity snapshots retain ordering and bounds with batched event reads."""

from __future__ import annotations

from personal_agent.core.activity import activity_snapshot
from personal_agent.core.events import Kind, NewEvent


def _add(app, text):
    return app.inbox.add(
        NewEvent(source="web", kind=Kind.MESSAGE, session_key="main", payload={"text": text})
    ).id


def _run(app, ids):
    return app.runs.start(
        session_key="main", trigger="test_activity", profile="full", model="test", event_ids=ids
    )


def test_snapshots_use_a_single_batch_for_displayed_events_and_keep_queue_order(make_app):
    app = make_app()
    assert activity_snapshot(app)["items"] == []
    runs = [_run(app, [_add(app, f"task {n}")]) for n in range(60)]
    app.db.execute("UPDATE events SET status='done'")
    first = _add(app, "first queued")
    app.clock.advance(1)
    second = _add(app, "next queued")
    read_counts = []
    app.db._conn.set_trace_callback(lambda sql: read_counts.append(sql.split()[0]))
    try:
        result = activity_snapshot(app, 500)
    finally:
        app.db._conn.set_trace_callback(None)
    assert result["queue"] == {"pending": 2, "leased": 0, "dead": 0}
    assert [item["id"] for item in result["items"]] == [
        f"event:{second}",
        f"event:{first}",
        *runs[-1:-49:-1],
    ]
    assert read_counts == ["SELECT"] * 4


def test_snapshot_preserves_id_order_overlap_and_per_run_bound(make_app):
    app = make_app()
    ids = [_add(app, f"event {i}") for i in range(202)]
    app.db.execute("UPDATE events SET status='done'")
    app.db.execute("UPDATE events SET attempts=9 WHERE id=?", (ids[0],))
    app.db.execute("UPDATE events SET attempts=3 WHERE id=?", (ids[2],))
    _run(app, [ids[1]])
    overlap = _run(app, [ids[1], ids[0], ids[1]])
    latest = _run(app, [*reversed(ids[1:201]), ids[0]])
    missing = _run(app, [9999])
    none = _run(app, [])
    items = activity_snapshot(app)["items"]
    assert [item["id"] for item in items] == [none, missing, latest, overlap]
    assert [item["title"] for item in items] == [
        "test activity",
        "test activity",
        "event 1",
        "event 0",
    ]
    assert [item["attempts"] for item in items] == [1, 1, 3, 9]
