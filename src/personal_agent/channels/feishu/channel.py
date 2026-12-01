"""One authenticated, private Feishu bot for the owner space."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from personal_agent.channels.base import BUILTIN_CAPABILITIES, ChannelError
from personal_agent.channels.feishu import cards
from personal_agent.channels.feishu.api import (
    MAX_CARD_MESSAGE,
    MAX_FILE_BYTES,
    FeishuApi,
    FeishuRejected,
    FeishuUncertain,
    encode,
)
from personal_agent.channels.feishu.config import APP_ID_ENV, APP_SECRET_ENV, OWNER_ENV
from personal_agent.channels.feishu.transport import listen
from personal_agent.channels.ingress import Ingress, Upload
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, AccessDenied
from personal_agent.core.artifacts import ArtifactError
from personal_agent.core.outbox import OutMessage
from personal_agent.security.redact import known_secret_values, redact

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.daemon import Daemon

log = logging.getLogger(__name__)
_OPEN_ID = re.compile(r"ou_[A-Za-z0-9_-]{1,124}")
_MESSAGE_ID = re.compile(r"om_[A-Za-z0-9_-]{1,124}")
_PREVIEW_GRACE = 12.0
_FINAL_CHARS = 3_500


def _obj(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _hash(*parts: str) -> str:
    return hashlib.sha256(encode(parts).encode()).hexdigest()


@dataclass
class Preview:
    card_id: str
    message_id: str | None = None
    sequence: int = 0
    closed: bool = False
    touched: float = 0.0


class FeishuChannel:
    name = "feishu"
    capabilities = BUILTIN_CAPABILITIES[name]

    def __init__(self, app: App, *, api: FeishuApi | None = None) -> None:
        self.app = app
        self.cfg = app.config.feishu
        self.app_id = os.environ.get(APP_ID_ENV, "").strip()
        self._secret = os.environ.get(APP_SECRET_ENV, "").strip()
        owner = os.environ.get(OWNER_ENV, "").strip()
        self.owner = owner if _OPEN_ID.fullmatch(owner) else ""
        self.recipient = "fs:" + _hash(self.cfg.region, self.app_id, self.owner)
        self.session = "feishu:" + self.recipient.removeprefix("fs:")
        self._api = api
        self._lock = asyncio.Lock()
        self._failed_preview: dict[str, float] = {}
        self._prefix = f"feishu:card:{self.recipient}:"
        self._media_prefix = f"feishu:media:{self.recipient}:"
        self._media_ready = asyncio.Event()
        self.state = "stopped"

    @property
    def configured(self) -> bool:
        return bool(
            self.app_id and self._secret and self.owner and self.app.space_id == OWNER_SPACE
        )

    @property
    def api(self) -> FeishuApi:
        if not self.configured:
            raise ChannelError("Feishu private bot configuration is incomplete", permanent=True)
        if self._api is None:
            self._api = FeishuApi(self.cfg.domain, self.app_id, self._secret)
        return self._api

    def _authorize(
        self, recipient: str | None = None, authority: dict[str, Any] | None = None
    ) -> None:
        if not self.configured or (recipient is not None and recipient != self.recipient):
            raise ChannelError(
                "Feishu recipient is outside the configured owner binding", permanent=True
            )
        authority = authority or {}
        if authority.get("principal_id", OWNER_ID) != OWNER_ID:
            raise ChannelError("Feishu delivery is available only to the owner", permanent=True)
        try:
            self.app.require_actor(
                OWNER_ID,
                version=authority.get("membership_version"),
                principal_version=authority.get("principal_version"),
            )
        except AccessDenied:
            raise ChannelError("Feishu owner authorization changed", permanent=True) from None

    def _connected(self) -> None:
        self.state = "connected"
        log.info("Feishu private bot connected")

    async def close(self) -> None:
        if self._api is not None:
            api, self._api = self._api, None
            await api.close()

    async def run(self, daemon: Daemon) -> None:
        if not self.configured:
            self.state = "unconfigured"
            log.warning("Feishu is enabled but its owner binding or credentials are missing")
            return
        ingress = Ingress(self.app, session_key=self.session, wake=daemon.wake)

        async def handle(data: dict[str, Any]) -> dict[str, Any] | None:
            return await self.handle(data, ingress)

        tasks = [
            asyncio.create_task(self._previews()),
            asyncio.create_task(self._media_loop(ingress)),
        ]
        delay = 1.0
        try:
            while not daemon.stopping:
                self.state = "connecting"
                connected = time.monotonic()
                try:
                    await listen(
                        await self.api.endpoint(), self.cfg.region, handle, self._connected
                    )
                except Exception as exc:
                    # Endpoint tickets and event bodies must never reach logs.
                    reason = (
                        str(exc.code) if isinstance(exc, FeishuRejected) else type(exc).__name__
                    )
                    log.warning("Feishu connection interrupted (%s)", reason)
                if not daemon.stopping:
                    self.state = "reconnecting"
                    if time.monotonic() - connected > 30:
                        delay = 1.0
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 60)
        finally:
            self.state = "stopped"
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await self.close()

    async def handle(self, envelope: dict[str, Any], ingress: Ingress) -> dict[str, Any] | None:
        header = _obj(envelope.get("header"))
        if envelope.get("schema") != "2.0" or header.get("app_id") != self.app_id:
            return None
        event = _obj(envelope.get("event"))
        match header.get("event_type"):
            case "im.message.receive_v1":
                await self._inbound(event, ingress)
            case "card.action.trigger":
                return self._action(event, ingress)
        return None

    async def _inbound(self, event: dict[str, Any], ingress: Ingress) -> None:
        sender = _obj(event.get("sender"))
        message = _obj(event.get("message"))
        if (
            message.get("chat_type") != "p2p"
            or sender.get("sender_type") != "user"
            or _obj(sender.get("sender_id")).get("open_id") != self.owner
        ):
            return
        self._authorize()
        mid = message.get("message_id")
        if not isinstance(mid, str) or not _MESSAGE_ID.fullmatch(mid):
            return
        kind, raw = message.get("message_type"), message.get("content")
        if not isinstance(raw, str):
            return
        try:
            content = _obj(json.loads(raw))
        except ValueError:
            return
        if kind in ("image", "audio"):
            key = content.get("image_key" if kind == "image" else "file_key")
            if isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,256}", key):
                pending = self._media_prefix + mid
                data = {"kind": kind, "key": key, "duration": content.get("duration")}
                self.app.db.execute(
                    "INSERT OR IGNORE INTO kv(key,value,updated_at) VALUES (?,?,?)",
                    (pending, encode(data), self.app.clock.now()),
                )
                self._media_ready.set()
            return
        if kind == "text" and isinstance(content.get("text"), str):
            text = content["text"]
        elif kind == "post":
            text = _post_text(content)
        elif kind == "merge_forward":
            self._notice("请复制要分析的文字，或单独发送图片。", mid, ingress)
            return
        else:
            return
        if text:
            await self._accept(ingress, mid, text=text)

    async def _accept(
        self,
        ingress: Ingress,
        mid: str,
        *,
        text: str = "",
        images: tuple[Upload, ...] = (),
        voice: Upload | None = None,
    ) -> None:
        result = await ingress.owner_message(
            channel=self.name,
            text=text,
            images=images,
            voice=voice,
            recipient=self.recipient,
            external_id=_hash(self.recipient, mid),
            principal_id=OWNER_ID,
        )
        if result.reply:
            self._notice(result.reply, mid, ingress)

    async def _media_loop(self, ingress: Ingress) -> None:
        # The WebSocket must acknowledge within three seconds. Media is queued before the ACK,
        # and a cancelled download or transcription leaves its receipt available on restart.
        while True:
            self._media_ready.clear()
            row = self.app.db.one(
                "SELECT key,value FROM kv WHERE key LIKE ? ORDER BY updated_at LIMIT 1",
                (self._media_prefix + "%",),
            )
            if row is None:
                await self._media_ready.wait()
                continue
            mid = row["key"].removeprefix(self._media_prefix)
            try:
                await self._accept_media(ingress, mid, json.loads(row["value"]))
            except Exception as exc:
                log.warning("Feishu media processing failed (%s)", type(exc).__name__)
                if self.configured:
                    self._notice("没能处理这个附件，请重新发送。", mid, ingress)
            self.app.db.execute("DELETE FROM kv WHERE key = ?", (row["key"],))

    async def _accept_media(self, ingress: Ingress, mid: str, item: dict[str, Any]) -> None:
        self._authorize()
        image = item["kind"] == "image"
        media = self.app.config.media
        limit = media.max_image_bytes if image else media.max_voice_bytes
        data, mime = await self.api.resource(
            mid, item["key"], kind="image" if image else "file", limit=limit
        )
        self._authorize()
        if image:
            await self._accept(ingress, mid, images=(Upload(data, mime),))
        else:
            duration = item.get("duration")
            seconds = duration / 1000 if type(duration) is int and duration > 0 else None
            voice = Upload(
                data,
                "audio/ogg" if mime in {"", "application/octet-stream"} else mime,
                name="voice.ogg",
                duration_s=seconds,
            )
            await self._accept(ingress, mid, voice=voice)

    def _notice(self, text: str, mid: str, ingress: Ingress) -> None:
        self.app.outbox.enqueue(
            session_key=self.session,
            channel=self.name,
            recipient=self.recipient,
            text=text,
            kind="notice",
            dedupe_key=f"feishu:notice:{_hash(self.recipient, mid)}",
            extra={"interactive": True, "principal_id": OWNER_ID},
        )
        ingress.wake()

    def _action(self, event: dict[str, Any], ingress: Ingress) -> dict[str, Any] | None:
        if _obj(event.get("operator")).get("open_id") != self.owner:
            return None
        self._authorize()
        value = _obj(_obj(event.get("action")).get("value"))
        decision, approval_id = value.get("decision"), value.get("approval_id")
        if decision not in ("approve", "deny") or type(approval_id) is not int or approval_id < 1:
            return None
        approval = self.app.approvals.get(approval_id)
        if approval is None or approval.session_key != self.session:
            return {"toast": {"type": "warning", "content": "这项审批不属于当前对话。"}}
        if approval.inline and decision == "approve":
            return {"toast": {"type": "info", "content": "请在私聊中回复答案。"}}
        result = ingress.commands.decide(
            decision == "approve",
            [str(approval_id)],
            self.name,
            self.session,
            principal_id=OWNER_ID,
        )
        return {"toast": {"type": "info", "content": result[:160]}}

    def _buttons(self, message: OutMessage) -> list[dict[str, Any]]:
        ids = message.payload.get("approval_ids")
        if (
            message.kind != "approval_request"
            or message.session_key != self.session
            or not isinstance(ids, list)
        ):
            return []
        for value in ids:
            if type(value) is int and value > 0:
                approval = self.app.approvals.get(value)
                if (
                    approval
                    and approval.session_key == self.session
                    and approval.status == "pending"
                ):
                    return cards.approval_buttons(value, not approval.inline)
        return []

    async def send(self, message: OutMessage) -> None:
        self._authorize(message.recipient, message.payload)
        if message.kind == "artifact":
            await self._send_file(message)
            return
        secrets = known_secret_values()
        text = redact(message.text, secrets)
        buttons = self._buttons(message)
        spec = cards.response_card(text, buttons, secrets=secrets)
        visible = cards.visible_text(text)
        if len(encode(encode(spec)).encode()) > MAX_CARD_MESSAGE or len(visible) > _FINAL_CHARS:
            spec = cards.response_card(visible[:_FINAL_CHARS], buttons, secrets=secrets)
        if message.run_id and (
            message.payload.get("final_response") or message.kind in {"notice", "approval_request"}
        ):
            async with self._lock:
                receipt = self.app.db.one(
                    "SELECT recipient,remaining,next_offset FROM feishu_preview_deliveries WHERE outbox_id=?",
                    (message.id,),
                )
                if receipt is not None:
                    if receipt["recipient"] != self.recipient:
                        raise ChannelError(
                            "Feishu owner binding changed during delivery", permanent=True
                        )
                    await self._send_rest(
                        message, receipt["remaining"], preview_offset=receipt["next_offset"]
                    )
                    return
                state = self._read_preview(message.run_id)
                if state and state.message_id:
                    try:
                        tail = visible[_FINAL_CHARS:]
                        await self._settle_preview(
                            message.run_id, state, spec, message=message, tail=tail
                        )
                    except FeishuRejected as exc:
                        if not exc.permanent:
                            raise
                        # A permanent rejection can fall back to a new static card.
                    else:
                        await self._send_rest(message, tail, preview_offset=0)
                        return
        try:
            await self.api.send(
                self.owner, "interactive", spec, uuid=self._send_id(message, "card")
            )
        except FeishuRejected as exc:
            if not exc.permanent:
                raise
            # A rejected Card JSON payload can still be delivered as bounded plain text.
            fallback = visible or "未能渲染这条卡片。"
            if buttons:
                approval_id = buttons[0]["behaviors"][0]["value"]["approval_id"]
                fallback += f"\n\n可回复 /approve {approval_id} 或 /deny {approval_id}。"
            await self._send_rest(message, fallback, suffix="fallback")
            return
        await self._send_rest(message, visible[_FINAL_CHARS:])

    def _send_id(self, message: OutMessage, suffix: str) -> str:
        return _hash(self.recipient, str(message.id), str(message.created_at), suffix)[:48]

    async def _send_rest(
        self,
        message: OutMessage,
        text: str,
        *,
        suffix: str = "text",
        preview_offset: int | None = None,
    ) -> None:
        if not text:
            return
        text = redact(text, known_secret_values())
        for index in range(0, len(text), _FINAL_CHARS):
            self._authorize(message.recipient, message.payload)
            try:
                await self.api.send(
                    self.owner,
                    "text",
                    {"text": text[index : index + _FINAL_CHARS]},
                    uuid=self._send_id(message, f"{suffix}:{(preview_offset or 0) + index}"),
                )
            except ChannelError:
                if preview_offset is not None:
                    raise  # The original card and every confirmed chunk have a durable receipt.
                if index or suffix == "text":
                    raise FeishuUncertain("Part of the Feishu reply was already accepted") from None
                raise
            if preview_offset is not None:
                end = min(index + _FINAL_CHARS, len(text))
                self.app.db.execute(
                    "UPDATE feishu_preview_deliveries SET remaining=?, next_offset=? WHERE outbox_id=?",
                    (text[end:], preview_offset + end, message.id),
                )

    async def _send_file(self, message: OutMessage) -> None:
        refs = message.payload.get("artifacts")
        ref = _obj(refs[0]).get("id") if isinstance(refs, list) and len(refs) == 1 else None
        if not isinstance(ref, str):
            raise ChannelError("Feishu file delivery needs one artifact", permanent=True)
        try:
            artifact, data = await asyncio.to_thread(self.app.artifacts.read, ref)
        except ArtifactError:
            raise ChannelError("Feishu artifact is unavailable", permanent=True) from None
        if artifact.session_key != message.session_key or artifact.outbox_id != message.id:
            raise ChannelError("The artifact does not belong to this notification", permanent=True)
        if len(data) > MAX_FILE_BYTES:
            raise ChannelError("Feishu files are limited to 30 MiB", permanent=True)
        self._authorize(message.recipient, message.payload)
        key = await self.api.upload_file(data, artifact.name, artifact.mime)
        self._authorize(message.recipient, message.payload)
        await self.api.send(
            self.owner, "file", {"file_key": key}, uuid=self._send_id(message, "file")
        )
        await self._send_rest(message, message.text)

    def _read_preview(self, run_id: str) -> Preview | None:
        saved = self.app.db.kv_get(self._prefix + run_id)
        return Preview(**json.loads(saved)) if saved else None

    def _save_preview(self, run_id: str, state: Preview) -> None:
        self.app.db.kv_set(self._prefix + run_id, encode(asdict(state)), now=self.app.clock.now())

    async def _settle_preview(
        self,
        run_id: str,
        state: Preview,
        spec: dict[str, Any],
        *,
        message: OutMessage | None = None,
        tail: str = "",
    ) -> None:
        assert state.message_id is not None
        if not state.closed:
            state.sequence += 1
            self._save_preview(run_id, state)
            try:
                await self.api.end_stream(state.card_id, sequence=state.sequence)
            except FeishuRejected as exc:
                if exc.code != 230020:  # Feishu reports a closed or recalled streaming card.
                    raise
            state.closed = True
            self._save_preview(run_id, state)
        await self.api.replace_card(state.message_id, spec)
        with self.app.db.tx():
            if message is not None:
                self.app.db.execute(
                    "INSERT INTO feishu_preview_deliveries(outbox_id,recipient,message_id,remaining) VALUES (?,?,?,?)",
                    (message.id, self.recipient, state.message_id, tail),
                )
            self.app.db.execute("DELETE FROM kv WHERE key = ?", (self._prefix + run_id,))
        self._failed_preview[run_id] = self.app.clock.now()

    async def _show_preview(self, run_id: str, text: str, state: Preview | None) -> None:
        self._authorize()
        if state is None:
            spec = cards.card(
                [cards.markdown("正在生成…", element_id=cards.BODY_ID)], streaming=True
            )
            state = Preview(await self.api.create_card(spec), touched=self.app.clock.now())
            self._save_preview(run_id, state)
        if state.closed:
            return
        if state.message_id is None:
            state.message_id = await self.api.send(
                self.owner,
                "interactive",
                {"type": "card", "data": {"card_id": state.card_id}},
                uuid=_hash(self.recipient, run_id, "stream", state.card_id)[:48],
            )
            self._save_preview(run_id, state)
        state.sequence += 1
        state.touched = self.app.clock.now()
        self._save_preview(run_id, state)
        await self.api.stream_text(state.card_id, cards.BODY_ID, text, sequence=state.sequence)

    async def _previews(self) -> None:
        previous: dict[str, str] = {}
        pattern = self._prefix + "%"
        sweep_at = 0.0
        with self.app.live.subscribe() as subscription:
            while True:
                await subscription.next(1.0)
                await asyncio.sleep(0.35)  # Coalesce deltas to one full-text update.
                subscription.drain()
                async with self._lock:
                    snapshots = self.app.live.response_drafts(channel=self.name)
                    current = {
                        draft["run_id"]: cards.preview_text(draft["text"]) for draft in snapshots
                    }
                    now = self.app.clock.now()
                    self._failed_preview = {
                        run_id: at for run_id, at in self._failed_preview.items() if now - at < 300
                    }
                    for run_id, text in current.items():
                        if (
                            text
                            and previous.get(run_id) != text
                            and run_id not in self._failed_preview
                        ):
                            try:
                                await self._show_preview(run_id, text, self._read_preview(run_id))
                            except Exception:
                                self._failed_preview[run_id] = now
                                log.warning(
                                    "Feishu preview unavailable, normal outbox remains active"
                                )
                    previous = current
                    if now < sweep_at:
                        continue
                    sweep_at = now + 15.0
                    for row in self.app.db.query("SELECT key FROM kv WHERE key LIKE ?", (pattern,)):
                        run_id = row["key"].removeprefix(self._prefix)
                        state = self._read_preview(run_id)
                        if (
                            state is None
                            or run_id in current
                            or now - state.touched < _PREVIEW_GRACE
                        ):
                            continue
                        if state.message_id and self.app.db.one(
                            "SELECT 1 FROM outbox WHERE run_id=? AND channel=? "
                            "AND status IN ('pending','sending') AND "
                            "(kind IN ('notice','approval_request') OR json_extract(payload,'$.final_response')=1) "
                            "LIMIT 1",
                            (run_id, self.name),
                        ):
                            continue  # A delayed or retried reply still owns this preview.
                        if state.message_id is None or now - state.touched > 600:
                            self.app.db.execute("DELETE FROM kv WHERE key = ?", (row["key"],))
                            continue
                        record = self.app.runs.get(run_id)
                        if record and record.status == "completed" and now - state.touched < 120:
                            continue  # The durable final reply may still be queued.
                        try:
                            self._authorize()
                            await self._settle_preview(
                                run_id, state, cards.response_card("这次生成已结束。")
                            )
                        except Exception:
                            log.warning("Feishu preview could not be closed")


def _post_text(content: dict[str, Any]) -> str:
    body = (
        content
        if isinstance(content.get("content"), list)
        else next(
            (
                _obj(content.get(locale))
                for locale in ("zh_cn", "en_us", "ja_jp")
                if locale in content
            ),
            {},
        )
    )
    title, rows = body.get("title"), body.get("content")
    if not isinstance(rows, list):
        return title if isinstance(title, str) else ""
    paragraphs = [title] if isinstance(title, str) and title else []
    for row in rows:
        if isinstance(row, list):
            text = "".join(
                item["text"]
                for item in row
                if isinstance(item, dict)
                and item.get("tag") in ("text", "a", "code_block")
                and isinstance(item.get("text"), str)
            )
            if text:
                paragraphs.append(text)
    return "\n".join(paragraphs)
