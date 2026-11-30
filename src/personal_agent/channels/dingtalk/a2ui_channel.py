"""Owner-only outbound DingTalk channel authenticated entirely through DWS."""

from __future__ import annotations

from typing import TYPE_CHECKING

from personal_agent.channels.base import ChannelCapabilities, ChannelError
from personal_agent.channels.dingtalk.a2ui import (
    CardTarget,
    DwsCardClient,
    configured_target,
    deliver_card,
)
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, AccessDenied

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.core.outbox import OutMessage


class DingTalkA2UIChannel:
    name = "dingtalk"
    capabilities = ChannelCapabilities(markdown=True, proactive=True)

    def __init__(self, app: App, *, client: DwsCardClient | None = None) -> None:
        self.app = app
        self._client = client or DwsCardClient()

    def _authorize(self, message: OutMessage) -> CardTarget:
        target = configured_target()
        actor = message.payload.get("principal_id") or self.app.space_owner_id
        if target is None:
            raise ChannelError("Configure the private DingTalk DWS recipient", permanent=True)
        if (
            self.app.space_id != OWNER_SPACE
            or actor != OWNER_ID
            or message.recipient not in (None, target.open_id)
            or message.kind not in {"message", "notice"}
        ):
            raise ChannelError("DingTalk DWS delivery is limited to owner messages", permanent=True)
        try:
            self.app.require_actor(
                actor,
                version=message.payload.get("membership_version"),
                principal_version=message.payload.get("principal_version"),
            )
        except AccessDenied:
            raise ChannelError("The sender's authorization changed", permanent=True) from None
        return target

    async def send(self, message: OutMessage) -> None:
        target = self._authorize(message)

        def recheck() -> None:
            if self._authorize(message) != target:
                raise ChannelError("The configured DingTalk recipient changed", permanent=True)

        if not await deliver_card(self.app, message, target, self._client, recheck):
            raise ChannelError("DingTalk A2UI card is empty or too large", permanent=True)
