"""Anonymous progress is transient and belongs to one live invocation."""

from __future__ import annotations

import asyncio
import math

from personal_agent.core.live import LiveBus


async def test_only_numeric_snapshots_no_replay_and_no_tool_identity():
    bus = LiveBus()
    with bus.subscribe() as sub:
        bus.tool_started("mcp__private-demo__list")
        assert await sub.next(1) == {"type": "activity", "working": True, "tool": "mcp"}
        bus.mcp_progress("run-a", "call-a", 0)
        assert await sub.next(1) == {"type": "mcp_progress"}
        assert bus.mcp_progress_run() == "run-a"
        assert bus.mcp_progress_snapshot("run-b") is None
        assert bus.mcp_progress_snapshot("run-a") == {"progress": 0}
        assert bus.response_drafts() == []
        with bus.subscribe() as later:
            assert await later.next(0.01) is None
        bus.mcp_progress_end("run-a", "call-a")
        assert await sub.next(1) == {"type": "mcp_progress"}
        assert bus.mcp_progress_snapshot("run-a") is None


async def test_invalid_and_stale_callbacks_are_silent_and_do_not_change_current_values():
    bus = LiveBus()
    with bus.subscribe() as sub:
        for invalid in (True, False, math.nan, math.inf, -math.inf, -0.001, "3", 10**400):
            bus.mcp_progress("run", "sample", invalid, 4)
            bus.mcp_progress("run", "sample", 0, invalid)
        bus.mcp_progress("run", "sample", 0, 0)
        bus.mcp_progress("run", "sample", 3, 2)
        assert bus.mcp_progress_run() is None
        assert await sub.next(0.01) is None
        bus.mcp_progress("run", "sample", 2.5, 4)
        assert await sub.next(1) == {"type": "mcp_progress"}
        snap = bus.mcp_progress_snapshot("run")
        assert snap == {"progress": 2.5, "total": 4}
        snap["progress"] = -1
        bus.mcp_progress("run", "sample", 2)
        bus.mcp_progress("run", "sample", 2.5, 4)
        assert bus.mcp_progress_snapshot("run") == {"progress": 2.5, "total": 4}
        assert await sub.next(0.01) is None
        bus.mcp_progress_end("run", "sample")
        bus.mcp_progress("run", "sample", 3, 4)
        bus.mcp_progress_end("run", "ended-before-first-report")
        bus.mcp_progress("run", "ended-before-first-report", 1)
        assert bus.mcp_progress_run() is None


async def test_bursts_coalesce_with_a_trailing_value_and_cannot_outlive_end():
    bus = LiveBus()
    key = object()
    with bus.subscribe() as sub:
        bus.mcp_progress("run", key, 1, 500)
        assert await sub.next(1) == {"type": "mcp_progress"}
        for n in range(2, 501):
            bus.mcp_progress("run", key, n, 500)
        with bus.subscribe() as later:
            assert await sub.next(0.03) is None
            assert bus.mcp_progress_snapshot("run") == {"progress": 500, "total": 500}
            assert await sub.next(0.5) == {"type": "mcp_progress"}
            assert later.drain() == []
            assert bus.mcp_progress_run() == "run"
            bus.mcp_progress("run", key, 501)
            bus.mcp_progress_end("run", key)
            assert await sub.next(1) == {"type": "mcp_progress"}
            assert bus.mcp_progress_run() is None
            assert await sub.next(0.3) is None


async def test_overlapping_calls_are_ambiguous_even_inside_one_run():
    bus = LiveBus()
    with bus.subscribe() as sub:
        bus.mcp_progress("one", "a", 1)
        assert await sub.next(1) == {"type": "mcp_progress"}
        await asyncio.to_thread(bus.mcp_progress, "one", "b", 7)
        assert await sub.next(1) == {"type": "mcp_progress"}
        assert bus.mcp_progress_run() is None
        assert bus.mcp_progress_snapshot("one") is None
        bus.mcp_progress("two", "a", 0)
        bus.mcp_progress_end("one", "a")
        assert bus.mcp_progress_run() is None
        bus.mcp_progress_end("two", "a")
        assert await sub.next(1) == {"type": "mcp_progress"}
        assert bus.mcp_progress_run() == "one"
        assert bus.mcp_progress_snapshot("one") == {"progress": 7}
        bus.mcp_progress_end("one", "a")
        bus.mcp_progress("one", "a", 99)
        assert bus.mcp_progress_snapshot("one") == {"progress": 7}
        bus.mcp_progress_end("one", "b")
        assert bus.mcp_progress_run() is None


def test_drafts_recheck_authority_even_without_a_new_text_delta():
    bus = LiveBus()
    allowed = True
    checks = []

    def authorize():
        checks.append(allowed)
        if not allowed:
            raise PermissionError("private diagnostic")

    with bus.working("chat"):
        bus.response_started("old", authorize=authorize)
        bus.response_text("old", "synthetic preview")
        bus.response_started("other", authorize=authorize, channel="another")
        bus.response_started("current")
        assert bus.response_drafts()[0]["text"] == "synthetic preview"
        allowed = False
        assert [draft["run_id"] for draft in bus.response_drafts()] == ["current"]
        assert checks == [True, False]
        assert bus.busy
        allowed = True
        bus.response_text("old", "late")
        assert [draft["run_id"] for draft in bus.response_drafts()] == ["current"]
        assert bus.response_drafts(channel="another")[0]["run_id"] == "other"
        bus.response_finished("other")
        assert bus.response_drafts(channel="another") == []
        assert checks == [True, False, True]


def test_a_failed_preview_guard_cannot_clear_a_replacement():
    bus = LiveBus()

    def replace():
        bus.response_started("run")
        bus.response_text("run", "new")
        raise RuntimeError("expired")

    bus.response_started("run", authorize=replace)
    bus.response_text("run", "old")
    assert bus.response_drafts() == []
    assert bus.response_drafts()[0]["text"] == "new"

    def cancel():
        raise asyncio.CancelledError

    bus.response_started("cancelled", authorize=cancel)
    bus.response_text("cancelled", "not visible")
    assert [item["run_id"] for item in bus.response_drafts()] == ["run"]


def test_overflow_cannot_turn_ambiguous_measurements_into_one_candidate():
    bus = LiveBus()
    with bus.working("chat"):
        for n in range(50):
            bus.mcp_progress("run", str(n), n)
        for n in range(49):
            bus.mcp_progress_end("run", str(n))
        assert bus.mcp_progress_run() is None
        assert bus.mcp_progress_snapshot("run") is None
    with bus.working("next"):
        bus.mcp_progress("new", object(), 0)
        assert bus.mcp_progress_snapshot("new") == {"progress": 0}
    assert bus.mcp_progress_run() is None
