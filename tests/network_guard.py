"""What an offline test may connect to: servers it started itself, and nothing else.

Not another machine, and not an agent somebody has running on this one (its chat page and webhook
listener are on the default ports). `guard_connects` is used for every test by `conftest.py`.

一个离线测试可以连接什么：它自己启动的服务器，别的什么都不行。

不是另一台机器，也不是某个人在这台机器上运行着的 agent（它的聊天页面和 webhook 监听器在默认端口上）。
`conftest.py` 对每一个测试都使用 `guard_connects`。
"""

from __future__ import annotations

import errno
import ipaddress
import socket

import pytest

from personal_agent.config import Config

AGENT_PORTS = frozenset({Config().web.port, Config().webhooks.port})
"""Where somebody's own agent listens unless they chose other ports."""


def reason_to_refuse(address: object) -> str | None:
    """Why an offline test may not connect to `address` (what `socket.connect` is given), if so.

    一个离线测试为什么不可以连接 `address`（`socket.connect` 拿到的那个），如果是这样的话。
    """
    if not isinstance(address, tuple) or len(address) < 2:
        # 一个 unix 套接字：这台机器上的一个文件
        return None  # a unix socket: a file on this machine
    host, port = str(address[0]), address[1]
    if host == "localhost":
        loopback = True
    else:
        try:
            loopback = ipaddress.ip_address(host.split("%")[0]).is_loopback
        except ValueError:
            # 一个还没有人解析过的名字：它可能在任何地方
            loopback = False  # a name nobody has resolved yet: it could be anywhere
    if not loopback:
        return "it is on another machine"
    if port in AGENT_PORTS:
        return "that port is where a running agent listens"
    return None


def guard_connects(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """From now until the test ends, a `connect` to what `reason_to_refuse` names fails the way it
    would with nothing listening there, and is written to the list this returns.

    The code under test sees an ordinary refusal and fails or copes as it would anyway; the list is
    for the test to judge (the autouse fixture in `conftest.py` fails any test that has an entry),
    so a command that catches the error and carries on does not hide it.

    从现在起直到测试结束，一次对 `reason_to_refuse` 点名的东西的 `connect`，会像那里没有任何东西在监
    听那样失败，并且被写进它返回的那个列表。

    被测的代码看到的是一次普通的拒绝，会照它本来的样子失败或者应付；这个列表是留给测试去判断的
    （`conftest.py` 里的 autouse fixture，会让任何有条目的测试失败），所以一条捕获了这个错误后继续往
    下走的命令，并不会把它藏起来。
    """
    real_connect, real_connect_ex = socket.socket.connect, socket.socket.connect_ex
    tried: list[str] = []

    def refused(address: object) -> str | None:
        reason = reason_to_refuse(address)
        if reason is None:
            return None
        tried.append(f"{address} ({reason})")
        return tried[-1]

    def connect(self: socket.socket, address: object) -> None:
        if (what := refused(address)) is not None:
            raise ConnectionRefusedError(errno.ECONNREFUSED, f"a test may not connect to {what}")
        return real_connect(self, address)  # type: ignore[arg-type]

    def connect_ex(self: socket.socket, address: object) -> int:
        if refused(address) is not None:
            return errno.ECONNREFUSED
        return real_connect_ex(self, address)  # type: ignore[arg-type]

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    return tried
