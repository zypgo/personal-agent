"""DingTalk's public A2UI delivery uses a designated DWS login identity."""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from personal_agent.channels.base import ChannelError, UnconfirmedDelivery
from personal_agent.channels.dingtalk import cards

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.core.outbox import OutMessage

A2UI_ENV = ("DINGTALK_A2UI_PROFILE", "DINGTALK_A2UI_BINDING", "DINGTALK_A2UI_OPEN_ID")
_LIMIT = 64 * 1024
_IDENTIFIER = re.compile(r"[A-Za-z0-9_.:@+/=-]{1,512}")
_OPEN_ID = re.compile(r"D(?:[A-Za-hj-z0-9]|i[iPSE]){10,511}")
_OPEN_ID_ESCAPES = {"ii": "i", "iP": "+", "iS": "/", "iE": "="}


@dataclass(frozen=True)
class CardTarget:
    profile: str
    open_id: str


def _valid_open_id(value: str) -> bool:
    if not _OPEN_ID.fullmatch(value):
        return False
    encoded = re.sub(r"i[iPSE]", lambda match: _OPEN_ID_ESCAPES[match[0]], value[1:])
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except binascii.Error:
        return False
    return bool(decoded) and len(decoded) % 8 == 0 and base64.b64encode(decoded).decode() == encoded


def configured_target() -> CardTarget | None:
    profile = os.environ.get("DINGTALK_A2UI_PROFILE", "").strip()
    open_id = os.environ.get("DINGTALK_A2UI_OPEN_ID", "").strip()
    org, sep, identity = profile.partition(":")
    if (
        not sep
        or ":" in identity
        or not _IDENTIFIER.fullmatch(org)
        or not _IDENTIFIER.fullmatch(identity)
        or not _valid_open_id(open_id)
    ):
        return None
    return CardTarget(profile, open_id)


def target_for(recipient: str | None) -> CardTarget | None:
    binding = os.environ.get("DINGTALK_A2UI_BINDING", "").strip()
    if not recipient or binding != recipient:
        return None
    try:
        address = json.loads(recipient)
    except ValueError:
        return None
    target = configured_target()
    if (
        target is None
        or not isinstance(address, list)
        or len(address) != 3
        or address[1] != target.profile.partition(":")[0]
    ):
        return None
    return target


class DwsCardClient:
    async def _run(
        self, target: CardTarget, args: list[str], content: bytes = b""
    ) -> tuple[int | None, Any]:
        # Pass only the platform configuration/locale, never Agent/LLM credentials.
        env = {
            name: os.environ[name]
            for name in (
                "PATH",
                "HOME",
                "LANG",
                "LC_ALL",
                "DWS_CONFIG_DIR",
                "DWS_KEYCHAIN_DIR",
                "XDG_CACHE_HOME",
            )
            if name in os.environ
        }
        try:
            process = await asyncio.create_subprocess_exec(
                "dws",
                "--profile",
                target.profile,
                "--format",
                "json",
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
        except OSError:
            raise ChannelError("DingTalk Workspace CLI is unavailable", permanent=True) from None

        async def exchange() -> bytes:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(content)
            await process.stdin.drain()
            process.stdin.close()
            stdout = bytearray()
            while data := await process.stdout.read(8192):
                stdout.extend(data)
                if len(stdout) > _LIMIT:
                    raise ValueError("Oversized DWS response")
            await process.wait()
            return bytes(stdout)

        try:
            stdout = await asyncio.wait_for(exchange(), timeout=45)
            result = json.loads(stdout)
        except (TimeoutError, OSError, ValueError):
            raise UnconfirmedDelivery("DingTalk A2UI did not return a readable receipt") from None
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                # Drain after killing so a paused stdout pipe cannot block the wait.
                await process.communicate()
        return process.returncode, result

    async def authenticated(self, target: CardTarget) -> bool:
        try:
            code, status = await self._run(target, ["auth", "status", "--readonly"])
        except (ChannelError, UnconfirmedDelivery):
            return False
        return (
            code == 0
            and isinstance(status, dict)
            and status.get("authenticated") is True
            and status.get("refresh_token_valid") is True
            and target.profile == f"{status.get('corp_id')}:{status.get('user_id')}"
        )

    async def _write(self, target: CardTarget, args: list[str], content: bytes) -> dict[str, Any]:
        code, result = await self._run(
            target, ["chat", "message", *args, "--content", "-"], content
        )
        if (
            code != 0
            or not isinstance(result, dict)
            or result.get("success") is not True
            or result.get("dryRun") is True
            or not isinstance(result.get("result"), dict)
            or result["result"].get("success") is False
        ):
            raise UnconfirmedDelivery("DingTalk A2UI did not confirm the write")
        return result["result"]

    async def create(self, target: CardTarget, content: bytes, summary: str) -> str:
        result = await self._write(
            target,
            [
                "send-a2ui-card",
                "--open-dingtalk-id",
                target.open_id,
                "--support-forward=false",
                "--summary",
                summary,
            ],
            content,
        )
        biz_id = result.get("bizId")
        if not isinstance(biz_id, str) or not _IDENTIFIER.fullmatch(biz_id):
            raise UnconfirmedDelivery("DingTalk A2UI did not return a card ID")
        return biz_id

    async def finish(self, target: CardTarget, biz_id: str, content: bytes) -> None:
        await self._write(
            target, ["update-a2ui-card", "--biz-id", biz_id, "--flow-status", "FINISH"], content
        )


def card_delivered(app: App, message: OutMessage) -> bool:
    current = app.outbox.get(message.id)
    state = (current or message).payload.get("dingtalk_a2ui_delivery")
    if state == "started":
        raise UnconfirmedDelivery("A previous DingTalk A2UI write needs verification")
    return state == "finished"


async def deliver_card(
    app: App,
    message: OutMessage,
    target: CardTarget,
    client: DwsCardClient,
    recheck: Callable[[], object],
) -> bool:
    if card_delivered(app, message):
        return True
    payloads = cards.reply_card(message.text, f"qixu-{uuid.uuid4().hex}")
    if payloads is None:
        return False
    initial, final = payloads

    def state(value: str) -> None:
        app.db.execute(
            """UPDATE outbox SET payload = json_set(payload, '$.dingtalk_a2ui_delivery', ?)
               WHERE id = ?""",
            (value, message.id),
        )

    claimed = app.db.execute(
        """UPDATE outbox SET payload = json_set(payload, '$.dingtalk_a2ui_delivery', 'started')
           WHERE id = ? AND COALESCE(json_extract(payload, '$.dingtalk_a2ui_delivery'), '')
             NOT IN ('started', 'finished')""",
        (message.id,),
    )
    if claimed.rowcount != 1:
        raise UnconfirmedDelivery("DingTalk A2UI delivery was already claimed")
    try:
        biz_id = await client.create(target, initial, "栖序回复")
    except ChannelError:
        state("not_sent")
        raise
    try:
        recheck()
        await client.finish(target, biz_id, final)
    except ChannelError:
        raise UnconfirmedDelivery("DingTalk accepted an A2UI card but did not finish it") from None
    state("finished")
    return True
