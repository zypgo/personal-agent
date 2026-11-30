"""Private application-robot conversations over DingTalk Stream, without a public listener.

Only locally paired staff IDs in the robot's own organization reach Ingress. Callback ACKs are
sent after local acceptance; the platform does not promise replay of missed robot messages.
Outbound replies and proactive notifications share one OpenAPI path and the normal Outbox.

通过钉钉 Stream 进行私有的应用机器人对话，不需要公网监听。

只有在本机配对过、并且属于机器人所在组织的员工 ID，才能到达 Ingress。回调的 ACK 在本地接受之后才发出；
平台不保证重放漏掉的机器人消息。出站的回复和主动通知共用同一条 OpenAPI 路径和正常的 Outbox。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any, Protocol

from websockets.asyncio.client import connect

from personal_agent.channels import pacing
from personal_agent.channels.base import ChannelCapabilities, ChannelError
from personal_agent.channels.dingtalk import cards
from personal_agent.channels.dingtalk.a2ui import (
    DwsCardClient,
    card_delivered,
    deliver_card,
    target_for,
)
from personal_agent.channels.dingtalk.api import (
    MESSAGE_TOPIC,
    DeliveryUncertain,
    DingTalkApi,
    DingTalkApiError,
)
from personal_agent.channels.ingress import Ingress
from personal_agent.channels.pairing import PAIRING_TTL_S
from personal_agent.collaboration.channel_routing import (
    ChannelRoute,
    incoming_route,
    validate_delivery,
)
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, IdentityError
from personal_agent.core.outbox import OutMessage
from personal_agent.core.sessions import DEFAULT_SESSION

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.daemon import Daemon

log = logging.getLogger(__name__)
# WebSocket debug logging includes ticket URLs and raw callback payloads. Keep transport logs
# off even if the owner enables application debug logging; our diagnostics name only outcomes.
# WebSocket 的调试日志里有 ticket URL 和原始回调内容。即使主人打开了应用的调试日志，也要把传输层的日
# 志关掉；我们自己的诊断只写结果。
_TRANSPORT_LOG = logging.Logger("personal_agent.dingtalk.transport", logging.CRITICAL + 1)
MAX_FRAME_BYTES = 131_072
MESSAGE_CHUNK_BYTES = 3_500


class StreamSocket(Protocol):
    def __aiter__(self) -> AsyncIterator[str | bytes]: ...

    async def send(self, message: str) -> None: ...


class _NoRedirectConnect(connect):
    # The URL contains a bearer ticket. Only the endpoint returned by the authenticated
    # gateway API is trusted, even if a redirect retains that ticket in its Location URL.
    # 这个 URL 里带着 bearer ticket。只信任经过认证的网关 API 返回的端点，即使重定向的 Location 里带
    # 着同一个 ticket 也一样。
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def open_stream(url: str) -> AbstractAsyncContextManager[StreamSocket]:
    return _NoRedirectConnect(
        url,
        open_timeout=10,
        close_timeout=5,
        ping_interval=20,
        ping_timeout=20,
        max_size=MAX_FRAME_BYTES,
        max_queue=16,
        logger=_TRANSPORT_LOG,
    )


def _identifier(value: object) -> str | None:
    if (
        isinstance(value, str)
        and value
        and len(value) <= 512
        and all(c.isprintable() and not c.isspace() for c in value)
    ):
        return value
    return None


def recipient_key(client_id: str, corp_id: str, staff_id: str) -> str:
    """Scope approvals to both application and organization, even when staff IDs are reused.

    把审批同时限定在应用和组织上，哪怕员工 ID 被重复使用。
    """
    return json.dumps([client_id, corp_id, staff_id], ensure_ascii=False, separators=(",", ":"))


def account_key(client_id: str, corp_id: str) -> str:
    """Stable account scope; staff IDs are only meaningful within this app and organization.

    稳定的账号范围；员工 ID 只在这个应用和这个组织内才有意义。
    """
    value = json.dumps([client_id, corp_id], ensure_ascii=False, separators=(",", ":"))
    return "dd:" + hashlib.sha256(value.encode()).hexdigest()


def message_key(client_id: str, corp_id: str, message_id: str) -> str:
    value = json.dumps([client_id, corp_id, message_id], ensure_ascii=False, separators=(",", ":"))
    return "dd:" + hashlib.sha256(value.encode()).hexdigest()


def chunks(text: str, *, max_bytes: int = MESSAGE_CHUNK_BYTES) -> list[str]:
    """Bound UTF-8 payloads without dropping characters or splitting a Unicode code point.

    按 UTF-8 切分到有限长度，不丢字符，也不把一个 Unicode 码点切开。
    """
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for char in text:
        width = len(char.encode("utf-8"))
        if current and size + width > max_bytes:
            parts.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += width
    if current:
        parts.append("".join(current))
    return parts or [""]


class DingTalkChannel:
    name = "dingtalk"
    capabilities = ChannelCapabilities(markdown=True, proactive=True)

    def __init__(
        self,
        app: App,
        *,
        api: DingTalkApi | None = None,
        connect_stream: Callable[[str], AbstractAsyncContextManager[StreamSocket]] = open_stream,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        card_client: DwsCardClient | None = None,
    ) -> None:
        self.app = app
        self.cfg = app.config.dingtalk
        self.client_id = os.environ.get(self.cfg.client_id_env, "").strip()
        self._secret = os.environ.get(self.cfg.client_secret_env, "").strip()
        if api is not None:
            self.client_id = api.client_id
        self.robot_code = self.cfg.robot_code or self.client_id
        self._api, self._owns_api = api, api is None
        self._connect, self._sleep = connect_stream, sleep
        self._cards = card_client or DwsCardClient()
        self.state = "stopped"
        self.last_error: str | None = None
        self.last_connected_at: float | None = None
        self.last_received_at: float | None = None

    def for_space(self, app: App) -> DingTalkChannel:
        """A delivery-only view shares the transport, never root memory or artifacts.

        只负责投递的视图，共用传输，但绝不共用根记忆或产物。
        """
        view = DingTalkChannel(
            app,
            api=self.api,
            connect_stream=self._connect,
            sleep=self._sleep,
            card_client=self._cards,
        )
        view.cfg = self.cfg
        view.robot_code = self.robot_code
        return view

    @property
    def configured(self) -> bool:
        return self._api is not None or bool(self.client_id and self._secret)

    @property
    def api(self) -> DingTalkApi:
        if self._api is None:
            if not self.configured:
                raise ChannelError(
                    f"Set {self.cfg.client_id_env} and {self.cfg.client_secret_env} to connect DingTalk",
                    permanent=True,
                )
            self._api = DingTalkApi(self.client_id, self._secret)
        return self._api

    def health(self) -> dict[str, Any]:
        """Observed in-process state, without tokens, request URLs, or message content.

        进程内观察到的状态，不含 token、请求 URL 和消息内容。
        """
        return {
            "state": self.state,
            "configured": self.configured,
            "last_error": self.last_error,
            "last_connected_at": self.last_connected_at,
            "last_received_at": self.last_received_at,
        }

    async def close(self) -> None:
        if self._api is not None and self._owns_api:
            api, self._api = self._api, None
            await api.aclose()

    def _staff_for(self, message: OutMessage) -> str:
        target = message.recipient
        if not target:
            recent = self.app.pairing.recent_sender(self.name)
            if recent is None:
                raise ChannelError(
                    "No DingTalk account is paired. Message the robot, then run "
                    "`pa channels approve dingtalk CODE` on this computer.",
                    permanent=True,
                )
            target = recent.sender
        try:
            parts = json.loads(target)
        except (TypeError, ValueError):
            parts = None
        if (
            not isinstance(parts, list)
            or len(parts) != 3
            or not all(_identifier(part) for part in parts)
            or parts[0] != self.client_id
            or (self.cfg.corp_id is not None and parts[1] != self.cfg.corp_id)
            or recipient_key(*parts) != target
        ):
            raise ChannelError(
                "That DingTalk pairing belongs to a different application or organization",
                permanent=True,
            )
        validate_delivery(
            self.app,
            message,
            channel=self.name,
            account=account_key(parts[0], parts[1]),
            sender=parts[2],
            recipient=target,
            legacy_sender=target,
        )
        return str(parts[2])

    async def send(self, message: OutMessage) -> None:
        staff = self._staff_for(message)
        text = message.text
        if message.channel == self.name and message.payload.get("final_response") is True:
            if card_delivered(self.app, message):
                return
            if self.cfg.a2ui and self.app.space_id == OWNER_SPACE:
                target = target_for(message.recipient)
                if target is not None:
                    try:
                        if await deliver_card(
                            self.app, message, target, self._cards, lambda: self._staff_for(message)
                        ):
                            return
                    except ChannelError:
                        log.warning(
                            "DingTalk A2UI CLI could not start; using the paired robot reply"
                        )
                text = cards.visible_text(text) or "这次未能生成卡片内容。"
        if message.kind == "approval_request" and not message.payload.get("question"):
            # (A question a tool asks already says how to answer it, with the value to write.)
            # （工具提的问题，自己已经说了怎么回答，包括要写的那个值。）
            ids = message.payload.get("approval_ids") or []
            ids = [i for i in ids if isinstance(i, int) and not isinstance(i, bool) and i > 0]
            if ids:
                text += f"\n\nReply `/approve {ids[0]}` or `/deny {ids[0]}`. `/approvals` lists all pending actions."
        chat_cfg = self.app.config.chat
        texts = (
            pacing.bubbles(text, chat_cfg.max_bubbles)
            if pacing.chatty(message, chat_cfg)
            else [text]
        )
        pieces: list[str] = []
        opens: set[int] = set()  # where a new chat message starts / 一条新的聊天消息从这里开始
        for each in texts:
            if pieces:
                opens.add(len(pieces))
            pieces.extend(chunks(each))
        for index, piece in enumerate(pieces):
            try:
                # Recheck revocation between chunks, not just once before a long response.
                # 在分块之间重新检查是否已被撤销，而不是在长回复之前只查一次。
                if self._staff_for(message) != staff:
                    raise ChannelError("The DingTalk recipient changed", permanent=True)
                if index in opens:
                    await self._sleep(pacing.pause(piece))
                await self.api.send_message(self.robot_code, staff, piece)
            except ChannelError:
                if index:
                    raise DeliveryUncertain(
                        f"{index} DingTalk message part(s) were accepted before delivery stopped"
                    ) from None
                raise

    async def run(self, daemon: Daemon) -> None:
        if not self.configured:
            self.state, self.last_error = (
                "error",
                f"Set {self.cfg.client_id_env} and {self.cfg.client_secret_env}",
            )
            log.error("DingTalk is enabled but credentials are missing")
            return
        ingress = Ingress(self.app, wake=daemon.wake)
        backoff = 1.0
        try:
            while not bool(daemon.stopping):
                self.state = "connecting"
                try:
                    # 每次尝试都用一张新的一次性 ticket。
                    url = await self.api.open_connection()  # A new one-use ticket every attempt.
                    async with self._connect(url) as socket:
                        self.state, self.last_error = "connected", None
                        self.last_connected_at = self.app.clock.now()
                        log.info("DingTalk Stream connected")
                        async for raw in socket:
                            backoff = 1.0
                            if not await self._frame(raw, socket, ingress) or daemon.stopping:
                                break
                except asyncio.CancelledError:
                    raise
                except DingTalkApiError as exc:
                    self.last_error = str(exc)
                    if exc.permanent:
                        self.state = "error"
                        log.error("DingTalk could not authenticate or open its Stream connection")
                        return
                except Exception as exc:
                    # Exceptions from a websocket can contain its ticket URL; never log them.
                    # websocket 的异常里可能带着它的 ticket URL；绝不要记到日志里。
                    self.last_error = f"Stream interrupted ({type(exc).__name__})"
                if daemon.stopping:
                    break
                self.state = "reconnecting"
                log.info("DingTalk Stream disconnected; reconnecting")
                await self._sleep(backoff + random.uniform(0, 0.5))  # noqa: S311 - retry jitter
                backoff = min(backoff * 2, 60.0)
        finally:
            if self.state != "error":
                self.state = "stopped"
            await self.close()

    async def _frame(self, raw: str | bytes, socket: StreamSocket, ingress: Ingress) -> bool:
        try:
            frame = json.loads(raw)
        except (ValueError, TypeError):
            return True
        if not isinstance(frame, dict) or not isinstance(frame.get("headers"), dict):
            return True
        headers = frame["headers"]
        kind, topic = frame.get("type"), headers.get("topic")
        if kind == "SYSTEM" and topic == "disconnect":
            return False
        message_id = _identifier(headers.get("messageId"))
        if message_id is None:
            return True
        try:
            data = json.loads(frame.get("data", ""))
        except (ValueError, TypeError):
            await self._ack(socket, message_id, 400)
            return True
        if not isinstance(data, dict):
            await self._ack(socket, message_id, 400)
            return True
        self.last_received_at = self.app.clock.now()
        if kind == "SYSTEM" and topic == "ping":
            await self._ack(socket, message_id, 200, {"opaque": data.get("opaque")})
        elif kind == "CALLBACK" and topic == MESSAGE_TOPIC:
            try:
                await self._message(data, ingress)
            except Exception:
                await self._ack(socket, message_id, 500)
                raise
            await self._ack(socket, message_id, 200)
        else:
            await self._ack(socket, message_id, 404)
        return True

    @staticmethod
    async def _ack(
        socket: StreamSocket, message_id: str, code: int, data: dict[str, Any] | None = None
    ) -> None:
        await socket.send(
            json.dumps(
                {
                    "code": code,
                    "message": "OK" if code == 200 else "Not accepted",
                    "headers": {"messageId": message_id, "contentType": "application/json"},
                    "data": json.dumps({"response": None} if data is None else data),
                }
            )
        )

    async def _message(self, data: dict[str, Any], ingress: Ingress) -> None:
        if data.get("conversationType") != "1":
            # 群聊不是主人的私有控制渠道。
            return  # Groups are not an owner's private control channel.
        corp = _identifier(data.get("senderCorpId"))
        staff = _identifier(data.get("senderStaffId"))
        mid = _identifier(data.get("msgId"))
        if (
            not corp
            or not staff
            or not mid
            or data.get("chatbotCorpId") != corp
            or data.get("robotCode") != self.robot_code
            or (self.cfg.corp_id is not None and corp != self.cfg.corp_id)
        ):
            return
        recipient = recipient_key(self.client_id, corp, staff)
        account = account_key(self.client_id, corp)
        text = data.get("text")
        content = text.get("content") if isinstance(text, dict) else None
        if (
            self.app.identities is not None
            and data.get("msgtype") == "text"
            and isinstance(content, str)
            and content.strip().split(maxsplit=1)[0:1] == ["/bind"]
        ):
            parts = content.strip().split()
            try:
                if len(parts) != 2:
                    raise IdentityError("Use /bind followed by the one-time code.")
                self.app.identities.bind_channel(parts[1], self.name, account, staff, recipient)
            except IdentityError:
                reply = "The binding code is invalid or expired. Generate a new one in the workspace Devices page."
            else:
                reply = "This chat is now bound to your selected space. Your next message will be sent there."
            # This capability is consumed locally and never enters the transcript, inbox or log.
            # 这个能力只在本地使用，绝不会进入对话记录、收件箱或日志。
            await self.api.send_message(self.robot_code, staff, reply, markdown=False)
            return
        pairing = self.app.pairing
        route = incoming_route(
            self.app,
            ingress,
            channel=self.name,
            account=account,
            sender=staff,
            recipient=recipient,
            legacy_sender=recipient,
        )
        if route is None:
            await self._stranger(recipient, staff, str(data.get("senderNick") or ""))
            return
        external_id = message_key(self.client_id, corp, mid)
        if (
            data.get("msgtype") != "text"
            or not isinstance(text, dict)
            or not isinstance(text.get("content"), str)
        ):
            self._notice(
                recipient,
                external_id,
                "This DingTalk channel accepts text. Use the web page for pictures and voice.",
                route=route,
            )
            route.ingress.wake()
            return
        # This branch is text-only: Ingress cannot perform transcription or other network work
        # inside the transaction. Commands, their dedupe marker and their reply commit together.
        # 这个分支只处理文本：Ingress 不能在事务里做转写或其他网络操作。命令、它们的去重标记和它们的
        # 回复，一起提交。
        with route.app.db.tx():
            if route.legacy or (
                route.app.space_id == OWNER_SPACE and route.principal_id == OWNER_ID
            ):
                pairing.touch(self.name, recipient)
            result = await route.ingress.owner_message(
                channel=self.name,
                text=text["content"],
                external_id=external_id,
                recipient=recipient,
                **route.authority,
            )
            if result.status == "rejected" and result.reply:
                self._notice(recipient, external_id, result.reply, route=route)
        if result.status == "rejected":
            route.ingress.wake()

    def _notice(
        self,
        recipient: str,
        external_id: str,
        text: str,
        *,
        route: ChannelRoute | None = None,
    ) -> None:
        app = route.app if route else self.app
        app.outbox.enqueue(
            session_key=DEFAULT_SESSION,
            channel=self.name,
            recipient=recipient,
            text=text,
            kind="notice",
            dedupe_key=f"dingtalk-notice:{external_id}",
            extra={"interactive": True, **(route.authority if route else {})},
        )

    async def _stranger(self, recipient: str, staff: str, label: str) -> None:
        request = self.app.pairing.request(self.name, recipient, label)
        if request is None or request.notified_at is not None:
            return
        text = (
            "This is a private assistant. On the computer running it, enter:\n\n"
            f"pa channels approve dingtalk {request.code}\n\n"
            f"The pairing code expires in {int(PAIRING_TTL_S // 60)} minutes."
        )
        if self.app.identities is not None:
            text = (
                "Open your Qixu workspace, choose a space, and use Devices → "
                "Generate channel binding code. Send /bind followed by that code here. "
                "New collaborators must first accept a project invitation."
            )
        try:
            await self.api.send_message(self.robot_code, staff, text, markdown=False)
        except (ChannelError, DeliveryUncertain):
            log.warning("Could not deliver a DingTalk pairing code; the next message can retry")
            return
        self.app.pairing.mark_notified(request.code)
