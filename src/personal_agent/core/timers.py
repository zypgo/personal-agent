"""Timers: the agent's way of waking itself (follow-ups) and the owner's recurring schedules.

Two kinds, one table:
- `followup`: fires once at a given moment, then is done ("check on this tomorrow at 9").
- `schedule`: a cron expression evaluated in a time zone ("every weekday at 08:00").

Firing writes an event into the inbox and advances the timer in the same transaction, so a crash
cannot fire twice or lose a firing, and two processes ticking at once produce one event
(the event's `external_id` is `timer:<id>:<due>`).

If the computer was asleep, a schedule never "catches up" with a pile of missed runs: it fires at
most once for the whole gap, or skips it, depending on its misfire policy.

定时器：agent 唤醒自己的办法（跟进），也是主人的周期性计划。

两种，一张表：
- `followup`：在给定的时刻触发一次，然后就结束了（“明天九点再看一下这个”）。
- `schedule`：一个在某个时区里计算的 cron 表达式（“每个工作日 08:00”）。

触发时往收件箱写一个事件，并在同一个事务里推进定时器，所以崩溃不会让它触发两次，也不会丢掉一次触发，
两个进程同时走时，也只产生一个事件（事件的 `external_id` 是 `timer:<id>:<due>`）。

如果电脑睡着了，计划绝不会“补”一堆错过的运行：对整段空档，它最多触发一次，或者跳过，取决于它的错过策
略。
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from croniter import CroniterError, croniter

from personal_agent.clock import Clock, SystemClock, format_local, get_tz, load_zone
from personal_agent.config import SchedulerConfig
from personal_agent.core.events import Kind, NewEvent, Trust
from personal_agent.core.inbox import Inbox
from personal_agent.db import Database

log = logging.getLogger(__name__)

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
MAX_PROMPT_CHARS = 4000
MAX_FOLLOWUP_DAYS = 366
# 一个真正的表达式不到 60 个字符；一兆字节的就不是计划了
MAX_CRON_CHARS = 120  # a real expression is under 60; a megabyte of one is not a schedule
# 一个被拒绝的表达式，在错误消息里最多重复多少
SHOWN_CRON_CHARS = 60  # how much of a refused expression an error message repeats


class TimerError(ValueError):
    """The request is invalid; the message is written for the person (or model) who made it.

    请求无效；消息是写给提出请求的人（或模型）看的。
    """


@dataclass(frozen=True)
class Timer:
    id: int
    name: str
    kind: str
    cron: str | None
    tz: str | None
    due_at: float
    prompt: str
    session_key: str
    trust: Trust
    status: str
    misfire: str
    created_by: str
    created_at: float
    last_fired_at: float | None
    fire_count: int


@dataclass(frozen=True)
class Fired:
    timer: Timer
    event_id: int | None
    """None when the firing was skipped by the misfire policy."""
    late_s: float
    skipped: bool = False


def _timer(row: sqlite3.Row) -> Timer:
    return Timer(
        id=row["id"],
        name=row["name"],
        kind=row["kind"],
        cron=row["cron"],
        tz=row["tz"],
        due_at=row["due_at"],
        prompt=row["prompt"],
        session_key=row["session_key"],
        trust=Trust(row["trust"]),
        status=row["status"],
        misfire=row["misfire"],
        created_at=row["created_at"],
        created_by=row["created_by"],
        last_fired_at=row["last_fired_at"],
        fire_count=row["fire_count"],
    )


def next_fire(cron: str, tz_name: str, after: float) -> float:
    """The first firing of `cron` (evaluated in `tz_name`) strictly after `after`.

    When the clocks go back an hour, that hour happens twice. A schedule that names its hours
    ("daily at 01:30") fires in the first pass only, so it runs once that day, as cron itself does;
    one that fires every hour or every few minutes keeps its pace through both passes.

    `cron`（在 `tz_name` 里计算）严格晚于 `after` 的第一次触发。

    时钟回拨一小时时，那一小时会出现两次。写明了几点的计划（“每天 01:30”）只在第一遍触发，所以那天只
    跑一次，和 cron 本身一样；每小时或每隔几分钟触发的计划，则在两遍中都保持它的节奏。
    """
    walker = croniter(cron, datetime.fromtimestamp(after, load_zone(tz_name)))
    names_its_hours = croniter.expand(cron)[0][1] != ["*"]
    while True:
        candidate = walker.get_next(datetime)
        if candidate.fold == 0 or not names_its_hours:
            return candidate.timestamp()


class Timers:
    def __init__(
        self,
        db: Database,
        inbox: Inbox,
        cfg: SchedulerConfig,
        *,
        clock: Clock | None = None,
        default_tz: str = "UTC",
    ) -> None:
        self.db = db
        self.inbox = inbox
        self.cfg = cfg
        self.clock = clock or SystemClock()
        self.default_tz = default_tz

    # ---- creating ---------------------------------------------------------------------
    # ---- 创建 ----
    def add_followup(
        self,
        *,
        name: str,
        prompt: str,
        due_at: float,
        session_key: str | None = None,
        trust: Trust = Trust.OWNER,
        created_by: str = "agent",
    ) -> Timer:
        self._plan_followup(due_at)
        return self._insert(
            name=name,
            kind="followup",
            cron=None,
            tz=None,
            due_at=due_at,
            prompt=prompt,
            session_key=session_key,
            trust=trust,
            misfire="fire_once",
            created_by=created_by,
        )

    def add_schedule(
        self,
        *,
        name: str,
        prompt: str,
        cron: str,
        tz: str | None = None,
        session_key: str | None = None,
        trust: Trust = Trust.OWNER,
        created_by: str = "agent",
        misfire: str = "fire_once",
    ) -> Timer:
        cron, tz_name = self._plan_schedule(cron, tz, misfire)
        return self._insert(
            name=name,
            kind="schedule",
            cron=cron,
            tz=tz_name,
            due_at=next_fire(cron, tz_name, self.clock.now()),
            prompt=prompt,
            session_key=session_key,
            trust=trust,
            misfire=misfire,
            created_by=created_by,
        )

    # ---- validation without side effects ------------------------------------------------
    # ---- 没有副作用的校验 ----
    def _plan_followup(self, due_at: float) -> None:
        now = self.clock.now()
        if due_at < now - 1:
            raise TimerError("that time is in the past")
        if due_at > now + MAX_FOLLOWUP_DAYS * 86400:
            raise TimerError(f"a follow-up cannot be more than {MAX_FOLLOWUP_DAYS} days away")

    def _plan_schedule(
        self, cron: str, tz: str | None, misfire: str = "fire_once"
    ) -> tuple[str, str]:
        tz_name = tz or self.default_tz
        try:
            load_zone(tz_name)
        except ValueError as exc:
            raise TimerError(str(exc)) from exc
        cron = " ".join(cron.split())
        if len(cron) > MAX_CRON_CHARS or len(cron.split()) != 5 or not croniter.is_valid(cron):
            shown = cron if len(cron) <= SHOWN_CRON_CHARS else cron[:SHOWN_CRON_CHARS] + "..."
            raise TimerError(
                f"{shown!r} is not a valid 5-field cron expression (minute hour day month weekday)"
            )
        if misfire not in ("fire_once", "skip"):
            raise TimerError("misfire must be 'fire_once' or 'skip'")
        try:
            self._check_interval(cron, tz_name, self.clock.now())
        # 格式没错，但没有任何一个日期满足它："0 0 31 2 *"
        except CroniterError as exc:  # well formed, but no date satisfies it: "0 0 31 2 *"
            raise TimerError(f"{cron!r} would never fire: there is no date it matches") from exc
        return cron, tz_name

    @staticmethod
    def _check_name_and_prompt(name: str, prompt: str) -> tuple[str, str]:
        name = name.strip()
        if not NAME_RE.match(name) or name.isdigit():
            raise TimerError(
                "name must be 1-64 characters: lowercase letters, digits, '-', '_' or '.', "
                "starting with a letter or digit, and not only digits"
            )
        prompt = prompt.strip()
        if not prompt:
            raise TimerError("the prompt (what to do when it fires) cannot be empty")
        if len(prompt) > MAX_PROMPT_CHARS:
            raise TimerError(
                f"the prompt is {len(prompt)} characters; the limit is {MAX_PROMPT_CHARS}"
            )
        return name, prompt

    def _check_room(self, name: str) -> None:
        live = self.db.scalar(
            "SELECT COUNT(*) FROM timers WHERE status IN ('active', 'paused')", default=0
        )
        if live >= self.cfg.max_timers:
            raise TimerError(
                f"there are already {live} timers (limit {self.cfg.max_timers}); cancel some first"
            )
        taken = self.db.one(
            "SELECT 1 FROM timers WHERE name = ? AND status IN ('active', 'paused')", (name,)
        )
        if taken:
            raise TimerError(f"a timer named {name!r} already exists")

    def check_followup(self, name: str, prompt: str, due_at: float) -> str | None:
        """Why `add_followup` would refuse these arguments right now, or None. Changes nothing.

        `add_followup` 现在为什么会拒绝这些参数，没有则返回 None。不改变任何东西。
        """
        try:
            self._plan_followup(due_at)
            checked, _ = self._check_name_and_prompt(name, prompt)
            self._check_room(checked)
        except TimerError as exc:
            return str(exc)
        return None

    def check_schedule(
        self, name: str, prompt: str, cron: str, tz: str | None = None
    ) -> str | None:
        """Why `add_schedule` would refuse these arguments right now, or None. Changes nothing.

        `add_schedule` 现在为什么会拒绝这些参数，没有则返回 None。不改变任何东西。
        """
        try:
            self._plan_schedule(cron, tz)
            checked, _ = self._check_name_and_prompt(name, prompt)
            self._check_room(checked)
        except TimerError as exc:
            return str(exc)
        return None

    def _check_interval(self, cron: str, tz_name: str, now: float) -> None:
        """Reject schedules that would fire more often than allowed (each firing costs money).

        拒绝触发得比允许的更频繁的计划（每次触发都要花钱）。
        """
        t, smallest = now, float("inf")
        previous = None
        for _ in range(6):
            t = next_fire(cron, tz_name, t)
            if previous is not None:
                smallest = min(smallest, t - previous)
            previous = t
        if smallest < self.cfg.min_interval_s:
            raise TimerError(
                f"that schedule can fire every {int(smallest)}s; the minimum gap is "
                f"{self.cfg.min_interval_s}s"
            )

    def _insert(
        self,
        *,
        name: str,
        kind: str,
        cron: str | None,
        tz: str | None,
        due_at: float,
        prompt: str,
        session_key: str | None,
        trust: Trust,
        misfire: str,
        created_by: str,
    ) -> Timer:
        name, prompt = self._check_name_and_prompt(name, prompt)
        with self.db.tx():
            self._check_room(name)
            try:
                new_id = self.db.insert(
                    """INSERT INTO timers (name, kind, cron, tz, due_at, prompt, session_key, trust,
                                           misfire, created_by, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        name,
                        kind,
                        cron,
                        tz,
                        due_at,
                        prompt,
                        session_key or f"timer:{name}",
                        trust.value,
                        misfire,
                        created_by,
                        self.clock.now(),
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise TimerError(f"a timer named {name!r} already exists") from exc
            row = self.db.row("SELECT * FROM timers WHERE id = ?", (new_id,))
        return _timer(row)

    # ---- managing ---------------------------------------------------------------------
    # ---- 管理 ----
    def get(self, ref: str | int) -> Timer | None:
        if isinstance(ref, int) or str(ref).isdigit():
            row = self.db.one("SELECT * FROM timers WHERE id = ?", (int(ref),))
        else:
            row = self.db.one(
                "SELECT * FROM timers WHERE name = ? ORDER BY id DESC LIMIT 1", (str(ref),)
            )
        return _timer(row) if row else None

    def cancel(self, ref: str | int) -> bool:
        timer = self.get(ref)
        if timer is None or timer.status not in ("active", "paused"):
            return False
        with self.db.tx():
            cur = self.db.execute(
                "UPDATE timers SET status = 'cancelled' WHERE id = ? AND status IN ('active','paused')",
                (timer.id,),
            )
        return cur.rowcount == 1

    def pause(self, ref: str | int) -> bool:
        timer = self.get(ref)
        if timer is None:
            return False
        with self.db.tx():
            cur = self.db.execute(
                "UPDATE timers SET status = 'paused' WHERE id = ? AND status = 'active'",
                (timer.id,),
            )
        return cur.rowcount == 1

    def resume(self, ref: str | int) -> bool:
        """Un-pause. A schedule continues from the next regular time (no backlog).

        取消暂停。计划从下一个正常时间继续（不补积压）。
        """
        timer = self.get(ref)
        if timer is None or timer.status != "paused":
            return False
        due = self._next_due(timer, self.clock.now()) if timer.kind == "schedule" else timer.due_at
        with self.db.tx():
            self.db.execute(
                "UPDATE timers SET status = 'active', due_at = ? WHERE id = ? AND status = 'paused'",
                (due, timer.id),
            )
        return True

    # ---- firing -----------------------------------------------------------------------
    # ---- 触发 ----
    def next_due(self) -> float | None:
        value = self.db.scalar("SELECT MIN(due_at) FROM timers WHERE status = 'active'")
        return None if value is None else float(value)

    def tick(self) -> list[Fired]:
        """Fire everything that is due. Safe to call from several processes at once.

        触发所有到期的。可以放心地同时从多个进程调用。
        """
        now = self.clock.now()
        fired: list[Fired] = []
        for candidate in self.db.query(
            "SELECT id FROM timers WHERE status = 'active' AND due_at <= ? ORDER BY due_at, id",
            (now,),
        ):
            result = self._fire(candidate["id"], now)
            if result is not None:
                fired.append(result)
        return fired

    def _fire(self, timer_id: int, now: float) -> Fired | None:
        with self.db.tx():
            # Re-read inside the transaction: another process may have fired it a moment ago.
            # 在事务里重新读一遍：另一个进程可能刚刚触发过它。
            row = self.db.one(
                "SELECT * FROM timers WHERE id = ? AND status = 'active' AND due_at <= ?",
                (timer_id, now),
            )
            if row is None:
                return None
            timer = _timer(row)
            late = max(0.0, now - timer.due_at)
            skipped = (
                timer.kind == "schedule"
                and timer.misfire == "skip"
                and late > self.cfg.misfire_grace_s
            )
            event_id = None
            if not skipped:
                event_id = self.inbox.add(self._event(timer, late)).id
            if timer.kind == "followup":
                self.db.execute(
                    """UPDATE timers SET status = 'fired', last_fired_at = ?, fire_count = fire_count + 1
                       WHERE id = ?""",
                    (now, timer.id),
                )
            else:
                try:
                    next_due: float | None = self._next_due(timer, now)
                except TimerError as exc:
                    # One unreadable row must not keep every timer behind it from firing: this
                    # one fires its last time, then waits (paused) for the owner to look at it.
                    # 一行读不出来的数据，不能让排在它后面的每个定时器都触发不了：这一行最后触发一次，
                    # 然后暂停，等主人来看。
                    log.warning("%s; pausing it", exc)
                    next_due = None
                self.db.execute(
                    """UPDATE timers SET due_at = COALESCE(?, due_at), status = ?,
                       last_fired_at = COALESCE(?, last_fired_at), fire_count = fire_count + ?
                       WHERE id = ?""",
                    (
                        next_due,
                        "paused" if next_due is None else "active",
                        None if skipped else now,
                        0 if skipped else 1,
                        timer.id,
                    ),
                )
        return Fired(timer=timer, event_id=event_id, late_s=late, skipped=skipped)

    def _next_due(self, timer: Timer, now: float) -> float:
        """When a schedule fires next. A row that was edited by hand, or a zone this system no
        longer knows, is a `TimerError`, not whatever the libraries raise.

        一个计划下次什么时候触发。被手工编辑过的行，或者系统已经不认识的时区，会得到一个
        `TimerError`，而不是库里抛出的随便什么异常。
        """
        if timer.cron is None:
            raise TimerError(f"timer {timer.name!r} has no schedule")
        try:
            return next_fire(timer.cron, timer.tz or self.default_tz, now)
        except ValueError as exc:
            raise TimerError(
                f"timer {timer.name!r} has a schedule that cannot be read ({exc})"
            ) from exc

    def _event(self, timer: Timer, late: float) -> NewEvent:
        from personal_agent.db import loads

        authority = loads(self.db.kv_get(f"timer_origin:{timer.id}"), {})
        tz = get_tz(timer.tz or self.default_tz)
        return NewEvent(
            source="timer",
            kind=Kind.TIMER,
            session_key=timer.session_key,
            payload={
                "name": timer.name,
                "prompt": timer.prompt,
                "timer_id": timer.id,
                **authority,
                "timer_kind": timer.kind,
                "scheduled_for": format_local(timer.due_at, tz),
                "late_s": int(late),
            },
            external_id=f"timer:{timer.id}:{int(timer.due_at)}",
            trust=timer.trust,
        )

    def scheduled(self, *, include_finished: bool = False) -> list[Timer]:
        """The timers that are set (active or paused), and the ones that are over if asked.

        已设置的定时器（有效的或已暂停的），如果要求，还包括已经结束的。
        """
        sql = "SELECT * FROM timers"
        if not include_finished:
            sql += " WHERE status IN ('active', 'paused')"
        rows = self.db.query(sql + " ORDER BY status, due_at, id")
        return [_timer(r) for r in rows]
