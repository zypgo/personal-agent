"""A stale tab keeps the first page binding even when a second tab changes the cookie.

用实际 ASGI 请求区分页面、登录、授权与会话代次，逐一检查拒绝之前和之后的两个空间。
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import closing
from urllib.parse import urlencode

import httpx
import pytest

from web_fake import Web

MEMORY = "/api/v3/memory"
OLD = "上个页面选中的原文"
NEW = "当前页面选中的原文"


def open_tab(web, space=None):
    request = web.client.get("/api/session", params={"space": space} if space else {})
    assert request.status_code == 200
    session = request.json()
    binding = {"space": session["space_id"], "page_context": session["page_context"]}
    snapshot = web.client.get("/api/v3/me", params=binding)
    assert snapshot.status_code == 200
    me = snapshot.json()
    assert me["principal"]["id"] == session["principal_id"]
    assert me["space_id"] == binding["space"]
    for key in ("page_context", "chat_generation"):
        assert me[key] == session[key] and re.fullmatch("[a-f0-9]{32}", me[key])
    return binding, session["chat_generation"]


def switch(web, actor):
    web.client.cookies.clear()
    web.client.cookies.set("pa_session", web.app.web_auth.create_session(actor).token)


def message(web, binding, text, *, expected=200):
    response = web.client.post(
        "/api/messages",
        params=binding,
        headers=web.write,
        files={"text": (None, text), "client_id": (None, "sample-turn-0001")},
    )
    assert response.status_code == expected
    return response.json()


def draft(turn, text):
    return {
        "action": "create",
        "request_id": "sample-draft-0001",
        "title": "合成笔记",
        "text": text,
        "source": {"turn_id": turn},
    }


def notes(web, binding):
    response = web.client.post(
        MEMORY + "/query", params=binding, headers=web.write, json={"action": "list"}
    )
    assert response.status_code == 200
    return response.json()["items"]


def state(app):
    return (
        app.transcript.last_id(),
        app.db.scalar("SELECT count(*) FROM events"),
        len(app.outbox.recent()),
        tuple(app.paths.state_dir.glob("note-*.md")),
    )


@pytest.fixture
def tabs(make_app):
    root = make_app()
    project = root.identities.create_project("owner", "合成共享项目").id
    invite = root.identities.create_member_invite("owner", project)
    actor = root.identities.redeem_member(invite.code, label="合成成员").principal.id
    peer = root.collaboration.get(root.identities.personal_space(actor).id)
    web = Web(root)
    with closing(web.client):
        web.pair()
        yield web, actor, peer, root.collaboration.get(project)


def test_unscoped_chat_stays_compatible_but_an_old_selection_cannot_fall_back_to_manual(tabs):
    web, actor, peer, _ = tabs
    root = web.app
    old, _ = open_tab(web)
    first = message(web, {}, OLD)["turn"]["id"]
    stale = draft(first, OLD)
    switch(web, actor)
    fresh, _ = open_tab(web)
    second = message(web, fresh, NEW)["turn"]["id"]
    assert first == second and fresh["space"] != old["space"]
    original = state(root), state(peer)
    for params in (
        {},
        old,
        {"space": fresh["space"]},
        {"page_context": old["page_context"]},
        {**old, "space": fresh["space"]},
        {**old, "page_context": fresh["page_context"]},
        {**fresh, "space": [fresh["space"], old["space"]]},
        {**fresh, "page_context": [fresh["page_context"], old["page_context"]]},
    ):
        result = web.client.post(MEMORY + "/write", params=params, headers=web.write, json=stale)
        assert result.status_code == 403 and result.json() == {"error": "forbidden"}
        assert "no-store" in result.headers["cache-control"]
        assert (state(root), state(peer)) == original
    assert not notes(web, fresh)
    saved = web.client.post(
        MEMORY + "/write", params=fresh, headers=web.write, json=draft(second, NEW)
    )
    assert saved.status_code == 200
    assert saved.json()["source"] == {"kind": "chat", "turn_id": second}
    assert saved.json()["text"] == NEW and len(notes(web, fresh)) == 1
    switch(web, "owner")
    current, _ = open_tab(web)
    assert not notes(web, current)
    assert state(root) == original[0]


async def stream_start(web, params):
    """Stop at the first hello or terminal response, without opening a socket."""
    disconnected = asyncio.Event()
    response = []

    async def receive():
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(event):
        response.append(event)
        if event["type"] == "http.response.body" and (
            not event.get("more_body") or b"event: hello" in event.get("body", b"")
        ):
            disconnected.set()

    scope = {
        "type": "http",
        "method": "GET",
        "scheme": "http",
        "path": "/api/stream",
        "query_string": urlencode(params).encode(),
        "headers": [
            (b"host", web.origin.split("//")[1].encode()),
            (b"cookie", f"pa_session={web.token()}".encode()),
        ],
    }
    async with asyncio.timeout(3):
        await web.client.app(scope, receive, send)
    assert response[0]["type"] == "http.response.start"
    return response[0]["status"], b"".join(e.get("body", b"") for e in response)


@pytest.mark.parametrize("switch_to", ["member", "new_login"])
async def test_a_page_stays_bound_when_both_logins_can_access_the_same_project(tabs, switch_to):
    web, actor, peer, shared = tabs
    old, _ = open_tab(web, shared.space_id)
    switch(web, actor if switch_to == "member" else "owner")
    fresh, generation = open_tab(web, shared.space_id)
    assert old["space"] == fresh["space"] and old != fresh
    unchanged = [state(app) for app in (web.app, shared, peer)]
    for route in ("/api/session", "/api/history", "/api/v3/me"):
        assert web.client.get(route, params=old).status_code == 403
    status, content = await stream_start(web, old)
    assert status == 403 and b"event:" not in content
    message(web, old, OLD, expected=403)
    logout = web.client.post("/api/logout", headers=web.write, params=old)
    assert logout.status_code == 403
    assert [state(app) for app in (web.app, shared, peer)] == unchanged
    assert open_tab(web, shared.space_id) == (fresh, generation)
    status, content = await stream_start(web, fresh)
    assert status == 200 and b"retry:" in content and generation.encode() in content
    assert message(web, fresh, NEW)["status"] == "queued"
    message(web, old, OLD, expected=403)
    assert message(web, fresh, NEW)["status"] == "duplicate"
    assert state(shared)[:2] == (1, 1)
    history = web.client.get("/api/history", params=fresh).json()
    assert [t["text"] for t in history["turns"]] == [NEW]
    assert not shared.live.listeners


@pytest.mark.parametrize("operation", ["save", "send"])
async def test_an_interrupted_request_does_not_commit_on_either_side_of_a_login_change(
    tabs, operation
):
    web, actor, peer, _ = tabs
    old, _ = open_tab(web)
    token = web.token()
    if operation == "save":
        path = MEMORY + "/write"
        data = draft(1, OLD)
        data.pop("source")
        body, mime = json.dumps(data).encode(), "application/json"
    else:
        path = "/api/messages"
        request = httpx.Request(
            "POST",
            web.origin + path,
            files={"text": (None, OLD), "client_id": (None, "sample-turn-0001")},
        )
        body, mime = request.read(), request.headers["content-type"]
    changed = []

    async def partial():
        yield body[: len(body) // 2]
        web.app.web_auth.revoke_token(token)
        switch(web, actor)
        changed.append(True)
        yield body[len(body) // 2 :]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.client.app),
        base_url=web.origin,
        cookies={"pa_session": token},
        headers=web.write,
    ) as staged:
        response = await staged.post(
            path,
            params=old,
            content=partial(),
            headers={"content-type": mime, "content-length": str(len(body))},
        )
    assert changed == [True] and response.status_code == 401
    assert OLD not in response.text
    retry = web.client.post(
        path, params=old, content=body, headers={**web.write, "content-type": mime}
    )
    assert retry.status_code == 403
    assert state(web.app) == state(peer) == (0, 0, 0, ())
    assert not notes(web, open_tab(web)[0])
    switch(web, "owner")
    fresh, _ = open_tab(web)
    assert not notes(web, fresh)
    success = web.client.post(
        path, params=fresh, content=body, headers={**web.write, "content-type": mime}
    )
    assert success.status_code == 200
    if operation == "save":
        assert success.json()["text"] == OLD and len(notes(web, fresh)) == 1
    else:
        assert success.json()["status"] == "queued" and state(web.app)[:2] == (1, 1)
    assert state(peer) == (0, 0, 0, ())


async def test_reconnect_after_a_reset_changes_the_hello_without_changing_the_login(tabs):
    web, _, _, _ = tabs
    bound, initial = open_tab(web)
    sessions = web.app.sessions
    (row,) = sessions.append("main", [{"role": "user", "content": OLD}])
    sessions.add_compaction("main", "合成摘要", row)
    assert open_tab(web) == (bound, initial)
    status, content = await stream_start(web, bound)
    assert status == 200 and initial.encode() in content
    sessions.clear("main")
    same, current = open_tab(web)
    assert same == bound and current != initial
    status, content = await stream_start(web, bound)
    assert status == 200 and b"event: hello" in content
    assert current.encode() in content and initial.encode() not in content
    assert bound["page_context"].encode() not in content and OLD.encode() not in content
    assert not web.app.live.listeners
