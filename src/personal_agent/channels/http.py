"""A small web server that lives inside the daemon.

uvicorn is made to be a program of its own. Used as a part of another program, three of its habits
would hurt, so they are switched off here:

- It takes over Ctrl+C and SIGTERM. The daemon already owns them (it must stop in order, letting
  a run in flight finish), so the server never installs a handler.
- A port that is already taken makes it call `sys.exit()`. Inside a task that ends the whole
  event loop, that is, the agent. The socket is bound here instead, and "port in use" is an
  ordinary error that the daemon's supervisor reports and retries.
- On shutdown it waits for every open connection, and a page that is streaming events never
  closes by itself. `stopping` is set first so streams end, and whatever is still open after a
  short grace is cut.

住在守护进程里的一个小 web 服务器。

uvicorn 本来是设计成一个独立程序的。把它当成另一个程序的一部分用，它有三个习惯会坏事，所以这里把它们
关掉：

- 它会接管 Ctrl+C 和 SIGTERM。这两个信号已经归守护进程管（守护进程必须按顺序停下，让正在跑的一轮跑完），
所以服务器从不安装信号处理函数。
- 端口已被占用时，它会调用 `sys.exit()`。在一个 task 里，这会结束整个事件循环，也就是整个 agent。
所以这里自己去绑定 socket，“端口被占用”只是一个普通错误，由守护进程的看管者报告并重试。
- 关闭时它会等所有打开的连接，而一个正在推送事件的页面自己永远不会关。所以先设置 `stopping`，让这些
  流结束，
过了一小段宽限期还没关的，就强行切断。
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
from collections.abc import Callable, Iterator
from typing import Any

import uvicorn

log = logging.getLogger(__name__)


class PortUnavailable(OSError):
    """The address could not be listened on. The message says what to do about it.

    这个地址没法监听。消息里会说明该怎么办。
    """


class _EmbeddedServer(uvicorn.Server):
    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield  # the daemon owns the signals / 信号归守护进程管


def bind(host: str, port: int) -> socket.socket:
    """A listening socket, or `PortUnavailable`. Port 0 picks a free one (tests).

    返回一个监听中的 socket，或者抛出 `PortUnavailable`。端口填 0 会选一个空闲端口（测试用）。
    """
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    except socket.gaierror as exc:
        raise PortUnavailable(f"cannot listen on {host!r}: {exc}") from None
    family, kind, proto, _, address = infos[0]
    sock = socket.socket(family, kind, proto)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(address)
        sock.setblocking(False)
    except OSError as exc:
        sock.close()
        if exc.errno == errno.EADDRINUSE:
            raise PortUnavailable(
                f"port {port} on {host} is already in use (another copy of the agent, or another "
                "program): stop it, or choose another port in config.toml"
            ) from None
        if exc.errno in (errno.EACCES, errno.EPERM):
            raise PortUnavailable(
                f"not allowed to listen on port {port} (use one above 1024)"
            ) from None
        raise PortUnavailable(f"cannot listen on {host}:{port}: {exc.strerror or exc}") from None
    return sock


class HttpListener:
    """One embedded HTTP server. `serve()` runs until it is cancelled (daemon shutdown).

    一个内嵌的 HTTP 服务器。`serve()` 一直运行，直到被取消（守护进程关闭）。
    """

    def __init__(
        self,
        *,
        name: str,
        host: str,
        port: int,
        graceful_s: float = 2.0,
        max_connections: int = 100,
        stopping: asyncio.Event | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.name = name
        self.host = host
        self.port = port
        self.graceful_s = graceful_s
        self.max_connections = max_connections
        self.stopping = stopping if stopping is not None else asyncio.Event()
        """Set when the server is shutting down: long-lived responses should end."""
        self.on_stop = on_stop
        self._sock: socket.socket | None = None
        self._server: _EmbeddedServer | None = None

    @property
    def started(self) -> bool:
        return self._server is not None and self._server.started

    def bind(self) -> int:
        """Take the port now (so a conflict is an error before anything else is set up, and port 0
        becomes the real port). Returns the port.

        现在就占住端口（这样冲突会在其他东西都还没准备时就报错，端口填 0 也会变成真正的端口）。返回
        端口号。
        """
        if self._sock is None:
            self._sock = bind(self.host, self.port)
            self.port = self._sock.getsockname()[1]
        return self.port

    async def wait_started(self, within: float = 10.0) -> None:
        """Return once connections are being accepted. uvicorn has no readiness callback, so this
        looks; it is for tests and for `pa web open`, never on a hot path.

        开始接受连接之后才返回。uvicorn 没有就绪回调，所以这里是靠轮询去看；只给测试和 `pa web open`
        用，绝不放在热路径上。
        """
        async with asyncio.timeout(within):
            while not self.started:  # noqa: ASYNC110 - nothing to await instead
                await asyncio.sleep(0.01)

    async def serve(self, asgi: Any) -> None:
        self.bind()
        sock, self._sock = self._sock, None
        assert sock is not None
        config = uvicorn.Config(
            asgi,
            log_config=None,
            log_level="warning",
            # 请求行里可能带着主人正在看的内容
            access_log=False,  # request lines can carry what the owner is looking at
            lifespan="off",
            ws="none",
            http="h11",
            server_header=False,
            timeout_keep_alive=5,
            limit_concurrency=self.max_connections,
        )
        server = self._server = _EmbeddedServer(config)
        task = asyncio.create_task(self._run(server, sock), name=f"http-{self.name}")
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await self._stop(server, task)
            raise
        finally:
            sock.close()
            self._server = None

    def close(self) -> None:
        """Give the port back without serving (a start that went wrong).

        不提供服务，只把端口还回去（用于启动出错的情况）。
        """
        if self._sock is not None:
            self._sock.close()
            self._sock = None

    async def _run(self, server: _EmbeddedServer, sock: socket.socket) -> None:
        try:
            await server.serve(sockets=[sock])
        except SystemExit as exc:
            # uvicorn gave up; as a task this would end the event loop, and the agent with it.
            # uvicorn 放弃了；如果作为一个 task，这会结束事件循环，连带整个 agent 一起结束。
            raise RuntimeError(
                f"the {self.name} server could not start (exit {exc.code})"
            ) from None

    async def _stop(self, server: _EmbeddedServer, task: asyncio.Task[None]) -> None:
        self.stopping.set()
        if self.on_stop is not None:
            self.on_stop()
        server.should_exit = True
        _, pending = await asyncio.wait({task}, timeout=self.graceful_s + 1.0)
        if pending:
            server.force_exit = True
            _, pending = await asyncio.wait({task}, timeout=1.0)
        if pending:
            task.cancel()
            await asyncio.wait({task}, timeout=1.0)
