"""A tiny in-process bus for "something just happened" nudges to the apps that are open.

The database is authoritative for committed messages and work state. Nudges let an open page
or typing indicator notice changes immediately. Bounded answer previews are intentionally
ephemeral: a subscriber replaces them from the current snapshot and replays durable history
from the database. Losing a preview cannot lose a committed answer.

一个很小的进程内总线，用来向已经打开的应用发“刚刚发生了点什么”的提醒。

已提交的消息和工作状态，以数据库为准。提醒只是让打开着的页面或“正在输入”提示立刻察觉变化。有边界的回
答预览，有意做成临时的：订阅者用当前的快照替换它们，并从数据库重放持久的历史。丢掉一个预览，不会丢掉
一个已提交的回答。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterator
from typing import Any

from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import scrub_surrogates, strip_invisible

log = logging.getLogger(__name__)

Event = dict[str, Any]

MAX_DRAFT_CHARS = 32_000
MAX_DRAFTS = 16
_PROGRESS_INTERVAL = 0.25
_MAX_PROGRESS_CALLS = 32


def _number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def preview_text(text: str, *, settled: bool = False) -> str:
    """Scrub a preview, including a known credential split across model chunks.

    Withhold a suffix that could still become a secret; scrubbing individual deltas would
    expose a token one piece at a time. The final message still comes from the durable outbox.

    清洗一个预览，包括被模型分块切开的已知凭据。

    扣住可能还会变成秘密的后缀；一个增量一个增量地清洗，会一小块一小块地把一个 token 暴露出去。最终
    的消息仍然来自持久的发件箱。
    """
    # Normalize before comparing suffixes: a hidden bidi/control character must not let a
    # partial credential through just because its raw bytes did not match the known prefix.
    # 比较后缀之前先规范化：一个隐藏的双向或控制字符，不能因为原始字节和已知前缀对不上，就让半截凭据
    # 漏过去。
    text = scrub_surrogates(strip_invisible(text))
    # Multiline credentials may themselves contain CRLF or hidden characters. Compare both
    # sides in the same form or normalization could erase the only full-secret match.
    # 多行的凭据本身也可能包含 CRLF 或隐藏字符。两边要用同样的形式比较，否则规范化可能抹掉唯一一次完
    # 整匹配。
    known = [scrub_surrogates(strip_invisible(value)) for value in known_secret_values()]
    end = len(text)
    if not settled:
        for secret in known:
            for size in range(min(len(secret) - 1, len(text)), 0, -1):
                if text.endswith(secret[:size]):
                    end = min(end, len(text) - size)
                    break
    return redact(text[:end], known)


class Subscription:
    """One listener. Bounded: a listener that stops reading loses its oldest nudges, not memory.

    一个监听者。有界：不再读取的监听者，会丢掉它最旧的提醒，而不是占满内存。
    """

    def __init__(self, bus: LiveBus, loop: asyncio.AbstractEventLoop, maxsize: int) -> None:
        self._bus = bus
        self._loop = loop
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize)

    def _deliver(self, event: Event) -> None:
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(event)

    async def next(self, wait_s: float) -> Event | None:
        """The next event, or None if nothing came within `wait_s` seconds.

        下一个事件；如果 `wait_s` 秒内什么都没来，就返回 None。
        """
        try:
            async with asyncio.timeout(wait_s):
                return await self._queue.get()
        except TimeoutError:
            return None

    def drain(self) -> list[Event]:
        events: list[Event] = []
        while not self._queue.empty():
            events.append(self._queue.get_nowait())
        return events

    def close(self) -> None:
        self._bus._remove(self)

    def __enter__(self) -> Subscription:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class LiveBus:
    def __init__(self) -> None:
        self._subscriptions: list[Subscription] = []
        self._busy: Counter[str] = Counter()
        self._drafts: dict[str, Event] = {}
        self._draft_text: dict[str, str] = {}
        self._draft_channels: dict[str, str] = {}
        self._draft_guards: dict[str, Callable[[], None] | None] = {}
        self._draft_revision = 0
        self._draft_notified_at = 0.0
        self._progress_lock = threading.Lock()
        self._progress: dict[tuple[str, object], dict[str, float]] = {}
        self._ended: deque[tuple[str, object]] = deque(maxlen=128)
        self._progress_overflow = False
        self._progress_due = 0.0
        self._progress_pending: object | None = None

    def mcp_progress(
        self, run_id: str, call_key: object, progress: float, total: float | None = None
    ) -> None:
        """Only the hub can bind a callback to an authorized invocation.

        只接收 Hub 绑定到单次调用的数值。浏览器须另核本轮身份，不能靠事件取值。
        """
        if not run_id or call_key is None or not _number(progress):
            return
        if total is not None and (not _number(total) or total <= 0 or progress > total):
            return
        key = (run_id, call_key)
        value = {"progress": progress}
        if total is not None:
            value["total"] = total
        with self._progress_lock:
            if self._progress_overflow or key in self._ended:
                return
            old = self._progress.get(key)
            if old and (progress < old["progress"] or old == value):
                return
            count = len(self._progress)
            if old is None and count >= _MAX_PROGRESS_CALLS:
                # Dropping one candidate could make an ambiguous stream appear unique.
                # 不丢弃单个候选，以免把重叠调用误判成唯一。等工作全部结束再恢复。
                self._progress_overflow = True
                self._progress.clear()
                return
            self._progress[key] = value
            if count == 1 or len(self._progress) == 1:
                self._notify_progress(immediate=old is None)

    def mcp_progress_end(self, run_id: str, call_key: object) -> None:
        """Invalidate this call even if it ended before its first notification."""
        key = (run_id, call_key)
        with self._progress_lock:
            if key not in self._ended:
                self._ended.append(key)
            if self._progress.pop(key, None) is not None and len(self._progress) <= 1:
                self._notify_progress(immediate=True)

    def mcp_progress_run(self) -> str | None:
        """Private lookup for the SSE authorization check. Never send this key."""
        with self._progress_lock:
            return next(iter(self._progress))[0] if len(self._progress) == 1 else None

    def mcp_progress_snapshot(self, run_id: str) -> dict[str, float] | None:
        with self._progress_lock:
            if len(self._progress) != 1:
                return None
            (current, _), value = next(iter(self._progress.items()))
            return value.copy() if current == run_id else None

    def _notify_progress(self, *, immediate: bool) -> None:
        """Under the progress lock, coalesce bursts without a polling task.

        只提醒变更时已订阅的浏览器。新调用和清除立即送达，旧计时器不得重放。
        """
        now = time.monotonic()
        if immediate or now >= self._progress_due:
            self._progress_pending = None
            self._progress_due = now + _PROGRESS_INTERVAL
            self.publish({"type": "mcp_progress"})
            return
        if self._progress_pending is not None or not self._subscriptions:
            return
        ticket = object()
        self._progress_pending = ticket
        subscribers = list(self._subscriptions)

        def flush() -> None:
            with self._progress_lock:
                if self._progress_pending is not ticket:
                    return
                self._progress_pending = None
                self._progress_due = time.monotonic() + _PROGRESS_INTERVAL
                for sub in subscribers:
                    if sub in self._subscriptions:
                        self._send(sub, {"type": "mcp_progress"})

        for listener in subscribers:
            loop = listener._loop
            try:
                loop.call_soon_threadsafe(loop.call_later, self._progress_due - now, flush)
                return
            except RuntimeError:
                self._remove(listener)
        self._progress_pending = None

    def response_started(
        self,
        run_id: str,
        *,
        channel: str = "web",
        authorize: Callable[[], None] | None = None,
    ) -> None:
        """Start or replace one model attempt's preview. Never used for background work.

        开始或替换一次模型尝试的预览。绝不用于后台工作。
        """
        if run_id not in self._drafts and len(self._drafts) >= MAX_DRAFTS:
            return
        self._draft_text[run_id] = ""
        self._draft_channels[run_id] = channel
        self._draft_guards[run_id] = authorize
        self._draft_revision += 1
        self._drafts[run_id] = {"run_id": run_id, "sequence": self._draft_revision, "text": ""}
        self.publish({"type": "drafts"})

    def response_text(self, run_id: str, text: str, *, complete: bool = False) -> None:
        """Publish bounded *snapshots*, so a slow phone can miss deltas without losing words.

        发布有边界的*快照*，这样一部手机反应慢了，可以漏掉增量，但不会漏掉文字。
        """
        if run_id not in self._drafts:
            return
        previous = self._draft_text[run_id]
        raw = text if complete else previous + text
        truncated = len(raw) > MAX_DRAFT_CHARS
        raw = raw[:MAX_DRAFT_CHARS]
        self._draft_text[run_id] = raw
        self._draft_revision += 1
        self._drafts[run_id] = {
            "run_id": run_id,
            "sequence": self._draft_revision,
            "text": preview_text(raw, settled=complete and not truncated),
            "truncated": truncated,
        }
        now = time.monotonic()
        if complete or now - self._draft_notified_at >= 0.1:
            self._draft_notified_at = now
            self.publish({"type": "drafts"})

    def response_finished(self, run_id: str) -> None:
        """Remove previews on completion, approval, failure or cancellation.

        完成、审批、失败或取消时，移除预览。
        """
        self._draft_text.pop(run_id, None)
        self._draft_channels.pop(run_id, None)
        self._draft_guards.pop(run_id, None)
        if self._drafts.pop(run_id, None) is not None:
            self.publish({"type": "drafts"})

    def response_drafts(self, *, channel: str = "web") -> list[Event]:
        """Current safe previews for a newly connected browser. Not a durable transcript.

        给新连上的浏览器看的当前安全预览。不是持久的对话记录。
        """
        visible = []
        for run_id, value in list(self._drafts.items()):
            if self._draft_channels.get(run_id) != channel:
                continue
            # A sleeping model may not produce another delta after revocation or /new.
            # 模型暂停时也可能撤权或重开对话。只撤下这一代预览，不改变运行状态。
            guard = self._draft_guards.get(run_id)
            if guard is not None:
                try:
                    guard()
                except (Exception, asyncio.CancelledError):
                    if self._drafts.get(run_id) is value:
                        self.response_finished(run_id)
                    continue
            if self._drafts.get(run_id) is value:
                visible.append(dict(value))
        return visible

    def subscribe(self, maxsize: int = 64) -> Subscription:
        """Listen for events. Call it from inside the event loop that will read them.

        监听事件。要在将要读取它们的那个事件循环里调用。
        """
        sub = Subscription(self, asyncio.get_running_loop(), maxsize)
        self._subscriptions.append(sub)
        return sub

    def _remove(self, sub: Subscription) -> None:
        try:
            self._subscriptions.remove(sub)
        except ValueError:
            pass

    @property
    def listeners(self) -> int:
        return len(self._subscriptions)

    def publish(self, event: Event) -> None:
        """Tell every listener. Safe from any thread; never blocks and never raises.

        通知每一个监听者。在任何线程里调用都安全；从不阻塞，也从不抛出异常。
        """
        for sub in list(self._subscriptions):
            self._send(sub, event)

    def _send(self, sub: Subscription, event: Event) -> None:
        try:
            sub._loop.call_soon_threadsafe(sub._deliver, event)
        # 那个循环已经结束：没有人在听了
        except RuntimeError:  # that loop has ended: nobody is listening any more
            self._remove(sub)

    # ---- "the agent is working" -------------------------------------------------------
    # ---- “agent 正在工作” ----
    @property
    def busy(self) -> bool:
        return sum(self._busy.values()) > 0

    @contextlib.contextmanager
    def working(self, session: str, *, channel: str | None = None) -> Iterator[None]:
        """Mark a conversation as being worked on; listeners learn when work starts and when the
        last of it ends (several conversations can run at once). `channel` is where the owner
        asked, if they did: a chat app shows "typing..." only for its own conversations.

        把一个对话标记为正在被处理；监听者会知道什么时候开始工作，以及最后一个什么时候结束（可以同时
        有几个对话在运行）。`channel` 是主人（如果他提了的话）在哪里发的问：聊天应用只会为它自己的对
        话显示“正在输入…”。
        """
        self._busy[session] += 1
        self.publish({"type": "activity", "working": True, "channel": channel, "tool": None})
        try:
            yield
        finally:
            self._busy[session] -= 1
            if self._busy[session] <= 0:
                del self._busy[session]
            if not self.busy:
                with self._progress_lock:
                    self._progress_overflow = False
                    if self._progress:
                        self._ended.extend(self._progress)
                        self._progress.clear()
                        self._notify_progress(immediate=True)
            self.publish(
                {"type": "activity", "working": self.busy, "channel": channel, "tool": None}
            )

    def tool_started(self, name: str) -> None:
        """Which tool the agent just began using (names only: arguments can hold private data).

        agent 刚刚开始用的是哪个工具（只给名字：参数里可能有私人数据）。
        """
        if name == "mcp_hub" or name.startswith(("mcp__", "mcp:")):
            name = "mcp"
        self.publish({"type": "activity", "working": True, "tool": name})
