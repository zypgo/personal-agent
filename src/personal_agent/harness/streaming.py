"""Only public answer text is streamed; reasoning and tool arguments never reach the page.

只流式输出公开的回答文字；推理内容和工具参数永远到不了页面。
"""

from __future__ import annotations

import asyncio

from agents import RunResultStreaming

from personal_agent.core.live import LiveBus


async def consume_stream(
    result: RunResultStreaming, live: LiveBus, run_id: str, *, channel: str = "web"
) -> None:
    """Consume the SDK completely before recording a final result or an approval checkpoint.

    Browser disconnects do not own this task. A cancelled worker, however, must settle the SDK
    task before its database and tools are closed. A failed streaming request is never silently
    replayed as a non-streaming request, since tools may already have changed the world.

    在记录最终结果或审批检查点之前，把 SDK 完全消费完。

    浏览器断开，不拥有这个任务。但被取消的 worker，必须在它的数据库和工具关闭之前，把 SDK 任务处理完。
    一次失败的流式请求，绝不会被悄悄当作非流式请求重放，因为工具可能已经改变了外部世界。
    """
    live.response_started(run_id, channel=channel)
    try:
        async for event in result.stream_events():
            if event.type != "raw_response_event":
                continue
            data = event.data
            if data.type == "response.created":
                live.response_started(run_id, channel=channel)
            elif data.type == "response.output_text.delta":
                live.response_text(run_id, data.delta)
            elif data.type == "response.output_text.done":
                live.response_text(run_id, data.text, complete=True)
        if result.run_loop_exception is not None:
            raise result.run_loop_exception
    except BaseException as failure:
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
        live.response_finished(run_id)
