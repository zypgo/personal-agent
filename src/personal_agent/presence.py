"""Who is running the agent right now.

Exactly one process runs the agent at a time: the background daemon, or a lone `pa chat` or `pa ask`.
It says so by holding a lock, and the daemon also writes a heartbeat. Everything that needs to know
(a command deciding whether to run the agent itself or hand over to the daemon, `pa status`,
`pa service`) reads them here. This module is small and imports nothing heavy, so a command that
only wants to know does not load the model SDK to find out.

现在是谁在运行 agent。

同一时间只有一个进程在运行 agent：后台守护进程，或者单独的一次 `pa chat` 或 `pa ask`。它通过持有一把
锁来表明这一点，守护进程还会写一个心跳。所有需要知道的东西（一个命令要决定自己运行 agent 还是交给守
护进程，`pa status`，`pa service`），都在这里读它们。这个模块很小，不导入任何重的东西，所以一个只想
知道这件事的命令，不用为此加载模型 SDK。
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from personal_agent.app import App

LOCK_NAME = "engine.lock"
HEARTBEAT_KEY = "daemon:heartbeat"
HOUSEKEEPING_S = 15.0


class AlreadyRunning(RuntimeError):
    def __init__(self, pid: int | None) -> None:
        super().__init__(f"another process is already running the agent (pid {pid or 'unknown'})")
        self.pid = pid


class EngineLock:
    """Exclusive "I run the agent" lock. Held by the daemon, or by a lone CLI session.

    An advisory `flock`: the kernel releases it when the process dies, so it can never go stale.

    排他的“我在运行 agent”锁。由守护进程持有，或者由单独的一次 CLI 会话持有。

    一把建议性的 `flock`：进程死掉时由内核释放，所以它永远不会过期失效。
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode())
        self._fd = fd
        return True

    def release(self) -> None:
        if self._fd is None:
            return
        with contextlib.suppress(OSError):
            fcntl.flock(self._fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(self._fd)
        self._fd = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def holder_pid(self) -> int | None:
        """The pid written by whoever holds the lock (only meaningful while it is held).

        持有这把锁的人写下的 pid（只有在锁被持有时才有意义）。
        """
        try:
            return int(self.path.read_text().strip())
        except (OSError, ValueError):
            return None

    @classmethod
    def is_taken(cls, path: Path) -> bool:
        """True if some process currently holds the lock.  现在有进程持有这把锁就返回 True。"""
        probe = cls(path)
        if probe.acquire():
            probe.release()
            return False
        return True


@dataclass(frozen=True)
class DaemonState:
    kind: str
    """"daemon" (the background service), "terminal" (a chat or command is running the agent
    itself) or "stopped"."""
    pid: int | None = None
    heartbeat_age_s: float | None = None


def daemon_state(app: App) -> DaemonState:
    lock_path = app.paths.run_dir / LOCK_NAME
    if not EngineLock.is_taken(lock_path):
        return DaemonState("stopped")
    pid = EngineLock(lock_path).holder_pid()
    beat = (app.db.kv_get(HEARTBEAT_KEY) or "").split()
    if len(beat) == 2 and beat[0] == str(pid):
        age = max(0.0, app.clock.now() - float(beat[1]))
        if age < 4 * HOUSEKEEPING_S:
            return DaemonState("daemon", pid, age)
    return DaemonState("terminal", pid)
