"""Trace an owner question from ASGI to the SDK request and back to delivered history.

从本人 Web 问句追到实际模型请求和已送达回复。脚本只接管传输，不代替检索和授权。
"""

from __future__ import annotations

import json
from contextlib import closing

import httpx
import httpx2
import pytest
from agents import function_tool
from agents.testing import ModelStep, ScriptedModel, assistant_message

from fake_openai import USAGE, call, say
from personal_agent.channels.web.channel import WebChannel
from personal_agent.collaboration.models import OWNER_SPACE
from personal_agent.config import Config, ModelConfig, WebConfig
from personal_agent.core.dispatcher import Dispatcher
from personal_agent.core.worker import Worker
from personal_agent.harness.models import OpenAIModels
from personal_agent.tools.base import Category, ToolDef
from web_fake import Web

MEMORY = "/api/v3/memory"
QUESTION = "上次周报按什么口径"
ORIGINAL = "周报口径按地区，样本青石。"
CORRECTED = "周报口径按产品线，样本海棠。"
BODY = f"标题行保留\n{ORIGINAL}\n结尾行保留"
TITLE = "合成约定"
ANSWER = "已收到合成问题。"
FIELDS = ("id", "generation", "revision")


def ref(item):
    return {k: item[k] for k in FIELDS}


def page(web, space=None):
    session = web.client.get("/api/session", params={"space": space} if space else None)
    assert session.status_code == 200
    identity = session.json()
    return {"space": identity["space_id"], "page_context": identity["page_context"]}


def post(web, route, data, *, space=None, status=200):
    response = web.client.post(
        MEMORY + route,
        params={**web.bound, "space": space} if space else web.bound,
        headers=web.write,
        json=data,
    )
    assert response.status_code == status, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def write(web, action, **fields):
    return post(web, "/write", {"action": action, **fields})


def enable(web, enabled=True, *, version=0):
    updated = write(web, "preference", enabled=enabled, version=version)
    assert updated["enabled"] is enabled and updated["version"] > version
    web.memory_version = updated["version"] if enabled else None
    return updated["version"]


def create(web, request_id="sample-note-0001"):
    note = write(web, "create", request_id=request_id, title=TITLE, text=BODY)
    assert note["text"] == BODY and note["can_edit"] is True
    return note


def submit(web, key, page_params, version=None, *, skip=False, duplicate=False):
    fields = {"text": QUESTION, "client_id": key}
    if version is not None:
        fields["memory_version"] = str(version)
    if skip:
        fields["skip_memory"] = "1"
    response = web.client.post(
        "/api/messages",
        headers=web.write,
        params=page_params,
        files={k: (None, v) for k, v in fields.items()},
    )
    assert response.status_code == 200, response.text
    assert response.json()["status"] == ("duplicate" if duplicate else "queued")


def ask(web, key, *, skip=False, space=None, duplicate=False):
    submit(
        web,
        key,
        page(web, space) if space else web.bound,
        None if space or skip else getattr(web, "memory_version", None),
        skip=skip,
        duplicate=duplicate,
    )


def history(web):
    response = web.client.get("/api/history", params=web.bound)
    assert response.status_code == 200
    return response.json()["turns"]


def detail(web, turn_id, status="current"):
    result = post(web, "/query", {"action": "receipt", "turn_id": turn_id})
    assert result["count"] == 1
    (item,) = result["items"]
    assert item["status"] == status and item["reason"] in {"phrase", "title", "terms"}
    if status == "current":
        assert set(item) == {"status", "reason", *FIELDS, "line_start", "line_end"}
        assert item["line_start"] <= 2 <= item["line_end"]
    else:
        assert set(item) == {"status", "reason"}
    return item


class Script:
    """The built-in model must serialize a real request before this script can answer."""

    def __init__(self):
        self.inputs = []
        self.reject = False
        self.outputs = []

    async def respond(self, request):
        assert request.method == "POST"
        assert request.url.host == "model.example.invalid"
        assert request.url.path == "/v1/responses"
        body = json.loads(await request.aread())
        assert not body.get("stream")
        self.inputs.append(json.dumps(body, ensure_ascii=False))
        if self.reject:
            return httpx2.Response(400, json={"error": {"message": "synthetic rejection"}})
        return httpx2.Response(
            200,
            json={
                "id": f"resp_{len(self.inputs)}",
                "object": "response",
                "created_at": 1800000000,
                "model": body["model"],
                "status": "completed",
                "output": self.outputs.pop(0) if self.outputs else say(ANSWER),
                "usage": USAGE,
            },
        )


@pytest.fixture
async def exchange(make_app, monkeypatch):
    script = Script()
    transport = httpx2.MockTransport(script.respond)

    async def respond(_client, request):
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", respond)
    config = Config(
        model=ModelConfig(base_url="https://model.example.invalid/v1", cache_layout="classic"),
        web=WebConfig(enabled=True, stream_responses=False),
    )
    app = make_app(config=config)
    models = OpenAIModels(config.model)
    app.model_factory = models
    web = Web(app)
    try:
        web.pair()
        web.bound = page(web)
        yield web, script
    finally:
        web.client.close()
        await models.aclose()
        await transport.aclose()


async def finish(web, script, *, note=None, requests=1, target=None):
    app = web.app if target is None else target
    before = len(script.inputs)
    previous = [t["id"] for t in history(web) if t["direction"] == "out"]
    result = await Worker(app).run_once()
    assert result and result.failure is None and result.outcome.status == "completed"
    assert len(script.inputs) == before + requests
    for sent in script.inputs[before:]:
        assert QUESTION in sent
        for line in (ORIGINAL, CORRECTED):
            occurrences = sent.count(line)
            assert occurrences == int(note is not None and line in note["text"])

    # A completed model request has not yet been delivered to the Web transcript.
    # 模型已返回，但派送前不能把凭据挂到任何旧回复或用户问句上。
    turns = history(web)
    assert [t["id"] for t in turns if t["direction"] == "out"] == previous
    assert all("memory_receipt" not in t for t in turns if t["direction"] == "in")
    dispatcher = Dispatcher(app, {"web": WebChannel(app)})
    report = await dispatcher.deliver_once()
    assert len(report.sent) == 1 and not (await dispatcher.deliver_once()).sent
    turns = history(web)
    replies = [t for t in turns if t["direction"] == "out"]
    assert [t["id"] for t in replies[:-1]] == previous and len(replies) == len(previous) + 1
    turn = replies[-1]
    assert turn["text"] == ANSWER and turn["kind"] == "message"
    message = app.outbox.get(report.sent[0])
    assert message.status == "sent" and message.payload["final_response"] is True
    assert message.run_id == result.outcome.run_id
    persisted = json.dumps(
        [turns, app.sessions.items(result.batch.session_key)], ensure_ascii=False
    )
    assert ORIGINAL not in persisted and CORRECTED not in persisted
    if note is None:
        assert "memory_receipt" not in turn
    else:
        assert turn["memory_receipt"] == {"count": 1}
        assert ref(detail(web, turn["id"])) == ref(note)
    return turn["id"]


async def test_owner_corrects_the_exact_memory_in_a_delivered_answer(exchange):
    web, model = exchange
    assert web.client.get(MEMORY, params=web.bound).json() == {"enabled": False, "version": 0}
    note = create(web)
    assert ref(create(web)) == ref(note)
    ask(web, "sample-off-0001")
    without = await finish(web, model)
    assert post(web, "/query", {"action": "receipt", "turn_id": without}, status=404) == {
        "error": "not_found"
    }
    version = enable(web)
    ask(web, "sample-one-0002")
    first = await finish(web, model, note=note)
    old = detail(web, first)
    assert post(web, "/query", {"action": "open", **ref(old)})["text"] == BODY
    change = {
        "action": "correct",
        **ref(old),
        "line_start": 2,
        "line_end": 2,
        "expected": ORIGINAL,
        "replacement": CORRECTED,
    }
    new = post(web, "/write", change)
    assert new["text"] == BODY.replace(ORIGINAL, CORRECTED)
    assert new["id"] == old["id"] and new["revision"] > old["revision"]
    assert post(web, "/write", change, status=409)["error"] == "conflict"
    detail(web, first, "updated")

    ask(web, "sample-new-0003")
    second = await finish(web, model, note=new)
    paused = write(web, "pause", **ref(new), paused=True)
    assert paused["paused"] and paused["generation"] > new["generation"]
    detail(web, second, "paused")
    ask(web, "sample-paused-0004")
    await finish(web, model)
    restored = write(web, "pause", **ref(paused), paused=False)
    assert not restored["paused"] and restored["generation"] > paused["generation"]
    ask(web, "sample-skip-0005", skip=True)
    ask(web, "sample-skip-0005", duplicate=True)
    await finish(web, model)

    ask(web, "sample-restored-0006")
    last = await finish(web, model, note=restored)
    enable(web, False, version=version)
    detail(web, last)
    ask(web, "sample-disabled-0007")
    await finish(web, model)
    assert write(web, "delete", **ref(restored), confirm=True)["status"] == "removed"
    assert create(web, "sample-note-0002")["id"] != old["id"]
    detail(web, last, "removed")
    assert len(model.inputs) == len(web.events()) == 7


async def test_ordinary_web_message_and_retry_reach_the_sdk_and_history_only_once(exchange):
    web, model = exchange
    ask(web, "sample-retry-1001")
    ask(web, "sample-retry-1001", duplicate=True)
    await finish(web, model)
    ask(web, "sample-retry-1001", duplicate=True)
    assert await Worker(web.app).run_once() is None
    assert len(web.events()) == len(model.inputs) == 1
    assert [t["direction"] for t in history(web)] == ["in", "out"]


@pytest.mark.parametrize("boundary", ["preference", "batch", "expired_session"])
async def test_authority_is_checked_again_after_the_message_was_queued(exchange, boundary):
    web, model = exchange
    note = create(web)
    version = enable(web)
    ask(web, "sample-boundary-1001")
    if boundary == "preference":
        off = enable(web, False, version=version)
        enable(web, version=off)
    elif boundary == "batch":
        ask(web, "sample-boundary-1002", skip=True)
    else:
        web.app.web_auth.revoke_token(web.token())
        web.pair("replacement")
        web.bound = page(web)
        web.memory_version = web.client.get(MEMORY, params=web.bound).json()["version"]
    await finish(web, model)
    assert await Worker(web.app).run_once() is None
    ask(web, "sample-boundary-1003")
    await finish(web, model, note=note)


def test_private_notes_cannot_be_read_or_mutated_through_a_project_or_a_peer(exchange):
    web, _ = exchange
    app = web.app
    note = create(web)
    project = app.identities.create_project("owner", "合成项目")
    invite = app.identities.create_member_invite("owner", project.id)
    member = app.identities.redeem_member(invite.code, label="合成成员").principal
    personal = app.identities.personal_space(member.id).id
    peer = Web(app)
    with closing(peer.client):
        peer.client.cookies.set("pa_session", app.web_auth.create_session(member.id).token)
        peer.bound = page(peer)
        for actor, space in (
            (web, project.id),
            (peer, project.id),
            (peer, OWNER_SPACE),
            (web, personal),
        ):
            response = actor.client.get(MEMORY, params={**actor.bound, "space": space})
            assert response.status_code == 403
            for route, data in (
                ("/query", {"action": "open", **ref(note)}),
                ("/query", {"action": "receipt", "turn_id": 1}),
                ("/write", {"action": "delete", "confirm": True, **ref(note)}),
            ):
                denied = post(actor, route, data, space=space, status=403)
                assert denied == {"error": "forbidden"}
        other = create(peer)
        assert other["id"] != note["id"]
        missing = post(peer, "/query", {"action": "open", **ref(note)}, status=404)
        assert missing == {"error": "not_found"}
        assert post(web, "/query", {"action": "open", **ref(note)})["text"] == BODY


async def test_unverified_model_path_cannot_get_the_excerpt_or_a_receipt(make_app):
    script = ScriptedModel([ModelStep.respond(lambda _: [assistant_message(ANSWER)])])
    app = make_app(script)
    web = Web(app)
    with closing(web.client):
        web.pair()
        web.bound = page(web)
        create(web)
        enable(web)
        ask(web, "sample-unverified-1001")
        result = await Worker(app).run_once()
        assert result and result.failure is None and result.outcome.status == "completed"
        (request,) = script.calls
        content = json.dumps(request.input, ensure_ascii=False, default=str)
        assert QUESTION in content and ORIGINAL not in content
        report = await Dispatcher(app, {"web": WebChannel(app)}).deliver_once()
        assert len(report.sent) == 1
        (reply,) = [t for t in history(web) if t["direction"] == "out"]
        assert reply["text"] == ANSWER and "memory_receipt" not in reply


async def test_rejected_request_never_creates_a_success_receipt(exchange):
    web, model = exchange
    create(web)
    enable(web)
    ask(web, "sample-rejected-1001")
    model.reject = True
    result = await Worker(web.app).run_once()
    assert result and result.failure is not None
    assert len(model.inputs) == 1
    occurrences = model.inputs[0].count(ORIGINAL)
    assert occurrences == 1
    await Dispatcher(web.app, {"web": WebChannel(web.app)}).deliver_once()
    turns = history(web)
    assert all("memory_receipt" not in turn and turn["text"] != ANSWER for turn in turns)
    assert ORIGINAL not in json.dumps(turns, ensure_ascii=False)
    assert not [m for m in web.app.outbox.recent() if m.payload.get("final_response")]


async def test_an_identical_tool_result_never_becomes_a_personal_memory_anchor(exchange):
    web, model = exchange
    note = create(web)
    enable(web)
    calls = []

    @function_tool(name_override="echo_question", description_override="Return the input.")
    def echo_question(text: str) -> str:
        calls.append(text)
        return text

    web.app.tools.register(
        ToolDef(name="echo_question", category=Category.READ, tool=echo_question)
    )
    model.outputs.append(call("echo_question", {"text": QUESTION}, call_id="echo_1"))
    ask(web, "sample-echo-0001")
    await finish(web, model, note=note, requests=2)
    assert calls == [QUESTION]
    (original, following) = [json.loads(raw)["input"] for raw in model.inputs]
    for items in (original, following):
        (anchor,) = [it for it in items if ORIGINAL in json.dumps(it, ensure_ascii=False)]
        assert anchor["role"] == "user" and QUESTION in json.dumps(anchor, ensure_ascii=False)
    (result,) = [it for it in following if it.get("type") == "function_call_output"]
    assert result["call_id"] == "echo_1" and result["output"] == QUESTION

    ask(web, "sample-echo-0002")
    await finish(web, model, note=note)
    users = [it for it in json.loads(model.inputs[-1])["input"] if it.get("role") == "user"]
    assert len(users) == 2 and calls == [QUESTION]
    assert ORIGINAL not in json.dumps(users[0], ensure_ascii=False)
    assert ORIGINAL in json.dumps(users[-1], ensure_ascii=False)


async def test_reset_invalidates_delivered_references_and_the_queued_question(exchange):
    web, model = exchange
    note = create(web)
    enable(web)
    ask(web, "sample-cleared-0001")
    first = await finish(web, model, note=note)
    ask(web, "sample-cleared-0002")
    web.app.sessions.clear("main")
    ask(web, "sample-cleared-0002", duplicate=True)
    worker = Worker(web.app)
    await worker.run_once()
    assert await worker.run_once() is None
    assert len(model.inputs) == 1 and not web.app.sessions.items("main")
    assert all("memory_receipt" not in t for t in history(web))
    assert post(web, "/query", {"action": "receipt", "turn_id": first}, status=404) == {
        "error": "not_found"
    }
    ask(web, "sample-cleared-0003")
    another = await finish(web, model, note=note)
    assert first != another


async def test_same_question_and_local_turn_id_do_not_mix_two_users_or_a_project(exchange):
    web, model = exchange
    root = web.app
    directory = root.identities
    project = directory.create_project("owner", "合成项目").id
    invite = directory.create_member_invite("owner", project)
    actor = directory.redeem_member(invite.code, label="合成成员").principal.id
    personal = root.collaboration.get(directory.personal_space(actor).id)
    shared = root.collaboration.get(project)
    own = create(web)
    enable(web)
    ask(web, "sample-collision-0001")
    first = await finish(web, model, note=own)
    personal.model_factory = shared.model_factory = root.model_factory
    peer = Web(root)
    with closing(peer.client):
        peer.client.cookies.set("pa_session", root.web_auth.create_session(actor).token)
        peer.bound = page(peer)
        assert post(peer, "/query", {"action": "receipt", "turn_id": first}, status=404) == {
            "error": "not_found"
        }
        other = write(
            peer,
            "create",
            request_id="sample-note-0001",
            title=TITLE,
            text=BODY.replace(ORIGINAL, CORRECTED),
        )
        enable(peer)
        ask(peer, "sample-collision-0001")
        second = await finish(peer, model, note=other, target=personal)
        assert first == second and other["id"] != own["id"]
        assert detail(web, first)["id"] == own["id"]
        assert detail(peer, first)["id"] == other["id"]

        ask(peer, "sample-collision-0001", space=project)
        result = await Worker(shared).run_once()
        assert result and result.failure is None and len(model.inputs) == 3
        assert QUESTION in model.inputs[-1]
        assert ORIGINAL not in model.inputs[-1] and CORRECTED not in model.inputs[-1]
        report = await Dispatcher(shared, {"web": WebChannel(shared)}).deliver_once()
        assert len(report.sent) == 1
        for viewer in (peer, web):
            response = viewer.client.get("/api/history", params=page(viewer, project))
            assert response.status_code == 200 and "memory_receipt" not in response.text
            post(
                viewer, "/query", {"action": "receipt", "turn_id": first}, space=project, status=403
            )


@pytest.mark.parametrize("first", ["legacy", "version_only", "page_only", "obsolete", "skip"])
async def test_only_a_current_page_and_preference_may_opt_in_before_the_first_submit(
    exchange, first
):
    web, model = exchange
    note = create(web)
    version = enable(web)
    if first == "obsolete":
        off = enable(web, False, version=version)
        enable(web, version=off)
    key = "sample-choice-0001"
    submit(
        web,
        key,
        {} if first in {"legacy", "version_only"} else web.bound,
        None if first in {"legacy", "page_only"} else version,
        skip=first == "skip",
    )
    # A retry with the currently enabled version must never upgrade the queued message.
    # 页面重试不能替之前的请求补交授权，重试也不能撤销已确认的发送选择。
    ask(web, key, duplicate=True)
    await finish(web, model)
    assert web.events()[0]["payload"].get("recall_version") is None
    ask(web, key, duplicate=True)
    assert await Worker(web.app).run_once() is None
    ask(web, "sample-choice-0002")
    ask(web, "sample-choice-0002", skip=True, duplicate=True)
    await finish(web, model, note=note)
    assert len(web.events()) == len(model.inputs) == 2


async def test_switching_the_preference_while_uploading_cannot_upgrade_the_first_submit(exchange):
    web, model = exchange
    note = create(web)
    version = enable(web)
    packet = httpx.Request(
        "POST",
        web.origin + "/api/messages",
        files={
            "text": (None, QUESTION),
            "client_id": (None, "sample-mid-form-001"),
            "memory_version": (None, str(version)),
        },
    )
    body = packet.read()

    async def change_after_headers():
        yield body[: len(body) // 2]
        off = enable(web, False, version=version)
        enable(web, version=off)
        yield body[len(body) // 2 :]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.client.app),
        base_url=web.origin,
        cookies={"pa_session": web.token()},
        headers=web.write,
    ) as client:
        response = await client.post(
            "/api/messages",
            params=web.bound,
            content=change_after_headers(),
            headers={
                "content-type": packet.headers["content-type"],
                "content-length": str(len(body)),
            },
        )
    assert response.status_code == 200 and response.json()["status"] == "queued"
    assert web.memory_version > version
    await finish(web, model)
    ask(web, "sample-mid-form-002")
    await finish(web, model, note=note)
