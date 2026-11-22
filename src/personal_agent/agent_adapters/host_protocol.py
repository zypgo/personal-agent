"""Small provider boundary shared by local/remote agent hosts.

Providers execute an existing native agent. They never acquire work or grant approvals.

本地和远端 agent host 共用的一道小小的提供方边界。

提供方只负责执行一个现成的原生 agent。它们从不自己领活，也从不授予审批。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class NativeRequest:
    prompt: str
    cwd: Path
    profile_dir: Path
    run_id: str
    worker_secret_env: str | None = None
    trusted_prompt: str | None = None
    has_untrusted_inputs: bool = False


@dataclass(frozen=True)
class NativeCallbacks:
    progress: Callable[[str], Awaitable[None]]
    question: Callable[[str, str, list[str]], Awaitable[str | None]]
    state: Callable[[dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class NativeResult:
    status: Literal["succeeded", "failed", "cancelled", "unknown"]
    text: str


class NativeProvider(Protocol):
    async def run(
        self, request: NativeRequest, callbacks: NativeCallbacks, cancel: asyncio.Event
    ) -> NativeResult:
        """Return a definite outcome only after the provider process has ended.

        Persist phase/process/session/turn changes with callbacks.state. Never restart a
        lost turn automatically. A denied or unavailable approval cannot become consent.

        只有提供方进程已经结束，才返回确定的结果。

        阶段、进程、会话、轮次的变化，通过 callbacks.state 持久化。丢了的一轮，绝不自动重启。被拒绝
        或用不了的审批，不能变成同意。
        """
        ...
