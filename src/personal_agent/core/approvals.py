"""Approvals: tool calls that wait for the owner, and the suspended runs that wait with them.

A run that reaches a call needing approval does not block a process. Its state is written to the
database, the owner is asked, and the process moves on (or exits). Whenever the owner answers,
possibly days later and after a restart, an `approval_response` event wakes the agent, which
restores the run and continues with the owner's decision in hand.

Nothing here executes a tool: it only records decisions. A decision that arrives after the owner
moved on (a newer message superseded the request) or after it expired is reported as such and
changes nothing.

审批：等待主人的工具调用，以及和它们一起等待的、被挂起的运行。

一次运行遇到需要审批的调用时，不会卡住一个进程。它的状态写进数据库，询问主人，然后进程继续往下走（或
者退出）。主人什么时候回答都行，哪怕过了几天、重启之后，一个 `approval_response` 事件会唤醒 agent，
它恢复这次运行，带着主人的决定继续往下做。

这里没有任何东西会执行工具：它只记录决定。一个在主人已经转向别处之后才到的决定（更新的消息取代了这个
请求），或者在请求过期之后才到的决定，会被如实报告，并且什么都不改变。
"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from personal_agent.clock import Clock, SystemClock
from personal_agent.core.events import Event, Kind, NewEvent, Trust
from personal_agent.core.inbox import Inbox
from personal_agent.core.sessions import DEFAULT_SESSION
from personal_agent.db import Database, dumps, loads
from personal_agent.security.sanitize import clipped, one_line, strip_invisible

PENDING, APPROVED, DENIED, EXPIRED, SUPERSEDED = (
    "pending",
    "approved",
    "denied",
    "expired",
    "superseded",
)

STORED_SUMMARY_CHARS = 2000
"""The most of one request that is kept and shown. `guard.summarize` stops sooner (and says so);
this is the limit for any other way of opening a request, so that none of them can show the owner
only the start of something long without telling them."""

INLINE_PREFIX = "inline:"
"""`call_id` of a request a tool opens *during* its own call, while the run keeps going (an MCP
server asking the owner for a value). Unlike an approval of a call, nothing is suspended: the tool
waits for the answer, and a request nobody answers is simply closed. A run is never resumed, nor
cancelled, because of one."""

DENIED_MESSAGE = (
    "The owner declined this action. Do not retry it; ask them how they would like to proceed."
)
EXPIRED_MESSAGE = (
    "The owner did not answer the approval request in time, so this action was not taken. "
    "Do not retry it unless the owner asks again."
)
SUPERSEDED_MESSAGE = (
    "Not executed: the owner sent a new message before answering the approval request."
)
UNAVAILABLE_MESSAGE = (
    "Not executed: the owner approved this action, but the tool is not available right now "
    "(for example its server is down). Nothing was done. Tell the owner, and offer to try again later."
)


@dataclass(frozen=True)
class Approval:
    id: int
    run_id: str
    session_key: str
    call_id: str
    tool: str
    summary: str
    status: str
    created_at: float
    expires_at: float
    decided_at: float | None = None
    decided_by: str | None = None
    note: str | None = None

    @property
    def inline(self) -> bool:
        """The owner is asked while a tool waits, not before a call is allowed (see INLINE_PREFIX).

        主人是在工具等待的时候被询问，而不是在允许一次调用之前（见 INLINE_PREFIX）。
        """
        return self.call_id.startswith(INLINE_PREFIX)

    def rejection_message(self) -> str:
        base = EXPIRED_MESSAGE if self.status == EXPIRED else DENIED_MESSAGE
        if self.status == DENIED and self.note:
            base += f" The owner said: {self.note}"
        return base


@dataclass(frozen=True)
class PendingCall:
    call_id: str
    tool: str
    summary: str


@dataclass(frozen=True)
class DecideResult:
    approval: Approval | None
    changed: bool
    resume_queued: bool
    message: str


@dataclass(frozen=True)
class SavedRun:
    run_id: str
    session_key: str
    state: str
    meta: dict[str, Any]
    generation: int

    def accepts(self, event: Event) -> bool:
        """An old response may neither resume nor abandon a newer suspension.

        旧的响应既不能恢复、也不能放弃一次更新的挂起。
        """
        if (
            event.session_key != self.session_key
            or event.kind != Kind.APPROVAL_RESPONSE
            or event.trust != Trust.OWNER
            or event.source != "approval"
            or event.payload.get("run_id") != self.run_id
        ):
            return False
        # Early checkpoints recorded the round in the idempotency key only.
        # If present, it must match both the run and the suspended round.
        if event.external_id is not None:
            expected = f"resume:{self.run_id}:{self.generation}"
            legacy = self.generation == 1 and event.external_id == f"resume:{self.run_id}"
            if event.external_id != expected and not legacy:
                return False
        if "generation" not in event.payload:
            return self.generation == 1 or event.external_id is not None
        generation = event.payload["generation"]
        return type(generation) is int and generation == self.generation


def _approval(row: sqlite3.Row) -> Approval:
    return Approval(
        id=row["id"],
        run_id=row["run_id"],
        session_key=row["session_key"],
        call_id=row["call_id"],
        tool=row["tool"],
        summary=row["summary"],
        status=row["status"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        decided_at=row["decided_at"],
        decided_by=row["decided_by"],
        note=row["note"],
    )


class Approvals:
    def __init__(
        self, db: Database, inbox: Inbox, *, clock: Clock | None = None, timeout_hours: float = 12.0
    ) -> None:
        self.db = db
        self.inbox = inbox
        self.clock = clock or SystemClock()
        self.timeout_s = timeout_hours * 3600

    # ---- creating ---------------------------------------------------------------------
    # ---- 创建 ----
    def create(self, run_id: str, session_key: str, calls: Sequence[PendingCall]) -> list[Approval]:
        """Open one approval per call. Safe to repeat for the same run and call.

        每次调用开一个审批。对同一次运行、同一次调用重复执行是安全的。
        """
        now = self.clock.now()
        created: list[Approval] = []
        with self.db.tx():
            for call in calls:
                self.db.execute(
                    """INSERT OR IGNORE INTO approvals
                       (run_id, session_key, call_id, tool, summary, created_at, expires_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        run_id,
                        session_key,
                        call.call_id,
                        call.tool,
                        clipped(plain(call.summary), STORED_SUMMARY_CHARS),
                        now,
                        now + self.timeout_s,
                    ),
                )
                row = self.db.row(
                    "SELECT * FROM approvals WHERE run_id = ? AND call_id = ?",
                    (run_id, call.call_id),
                )
                created.append(_approval(row))
        return created

    # ---- asking while a tool waits ----------------------------------------------------
    # ---- 工具等待期间的询问 ----
    def open_inline(
        self,
        run_id: str,
        session_key: str,
        *,
        tool: str,
        summary: str,
        key: str,
        wait_s: float,
    ) -> Approval:
        """Open a request that a running tool waits on (see INLINE_PREFIX). It expires after
        `wait_s`; `key` tells one request of a call from another.

        开一个正在运行的工具在等的请求（见 INLINE_PREFIX）。它在 `wait_s` 之后过期；`key` 用来区分同一次
        调用里的不同请求。
        """
        now = self.clock.now()
        call_id = f"{INLINE_PREFIX}{key}"
        with self.db.tx():
            self.db.execute(
                """INSERT OR IGNORE INTO approvals
                   (run_id, session_key, call_id, tool, summary, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    run_id,
                    session_key,
                    call_id,
                    tool,
                    clipped(plain(summary), STORED_SUMMARY_CHARS),
                    now,
                    now + wait_s,
                ),
            )
            row = self.db.row(
                "SELECT * FROM approvals WHERE run_id = ? AND call_id = ?", (run_id, call_id)
            )
        return _approval(row)

    async def wait_inline(self, approval_id: int, *, poll_s: float = 0.4) -> Approval:
        """Wait until the owner answers a request opened by `open_inline`, or it expires.

        Polls the database, so an answer given from any channel, or another process, is seen.
        A request nobody answers in time is closed as expired here, with nothing else changed.

        等到主人回答 `open_inline` 开出的请求，或者它过期。

        轮询数据库，所以从任何渠道、任何进程里给出的回答都能看到。一个没人及时回答的请求，会在这里被
        关闭成已过期，其余什么都不变。
        """
        while True:
            current = self.get(approval_id)
            if current is None:
                raise LookupError(f"approval #{approval_id} is gone")
            if current.status != PENDING:
                return current
            now = self.clock.now()
            if now >= current.expires_at:
                with self.db.tx():
                    again = self.get(approval_id)
                    if again is not None and again.status == PENDING:
                        self._close(approval_id, EXPIRED, now, "timeout", None)
                return self.get(approval_id) or current
            await asyncio.sleep(min(poll_s, max(0.01, current.expires_at - now)))

    def close_inline(self, approval_id: int, *, reason: str) -> None:
        """Close a request nobody will answer any more (its tool call ended or was cancelled).

        关闭一个没人会再回答的请求（它的工具调用已经结束或被取消）。
        """
        with self.db.tx():
            current = self.get(approval_id)
            if current is not None and current.status == PENDING:
                self._close(approval_id, SUPERSEDED, self.clock.now(), "system", reason)

    def supersede_inline(self, session_key: str) -> int:
        """The owner wrote something else: questions a running tool is waiting on are closed, so
        the tool carries on (as if cancelled) and the new message is not held up behind them.

        主人写了别的东西：运行中的工具正在等的问题被关闭，工具接着往下走（就像被取消了一样），新消息
        也不会被它们挡在后面。
        """
        with self.db.tx():
            rows = self.db.query(
                "SELECT id FROM approvals WHERE session_key = ? AND status = 'pending' "
                "AND call_id LIKE ?",
                (session_key, f"{INLINE_PREFIX}%"),
            )
            now = self.clock.now()
            for row in rows:
                self._close(row["id"], SUPERSEDED, now, "system", "superseded by a new message")
        return len(rows)

    # ---- reading ----------------------------------------------------------------------
    # ---- 读取 ----
    def get(self, approval_id: int) -> Approval | None:
        row = self.db.one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
        return _approval(row) if row else None

    def for_run(self, run_id: str) -> list[Approval]:
        rows = self.db.query("SELECT * FROM approvals WHERE run_id = ? ORDER BY id", (run_id,))
        return [_approval(r) for r in rows]

    def pending(self, session_key: str | None = None) -> list[Approval]:
        if session_key:
            rows = self.db.query(
                "SELECT * FROM approvals WHERE status = 'pending' AND session_key = ? ORDER BY id",
                (session_key,),
            )
        else:
            rows = self.db.query("SELECT * FROM approvals WHERE status = 'pending' ORDER BY id")
        return [_approval(r) for r in rows]

    def recent(self, limit: int = 20) -> list[Approval]:
        rows = self.db.query("SELECT * FROM approvals ORDER BY id DESC LIMIT ?", (limit,))
        return [_approval(r) for r in rows]

    def is_approved(self, run_id: str, call_id: str) -> bool:
        return (
            self.db.one(
                "SELECT 1 FROM approvals WHERE run_id = ? AND call_id = ? AND status = 'approved'",
                (run_id, call_id),
            )
            is not None
        )

    def suspended_call_ids(self, session_key: str) -> set[str]:
        """Tool calls of this session that belong to a suspended run and will be answered when
        that run resumes. Crash repair must leave them alone.

        这个会话里属于某次被挂起的运行的工具调用，会在那次运行恢复时得到回答。崩溃修复必须放过它们。
        """
        rows = self.db.query(
            """SELECT a.call_id FROM approvals a JOIN run_states s ON s.run_id = a.run_id
               WHERE a.session_key = ?""",
            (session_key,),
        )
        return {r["call_id"] for r in rows}

    # ---- deciding ---------------------------------------------------------------------
    # ---- 决定 ----
    def decide(
        self, approval_id: int, approve: bool, *, by: str, note: str | None = None
    ) -> DecideResult:
        with self.db.tx():
            row = self.db.one("SELECT * FROM approvals WHERE id = ?", (approval_id,))
            if row is None:
                return DecideResult(None, False, False, f"There is no approval #{approval_id}.")
            current = _approval(row)
            if current.status != PENDING:
                return DecideResult(
                    current,
                    False,
                    False,
                    f"Approval #{approval_id} is already {current.status}"
                    + (
                        "; the agent moved on after your newer message."
                        if current.status == SUPERSEDED
                        else "."
                    ),
                )
            now = self.clock.now()
            if now >= current.expires_at:
                self._close(current.id, EXPIRED, now, "timeout", None)
                queued = self._queue_resume_if_done(current.run_id, current.session_key)
                return DecideResult(
                    self.get(current.id),
                    False,
                    queued,
                    f"Approval #{approval_id} expired before it was answered; the action was not taken.",
                )
            self._close(
                current.id, APPROVED if approve else DENIED, now, by, (note or "").strip() or None
            )
            queued = self._queue_resume_if_done(current.run_id, current.session_key)
            verb = "Approved" if approve else "Denied"
            return DecideResult(self.get(current.id), True, queued, f"{verb} #{approval_id}.")

    def expire_due(self) -> list[Approval]:
        """Close approvals nobody answered in time and wake the runs waiting on them.

        关闭没人及时回答的审批，并唤醒等着它们的运行。
        """
        now = self.clock.now()
        expired: list[Approval] = []
        with self.db.tx():
            rows = self.db.query(
                "SELECT * FROM approvals WHERE status = 'pending' AND expires_at <= ? ORDER BY id",
                (now,),
            )
            for row in rows:
                approval = _approval(row)
                self._close(approval.id, EXPIRED, now, "timeout", None)
                expired.append(approval)
            for run_id, session_key in {(a.run_id, a.session_key) for a in expired}:
                self._queue_resume_if_done(run_id, session_key)
        return [self.get(a.id) or a for a in expired]

    def supersede_session(self, session_key: str) -> list[Approval]:
        """The owner sent a new message: requests still waiting are closed, never executed.

        主人发了新消息：仍在等待的请求被关闭，绝不会被执行。
        """
        now = self.clock.now()
        with self.db.tx():
            # Requests a running tool waits on (`inline:`) are not here: their run is not
            # suspended, so there is nothing to cancel; `supersede_inline` closes them.
            # 正在运行的工具等着的请求（`inline:`）不在这里：它们的运行没有被挂起，没什么可取消的；
            # 它们由 `supersede_inline` 关闭。
            rows = self.db.query(
                """SELECT * FROM approvals WHERE session_key = ? AND call_id NOT LIKE ? AND
                   (status = 'pending' OR (status = 'superseded' AND EXISTS (
                       SELECT 1 FROM run_states WHERE run_states.run_id = approvals.run_id)))
                   ORDER BY id""",
                (session_key, f"{INLINE_PREFIX}%"),
            )
            for row in rows:
                self._close(row["id"], SUPERSEDED, now, "system", "superseded by a new message")
        return [self.get(r["id"]) or _approval(r) for r in rows]

    def _close(self, approval_id: int, status: str, at: float, by: str, note: str | None) -> None:
        self.db.execute(
            "UPDATE approvals SET status = ?, decided_at = ?, decided_by = ?, note = ? WHERE id = ?",
            (status, at, by, note, approval_id),
        )

    def _queue_resume_if_done(self, run_id: str, session_key: str) -> bool:
        """Once every approval of a run is answered, queue the event that resumes it.

        一次运行的所有审批都有了回答之后，把恢复它的事件排进队列。
        """
        waiting = self.db.scalar(
            "SELECT COUNT(*) FROM approvals WHERE run_id = ? AND status = 'pending'",
            (run_id,),
            default=0,
        )
        saved = self.load_run(run_id)
        if waiting or saved is None:
            return False
        # A run can be suspended again after it resumes (the next call may also need approval),
        # so the idempotency key must differ per round: each round adds approvals.
        # 一次运行恢复之后还可能再次被挂起（下一次调用也可能需要审批），所以幂等键必须每一轮都不一样：
        # 每一轮都会新增审批。
        round_no = saved.generation
        self.inbox.add(
            NewEvent(
                source="approval",
                kind=Kind.APPROVAL_RESPONSE,
                session_key=session_key,
                payload={"run_id": run_id, "generation": round_no},
                external_id=f"resume:{run_id}:{round_no}",
                trust=Trust.OWNER,
            )
        )
        return True

    # ---- suspended runs ---------------------------------------------------------------
    # ---- 被挂起的运行 ----
    def save_run(self, run_id: str, session_key: str, state: str, meta: dict[str, Any]) -> None:
        with self.db.tx():
            generation = max(
                1,
                int(
                    self.db.scalar(
                        "SELECT COUNT(*) FROM approvals WHERE run_id = ?", (run_id,), default=0
                    )
                ),
            )
            self.db.execute(
                """INSERT OR REPLACE INTO run_states(run_id, session_key, state, meta, created_at, generation)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (run_id, session_key, state, dumps(meta), self.clock.now(), generation),
            )

    def load_run(self, run_id: str) -> SavedRun | None:
        row = self.db.one("SELECT * FROM run_states WHERE run_id = ?", (run_id,))
        if row is None:
            return None
        return SavedRun(
            row["run_id"],
            row["session_key"],
            row["state"],
            loads(row["meta"], {}),
            row["generation"],
        )

    def abandoned_run(self, event: Event) -> SavedRun | None:
        """Only the last discarded answer for a fully decided round retires the run."""
        saved = self.load_run(str(event.payload.get("run_id") or ""))
        if saved is None or not saved.accepts(event):
            return None
        if any(a.status == "pending" for a in self.for_run(saved.run_id)):
            return None
        if any(saved.accepts(other) for other in self.inbox.live_responses(event.session_key)):
            return None
        return saved

    def drop_run(self, run_id: str) -> None:
        with self.db.tx():
            self.db.execute("DELETE FROM run_states WHERE run_id = ?", (run_id,))


def plain(summary: str) -> str:
    """A summary as it may be stored and shown: on one line, with nothing in it that hides or
    reorders text or acts on a terminal. It was made so already (`guard.summarize`); doing it
    again here costs nothing and means that no way of creating a request can do otherwise.

    一份摘要，处理成可以存储和显示的样子：只占一行，里面没有任何会隐藏或重排文字、或者对终端起作用的
    东西。它本来就已经是这样做出来的（`guard.summarize`）；在这里再做一遍不花什么，却保证了无论用什
    么办法创建请求，都不会例外。
    """
    return one_line(strip_invisible(summary, formatting=True))


def listing(approvals: Sequence[Approval]) -> str:
    """The requests as a block of code, one line each, whole.

    A code block shows text as it is, in every place a message can end up (a terminal, a phone's
    chat, the web page): nothing in a summary can turn into a link or a heading, or look like a line
    of the message around it. Each line begins with `#id tool:`, so no line of it can be the one
    that ends the block.

    把这些请求放在一个代码块里，每个请求一行，完整地写出来。

    代码块在消息可能到达的每个地方（终端、手机上的聊天、网页）都按原样显示文字：摘要里的任何东西，都
    变不成链接或标题，也不会看起来像周围那条消息里的一行。每一行都以 `#id tool:` 开头，所以其中没有
    哪一行能充当结束代码块的那一行。
    """
    lines = [f"#{a.id} {a.tool}: {plain(a.summary)}" for a in approvals]
    return "```\n" + "\n".join(lines) + "\n```"


def request_text(approvals: Sequence[Approval]) -> str:
    """The message that asks the owner: what is to be approved, whole, then how to answer.

    向主人提问的那条消息：要批准的是什么（完整地写），然后是怎么回答。
    """
    ids = " ".join(str(a.id) for a in approvals)
    first = approvals[0].id
    lines = ["I need your approval before I continue:", "", listing(approvals), ""]
    lines.append(
        f"Reply `/approve {first}` or `/deny {first}`"
        + (" (and likewise for the others)." if len(approvals) > 1 else ".")
    )
    if len(approvals) > 1:
        # `all` means what is waiting in the conversation it is typed in; these may be from
        # another one (a timer's run, a webhook's), so the numbers are named.
        # `all` 指的是在它被输入的那个对话里正在等的；这些可能来自另一个对话（定时任务的运行、
        # webhook 的运行），所以要点出编号。
        everything = "all" if all(a.session_key == DEFAULT_SESSION for a in approvals) else ids
        lines.append(f"Or answer them together: `/approve {everything}` / `/deny {everything}`.")
    return "\n".join(lines)


_APPROVAL_ID = re.compile(r"#?(\d+)$")


def split_targets(words: Sequence[str]) -> tuple[list[str], str | None]:
    """ "3 4 not now" -> (["3", "4"], "not now"): leading numbers (or "all") pick the requests,
    whatever follows is the note for the agent.

    "3 4 not now" -> (["3", "4"], "not now")：开头的数字（或 "all"）选出请求，后面跟的是给 agent 的
    备注。
    """
    targets: list[str] = []
    for index, word in enumerate(words):
        if word.lower() == "all" or _APPROVAL_ID.match(word):
            targets.append(word.lower())
        else:
            return targets, " ".join(words[index:])
    return targets, None


NOTHING_WAITING = "Nothing is waiting for your answer."


def elsewhere(pending: Sequence[Approval], *, skip: Sequence[int] = ()) -> str:
    """The waiting requests that are not part of an answer, as the owner can name them.

    不属于这次回答的、等待中的请求，按主人能点名的方式给出。
    """
    return ", ".join(
        f"#{a.id} ({clipped(plain(a.session_key), 40)})" for a in pending if a.id not in skip
    )


def choose_approvals(
    pending: Sequence[Approval], targets: Sequence[str], *, session_key: str | None = None
) -> tuple[list[int] | None, str | None]:
    """Which requests an owner's `/approve` or `/deny` means.

    Returns (ids, None), or (None, a sentence saying why it is not clear). A number is passed on
    even when that request is no longer waiting (a button pressed on an old message): `decide`
    then says what became of it, which is more use than "nothing is waiting".

    `all` is what is waiting in the conversation it is said in (`session_key`), not whatever else
    the agent has asked about meanwhile: a request raised by a timer's run or by a webhook is
    answered by naming it. Said where there is no conversation (the command line) it is all.

    主人的 `/approve` 或 `/deny` 指的是哪些请求。

    返回 (ids, None)，或者 (None, 一句说明为什么不清楚的话)。即使那个请求已经不在等了（在旧消息上按
    了按钮），数字也会照样传下去：`decide` 会说明它后来怎么样了，这比“没有任何东西在等”更有用。

    `all` 指的是在它被说出的那个对话（`session_key`）里正在等的，而不是 agent 在这期间问的别的东西：
    由定时任务的运行或 webhook 发起的请求，要靠点名来回答。在没有对话的地方（命令行）说，就是全部。
    """
    if "all" in targets:
        # A question a tool is waiting on (`inline:`) is answered by number: "all" must never say
        # yes to a value, a link or a consent the owner has not looked at.
        # 工具正在等的问题（`inline:`）要按编号回答：“all”绝不能替主人对一个没看过的值、链接或同意
        # 说“是”。
        here = [a for a in pending if not a.inline and session_key in (None, a.session_key)]
        if here:
            return [a.id for a in here], None
        asked = [a for a in pending if a.inline and session_key in (None, a.session_key)]
        if asked:
            return None, (
                "What is waiting here is a question, not an action. Answer it by number: "
                + ", ".join(f"#{a.id}" for a in asked)
                + "."
            )
        if pending:
            return None, (
                "Nothing is waiting in this conversation. Waiting elsewhere: "
                f"{elsewhere(pending)}. Name one to answer it."
            )
        return None, NOTHING_WAITING
    named = [int(m.group(1)) for t in targets if (m := _APPROVAL_ID.match(t))]
    if named:
        return named, None
    if not pending:
        return None, NOTHING_WAITING
    if len(pending) == 1:
        return [pending[0].id], None
    ids = ", ".join(f"#{a.id}" for a in pending)
    return None, f"Several actions are waiting ({ids}): name one, or say `all`."
