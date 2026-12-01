from __future__ import annotations

import base64
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from personal_agent.channels.base import ChannelError
from personal_agent.channels.feishu import cards
from personal_agent.channels.feishu.channel import FeishuChannel
from personal_agent.channels.feishu.config import APP_ID_ENV, APP_SECRET_ENV, OWNER_ENV
from personal_agent.channels.feishu.transport import Fragments, Frame, _connect_target, _receive
from personal_agent.channels.ingress import Ingress
from personal_agent.channels.registry import build_channels
from personal_agent.config import Config, apply_environment
from personal_agent.core.approvals import PendingCall

APP = "offline-bot"
OWNER = "ou_example"


@pytest.fixture
def rig(monkeypatch, make_app):
    monkeypatch.setenv(APP_ID_ENV, APP)
    monkeypatch.setenv(APP_SECRET_ENV, "example only")
    monkeypatch.setenv(OWNER_ENV, OWNER)
    app = make_app(config=apply_environment(Config(), {"PA_FEISHU_ENABLED": "1"}))
    channel = build_channels(app).channels["feishu"]
    assert isinstance(channel, FeishuChannel)
    return app, channel, Ingress(app, session_key=channel.session)


def inbound(*, user=OWNER, chat="p2p", app=APP, kind="text", content=None):
    return {
        "schema": "2.0",
        "header": {"app_id": app, "event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": user}, "sender_type": "user"},
            "message": {
                "chat_type": chat,
                "message_id": "om_test",
                "message_type": kind,
                "content": json.dumps(content or {"text": "Test reply"}),
            },
        },
    }


async def test_only_the_owner_private_chat_can_enqueue_and_retries_deduplicate(rig):
    app, channel, ingress = rig
    for event in [inbound(user="ou_other"), inbound(chat="group"), inbound(app="wrong")]:
        await channel.handle(event, ingress)
    assert app.inbox.counts().get("pending", 0) == 0
    await channel.handle(inbound(), ingress)
    await channel.handle(inbound(), ingress)
    assert app.db.scalar("SELECT COUNT(*) FROM events WHERE source = 'feishu'") == 1
    assert app.transcript.last_in_channel(among={"feishu"}) == "feishu"
    assert app.notify_channel() == "feishu"


async def test_media_is_queued_before_the_websocket_ack(rig):
    app, channel, ingress = rig
    event = inbound(kind="image", content={"image_key": "img_example"})
    await channel.handle(event, ingress)
    await channel.handle(event, ingress)
    assert app.db.scalar("SELECT COUNT(*) FROM kv WHERE key LIKE 'feishu:media:%'") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM events WHERE source = 'feishu'") == 0


def test_native_layout_preserves_markdown_and_contains_only_allowlisted_components():
    spec = {
        "title": "Test report",
        "blocks": [
            {"type": "metrics", "items": [{"label": "Total", "value": "3"}]},
            {"type": "table", "columns": ["Name"], "rows": [["North"]]},
            {
                "type": "chart",
                "kind": "bar",
                "title": "Units",
                "points": [
                    {"label": "North", "value": 1},
                    {"label": "South", "value": 2},
                ],
            },
        ],
    }
    text = "<at id=all>All</at> ![remote](https://example.org/photo)"
    body = cards.response_card(text + "\n```feishu-card\n" + json.dumps(spec) + "\n```")
    elements = body["body"]["elements"]
    assert [e["tag"] for e in elements] == ["markdown", "column_set", "table", "chart"]
    assert "<at" not in elements[0]["content"] and "![" not in elements[0]["content"]
    spec["blocks"].append({"type": "button", "value": "/approve all"})
    fallback = cards.response_card(text + "\n```feishu-card\n" + json.dumps(spec) + "\n```")
    assert fallback["body"]["elements"] == elements[:1]
    assert body["config"]["enable_forward"] is False
    assert cards.preview_text("answer\n```feishu-ca") == "answer"


async def test_approval_callbacks_reject_other_users_and_other_sessions(rig):
    app, channel, ingress = rig
    [approval] = app.approvals.create(
        "run", channel.session, [PendingCall("call", "test", "Example")]
    )
    [other] = app.approvals.create("other", "web-session", [PendingCall("call", "test", "Example")])
    packet = {
        "schema": "2.0",
        "header": {"app_id": APP, "event_type": "card.action.trigger"},
        "event": {
            "operator": {"open_id": "ou_other"},
            "action": {
                "value": {"approval_id": approval.id, "decision": "deny"},
            },
        },
    }
    assert await channel.handle(packet, ingress) is None
    assert app.approvals.get(approval.id).status == "pending"
    packet["event"]["operator"]["open_id"] = OWNER
    packet["event"]["action"]["value"]["approval_id"] = other.id
    assert (await channel.handle(packet, ingress))["toast"]["type"] == "warning"
    assert app.approvals.get(other.id).status == "pending"
    packet["event"]["action"]["value"]["approval_id"] = approval.id
    await channel.handle(packet, ingress)
    await channel.handle(packet, ingress)
    assert app.approvals.get(approval.id).status == "denied"


async def test_outbox_replaces_streaming_card_with_final_card(rig):
    app, channel, _ = rig
    calls = []

    async def capture(name, *args, **kwargs):
        calls.append((name, args, kwargs))
        return "123" if name == "create_card" else "om_card"

    def endpoint(name):
        async def call(*args, **kwargs):
            return await capture(name, *args, **kwargs)

        return call

    methods = ["create_card", "send", "stream_text", "end_stream", "replace_card"]
    channel._api = SimpleNamespace(**{name: endpoint(name) for name in methods})
    await channel._show_preview("run", "Draft", None)
    queued = app.outbox.enqueue(
        session_key=channel.session,
        channel="feishu",
        recipient=channel.recipient,
        text="Final",
        run_id="run",
        extra={"final_response": True},
    )
    await channel.send(app.outbox.get(queued))
    assert [call[0] for call in calls] == methods
    assert calls[2][2]["sequence"] < calls[3][2]["sequence"]
    assert calls[-1][1][0] == "om_card"
    assert calls[-1][1][1]["body"]["elements"][0]["content"] == "Final"
    assert channel._read_preview("run") is None
    invalid = app.outbox.enqueue(session_key="main", channel="feishu", recipient="wrong", text="X")
    with pytest.raises(ChannelError, match="outside"):
        await channel.send(app.outbox.get(invalid))


async def test_feishu_and_web_drafts_are_separate(rig):
    app, _, _ = rig
    app.live.response_started("web")
    app.live.response_started("feishu", channel="feishu")
    app.live.response_text("feishu", "private draft")
    assert {item["run_id"] for item in app.live.response_drafts()} == {"web"}
    assert app.live.response_drafts(channel="feishu")[0]["text"] == "private draft"
    app.live.response_finished("feishu")
    assert not app.live.response_drafts(channel="feishu")


async def test_fragmented_callback_acknowledges_only_after_reassembly():
    fragments = Fragments()
    answers = []

    async def send(data):
        answers.append(json.loads(Frame.FromString(data).payload))

    async def consume(data):
        return {"toast": {"content": str(data["word"])}}

    pieces = (b'{"word":', b'"accepted"}')
    for index in (1, 0):
        frame = Frame(service=12, method=1, payload=pieces[index])
        for key, value in {
            "type": "event",
            "message_id": "f",
            "sum": "2",
            "seq": str(index),
        }.items():
            frame.headers.add(key=key, value=value)
        await _receive(frame.SerializeToString(), fragments, consume, SimpleNamespace(send=send))
        if index == 1:
            assert not answers
    [answer] = answers
    assert answer["code"] == 200
    assert json.loads(base64.b64decode(answer["data"]))["toast"]["content"] == "accepted"
    with pytest.raises(ValueError, match="outside"):
        _connect_target({"URL": "wss://open.feishu.cn.invalid/?service_id=12"}, "feishu")


async def test_command_reply_and_dedupe_rollback_together(rig, monkeypatch):
    app, channel, ingress = rig
    event = inbound(content={"text": "/status"})
    with monkeypatch.context() as patch:
        patch.setattr(app.outbox, "enqueue", Mock(side_effect=sqlite3.OperationalError("busy")))
        with pytest.raises(sqlite3.OperationalError):
            await channel.handle(event, ingress)
    assert app.transcript.latest() == []
    await channel.handle(event, ingress)
    await channel.handle(event, ingress)
    assert app.db.scalar("SELECT count(*) FROM outbox WHERE channel='feishu'") == 1
    assert len(app.transcript.latest()) == 1


async def test_long_preview_retry_resumes_after_last_confirmed_chunk(rig):
    app, channel, _ = rig
    api = AsyncMock()
    api.create_card.return_value = "123"
    api.send.side_effect = ["om_preview", "om_tail1", ChannelError("busy"), "om_tail2"]
    channel._api = api
    await channel._show_preview("run", "draft", None)
    text = "a" * 3500 + "b" * 3500 + "end"
    queued = app.outbox.enqueue(
        session_key=channel.session,
        channel="feishu",
        recipient=channel.recipient,
        text=text,
        run_id="run",
        extra={"interactive": True, "final_response": True},
    )
    [message] = app.outbox.claim_due(channels={"feishu"})
    with pytest.raises(ChannelError, match="busy"):
        await channel.send(message)
    restarted = FeishuChannel(app, api=api)
    await restarted.send(message)
    await restarted.send(message)  # a crash before the dispatcher marks the row as sent
    api.end_stream.assert_awaited_once()
    api.replace_card.assert_awaited_once()
    calls = api.send.await_args_list
    assert [call.args[1] for call in calls] == ["interactive", "text", "text", "text"]
    assert [call.args[2]["text"] for call in calls[1:]] == ["b" * 3500, "end", "end"]
    assert calls[2].kwargs["uuid"] == calls[3].kwargs["uuid"]
    assert channel._read_preview("run") is None
    assert (
        app.db.scalar(
            "SELECT remaining FROM feishu_preview_deliveries WHERE outbox_id=?", (queued,)
        )
        == ""
    )
    app.outbox.mark_sent(queued)
    assert app.db.scalar("SELECT count(*) FROM feishu_preview_deliveries") == 0


def test_table_render_uses_one_secret_snapshot(monkeypatch):
    secret = "synthetic-sensitive-value"
    snapshot = Mock(return_value=[secret])
    monkeypatch.setattr(cards, "known_secret_values", snapshot)
    layout = {
        "title": secret,
        "blocks": [
            {"type": "table", "columns": [secret] * 6, "rows": [[secret] * 6 for _ in range(25)]}
        ],
    }
    fence = "```"
    result = cards.response_card(f"{secret}\n{fence}feishu-card\n{json.dumps(layout)}\n{fence}")
    assert len(result["body"]["elements"][1]["rows"]) == 25
    assert secret not in json.dumps(result)
    snapshot.assert_called_once_with()
