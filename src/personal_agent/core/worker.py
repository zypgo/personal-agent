"""Worker: claims a batch from the inbox, runs the harness, settles the batch.

The settle step is where failures are attributed: a problem with the environment (no network,
rate limit, bad key) puts the events back without using up an attempt, while a problem that
belongs to the events or the code counts toward the poison-pill limit.

Worker：从收件箱领一批事件，运行 harness，把这一批处理完。

处理的这一步，是把失败归因的地方：环境的问题（没网、被限流、密钥不对），会把事件放回去，而不消耗一次
尝试；属于事件或代码本身的问题，则计入毒丸上限。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.events import Batch, Event, Kind, Trust
from personal_agent.core.sessions import SessionChanged
from personal_agent.harness.dreaming import Dreamer, is_dream
from personal_agent.harness.errors import Failure, RunFailure, VerificationPending, classify
from personal_agent.harness.runctx import RunContext
from personal_agent.harness.runner import Harness, RunOutcome

if TYPE_CHECKING:
    from personal_agent.app import App

log = logging.getLogger(__name__)

OnFailure = Literal["retry", "drop"]

MIN_HEARTBEAT_S = 1.0
"""The lease is extended every third of its length, but never more often than this."""


def dropped_text(event: Event, count: int) -> str:
    """What the owner is told when events from a source (a webhook, a timer) were given up on.

    当来自某个来源（webhook、定时器）的事件被放弃时，告诉主人什么。
    """
    if count == 1:
        return f"来自「{event.source}」的一条事件（{event.kind}）反复出错，已经放弃处理。"
    return f"今天来自「{event.source}」的 {count} 条事件反复出错，已经放弃处理。"


@dataclass
class WorkResult:
    batch: Batch
    outcome: RunOutcome | None = None
    failure: Failure | None = None


class Worker:
    def __init__(
        self, app: App, harness: Harness | None = None, *, owner: str | None = None
    ) -> None:
        self.app = app
        self.harness = harness or Harness(app)
        self.owner = owner or f"worker-{os.getpid()}-{uuid.uuid4().hex[:6]}"

    async def run_once(
        self, *, session_key: str | None = None, on_failure: OnFailure = "retry"
    ) -> WorkResult | None:
        """Process the next ready batch. Returns None when there is nothing to do.

        `on_failure="drop"` is for an interactive caller that shows the error itself and does not
        want the message retried behind the owner's back.

        处理下一批已就绪的事件。没事可做时返回 None。

        `on_failure="drop"` 给那种自己会显示错误、不希望消息在主人背后被重试的交互式调用方用。
        """
        app = self.app
        # A refunded attempt may be reclaimed by this worker at the same clock tick.
        batch = app.inbox.claim(f"{self.owner}:{uuid.uuid4().hex}", session_key=session_key)
        self._settle_dead()
        if batch is None:
            return None
        # 从领取到这里之间，没有任何 await
        with app.inbox.holding(batch, worker=asyncio.current_task()):
            return await self._process(batch, on_failure)

    async def _process(self, batch: Batch, on_failure: OnFailure) -> WorkResult:
        app = self.app
        run = asyncio.create_task(self._run(batch))
        beat = asyncio.create_task(self._keep_lease(batch, run))
        try:
            outcome = await run
        except asyncio.CancelledError:
            this = asyncio.current_task()
            if batch.lost and not (this and this.cancelling()):
                # 是有意停的：这些事件现在是别人的了
                return WorkResult(batch)  # stopped on purpose: the events are somebody else's now
            app.inbox.release(batch)
            raise
        except Exception as exc:
            failure = classify(exc)
            with app.db.tx():
                if not app.inbox.owns(batch):
                    batch.lost = True
                    return WorkResult(batch)
                target = (
                    app.inbox.failed_part(batch, exc.event_ids)
                    if isinstance(exc, RunFailure) and exc.event_ids
                    else batch
                )
                if on_failure == "drop":
                    app.inbox.discard(target, failure.summary)
                elif isinstance(exc, VerificationPending):
                    app.inbox.fail(target, failure.summary, verification_pending=True)
                else:
                    retrying = app.inbox.fail(
                        target,
                        failure.summary,
                        environmental=failure.environmental,
                        retry_in=failure.retry_in or None,
                    )
                    if retrying:
                        self._tell_owner_about_failure(
                            Batch(batch.session_key, batch.owner, retrying, batch.lease_expires_at),
                            failure,
                        )
            if on_failure != "drop":
                self._settle_dead()
            return WorkResult(batch, failure=failure)
        finally:
            beat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await beat
        with app.db.tx():
            if not app.inbox.owns(batch):
                batch.lost = True
                return WorkResult(batch)
            app.inbox.complete(batch)
        return WorkResult(batch, outcome=outcome)

    async def _run(self, batch: Batch) -> RunOutcome:
        with self.app.live.working(batch.session_key, channel=self._asked_on(batch)):
            return await self.harness.run(batch)

    @staticmethod
    def _asked_on(batch: Batch) -> str | None:
        """The channel the owner wrote on, if this batch is an answer to something they said.

        主人在哪个渠道上写的，如果这一批事件是对他说的某句话的回答。
        """
        for event in reversed(batch.events):
            if event.kind == Kind.MESSAGE and event.trust is Trust.OWNER:
                return event.source
        return None

    async def _keep_lease(self, batch: Batch, run: asyncio.Task[RunOutcome]) -> None:
        """Extend the lease while the run is alive so a slow run is not mistaken for a crash.

        If the lease is lost anyway (the events were dropped or taken over), stop the run: they
        are somebody else's now, and a second run of the same message would repeat its effects.

        运行还活着的时候，延长租约，这样一次慢的运行不会被误认为崩溃。

        如果租约还是丢了（事件被丢弃或被别人接管），就停掉这次运行：它们现在是别人的了，同一条消息再
        运行一次，会重复它的效果。
        """
        interval = max(self.app.inbox.lease_s / 3, MIN_HEARTBEAT_S)
        while True:
            await asyncio.sleep(interval)
            if not self.app.inbox.heartbeat(batch):
                log.warning("lost the lease on events %s: stopping the run", batch.ids)
                batch.lost = True
                run.cancel()
                return

    # ---- telling the owner -----------------------------------------------------------
    # ---- 告诉主人 ----
    def _settle_dead(self) -> None:
        # Removing a pending notice and enqueuing its message (or dropping a suspended run)
        # commit together. A crash leaves this durable work available to the next process.
        # 移除一条待发的通知，并把它的消息排进队列（或者丢掉一次被挂起的运行），这些一起提交。崩溃会
        # 把这项持久的工作留给下一个进程。
        with self.app.db.tx():
            self._tell_owner_about_dead(self.app.inbox.take_dead())

    def _notice(
        self,
        *,
        channel: str,
        recipient: str | None,
        session_key: str,
        text: str,
        dedupe: str,
        interactive: bool = False,
        authority: dict[str, Any] | None = None,
    ) -> None:
        self.app.outbox.enqueue(
            session_key=session_key,
            channel=channel,
            recipient=recipient,
            text=text,
            kind="notice",
            dedupe_key=dedupe,
            extra={
                "interactive": interactive,
                **{
                    k: v
                    for k, v in (authority or {}).items()
                    if k in {"principal_id", "actor_id", "membership_version", "principal_version"}
                },
            },
        )

    def _tell_owner_about_failure(self, batch: Batch, failure: Failure) -> None:
        """Say so once when something fails; otherwise the owner is left guessing.

        Always for an owner's message (someone is waiting). For background work only when the
        failure carries a `notice_key` (a paused budget), once per key and local day.

        有东西失败时，说一次；否则主人只能自己猜。

        主人的消息，总是要说（有人在等）。后台工作，只有在失败带着 `notice_key`（比如预算暂停）时才
        说，每个 key 每个本地日历日一次。
        """
        origin = self.harness.origin_for(batch)
        hint = failure.user_hint or "出了点问题。"
        if failure.notice_key:
            day = int(self.app.clock.now() // 86400)
            self._notice(
                channel=origin.channel,
                recipient=origin.recipient,
                session_key=batch.session_key,
                text=hint,
                dedupe=f"{failure.notice_key}:{day}",
                authority=batch.events[-1].payload,
                interactive=origin.interactive,
            )
            return
        if not origin.interactive:
            return
        self._notice(
            channel=origin.channel,
            recipient=origin.recipient,
            session_key=batch.session_key,
            text=f"{hint}我会自动再试一次。",
            dedupe=f"fail:{batch.ids[0]}",
            authority=batch.events[-1].payload,
            interactive=True,
        )

    def _tell_owner_about_dead(self, dead: list[Event]) -> None:
        app = self.app
        day = int(app.clock.now() // 86400)
        for event in dead:
            if not self.harness.event_authorized(event):
                continue
            if event.kind == Kind.APPROVAL_RESPONSE:
                self._abandon_resume(event)
            elif event.kind == Kind.MESSAGE and event.trust is Trust.OWNER:
                self._notice(
                    channel=event.source,
                    recipient=event.payload.get("recipient"),
                    session_key=event.session_key,
                    text="这条消息我没能处理，只好放弃了。请再发一次。",
                    dedupe=f"dead:{event.id}",
                    authority=event.payload,
                    interactive=True,
                )
            elif is_dream(event):
                # 整理记忆这件事，不值得为它发一条消息，除非它一直这样
                Dreamer(app).gave_up()  # tidying memory is not worth a message until it goes on
            else:
                count = self._dropped_today(event.source, day)
                if count & (count - 1):
                    # 在第 1、2、4、8…… 次时告诉：一个坏掉的来源，不该变成一连串的消息
                    continue  # told at 1, 2, 4, 8 ...: a source gone bad is not a stream of messages
                self._notice(
                    channel=app.notify_channel(),
                    recipient=None,
                    session_key=event.session_key,
                    text=dropped_text(event, count),
                    dedupe=f"dead:{event.source}:{day}:{count}",
                )

    def _dropped_today(self, source: str, day: int) -> int:
        """How many events from `source` were given up on today, this one included. One row per
        source, started afresh each day, so what is kept does not grow.

        今天有多少个来自 `source` 的事件被放弃了，包括这一个。每个来源一行，每天重新开始，所以留下的
        东西不会越积越多。
        """
        db = self.app.db
        key = f"dropped:{source}"
        saved_day, _, saved = (db.kv_get(key) or "").partition(" ")
        count = int(saved) + 1 if saved_day == str(day) and saved.isdigit() else 1
        db.kv_set(key, f"{day} {count}", now=self.app.clock.now())
        return count

    def _abandon_resume(self, event: Event) -> None:
        """A suspended run that cannot be resumed after repeated attempts: give up on it, tell
        the owner, and leave the session consistent (its pending calls get an explicit result).

        一个被挂起的运行，反复尝试之后仍然无法恢复：放弃它，告诉主人，并让会话保持一致（它待处理的调
        用得到一个明确的结果）。
        """
        app = self.app
        run_id = str(event.payload.get("run_id") or "")
        saved = app.approvals.abandoned_run(event)
        if saved is None:
            return
        try:
            ctx = RunContext.from_meta(app, run_id, event.session_key, saved.meta)
            ctx.require_authorized()
        except (AccessDenied, SessionChanged):
            # This notice may have survived a restart. Retire only the old checkpoint.
            app.approvals.drop_run(run_id)
            app.runs.finish(run_id, "cancelled", error="stale approval")
            if saved.meta.get("profile") == "dream":
                Dreamer(app).finish_run(run_id)
            return
        app.approvals.drop_run(run_id)
        app.runs.finish(run_id, "failed", error="could not resume after the approval")
        if ctx.profile == "dream":
            Dreamer(app).finish_run(run_id, notify_interrupted=True)
        self._notice(
            channel=ctx.origin.channel if saved.meta.get("origin") else app.notify_channel(),
            recipient=ctx.origin.recipient,
            session_key=event.session_key,
            text=(
                "你确认之后，这件事没能接着做下去，我已经放弃它"
                f"（运行 {run_id}）。请先核实已批准操作的实际结果。"
            ),
            dedupe=f"dead-resume:{run_id}",
            authority=ctx.authority(),
        )
