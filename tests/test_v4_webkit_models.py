"""Real SDK requests through an in-memory HTTP transport only."""

from __future__ import annotations

import asyncio
import json

import httpx2
import openai
import pytest
from agents import Agent, RunConfig, RunHooks, Runner
from agents.testing import ScriptedModel, assistant_message, function_call
from agents.tool import function_tool

from personal_agent.config import ModelConfig
from personal_agent.harness import layers, models
from personal_agent.harness.errors import ModelUnavailable
from test_v4_webkit_layout import Recall, request


class Hooks(RunHooks):
    def __init__(self, layout):
        self.layout = layout

    async def on_llm_start(self, context, agent, system_prompt, input_items):
        self.layout.confirm_input(input_items)

    async def on_llm_end(self, context, agent, response):
        self.layout.request_succeeded()


async def drive(agent, stream, layout, data, sdk):
    kwargs = {
        "run_config": RunConfig(
            tracing_disabled=True,
            trace_include_sensitive_data=False,
            call_model_input_filter=layout,
        ),
        "context": data.context,
        "session": sdk,
        "hooks": Hooks(layout),
    }
    try:
        if stream:
            result = Runner.run_streamed(agent, [], **kwargs)
            async for _ in result.stream_events():
                pass
        else:
            result = await Runner.run(agent, [], **kwargs)
        return result
    finally:
        layout.discard_pending()


@pytest.fixture
def synthetic_endpoint(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-model-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)


@pytest.mark.parametrize("api", ["responses", "chat_completions"])
@pytest.mark.parametrize("endpoint", [None, "https://gateway.example.invalid/v1"])
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("status", ["network", 429, 307, 308, "cross307", "cross308"])
async def test_private_request_never_retries_or_follows_redirects(
    monkeypatch, synthetic_endpoint, api, endpoint, stream, status, db, clock
):
    recall = Recall()
    layout, data, sdk = await request(db, clock, recall=recall)
    calls = []
    clients = []
    cfg = ModelConfig(api=api, base_url=endpoint, timeout_s=60, max_retries=2)
    factory = models.OpenAIModels(cfg)
    original = factory.client
    shared_retries = original.max_retries
    http = openai.DefaultAsyncHttpxClient

    async def respond(request):
        calls.append((request.url, json.loads(await request.aread())))
        if status == "network":
            raise httpx2.ReadError("synthetic connection interruption", request=request)
        if status == 429:
            return httpx2.Response(429, json={"error": {"message": "synthetic limit"}})
        dest = "https://another.example.invalid/replay" if isinstance(status, str) else "/replay"
        return httpx2.Response(int(str(status)[-3:]), headers={"location": dest})

    def client(**kwargs):
        obj = http(transport=httpx2.MockTransport(respond), **kwargs)
        clients.append(obj)
        return obj

    try:
        monkeypatch.setattr(models, "DefaultAsyncHttpxClient", client)
        async with models.recall_model(factory, cfg.main) as model:
            assert model is not None
            settings = models.model_settings(cfg, recall=True)
            assert settings.retry.max_retries == 0
            assert models.model_settings(cfg).retry.max_retries == 2
            assert clients and not clients[0].follow_redirects
            assert not clients[0].is_closed
            agent = Agent(name="fixture", model=model, model_settings=settings)
            with pytest.raises(openai.APIError):
                await drive(agent, stream, layout, data, sdk)
        assert len(calls) == 1
        url, body = calls[0]
        assert url.host == ("gateway.example.invalid" if endpoint else "api.openai.com")
        assert url.path == ("/v1/responses" if api == "responses" else "/v1/chat/completions")
        assert "sample-fragment" in json.dumps(body)
        assert recall.confirmations == 1 and recall.receipts == 0
        assert layout._confirmed is None and layout._pending is None
        assert "sample-fragment" not in str(sdk.store.transcript("s"))
        assert bool(body.get("stream")) == stream
        assert len(clients) == 1 and clients[0].is_closed
        assert factory.client is original and not original.is_closed()
        assert original.max_retries == shared_retries
    finally:
        await factory.aclose()


async def test_unknown_factory_never_instantiates_or_fetches():
    def unknown(_):
        pytest.fail("custom model initialized for recall")

    async with models.recall_model(unknown, "unknown") as model:
        assert model is None


@pytest.mark.parametrize("exit_mode", ["cancel", "setup", "normal"])
async def test_own_transport_closed_on_every_exit(monkeypatch, synthetic_endpoint, exit_mode):
    clients = []

    def observe(**kwargs):
        http = openai.DefaultAsyncHttpxClient(**kwargs)
        clients.append(http)
        return http

    monkeypatch.setattr(models, "DefaultAsyncHttpxClient", observe)
    if exit_mode == "setup":
        monkeypatch.delenv("OPENAI_API_KEY")
    factory = models.OpenAIModels(ModelConfig())

    async def enter():
        async with models.recall_model(factory, "fixture") as model:
            assert model is not None
            if exit_mode == "cancel":
                raise asyncio.CancelledError

    if exit_mode == "normal":
        await enter()
    else:
        with pytest.raises(asyncio.CancelledError if exit_mode == "cancel" else ModelUnavailable):
            await enter()
    assert all(http.is_closed for http in clients)
    assert factory._client is None


@function_tool
def synthetic_echo() -> str:
    """Return a synthetic tool result."""
    return "tool-only"


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("mode", [layers.CLASSIC, layers.LAYERED])
async def test_actual_sdk_two_steps_send_once_per_request_and_never_persist(
    db, clock, stream, mode
):
    recall = Recall()
    layout, data, sdk = await request(db, clock, mode=mode, recall=recall)
    model = ScriptedModel(
        [
            [function_call("synthetic_echo", {}, call_id="fixture-call")],
            [assistant_message("done")],
        ]
    )
    agent = Agent(name="fixture", model=model, instructions="fixed", tools=[synthetic_echo])
    result = await drive(agent, stream, layout, data, sdk)
    assert result.final_output == "done"
    assert len(model.calls) == recall.confirmations == recall.receipts == 2
    for c in model.calls:
        assert str(c.input).count("sample-fragment") == 1
        if mode == layers.LAYERED:
            assert c.input[:2] == layers.layered_items(layout.prompt, "12h")
    assert "tool-only" in str(model.calls[1].input)
    assert "sample-fragment" not in str(result.input)
    assert "sample-fragment" not in str(sdk.store.transcript("s"))
    assert "sample-fragment" not in str(layout.watch._sessions)
    assert "sample-fragment" not in str(layout.history.rows)


@pytest.mark.parametrize("stream", [True, False])
async def test_actual_sdk_revalidates_before_sending(db, clock, stream):
    recall = Recall()
    recall.valid = False
    layout, data, sdk = await request(db, clock, recall=recall)
    model = ScriptedModel([[assistant_message("clean")]])
    result = await drive(Agent(name="fixture", model=model), stream, layout, data, sdk)
    assert result.final_output == "clean"
    assert recall.confirmations == 1 and recall.receipts == 0
    assert "sample-fragment" not in str(model.calls[0].input)
    assert model.calls[0].input == data.model_data.input


@pytest.mark.parametrize("stream", [True, False])
async def test_actual_sdk_known_small_window_blocks_before_model(db, clock, stream):
    recall = Recall()
    layout, data, sdk = await request(db, clock, recall=recall, limit=5)
    model = ScriptedModel([[assistant_message("unexpected")]])
    with pytest.raises(layers.ContextTooLarge):
        await drive(Agent(name="fixture", model=model), stream, layout, data, sdk)
    assert not model.calls and not recall.budgets and not recall.receipts


@function_tool
def large_result() -> str:
    """Return a large, harmless synthetic output."""
    return "BEGIN-PROOF " + ("evidence " * 1400) + " END-PROOF"


@function_tool(needs_approval=True)
def approval_only() -> str:
    """Pause for a decision."""
    pytest.fail("approval-only fixture was executed")


@pytest.mark.parametrize("stream", [True, False])
async def test_sdk_long_turn_keeps_the_latest_exchange_and_can_retrieve_the_earlier_result(
    db, clock, stream
):
    from personal_agent.tools.tool_history import search_tool_history_tool

    layout, data, sdk = await request(db, clock, soft=1800)
    model = ScriptedModel(
        [
            [function_call("large_result", {}, call_id="first")],
            [function_call("synthetic_echo", {}, call_id="second")],
            [assistant_message("done")],
        ]
    )
    agent = Agent(
        name="fixture",
        model=model,
        instructions="fixed",
        tools=[large_result, synthetic_echo, search_tool_history_tool],
    )
    await drive(agent, stream, layout, data, sdk)
    assert len(model.calls) == 3
    first_seen = [i for i in model.calls[1].input if i.get("type") == "function_call_output"]
    assert len(first_seen) == 1 and first_seen[0]["output"].endswith(" END-PROOF")
    final = [i for i in model.calls[2].input if i.get("type") == "function_call_output"]
    assert [i["call_id"] for i in final] == ["first", "second"]
    stored = [
        r for r in sdk.store.transcript("s") if r["item"].get("type") == "function_call_output"
    ]
    assert len(stored) == 2
    assert f"result_id={stored[0]['id']}, offset=0" in final[0]["output"]
    assert "source_state=partial" in final[0]["output"] and "END-PROOF" not in final[0]["output"]
    assert final[1]["output"] == "tool-only"
    assert stored[0]["item"]["output"] == first_seen[0]["output"]


@pytest.mark.parametrize("stream", [True, False])
async def test_sdk_approval_checkpoint_and_original_input_contain_no_material(db, clock, stream):
    recall = Recall()
    layout, data, sdk = await request(db, clock, mode=layers.LAYERED, recall=recall)
    model = ScriptedModel([[function_call("approval_only", {}, call_id="pause")]])
    result = await drive(
        Agent(name="fixture", model=model, tools=[approval_only]), stream, layout, data, sdk
    )
    assert result.interruptions
    saved = result.to_state().to_string(context_serializer=lambda c: {"run_id": c.run_id})
    assert recall.confirmations == 1 and recall.receipts == 1
    assert "sample-fragment" in str(model.calls[0].input)
    assert "sample-fragment" not in saved and "sample-fragment" not in str(result.input)
    assert "sample-fragment" not in str(sdk.store.transcript("s"))
    assert layout._material is None and layout._confirmed is None and layout._pending is None


@pytest.mark.parametrize("change", ["retained", "disabled", "unrelated400", "unknown_model"])
async def test_real_worker_rechecks_after_breakpoint_refusal_without_rescanning(
    make_app, monkeypatch, change, caplog
):
    from fake_openai import USAGE, say
    from personal_agent.config import Config, WebConfig
    from personal_agent.core.events import Kind, NewEvent
    from personal_agent.core.worker import Worker
    from personal_agent.harness.recall import RecallPart
    from personal_agent.memory.manager import MemoryManager

    config = Config(
        model=ModelConfig(base_url="https://model.example.invalid/v1", cache_layout="layered"),
        web=WebConfig(enabled=True, stream_responses=False),
    )
    fallback = ScriptedModel([[assistant_message("done")]])
    app = make_app(fallback, config=config)
    owner = app.space_owner_id
    authority = app.actor_snapshot(owner)
    manager = MemoryManager(app, principal_id=owner, guard=lambda: None, **authority)
    marker = "周报口径按产品线，样本白帆"
    manager.create(title="口径记录", text=marker, request_id="request-sample")
    pref = manager.set_preference(enabled=True, version=0)
    device = app.web_auth.create_session(owner).session
    app.inbox.add(
        NewEvent(
            source="web",
            kind=Kind.MESSAGE,
            session_key="main",
            external_id=f"web:{owner}:request-synthetic",
            payload={
                "principal_id": owner,
                **authority,
                "text": "上次周报按什么口径？",
                "recipient": None,
                "web_session_id": device.id,
                "session_generation": 0,
                "client_request_id": "request-synthetic",
                "recall_version": pref.version,
                "skip_memory": False,
            },
        )
    )
    calls = []
    receipts = []
    scans = []
    orig_sent = RecallPart.sent
    orig_lookup = MemoryManager.candidates

    def sent(self):
        receipts.append(len(calls))
        orig_sent(self)

    def lookup(self, **kwargs):
        scans.append(True)
        return orig_lookup(self, **kwargs)

    monkeypatch.setattr(RecallPart, "sent", sent)
    monkeypatch.setattr(MemoryManager, "candidates", lookup)

    async def respond(request):
        body = json.loads(await request.aread())
        calls.append(json.dumps(body, ensure_ascii=False))
        if len(calls) == 1:
            if change == "disabled":
                manager.set_preference(enabled=False, version=pref.version)
            error = {"message": "prompt_cache_breakpoint is not supported on this model"}
            if change == "unrelated400":
                error = {"message": "invalid image", "echo": "prompt_cache_breakpoint"}
            return httpx2.Response(400, json={"error": error})
        return httpx2.Response(
            200,
            json={
                "id": "resp_fixture",
                "object": "response",
                "created_at": 1800000000,
                "model": body["model"],
                "status": "completed",
                "output": say("done"),
                "usage": USAGE,
            },
        )

    transport = httpx2.MockTransport(respond)
    clients = []

    def client(**kwargs):
        obj = openai.DefaultAsyncHttpxClient(transport=transport, **kwargs)
        clients.append(obj)
        return obj

    monkeypatch.setattr(models, "DefaultAsyncHttpxClient", client)

    def reject_shared_client(_):
        pytest.fail("a recall request reached the ordinary model client")

    monkeypatch.setattr(models.OpenAIModels, "client", property(reject_shared_client))
    if change != "unknown_model":
        app.model_factory = models.OpenAIModels(config.model)
    with caplog.at_level("INFO"):
        step = await Worker(app).run_once()
    assert marker not in str(app.sessions.transcript("main")) and marker not in caplog.text
    assert marker not in str(app.cache_watch._sessions)
    if change == "unknown_model":
        assert not calls and not clients and not scans and not receipts
        assert len(fallback.calls) == 1 and marker not in str(fallback.calls[0].input)
        assert "retry_control_unverified" in caplog.text
        await transport.aclose()
        return
    assert len(clients) == 1 and clients[0].is_closed
    assert scans == [True]
    assert calls[0].count(marker) == 1 and "prompt_cache_breakpoint" in calls[0]
    if change == "unrelated400":
        assert len(calls) == 1 and not receipts and step.failure
    else:
        assert step.outcome.final_text == "done"
        assert app.runs.get(step.outcome.run_id).requests == 1
        assert len(calls) == 2 and "prompt_cache_breakpoint" not in calls[1]
        assert calls[1].count(marker) == (1 if change == "retained" else 0)
        assert receipts == ([2] if change == "retained" else [])
