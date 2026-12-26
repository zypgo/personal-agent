"""Durable event inbox.

Guarantees:
- **At-least-once, deduplicated**: `(source, external_id)` is unique, so a webhook retry or a
  timer firing twice is stored once.
- **One run per session at a time**: a session with an unexpired lease is never claimed again,
  and a session's events are claimed in order (an earlier event waiting out a retry backoff
  holds back the later ones).
- **One trust level per batch**: events of one session are batched only while they come from the
  same kind of source, so text from outside never rides along in the run of the owner's message
  (and the owner's message is not held to the untrusted profile because of it).
- **Crash recovery**: a worker that dies leaves an expiring lease; the events become claimable
  again (at once, if the process that restarts holds the engine lock: see `release_leases`).
  Every claim counts as an attempt, so an event that crashes workers repeatedly becomes `dead`
  instead of looping forever (poison pill). Environmental failures (network, rate limit) do not
  count against the event.
- **A live run keeps its lease**: leases are timed by the wall clock, which jumps when a laptop
  sleeps. A lease whose holder is a worker of this process that is still running (`holding`) is
  never taken over, so the same message cannot run twice at once.

持久的事件收件箱。

保证：
- **至少一次，并且去重**：`(source, external_id)` 唯一，所以 webhook 的重试，或者一个定时任务触发了
  两次，只会存一份。
- **一个会话同一时间只有一次运行**：租约没过期的会话不会被再次领取，而且一个会话的事件按顺序领取
（前面的事件在等重试退避，会拦住后面的）。
- **每一批只有一个信任等级**：一个会话的事件，只有在来自同一类来源时才会合成一批，所以来自外部的文本，
永远不会混进主人那条消息的运行里（主人的消息也不会因此被降到不可信的档次）。
- **崩溃恢复**：worker 死掉会留下一份会过期的租约；这些事件会重新变得可领取
（如果重启的进程持有引擎锁，则立即可领取：见 `release_leases`）。每次领取都算一次尝试，所以一个反复
让 worker 崩溃的事件，
会变成 `dead`，而不是无限循环下去（毒丸）。环境造成的失败（网络、限流），不计入这个事件。
- **正在运行的任务保有它的租约**：租约按挂钟时间计时，而挂钟会在笔记本休眠时跳变。持有者是这个进程里
  仍在运行的 worker 的租约（`holding`），
永远不会被别人接管，所以同一条消息不会同时运行两次。
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import uuid
from collections.abc import Callable, Collection, Iterator
from typing import Any

from personal_agent.clock import Clock, SystemClock
from personal_agent.core.events import AddResult, Batch, Event, Kind, NewEvent, Trust
from personal_agent.db import Database, dumps, loads

# seconds to wait before the Nth retry (attempt number starts at 1)
# 第 N 次重试之前要等待的秒数（尝试次数从 1 开始）
BACKOFF_S = (2.0, 10.0, 60.0, 300.0)


def backoff_for(attempts: int) -> float:
    return BACKOFF_S[min(max(attempts, 1) - 1, len(BACKOFF_S) - 1)]


def _event(row: sqlite3.Row) -> Event:
    return Event(
        id=row["id"],
        source=row["source"],
        kind=row["kind"],
        session_key=row["session_key"],
        payload=loads(row["payload"], {}),
        external_id=row["external_id"],
        trust=Trust(row["trust"]),
        attempts=row["attempts"],
        created_at=row["created_at"],
    )


class Inbox:
    def __init__(
        self,
        db: Database,
        clock: Clock | None = None,
        *,
        lease_s: float = 300.0,
        max_attempts: int = 4,
        max_age_s: float = 24 * 3600.0,
    ) -> None:
        self.db = db
        self.clock = clock or SystemClock()
        self.lease_s = lease_s
        self.max_attempts = max_attempts
        self.max_age_s = max_age_s
        self._held: dict[str, asyncio.Task[Any] | None] = {}
        # The application can settle exhausted work under a verification-only lease.
        self.review_exhausted: Callable[[Batch], bool | Callable[[], None]] | None = None
        self.abandon_response: Callable[[Event], None] | None = None
        self.generation: Callable[[str], int] | None = None

    @contextlib.contextmanager
    def holding(self, batch: Batch, *, worker: asyncio.Task[Any] | None = None) -> Iterator[None]:
        """Keep every other worker off `batch` for as long as its run is alive in this process.

        A lease that ran out normally means the worker died. But the clock it runs on also jumps
        when a laptop sleeps, and a run that is only waiting for a slow tool would look dead and
        be started a second time (a charge made twice). Leases of a process that is gone are held
        by nobody here, so they still expire.

        只要 `batch` 的运行在这个进程里还活着，就让其他所有 worker 都不碰它。

        租约过期，通常意味着 worker 死了。但它所依据的时钟也会在笔记本休眠时跳变，一个只是在等某个慢
        工具的运行，会看上去已经死了，于是被第二次启动（重复扣费）。已经不存在的进程的租约，在这里没
        人持有，所以它们照样会过期。
        """
        self._held[batch.owner] = worker
        try:
            yield
        finally:
            self._held.pop(batch.owner, None)

    def worker_active(self, batch: Batch) -> bool:
        """A cancelled provider task does not mean the parent worker is shutting down."""
        task = self._held.get(batch.owner)
        return task is not None and not task.cancelling() and not task.done()

    def _held_json(self) -> str:
        return dumps(sorted(self._held))

    def owns(self, batch: Batch) -> bool:
        """Check the *whole* original claim, including the attempt of each event."""
        if batch.lost:
            return False
        rows = self.db.query(
            """SELECT id, attempts FROM events WHERE session_key=? AND status='leased'
               AND lease_owner=? AND lease_expires_at=? AND id IN (SELECT value FROM json_each(?))
               AND (? OR lease_expires_at>?)""",
            (
                batch.session_key,
                batch.owner,
                batch.lease_expires_at,
                dumps(batch.ids),
                batch.owner in self._held,
                self.clock.now(),
            ),
        )
        return len(rows) == len(batch.ids) and {row["id"]: row["attempts"] for row in rows} == {
            event.id: event.attempts for event in batch.events
        }

    def require_lease(self, batch: Batch) -> None:
        if not self.owns(batch):
            batch.lost = True
            raise asyncio.CancelledError("inbox lease lost")

    def claim_inputs(self, batch: Batch) -> tuple[set[int], dict[int, int], bool]:
        """Read settlement, generation and retry markers for the original claim in one pass."""
        self.require_lease(batch)
        rows = self.db.query(
            """SELECT e.id, e.done_at, e.last_error IS NULL AS fresh, k.value AS generation
               FROM events e LEFT JOIN kv k ON k.key='inbox:g:' || e.id
               WHERE e.id IN (SELECT value FROM json_each(?))""",
            (dumps(batch.ids),),
        )
        return (
            {r["id"] for r in rows if r["done_at"] is not None},
            {r["id"]: int(r["generation"]) for r in rows if r["generation"] is not None},
            all(r["fresh"] for r in rows),
        )

    def bind_generation(self, ids: Collection[int], generation: int) -> None:
        """A pending message belongs to the conversation that accepted it, even before claim."""
        if generation:
            for event_id in ids:
                self.db.kv_set(f"inbox:g:{event_id}", str(generation), now=self.clock.now())

    def generations(self, ids: Collection[int]) -> dict[int, int]:
        return {
            int(row["id"]): int(row["value"])
            for row in self.db.query(
                """SELECT e.value AS id, k.value FROM json_each(?) e
                   JOIN kv k ON k.key='inbox:g:' || e.value""",
                (dumps(list(ids)),),
            )
        }

    def _forget(self, ids: Collection[int]) -> None:
        self.db.execute(
            "DELETE FROM kv WHERE key IN (SELECT 'inbox:g:' || value FROM json_each(?))",
            (dumps(list(ids)),),
        )

    def settle(self, batch: Batch, ids: Collection[int]) -> None:
        """Commit a sub-batch without breaking the heartbeat for its siblings."""
        with self.db.tx():
            self.require_lease(batch)
            if not ids or not set(ids).issubset(batch.ids):
                raise ValueError("cannot settle events outside this claim")
            self._forget(ids)
            self.db.execute(
                """UPDATE events SET done_at=COALESCE(done_at, ?)
                   WHERE id IN (SELECT value FROM json_each(?))""",
                (self.clock.now(), dumps(list(ids))),
            )

    def _finish_marked(self, batch: Batch) -> None:
        self.db.execute(
            """UPDATE events SET status='done', lease_owner=NULL, lease_expires_at=NULL
               WHERE status='leased' AND lease_owner=? AND done_at IS NOT NULL
                 AND id IN (SELECT value FROM json_each(?))""",
            (batch.owner, dumps(batch.ids)),
        )

    # ---- producers --------------------------------------------------------------------
    # ---- 生产者 ----
    def add(self, event: NewEvent) -> AddResult:
        now = self.clock.now()
        with self.db.tx():
            new_id = self.db.insert(
                """INSERT OR IGNORE INTO events
                   (source, kind, session_key, payload, external_id, trust, created_at, available_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event.source,
                    event.kind,
                    event.session_key,
                    dumps(event.payload),
                    event.external_id,
                    event.trust.value,
                    now,
                    now + max(0.0, event.delay_s),
                ),
            )
            if new_id is not None:
                if event.kind == Kind.MESSAGE and self.generation is not None:
                    self.bind_generation([new_id], self.generation(event.session_key))
                return AddResult(id=new_id, duplicate=False)
            row = self.db.row(
                "SELECT id FROM events WHERE source = ? AND external_id = ?",
                (event.source, event.external_id),
            )
            return AddResult(id=int(row["id"]), duplicate=True)

    # ---- consumers --------------------------------------------------------------------
    # ---- 消费者 ----
    def _claimable(self, row: sqlite3.Row, now: float) -> bool:
        if row["status"] == "pending":
            return bool(row["available_at"] <= now)
        if row["status"] == "leased":
            return (
                bool((row["lease_expires_at"] or 0) <= now) and row["lease_owner"] not in self._held
            )
        return False

    def has_ready(self, session_key: str | None = None) -> bool:
        """Cheap read-only check that something could be claimed (idle loops use it so they
        do not take the database write lock every second).

        一个便宜的只读检查：有没有东西可以领取（空闲循环用它，这样就不用每秒都去拿数据库的写锁）。
        """
        now = self.clock.now()
        row = self.db.one(
            """SELECT 1 FROM events e
               WHERE ((e.status = 'pending' AND e.available_at <= :now)
                      OR (e.status = 'leased' AND e.lease_expires_at <= :now
                          AND COALESCE(e.lease_owner, '') NOT IN (SELECT value FROM json_each(:held))))
                 AND (:session IS NULL OR e.session_key = :session) LIMIT 1""",
            {"now": now, "session": session_key, "held": self._held_json()},
        )
        return row is not None

    def has_unreported_dead(self) -> bool:
        """A terminal failure still needs its durable owner notification settled.

        一次终止性的失败，仍然需要把它持久的主人通知处理妥当。
        """
        return self.db.one("SELECT 1 FROM dead_event_notices LIMIT 1") is not None

    def active_for(self, session_key: str) -> int:
        """Events of a session that are running or ready to run (not ones waiting to retry).

        一个会话里正在运行、或者随时可以运行的事件（不包括在等重试的）。
        """
        return int(
            self.db.scalar(
                """SELECT COUNT(*) FROM events
                   WHERE session_key = :session
                     AND (status = 'leased' OR (status = 'pending' AND available_at <= :now))""",
                {"session": session_key, "now": self.clock.now()},
                default=0,
            )
        )

    def claim(
        self,
        owner: str,
        *,
        session_key: str | None = None,
        max_batch: int = 20,
        lease_s: float | None = None,
    ) -> Batch | None:
        """Claim the next ready batch, or None: the ready events of one session, in order, up to the
        first one that comes from a different kind of source (see "One trust level per batch").

        领取下一批已就绪的事件，没有就返回 None：同一个会话里已就绪的事件，按顺序，一直到第一个来自
        不同类别来源的为止（见“每一批只有一个信任等级”）。
        """
        now = self.clock.now()
        lease = self.lease_s if lease_s is None else lease_s
        while True:
            with self.db.tx():
                pending = self._reap(now)
                if not pending:
                    return self._claim_ready(owner, session_key, max_batch, now, lease)
            # A late receipt may arrive at any point. Commit the decision and
            # verification-only lease before the fallible final acknowledgement.
            batch, settle = pending
            with self.db.tx():
                # Recheck after the gap before protecting this live transaction
                # against a clock jump. Holding cannot revive an expired lease.
                if self.owns(batch):
                    with self.holding(batch):
                        settle()
                        self.complete(batch)
            now = self.clock.now()

    def _claim_ready(
        self, owner: str, session_key: str | None, max_batch: int, now: float, lease: float
    ) -> Batch | None:
        first = self.db.one(
            """
            SELECT e.session_key FROM events e
            WHERE ((e.status = 'pending' AND e.available_at <= :now)
                   OR (e.status = 'leased' AND e.lease_expires_at <= :now
                       AND COALESCE(e.lease_owner, '') NOT IN (SELECT value FROM json_each(:held))))
              AND (:session IS NULL OR e.session_key = :session)
              AND NOT EXISTS (
                  SELECT 1 FROM events o
                  WHERE o.session_key = e.session_key
                    AND ((o.status = 'leased'
                          AND (o.lease_expires_at > :now
                               OR COALESCE(o.lease_owner, '') IN (SELECT value FROM json_each(:held))))
                         OR (o.status = 'pending' AND o.available_at > :now AND o.id < e.id)))
            ORDER BY e.id LIMIT 1
            """,
            {"now": now, "session": session_key, "held": self._held_json()},
        )
        if first is None:
            return None
        key = first["session_key"]
        rows = self.db.query(
            """SELECT * FROM events WHERE session_key=? AND status IN ('pending','leased')
               ORDER BY id LIMIT ?""",
            (key, max(1, max_batch)),
        )
        taken: list[sqlite3.Row] = []
        for row in rows:
            if not self._claimable(row, now):
                # 保持每个会话内的顺序：不要跳过一个在等待的事件
                break  # keep per-session order: do not skip over a waiting event
            if taken and row["trust"] != taken[0]["trust"]:
                # 下一批：外部文本不跟主人的文本一起走
                break  # the next batch: outside text does not ride along with the owner's
            taken.append(row)

        # A timer starts its own work at the first claim. Persist even generation
        # zero: a plugin or model may fail before the first user item is appended.
        background = [
            r["id"]
            for r in taken
            if not r["attempts"] and r["kind"] not in (Kind.MESSAGE, Kind.APPROVAL_RESPONSE)
        ]
        if background and self.generation is not None:
            self.db.execute(
                """INSERT OR IGNORE INTO kv(key, value, updated_at)
                   SELECT 'inbox:g:' || value, ?, ? FROM json_each(?)""",
                (str(self.generation(key)), now, dumps(background)),
            )
        expires = now + lease
        for row in taken:
            self.db.execute(
                """UPDATE events SET status = 'leased', lease_owner = ?, lease_expires_at = ?,
                   attempts = attempts + 1 WHERE id = ?""",
                (owner, expires, row["id"]),
            )
        fresh = self.db.query(
            f"SELECT * FROM events WHERE id IN ({','.join('?' * len(taken))}) ORDER BY id",
            [r["id"] for r in taken],
        )
        return Batch(
            session_key=key,
            owner=owner,
            events=[_event(r) for r in fresh],
            lease_expires_at=expires,
        )

    def _expired(self, now: float) -> Iterator[sqlite3.Row]:
        """Read a bounded page. Each row leaves the eligible set before the next read."""
        limit = 32
        while True:
            rows = self.db.query(
                """SELECT * FROM events
                   WHERE ((status='pending' AND available_at<=:now)
                     OR (status='leased' AND lease_expires_at<=:now
                         AND COALESCE(lease_owner,'') NOT IN (SELECT value FROM json_each(:held))))
                     AND (attempts>=:max_attempts OR created_at<:oldest)
                     AND done_at IS NULL LIMIT :limit""",
                {
                    "now": now,
                    "max_attempts": self.max_attempts,
                    "oldest": now - self.max_age_s,
                    "held": self._held_json(),
                    "limit": limit,
                },
            )
            yield from rows
            if len(rows) < limit:
                return

    def _reap(self, now: float) -> tuple[Batch, Callable[[], None]] | None:
        """Mark exhausted or expired claimable events dead (called inside `claim`).

        把耗尽重试次数或租约过期的可领取事件标成 dead（在 `claim` 里调用）。
        """
        self.db.execute(
            """UPDATE events SET status='done', lease_owner=NULL, lease_expires_at=NULL
               WHERE status='leased' AND done_at IS NOT NULL AND lease_expires_at<=?
                 AND COALESCE(lease_owner,'') NOT IN (SELECT value FROM json_each(?))""",
            (now, self._held_json()),
        )
        for row in self._expired(now):
            if self.review_exhausted is not None:
                review = self._review_exhausted(row, now)
                if isinstance(review, tuple):
                    # A failure on a later lease must not roll back this decision.
                    return review
                if review:
                    continue
            reason = (
                "exceeded max attempts"
                if row["attempts"] >= self.max_attempts
                else "expired before it could be processed"
            )
            self._mark_dead(row, reason, now)
        return None

    def _review_exhausted(
        self, row: sqlite3.Row, now: float
    ) -> bool | tuple[Batch, Callable[[], None]]:
        """Only for recovery inside claim's transaction. Never returns executable work."""
        assert self.review_exhausted is not None
        owner = "review-" + uuid.uuid4().hex
        until = now + self.lease_s
        cur = self.db.execute(
            """UPDATE events SET status='leased', lease_owner=?, lease_expires_at=?
               WHERE id=? AND status=? AND lease_owner IS ? AND attempts=? AND done_at IS NULL
                 AND ((status='pending' AND available_at<=?)
                     OR (status='leased' AND lease_expires_at<=?))""",
            (owner, until, row["id"], row["status"], row["lease_owner"], row["attempts"], now, now),
        )
        if cur.rowcount != 1:
            return True
        batch = Batch(row["session_key"], owner, [_event(row)], until)
        with self.holding(batch):
            handled = self.review_exhausted(batch)
            self.require_lease(batch)
            if callable(handled):
                return batch, handled
            if handled:
                self.complete(batch)
            return handled

    def _mark_dead(self, row: sqlite3.Row, reason: str, now: float) -> None:
        # Keep the generation until the worker settles a deferred dead-event notice.
        detail = f"{row['last_error']}; {reason}" if row["last_error"] else reason
        self.db.execute(
            """UPDATE events SET status = 'dead', last_error = ?, lease_owner = NULL,
               lease_expires_at = NULL, done_at = ? WHERE id = ?""",
            (detail, now, row["id"]),
        )
        self.db.execute(
            "INSERT OR IGNORE INTO dead_event_notices(event_id, created_at) VALUES (?, ?)",
            (row["id"], now),
        )

    def take_dead(self) -> list[Event]:
        """Terminal failures not yet settled by the worker. Call inside its notification tx.

        还没有被 worker 处理的终止性失败。在它的通知事务里调用。
        """
        rows = self.db.query(
            """SELECT e.* FROM events e JOIN dead_event_notices n ON n.event_id = e.id
               ORDER BY e.id"""
        )
        if not rows:
            return []
        ids = [row["id"] for row in rows]
        pinned = self.generations(ids)
        self._forget(ids)
        self.db.execute("DELETE FROM dead_event_notices")
        return [
            _event(row)
            for row in rows
            if row["kind"] != Kind.MESSAGE
            or self.generation is None
            or pinned.get(row["id"], 0) == self.generation(row["session_key"])
        ]

    def heartbeat(self, batch: Batch, lease_s: float | None = None) -> bool:
        """Extend the lease of a running batch. False means the lease was lost.

        延长一批正在运行的事件的租约。返回 False 表示租约已经丢了。
        """
        expires = self.clock.now() + (self.lease_s if lease_s is None else lease_s)
        with self.db.tx():
            if not self.owns(batch):
                return False
            cur = self.db.execute(
                f"""UPDATE events SET lease_expires_at = ?
                    WHERE id IN ({",".join("?" * len(batch.ids))})
                      AND status = 'leased' AND lease_owner = ?""",
                [expires, *batch.ids, batch.owner],
            )
        batch.lease_expires_at = expires
        return cur.rowcount == len(batch.ids)

    def complete(self, batch: Batch) -> None:
        now = self.clock.now()
        with self.db.tx():
            if not self.owns(batch):
                return
            self._forget(batch.ids)
            self.db.execute(
                f"""UPDATE events SET status = 'done', done_at = COALESCE(done_at, ?), lease_owner = NULL,
                    lease_expires_at = NULL
                    WHERE id IN ({",".join("?" * len(batch.ids))})
                      AND status = 'leased' AND lease_owner = ?""",
                [now, *batch.ids, batch.owner],
            )

    def failed_part(self, batch: Batch, ids: tuple[int, ...]) -> Batch:
        """Return unstarted siblings free of charge while still inside the failure transaction."""
        self.require_lease(batch)
        if not ids or not set(ids).issubset(batch.ids):
            raise ValueError("failure outside this claim")
        others = [e for e in batch.events if e.id not in ids]
        if others:
            self.release(Batch(batch.session_key, batch.owner, others, batch.lease_expires_at))
        failed = [e for e in batch.events if e.id in ids]
        return Batch(batch.session_key, batch.owner, failed, batch.lease_expires_at)

    def fail(
        self,
        batch: Batch,
        error: str,
        *,
        environmental: bool = False,
        retry_in: float | None = None,
        verification_pending: bool = False,
    ) -> list[Event]:
        """Return a batch to the queue after a failure (or kill it if it keeps failing).

        `environmental` failures (network down, rate limited, missing key) are not the
        event's fault: they do not use up an attempt.

        失败之后把一批事件放回队列（如果它一直失败，就杀掉它）。

        `environmental` 的失败（网断了、被限流、缺密钥）不是事件的错：它们不消耗一次尝试。
        """
        now = self.clock.now()
        retrying: list[Event] = []
        with self.db.tx():
            if not self.owns(batch):
                return retrying
            self._finish_marked(batch)
            for event in batch.events:
                event_id = event.id
                row = self.db.one(
                    "SELECT * FROM events WHERE id = ? AND status = 'leased' AND lease_owner = ?",
                    (event_id, batch.owner),
                )
                if row is None:
                    # 租约丢了；现在是别人拥有它
                    continue  # lease was lost; someone else owns it now
                attempts = row["attempts"] - (1 if environmental else 0)
                # An exhausted verification is reviewed without a new execution
                # allowance by _reap when the failed acknowledgement becomes due.
                if attempts >= self.max_attempts and not verification_pending:
                    self._mark_dead(row, f"{error}; exceeded max attempts", now)
                    continue
                delay = backoff_for(attempts) if retry_in is None else retry_in
                self.db.execute(
                    """UPDATE events SET status = 'pending', lease_owner = NULL,
                       lease_expires_at = NULL, available_at = ?, attempts = ?, last_error = ?
                       WHERE id = ?""",
                    (now + delay, attempts, error[:2000], event_id),
                )
                retrying.append(event)
        return retrying

    def live_responses(self, session_key: str) -> Iterator[Event]:
        """Only outstanding answers can still resume a saved run."""
        rows = self.db.query(
            """SELECT * FROM events WHERE session_key=? AND kind='approval_response'
               AND status IN ('pending','leased') AND done_at IS NULL""",
            (session_key,),
        )
        return map(_event, rows)

    def _discard(self, session_key: str, reason: str, batch: Batch | None = None) -> int:
        """Retire outstanding answers and their checkpoints in this same transaction."""
        responses = []
        if self.abandon_response and (batch is None or Kind.APPROVAL_RESPONSE in batch.kinds):
            responses = [
                event
                for event in self.live_responses(session_key)
                if batch is None or event.id in batch.ids
            ]
        where = "session_key=? AND status IN ('pending', 'leased')"
        params: list[Any] = [session_key]
        if batch is not None:
            where += " AND lease_owner=? AND id IN (SELECT value FROM json_each(?))"
            params.extend((batch.owner, dumps(batch.ids)))
        count = self.db.execute(
            f"""UPDATE events SET status='dead', last_error=?, lease_owner=NULL,
                lease_expires_at=NULL, done_at=? WHERE {where}""",
            (reason[:2000], self.clock.now(), *params),
        ).rowcount
        if self.abandon_response:
            for response in responses:
                self.abandon_response(response)
        return count

    def discard(self, batch: Batch, error: str) -> None:
        """Drop a batch for good without notifying anyone (an interactive caller shows the error).

        把一批事件彻底丢掉，不通知任何人（交互式的调用方会自己显示错误）。
        """
        with self.db.tx():
            if not self.owns(batch):
                return
            self._forget(batch.ids)
            self._finish_marked(batch)
            self._discard(batch.session_key, error, batch)

    def drop_pending(self, session_key: str, reason: str) -> int:
        """Kill every not-yet-finished event of a session (the owner pressed Ctrl-C).

        杀掉一个会话里所有还没完成的事件（主人按了 Ctrl-C）。
        """
        with self.db.tx():
            self.db.execute(
                """DELETE FROM kv WHERE key IN (SELECT 'inbox:g:' || id FROM events
                   WHERE session_key=? AND status IN ('pending','leased'))""",
                (session_key,),
            )
            self.db.execute(
                """UPDATE events SET status='done', lease_owner=NULL, lease_expires_at=NULL
                   WHERE session_key=? AND status='leased' AND done_at IS NOT NULL""",
                (session_key,),
            )
            return self._discard(session_key, reason)

    def expedite(self, error_like: str) -> int:
        """Make events that were put off because of a problem that is now fixed ready at once.

        `error_like` is an SQL LIKE pattern over the stored failure text (for example
        `%budget reached%` after the owner raised today's limit).

        让那些因为某个现在已经修好的问题而被推迟的事件，立刻变成就绪。

        `error_like` 是针对已存的失败文本的 SQL LIKE 模式（比如主人提高了今天的上限之后，用
        `%budget reached%`）。
        """
        now = self.clock.now()
        with self.db.tx():
            cur = self.db.execute(
                """UPDATE events SET available_at = ?
                   WHERE status = 'pending' AND available_at > ? AND last_error LIKE ?""",
                (now, now, error_like),
            )
        return cur.rowcount

    def release_leases(self) -> int:
        """Make every leased event claimable at once. Returns how many there were.

        For the process that has just taken the engine lock: no other worker exists, so a lease it
        finds belongs to one that died, and waiting for it to run out (minutes) would only keep
        the owner's message waiting. The attempt that was started stays used: a claim that never
        finished still counts toward the poison-pill limit.

        让每个已租出的事件立刻可被领取。返回一共有多少个。

        给刚刚拿到引擎锁的进程用：不会有别的 worker 存在，所以它发现的任何租约，都属于一个已经死掉的
        worker，而等它过期（要好几分钟）只会让主人的消息一直等着。已经开始的那次尝试仍然算作用掉了：
        一次从没完成的领取，也计入毒丸上限。
        """
        with self.db.tx():
            cur = self.db.execute(
                """UPDATE events SET status = CASE WHEN done_at IS NULL THEN 'pending' ELSE 'done' END,
                   lease_owner = NULL, lease_expires_at = NULL
                   WHERE status = 'leased'"""
            )
        return cur.rowcount

    def release(self, batch: Batch) -> None:
        """Give a batch back untouched (graceful shutdown): no attempt is consumed.

        把一批事件原样还回去（优雅关闭时）：不消耗任何尝试。
        """
        with self.db.tx():
            if not self.owns(batch):
                return
            self._finish_marked(batch)
            self.db.execute(
                f"""UPDATE events SET status = 'pending', lease_owner = NULL, lease_expires_at = NULL,
                    attempts = MAX(attempts - 1, 0)
                    WHERE id IN ({",".join("?" * len(batch.ids))})
                      AND status = 'leased' AND lease_owner = ?""",
                [*batch.ids, batch.owner],
            )

        # A graceful return refunds the attempt. The same owner could immediately
        # acquire it again with the same clock value and attempt number.
        batch.lost = True

    # ---- introspection -----------------------------------------------------------------
    # ---- 自省 ----
    def counts(self) -> dict[str, int]:
        rows = self.db.query("SELECT status, COUNT(*) AS n FROM events GROUP BY status")
        out = {"pending": 0, "leased": 0, "done": 0, "dead": 0}
        out.update({r["status"]: r["n"] for r in rows})
        return out

    def get(self, event_id: int) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM events WHERE id = ?", (event_id,))
        return dict(row) if row else None
