"""Telegram: talk to the agent from a phone, and let it reach you there.

One long-polling loop receives updates (no public address or open port needed; it works behind
any NAT), and `send` delivers outbox messages. Both are the same object because they share the
bot token and the connection.

Who may talk: only Telegram accounts the owner approved on this machine (`pa channels approve`).
A stranger who finds the bot gets one reply with a pairing code and nothing else; their messages
never become events, so they cost nothing and cannot try to talk the model into anything.
Groups and channels are ignored: this is a private assistant.

Telegram：用手机和 agent 说话，也让它能找到你。

一个长轮询循环接收更新（不需要公网地址或开放端口，在任何 NAT 后面都能用），`send` 投递发件箱的消息。
这两件事是同一个对象，因为它们共用机器人的 token 和连接。

谁可以说话：只有主人在这台机器上批准过的 Telegram 账号（`pa channels approve`）。找到这个机器人的陌
生人，只会得到一条带配对码的回复，别的什么都没有；他们的消息永远不会变成事件，所以不花钱，也没法想办
法说服模型做任何事。群和频道都忽略：这是一个私人助手。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import httpx

from personal_agent.channels import pacing
from personal_agent.channels.base import ChannelCapabilities, ChannelError
from personal_agent.channels.ingress import Accepted, Ingress, Upload
from personal_agent.channels.pairing import PAIRING_TTL_S
from personal_agent.channels.telegram.api import NotSent, TelegramApi, TelegramApiError
from personal_agent.channels.telegram.render import Piece, render
from personal_agent.collaboration.channel_routing import (
    incoming_route,
    legacy_allowed,
    validate_delivery,
)
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, IdentityError
from personal_agent.core.artifacts import ArtifactError
from personal_agent.core.outbox import OutMessage
from personal_agent.core.sessions import DEFAULT_SESSION

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.daemon import Daemon

log = logging.getLogger(__name__)

OFFSET_KEY = "telegram:offset"
MAX_SEND_ATTEMPTS = 3
HANDLE_ATTEMPTS = 3
MAX_WAIT_S = 30.0
"""A rate-limit wait longer than this is handed back to the dispatcher instead of slept through."""
CONFLICT_WAIT_S = 30.0
TYPING_EVERY_S = 4.5
TYPING_MAX_S = 600.0
PHOTO_MAX_SIDE = 1600
"""Telegram offers each photo in several sizes; the biggest one that is still a sensible thing to
upload to a model."""
UNSUPPORTED = "I can only read text, pictures and voice messages here."
_FORWARD_FIELDS = (
    "forward_origin",
    "forward_from",
    "forward_from_chat",
    "forward_sender_name",
    "forward_date",
    "is_automatic_forward",
)


class PartialDelivery(Exception):
    """Some pieces of a long message arrived and a later one did not. The outcome is unknown, not
    "not delivered": sending the whole message again would repeat the pieces that arrived.

    一条长消息的一部分已经到了，后面一部分没到。结果是未知，而不是“没送到”：把整条消息再发一遍，会让
    已经到了的那几块重复出现。
    """


def approval_markup(
    ids: list[int],
    *,
    all_button: bool = True,
    space_id: str | None = None,
    membership_version: int | None = None,
    approve: bool = True,
) -> dict[str, Any]:
    """Buttons under an approval request: one pair per request, and "all" when there are several
    (and `all_button`: "all" is what is waiting in the owner's own conversation, which is not what
    a timer's run or a webhook asked about). `approve=False` leaves out the yes: a question that
    needs a value written is not answered by pressing it, so only declining is offered.

    审批请求下面的按钮：每个请求一对，请求有好几个时再加一个“全部”（`all_button`：“全部”指主人自己那
    段对话里正在等的，不是某个定时任务的运行，也不是 webhook 问的那些）。`approve=False` 去掉“批准”：
    一个需要写下一个值的问题，按一下按钮是回答不了的，所以只提供拒绝。
    """
    # IDs are local to a space. Old buttons must never approve a coincidentally identical ID
    # after this external account is rebound to a different space or membership generation.
    # ID 只在一个空间内有效。这个外部账号换绑到另一个空间或成员代之后，旧按钮绝不能批准一个碰巧相同
    # 的 ID。
    prefix = f"ap3:{space_id}:{membership_version}:" if space_id is not None else "ap:"
    rows = [
        [
            *([{"text": f"✅ Approve #{i}", "callback_data": f"{prefix}{i}:y"}] if approve else []),
            {"text": f"❌ Deny #{i}", "callback_data": f"{prefix}{i}:n"},
        ]
        for i in ids[:6]
    ]
    if len(ids) > 1 and all_button:
        rows.append(
            [
                *(
                    [{"text": "✅ Approve all", "callback_data": f"{prefix}all:y"}]
                    if approve
                    else []
                ),
                {"text": "❌ Deny all", "callback_data": f"{prefix}all:n"},
            ]
        )
    return {"inline_keyboard": rows}


class TelegramChannel:
    name = "telegram"
    capabilities = ChannelCapabilities(
        markdown=True,
        images_in=True,
        audio_in=True,
        documents_out=True,
        proactive=True,
        approval_buttons=True,
    )

    def __init__(
        self,
        app: App,
        *,
        api: TelegramApi | None = None,
        sleep: Any = asyncio.sleep,
    ) -> None:
        self.app = app
        self.cfg = app.config.telegram
        self._api = api
        self._sleep = sleep
        self._owns_api = api is None
        self._token = os.environ.get(self.cfg.token_env, "").strip()
        self._account_id = ""
        self._account_lock = asyncio.Lock()
        self._transport = self

    def for_space(self, app: App) -> TelegramChannel:
        """Delivery-only view: shared authenticated transport, space-local artifacts and guards.

        只负责投递的视图：共用已认证的传输，产物和防护则是这个空间自己的。
        """
        view = TelegramChannel(app, api=self.api, sleep=self._sleep)
        view.cfg = self.cfg
        view._transport = self._transport
        return view

    async def _account(self) -> str:
        transport = self._transport
        if not transport._account_id:
            async with transport._account_lock:
                if not transport._account_id:
                    me = await transport.api.get_me()
                    bot_id = str(me.get("id", ""))
                    if not bot_id.isdigit() or bot_id == "0":
                        raise ChannelError(
                            "Telegram did not confirm the bot identity", permanent=True
                        )
                    transport._account_id = bot_id
        return transport._account_id

    # ---- the connection ---------------------------------------------------------------
    # ---- 连接 ----
    @property
    def configured(self) -> bool:
        return self._api is not None or bool(self._token)

    @property
    def api(self) -> TelegramApi:
        if self._api is None:
            if not self._token:
                raise ChannelError(
                    f"{self.cfg.token_env} is not set, so Telegram cannot be reached",
                    permanent=True,
                )
            self._api = TelegramApi(
                self._token, api_base=self.cfg.api_base, proxy=self.cfg.proxy or None
            )
        return self._api

    async def close(self) -> None:
        if self._api is not None and self._owns_api:
            api, self._api = self._api, None
            await api.aclose()

    # ---- sending ----------------------------------------------------------------------
    # ---- 发送 ----
    def _chat_for(self, message: OutMessage) -> str:
        """Where this message goes: the chat it answers, else the most recently active paired
        account. Never anyone who is not approved, whatever the message says.

        这条消息发往哪里：它所回复的那个聊天，否则就是最近活跃的已配对账号。无论消息里怎么说，都绝不
        会发给没被批准的人。
        """
        pairing = self.app.pairing
        chat = message.recipient
        if not chat:
            recent = pairing.recent_sender(self.name)
            if recent is None:
                raise ChannelError(
                    "no Telegram account is paired yet (message the bot, then "
                    "`pa channels approve telegram CODE`)",
                    permanent=True,
                )
            chat = recent.sender
        validate_delivery(
            self.app,
            message,
            channel=self.name,
            account=self._transport._account_id,
            sender=str(chat),
            recipient=str(chat),
            legacy_sender=str(chat),
        )
        return str(chat)

    async def send(self, message: OutMessage) -> None:
        if self.app.identities is not None:
            await self._account()
        chat = self._chat_for(message)
        if message.kind == "artifact" or message.payload.get("artifacts"):
            await self._send_document(chat, message)
            return
        chat_cfg = self.app.config.chat
        texts = (
            pacing.bubbles(message.text, chat_cfg.max_bubbles)
            if pacing.chatty(message, chat_cfg)
            else [message.text]
        )
        pieces: list[Piece] = []
        # 一条新的聊天消息从这里开始，以及它说了什么
        opens: dict[int, str] = {}  # where a new chat message starts, and what it says
        for text in texts:
            if pieces:
                opens[len(pieces)] = text
            pieces.extend(render(text))
        ids = [int(i) for i in message.payload.get("approval_ids") or []]
        markup = None
        if message.kind == "approval_request" and ids:
            scoped = self.app.identities is not None
            actor = str(message.payload.get("principal_id") or self.app.space_owner_id)
            versions = self.app.actor_snapshot(actor) if scoped else {}
            markup = approval_markup(
                ids,
                all_button=message.session_key == DEFAULT_SESSION,
                space_id=self.app.space_id if scoped else None,
                membership_version=versions.get("membership_version"),
                approve=not message.payload.get("needs_text"),
            )
        silent = message.urgency == "low"
        for index, piece in enumerate(pieces):
            last = index == len(pieces) - 1
            try:
                if self._chat_for(message) != chat:
                    raise ChannelError("The Telegram recipient changed", permanent=True)
                if index in opens:
                    await self._beat(chat, opens[index])
                await self._send_piece(
                    chat,
                    piece,
                    markup if last else None,
                    silent,
                    authorize=lambda: self._chat_for(message),
                )
            except ChannelError as exc:
                if index:
                    raise PartialDelivery(
                        f"{index} of {len(pieces)} parts were delivered before: {exc}"
                    ) from exc
                raise

    async def _beat(self, chat: str, text: str) -> None:
        """The pause between two chat messages of one reply: "typing…", then a moment.

        一条回复的两条聊天消息之间的停顿：“正在输入…”，然后稍等一下。
        """
        with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
            await self.api.send_chat_action(chat)
        await self._sleep(pacing.pause(text))

    async def _send_document(self, chat: str, message: OutMessage) -> None:
        """A file and its caption are one operation, so no text is sent ahead of the upload.

        一个文件和它的说明文字是一次操作，所以上传之前不会先发任何文字。
        """
        artifacts = message.payload.get("artifacts")
        if (
            not isinstance(artifacts, list)
            or len(artifacts) != 1
            or not isinstance(artifacts[0], dict)
            or not isinstance(artifacts[0].get("id"), str)
        ):
            raise ChannelError(
                "A file notification must contain exactly one artifact.", permanent=True
            )
        try:
            artifact, content = await asyncio.to_thread(self.app.artifacts.read, artifacts[0]["id"])
        except ArtifactError as exc:
            raise ChannelError(str(exc), permanent=True) from None
        if artifact.session_key != message.session_key or artifact.outbox_id != message.id:
            raise ChannelError("The artifact does not belong to this notification.", permanent=True)
        # Reading/hashing the snapshot yields to other work. A revocation or a different most
        # recently active recipient during that await must take effect before bytes leave.
        # 读取和计算快照的哈希会让出执行权给别的工作。在这次等待期间，如果授权被撤销，或者最近活跃的
        # 收件人变了，必须在字节发出去之前就生效。
        if self._chat_for(message) != chat:
            raise ChannelError("The Telegram recipient changed before upload.", permanent=True)
        try:
            await self.api.send_document(
                chat,
                content,
                filename=artifact.name,
                mime=artifact.mime,
                caption=message.text,
                silent=message.urgency == "low",
            )
        except NotSent as exc:
            raise ChannelError(str(exc)) from None
        except TelegramApiError as exc:
            if exc.status == 429:
                raise ChannelError(str(exc), retry_after=exc.retry_after or 1.0) from None
            if exc.permanent or exc.status in (413, 422):
                raise ChannelError(str(exc), permanent=True) from None
            # A server error or ambiguous reply may arrive after Telegram accepted the file.
            # Let Dispatcher park it as maybe_sent; retrying here could upload a duplicate.
            # 服务器错误或含糊的回复，可能出现在 Telegram 已经收下文件之后。让 Dispatcher 把它搁成
            # maybe_sent；在这里重试，可能会重复上传。
            raise

    async def _send_piece(
        self,
        chat: str,
        piece: Piece,
        markup: dict[str, Any] | None,
        silent: bool,
        *,
        authorize: Callable[[], str],
    ) -> None:
        api = self.api
        for attempt in range(1, MAX_SEND_ATTEMPTS + 1):
            try:
                if authorize() != chat:
                    raise ChannelError("The Telegram recipient changed", permanent=True)
                try:
                    await api.send_message(
                        chat, piece.html, parse_mode="HTML", reply_markup=markup, silent=silent
                    )
                except TelegramApiError as exc:
                    if not exc.unparsable:
                        raise
                    # Telegram did not like our markup: send the words, plain.
                    # Telegram 不喜欢我们的标记：把话原样发出去，用纯文本。
                    if authorize() != chat:
                        raise ChannelError(
                            "The Telegram recipient changed", permanent=True
                        ) from None
                    await api.send_message(chat, piece.plain, reply_markup=markup, silent=silent)
                return
            except NotSent as exc:
                raise ChannelError(str(exc)) from None
            except TelegramApiError as exc:
                if exc.status == 429:
                    wait = exc.retry_after or 1.0
                    if attempt < MAX_SEND_ATTEMPTS and wait <= MAX_WAIT_S:
                        await self._sleep(wait + 0.5)
                        continue
                    raise ChannelError(str(exc), retry_after=wait) from None
                if exc.status >= 500:
                    if attempt < MAX_SEND_ATTEMPTS:
                        await self._sleep(2.0 * attempt)
                        continue
                    # Telegram failed, but we cannot know it did nothing: leave it to the caller.
                    # Telegram 失败了，但我们没法知道它是不是什么都没做：交给调用方处理。
                    raise
                raise ChannelError(str(exc), permanent=exc.permanent) from None

    # ---- receiving --------------------------------------------------------------------
    # ---- 接收 ----
    async def run(self, daemon: Daemon) -> None:
        """Poll Telegram until the daemon stops. Called under supervision (restarted on a crash).

        一直轮询 Telegram，直到守护进程停止。在看管之下被调用（崩溃后会重启）。
        """
        if not self.configured:
            log.error(
                "Telegram is enabled but %s is not set in .env; the channel is off",
                self.cfg.token_env,
            )
            return
        ingress = Ingress(self.app, wake=daemon.wake)
        typing = asyncio.create_task(self._typing_loop(daemon), name="telegram-typing")
        try:
            try:
                me = await self.api.get_me()
            except TelegramApiError as exc:
                if exc.status in (401, 404):
                    log.error("Telegram rejected the bot token; the channel is off (%s)", exc)
                    return
                raise
            bot_id = str(me.get("id", ""))
            if not bot_id.isdigit() or bot_id == "0":
                raise ChannelError("Telegram did not confirm the bot identity", permanent=True)
            self._account_id = bot_id
            log.info("Telegram bot @%s is listening", me.get("username", "?"))
            await self._poll(daemon, ingress)
        except asyncio.CancelledError:
            await self.close()
            raise
        finally:
            typing.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await typing

    async def _poll(self, daemon: Daemon, ingress: Ingress) -> None:
        app = self.app
        offset = int(app.db.kv_get(OFFSET_KEY) or 0)
        backoff = 1.0
        while not daemon.stopping:
            try:
                updates = await self.api.get_updates(offset, self.cfg.poll_timeout_s)
                backoff = 1.0
            except TelegramApiError as exc:
                if exc.status in (401, 404):
                    log.error("Telegram rejected the bot token; the channel is off (%s)", exc)
                    return
                if exc.status == 409:
                    await self._conflict(exc)
                    continue
                log.warning("Telegram error while polling: %s", exc)
                await self._sleep(exc.retry_after or backoff)
                backoff = min(backoff * 2, 60.0)
                continue
            except (NotSent, httpx.HTTPError) as exc:
                log.warning(
                    "Telegram is unreachable (%s); trying again in %.0f s",
                    type(exc).__name__,
                    backoff,
                )
                await self._sleep(backoff)
                backoff = min(backoff * 2, 60.0)
                continue
            for update in updates:
                await self._handle_reliably(update, ingress)
                # Only now, with the update safely in the inbox (or given up on), move past it.
                # 直到现在，更新已经安全地进了收件箱（或者已经放弃），才越过它往前走。
                offset = int(update["update_id"]) + 1
                app.db.kv_set(OFFSET_KEY, str(offset), now=app.clock.now())

    async def _handle_reliably(self, update: dict[str, Any], ingress: Ingress) -> None:
        """Handle one update; a failure that is not Telegram's (a locked database) is retried
        a few times, since handling is idempotent. One that never works is given up on, with the
        owner told, so a single poisonous update cannot stall the whole conversation.

        处理一条更新；不是 Telegram 的原因造成的失败（比如数据库被锁），会重试几次，因为处理是幂等的。
        一直不成功的就放弃，并告诉主人，这样一条有毒的更新就不会拖住整段对话。
        """
        for attempt in range(1, HANDLE_ATTEMPTS + 1):
            try:
                await self._handle(update, ingress)
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception(
                    "could not handle Telegram update %s (attempt %d)",
                    update.get("update_id"),
                    attempt,
                )
                if attempt < HANDLE_ATTEMPTS:
                    await self._sleep(float(attempt))
        message = update.get("message") or {}
        sender, chat = message.get("from") or {}, message.get("chat") or {}
        if chat.get("type") == "private" and self.app.pairing.is_approved(
            self.name, str(sender.get("id", ""))
        ):
            await self._say(str(chat["id"]), "这条消息没处理成功，请再发一次。")

    async def _conflict(self, exc: TelegramApiError) -> None:
        if "webhook" in exc.description.lower():
            log.warning("a webhook is set for this bot; removing it so polling can work")
            try:
                await self.api.delete_webhook()
                return
            except (TelegramApiError, NotSent, httpx.HTTPError):
                log.warning("could not remove the webhook", exc_info=True)
        else:
            log.warning(
                "another program is polling this bot (%s). Only one can; waiting %.0f s",
                exc.description,
                CONFLICT_WAIT_S,
            )
        await self._sleep(CONFLICT_WAIT_S)

    # ---- one update -------------------------------------------------------------------
    # ---- 一条更新 ----
    async def _handle(self, update: dict[str, Any], ingress: Ingress) -> None:
        if callback := update.get("callback_query"):
            await self._callback(callback, ingress)
            return
        message = update.get("message")
        if not isinstance(message, dict):
            # 编辑过的消息、频道帖子和其他东西，都不算对话
            return  # edited messages, channel posts and the rest are not conversation
        sender = message.get("from") or {}
        chat = message.get("chat") or {}
        if chat.get("type") != "private" or sender.get("is_bot") or "id" not in sender:
            return
        sender_id, chat_id = str(sender["id"]), str(chat["id"])
        if sender_id != chat_id:
            # 只信任经服务商确认的发送者自己的私聊。
            return  # Only the provider-confirmed sender's own private conversation is trusted.
        account = await self._account() if self.app.identities is not None else ""
        text = str(message.get("text") or message.get("caption") or "")
        if (
            self.app.identities is not None
            and isinstance(message.get("text"), str)
            and not any(message.get(k) for k in _FORWARD_FIELDS)
            and text.strip().split(maxsplit=1)[0:1] == ["/bind"]
        ):
            parts = text.strip().split()
            try:
                if len(parts) != 2:
                    raise IdentityError("Use /bind followed by the one-time code.")
                self.app.identities.bind_channel(parts[1], self.name, account, sender_id, chat_id)
            except IdentityError:
                await self._say(
                    chat_id,
                    "The binding code is invalid or expired. Generate a new one in the workspace Devices page.",
                )
            else:
                await self._say(
                    chat_id,
                    "This chat is now bound to your selected space. Your next message will be sent there.",
                )
            return
        pairing = self.app.pairing
        route = incoming_route(
            self.app,
            ingress,
            channel=self.name,
            account=account,
            sender=sender_id,
            recipient=chat_id,
            legacy_sender=sender_id,
        )
        if route is None:
            await self._stranger(sender, chat_id)
            return
        if route.legacy or (route.app.space_id == OWNER_SPACE and route.principal_id == OWNER_ID):
            pairing.touch(self.name, sender_id)

        images: list[Upload] = []
        voice: Upload | None = None
        media = route.app.config.media
        try:
            if photos := message.get("photo"):
                images.append(await self._photo(photos))
            elif (doc := message.get("document")) and str(doc.get("mime_type", "")).startswith(
                "image/"
            ):
                images.append(
                    Upload(await self._download(doc, media.max_image_bytes), str(doc["mime_type"]))
                )
            elif (clip := message.get("voice") or message.get("audio")) is not None:
                voice = Upload(
                    await self._download(clip, media.max_voice_bytes),
                    str(clip.get("mime_type") or "audio/ogg"),
                    str(clip.get("file_name") or ""),
                    float(clip["duration"]) if clip.get("duration") else None,
                )
            elif "text" not in message:
                # A video, a PDF, a sticker, a location... even with a caption. Answering only the
                # caption would pretend the rest had been looked at.
                # 视频、PDF、贴纸、位置……哪怕带着说明文字也一样。只回答说明文字，等于假装其余部分都
                # 看过了。
                await self._say(chat_id, UNSUPPORTED)
                return
        except TelegramApiError as exc:
            log.warning("could not download a Telegram file: %s", exc)
            too_big = exc.status == 413
            await self._say(
                chat_id,
                "That file is too large for me."
                if too_big
                else "I could not download that file from Telegram. Send it again?",
            )
            return
        except (NotSent, httpx.HTTPError) as exc:
            log.warning("could not download a Telegram file: %s", type(exc).__name__)
            await self._say(chat_id, "I could not download that file from Telegram. Send it again?")
            return

        replied = message.get("reply_to_message") or {}
        quoted = (
            (message.get("quote") or {}).get("text")
            or replied.get("text")
            or replied.get("caption")
        )
        # File downloads yield to other requests. A membership or binding change while fetching
        # must prevent this message from reaching even a newly valid but different identity.
        # 下载文件会让出执行权给别的请求。下载期间成员关系或绑定变了，必须让这条消息连一个新近有效、
        # 但不是同一人的身份都到不了。
        current = incoming_route(
            self.app,
            ingress,
            channel=self.name,
            account=account,
            sender=sender_id,
            recipient=chat_id,
            legacy_sender=sender_id,
        )
        if current is None or current.app is not route.app or current.authority != route.authority:
            await self._say(
                chat_id, "Your channel authorization changed. Bind the selected space again."
            )
            return
        result = await route.ingress.owner_message(
            channel=self.name,
            text=text,
            images=images,
            voice=voice,
            external_id=f"tg:{update['update_id']}",
            recipient=chat_id,
            reply_to=str(quoted) if quoted else None,
            forwarded=any(message.get(k) for k in _FORWARD_FIELDS),
            **route.authority,
        )
        await self._after(result, chat_id)

    async def _after(self, result: Accepted, chat_id: str) -> None:
        if result.status == "rejected" and result.reply:
            await self._say(chat_id, result.reply)

    async def _photo(self, sizes: list[dict[str, Any]]) -> Upload:
        fitting = [s for s in sizes if max(s.get("width", 0), s.get("height", 0)) <= PHOTO_MAX_SIDE]
        chosen = fitting[-1] if fitting else sizes[0]
        return Upload(
            await self._download(chosen, self.app.config.media.max_image_bytes), "image/jpeg"
        )

    async def _download(self, item: dict[str, Any], max_bytes: int) -> bytes:
        return await self.api.download(str(item["file_id"]), max_bytes=max_bytes)

    async def _stranger(self, sender: dict[str, Any], chat_id: str) -> None:
        """Someone who is not approved: give them a code (once) and nothing else.

        没被批准的人：给他一个码（只给一次），别的什么都不做。
        """
        name = " ".join(
            str(sender.get(k, "")) for k in ("first_name", "last_name") if sender.get(k)
        ) or str(sender.get("username") or "")
        request = self.app.pairing.request(self.name, str(sender["id"]), name)
        if request is None or request.notified_at is not None:
            # 等待的人太多，或者他们已经有码了
            return  # too many waiting, or they already have their code
        text = (
            "This is a private assistant. To use it, run this on the computer where it lives:\n\n"
            f"    pa channels approve telegram {request.code}\n\n"
            f"The code works for {int(PAIRING_TTL_S // 60)} minutes."
        )
        if self.app.identities is not None:
            text = (
                "Open your Qixu workspace, choose a space, and use Devices → "
                "Generate channel binding code. Send /bind followed by that code here. "
                "New collaborators must first accept a project invitation."
            )
        try:
            await self.api.send_message(chat_id, text)
        except (TelegramApiError, NotSent, httpx.HTTPError):
            log.warning("could not send a pairing code", exc_info=True)
            # 不标记为已告知：他们发下一条消息时会拿到
            return  # not marked as told: they get it with their next message
        self.app.pairing.mark_notified(request.code)
        log.info("Telegram channel onboarding instructions delivered")

    async def _say(self, chat_id: str, text: str) -> None:
        """A direct reply to something that happened right now (an error, a refusal).

        对刚刚发生的事（一个错误，一次拒绝）的直接回复。
        """
        try:
            await self.api.send_message(chat_id, text)
        except (TelegramApiError, NotSent, httpx.HTTPError):
            log.warning("could not send a short reply", exc_info=True)

    async def _callback(self, callback: dict[str, Any], ingress: Ingress) -> None:
        """The owner pressed Approve or Deny under a request.

        主人在某个请求下面按了“批准”或“拒绝”。
        """
        sender_id = str((callback.get("from") or {}).get("id", ""))
        callback_id = str(callback.get("id", ""))
        message = callback.get("message") or {}
        chat = message.get("chat") or {}
        # Old test/provider callbacks can omit chat.type, but any explicit non-private type fails.
        # 旧的测试或服务商回调可能没有 chat.type，但只要明确给出了非私聊的类型，就一律失败。
        if chat.get("type", "private") != "private" or str(chat.get("id", "")) != sender_id:
            with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                await self.api.answer_callback(callback_id)
            return
        account = await self._account() if self.app.identities is not None else ""
        route = incoming_route(
            self.app,
            ingress,
            channel=self.name,
            account=account,
            sender=sender_id,
            recipient=sender_id,
            legacy_sender=sender_id,
        )
        can_approve = route is not None
        if route is not None and route.app.identities is not None:
            try:
                route.app.identities.require_access(
                    route.principal_id, route.app.space_id, manage=True
                )
            except IdentityError:
                can_approve = False
        if not can_approve or route is None:
            with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                await self.api.answer_callback(callback_id)
            return
        parts = str(callback.get("data", "")).split(":")
        if len(parts) == 5 and parts[0] == "ap3":
            if parts[1] != route.app.space_id or parts[2] != str(route.membership_version):
                with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                    await self.api.answer_callback(
                        callback_id,
                        "This approval belongs to another space or an older authorization.",
                    )
                return
            parts = ["ap", *parts[3:]]
        elif (
            self.app.identities is not None
            and not route.legacy
            and not (route.app.space_id == OWNER_SPACE and route.principal_id == OWNER_ID)
        ):
            with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                await self.api.answer_callback(
                    callback_id, "Open the workspace to review this approval."
                )
            return
        if (
            len(parts) != 3
            or parts[0] != "ap"
            or parts[2] not in ("y", "n")
            or not (parts[1] == "all" or parts[1].isdigit())
        ):
            with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                await self.api.answer_callback(callback_id)
            return
        answer = route.ingress.commands.decide(
            parts[2] == "y",
            [parts[1]],
            self.name,
            route.ingress.session_key,
            principal_id=route.principal_id,
        )
        with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
            await self.api.answer_callback(callback_id, answer.splitlines()[0] if answer else "")
        if message.get("message_id") and (message.get("chat") or {}).get("id"):
            with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                await self.api.clear_buttons(message["chat"]["id"], message["message_id"])

    # ---- the typing indicator ---------------------------------------------------------
    # ---- 正在输入的提示 ----
    async def _typing_loop(self, daemon: Daemon) -> None:
        """ "typing..." in the chat while the agent works on something the owner asked there.

        agent 在处理主人在那里提出的事情时，在聊天里显示“正在输入...”。
        """
        if not self.cfg.typing:
            return
        app = self.app
        with app.live.subscribe() as events:
            typing_since: float | None = None
            last_sent = 0.0
            while True:
                event = await events.next(TYPING_EVERY_S)
                now = time.monotonic()
                if event is not None and event.get("type") == "activity":
                    if event.get("working") and event.get("channel") == self.name:
                        typing_since = typing_since or now
                    elif not event.get("working"):
                        typing_since = None
                if typing_since is not None and now - typing_since > TYPING_MAX_S:
                    # 如果漏掉了“已完成”，也绝不能一直显示下去
                    typing_since = None  # never keep it up forever if "finished" was missed
                if typing_since is None:
                    continue
                if now - last_sent >= TYPING_EVERY_S:
                    last_sent = now
                    recent = app.pairing.recent_sender(self.name)
                    bound_owner = False
                    if recent is not None and app.identities is not None:
                        await self._account()
                        bound = app.identities.lookup_channel(
                            self.name, self._transport._account_id, recent.sender
                        )
                        bound_owner = (
                            bound is not None
                            and bound.space_id == app.space_id
                            and bound.principal_id == OWNER_ID
                        )
                    if recent is not None and (
                        bound_owner
                        or legacy_allowed(
                            app,
                            self.name,
                            self._transport._account_id,
                            recent.sender,
                            recent.sender,
                        )
                    ):
                        with contextlib.suppress(TelegramApiError, NotSent, httpx.HTTPError):
                            await self.api.send_chat_action(recent.sender)
