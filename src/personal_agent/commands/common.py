"""What every `pa` command shares: the terminal, the agent's home opened around one command, and the
few ways a command says something or ends.

Command modules import only light modules at the top. What needs the model SDK, which takes most
of a second to load, is imported inside the command that uses it, so `pa --help` and shell
completion answer at once. `tests/test_cli_startup.py` keeps it that way.

Exit codes: 0 it worked, 1 it did not, 2 it was asked wrongly or the agent is not set up (a bad
argument, a broken config, no home yet).

每个 `pa` 命令共用的东西：终端、围绕一个命令打开的 agent 家目录，以及命令表达一件事或者结束的那几种
方式。

命令模块在顶部只导入轻量的模块。需要模型 SDK 的部分（加载要将近一秒），在用到它的命令内部才导入，这
样 `pa --help` 和 shell 补全才能立刻给出答案。`tests/test_cli_startup.py` 保证它一直如此。

退出码：0 成功，1 没成功，2 请求有误，或者 agent 还没设置好（参数错了、配置坏了、还没有家目录）。
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING, NoReturn

import typer
from rich.markup import escape
from rich.table import Table

from personal_agent.config import ConfigError, load_env
from personal_agent.db import DatabaseTooNew
from personal_agent.logs import setup_logging
from personal_agent.paths import Paths
from personal_agent.terminal import SafeConsole

if TYPE_CHECKING:
    from personal_agent.app import App

FAILED = 1
USAGE = 2

console = SafeConsole()


def say(text: str = "") -> None:
    """Print a line of Rich markup. It is never wrapped, so a path or an id is never broken in two
    (the terminal wraps it), and never coloured on its own: Rich would colour any number or quoted
    word it happened to see.

    打印一行 Rich 标记。它从不换行，所以路径或 id 不会被拆成两半（由终端去换行），也从不自己上色：
    Rich 会给它碰巧看到的任何数字或带引号的词上色。
    """
    console.print(text, highlight=False, soft_wrap=True)


def echo(text: str) -> None:
    """Print `text` exactly as it is: whatever in it looks like markup is only text.

    把 `text` 原样打印：里面看起来像标记的东西，也只是文字。
    """
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def warn(text: str) -> None:
    """A line in yellow. `text` is plain text, not markup.

    一行黄色的字。`text` 是纯文本，不是标记。
    """
    say(f"[yellow]{escape(text)}[/yellow]")


def fail(problem: str, then: str = "", *, code: int = FAILED) -> NoReturn:
    """End the command: `problem` in red, then, in the normal colour, what to do about it. Both
    are plain text, not markup.

    结束命令：先用红色打印 `problem`，再用正常的颜色打印该怎么办。两者都是纯文本，不是标记。
    """
    say(f"[red]{escape(problem)}[/red]" + (f" {escape(then)}" if then else ""))
    raise typer.Exit(code)


def table(*columns: str) -> Table:
    """A plain table, with no frame, that has these columns.

    一张朴素的、没有边框的表，有这几列。
    """
    plain = Table(box=None, pad_edge=False)
    for column in columns:
        plain.add_column(column)
    return plain


def span(seconds: float) -> str:
    """ "3d", "5h", "12m" or "40s": how long, in the largest unit that fits at least once.

    "3d"、"5h"、"12m" 或 "40s"：多长时间，用至少能放下一个的最大单位。
    """
    seconds = max(0, int(seconds))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def ago(then: float | None, now: float) -> str:
    """ "5m ago", or "-" for a time that never happened.

    "5m ago"，或者对一个从没发生过的时间写 "-"。
    """
    return "-" if then is None else f"{span(now - then)} ago"


def _build_for_real() -> App:
    # 模型 SDK 在这里加载，而不是 `pa` 启动时
    from personal_agent.app import build_app  # the model SDK loads here, not when `pa` starts

    return build_app()


build: Callable[[], App] = _build_for_real
"""What opens the agent. Tests put a function here that returns an agent wired to a scripted model."""


@contextlib.contextmanager
def opened() -> Iterator[App]:
    """The agent's home, opened for one command and closed when the command ends, however it ends.

    为一个命令打开的 agent 家目录，命令结束时关闭，不管它怎么结束。
    """
    try:
        app = build()
    except ConfigError as exc:
        fail(str(exc), code=USAGE)
    except DatabaseTooNew as exc:
        fail(str(exc), code=USAGE)
    except sqlite3.DatabaseError as exc:
        # Not a database, or a damaged one. `pa db check` can look at it without opening it for use.
        # 不是数据库，或者是一个损坏的。`pa db check` 可以不把它打开使用，就看看它。
        fail(f"cannot open the database: {exc}.", "Run `pa db check`.")
    setup_logging(app.paths)
    with app:
        yield app


def home() -> Paths:
    """The agent's home, which must exist, with its `.env` loaded. For a command that has no use
    for the database but needs to know where things are.

    agent 的家目录，必须存在，并且已经加载了它的 `.env`。给那些用不到数据库、但需要知道东西放在哪里
    的命令用。
    """
    paths = Paths.resolve()
    if not paths.home.is_dir():
        fail(f"{paths.home} does not exist.", "Run `pa init` first.", code=USAGE)
    try:
        load_env(paths)
    except ConfigError as exc:
        fail(str(exc), code=USAGE)
    return paths
