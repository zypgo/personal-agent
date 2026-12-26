"""Authenticated SSE, actual Web inbox leases, accounting and delivered receipt projections.

实际 Web 入队、租约、计费与已送达回复在个人事件流中的投影。
"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing, asynccontextmanager

import pytest
from starlette.requests import Request

from personal_agent.channels.ingress import Ingress
from personal_agent.channels.web.api import WebApi, sse
from personal_agent.core.sessions import DEFAULT_SESSION
from personal_agent.harness.recall import recall_for
from personal_agent.harness.runctx import Origin, RunContext
from test_v4_identity import MCP, QUERY, WRITE, create, error, ok, post, pref, ref, send_current
from test_v4_identity import owner as owner

QUESTION = "上次周报按什么口径？"
NOTE = "周报口径按地区"
ANSWER = "采用地区口径"


@asynccontextmanager
async def stream(site, *, token=None, after=None):
    app = site.app
    api = WebApi(app, Ingress(app), stop=site.stop, secure=False, assets=({}, "synthetic"))

    async def receive():
        await asyncio.sleep(10)
        return {"type": "http.disconnect"}

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/stream",
            "query_string": b"",
            "headers": [(b"cookie", f"pa_session={token or site.token()}".encode())],
        },
        receive,
    )
    last = app.transcript.last_id() if after is None else after
    async with aclosing(api._events(request, api._need(request), after=last)) as events:
        assert await anext(events) == b"retry: 3000\n\n"
        hello = await anext(events)
        assert b"event: hello" in hello and b"mcp_progress" not in hello
        yield events


async def frame(events):
    return await asyncio.wait_for(anext(events), timeout=1)


def run(site, *, ask=True):
    if ask:
        ok(send_current(site, QUESTION))
    app = site.app
    key = DEFAULT_SESSION
    batch = app.inbox.claim("synthetic", session_key=key)
    assert batch
    run_id = app.runs.start(
        session_key=key, trigger="message", profile="full", model="scripted", event_ids=batch.ids
    )
    return RunContext(
        app,
        run_id,
        key,
        "full",
        Origin("web"),
        principal_id=app.space_owner_id,
        session_generation=app.sessions.generation(key),
        event_ids=tuple(batch.ids),
        lease=batch,
        **app.actor_snapshot(app.space_owner_id),
    )


def charge_and_deliver(ctx, *, delivered=True):
    app = ctx.app
    memory = recall_for(ctx, ctx.lease)
    assert memory is not None
    part = memory.prepare(max_tokens=400)
    assert part and NOTE in part.text and part.confirm()
    app.runs.add_usage(ctx.run_id, source="agent", input_tokens=50, output_tokens=5)
    part.sent()
    app.runs.finish(ctx.run_id, "completed", final_text=ANSWER)
    mid = app.outbox.enqueue(
        session_key=ctx.session_key,
        channel="web",
        text=ANSWER,
        kind="message",
        run_id=ctx.run_id,
        dedupe_key=f"run:{ctx.run_id}:final",
        extra={"interactive": True, "final_response": True, **ctx.authority()},
    )
    (message,) = app.outbox.claim_due(channels={"web"})
    assert message.id == mid
    if delivered:
        app.outbox.mark_sent(mid)
    turn = app.transcript.add_out(message)
    assert turn
    return turn


async def test_event_progress_is_numeric_ephemeral_and_bound_to_a_single_browser(owner):
    ctx = run(owner)
    live = owner.app.live
    second = owner.app.web_auth.create_session(owner.app.space_owner_id).token
    async with stream(owner) as one, stream(owner, token=second) as two:
        live.mcp_progress(ctx.run_id, "private-key", 2, 5)
        assert await frame(one) == sse("mcp_progress", {"progress": 2, "total": 5})
        assert await frame(two) == sse("mcp_progress", {})
        live.mcp_progress(ctx.run_id, "another-call", 1)
        assert await frame(one) == sse("mcp_progress", {})
        live.mcp_progress_end(ctx.run_id, "another-call")
        assert await frame(one) == sse("mcp_progress", {"progress": 2, "total": 5})
        live.mcp_progress_end(ctx.run_id, "private-key")
        assert await frame(one) == sse("mcp_progress", {})
    live.mcp_progress(ctx.run_id, "ongoing", 6, 6)
    async with stream(owner) as reconnected:
        live.publish({"type": "activity", "working": True, "tool": "mcp__private-name"})
        assert await frame(reconnected) == sse("activity", {"working": True, "tool": "mcp"})
        live.mcp_progress_end(ctx.run_id, "ongoing")
        assert await frame(reconnected) == sse("mcp_progress", {})


async def test_new_conversation_invalidates_old_links_and_progress_on_the_existing_stream(owner):
    ctx = run(owner)
    app = owner.app
    async with stream(owner) as events:
        app.live.mcp_progress(ctx.run_id, "call", 0)
        assert await frame(events) == sse("mcp_progress", {"progress": 0})
        app.sessions.clear(DEFAULT_SESSION)
        app.live.publish({"type": "mcp_progress", "text": "private-data", "progress": 999})
        assert await frame(events) == sse("memory_invalidated", {})
        assert await frame(events) == sse("mcp_progress", {})
        app.web_auth.revoke_token(owner.token())
        app.live.mcp_progress_end(ctx.run_id, "call")
        assert await frame(events) == sse("signout", {})
        with pytest.raises(StopAsyncIteration):
            await anext(events)


@pytest.mark.parametrize(
    "change", ["source", "lease", "mixed", "missing", "done", "principal", "generation", "profile"]
)
async def test_progress_requires_an_entire_current_web_run(owner, change):
    ctx = run(owner)
    app = owner.app
    async with stream(owner) as events:
        if change == "source":
            app.db.execute("UPDATE events SET source='other'")
        elif change == "lease":
            app.db.execute("UPDATE events SET lease_expires_at=0")
        elif change == "mixed":
            app.db.execute("UPDATE runs SET event_ids=?", (json.dumps([*ctx.event_ids, 999]),))
        elif change == "missing":
            app.db.execute("UPDATE runs SET event_ids='[]'")
        elif change == "done":
            app.runs.finish(ctx.run_id, "completed")
        elif change == "profile":
            app.db.execute("UPDATE runs SET profile='isolated'")
        else:
            payload = owner.events()[0]["payload"]
            if change == "generation":
                payload["session_generation"] = False
            else:
                payload["principal_id"] = "other"
            app.db.execute("UPDATE events SET payload=?", (json.dumps(payload),))
        app.live.mcp_progress(ctx.run_id, "call", 1, 4)
        assert await frame(events) == sse("mcp_progress", {})


async def test_final_reply_has_only_a_count_and_detail_never_reuses_a_new_revision(owner):
    note = create(owner, title="口径记录", text=NOTE)
    ok(pref(owner))
    ctx = run(owner)
    async with stream(owner) as events:
        turn = charge_and_deliver(ctx)
        result = await frame(events)
        expected = {**turn.to_json(), "memory_receipt": {"count": 1}}
        assert result == sse("turn", expected, turn.id)
    inbound, outbound = ok(owner.client.get("/api/history"))["turns"]
    assert outbound == expected and "memory_receipt" not in inbound
    query = dict(action="receipt", turn_id=turn.id)
    receipt = ok(post(owner, QUERY, query))
    (item,) = receipt["items"]
    assert receipt["count"] == 1 and item["status"] == "current"
    assert ref(item) == ref(note) and item["line_start"] == item["line_end"] == 1
    assert NOTE not in repr(receipt) and note["title"] not in repr(receipt)
    error(post(owner, QUERY, dict(query, turn_id=inbound["id"])), 404, "not_found")
    source = create(
        owner, title="核验回复", text=ANSWER, source={"turn_id": turn.id}, request_id="answer"
    )
    assert source["source"] == {"kind": "chat", "turn_id": turn.id}
    ok(
        post(
            owner,
            WRITE,
            dict(
                action="correct",
                **ref(note),
                line_start=1,
                line_end=1,
                expected=NOTE,
                replacement="周报口径按产品线",
            ),
        )
    )
    assert ok(post(owner, QUERY, query)) == {
        "count": 1,
        "items": [{"status": "updated", "reason": item["reason"]}],
    }
    assert ok(owner.client.get("/api/history"))["turns"][-1] == expected
    owner.app.db.execute("DELETE FROM usage_events WHERE run_id=?", (ctx.run_id,))
    error(post(owner, QUERY, query), 404, "not_found")
    assert "memory_receipt" not in ok(owner.client.get("/api/history"))["turns"][-1]


def test_unsent_response_and_draft_do_not_count_as_recall(owner):
    create(owner, title="口径记录", text=NOTE)
    ok(pref(owner))
    ctx = run(owner)
    turn = charge_and_deliver(ctx, delivered=False)
    error(post(owner, QUERY, dict(action="receipt", turn_id=turn.id)), 404, "not_found")
    assert "memory_receipt" not in ok(owner.client.get("/api/history"))["turns"][-1]


@pytest.mark.parametrize(
    "change", ["duplicate", "reclaimed", "wrong-client", "mixed-owners", "settled"]
)
async def test_progress_also_requires_one_unambiguous_message_lease(owner, change):
    ok(owner.send("上条消息"))
    ctx = run(owner)
    assert len(ctx.event_ids) == 2
    db = owner.app.db
    sql = {
        "duplicate": "UPDATE runs SET event_ids=json_array(json_extract(event_ids,'$[0]'),json_extract(event_ids,'$[0]'))",
        "reclaimed": "UPDATE events SET attempts=2",
        "wrong-client": "UPDATE events SET external_id='other' WHERE id=(SELECT min(id) FROM events)",
        "mixed-owners": "UPDATE events SET lease_owner='other' WHERE id=(SELECT max(id) FROM events)",
        "settled": "UPDATE events SET done_at=1",
    }[change]
    db.execute(sql)
    async with stream(owner) as events:
        owner.app.live.mcp_progress(ctx.run_id, "call", 1)
        assert await frame(events) == sse("mcp_progress", {})


@pytest.mark.parametrize(
    "bad",
    [
        {"progress": True},
        {"progress": -1},
        {"progress": float("inf")},
        {"progress": float("nan")},
        {"progress": 1, "total": 0},
        {"progress": 1, "total": True},
        {"progress": 2, "total": 1},
        {"progress": 1, "name": "private-identifier"},
        {"progress": "1"},
    ],
)
async def test_bad_live_values_never_leave_the_server(owner, monkeypatch, bad):
    ctx = run(owner)
    live = owner.app.live
    monkeypatch.setattr(live, "mcp_progress_snapshot", lambda _: bad)
    async with stream(owner) as events:
        live.mcp_progress(ctx.run_id, "call", 1, 4)
        assert await frame(events) == sse("mcp_progress", {})


@pytest.mark.parametrize(
    "change",
    ["extra", "bool", "too-many", "type", "empty", "wrong", "inconsistent", "stale", "throw"],
)
def test_passive_diagnostics_rejects_unknown_or_inconsistent_data(owner, monkeypatch, change):
    data = owner.app.mcp.diagnostics(profile="full")
    calls = []

    def diagnostic(*, profile):
        calls.append(profile)
        if change == "throw":
            raise RuntimeError("private-identifier")
        if change == "extra":
            data["tools"] = ["private-identifier"]
        elif change == "bool":
            data["counts"]["unchecked"] = True
        elif change == "too-many":
            data["counts"]["configured"] = 1000
        elif change == "type":
            data["capabilities"]["tools"] = 1
        elif change == "empty":
            data["capabilities"]["tools"] = True
        elif change == "wrong":
            data["status"] = "private-identifier"
        elif change == "inconsistent":
            data["status"] = "available"
        elif change == "stale":
            data["counts"].update(configured=1, stale=1)
            data["status"] = "stale"
            data["capabilities"]["tools"] = True
        return data

    monkeypatch.setattr(owner.app.mcp, "diagnostics", diagnostic)
    error(owner.client.get(MCP), 502, "unavailable")
    assert calls == ["full"]


def test_diagnostics_priority_and_revocation_after_projection(owner, monkeypatch):
    data = owner.app.mcp.diagnostics()
    data["counts"].update(configured=3, review=1, login=1, available=1)
    data["status"] = "review"
    data["capabilities"]["tools"] = True
    monkeypatch.setattr(owner.app.mcp, "diagnostics", lambda *, profile: data)
    assert ok(owner.client.get(MCP)) == data

    def revoked(*, profile):
        owner.app.web_auth.revoke_token(owner.token())
        return data

    monkeypatch.setattr(owner.app.mcp, "diagnostics", revoked)
    error(owner.client.get(MCP), 401, "not_signed_in")


async def test_new_and_reconnected_streams_drop_stale_previews(owner):
    ctx = run(owner)
    live = owner.app.live
    async with stream(owner) as events:
        live.response_started(ctx.run_id, authorize=ctx.require_authorized)
        live.response_text(ctx.run_id, "old preview", complete=True)
        preview = await frame(events)
        assert b"old preview" in preview
        owner.app.sessions.clear(DEFAULT_SESSION)
        live.publish({"type": "drafts"})
        assert await frame(events) == sse("memory_invalidated", {})
        assert await frame(events) == sse("drafts", {"drafts": []})
    live.response_started(ctx.run_id, authorize=ctx.require_authorized)
    live.response_text(ctx.run_id, "old preview", complete=True)
    async with stream(owner):
        assert live.response_drafts() == []


@pytest.mark.parametrize("reset_first", [False, True])
async def test_receipt_survives_compaction_and_reconnect_only_in_the_same_generation(
    owner, reset_first
):
    app = owner.app
    if reset_first:
        app.sessions.clear(DEFAULT_SESSION)
    create(owner, title="口径记录", text=NOTE)
    ok(pref(owner))
    ctx = run(owner)
    turn = charge_and_deliver(ctx)
    read = {"action": "receipt", "turn_id": turn.id}
    assert bool(ctx.session_generation) is reset_first
    assert ok(post(owner, QUERY, read))["count"] == 1
    (row,) = app.sessions.append(DEFAULT_SESSION, [{"role": "user", "content": "合成消息"}])
    app.sessions.add_compaction(DEFAULT_SESSION, "合成摘要", row)
    assert app.sessions.generation(DEFAULT_SESSION) == ctx.session_generation
    assert ok(post(owner, QUERY, read))["count"] == 1
    async with stream(owner, after=turn.id - 1) as reconnect:
        app.live.publish({"type": "wake"})
        assert await frame(reconnect) == sse(
            "turn", {**turn.to_json(), "memory_receipt": {"count": 1}}, turn.id
        )
        app.sessions.clear(DEFAULT_SESSION)
        app.live.publish({"type": "wake"})
        assert await frame(reconnect) == sse("memory_invalidated", {})
    error(post(owner, QUERY, read), 404, "not_found")
    assert "memory_receipt" not in ok(owner.client.get("/api/history"))["turns"][-1]
    async with stream(owner, after=turn.id - 1) as reconnect:
        app.live.publish({"type": "wake"})
        assert await frame(reconnect) == sse("turn", turn.to_json(), turn.id)


@pytest.mark.parametrize("invalid", [None, False, "0", -1, 0.0, 1])
def test_history_drops_a_receipt_with_no_provable_current_generation(owner, invalid):
    create(owner, title="口径记录", text=NOTE)
    ok(pref(owner))
    ctx = run(owner)
    turn = charge_and_deliver(ctx)
    assert ctx.session_generation == 0
    db = owner.app.db
    key = "recall:v1:" + ctx.run_id
    value = json.loads(db.kv_get(key))
    if invalid is None:
        del value["generation"]
    else:
        value["generation"] = invalid
    db.kv_set(key, json.dumps(value), now=owner.app.clock.now())
    error(post(owner, QUERY, {"action": "receipt", "turn_id": turn.id}), 404, "not_found")
    assert "memory_receipt" not in ok(owner.client.get("/api/history"))["turns"][-1]


@pytest.mark.parametrize("endpoint", ["detail", "history"])
def test_reset_during_projection_never_sends_obsolete_evidence(owner, monkeypatch, endpoint):
    from personal_agent.harness import recall

    create(owner, title="口径记录", text=NOTE)
    ok(pref(owner))
    ctx = run(owner)
    turn = charge_and_deliver(ctx)
    original = recall.receipts_for

    def race(*args, **kwargs):
        receipt = original(*args, **kwargs)
        assert turn.id in receipt
        owner.app.sessions.clear(DEFAULT_SESSION)
        return receipt

    monkeypatch.setattr(recall, "receipts_for", race)
    if endpoint == "history":
        assert "memory_receipt" not in ok(owner.client.get("/api/history"))["turns"][-1]
    else:
        error(post(owner, QUERY, {"action": "receipt", "turn_id": turn.id}), 404, "not_found")


async def test_untrusted_transcript_metadata_cannot_publish_a_receipt_or_progress(owner):
    visible = {"client_request_id": "fixture-01"}
    forged = {
        **visible,
        "web_session_id": 123,
        "session_generation": 100,
        "skip_memory": True,
        "memory_version": 1,
        "recall_version": 1,
        "memory_receipt": {"count": 1},
        "mcp_progress": {"progress": 3},
    }
    async with stream(owner) as events:
        turn = owner.app.transcript.add_in("web", "普通消息", meta=forged)
        expected = {**turn.to_json(), "meta": visible}
        assert await frame(events) == sse("turn", expected, turn.id)
    assert ok(owner.client.get("/api/history"))["turns"] == [expected]
    assert turn.meta == forged
