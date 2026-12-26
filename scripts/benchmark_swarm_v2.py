"""Measure parallel fan-in on synthetic SQLite data, without running a dispatcher.

PYTHONPATH=src .venv/bin/python scripts/benchmark_swarm_v2.py

Use --legacy against an older src tree to measure the same manual dependency graph.
Use --matching to give the final seat the kind and wake mode requested by the scan.
A five-person team has four accepted inputs. The final input is still queued, so a
coordinator claim and the routine wake scan must both be empty. Measure them even
when nothing is sent: a large queue can make an idle scan expensive.
"""

from __future__ import annotations

import argparse
import json
from contextlib import closing
from types import SimpleNamespace
from typing import Any

from benchmark_swarm import REPEATS, measure

from personal_agent.clock import ManualClock
from personal_agent.db import open_database
from personal_agent.orchestration.store import OrchestrationStore
from personal_agent.orchestration.threads import ThreadKeeper


def seed(
    store: OrchestrationStore, clock: ManualClock, count: int, legacy: bool, matching: bool
) -> tuple[str, str, list[str]]:
    def connection(name: str, routine: bool = False) -> str:
        return store.create_agent(
            "author",
            name=name,
            kind="grok" if routine else "muse",
            wake_mode="grok_routine" if routine else "manual",
            capabilities=["synthesis", "cost:low"],
        )["agent"]["id"]

    workers = [connection(f"Worker {i}") for i in range(1, 6)]
    coordinator = connection("Coordinator", matching)
    steps = [
        {"id": f"member_{i}", "agent_id": agent, "prompt": f"Review sample {i}."}
        for i, agent in enumerate(workers, 1)
    ]
    steps.append(
        {
            "id": "synthesis",
            "agent_id": coordinator,
            "prompt": "Combine the five accepted results.",
            "depends_on": [s["id"] for s in steps],
        }
    )
    swarm = {
        "members": [{"id": step["id"], "role": "general", "pinned": True} for step in steps[:-1]],
        "synthesis": {"id": "synthesis", "role": "synthesis", "pinned": True},
    }
    options = {} if legacy else {"swarm": swarm}
    task_ids = []
    for index in range(count):
        now = clock.advance(0.01)
        task = store.create_task(
            "author",
            request_id=f"fan-in-{index}",
            title="Parallel sample",
            deadline_at=now + 3600,
            steps=steps,
            visibility="space" if index % 2 else "private",
            **options,
        )
        task_ids.append(task["id"])
        plan = {"revision": task["revision"], "plan_hash": task["plan_hash"]}
        store.approve_task(task["id"], "author", **plan)
        for worker in workers[:-1]:
            run = store.claim(worker, f"sample-{index}", task_id=task["id"])["attempt"]
            assert run and not run["payload"]["dependencies"]
            store.report_result(
                run["attempt_id"],
                worker,
                generation=run["generation"],
                lease_token=run["lease_token"],
                text="Synthetic finding." * 64,
            )
            store.accept_result(
                task["id"], run["step_id"], "author", attempt_id=run["attempt_id"], **plan
            )
    return coordinator, workers[-1], task_ids


def check_priority(store: OrchestrationStore, final: str, worker: str, task_ids: list[str]) -> None:
    """Unlock the second task before the first. Readiness never reserves a wake."""
    for index in (1, 0):
        task_id = task_ids[index]
        task = store.get_task(task_id, "author")
        run = store.claim(worker, f"last-{index}", task_id=task_id)["attempt"]
        store.report_result(
            run["attempt_id"],
            worker,
            generation=run["generation"],
            lease_token=run["lease_token"],
            text="Final input.",
        )
        if index == 1:
            assert not store.wake_candidates(kind="grok", wake_mode="grok_routine")
        store.accept_result(
            task_id,
            run["step_id"],
            "author",
            attempt_id=run["attempt_id"],
            revision=task["revision"],
            plan_hash=task["plan_hash"],
        )
        before = store.db._conn.total_changes
        for _ in range(2):
            [candidate] = store.wake_candidates(limit=10, kind="grok", wake_mode="grok_routine")
            assert candidate["task_id"] == task_id and candidate["agent_id"] == final
            assert candidate["step_id"] == "synthesis"
        assert store.db._conn.total_changes == before
        assert store.db.scalar("SELECT count(*) FROM orchestration_wakes") == 0


def benchmark(count: int, legacy: bool, matching: bool) -> dict[str, Any]:
    clock = ManualClock()
    with closing(open_database(":memory:")) as db:
        store = OrchestrationStore(
            db,
            clock,
            lambda _: {"membership_version": 1},
            space_id="sample",
            space_owner_id="author",
        )
        coordinator, worker, task_ids = seed(store, clock, count, legacy, matching)
        decorate = ThreadKeeper(SimpleNamespace(db=db, clock=clock)).decorate

        def blocked_claim() -> list[dict[str, Any]]:
            attempt = store.claim(coordinator, "still-blocked")["attempt"]
            assert attempt is None
            return []

        def idle_scan() -> list[dict[str, Any]]:
            return store.wake_candidates(limit=10, kind="grok", wake_mode="grok_routine")

        def summary() -> list[dict[str, Any]]:
            return decorate(store.list_tasks("author", summary=True))

        before = db._conn.total_changes
        results: dict[str, Any] = {
            "full": measure(db, lambda: decorate(store.list_tasks("author")), count),
            "summary": measure(db, summary, count),
            "blocked_claim": measure(db, blocked_claim, 0),
            "idle_scan": measure(db, idle_scan, 0),
        }
        rows = summary()
        assert "Synthetic finding." not in json.dumps(rows)
        assert all(("swarm" in row) is not legacy for row in rows)
        if not legacy:
            assert all(row["swarm"]["blocking_step_ids"] == ["member_5"] for row in rows)
            assert all(not row["swarm"]["synthesis_ready"] for row in rows)
        assert db._conn.total_changes == before
        if matching:
            check_priority(store, coordinator, worker, task_ids)
            results["priority_checked"] = True
        return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy", action="store_true", help="use unmarked manual plans")
    parser.add_argument("--matching", action="store_true", help="use a Grok routine for synthesis")
    args = parser.parse_args()
    print(
        json.dumps(
            {
                "legacy": args.legacy,
                "matching": args.matching,
                "repeats": REPEATS,
                "cases": {str(n): benchmark(n, args.legacy, args.matching) for n in (12, 120)},
            },
            sort_keys=True,
            indent=2,
        )
    )
