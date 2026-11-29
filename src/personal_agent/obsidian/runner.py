"""Running Obsidian's command line: one command, with a time limit and a size limit.

The command line is a small program that hands the command to the running Obsidian app and prints
the answer. It is started without a shell (the command and each of its arguments are separate
strings, so no text can become shell syntax), with nothing on its input, in the vault's folder, and
with only the environment it needs: the owner's API keys and tokens are not passed on.

Its answers have a few quirks that are handled here and nowhere else:

- A command that fails still exits with status 0: the answer starts with `Error:` (a vault it does
  not know is answered with `Vault not found.`).
- When Obsidian is not open it prints that it "is unable to find Obsidian" and exits with 1.

运行 Obsidian 的命令行：一条命令，带时间限制和大小限制。

命令行是一个很小的程序，它把命令交给正在运行的 Obsidian 应用，再把答案打印出来。它不经过 shell 启动
（命令和它的每个参数是各自独立的字符串，所以任何文字都变不成 shell 语法），输入是空的，工作目录是仓库
文件夹，环境变量也只给它需要的：主人的 API 密钥和令牌不会传给它。

它的答案有几个怪脾气，只在这里处理，别处都不管：

- 失败的命令照样以状态 0 退出：答案以 `Error:` 开头（不认识的仓库，回答是 `Vault not found.`）。
- Obsidian 没开的时候，它打印“找不到 Obsidian”并以 1 退出。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import signal
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
READ_CHUNK = 65_536

ENVIRONMENT = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "TEMP",
        "TMP",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "DBUS_SESSION_BUS_ADDRESS",
        "SYSTEMROOT",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
    }
)
"""The only environment variables the command line is given."""

NOT_RUNNING = re.compile(r"unable to find obsidian|make sure obsidian is running", re.I)
UNKNOWN_VAULT = "Vault not found."


class RunnerError(Exception):
    """The command could not be run at all.  命令根本没能运行。"""


class TimedOut(RunnerError):
    """The command did not answer in time.  命令没有按时回答。"""


@dataclass(frozen=True)
class Output:
    """What a command printed.  一条命令打印了什么。"""

    text: str
    code: int | None
    cut: bool = False
    """The command printed more than was kept."""

    @property
    def not_running(self) -> bool:
        """Obsidian is closed. Only a failed command can say so: a note that happens to quote
        the message is still a note.

        Obsidian 没开。只有失败的命令才算数：恰好引用了这句话的笔记，仍然是一条笔记。
        """
        return self.failed and bool(NOT_RUNNING.search(self.text[:300]))

    @property
    def failed(self) -> bool:
        first = self.text.lstrip()[:200]
        return (
            self.code not in (0, None)
            or first.startswith("Error:")
            or first.startswith(UNKNOWN_VAULT)
        )

    @property
    def problem(self) -> str:
        """The command line's own words about what went wrong, on one line.

        命令行自己说的出了什么问题，一行。
        """
        for line in self.text.splitlines():
            if line.strip():
                return line.strip().removeprefix("Error:").strip()[:300]
        return "it gave no answer"


def environment(source: Mapping[str, str]) -> dict[str, str]:
    """The environment the command line is started with.  启动命令行时用的环境变量。"""
    chosen = {k: v for k, v in source.items() if k in ENVIRONMENT}
    chosen["TERM"] = "dumb"
    chosen["NO_COLOR"] = "1"
    return chosen


def tidy(data: bytes) -> str:
    """Printed bytes as text: invalid bytes replaced, colour codes and carriage returns gone.

    打印出来的字节变成文本：无效字节被替换，颜色码和回车去掉。
    """
    text = data.decode("utf-8", errors="replace")
    return _ANSI.sub("", text).replace("\r\n", "\n").replace("\r", "\n")


async def _read(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    size = 0
    while True:
        chunk = await stream.read(READ_CHUNK)
        if not chunk:
            return b"".join(chunks), False
        size += len(chunk)
        chunks.append(chunk)
        if size > limit:
            return b"".join(chunks)[:limit], True


def _stop(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if os.name == "nt":
            proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGKILL)


async def run(
    program: Path,
    arguments: Sequence[str],
    *,
    cwd: Path,
    timeout_s: float,
    max_bytes: int,
    source: Mapping[str, str],
) -> Output:
    """Run the command line once and return what it printed (at most `max_bytes` of it).

    运行一次命令行，返回它打印的内容（最多 `max_bytes`）。
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            str(program),
            *arguments,
            cwd=str(cwd),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=environment(source),
            start_new_session=os.name != "nt",
        )
    except (OSError, ValueError) as exc:
        raise RunnerError(f"could not start {program.name}: {exc}") from exc
    assert proc.stdout is not None
    try:
        async with asyncio.timeout(timeout_s):
            data, cut = await _read(proc.stdout, max_bytes)
            if cut:
                _stop(proc)
            code = await proc.wait()
    except TimeoutError as exc:
        _stop(proc)
        await proc.wait()
        raise TimedOut(f"Obsidian did not answer within {timeout_s:g} seconds") from exc
    except BaseException:
        _stop(proc)
        with contextlib.suppress(Exception):
            await proc.wait()
        raise
    return Output(tidy(data), None if cut else code, cut)
