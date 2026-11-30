from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from channel_identity_helpers import bind_owner
from personal_agent.channels.base import UnconfirmedDelivery
from personal_agent.channels.dingtalk.a2ui import CardTarget, DwsCardClient, target_for
from personal_agent.channels.dingtalk.a2ui_channel import DingTalkA2UIChannel
from personal_agent.channels.dingtalk.cards import reply_card
from personal_agent.channels.registry import build_channels
from personal_agent.config import Config, apply_environment
from personal_agent.core.dispatcher import Dispatcher
from test_dingtalk_channel import OWNER, queue, recipient_key
from test_dingtalk_channel import rig as rig

PYTHON = Path(sys.executable).resolve()

REPORT = """五月净值上升。

```dingtalk-card
{"title":"五月报告","blocks":[
  {"type":"metrics","items":[{"label":"净值","value":"101"}]},
  {"type":"section","title":"说明","text":"本月小幅上升。"},
  {"type":"table","columns":["日期","净值"],"rows":[["5月1日","100"],["5月31日","101"]]},
  {"type":"chart","kind":"line","title":"净值（元）","points":[
    {"label":"5月1日","value":100},{"label":"5月31日","value":101}]}
]}
```
"""


@pytest.fixture
def a2ui_paired(rig):
    app, _, _ = rig
    app.pairing.allow("dingtalk", OWNER, "Owner")
    bind_owner(app, "dingtalk", OWNER)
    return rig


def unpack(content):
    return [json.loads(message) for message in json.loads(content)]


def test_card_uses_catalog_components_and_preserves_surface_on_finish():
    initial, final = reply_card(REPORT, "example-surface")
    creation, tree = unpack(initial)
    [settle] = unpack(final)
    assert creation["version"] == tree["version"] == settle["version"] == "v1.0"
    assert creation["createSurface"]["catalogId"].startswith("https://dingtalk.com/")
    assert creation["createSurface"]["surfaceId"] == tree["updateComponents"]["surfaceId"]
    assert settle["updateDataModel"] == {
        "surfaceId": "example-surface",
        "path": "/answer",
        "value": "五月净值上升。",
    }
    nodes = {item["id"]: item for item in tree["updateComponents"]["components"]}
    assert nodes["block-3-chart"]["data"]["type"] == "lineChart"
    assert nodes["block-3-tabs"]["tabs"][1]["child"] == "block-3-data"
    assert nodes["block-2"]["data"]["data"][1]["c1"] == "101"


def test_bad_layout_and_oversize_have_safe_fallback():
    initial, _ = reply_card(
        "![外链](https://example.test/image.png) <at>某人</at>\n```dingtalk-card\n{", "s"
    )
    assert unpack(initial)[0]["createSurface"]["dataModel"]["answer"] == (
        "[外链](https://example.test/image.png) &lt;at&gt;某人&lt;/at&gt;"
    )
    assert reply_card("很长" * 10_000, "s") is None


@pytest.fixture
def binding(monkeypatch):
    monkeypatch.setenv("DINGTALK_A2UI_PROFILE", "corp:designated-sender")
    monkeypatch.setenv("DINGTALK_A2UI_BINDING", OWNER)
    monkeypatch.setenv("DINGTALK_A2UI_OPEN_ID", "DAAAAAAAAAAAiE")
    return CardTarget("corp:designated-sender", "DAAAAAAAAAAAiE")


def test_binding_requires_the_exact_robot_corp_and_recipient(binding, monkeypatch):
    assert target_for(OWNER) == binding
    assert target_for(None) is None
    assert target_for(recipient_key("wrong-app", "corp", "owner")) is None
    monkeypatch.setenv("DINGTALK_A2UI_OPEN_ID", "DA-fake-staff-id")
    assert target_for(OWNER) is None
    monkeypatch.setenv("DINGTALK_A2UI_OPEN_ID", binding.open_id)
    monkeypatch.setenv("DINGTALK_A2UI_PROFILE", "elsewhere:designated-sender")
    assert target_for(OWNER) is None


class CardClient:
    def __init__(self, *, unknown=False):
        self.unknown = unknown
        self.calls = []

    async def create(self, target, content, summary):
        self.calls.append(("create", target, unpack(content), summary))
        if self.unknown:
            raise UnconfirmedDelivery("create outcome unknown")
        return "server-biz-id"

    async def finish(self, target, biz_id, content):
        self.calls.append(("finish", target, biz_id, unpack(content)))


async def test_direct_mode_delivers_without_robot_and_rejects_other_recipients(make_app, binding):
    app = make_app(config=apply_environment(Config(), {"PA_DINGTALK_A2UI_DIRECT": "1"}))
    configured = build_channels(app)
    channel = configured.channels["dingtalk"]
    assert isinstance(channel, DingTalkA2UIChannel)
    assert channel not in configured.services
    client = CardClient()
    channel._client = client
    expected = queue(app, REPORT, recipient=None)
    unauthorized = queue(app, "other", recipient="not-the-bound-recipient")
    await Dispatcher(app, configured.channels).deliver_once()
    assert app.outbox.get(expected.id).status == "sent"
    assert app.outbox.get(unauthorized.id).status == "failed"
    assert [item[1] for item in client.calls] == [binding, binding]


async def test_dispatch_sends_one_a2ui_card_to_the_bound_recipient(a2ui_paired, binding):
    app, channel, fake = a2ui_paired
    channel.cfg = channel.cfg.model_copy(update={"a2ui": True})
    channel._cards = CardClient()
    message = queue(app, REPORT, extra={"final_response": True, "interactive": True})
    await Dispatcher(app, {"dingtalk": channel}).deliver_once()
    assert app.outbox.get(message.id).status == "sent"
    create, finish = channel._cards.calls
    assert create[1] == finish[1] == binding
    assert finish[2] == "server-biz-id"
    assert fake.sent() == []


async def test_unknown_interactive_card_delivery_never_retries_or_falls_back(
    a2ui_paired,
    binding,
):
    app, channel, fake = a2ui_paired
    channel.cfg = channel.cfg.model_copy(update={"a2ui": True})
    channel._cards = CardClient(unknown=True)
    message = queue(app, REPORT, extra={"final_response": True, "interactive": True})
    dispatcher = Dispatcher(app, {"dingtalk": channel})
    await dispatcher.deliver_once()
    await dispatcher.deliver_once()
    assert app.outbox.get(message.id).status == "maybe_sent"
    assert len(channel._cards.calls) == 1
    assert fake.sent() == []


async def test_dws_receives_content_on_stdin_and_a_fixed_profile(binding, tmp_path, monkeypatch):
    probe = tmp_path / "dws"
    probe.write_text(
        f"#!{PYTHON}\n"
        "import json, os, sys\n"
        "assert sys.argv[1:5] == ['--profile', 'corp:designated-sender', '--format', 'json']\n"
        "assert sys.argv[5:8] == ['chat', 'message', 'send-a2ui-card']\n"
        "assert sys.argv[-2:] == ['--content', '-']\n"
        "assert '--support-forward=false' in sys.argv\n"
        "assert 'OPENAI_API_KEY' not in os.environ\n"
        "assert '五月净值上升。' in json.load(sys.stdin)[0]\n"
        "print(json.dumps({'success': True, 'result': {'bizId': 'server-biz-id'}}))\n"
    )
    probe.chmod(0o700)
    monkeypatch.setenv("PATH", str(Path(tmp_path)))
    monkeypatch.setenv("OPENAI_API_KEY", "offline-secret")
    initial, _ = reply_card(REPORT, "s")
    assert await DwsCardClient().create(binding, initial, "栖序回复") == "server-biz-id"
