"""End-to-end harness checks at the SDK request boundary, with synthetic data."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace

import httpx2
import openai
import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from helpers import owner_message
from personal_agent.config import Config
from personal_agent.core.worker import Worker
from personal_agent.harness import models, runner
from personal_agent.harness.layers import RunLayout
from personal_agent.harness.runner import Harness
from personal_agent.memory.manager import MemoryManager
from tooling import Spy, install

NOTE = "周报口径按地区，示例编号 R71"
QUESTION = "上次周报按什么口径"


def _setup(app):
    actor = app.space_owner_id
    auth = app.actor_snapshot(actor)
    manager = MemoryManager(app, principal_id=actor, **auth, guard=lambda: None)
    manager.create(title="周报", text=NOTE, request_id="sample-note-0001")
    pref = manager.set_preference(enabled=True, version=0)
    session = app.web_auth.create_session(actor).session
    fields = {
        **auth,
        "principal_id": actor,
        "recipient": None,
        "session_generation": 0,
        "web_session_id": session.id,
        "recall_version": pref.version,
        "skip_memory": False,
    }
    _message(app, fields, "first")
    return manager, fields


def _message(app, fields, client):
    event = owner_message(QUESTION, source="web", client_request_id=client, **fields)
    app.inbox.add(replace(event, external_id=f"web:{app.space_owner_id}:{client}"))


def _safe_model(monkeypatch, model):
    events = []

    @asynccontextmanager
    async def isolated(factory, name):
        events.append("enter")
        try:
            yield model
        finally:
            events.append("close")

    monkeypatch.setattr(runner, "recall_model", isolated)
    return events


@pytest.mark.parametrize("layout", ["classic", "layered"])
@pytest.mark.parametrize("stream", [False, True])
async def test_ephemeral_material_is_only_in_real_authorized_input(
    make_app, monkeypatch, layout, stream
):
    model = ScriptedModel([[assistant_message("ok")]])
    app = make_app(
        model,
        config=Config(
            model={"cache_layout": layout}, web={"enabled": True, "stream_responses": stream}
        ),
    )
    _setup(app)
    events = _safe_model(monkeypatch, model)
    result = await Worker(app).run_once()
    assert result.outcome.status == "completed"
    assert events == ["enter", "close"]
    [call] = model.calls
    assert call.streamed == stream and call.model_settings.retry.max_retries == 0
    assert str(call.input).count(NOTE) == 1
    assert NOTE not in str(app.sessions.items("main"))
    assert NOTE not in str(app.outbox.recent())
    receipt = app.db.kv_get("recall:v1:" + result.outcome.run_id)
    assert receipt and "R71" not in receipt
    assert app.runs.get(result.outcome.run_id).requests == 1


@pytest.mark.parametrize("scenario", ["custom", "skipped", "revoked", "error"])
async def test_missing_proof_does_not_create_receipt(make_app, monkeypatch, scenario):
    model = ScriptedModel(
        [RuntimeError("rejected") if scenario == "error" else [assistant_message("ok")]]
    )
    app = make_app(model)
    manager, fields = _setup(app)
    selected = []
    candidates = MemoryManager.candidates

    def count(self, **kwargs):
        selected.append(True)
        return candidates(self, **kwargs)

    monkeypatch.setattr(MemoryManager, "candidates", count)
    events = [] if scenario == "custom" else _safe_model(monkeypatch, model)
    if scenario == "skipped":
        fields["skip_memory"] = True
        _message(app, fields, "second")
    if scenario == "revoked":
        confirm = RunLayout.confirm_input

        def disable(self, inputs):
            manager.set_preference(enabled=False, version=fields["recall_version"])
            confirm(self, inputs)

        monkeypatch.setattr(RunLayout, "confirm_input", disable)
    result = await Worker(app).run_once()
    [call] = model.calls
    assert (NOTE in str(call.input)) == (scenario == "error")
    assert (result.failure is not None) == (scenario == "error")
    assert not app.db.query("SELECT key FROM kv WHERE key GLOB 'recall:v1:*'")
    assert NOTE not in str(app.sessions.items("main"))
    if scenario in {"skipped", "custom"}:
        assert not selected and not events
    else:
        assert len(selected) == 1 and events == ["enter", "close"]


async def test_approval_checkpoint_and_resume_exclude_material(make_app, monkeypatch):
    model = ScriptedModel(
        [
            [function_call("shell", {"command": "sample"}, call_id="action")],
            [assistant_message("ok")],
        ]
    )
    app = make_app(model)
    spy = install(app, Spy())
    _setup(app)
    events = _safe_model(monkeypatch, model)
    result = await Worker(app).run_once()
    run_id = result.outcome.run_id
    saved = app.approvals.load_run(run_id)
    assert saved and NOTE not in saved.state and "R71" not in str(saved.meta)
    assert NOTE in str(model.calls[0].input)
    [pending] = app.approvals.pending()
    app.approvals.decide(pending.id, True, by="owner")
    assert (await Worker(app).run_once()).outcome.status == "completed"
    assert spy.ran() == ["sample"]
    assert len(model.calls) == 2 and NOTE not in str(model.calls[1].input)
    assert events == ["enter", "close"]


@pytest.mark.parametrize("stream", [False, True])
async def test_declared_small_window_stops_once_without_a_request(make_app, clock, stream):
    model = ScriptedModel([[assistant_message("never")]])
    app = make_app(
        model,
        config=Config(
            model={"capabilities": {"context_window": 1}},
            web={"enabled": True, "stream_responses": stream},
        ),
    )
    event = app.inbox.add(owner_message("large", source="web")).id
    outcome = await Harness(app).run(app.inbox.claim("first"))
    assert outcome.status == "failed" and not model.calls
    clock.advance(app.inbox.lease_s + 1)
    assert await Worker(app).run_once() is None
    [notice] = app.outbox.recent()
    assert "缩短输入" in notice.text
    assert app.inbox.get(event)["status"] == "done"


async def test_provider_error_echo_cannot_persist_supplementary_material(
    make_app, monkeypatch, caplog
):
    model = ScriptedModel([RuntimeError("request rejected " + NOTE)])
    app = make_app(model)
    _setup(app)
    _safe_model(monkeypatch, model)
    result = await Worker(app).run_once()
    assert NOTE in str(model.calls[0].input)
    assert result.failure and "R71" not in result.failure.summary
    assert "R71" not in str(app.inbox.get(result.batch.ids[0])["last_error"])
    assert "R71" not in str(app.runs.recent()[0].error)
    assert "R71" not in caplog.text
    assert not app.db.query("SELECT key FROM kv WHERE key GLOB 'recall:v1:*'")


@pytest.mark.parametrize("api", ["responses", "chat_completions"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["same307", "cross308", "limited", "disconnect"])
async def test_real_worker_sends_one_private_request_and_closes_its_transport(
    make_app, monkeypatch, caplog, api, stream, failure
):
    config = Config(
        model={
            "api": api,
            "base_url": "https://model.example.invalid/v1",
            "cache_layout": "classic",
            "max_retries": 2,
        },
        web={"enabled": True, "stream_responses": stream},
    )
    app = make_app(config=config)
    _setup(app)
    factory = models.OpenAIModels(config.model)
    app.model_factory = factory
    calls, clients = [], []

    async def respond(request):
        calls.append((request.url, json.loads(await request.aread())))
        if len(calls) != 1:
            pytest.fail("a private request was retransmitted")
        if failure == "disconnect":
            raise httpx2.ReadError("closed", request=request)
        if failure == "limited":
            return httpx2.Response(429, json={"error": {"message": NOTE}})
        target = "/replay" if failure == "same307" else "https://other.example.invalid/replay"
        return httpx2.Response(int(failure[-3:]), headers={"location": target})

    def client(**kwargs):
        obj = openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(respond), **kwargs)
        clients.append(obj)
        return obj

    monkeypatch.setattr(models, "DefaultAsyncHttpxClient", client)
    try:
        result = await Worker(app).run_once()
        [(url, payload)] = calls
        assert url.host == "model.example.invalid"
        assert url.path == ("/v1/responses" if api == "responses" else "/v1/chat/completions")
        assert str(payload).count(NOTE) == 1 and bool(payload.get("stream")) == stream
        assert len(clients) == 1 and clients[0].is_closed
        assert not clients[0].follow_redirects
        assert result.failure and NOTE not in result.failure.summary
        assert "R71" not in caplog.text
        assert result.failure.environmental == (failure in {"disconnect", "limited"})
        assert "R71" not in str(app.sessions.items("main"))
        assert not app.db.query("SELECT key FROM kv WHERE key GLOB 'recall:v1:*'")
        assert app.runs.recent()[0].requests == 0
        assert not app.live.response_drafts()
    finally:
        await factory.aclose()


@pytest.mark.parametrize("ending", ["reply", "approval", "cancel", "child_cancel"])
async def test_transport_cleanup_cannot_reopen_a_committed_run(make_app, monkeypatch, ending):
    output = (
        [function_call("shell", {"command": "sample"}, call_id="pending")]
        if ending == "approval"
        else [assistant_message("committed")]
    )
    model = ScriptedModel([output, [assistant_message("unexpected")]])
    app = make_app(model)
    install(app, Spy())
    _setup(app)

    closing = asyncio.Event()

    @asynccontextmanager
    async def close_fails(factory, name):
        yield model
        assert len(app.outbox.recent()) == 1
        if ending == "cancel":
            closing.set()
            await asyncio.Event().wait()
        if ending == "child_cancel":
            raise asyncio.CancelledError()
        raise RuntimeError("cleanup")

    monkeypatch.setattr(runner, "recall_model", close_fails)
    worker = Worker(app)
    expected = "awaiting_approval" if ending == "approval" else "completed"
    if ending == "cancel":
        task = asyncio.create_task(worker.run_once())
        await asyncio.wait_for(closing.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        result = await worker.run_once()
        assert result.failure is None and result.outcome.status == expected
    [run] = app.runs.recent()
    assert run.status == expected
    app.clock.advance(100)
    await worker.run_once()
    assert len(model.calls) == len(app.outbox.recent()) == 1
    assert bool(app.approvals.pending()) == (ending == "approval")
    assert app.inbox.counts()["done"] == 1
