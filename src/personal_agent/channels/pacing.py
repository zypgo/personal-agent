"""A short chat reply that arrives the way a person types it: a few messages, a beat apart.

In a chat app one block of three paragraphs reads like a letter. Sent as three messages with the
"typing…" indicator in between (Telegram) or a short pause (DingTalk), the same words read like a
person talking. Only plain, short replies to someone who is waiting get this. Anything formatted
(code, lists, tables, headings, quotes), long, urgent, a file or an approval request goes out
whole, so no structure is ever cut in two.

The pause follows how long the next message would take to type, between half a second and two and
a half (openclaw uses a similar 0.8 to 2.5 second "human delay" between blocks).

一条简短的聊天回复，像人打字那样一条一条到达：几条消息，隔一小会儿。

在聊天应用里，一整块三段的文字读起来像一封信。拆成三条消息发出，中间显示“正在输入…”（Telegram）或者
停一小会儿（钉钉），同样的话读起来就像有人在说话。只有发给正在等的人的、简单而短的纯文字回复才这样发。
任何带格式的内容（代码、列表、表格、标题、引用）、很长的、紧急的、文件或审批请求，都整条发出，这样就
不会把任何结构切成两半。

停顿的时间取决于下一条消息大概要打多久，在半秒到两秒半之间（openclaw 在消息块之间用类似的 0.8 到 2.5
秒的“人类延迟”）。
"""

from __future__ import annotations

import re

from personal_agent.config import ChatConfig
from personal_agent.core.outbox import OutMessage

MAX_CHARS = 700
"""Longer than this is not a chat message but a document: it stays in one piece."""
MIN_PAUSE_S = 0.5
PER_CHAR_S = 0.035
MAX_PAUSE_S = 2.5

_STRUCTURE = re.compile(
    r"^[ \t]*(?:[-*+•][ \t]|\d+[.)][ \t]|\d+、|[一二三四五六七八九十]+、|[（(]\d+[）)]|#{1,6}[ \t]|>|\|)",
    re.MULTILINE,
)
_FENCE = "```"
_PARAGRAPHS = re.compile(r"\n[ \t]*\n")


def chatty(message: OutMessage, cfg: ChatConfig) -> bool:
    """Whether this message is a plain reply to someone who is waiting for it.

    这条消息是不是发给正在等它的人的一条简单回复。
    """
    return (
        cfg.bubbles
        and message.kind == "message"
        and bool(message.payload.get("interactive"))
        and message.urgency != "urgent"
        and not message.payload.get("artifacts")
        and len(message.text) <= MAX_CHARS
    )


def bubbles(text: str, limit: int) -> list[str]:
    """The reply as chat messages: one per paragraph, at most `limit` (the rest joins the last).
    Text with any structure, or with no paragraph break, is one message.

    把回复拆成聊天消息：每段一条，最多 `limit` 条（多出来的并进最后一条）。带任何格式的文本，或者没
    有分段的文本，只发一条。
    """
    body = text.strip()
    if not body or _FENCE in body or _STRUCTURE.search(body):
        return [text]
    parts = [p.strip() for p in _PARAGRAPHS.split(body) if p.strip()]
    if len(parts) < 2:
        return [text]
    limit = max(1, limit)
    if len(parts) > limit:
        parts = [*parts[: limit - 1], "\n\n".join(parts[limit - 1 :])]
    return parts


def pause(text: str) -> float:
    """How long to show "typing…" before this message goes out.

    这条消息发出之前，“正在输入…”要显示多久。
    """
    return min(MAX_PAUSE_S, MIN_PAUSE_S + PER_CHAR_S * len(text))
