"""Dispatcher: delivers outbox messages through channel adapters.

Rules (the "outbox" primitive):
- A message counts as sent only after the channel confirms delivery.
- Only then are its `on_sent` commits (bookmarks, ledgers) applied, so state never claims that
  something was delivered when it was not.
- `ChannelError` = definitely not delivered: retry with backoff (or give up if permanent).
  Any other exception = unknown outcome: never resend a background message blindly
  (`maybe_sent`); one that must arrive (an alert, an answer to the owner, a request for approval)
  is retried because a duplicate beats a lost one.

分发器：通过渠道适配器投递发件箱里的消息。

规则（“发件箱”这个基本做法）：
- 只有渠道确认投递之后，一条消息才算发出。
- 只有这时，它的 `on_sent` 提交（书签、账本）才会生效，所以状态绝不会声称某件事已经送达，而实际上没
  有。
- `ChannelError` = 肯定没送达：带退避重试（如果是永久性的就放弃）。
其他任何异常 = 结果未知：后台消息绝不盲目重发（`maybe_sent`）；必须送到的（警报、给主人的回答、审批
请求），
则会重试，因为重复一条，总好过丢一条。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from personal_agent.channels.base import Channel, ChannelError, UnconfirmedDelivery
from personal_agent.clock import in_quiet_hours, parse_quiet_hours, quiet_hours_end
from personal_agent.core.outbox import OutMessage
from personal_agent.memory.store import Actor

if TYPE_CHECKING:
    from personal_agent.app import App

log = logging.getLogger(__name__)

RETRY_BACKOFF_S = (5.0, 30.0, 120.0, 600.0)
MAX_ATTEMPTS = 5
_FAILURE_PREFIXES = ("Error", "No replacement")


@dataclass
class DeliveryReport:
    sent: list[int] = field(default_factory=list)
    failed: list[int] = field(default_factory=list)
    retrying: list[int] = field(default_factory=list)
    unknown: list[int] = field(default_factory=list)
    held: list[int] = field(default_factory=list)
    """Postponed by quiet hours or the hourly limit; they go out later."""


class Dispatcher:
    def __init__(self, app: App, channels: dict[str, Channel]) -> None:
        self.app = app
        self.channels = channels

    async def deliver_once(self, *, limit: int = 20) -> DeliveryReport:
        report = DeliveryReport()
        outbox = self.app.outbox
        for _ in range(limit):
            # Claim only the message about to be delivered. A crash during an earlier send
            # must not turn the untouched rest of a batch into ambiguous `maybe_sent` messages.
            # 只领取马上要投递的那一条消息。前一次发送时发生的崩溃，不能把一批里没碰过的其余消息变成
            # 含糊的 `maybe_sent`。
            claimed = outbox.claim_due(channels=set(self.channels), limit=1)
            if not claimed:
                break
            message = claimed[0]
            actor = message.payload.get("principal_id") or message.payload.get("actor_id")
            if actor is not None:
                from personal_agent.collaboration.models import AccessDenied

                try:
                    self.app.require_actor(
                        str(actor),
                        version=message.payload.get("membership_version"),
                        principal_version=message.payload.get("principal_version"),
                    )
                except AccessDenied:
                    self.app.db.execute(
                        "UPDATE outbox SET status='cancelled', last_error='authorization changed' WHERE id=? AND status='sending'",
                        (message.id,),
                    )
                    report.failed.append(message.id)
                    continue
            if (
                self.app.space_id != "personal-owner"
                and message.channel not in ("web", "cli")
                and not message.recipient
            ):
                self.app.db.execute(
                    "UPDATE outbox SET status='cancelled', last_error='recipient required' WHERE id=? AND status='sending'",
                    (message.id,),
                )
                report.failed.append(message.id)
                continue
            channel = self.channels[message.channel]
            until = self._not_before(message)
            if until is not None:
                outbox.hold(message.id, until)
                report.held.append(message.id)
                continue
            try:
                await channel.send(message)
            except UnconfirmedDelivery as exc:
                outbox.mark_maybe_sent(message.id, str(exc))
                report.unknown.append(message.id)
            except ChannelError as exc:
                retry_in = (
                    None if exc.permanent else (exc.retry_after or self._backoff(message.attempts))
                )
                status = outbox.mark_failed(
                    message.id, str(exc), retry_in=retry_in, max_attempts=MAX_ATTEMPTS
                )
                (report.retrying if status == "pending" else report.failed).append(message.id)
            except Exception as exc:
                log.exception(
                    "channel %s raised while sending message %s", message.channel, message.id
                )
                if message.must_arrive:
                    status = outbox.mark_failed(
                        message.id,
                        f"unknown outcome: {exc}",
                        retry_in=self._backoff(message.attempts),
                    )
                    (report.retrying if status == "pending" else report.failed).append(message.id)
                else:
                    outbox.mark_maybe_sent(message.id, f"unknown outcome: {exc}")
                    report.unknown.append(message.id)
            else:
                # Delivery, transcript and desired memory contents commit as one unit. Memory
                # files are projected after COMMIT; a crash replays those bytes idempotently.
                # 投递、对话记录和想要的记忆内容，作为一个整体提交。记忆文件在 COMMIT 之后再投影；崩
                # 溃后会幂等地重放那些字节。
                with self.app.db.tx():
                    outbox.mark_sent(message.id)
                    self._record(message)
                    self._commit(message)
                report.sent.append(message.id)
        return report

    def _record(self, message: OutMessage) -> None:
        """Add the delivered message to the owner's history. Never allowed to break delivery.

        把已投递的消息加进主人的历史。绝不允许因此破坏投递。
        """
        try:
            self.app.transcript.add_out(message)
        except Exception:
            log.warning("could not record message %s in the transcript", message.id, exc_info=True)

    def _not_before(self, message: OutMessage) -> float | None:
        """When this message may go out if it must wait, or None to send it now.

        Quiet hours and the hourly limit protect the owner's attention from *background* work.
        Answers to something the owner just said, and urgent alerts, always go straight through.

        如果这条消息必须等，什么时候才可以发出；返回 None 表示现在就发。

        安静时段和每小时的限额，是为了保护主人的注意力不被*后台*工作打扰。对主人刚说的话的回答，以及
        紧急的警报，总是直接放行。
        """
        if message.urgency == "urgent" or message.payload.get("interactive"):
            return None
        app = self.app
        now = app.clock.now()
        notify = app.config.notify
        if notify.quiet_hours:
            window = parse_quiet_hours(notify.quiet_hours)
            if in_quiet_hours(now, app.tz, window):
                return quiet_hours_end(now, app.tz, window)
        recent = app.outbox.background_sends_since(message.channel, now - 3600)
        if len(recent) >= notify.max_per_hour:
            return recent[len(recent) - notify.max_per_hour] + 3600
        return None

    @staticmethod
    def _backoff(attempts: int) -> float:
        return RETRY_BACKOFF_S[min(max(attempts, 1) - 1, len(RETRY_BACKOFF_S) - 1)]

    def _commit(self, message: OutMessage) -> None:
        """Apply the memory commands the agent attached to this message, now that it is delivered.
        Never raises: the message is delivered whatever becomes of its bookmarks.

        消息已经送达，把 agent 附在这条消息上的记忆命令应用上。绝不抛出异常：不管它的书签后来怎么样，
        消息都已经送达了。
        """
        if not message.on_sent:
            return
        actor = message.payload.get("principal_id") or message.payload.get("actor_id")
        if actor is not None:
            from personal_agent.collaboration.models import AccessDenied

            try:
                self.app.require_actor(
                    str(actor),
                    version=message.payload.get("membership_version"),
                    principal_version=message.payload.get("principal_version"),
                )
            except AccessDenied:
                # Delivery already happened and remains recorded as sent. A lost permission
                # during the network await must not authorize subsequent memory mutations.
                # 投递已经发生，仍然记录为已发送。网络等待期间丢掉的权限，不能授权之后的记忆修改。
                log.info("on_sent commits of message %s skipped: authorization changed", message.id)
                return
        if self._from_untrusted_run(message):
            # `send_message` refuses these now; a message queued before that, or by anything else,
            # is not allowed to write memory on behalf of a run the owner's words did not start.
            # `send_message` 现在会拒绝这些；在那之前排队的消息，或者别的东西排的队，都不允许代表一
            # 次不是由主人的话发起的运行去写记忆。
            log.warning("on_sent commits of message %s skipped: untrusted run", message.id)
            return
        for command in message.on_sent:
            try:
                result = self.app.memory.execute(command, actor=Actor.AGENT, run_id=message.run_id)
            except Exception:
                log.warning("on_sent commit for message %s failed", message.id, exc_info=True)
                continue
            if result.startswith(_FAILURE_PREFIXES):
                log.warning("on_sent commit for message %s failed: %s", message.id, result)

    def _from_untrusted_run(self, message: OutMessage) -> bool:
        # 模型 SDK；只在运行时才需要
        from personal_agent.tools.base import UNTRUSTED  # the model SDK; only needed when running

        run = self.app.runs.get(message.run_id) if message.run_id else None
        return run is not None and run.profile == UNTRUSTED
