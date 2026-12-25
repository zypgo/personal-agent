"""Measure the V4 task views without a service, disk database or external agent.

Run with PYTHONPATH=src .venv/bin/python scripts/benchmark_swarm.py. To measure
another revision, point PYTHONPATH at the src directory of its git archive.
CPU, allocation and SQLite tracing use separate passes over the same warm state.
"""

from __future__ import annotations

import gc
import json
import sqlite3
import sys
import tracemalloc
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from statistics import median
from time import process_time_ns
from types import SimpleNamespace
from typing import Any

from personal_agent.clock import ManualClock
from personal_agent.db import Database, open_database
from personal_agent.orchestration.store import OrchestrationStore
from personal_agent.orchestration.threads import ThreadKeeper

CASES = (
    "planned",
    "approval_timeout",
    "unclaimed",
    "claim_timeout",
    "wake_uncertain",
    "running",
    "waiting_input",
    "execution_risk",
    "execution_timeout",
    "awaiting_acceptance",
    "acceptance_timeout",
    "succeeded",
)
REPEATS = 11


def seed(store: OrchestrationStore, clock: ManualClock, groups: int) -> str:
    """Each group has 12 tasks, 23 steps and a mix of private and shared work."""
    reviewer = store.create_agent("author", name="Reviewer", kind="codex")["agent"]["id"]
    detail_id = ""
    for index, case in enumerate(CASES * groups):
        # Distinct timestamps make the order independent of the random opaque IDs.
        now = clock.advance(0.01)
        agent = store.create_agent("author", name=f"Helper {index}", kind="muse")["agent"]["id"]
        step = {"id": "draft", "agent_id": agent, "prompt": "Summarize the sample."}
        steps = [step]
        if case != "succeeded":
            steps.append({**step, "id": "review", "agent_id": reviewer, "depends_on": ["draft"]})
        plan = store.create_task(
            "author",
            request_id=f"sample-{index}",
            title=case,
            steps=steps,
            visibility="space" if index % 2 else "private",
            deadline_at=now + (60 if case.endswith("_timeout") else 3600),
        )
        task_id = plan["id"]
        if case in {"planned", "approval_timeout"}:
            continue
        revision = {"revision": plan["revision"], "plan_hash": plan["plan_hash"]}
        store.approve_task(task_id, "author", **revision)
        if case in {"unclaimed", "claim_timeout"}:
            continue
        if case == "wake_uncertain":
            wake = store.reserve_wake(agent, task_id)
            assert wake
            store.finish_wake(wake["id"], outcome="uncertain")
            continue
        receipt = store.claim(
            agent,
            f"claim-{index}",
            task_id=task_id,
            lease_seconds=30 if case == "execution_risk" else 300,
        )["attempt"]
        assert receipt
        attempt_id = receipt["attempt_id"]
        lease = {"generation": receipt["generation"], "lease_token": receipt["lease_token"]}
        if case == "waiting_input":
            store.ask_question(attempt_id, agent, **lease, question_id="choice", text="Proceed?")
        if case in {"awaiting_acceptance", "acceptance_timeout", "succeeded"}:
            store.report_result(
                attempt_id,
                agent,
                **lease,
                text="Sample evidence." * 64,
                artifacts=[{"name": "sample.txt"}],
            )
            if case == "succeeded":
                store.accept_result(task_id, "draft", "author", attempt_id=attempt_id, **revision)
            if case == "acceptance_timeout":
                detail_id = task_id
    clock.advance(90)
    store.reconcile()
    return detail_id


def measure(db: Database, read: Callable[[], list[dict[str, Any]]], size: int) -> dict[str, Any]:
    assert len(read()) == size
    samples = []
    for _ in range(REPEATS):
        started = process_time_ns()
        rows = read()
        samples.append(process_time_ns() - started)
        assert len(rows) == size
        del rows

    sql: Counter[str] = Counter()

    def count(statement: str) -> None:
        # Only count statement kinds. Never retain SQL parameters or credentials.
        sql[statement.split(None, 1)[0].upper()] += 1

    db._conn.set_trace_callback(count)
    try:
        read()
    finally:
        db._conn.set_trace_callback(None)
    gc.collect()
    tracemalloc.start()
    try:
        rows = read()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return {
        "rows": len(rows),
        "steps": sum(len(r["steps"]) for r in rows),
        "states": Counter(r["state"] for r in rows),
        "median_cpu_ms": round(median(samples) / 1_000_000, 3),
        "peak_python_kib": round(peak / 1024, 1),
        "sql_total": sql.total(),
        "sql_by_kind": sql,
        "json_bytes": len(json.dumps(rows, separators=(",", ":"), ensure_ascii=False).encode()),
    }


def benchmark(groups: int) -> dict[str, Any]:
    clock = ManualClock()
    with closing(open_database(":memory:")) as db:
        store = OrchestrationStore(
            db,
            clock,
            lambda _: {"membership_version": 1},
            space_id="sample",
            space_owner_id="author",
        )
        detail_id = seed(store, clock, groups)
        decorate = ThreadKeeper(SimpleNamespace(db=db, clock=clock)).decorate
        size = len(CASES) * groups
        return {
            "author": measure(db, lambda: decorate(store.list_tasks("author")), size),
            "reader": measure(db, lambda: decorate(store.list_tasks("reader")), size // 2),
            "detail": measure(db, lambda: decorate([store.get_task(detail_id, "author")]), 1),
        }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "python": sys.version.split()[0],
                "sqlite": sqlite3.sqlite_version,
                "repeats": REPEATS,
                "cases": {str(len(CASES) * groups): benchmark(groups) for groups in (1, 10)},
            },
            sort_keys=True,
            indent=2,
        )
    )
