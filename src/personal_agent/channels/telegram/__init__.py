"""The Telegram channel: long polling in, outbox delivery out.

Telegram 渠道：长轮询收消息，通过发件箱投递。
"""

from personal_agent.channels.telegram.channel import TelegramChannel

__all__ = ["TelegramChannel"]
