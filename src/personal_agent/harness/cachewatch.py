"""Prompt-cache watch: what each model request was made of, and why it did not read the cache.

OpenAI reads a cached prompt start only when the new request begins with exactly the same tokens,
and says nothing about why a request that should have hit did not. This module keeps a short
fingerprint of every request (the tool list, the static instructions, the memory layer, and each
conversation item), compares it with the request before it in the same conversation, and names
the first thing that changed: the tools, the instructions, the memory, the history, or nothing we
can see (then it is the provider's doing, or the cache simply expired).

The verdict is only written down (see `pa cache report`); it never changes what a run does.

提示词缓存监视：每次模型请求由什么构成，以及它为什么没有读到缓存。

OpenAI 只有在新请求的开头和之前的 token 完全一致时，才会读缓存的提示词开头，而且一个本该命中却没命中
的请求，它不会说原因。这个模块给每次请求留一份简短的指纹（工具列表、静态指令、记忆层，以及每一条对话
条目），把它和同一段对话里的上一次请求比较，指出第一个变了的东西：工具、指令、记忆、历史，或者我们看不
到的任何东西（那就是服务商的缘故，或者缓存只是过期了）。

这个结论只会被记下来（见 `pa cache report`），从不改变一次运行要做什么。
"""

from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from personal_agent.core.runs import CacheNote
from personal_agent.core.tokens import estimate_tokens, media_projection

LIFETIME_S = 30 * 60.0
"""How long an entry that is kept for 30 minutes survives without being read. Past this a
conversation that went quiet starts again from the part of the prompt that is kept longer."""

MIN_CACHEABLE = 1024
"""The API caches nothing below this many input tokens, so a shorter request has no verdict."""

TOLERANCE_TOKENS = 512
"""A request may read this much less than the one before it wrote before it is called a miss: the
API reads in steps of 128 tokens, and a slightly shorter read is not worth a line in the report."""

# Why a request did not read what the one before it had written. The first four are normal: there
# was nothing to read, the cache had expired, or the conversation was summarised or its oldest part
# slid out of view on purpose. The rest are something that changed without anyone meaning it to.
# 一次请求为什么没读到上一次写下的东西。前四个是正常的：没有东西可读，缓存过期了，或者对话被总结了、
# 最旧的部分被有意滑出了视野。其余的，是有东西在没人有意为之的情况下变了。
COLD = "cold"
"""The first request of a conversation: nothing earlier to compare it with."""
IDLE = "idle"
"""Longer than the cache lives since the conversation's last request."""
SUMMARY = "summary"
"""The conversation was summarised, so its earlier part is a different text now."""
WINDOW = "window"
"""The oldest items slid out of the window the model is shown."""
TOOLS = "tools"
"""The list of tools differs (a server connected or went away, a setting changed)."""
INSTRUCTIONS = "instructions"
"""The static instructions differ (the owner's rules, the skills, the prompt itself)."""
MEMORY = "memory"
"""The memory layer differs (the index or the list of open tasks changed)."""
HISTORY = "history"
"""Earlier conversation items changed or went missing in some other way (a picture removed)."""
LAYOUT = "layout"
"""The way the prompt is laid out changed between the two requests."""
MODEL = "model"
"""A different model answered: caches are not shared between models."""
TIER = "tier"
"""The request asked for another service tier: what one tier cached, the other cannot read."""
PROVIDER = "provider"
"""Nothing on our side differs: the provider did not serve what it had stored."""

EXPECTED = frozenset({COLD, IDLE, SUMMARY, WINDOW})
"""Reasons that are not a problem to solve."""
REASONS = (
    COLD,
    IDLE,
    SUMMARY,
    WINDOW,
    TOOLS,
    INSTRUCTIONS,
    MEMORY,
    HISTORY,
    LAYOUT,
    MODEL,
    TIER,
    PROVIDER,
)


def digest(text: str, size: int = 10) -> str:
    """A short, stable fingerprint of some text (not for security).

    一段文字的、简短而稳定的指纹（不是为了安全）。
    """
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:size]


def item_digest(item: Any) -> str:
    """Fingerprint of one conversation item, whatever shape the SDK handed it in.

    一条对话条目的指纹，不管 SDK 交给我们的是什么形状。
    """
    if isinstance(item, str):
        return digest(item, 8)
    item, _ = media_projection(item, fingerprint=_image_digest)
    try:
        text = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError, RecursionError):
        text = repr(item)
    return digest(text, 8)


def _image_digest(url: str) -> str:
    # Avoid copying a multi-megabyte image into the JSON encoder.
    hashed = hashlib.sha256()
    for offset in range(0, len(url), 65536):
        hashed.update(url[offset : offset + 65536].encode("utf-8", "replace"))
    return hashed.hexdigest()


def tools_digest(tools: Iterable[Any]) -> str:
    """Fingerprint of the tool list *in order*: the API renders tools first, so a reordered list
    is a different prompt start even when the same tools are in it.

    工具列表的指纹，*按顺序*：API 最先渲染工具，所以顺序变了，就是不同的提示词开头，哪怕里面是同一批
    工具。
    """
    return digest(_tools_text(tools), 10)


def tools_tokens(tools: Iterable[Any]) -> int:
    return estimate_tokens(_tools_text(tools))


def _tools_text(tools: Iterable[Any]) -> str:
    parts: list[str] = []
    for tool in tools:
        name = getattr(tool, "name", None) or type(tool).__name__
        schema = getattr(tool, "params_json_schema", None)
        if schema is None:
            parts.append(f"{name}:{tool!r}")
            continue
        text = json.dumps(schema, ensure_ascii=False, sort_keys=True, default=str)
        parts.append(f"{name}:{getattr(tool, 'description', '')}:{text}")
    return "\n".join(parts)


@dataclass(frozen=True)
class Shape:
    """What one request was made of, in fingerprints.

    一次请求由什么构成，用指纹表示。
    """

    layout: str
    tools: str
    static: str
    memory: str
    items: tuple[str, ...]


def shape_of(
    *, layout: str, tools: Iterable[Any], static: str, memory: str, items: Sequence[Any]
) -> Shape:
    return Shape(
        layout=layout,
        tools=tools_digest(tools),
        static=digest(static),
        memory=digest(memory),
        items=tuple(item_digest(i) for i in items),
    )


@dataclass(frozen=True)
class Baseline:
    """The request that a later one is compared with.

    后面的请求拿来做比较的那次请求。
    """

    shape: Shape
    at: float
    input_tokens: int
    model: str
    tier: str = ""


@dataclass(frozen=True)
class Pending:
    """A request that has been sent and not answered yet.

    一个已经发出、还没得到回答的请求。
    """

    session: str
    profile: str
    shape: Shape
    at: float
    model: str
    before: Baseline | None
    """The request before it in the same conversation, if this process saw one."""
    profile_before: Baseline | None
    """The last request of the same kind (profile) in any conversation."""
    cause: str | None = None
    """What was done to the history on purpose since the request before (see `CacheWatch.rewrote`)."""
    tier: str = ""
    """The service tier the request asked for (empty: the standard one)."""


def _slid(before: tuple[str, ...], now: tuple[str, ...]) -> bool:
    """Whether `now` is `before` with some of its oldest items dropped (and anything added after).

    `now` 是不是 `before` 去掉了一些最旧的条目（后面可能又加了东西）。
    """
    if not now or not before:
        return False
    try:
        start = before.index(now[0])
    except ValueError:
        return False
    if start == 0:
        return False
    kept = before[start:]
    return now[: len(kept)] == kept


def changed(before: Shape, now: Shape, *, history: bool = True) -> str | None:
    """The first thing that differs between two requests, in the order the prompt is laid out
    (tools, instructions, memory, history), or None.

    两次请求之间第一个不同的东西，按提示词排布的顺序（工具、指令、记忆、历史），没有则为 None。
    """
    if before.layout != now.layout:
        return LAYOUT
    if before.tools != now.tools:
        return TOOLS
    if before.static != now.static:
        return INSTRUCTIONS
    if before.memory != now.memory:
        return MEMORY
    if history and now.items[: len(before.items)] != before.items:
        return WINDOW if _slid(before.items, now.items) else HISTORY
    return None


def judge(pending: Pending, *, input_tokens: int, cached_tokens: int) -> tuple[str | None, int]:
    """(reason, lost tokens) for a request that was answered; reason is None when the cache did
    its job. `lost` is how much of the previous request's prompt was paid for again.

    一个已得到回答的请求的（原因，丢失的 token 数）；缓存起了作用时，原因为 None。`lost` 是上一次请求
    的提示词里，有多少又付了一次钱。
    """
    before = pending.before
    if before is None:
        reference = pending.profile_before
        if reference is not None and reference.model == pending.model:
            why = changed(reference.shape, pending.shape, history=False)
            if why in (TOOLS, INSTRUCTIONS, LAYOUT):
                return why, 0
        return COLD, 0
    if input_tokens < MIN_CACHEABLE and before.input_tokens < MIN_CACHEABLE:
        return None, 0
    if before.model != pending.model:
        return MODEL, 0
    shortfall = before.input_tokens - cached_tokens
    if shortfall <= max(TOLERANCE_TOKENS, before.input_tokens // 20):
        return None, 0
    if pending.at - before.at > LIFETIME_S:
        return IDLE, shortfall
    if before.tier != pending.tier:
        return TIER, shortfall
    why = changed(before.shape, pending.shape)
    if why in (HISTORY, WINDOW) and pending.cause:
        why = pending.cause
    return why or PROVIDER, shortfall


class CacheWatch:
    """Remembers the last request of each conversation (and of each kind of run), so the next one
    can be compared with it. In memory only: a restart means the first request of each
    conversation is `cold`, and no row is ever wrong because of it.

    记住每段对话（和每种运行）的上一次请求，这样下一次就能和它比较。只在内存里：重启意味着每段对话
    的第一次请求都是 `cold`，而不会有哪一行因此出错。
    """

    def __init__(self, capacity: int = 256) -> None:
        self.capacity = capacity
        self._sessions: OrderedDict[str, Baseline] = OrderedDict()
        self._profiles: dict[str, Baseline] = {}
        self._causes: dict[str, str] = {}
        self.refused: set[str] = set()
        """Models that answered that they do not take cache breakpoints (see `layers.py`)."""

    def before(
        self,
        *,
        session: str,
        profile: str,
        shape: Shape,
        at: float,
        model: str,
        tier: str = "",
    ) -> Pending:
        """Call when a request is about to be sent.  请求即将发出时调用。"""
        return Pending(
            session=session,
            profile=profile,
            shape=shape,
            at=at,
            model=model,
            before=self._sessions.get(session),
            profile_before=self._profiles.get(profile),
            cause=self._causes.get(session),
            tier=tier,
        )

    def after(
        self,
        pending: Pending,
        *,
        input_tokens: int,
        cached_tokens: int,
        written: int,
        written_12h: int,
        answered_at: float,
    ) -> CacheNote:
        """Call when the answer is in: remembers the request as the next one's reference and
        returns what to write down about it.

        答案回来时调用：把这次请求记下来，作为下一次的参照，并返回该记下的内容。
        """
        reason, lost = judge(pending, input_tokens=input_tokens, cached_tokens=cached_tokens)
        baseline = Baseline(pending.shape, answered_at, input_tokens, pending.model, pending.tier)
        self._sessions[pending.session] = baseline
        self._sessions.move_to_end(pending.session)
        while len(self._sessions) > self.capacity:
            self._sessions.popitem(last=False)
        self._profiles[pending.profile] = baseline
        self._causes.pop(pending.session, None)
        shape = pending.shape
        return CacheNote(
            layout=shape.layout,
            tools=shape.tools,
            static=shape.static,
            memory=shape.memory,
            items=len(shape.items),
            written=written,
            written_12h=written_12h,
            miss=reason,
            lost=lost,
        )

    def rewrote(self, session: str, cause: str) -> None:
        """The history of this conversation was changed on purpose (it was summarised): if the
        next request reads less because of it, that is the reason, not a mystery.

        这段对话的历史被有意改动了（被总结了）：如果下一次请求因此读得少，那就是原因，而不是个谜。
        """
        self._causes[session] = cause

    def forget(self, session: str) -> None:
        """The conversation was cleared: the next request starts from nothing.

        对话被清空了：下一次请求从零开始。
        """
        self._sessions.pop(session, None)
        self._causes.pop(session, None)
