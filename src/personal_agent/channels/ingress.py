"""The one way a chat channel hands the owner's words to the agent.

Telegram, the web page and any channel a plugin adds all come through here, so the rules are
written once: what counts as an owner message, what a voice note or a picture becomes, which
things are commands, and that nothing is queued twice.

A channel decides *who* is the owner (an approved Telegram id, a web session). By the time a
message reaches `Ingress` that has been settled; this class never looks at the content to decide
trust.

聊天渠道把主人的话交给 agent 的唯一入口。

Telegram、网页，以及插件加进来的任何渠道，都从这里进来，所以规则只写一遍：什么算主人的消息，语音和图
片会变成什么，哪些是命令，以及保证同一条消息不会入队两次。

谁是主人，由渠道来决定（已批准的 Telegram id，或者一个网页会话）。消息到达 `Ingress` 时，这一点已经
定了；这个类从不看内容来判断信任。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from personal_agent.channels.commands import ChatCommands, parse_command
from personal_agent.channels.transcribe import TranscriptionError, estimate_seconds
from personal_agent.core.budget import BudgetExceeded
from personal_agent.core.events import Kind, NewEvent, Trust
from personal_agent.core.media import MediaError
from personal_agent.core.receipts import ReceiptStore
from personal_agent.core.sessions import DEFAULT_SESSION
from personal_agent.core.transcript import Turn
from personal_agent.harness.pricing import transcription_cost_usd
from personal_agent.security.sanitize import strip_invisible

if TYPE_CHECKING:
    from personal_agent.app import App

log = logging.getLogger(__name__)

MAX_TEXT_CHARS = 20_000
MAX_IMAGES = 4
MAX_QUOTE_CHARS = 1_000

_C0 = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass(frozen=True)
class WebMessageProof:
    """Internal evidence, never a browser-provided field or part of the transcript.

    Verify both login and conversation generation. Only personal chats have a preference
    reader and the version must still match at enqueue.
    复验登录与会话代次。仅个人空间有偏好读取器，入队时再次比对版本。
    """

    session_id: int
    generation: int
    verify: Callable[[], None]
    current_version: Callable[[], int | None] | None = None
    recall_version: int | None = None


@dataclass(frozen=True)
class Upload:
    """A file that came with a message.  随消息一起来的一个文件。"""

    data: bytes
    mime: str = ""
    name: str = ""
    duration_s: float | None = None
    """Length of an audio clip, if the sender's app said (Telegram does)."""


@dataclass(frozen=True)
class Accepted:
    status: str
    """`queued` (the agent will answer), `duplicate` (already had it), `command` (handled here;
    its answer is queued like any other message) or `rejected` (see `reply`)."""
    reply: str | None = None
    """For `rejected`: what to tell the sender."""
    turn: Turn | None = None
    event_id: int | None = None

    @property
    def ok(self) -> bool:
        return self.status != "rejected"


def clean_text(text: str) -> str:
    """The owner's own words, minus characters that rewrite what is displayed. Tabs, newlines and
    ordinary punctuation stay; the owner is trusted, but a pasted terminal escape is not text.

    主人自己的话，去掉那些会改写显示内容的字符。制表符、换行和普通标点保留；主人是被信任的，但粘贴进
    来的终端转义序列不算文字。
    """
    return _C0.sub("", strip_invisible(text)).strip()


class Ingress:
    def __init__(
        self,
        app: App,
        *,
        wake: Callable[[], None] = lambda: None,
        session_key: str = DEFAULT_SESSION,
    ) -> None:
        self.app = app
        self.wake = wake
        self.session_key = session_key
        self.commands = ChatCommands(app, wake=wake)
        self.receipts = ReceiptStore(app.db, app.clock)

    async def owner_message(
        self,
        *,
        channel: str,
        text: str = "",
        images: Sequence[Upload] = (),
        voice: Upload | None = None,
        external_id: str | None = None,
        recipient: str | None = None,
        reply_to: str | None = None,
        forwarded: bool = False,
        principal_id: str | None = None,
        membership_version: int | None = None,
        principal_version: int | None = None,
        client_request_id: str | None = None,
        web_proof: WebMessageProof | None = None,
    ) -> Accepted:
        """A message from the owner on `channel`. `recipient` is how that channel addresses the
        owner (a Telegram chat id); the answer is sent back to it.

        `forwarded`: the owner passed on something somebody else wrote. It reaches the agent as
        quoted outside text, never as the owner's own words, and is never run as a command.

        主人在 `channel` 上发来的一条消息。`recipient` 是那个渠道称呼主人的方式（比如 Telegram 的
        chat id），回答会发回给它。

        `forwarded`：主人转发了别人写的东西。它会作为被引用的外部文本交给 agent，绝不当成主人自己的
        话，也绝不会被当作命令执行。
        """
        app = self.app
        actor = principal_id or app.space_owner_id
        app.require_actor(actor, version=membership_version, principal_version=principal_version)
        authority: dict[str, Any] = {"principal_id": actor, **app.actor_snapshot(actor)}
        if client_request_id:
            authority["client_request_id"] = client_request_id

        def authorize_input() -> None:
            app.require_actor(
                actor,
                version=authority.get("membership_version"),
                principal_version=authority.get("principal_version"),
            )
            if web_proof is not None:
                web_proof.verify()

        body = clean_text(text)
        if len(body) > MAX_TEXT_CHARS:
            return Accepted(
                "rejected",
                reply=f"That message is {len(body):,} characters; the limit is {MAX_TEXT_CHARS:,}.",
            )

        parsed = (
            parse_command(body) if body and not images and voice is None and not forwarded else None
        )
        if parsed is not None and self.commands.known(parsed[0]):
            if parsed[0] in ("approve", "deny"):
                from personal_agent.collaboration.models import AccessDenied

                try:
                    app.require_approval_actor(actor)
                except AccessDenied:
                    return Accepted(
                        "rejected", reply="Only this space's owners can approve actions."
                    )
            return self._command(parsed, body, channel, recipient, external_id, authority)

        spoken = False
        receipt_key: tuple[str, str] | None = None
        if voice is not None:
            cached: str | None = None
            if external_id is not None:
                receipt_key = (channel, external_id)
                # An unfinished transcription belongs to the device and conversation which
                # requested it. A reset must never move cached words into a new conversation.
                # 未入队的转写只能由原设备在原会话续接，重开对话后不沿用缓存文字。
                context = {}
                if web_proof is not None:
                    context["web"] = [
                        web_proof.session_id,
                        web_proof.generation,
                        authority.get("membership_version"),
                        authority.get("principal_version"),
                    ]
                fingerprint = hashlib.sha256(
                    json.dumps(
                        {
                            **context,
                            "voice": hashlib.sha256(voice.data).hexdigest(),
                            "mime": voice.mime,
                            "duration": voice.duration_s,
                            "name": voice.name,
                            "text": body,
                            "forwarded": forwarded,
                            "recipient": recipient,
                            "session": self.session_key,
                            "reply_to": reply_to,
                            "images": [hashlib.sha256(item.data).hexdigest() for item in images],
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                    ).encode()
                ).hexdigest()
                receipt = self.receipts.claim(
                    channel, external_id, fingerprint, app.config.media.transcribe_timeout_s
                )
                if receipt.state == "done":
                    return Accepted("duplicate", event_id=receipt.result.get("event_id"))
                if receipt.state == "conflict":
                    return Accepted(
                        "rejected",
                        reply="This message ID was already used for different content. Send it as a new message.",
                    )
                if receipt.state == "rejected":
                    return Accepted(
                        "rejected",
                        reply=receipt.result.get("reply", "Send a new voice message to try again."),
                    )
                if receipt.state == "uncertain":
                    return Accepted(
                        "rejected",
                        reply="The previous transcription was interrupted. It will not be charged again automatically. Send a new voice message to try again.",
                    )
                if receipt.state == "processing" and not receipt.fresh:
                    return Accepted(
                        "rejected",
                        reply="This voice message is still being transcribed. Wait for the original request to finish.",
                    )
                if receipt.state == "ready":
                    cached = str(receipt.result["words"])
            heard = (
                cached
                if cached is not None
                else await self._transcribe(
                    voice,
                    receipt_key=receipt_key,
                    authorize=authorize_input,
                )
            )
            authorize_input()
            if isinstance(heard, Accepted):
                return heard
            body = f"{body}\n\n{heard}".strip() if body else heard
            spoken = True

        try:
            attachments = self._store_images(images)
        except MediaError as exc:
            return Accepted("rejected", reply=str(exc))
        if not body and not attachments:
            return Accepted("rejected", reply="That message is empty.")

        payload: dict[str, Any] = {
            "text": "" if forwarded else body,
            "recipient": recipient,
            **authority,
        }
        if forwarded and body:
            payload["forwarded"] = body
        if attachments:
            payload["attachments"] = attachments
        if spoken:
            payload["voice"] = True
        if reply_to:
            payload["reply_to"] = clean_text(reply_to)[:MAX_QUOTE_CHARS]
        with app.db.tx():
            authorize_input()
            if (
                web_proof is not None
                and web_proof.current_version is not None
                and channel == "web"
                and principal_id == app.space_owner_id
                and client_request_id
                and body
                and not forwarded
                and not reply_to
                and not attachments
                and not spoken
                and not recipient
            ):
                version = web_proof.recall_version
                if version is not None and web_proof.current_version() != version:
                    version = None
                payload.update(
                    web_session_id=web_proof.session_id,
                    skip_memory=version is None,
                    session_generation=web_proof.generation,
                )
                if version is not None:
                    payload["recall_version"] = version
            added = app.inbox.add(
                NewEvent(
                    source=channel,
                    kind=Kind.MESSAGE,
                    session_key=self.session_key,
                    payload=payload,
                    external_id=external_id,
                    trust=Trust.OWNER,
                )
            )
            if receipt_key is not None:
                self.receipts.save(*receipt_key, "done", {"event_id": added.id})
            if added.duplicate:
                return Accepted("duplicate", event_id=added.id)
            # A question a running tool is waiting on (an MCP server asking for a value) is
            # answered by command; a message written instead means the owner moved on. Closing it
            # lets that tool carry on, and keeps this message from waiting behind it.
            # 运行中的工具正在等的问题（一个 MCP 服务器要一个值），用命令来回答；写了一条别的消息，说
            # 明主人转向别处了。关掉它，工具就接着往下走，这条消息也不用排在它后面等。
            app.approvals.supersede_inline(self.session_key)
            marks = {k: True for k, on in (("voice", spoken), ("forwarded", forwarded)) if on}
            turn = app.transcript.add_in(
                channel, body, attachments=attachments, meta={**marks, **authority}
            )
        self.wake()
        return Accepted("queued", turn=turn, event_id=added.id)

    # ---- commands ---------------------------------------------------------------------
    # ---- 命令 ----
    def _command(
        self,
        parsed: tuple[str, list[str]],
        body: str,
        channel: str,
        recipient: str | None,
        external_id: str | None,
        authority: dict[str, Any],
    ) -> Accepted:
        app = self.app
        key = f"command:{channel}:{external_id}" if external_id else None
        with app.db.tx():
            if key is not None and app.db.kv_get(key) is not None:
                # 重复送达的更新：不要执行两次
                return Accepted("duplicate")  # a re-delivered update: do not run it twice
            turn = app.transcript.add_in(channel, body, meta=authority)
            name, args = parsed
            try:
                with app.db.tx():
                    answer = self.commands.run(
                        name,
                        args,
                        channel=channel,
                        session_key=self.session_key,
                        principal_id=authority["principal_id"],
                    )
            except Exception:
                log.exception("command /%s failed", name)
                answer = f"/{name} 没有成功，详情在日志里。"
            if key is not None:
                app.db.kv_set(key, "1", now=app.clock.now())
            app.outbox.enqueue(
                session_key=self.session_key,
                channel=channel,
                recipient=recipient,
                text=answer,
                kind="notice",
                dedupe_key=key or f"command:{channel}:{uuid.uuid4().hex}",
                extra={"interactive": True, **authority},
            )
        app.db.after_commit(self.wake)
        return Accepted("command", turn=turn)

    # ---- voice and pictures -----------------------------------------------------------
    # ---- 语音和图片 ----
    async def _transcribe(
        self,
        voice: Upload,
        *,
        receipt_key: tuple[str, str] | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> str | Accepted:
        """Paid preprocessing shares the instance's capacity with model runs in every space.

        付费的预处理，和各个空间里的模型运行共用这台实例的容量。
        """
        manager = self.app.collaboration
        if manager is None:
            if authorize is not None:
                authorize()
            return await self._transcribe_with_budget(voice, receipt_key=receipt_key)
        async with manager.run_slots:
            # Waiting for capacity is an authorization boundary too: a revoked member must
            # not start a new paid request when a slot eventually becomes available.
            # 等待容量也是一道授权边界：被撤销的成员，不能在有空位时才开始一次新的付费请求。
            if authorize is not None:
                authorize()
            return await self._transcribe_with_budget(voice, receipt_key=receipt_key)

    async def _transcribe_with_budget(
        self, voice: Upload, *, receipt_key: tuple[str, str] | None = None
    ) -> str | Accepted:
        """The words of a voice message, or the reason it was not turned into any.

        一条语音消息的文字，或者没能转成文字的原因。
        """
        app, cfg = self.app, self.app.config.media

        def reject(reply: str) -> Accepted:
            if receipt_key is not None:
                self.receipts.save(*receipt_key, "rejected", {"reply": reply})
            return Accepted("rejected", reply=reply)

        if not cfg.voice:
            return reject("Voice messages are switched off ([media] voice).")
        if len(voice.data) > cfg.max_voice_bytes:
            return reject(f"That recording is too large ({len(voice.data) // 1_000_000} MB).")
        seconds = estimate_seconds(len(voice.data), voice.duration_s)
        if seconds > cfg.max_voice_seconds:
            return reject(
                f"That recording is too long ({int(seconds)} s; the limit is {cfg.max_voice_seconds} s)."
            )
        try:
            app.budget.check_day()
        except BudgetExceeded:
            return reject("Today's spending limit is reached, so I cannot listen right now.")
        try:
            async with asyncio.timeout(cfg.transcribe_timeout_s):
                words = await app.transcriber.transcribe(
                    voice.data, mime=voice.mime, name=voice.name
                )
        except TranscriptionError as exc:
            return reject(str(exc))
        except TimeoutError:
            if receipt_key is not None:
                self.receipts.save(*receipt_key, "uncertain", {})
            return Accepted(
                "rejected", reply="Transcription timed out. Send a new voice message to try again."
            )
        except (asyncio.CancelledError, Exception):
            if receipt_key is not None:
                self.receipts.save(*receipt_key, "uncertain", {})
            raise
        # Whatever happened inside, the audio was sent and billed: count it.
        # 不管里面发生了什么，音频已经发出去并且计了费：要记上这一笔。
        with app.db.tx():
            app.budget.record_spend(
                "transcription",
                transcription_cost_usd(cfg.transcribe_model, seconds),
                f"{cfg.transcribe_model}, {seconds:.0f}s",
            )
            if not words:
                return reject("I could not make out any words in that recording.")
            if receipt_key is not None:
                self.receipts.save(*receipt_key, "ready", {"words": words})
        return words

    def _store_images(self, images: Sequence[Upload]) -> list[dict[str, Any]]:
        if not images:
            return []
        cfg = self.app.config.media
        if not cfg.images:
            raise MediaError("Pictures are switched off ([media] images).")
        if len(images) > MAX_IMAGES:
            raise MediaError(f"At most {MAX_IMAGES} pictures per message.")
        stored: list[dict[str, Any]] = []
        for image in images:
            if len(image.data) > cfg.max_image_bytes:
                raise MediaError(
                    f"A picture is too large ({len(image.data) // 1_000_000} MB; "
                    f"the limit is {cfg.max_image_bytes // 1_000_000} MB)."
                )
            ref = self.app.media.put(image.data)
            stored.append(ref.to_json())
        return stored
