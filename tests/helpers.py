"""Small builders shared by the test modules.  各个测试模块共用的小构造器。"""

from __future__ import annotations

import gc
import logging
import signal
import warnings
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from typing import Any

from agents import Usage
from openai.types.responses.response_usage import InputTokensDetails, OutputTokensDetails
from typer.testing import CliRunner

from personal_agent.core.events import Kind, NewEvent, Trust
from personal_agent.logs import LOGGER_NAME


def usage(
    inp: int = 1000, out: int = 100, *, cached: int = 0, cache_write: int = 0, reasoning: int = 0
) -> Usage:
    return Usage(
        requests=1,
        input_tokens=inp,
        output_tokens=out,
        total_tokens=inp + out,
        input_tokens_details=InputTokensDetails(
            cached_tokens=cached, cache_write_tokens=cache_write
        ),
        output_tokens_details=OutputTokensDetails(reasoning_tokens=reasoning),
    )


def owner_message(
    text: str, *, session: str = "main", source: str = "cli", **payload: Any
) -> NewEvent:
    return NewEvent(
        source=source, kind=Kind.MESSAGE, session_key=session, payload={"text": text, **payload}
    )


def timer(
    name: str, prompt: str, *, session: str | None = None, trust: Trust = Trust.OWNER
) -> NewEvent:
    return NewEvent(
        source="timer",
        kind=Kind.TIMER,
        session_key=session or f"timer:{name}",
        payload={"name": name, "prompt": prompt},
        trust=trust,
    )


def webhook(name: str, body: Any, *, session: str | None = None) -> NewEvent:
    return NewEvent(
        source=f"webhook:{name}",
        kind=Kind.WEBHOOK,
        session_key=session or f"webhook:{name}",
        payload={"name": name, "body": body},
        trust=Trust.UNTRUSTED,
    )


def roles(items: list[dict[str, Any]]) -> list[str]:
    """Compact description of a list of session items, for readable assertions.

    对一串会话条目的简洁描述，为了让断言可读。
    """
    return [str(i.get("role") or i.get("type")) for i in items]


def text_of(item: dict[str, Any]) -> str:
    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return ""


def invoke(*args: str, input: str | None = None):
    """Run a `pa` command in-process.

    The terminal is made very wide: Rich wraps at 80 columns when there is no terminal, and a long
    temporary path would otherwise split a sentence across lines and break `in output` checks.

    在进程内运行一条 `pa` 命令。

    终端被设得非常宽：没有终端时，Rich 会按 80 列折行，而一个很长的临时路径，否则会把一句话拆到几行，
    弄坏 `in output` 检查。
    """
    from personal_agent.cli import app
    from personal_agent.commands.common import console

    # Rich 只认带着高度的宽度
    console.size = (10_000, 50)  # Rich only honours a width that comes with a height
    return CliRunner().invoke(app, list(args), input=input)


@contextmanager
def within(seconds: float) -> Iterator[None]:
    """Fail the test, instead of hanging it, if the block runs longer than `seconds`.

    For code that must terminate and might not (a loop that stops making progress on some input):
    the test then reports a failure with the input, not a CI job that is killed after an hour.
    Unix only, and only in the main thread, which is where pytest runs tests.

    如果代码块运行超过 `seconds` 秒，就让测试失败，而不是让它挂住。

    用于必须终止、却可能不终止的代码（一个在某种输入上停止前进的循环）：测试于是报告一次带着那个输入
    的失败，而不是一个一小时之后才被杀掉的 CI 任务。只支持 Unix，而且只在主线程里，pytest 就是在那里
    运行测试的。
    """

    def give_up(signum: int, frame: Any) -> None:
        raise TimeoutError(f"still running after {seconds} seconds")

    previous = signal.signal(signal.SIGALRM, give_up)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def our_log_handlers() -> list[logging.Handler]:
    """The handlers `setup_logging` adds. (pytest attaches its own capturing handlers to a logger that
    does not propagate, for the length of each phase of a test; those are not ours.)

    `setup_logging` 添加的那些处理器。（pytest 会在测试的每个阶段，把它自己的捕获处理器，挂到一个不
    传播的 logger 上；那些不是我们的。）
    """
    return [
        h
        for h in logging.getLogger(LOGGER_NAME).handlers
        if isinstance(h, RotatingFileHandler) or type(h) is logging.StreamHandler
    ]


@contextmanager
def watching_for_leaks() -> Iterator[list[str]]:
    """What the block left open: the `ResourceWarning`s that arrive when the garbage is collected
    after it. The suite turns those into failures; here they are looked at instead, to show that
    they are (or are not) there. The list is filled when the block ends, so look at it after.

    代码块留下了什么没关：垃圾在它之后被回收时到来的那些 `ResourceWarning`。测试套件会把它们变成失败；
    这里则是去看它们，来说明它们是（或者不是）在那里。这个列表在代码块结束时才被填上，所以要在那之后
    再看。
    """
    leaks: list[str] = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield leaks
        gc.collect()
    leaks.extend(str(w.message) for w in caught if issubclass(w.category, ResourceWarning))
