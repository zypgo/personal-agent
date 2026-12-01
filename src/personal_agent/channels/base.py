from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from personal_agent.core.outbox import OutMessage


class ChannelError(Exception):
    """Raised by `Channel.send` when the message was definitely NOT delivered.

    Anything else a channel raises means the outcome is unknown (the message may have gone
    out), and the dispatcher will not blindly resend it.

    `Channel.send` 在消息确定没有送达时抛出。

    渠道抛出的其他任何异常，都表示结果未知（消息可能已经发出去了），分发器不会盲目重发。
    """

    def __init__(
        self, message: str, *, permanent: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.permanent = permanent
        """Retrying cannot help (for example the owner blocked the bot)."""
        self.retry_after = retry_after


PULL_ONLY = frozenset({"cli", "web"})
"""Channels that show a message only when the owner looks: the terminal and the web page cannot
ping a phone. Unprompted news goes to one that can, when there is one."""


@dataclass(frozen=True)
class ChannelCapabilities:
    """Declared features, not a claim that a configured channel is connected.

    Optional metadata: third-party channels without it retain their existing contract and their
    capabilities are unknown. Adding a flag never grants permission or changes delivery policy.

    声明的功能，不代表某个已配置的渠道已经连上。

    可选的元数据：没有它的第三方渠道沿用原来的约定，它们的能力视为未知。加一个标志，绝不会授予权限，
    也不会改变投递策略。
    """

    text: bool = True
    markdown: bool = False
    images_in: bool = False
    audio_in: bool = False
    documents_out: bool = False
    proactive: bool = False
    approval_buttons: bool = False
    streaming: bool = False


BUILTIN_CAPABILITIES = {
    "telegram": ChannelCapabilities(
        markdown=True,
        images_in=True,
        audio_in=True,
        documents_out=True,
        proactive=True,
        approval_buttons=True,
    ),
    "web": ChannelCapabilities(
        markdown=True,
        images_in=True,
        audio_in=True,
        documents_out=True,
        approval_buttons=True,
        streaming=True,
    ),
    "dingtalk": ChannelCapabilities(markdown=True, proactive=True),
    "feishu": ChannelCapabilities(
        markdown=True,
        images_in=True,
        audio_in=True,
        documents_out=True,
        proactive=True,
        approval_buttons=True,
        streaming=True,
    ),
}


class Channel(Protocol):
    name: str

    async def send(self, message: OutMessage) -> None:
        """Deliver one message. Returning normally means the channel confirmed delivery.

        投递一条消息。正常返回，表示渠道确认已送达。
        """
        ...
