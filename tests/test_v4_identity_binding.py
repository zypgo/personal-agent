"""Tabs pin a browser login and space without exposing a credential.

每个页面固定首次核准的浏览器登录和空间，校验标记不能作为登录凭据。
"""

from __future__ import annotations

import re

import pytest

from personal_agent.core.sessions import DEFAULT_SESSION
from test_v4_identity import BASE, CREATE, MCP, QUERY, WRITE, error, ok, pref
from test_v4_identity import other as other
from test_v4_identity import owner as owner

ME = "/api/v3/me"
SESSION = "/api/session"


def page(site, space=None):
    params = {"space": space} if space else {}
    me = ok(site.client.get(ME, params=params))
    session = ok(site.client.get(SESSION, params=params))
    for key in ("page_context", "chat_generation"):
        assert re.fullmatch("[0-9a-f]{32}", me[key])
        assert me[key] == session[key] and me[key] != site.token()
    assert me["space_id"] == session["space_id"]
    return {"space": me["space_id"], "page_context": me["page_context"]}, me["chat_generation"]


def test_new_memory_rejects_an_implicit_or_unbound_space_even_when_paired(owner):
    for params in ({}, {"space": owner.app.space_id}):
        error(
            owner.client.post(WRITE, headers=owner.write, params=params, json=CREATE),
            403,
            "forbidden",
        )
        error(owner.client.get(BASE, params=params), 403, "forbidden")
        error(
            owner.client.post(QUERY, headers=owner.write, params=params, content=b"{"),
            403,
            "forbidden",
        )
    assert not list(owner.app.paths.state_dir.glob("note-*.md"))
    assert ok(owner.send("原客户端"))["status"] == "queued"


def test_only_the_exact_enabled_preference_of_this_page_can_be_used(owner):
    pinned, _ = page(owner)
    assert ok(pref(owner))["version"] == 1
    for params, fields, enabled in (
        ({}, {}, False),
        ({"space": pinned["space"]}, {"memory_version": "1"}, False),
        ({}, {"memory_version": "1"}, False),
        (pinned, {}, False),
        (pinned, {"memory_version": "2"}, False),
        (pinned, {"memory_version": "1", "skip_memory": "1"}, False),
        (pinned, {"memory_version": "1"}, True),
    ):
        result = owner.client.post(
            "/api/messages",
            params=params,
            headers=owner.write,
            data={"text": "本条偏好", **fields},
            files={"x": (None, "")},
        )
        assert "memory_version" not in ok(result)["turn"]["meta"]
        payload = owner.events()[-1]["payload"]
        assert payload["skip_memory"] is not enabled
        assert payload.get("recall_version") == (1 if enabled else None)
        assert "memory_version" not in payload


def test_preference_is_checked_again_inside_enqueue(owner, monkeypatch):
    from personal_agent.channels.ingress import Ingress

    original = Ingress.owner_message
    assert ok(pref(owner))["version"] == 1

    async def changed(self, *args, **kwargs):
        ok(pref(owner, False, 1))
        ok(pref(owner, True, 2))
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(Ingress, "owner_message", changed)
    response = owner.client.post(
        "/api/messages",
        params=page(owner)[0],
        headers=owner.write,
        files={"text": (None, "核验"), "memory_version": (None, "1")},
    )
    assert ok(response)["status"] == "queued"
    (event,) = owner.events()
    assert event["payload"]["skip_memory"] is True
    assert "recall_version" not in event["payload"]


@pytest.mark.parametrize("change,status", [("logout", 401), ("generation", 409)])
def test_project_voice_still_checks_login_and_generation_at_enqueue(
    owner, other, monkeypatch, change, status
):
    from test_ingress import FakeTranscriber

    _, project, _ = other
    pinned, _ = page(owner, project)
    shared = owner.app.collaboration.get(project)
    transcriber = FakeTranscriber()
    calls = []

    async def convert(*args, **kwargs):
        calls.append(1)
        if change == "logout":
            owner.app.web_auth.revoke_token(owner.token())
        else:
            shared.sessions.clear(DEFAULT_SESSION)
        return "原项目的文字"

    monkeypatch.setattr(transcriber, "transcribe", convert)
    monkeypatch.setattr(shared, "transcriber", transcriber)
    response = owner.client.post(
        "/api/messages",
        params=pinned,
        headers=owner.write,
        data={"client_id": "project-voice-001", "voice_seconds": "2.0"},
        files={"voice": ("note.webm", bytes(2000), "audio/webm")},
    )
    assert calls == [1]
    assert response.status_code == status and "原项目的文字" not in response.text
    assert not shared.db.query("SELECT id FROM events") and shared.transcript.last_id() == 0


def test_malformed_duplicate_or_unpaired_context_never_authorizes_a_request(owner):
    original, _ = page(owner)
    for params in (
        {"page_context": original["page_context"]},
        dict(original, page_context=""),
        dict(original, page_context="a" * 33),
        dict(original, page_context=[original["page_context"]] * 2),
        dict(original, space=[original["space"]] * 2),
    ):
        error(owner.client.get(BASE, params=params), 403, "forbidden")
        for path in (ME, SESSION, "/api/history", MCP):
            assert owner.client.get(path, params=params).status_code == 403
        assert (
            owner.client.post(
                "/api/messages",
                params=params,
                headers=owner.write,
                data={"text": "stale"},
                files={"x": (None, "")},
            ).status_code
            == 403
        )
    assert not owner.events()
    owner.client.cookies.clear()
    for path in (BASE, MCP, ME, SESSION, "/api/history"):
        assert owner.client.get(path, params=original).status_code == 401


@pytest.mark.parametrize("switch", ["principal", "login", "space", "role-version"])
def test_stale_tab_cannot_read_or_enqueue_after_switch(owner, other, switch):
    guest, project, personal = other
    root = owner.app
    original, _ = page(owner)
    if switch == "principal":
        target = guest
    else:
        target = owner
        if switch == "login":
            owner.client.cookies.clear()
            owner.pair("other login")
        elif switch == "role-version":
            root.db.execute(
                "UPDATE memberships SET version=version+1 WHERE space_id=?", (original["space"],)
            )
        else:
            original["space"] = project
    current, _ = page(target, project if switch == "space" else None)
    assert current["page_context"] != original["page_context"]
    for url in (BASE, ME, SESSION, MCP, "/api/history", "/api/stream"):
        response = target.client.get(url, params=original)
        assert response.status_code == 403 and "no-store" in response.headers["cache-control"]
    for params in (original, dict(original, space=current["space"])):
        error(
            target.client.post(WRITE, headers=target.write, params=params, json=CREATE),
            403,
            "forbidden",
        )
        error(
            target.client.post(QUERY, headers=target.write, params=params, content=b"{"),
            403,
            "forbidden",
        )
        response = target.client.post(
            "/api/messages",
            params=params,
            headers=target.write,
            data={"text": "old draft", "skip_memory": "1"},
            files={"x": (None, "")},
        )
        assert response.status_code == 403
    for app in (root, root.collaboration.get(personal), root.collaboration.get(project)):
        assert app.transcript.last_id() == 0
        assert app.db.scalar("SELECT count(*) FROM events") == 0
        assert not list(app.paths.state_dir.glob("note-*.md"))


def test_conversation_reset_changes_only_the_generation_marker(owner):
    binding, old = page(owner)
    ok(owner.client.get(BASE, params=binding))
    assert ok(owner.client.get(ME, params=binding))["chat_generation"] == old
    session = owner.app.sessions
    (row,) = session.append(DEFAULT_SESSION, [{"role": "user", "content": "合成文字"}])
    session.add_compaction(DEFAULT_SESSION, "合成摘要", row)
    assert page(owner) == (binding, old)
    session.clear(DEFAULT_SESSION)
    latest, generation = page(owner)
    assert binding == latest and generation != old
    assert ok(owner.client.get(SESSION, params=binding))["chat_generation"] == generation


def test_explicit_switch_revalidates_the_previous_login_and_the_new_space(owner, other):
    guest, project, personal = other
    original, _ = page(owner)
    current, _ = page(owner, project)
    assert original["page_context"] != current["page_context"]
    next_page = ok(owner.client.get(ME, params={**original, "switch_to": project}))
    assert next_page["space_id"] == project and next_page["page_context"] == current["page_context"]
    for params in (
        {"switch_to": project},
        {**original, "switch_to": [project, project]},
        {**original, "switch_to": personal},
        {**original, "switch_to": ""},
    ):
        assert owner.client.get(ME, params=params).status_code == 403
    assert guest.client.get(ME, params={**original, "switch_to": project}).status_code == 403
    assert (
        owner.client.get("/api/history", params={**original, "switch_to": project}).status_code
        == 400
    )


def test_stale_tab_cannot_act_as_the_next_project_writer(owner, other):
    guest, project, _ = other
    first, _ = page(owner, project)
    second, _ = page(guest, project)
    assert first["page_context"] != second["page_context"]
    body = {"title": "Synthetic", "command": "true", "client_request_id": "draft-0001"}

    def tasks():
        return ok(guest.client.get("/api/v3/tasks", params=second))["tasks"]

    assert tasks() == []
    error(
        guest.client.post("/api/v3/tasks", headers=guest.write, params=first, json=body),
        403,
        "forbidden",
    )
    assert tasks() == []
    response = guest.client.post("/api/v3/tasks", headers=guest.write, params=second, json=body)
    assert response.status_code == 201 and len(tasks()) == 1
    assert response.json()["task"]["actor_id"] == ok(guest.client.get(ME))["principal"]["id"]


def test_old_login_has_no_access_to_devices_review_previews_downloads_or_logout(owner):
    original, _ = page(owner)
    owner.client.cookies.clear()
    owner.pair("other session")
    next_page, _ = page(owner)
    for path in (
        "/api/v3/devices",
        "/api/v3/review-jobs",
        "/api/v3/openapi.json",
        "/api/v3/vault",
        "/api/v4/agents",
        "/api/v4/tasks",
        "/api/assistant/cards",
        "/api/assistant/capabilities",
        "/api/approvals",
        "/api/artifacts/test",
        "/api/media/" + "0" * 64,
        "/api/v3/obsidian",
    ):
        error(owner.client.get(path, params=original), 403, "forbidden")
    for path in (
        "/api/v3/devices/pair",
        "/api/v3/obsidian/write",
        "/api/v4/routing/preview",
        "/api/approvals/1",
        "/api/assistant/cards/test/approve",
        "/api/logout",
    ):
        error(
            owner.client.post(path, params=original, headers=owner.write, content="bad"),
            403,
            "forbidden",
        )
    for path in ("/api/v3/devices", "/api/v3/review-jobs"):
        ok(owner.client.get(path, params=next_page))
    assert (
        ok(owner.client.get(SESSION, params=next_page))["page_context"] == next_page["page_context"]
    )


def test_passive_obsidian_accepts_a_bound_owner_and_still_rejects_extra_keys(owner, monkeypatch):
    from personal_agent.obsidian import remote

    def forbidden(*args, **kwargs):
        pytest.fail("The passive status attempted a remote operation")

    monkeypatch.setattr(remote, "exchange", forbidden)
    bound, _ = page(owner)
    status = "/api/v3/obsidian"
    assert ok(owner.client.get(status)) == ok(owner.client.get(status, params=bound))
    error(owner.client.get(status, params=dict(bound, query="not-allowed")), 400, "invalid_request")
    error(
        owner.client.get(status, params=dict(bound, page_context=[bound["page_context"]] * 2)),
        403,
        "forbidden",
    )


async def test_reconnect_after_missing_a_reset_compares_the_first_hello(owner):
    import asyncio
    import json
    from contextlib import aclosing
    from urllib.parse import urlencode

    from starlette.requests import Request

    from personal_agent.channels.ingress import Ingress
    from personal_agent.channels.web.api import WebApi

    ok(owner.send("合成消息"))
    context, original = page(owner)
    last_id = owner.app.transcript.last_id()
    api = WebApi(
        owner.app, Ingress(owner.app), stop=asyncio.Event(), secure=False, assets=({}, "test")
    )

    async def hello():
        request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/api/stream",
                "headers": [(b"cookie", f"pa_session={owner.token()}".encode())],
                "query_string": urlencode({**context, "after": last_id}).encode(),
            }
        )
        async with aclosing((await api.stream(request)).body_iterator) as events:
            assert b"retry" in await anext(events)
            greeting = await anext(events)
            assert b"event: hello" in greeting and b"page_context" not in greeting
            data = json.loads(greeting.split(b"data: ")[1])
            assert data["last_id"] == last_id
            return data["chat_generation"]

    assert await hello() == original
    owner.app.sessions.clear(DEFAULT_SESSION)
    latest, actual = page(owner)
    assert context == latest and actual != original
    assert await hello() == actual
