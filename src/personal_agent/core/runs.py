"""Run records: one row per wake-up, with its trigger, outcome and cost.

Usage is added after *each model call* (not at the end of the run), so cost is accounted for even
when a run crashes half-way, and budget guards see spend as it happens.

运行记录：每次唤醒一行，带着它的触发原因、结果和花费。

用量在*每次模型调用之后*就加上（而不是在运行结束时），所以运行做到一半崩溃，花费也记得到，预算防护也
能在花钱的当下就看到。
"""

from __future__ import annotations

import secrets
import sqlite3
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from personal_agent.clock import Clock, SystemClock
from personal_agent.db import Database, dumps, loads

TERMINAL = ("completed", "silent", "failed", "paused_budget", "cancelled")
STATUSES = ("running", "awaiting_approval", *TERMINAL)
SETTLED = ("completed", "silent", "awaiting_approval")
"""A run in one of these states has nothing left to do for its events: the answer is queued, or the
owner is being asked. (A `failed`, `cancelled` or budget-paused run is retried on purpose.)"""


@dataclass(frozen=True)
class RunRecord:
    id: str
    session_key: str
    trigger: str
    profile: str
    status: str
    model: str | None
    event_ids: list[int]
    started_at: float
    finished_at: float | None
    requests: int
    input_tokens: int
    cached_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cost_usd: float
    tool_calls: int
    tainted: bool
    final_text: str | None
    error: str | None

    def matches_checkpoint(self, session_key: str, meta: dict[str, Any]) -> bool:
        """Validate the event group independently of the approval response being leased."""
        ids = meta.get("event_ids", self.event_ids)
        return (
            self.session_key == session_key
            and self.profile == (meta.get("profile") or "full")
            and isinstance(ids, list)
            and bool(ids)
            and all(type(i) is int and i > 0 for i in ids)
            and len(set(ids)) == len(ids)
            and ids == self.event_ids
        )


@dataclass(frozen=True)
class CacheNote:
    """What the prompt cache did for one model call of the agent loop (see harness/cachewatch.py).

    agent 循环里一次模型调用中，提示词缓存做了什么（见 harness/cachewatch.py）。
    """

    layout: str
    """`classic` (one block of instructions) or `layered` (static and memory layers apart)."""
    tools: str = ""
    static: str = ""
    memory: str = ""
    """Short fingerprints of the tool list, the static layer and the memory layer."""
    items: int = 0
    """How many conversation items the call carried."""
    written: int = 0
    written_12h: int = 0
    """Input tokens written into the cache, and the part of them kept for 12 hours."""
    miss: str | None = None
    """Why the call did not read what the one before it had written; `None` when it did."""
    lost: int = 0
    """Tokens that the previous call had in the cache and this one paid for again."""


def _run(row: sqlite3.Row) -> RunRecord:
    return RunRecord(
        id=row["id"],
        session_key=row["session_key"],
        trigger=row["trigger"],
        profile=row["profile"],
        status=row["status"],
        model=row["model"],
        event_ids=loads(row["event_ids"], []),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        requests=row["requests"],
        input_tokens=row["input_tokens"],
        cached_tokens=row["cached_tokens"],
        output_tokens=row["output_tokens"],
        reasoning_tokens=row["reasoning_tokens"],
        cost_usd=row["cost_usd"],
        tool_calls=row["tool_calls"],
        tainted=bool(row["tainted"]),
        final_text=row["final_text"],
        error=row["error"],
    )


class RunStore:
    def __init__(self, db: Database, clock: Clock | None = None) -> None:
        self.db = db
        self.clock = clock or SystemClock()

    def start(
        self,
        *,
        session_key: str,
        trigger: str,
        profile: str,
        model: str | None,
        event_ids: list[int],
        tainted: bool = False,
    ) -> str:
        run_id = secrets.token_hex(6)
        with self.db.tx():
            self.db.execute(
                """INSERT INTO runs(id, session_key, trigger, profile, status, model, event_ids,
                                    started_at, tainted)
                   VALUES (?, ?, ?, ?, 'running', ?, ?, ?, ?)""",
                (
                    run_id,
                    session_key,
                    trigger,
                    profile,
                    model,
                    dumps(event_ids),
                    self.clock.now(),
                    int(tainted),
                ),
            )
        return run_id

    def add_usage(
        self,
        run_id: str,
        *,
        requests: int = 1,
        input_tokens: int = 0,
        cached_tokens: int = 0,
        output_tokens: int = 0,
        reasoning_tokens: int = 0,
        cost_usd: float = 0.0,
        source: str = "",
        model: str = "",
        cache: CacheNote | None = None,
        tier: str = "",
    ) -> None:
        """Add the cost of one call. `source` says what spent it (`agent`, `compaction`,
        `guardian`, `search`); `cache` is what the prompt cache did, for calls that carry it; `tier`
        is the service tier the request asked for (empty: the standard one).

        加上一次调用的花费。`source` 说明是什么花的（`agent`、`compaction`、`guardian`、`search`）；
        `cache` 是提示词缓存做了什么，给带着它的调用用；`tier` 是请求要求的服务档（空：标准档）。
        """
        note = cache or CacheNote(layout="")
        with self.db.tx():
            self.db.execute(
                """INSERT INTO usage_events(run_id, at, requests, input_tokens, cached_tokens,
                                             output_tokens, reasoning_tokens, cost_usd, source, model,
                                             cache_write_tokens, cache_write_12h_tokens, layout,
                                             tools_fp, static_fp, memory_fp, items_n, miss, lost_tokens,
                                             tier)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    self.clock.now(),
                    requests,
                    input_tokens,
                    cached_tokens,
                    output_tokens,
                    reasoning_tokens,
                    cost_usd,
                    source,
                    model,
                    note.written,
                    note.written_12h,
                    note.layout,
                    note.tools,
                    note.static,
                    note.memory,
                    note.items,
                    note.miss,
                    note.lost,
                    tier,
                ),
            )
            self.db.execute(
                """UPDATE runs SET requests = requests + ?, input_tokens = input_tokens + ?,
                   cached_tokens = cached_tokens + ?, output_tokens = output_tokens + ?,
                   reasoning_tokens = reasoning_tokens + ?, cost_usd = cost_usd + ? WHERE id = ?""",
                (
                    requests,
                    input_tokens,
                    cached_tokens,
                    output_tokens,
                    reasoning_tokens,
                    cost_usd,
                    run_id,
                ),
            )

    def add_tool_call(self, run_id: str) -> None:
        with self.db.tx():
            self.db.execute("UPDATE runs SET tool_calls = tool_calls + 1 WHERE id = ?", (run_id,))

    def mark_tainted(self, run_id: str) -> None:
        with self.db.tx():
            self.db.execute("UPDATE runs SET tainted = 1 WHERE id = ?", (run_id,))

    def set_status(self, run_id: str, status: str) -> None:
        if status not in STATUSES:
            raise ValueError(f"unknown run status {status!r}")
        with self.db.tx():
            self.db.execute("UPDATE runs SET status = ? WHERE id = ?", (status, run_id))

    def finish(
        self,
        run_id: str,
        status: str,
        *,
        final_text: str | None = None,
        error: str | None = None,
    ) -> None:
        if status not in STATUSES:
            raise ValueError(f"unknown run status {status!r}")
        with self.db.tx():
            self.db.execute(
                """UPDATE runs SET status = ?, finished_at = ?, final_text = COALESCE(?, final_text),
                   error = COALESCE(?, error) WHERE id = ?""",
                (
                    status,
                    self.clock.now() if status in TERMINAL else None,
                    final_text,
                    error,
                    run_id,
                ),
            )

    def get(self, run_id: str) -> RunRecord | None:
        row = self.db.one("SELECT * FROM runs WHERE id = ?", (run_id,))
        return _run(row) if row else None

    def recent(self, limit: int = 20, *, session_key: str | None = None) -> list[RunRecord]:
        if session_key:
            rows = self.db.query(
                "SELECT * FROM runs WHERE session_key = ? ORDER BY started_at DESC, rowid DESC LIMIT ?",
                (session_key, limit),
            )
        else:
            rows = self.db.query(
                "SELECT * FROM runs ORDER BY started_at DESC, rowid DESC LIMIT ?", (limit,)
            )
        return [_run(r) for r in rows]

    def cost_since(self, since: float, *, session_key: str | None = None) -> float:
        if session_key:
            return float(
                self.db.scalar(
                    """SELECT SUM(u.cost_usd) FROM usage_events u JOIN runs r ON r.id = u.run_id
                       WHERE u.at >= ? AND r.session_key = ?""",
                    (since, session_key),
                    default=0.0,
                )
            )
        return float(
            self.db.scalar(
                "SELECT SUM(cost_usd) FROM usage_events WHERE at >= ?", (since,), default=0.0
            )
        )

    def current_events(self, session_key: str, event_ids: Collection[int], generation: int) -> bool:
        """Prove the original input was persisted after this session's last clear."""
        count = self.db.scalar(
            """SELECT COUNT(*) FROM session_events WHERE session_key=? AND kind='item'
               AND id>? AND event_id IN (SELECT value FROM json_each(?))
               AND CASE WHEN json_valid(item) THEN json_extract(item,'$.role') END='user'""",
            (session_key, generation, dumps(list(event_ids))),
        )
        return len(set(event_ids)) == int(count)

    def attempts_for(
        self, session_key: str, event_ids: Collection[int], *, since: float | None = None
    ) -> tuple[set[int], dict[int, tuple[str, ...]]]:
        """Find settled events and histories in one pass, in insertion order.

        An input row is written before the agent can call any tool. It also locates
        the original run if a clock change moved its timestamp before queueing.
        The normal path is an indexed search from the time of the oldest event.
        """
        if not event_ids:
            return set(), {}
        encoded = dumps(list(event_ids))
        if since is None:
            since = float(
                self.db.scalar(
                    """SELECT MIN(created_at) FROM events WHERE session_key=?
                   AND id IN (SELECT value FROM json_each(?))""",
                    (session_key, encoded),
                    default=0.0,
                )
            )
        rows = self.db.query(
            """SELECT rowid AS seq, id, event_ids, status FROM runs
               WHERE session_key=:key AND started_at>=:since
               UNION ALL
               SELECT rowid AS seq, id, event_ids, status FROM runs NOT INDEXED
               WHERE rowid >= (
                   SELECT MIN(r.rowid) FROM session_events s JOIN runs r ON r.id=s.run_id
                   WHERE s.session_key=:key AND s.kind='item'
                     AND s.event_id IN (SELECT value FROM json_each(:ids))
               ) AND session_key=:key AND started_at<:since
               ORDER BY seq""",
            {"key": session_key, "since": since, "ids": encoded},
        )
        wanted = set(event_ids)
        done: set[int] = set()
        groups: dict[int, list[str]] = {}
        for row in rows:
            for event_id in wanted.intersection(loads(row["event_ids"], [])):
                if row["status"] in SETTLED:
                    done.add(event_id)
                groups.setdefault(event_id, []).append(row["id"])
        return done, {key: tuple(runs) for key, runs in groups.items()}

    def handled(self, session_key: str, event_ids: Collection[int], *, since: float) -> set[int]:
        """Runs which completed, stayed silent or suspended already handled their inputs."""
        return self.attempts_for(session_key, event_ids, since=since)[0]

    def prior_usage(self, session_key: str, run_ids: Collection[str]) -> tuple[float, bool]:
        """Carry billed costs and taint across interrupted attempts of the same work."""
        row = self.db.row(
            """SELECT SUM(cost_usd) AS spent, MAX(tainted) AS tainted
               FROM runs WHERE session_key=? AND id IN (SELECT value FROM json_each(?))""",
            (session_key, dumps(list(run_ids))),
        )
        return float(row["spent"] or 0), bool(row["tainted"])

    def recover_orphans(self) -> int:
        """Runs left `running` by a process that died are marked failed (called at startup).

        被一个已经死掉的进程留在 `running` 状态的运行，会被标成失败（启动时调用）。
        """
        with self.db.tx():
            cur = self.db.execute(
                """UPDATE runs SET status = 'failed', finished_at = ?, error = 'process stopped during the run'
                   WHERE status = 'running'""",
                (self.clock.now(),),
            )
        return cur.rowcount

    def summary(self) -> dict[str, Any]:
        rows = self.db.query("SELECT status, COUNT(*) AS n FROM runs GROUP BY status")
        return {r["status"]: r["n"] for r in rows}
