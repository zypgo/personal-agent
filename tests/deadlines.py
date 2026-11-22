"""Expire real asyncio deadlines at a chosen stage, without racing slow CI setup.

在选定的阶段让真正的 asyncio 期限到期，而不去和缓慢的 CI 准备过程赛跑。
"""

from __future__ import annotations

import asyncio


class Deadlines:
    def __init__(self, monkeypatch, module):
        self.created = []
        self.seconds = []
        # Replace only the tested module's reference, not asyncio.timeout process-wide: SDK
        # tools, worker leases and the test's own watchdog keep their ordinary timing.
        # 只替换被测模块的引用，而不是整个进程范围的 asyncio.timeout：SDK 的工具、工作者的租约和测试
        # 自己的看门狗，都保持它们平常的计时。
        monkeypatch.setattr(module, "asyncio", self)

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def timeout(self, seconds):
        self.seconds.append(seconds)
        deadline = asyncio.timeout(None)
        self.created.append(deadline)
        return deadline

    def expire(self):
        self.created[-1].reschedule(asyncio.get_running_loop().time())
