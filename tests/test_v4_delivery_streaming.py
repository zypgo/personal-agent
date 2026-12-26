"""Real SDK streams with synthetic data, driven directly by one Worker."""

from __future__ import annotations

import asyncio

import pytest
from agents.testing import ScriptedModel, assistant_message

from helpers import owner_message
from personal_agent.config import Config
from personal_agent.core.worker import Worker


class _Bursts(ScriptedModel):
    def __init__(self, count: int):
        self.first = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = asyncio.Event()
        self.count = count
        self.answer = "first " + "a" * count + " end"
        super().__init__([[assistant_message(self.answer)]])

    async def stream_response(self, *args, **kwargs):
        try:
            async for event in super().stream_response(*args, **kwargs):
                if event.type != "response.output_text.delta":
                    yield event
                    continue
                yield event.model_copy(update={"delta": "first "})
                self.first.set()
                await self.release.wait()
                for _ in range(self.count):
                    yield event.model_copy(update={"delta": "a"})
                yield event.model_copy(update={"delta": " end"})
        finally:
            self.closed.set()


async def _start(make_app, monkeypatch, count=1):
    model = _Bursts(count)
    app = make_app(model, config=Config(web={"enabled": True, "stream_responses": True}))
    event_id = app.inbox.add(owner_message("test", source="web")).id
    publish = app.live.response_text
    frames = []
    first = asyncio.Event()

    def record(*args, **kwargs):
        publish(*args, **kwargs)
        frames.append(app.live.response_drafts()[0]["text"])
        first.set()

    monkeypatch.setattr(app.live, "response_text", record)
    task = asyncio.create_task(Worker(app).run_once())
    await asyncio.wait_for(first.wait(), 3)
    assert frames == ["first "]
    return app, event_id, model, frames, task


@pytest.mark.parametrize("invalidate", ["clear", "lease", "revoke"])
async def test_no_more_preview_after_invalidation(make_app, monkeypatch, invalidate):
    app, event_id, model, frames, task = await _start(make_app, monkeypatch)
    try:
        if invalidate == "clear":
            app.sessions.clear("main")
        elif invalidate == "revoke":
            app.db.execute(
                "UPDATE principals SET authz_version=authz_version+1 WHERE id=?",
                (app.space_owner_id,),
            )
        else:
            app.db.execute("UPDATE events SET lease_owner='other' WHERE id=?", (event_id,))
        drafts = app.live.response_drafts()
    finally:
        model.release.set()
        result = await asyncio.wait_for(task, 3)
    assert not drafts
    assert frames == ["first "]
    assert not app.live.response_drafts() and not app.outbox.recent()
    assert model.closed.is_set()
    if invalidate == "lease":
        assert result.batch.lost and app.inbox.get(event_id)["lease_owner"] == "other"
    else:
        assert app.inbox.get(event_id)["status"] == "done"


async def test_thousand_deltas_publish_in_bounded_batches(make_app, monkeypatch):
    app, _, model, frames, task = await _start(make_app, monkeypatch, count=1000)
    reads = 0

    def count(sql):
        nonlocal reads
        if sql.lstrip().startswith("SELECT"):
            reads += 1

    app.db._conn.set_trace_callback(count)
    try:
        model.release.set()
        result = await asyncio.wait_for(task, 4)
    finally:
        app.db._conn.set_trace_callback(None)
    assert result.outcome.final_text == model.answer == frames[-1]
    assert len([m for m in app.outbox.recent() if m.text == model.answer]) == 1
    assert not app.live.response_drafts() and model.closed.is_set()
    print(f"1000 deltas: {len(frames)} preview updates, {reads} reads after first text")
    assert 2 <= len(frames) < 30
    assert 0 < reads < 350


@pytest.mark.parametrize("invalidate", ["none", "clear", "lost", "cancel"])
async def test_timer_checks_permissions_before_flushing_stalled_output(
    make_app, monkeypatch, invalidate
):
    class _Pause(_Bursts):
        async def stream_response(self, *args, **kwargs):
            try:
                async for event in ScriptedModel.stream_response(self, *args, **kwargs):
                    if event.type != "response.output_text.delta":
                        yield event
                        continue
                    yield event.model_copy(update={"delta": "first "})
                    yield event.model_copy(update={"delta": "a"})
                    await self.release.wait()
                    yield event.model_copy(update={"delta": " end"})
            finally:
                self.closed.set()

    from personal_agent.harness import streaming

    model = _Pause(1)
    app = make_app(model, config=Config(web={"enabled": True, "stream_responses": True}))
    event_id = app.inbox.add(owner_message("test", source="web")).id
    buffered = asyncio.Event()
    published = asyncio.Event()
    writes = []
    original_delta = streaming._Preview.delta
    publish = app.live.response_text

    def delta(self, text):
        original_delta(self, text)
        if text == "a" and self.timer is not None:
            buffered.set()

    def record(run_id, text, **kwargs):
        publish(run_id, text, **kwargs)
        writes.append(text)
        if text == "a":
            published.set()

    monkeypatch.setattr(streaming._Preview, "delta", delta)
    monkeypatch.setattr(app.live, "response_text", record)
    task = asyncio.create_task(Worker(app).run_once())
    try:
        await asyncio.wait_for(buffered.wait(), 2)
        assert writes == ["first "]
        if invalidate == "none":
            await asyncio.wait_for(published.wait(), 2)
            assert app.live.response_drafts()[0]["text"] == "first a"
            model.release.set()
            outcome = await asyncio.wait_for(task, 2)
            assert outcome.outcome.final_text == model.answer
        elif invalidate == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert app.inbox.get(event_id)["status"] == "pending"
        else:
            if invalidate == "clear":
                app.sessions.clear("main")
            else:
                app.db.execute("UPDATE events SET lease_owner='new' WHERE id=?", (event_id,))
            outcome = await asyncio.wait_for(task, 2)
            if invalidate == "clear":
                assert outcome.outcome.status == "cancelled"
                assert app.inbox.get(event_id)["status"] == "done"
            else:
                assert outcome.batch.lost and app.inbox.get(event_id)["lease_owner"] == "new"
        assert model.closed.is_set() and not app.live.response_drafts()
        if invalidate != "none":
            assert writes == ["first "] and not app.outbox.recent()
    finally:
        model.release.set()
        if not task.done():
            await asyncio.wait_for(task, 2)
