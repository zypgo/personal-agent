"""Words a server may leave out, put back at the door.

The 2026-07-28 spec tells a client to take a result with no `resultType` as "complete". The SDK
turns such a result away instead, so a server that forgets the word (an easy thing to forget, early
in the rollout of a new protocol version) could not be used at all. `AssumeComplete` wraps a
transport and puts the word in before the SDK sees the answer: only into the answer to a request
that itself spoke 2026-07-28, and only where the word is missing. Nothing else on the wire is
touched.

服务器可能漏掉的词，在入口处补回去。

2026-07-28 的规范要求客户端把没有 `resultType` 的结果当作 "complete"。SDK 却会拒绝这样的结果，于是一个
忘了这个词的服务器（在新协议版本刚铺开的时候，这很容易忘）就完全没法用。`AssumeComplete` 包住一个传输
层，在 SDK 看到回答之前把这个词补上：只补在对 2026-07-28 请求的回答里，也只在这个词缺失时才补。线路上
其他的东西都不碰。
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from types import TracebackType
from typing import Any

import mcp_types as types
from mcp_types.version import MODERN_PROTOCOL_VERSIONS

WAITING_MAX = 2_000
"""How many unanswered requests are remembered at once. A request whose answer never comes must not
make the memory grow for as long as the connection lives."""


def speaks_modern(params: object) -> bool:
    """Whether a request's own `_meta` says it speaks 2026-07-28 (each request of that version says so).

    一个请求自己的 `_meta` 是否说它用的是 2026-07-28（这个版本的每个请求都会这么说）。
    """
    meta = params.get("_meta") if isinstance(params, dict) else None
    version = meta.get(types.PROTOCOL_VERSION_META_KEY) if isinstance(meta, dict) else None
    return isinstance(version, str) and version in MODERN_PROTOCOL_VERSIONS


class Waiting:
    """The requests that spoke 2026-07-28 and have not been answered yet; both ends of the transport
    share one.

    说了 2026-07-28 而还没得到回答的请求；传输层的两端共用一份。
    """

    def __init__(self) -> None:
        self._ids: dict[Any, None] = {}

    def __len__(self) -> int:
        return len(self._ids)

    def note(self, item: Any) -> None:
        """A message on its way out: remember it if it is a request of that version."""
        message = getattr(item, "message", None)
        if isinstance(message, types.JSONRPCRequest) and speaks_modern(message.params):
            self._ids[message.id] = None
            while len(self._ids) > WAITING_MAX:
                del self._ids[next(iter(self._ids))]

    def mend(self, item: Any) -> Any:
        """A message that has just arrived: put `resultType: "complete"` into the answer to one of
        those requests if it left the word out. Everything else is handed on as it is.

        刚到的一条消息：如果它是对那类请求的回答、又漏了这个词，就把 `resultType: "complete"` 放进去。
        其他的原样交出去。
        """
        message = getattr(item, "message", None)
        if isinstance(message, types.JSONRPCResponse | types.JSONRPCError):
            asked = message.id in self._ids
            self._ids.pop(message.id, None)
            if (
                asked
                and isinstance(message, types.JSONRPCResponse)
                and isinstance(message.result, dict)
                and "resultType" not in message.result
            ):
                message.result["resultType"] = "complete"
        return item


class _Reads:
    """The read end: what the transport read, handed on after `Waiting.mend`.

    读的这一端：传输层读到的东西，经过 `Waiting.mend` 之后交出去。
    """

    def __init__(self, inner: Any, waiting: Waiting) -> None:
        self._inner = inner
        self._waiting = waiting

    @property
    def last_context(self) -> Any:
        """The sender's context, for a transport that keeps one (the dispatcher asks for it by
        name).

        发送方的上下文，给那些会保存它的传输层用（调度器按这个名字来要）。
        """
        return getattr(self._inner, "last_context", None)

    async def receive(self) -> Any:
        return self._waiting.mend(await self._inner.receive())

    def __aiter__(self) -> _Reads:
        return self

    async def __anext__(self) -> Any:
        return self._waiting.mend(await self._inner.__anext__())

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> _Reads:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class _Writes:
    """The write end: what goes out is noted first, so that an answer cannot arrive ahead of it.

    写的这一端：发出去的东西先记一笔，这样回答就不可能跑到记录前面。
    """

    def __init__(self, inner: Any, waiting: Waiting) -> None:
        self._inner = inner
        self._waiting = waiting

    async def send(self, item: Any, /) -> None:
        self._waiting.note(item)
        await self._inner.send(item)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> _Writes:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.aclose()

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._inner, name)


class AssumeComplete(AbstractAsyncContextManager[Any]):
    """A transport that behaves like the one it wraps, apart from the word it puts back.

    一个行为和它所包住的传输层一样的传输层，只除了它会把那个词放回去。
    """

    def __init__(self, inner: AbstractAsyncContextManager[Any]) -> None:
        self._inner = inner

    async def __aenter__(self) -> tuple[_Reads, _Writes]:
        read, write = await self._inner.__aenter__()
        waiting = Waiting()
        return _Reads(read, waiting), _Writes(write, waiting)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool | None:
        return await self._inner.__aexit__(exc_type, exc, tb)
