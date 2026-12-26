"""Only public answer text is streamed; reasoning and tool arguments never reach the page.

只流式输出公开的回答文字；推理内容和工具参数永远到不了页面。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from agents import RunResultStreaming

from personal_agent.core.live import MAX_DRAFT_CHARS, LiveBus

# Match the preview bus refresh rate, even if the model emits one character per event.
_FRAME_S = 0.1


class _Preview:
    """Publish the first delta immediately, then at most one bounded batch per frame."""

    def __init__(
        self,
        live: LiveBus,
        run_id: str,
        channel: str,
        authorize: Callable[[], None] | None,
        cancel: Callable[[], None],
        check_preview: Callable[[], None] | None,
    ) -> None:
        self.live = live
        self.run_id = run_id
        self.channel = channel
        self.authorize = authorize
        self.check_preview = check_preview or authorize
        self.cancel = cancel
        self.loop = asyncio.get_running_loop()
        self.timer: asyncio.TimerHandle | None = None
        self.error: BaseException | None = None
        self.parts: list[str] = []
        self.size = 0
        self.next_at = 0.0

    def _check(self) -> None:
        if self.error is not None:
            raise self.error
        if self.authorize is not None:
            self.authorize()

    def _reset(self) -> None:
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None
        self.parts.clear()
        self.size = 0

    def start(self) -> None:
        self._reset()
        self.next_at = 0
        self._check()
        self.live.response_started(self.run_id, channel=self.channel, authorize=self.check_preview)

    def delta(self, text: str) -> None:
        if self.error is not None:
            raise self.error
        # Keep one extra character for the bus's truncation flag.
        part = text[: MAX_DRAFT_CHARS + 1 - self.size]
        if part:
            self.parts.append(part)
            self.size += len(part)
        if self.loop.time() >= self.next_at:
            self.flush()
        elif self.timer is None and self.parts:
            self.timer = self.loop.call_at(self.next_at, self._due)

    def _due(self) -> None:
        try:
            self.flush()
        except (Exception, asyncio.CancelledError) as exc:
            # A paused stream may have lost its authorization since the last event.
            self.error = exc
            self.close()
            self.cancel()

    def flush(self, final: str | None = None) -> None:
        if self.error is not None:
            raise self.error
        if final is None and not self.parts:
            return
        text = final if final is not None else "".join(self.parts)
        self._reset()
        self._check()
        self.live.response_text(self.run_id, text, complete=final is not None)
        self.next_at = self.loop.time() + _FRAME_S

    def close(self) -> None:
        self._reset()
        self.live.response_finished(self.run_id)


async def consume_stream(
    result: RunResultStreaming,
    live: LiveBus,
    run_id: str,
    *,
    channel: str = "web",
    authorize: Callable[[], None] | None = None,
    check_preview: Callable[[], None] | None = None,
) -> None:
    """Consume the SDK completely before recording a final result or an approval checkpoint.

    Browser disconnects do not own this task. A cancelled worker, however, must settle the SDK
    task before its database and tools are closed. A failed streaming request is never silently
    replayed as a non-streaming request, since tools may already have changed the world.

    在记录最终结果或审批检查点之前，把 SDK 完全消费完。

    浏览器断开，不拥有这个任务。但被取消的 worker，必须在它的数据库和工具关闭之前，把 SDK 任务处理完。
    一次失败的流式请求，绝不会被悄悄当作非流式请求重放，因为工具可能已经改变了外部世界。
    """
    preview = _Preview(live, run_id, channel, authorize, result.cancel, check_preview)
    try:
        preview.start()
        async for event in result.stream_events():
            if event.type != "raw_response_event":
                continue
            data = event.data
            if data.type == "response.created":
                preview.start()
            elif data.type == "response.output_text.delta":
                preview.delta(data.delta)
            elif data.type == "response.output_text.done":
                preview.flush(data.text)
        if result.run_loop_exception is not None:
            raise result.run_loop_exception
        preview.flush()
    except BaseException as failure:
        preview.close()
        result.cancel()
        try:
            # The SDK's cancellation path returns before provider/sandbox cleanup finishes.
            # Its public contract requires another drain after cancel(); awaiting only the
            # main task would miss cleanup tasks that start from that task's done callback.
            # SDK 的取消路径，在服务商和沙箱的清理完成之前就返回了。它的公开约定要求在 cancel() 之后
            # 再排空一次；只等主任务，会漏掉那些从主任务的完成回调里启动的清理任务。
            async for _ in result.stream_events():
                pass
        except asyncio.CancelledError:
            # A second cancellation must still reach the worker's shutdown/deadline handler.
            # 第二次取消，仍然必须到达 worker 的关闭或截止时间处理函数。
            raise
        except BaseException:
            # The SDK can re-raise the original stream failure while draining. Preserve the
            # first failure even if a cleanup handler failed differently.
            # SDK 在排空时，可能重新抛出最初的流失败。即使某个清理处理函数以不同的方式失败了，也要保
            # 留第一个失败。
            raise failure from None
        raise
    finally:
        preview.close()
