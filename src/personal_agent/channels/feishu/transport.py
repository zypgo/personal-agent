"""The Feishu PBBP streaming envelope over the existing async WebSocket client."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

from google.protobuf.descriptor_pb2 import (
    DescriptorProto,
    FieldDescriptorProto,
    FileDescriptorProto,
)
from google.protobuf.descriptor_pool import DescriptorPool
from google.protobuf.message import DecodeError
from google.protobuf.message_factory import GetMessageClass
from websockets.asyncio.client import ClientConnection, connect

from personal_agent.channels.feishu.api import encode

log = logging.getLogger(__name__)
_transport_log = logging.Logger("personal_agent.feishu.transport", logging.CRITICAL + 1)
MAX_PAYLOAD = 1_048_576


def _frame_type() -> Any:
    # Wire field numbers from the protocol schema in the official channel SDK. Build our own
    # descriptor so the SDK and its pinned WebSocket dependency need not be imported at runtime.
    schema = FileDescriptorProto(
        name="feishu_stream.proto", package="feishu_stream", syntax="proto2"
    )
    header = schema.message_type.add(name="Header")
    frame = schema.message_type.add(name="Frame")
    field_type = FieldDescriptorProto

    def fields(
        message: DescriptorProto,
        entries: list[tuple[str, int, FieldDescriptorProto.Type.ValueType]],
    ) -> None:
        for name, number, kind in entries:
            slot = message.field.add(name=name, number=number)
            slot.type = kind
            slot.label = field_type.LABEL_OPTIONAL

    fields(header, [("key", 1, field_type.TYPE_STRING), ("value", 2, field_type.TYPE_STRING)])
    fields(
        frame,
        [
            ("sequence", 1, field_type.TYPE_UINT64),
            ("log_id", 2, field_type.TYPE_UINT64),
            ("service", 3, field_type.TYPE_INT32),
            ("method", 4, field_type.TYPE_INT32),
            ("payload_encoding", 6, field_type.TYPE_STRING),
            ("payload_type", 7, field_type.TYPE_STRING),
            ("payload", 8, field_type.TYPE_BYTES),
            ("log_id_new", 9, field_type.TYPE_STRING),
        ],
    )
    frame.field.add(
        name="headers",
        number=5,
        type=field_type.TYPE_MESSAGE,
        label=field_type.LABEL_REPEATED,
        type_name=".feishu_stream.Header",
    )
    pool = DescriptorPool()
    pool.AddSerializedFile(schema.SerializeToString())
    return GetMessageClass(pool.FindMessageTypeByName("feishu_stream.Frame"))


Frame = _frame_type()
Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]


class _NoRedirect(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


@dataclass
class _Fragments:
    total: int
    deadline: float
    items: dict[int, bytes] = field(default_factory=dict)
    size: int = 0


class Fragments:
    def __init__(self) -> None:
        self._waiting: dict[str, _Fragments] = {}

    def receive(self, headers: dict[str, str], payload: bytes) -> bytes | None:
        try:
            total, seq = int(headers.get("sum", "1")), int(headers.get("seq", "0"))
        except ValueError:
            return None
        if not 0 <= seq < total <= 64:
            return None
        if total == 1:
            return payload
        tag = headers.get("message_id", "")
        if not tag or len(tag) > 256:
            return None
        now = time.monotonic()
        self._waiting = {key: value for key, value in self._waiting.items() if value.deadline > now}
        if tag not in self._waiting:
            if len(self._waiting) >= 8:
                return None
            self._waiting[tag] = _Fragments(total, now + 10)
        entry = self._waiting[tag]
        if entry.total != total or (seq in entry.items and entry.items[seq] != payload):
            self._waiting.pop(tag)
            return None
        if seq not in entry.items:
            entry.items[seq] = payload
            entry.size += len(payload)
        if entry.size > MAX_PAYLOAD:
            self._waiting.pop(tag)
            return None
        if len(entry.items) < total:
            return None
        self._waiting.pop(tag)
        return b"".join(entry.items[index] for index in range(total))


def _connect_target(data: dict[str, Any], region: str) -> tuple[str, int, float]:
    address = data.get("URL")
    if not isinstance(address, str):
        raise ValueError("Feishu did not return a connection address")
    parsed = urlsplit(address)
    suffix = ".feishu.cn" if region == "feishu" else ".larksuite.com"
    if (
        parsed.scheme != "wss"
        or not parsed.hostname
        or not parsed.hostname.endswith(suffix)
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.fragment
    ):
        raise ValueError("Feishu returned a connection address outside its secure region")
    service = int(parse_qs(parsed.query).get("service_id", [""])[0])
    if not 0 < service < 2**31:
        raise ValueError("Feishu returned an invalid service ID")
    config = data.get("ClientConfig")
    interval = config.get("PingInterval") if isinstance(config, dict) else None
    return address, service, float(max(5, min(interval, 120))) if type(interval) is int else 60.0


async def _ping(socket: ClientConnection, service: int, period: float) -> None:
    frame = Frame(sequence=0, log_id=0, service=service, method=0)
    frame.headers.add(key="type", value="ping")
    payload: bytes = frame.SerializeToString()
    while True:
        await socket.send(payload)
        await asyncio.sleep(period)


async def _receive(
    raw: bytes, fragments: Fragments, handle: Handler, socket: ClientConnection
) -> None:
    try:
        frame = Frame.FromString(raw)
    except DecodeError:
        return
    if frame.method != 1:
        return
    headers = {item.key: item.value for item in frame.headers}
    if headers.get("type") not in {"event", "card"}:
        return
    payload = fragments.receive(headers, frame.payload)
    if payload is None:
        return
    started = time.monotonic()
    reply: dict[str, Any] = {"code": 200}
    try:
        received = json.loads(payload)
        if isinstance(received, dict):
            async with asyncio.timeout(2.5):
                result = await handle(received)
            if result is not None:
                reply["data"] = base64.b64encode(encode(result).encode()).decode("ascii")
    except (ValueError, UnicodeError):
        reply["code"] = 400
    except Exception as exc:
        reply["code"] = 500
        log.warning("Feishu event processing failed (%s)", type(exc).__name__)
    frame.headers.add(key="biz_rt", value=str(int((time.monotonic() - started) * 1000)))
    frame.payload = encode(reply).encode()
    await socket.send(frame.SerializeToString())


async def listen(
    data: dict[str, Any], region: str, handle: Handler, connected: Callable[[], None]
) -> None:
    address, service, interval = _connect_target(data, region)
    fragments = Fragments()
    async with _NoRedirect(
        address,
        proxy=None,
        open_timeout=8,
        close_timeout=3,
        max_size=MAX_PAYLOAD,
        max_queue=8,
        logger=_transport_log,
    ) as socket:
        connected()
        heartbeat = asyncio.create_task(_ping(socket, service, interval))
        try:
            async for raw in socket:
                if isinstance(raw, bytes):
                    await _receive(raw, fragments, handle, socket)
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
