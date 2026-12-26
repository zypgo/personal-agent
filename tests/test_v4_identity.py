"""Private memory and passive MCP projections exercised through the browser's ASGI stack.

在隔离的 ASGI 浏览器会话验证私人记忆与 MCP 被动状态。
"""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

from personal_agent.collaboration.models import OWNER_SPACE
from personal_agent.core.sessions import DEFAULT_SESSION
from personal_agent.memory.manager import MemoryManager
from web_fake import Web

BASE = "/api/v3/memory"
QUERY = BASE + "/query"
WRITE = BASE + "/write"
MCP = "/api/v3/mcp"
CREATE = {"action": "create", "title": "周报", "text": "按地区", "request_id": "memo-1"}


@pytest.fixture
def owner(make_app):
    web = Web(make_app())
    web.pair()
    try:
        yield web
    finally:
        web.client.close()


def binding(web):
    # Reuse the login first seen by this page, never refresh silently after a switch.
    if not hasattr(web, "original_page"):
        me = ok(web.client.get("/api/v3/me"))
        web.original_page = {"space": me["space_id"], "page_context": me["page_context"]}
    return web.original_page


def post(web, endpoint, data, **kwargs):
    params = {**binding(web), **kwargs.pop("params", {})}
    return web.client.post(endpoint, params=params, json=data, headers=web.write, **kwargs)


def ok(response):
    assert response.status_code == 200, response.text
    assert "no-store" in response.headers["cache-control"]
    return response.json()


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json() == {"error": code}
    assert "no-store" in response.headers["cache-control"]


def test_management_and_mcp_are_available_without_any_discovery(owner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("A read-only summary tried to discover a connection.")

    for name in ("summaries", "inspect", "prepare", "signed_in"):
        monkeypatch.setattr(owner.app.mcp, name, forbidden)
    assert ok(owner.client.get(BASE, params=binding(owner))) == {"enabled": False, "version": 0}
    data = ok(owner.client.get(MCP, params={"space": OWNER_SPACE}))
    assert data["status"] == "unconfigured"
    assert not any(data["counts"].values()) and not any(data["capabilities"].values())


def test_no_private_payload_before_authorization(owner):
    project = owner.app.identities.create_project("owner", "合成项目")
    for path in (BASE, MCP):
        error(owner.client.get(path, params={"space": project.id}), 403, "forbidden")
    for path in (QUERY, WRITE):
        error(
            owner.client.post(
                path, params={"space": project.id}, headers=owner.write, content=b"bad"
            ),
            403,
            "forbidden",
        )


def test_skip_is_only_bound_to_the_inbox_and_not_rewritten_by_resubmission(owner):
    data = {"client_id": "request-00000001", "text": "这次跳过", "skip_memory": "1"}
    response = owner.client.post(
        "/api/messages", headers=owner.write, data=data, files={"x": (None, "")}
    )
    assert ok(response)["status"] == "queued"
    payload = owner.events()[0]["payload"]
    assert payload["skip_memory"] is True and payload["session_generation"] == 0
    assert payload["web_session_id"] == owner.app.web_auth.lookup(owner.token()).id
    assert (
        not {"web_session_id", "skip_memory", "session_generation", "recall_version"}
        & response.json()["turn"]["meta"].keys()
    )
    assert ok(owner.send("第二次", client_id=data["client_id"]))["status"] == "duplicate"
    assert len(owner.events()) == 1 and owner.events()[0]["payload"] == payload


def ref(item):
    return {k: item[k] for k in ("id", "generation", "revision")}


def create(web, **overrides):
    return ok(post(web, WRITE, dict(CREATE, **overrides)))


def pref(web, enabled=True, version=0):
    return post(web, WRITE, {"action": "preference", "enabled": enabled, "version": version})


def send_current(web, text, **fields):
    params = binding(web)
    pref = ok(web.client.get(BASE, params=params))
    data = {"text": text, **fields}
    if pref["enabled"]:
        data["memory_version"] = str(pref["version"])
    return web.client.post(
        "/api/messages", params=params, headers=web.write, data=data, files={"x": (None, "")}
    )


def test_opt_in_write_search_pause_resume_delete_are_conditional(owner):
    assert ok(pref(owner)) == {"enabled": True, "version": 1}
    error(pref(owner, False, 0), 409, "conflict")
    assert ok(owner.client.get(BASE, params=binding(owner))) == {"enabled": True, "version": 1}
    first = create(owner)
    assert first == create(owner)
    assert first["source"] == {"kind": "manual"} and first["can_edit"] is True
    assert first["title"] == CREATE["title"] and first["text"] == CREATE["text"]
    error(post(owner, WRITE, dict(CREATE, text="另一个内容")), 409, "conflict")
    read = dict(action="open", **ref(first))
    assert ok(post(owner, QUERY, read)) == first
    page = ok(post(owner, QUERY, dict(action="list", query="按地区")))
    (hit,) = page["items"]
    assert ref(hit) == ref(first) and "text" not in hit
    assert hit["hit"]["excerpt"] == first["text"] and hit["hit"]["line_start"] == 1
    assert page["next_cursor"] is None and page["partial"] is False

    paused = ok(post(owner, WRITE, dict(action="pause", paused=True, **ref(first))))
    assert paused["paused"] and paused["generation"] == first["generation"] + 1
    error(post(owner, QUERY, read), 409, "conflict")
    assert ok(post(owner, QUERY, {"action": "list"}))["items"][0]["paused"]
    assert ok(post(owner, QUERY, {"action": "list", "query": "按地区"}))["items"] == []
    assert ok(post(owner, QUERY, {"action": "list", "query": "按地区", "include_paused": True}))[
        "items"
    ][0]["paused"]
    restored = ok(post(owner, WRITE, dict(action="pause", paused=False, **ref(paused))))
    assert not restored["paused"] and restored["generation"] == paused["generation"] + 1
    assert ok(pref(owner, False, 1)) == {"enabled": False, "version": 2}
    assert ok(post(owner, QUERY, dict(action="open", **ref(restored)))) == restored
    delete = dict(action="delete", **ref(restored))
    error(post(owner, WRITE, delete), 400, "invalid")
    error(post(owner, WRITE, dict(delete, confirm=False)), 400, "invalid")
    assert ok(post(owner, WRITE, dict(delete, confirm=True))) == dict(
        status="removed", **ref(restored)
    )
    assert ok(post(owner, QUERY, {"action": "list", "include_paused": True}))["items"] == []


@pytest.mark.parametrize(
    "text,expected", [("甲\n\n乙\u2028丙\n", "\n乙\u2028丙"), ("甲\n乙\n\n", "乙\n")]
)
def test_exact_lf_selection_preserves_blank_lines_and_unicode_separators(owner, text, expected):
    note = create(owner, text=text)
    patch = dict(
        action="correct", line_start=2, line_end=3, expected=expected, replacement="丁", **ref(note)
    )
    error(post(owner, WRITE, dict(patch, expected="错\n行")), 409, "conflict")
    corrected = ok(post(owner, WRITE, patch))
    assert corrected["text"] == "甲\n丁\n" and corrected["revision"] > note["revision"]
    assert corrected["generation"] == note["generation"]
    error(post(owner, WRITE, patch), 409, "conflict")
    assert ok(post(owner, QUERY, dict(action="open", **ref(corrected)))) == corrected


def test_hand_edit_requires_reread_and_preserves_unselected_bytes(owner):
    old = create(owner)
    path = next(owner.app.paths.state_dir.glob("note-*.md"))
    edited = "甲\r\n乙\r丙\n".encode()
    path.write_bytes(edited)
    error(post(owner, WRITE, dict(action="delete", confirm=True, **ref(old))), 409, "conflict")
    error(post(owner, QUERY, dict(action="open", **ref(old))), 409, "conflict")
    assert path.read_bytes() == edited
    (fresh,) = ok(post(owner, QUERY, {"action": "list"}))["items"]
    assert fresh["id"] == old["id"] and fresh["revision"] > old["revision"]
    correction = dict(
        action="correct", line_start=2, line_end=2, expected="乙", replacement="丁", **ref(fresh)
    )
    assert ok(post(owner, WRITE, correction))["text"] == "甲\n丁\n丙\n"
    assert path.read_bytes() == "甲\r\n丁\r丙\n".encode()


@pytest.mark.parametrize(
    "wrong",
    [
        {"revision": 8},
        {"revision": "7"},
        {"generation": True},
        {"generation": 2},
        {"id": "b" * 32},
        {"status": "gone"},
        {"debug": "private-identifier"},
        None,
    ],
)
def test_delete_uncertain_ack_never_repeats_or_echoes(owner, monkeypatch, wrong):
    expected = {"id": "a" * 32, "generation": 1, "revision": 7}
    calls = []

    def lose(self, ref, *, confirm):
        calls.append((ref, confirm))
        if wrong is None:
            raise TimeoutError("private-identifier")
        return {**expected, "status": "removed", **wrong}

    monkeypatch.setattr(MemoryManager, "delete", lose)
    response = post(owner, WRITE, dict(action="delete", confirm=True, **expected))
    error(response, 500, "unconfirmed")
    assert len(calls) == 1 and calls[0][1] is True
    assert "private-identifier" not in response.text


def test_verified_source_binds_the_original_selection_and_generation(owner):
    turn = ok(owner.send("这次周报按地区汇总", client_id="selection-000001"))["turn"]
    source = {"turn_id": turn["id"]}
    first = create(owner, source=source)
    assert first["source"] == {"kind": "chat", **source}
    for i, (text, turn_id) in enumerate((("不在原文", turn["id"]), ("按地区", turn["id"] + 5))):
        other = create(owner, request_id=f"other-{i}", source={"turn_id": turn_id}, text=text)
        assert other["source"] == {"kind": "manual"}
    owner.app.sessions.clear(DEFAULT_SESSION)
    reopened = ok(post(owner, QUERY, dict(action="open", **ref(first))))
    assert reopened["source"] == {"kind": "chat"}
    assert reopened["text"] == first["text"]


def test_preference_and_generation_come_from_the_server(owner):
    ok(owner.send("未启用"))
    ok(pref(owner))
    ok(send_current(owner, "确认使用"))
    owner.app.sessions.clear(DEFAULT_SESSION)
    ok(owner.send("新一轮"))
    event0, event1, event2 = owner.events()
    assert "recall_version" not in event0["payload"]
    assert event1["payload"]["recall_version"] == 1
    assert event1["payload"]["skip_memory"] is False
    assert event1["payload"]["session_generation"] == 0
    assert (
        event2["payload"]["session_generation"]
        == owner.app.sessions.generation(DEFAULT_SESSION)
        > 0
    )
    for name, value in (
        ("web_session_id", "999"),
        ("recall_version", "1"),
        ("session_generation", "5"),
        ("memory_receipt", "1"),
        ("mcp_progress", "3"),
        ("skip_memory", "true"),
        ("skip_memory", "0"),
        ("skip_memory", ["1", "1"]),
        ("memory_version", ["1", "1"]),
        ("memory_version", "0"),
        ("memory_version", "01"),
        ("memory_version", "1.0"),
        ("memory_version", "\uff11"),
        ("memory_version", "1\n"),
        ("memory_version", "9007199254740992"),
    ):
        response = owner.client.post(
            "/api/messages",
            headers=owner.write,
            data={"text": "不应受理", name: value},
            files={"x": (None, "")},
        )
        assert response.status_code == 400
    assert len(owner.events()) == 3


@pytest.fixture
def other(owner):
    root = owner.app
    ids = root.identities
    project = ids.create_project("owner", "合成空间")
    invite = ids.create_member_invite("owner", project.id, role="owner")
    principal = ids.redeem_member(invite.code, label="合成账户").principal
    root.db.execute("UPDATE principals SET is_admin=1 WHERE id=?", (principal.id,))
    browser = Web(root)
    try:
        browser.client.cookies.set("pa_session", root.web_auth.create_session(principal.id).token)
        yield browser, project.id, ids.personal_space(principal.id).id
    finally:
        browser.client.close()


def test_authenticated_personal_spaces_are_distinct_even_for_an_admin(owner, other):
    guest, project, personal = other
    create(owner)
    own = create(guest, text="另一账户")
    assert ok(guest.client.get(BASE, params=binding(guest))) == {
        "enabled": False,
        "version": 0,
    }
    assert ok(pref(guest))["enabled"]
    assert not ok(owner.client.get(BASE, params=binding(owner)))["enabled"]
    assert (
        ok(post(guest, QUERY, dict(action="open", **ref(own)), params={"space": personal})) == own
    )
    error(post(owner, QUERY, dict(action="open", **ref(own))), 404, "not_found")
    for browser, foreign in ((guest, OWNER_SPACE), (owner, personal)):
        for space in (foreign, project, "", [foreign, foreign]):
            error(browser.client.get(BASE, params={"space": space}), 403, "forbidden")
            for endpoint in (QUERY, WRITE):
                error(
                    browser.client.post(
                        endpoint, headers=browser.write, content=b"invalid", params={"space": space}
                    ),
                    403,
                    "forbidden",
                )
    for params in ({}, {"space": personal}, {"space": OWNER_SPACE}, {"space": project}):
        error(guest.client.get(MCP, params=params), 403, "forbidden")


def test_anonymous_requests_are_rejected_before_body_and_child_initialization(owner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unauthorized request reached a private space")

    monkeypatch.setattr(owner.app.collaboration, "get", forbidden)
    monkeypatch.setattr(owner.app.mcp, "diagnostics", forbidden)
    owner.client.cookies.clear()
    for path in (BASE, MCP):
        error(owner.client.get(path), 401, "not_signed_in")
    for endpoint in (QUERY, WRITE):
        error(
            owner.client.post(endpoint, headers=owner.write, content="malformed"),
            401,
            "not_signed_in",
        )


def test_extra_headers_url_data_and_invalid_private_requests_are_not_accepted(owner):
    for endpoint in (BASE, MCP):
        error(owner.client.get(endpoint, params={"query": "private-data"}), 400, "invalid")
        error(
            owner.client.get(endpoint, params={"space": [OWNER_SPACE, OWNER_SPACE]}),
            403,
            "forbidden",
        )
    for endpoint in (QUERY, WRITE):
        error(post(owner, endpoint, CREATE, params={"text": "private-data"}), 400, "invalid")
        for raw in (
            b"null",
            b"[]",
            b'{"action":"list","action":"list"}',
            b'{"action":"list","query":"\\ud800"}',
            b'{"action":"create","source":{"turn_id":1,"turn_id":2}}',
            b'{"action":"list","limit":NaN}',
        ):
            result = owner.client.post(
                endpoint,
                params=binding(owner),
                headers={**owner.write, "Content-Type": "application/json"},
                content=raw,
            )
            error(result, 400, "invalid")
        error(
            owner.client.post(
                endpoint, params=binding(owner), headers=owner.write, content=json.dumps(CREATE)
            ),
            400,
            "invalid",
        )
        error(
            owner.client.post(
                endpoint,
                params=binding(owner),
                headers=[
                    *owner.write.items(),
                    ("Content-Type", "application/json"),
                    ("content-type", "application/json"),
                ],
                content=json.dumps(CREATE),
            ),
            400,
            "invalid",
        )
        for headers in (
            {},
            {"Origin": "https://cross-site.invalid", "X-PA": "1"},
            {**owner.write, "Sec-Fetch-Site": "cross-site"},
        ):
            assert owner.client.post(endpoint, headers=headers, json=CREATE).status_code == 403
    for change in (
        {"enabled": 1, "version": 0, "action": "preference"},
        {"enabled": True, "version": False, "action": "preference"},
        {"action": "delete", "id": "a" * 32, "generation": 1, "revision": "7", "confirm": True},
        {"action": "delete", "id": "a" * 32, "generation": True, "revision": 7, "confirm": True},
        {"action": "delete", "id": "a" * 32, "generation": 1, "revision": 7, "confirm": 1},
        dict(CREATE, source={"turn_id": 2**53}),
        dict(CREATE, path="private-data"),
        dict(CREATE, text="\r不应被裁剪"),
        dict(CREATE, title="\n"),
        dict(CREATE, request_id="../"),
    ):
        error(post(owner, WRITE, change), 400, "invalid")
    for query in (
        {"action": "list", "limit": True},
        {"action": "list", "include_paused": 1},
        {"action": "receipt", "turn_id": True},
        {"action": "receipt", "turn_id": 2**53},
        {"action": "list", "query": "甲" * 257},
        {"action": "list", "unexpected": None},
    ):
        error(post(owner, QUERY, query), 400, "invalid")
    assert not list(owner.app.paths.state_dir.glob("note-*.md"))


def test_utf8_limit_is_checked_after_json_decoding_and_before_write(owner):
    error(post(owner, WRITE, dict(CREATE, text="甲" * 21846)), 413, "too_large")
    text = "甲" * 21845 + "x"
    response = owner.client.post(
        WRITE,
        params=binding(owner),
        headers={**owner.write, "Content-Type": "application/json"},
        content=json.dumps(dict(CREATE, text=text)),
    )
    assert ok(response)["text"] == text


def change_auth(owner, change):
    if change == "logout":
        owner.app.web_auth.revoke_token(owner.token())
    elif change == "generation":
        owner.app.sessions.clear(DEFAULT_SESSION)
    elif change == "role":
        owner.app.db.execute(
            "UPDATE memberships SET role='member' WHERE space_id=?", (OWNER_SPACE,)
        )
    elif change == "membership":
        owner.app.db.execute(
            "UPDATE memberships SET version=version+1 WHERE space_id=?", (OWNER_SPACE,)
        )
    elif change == "principal":
        owner.app.db.execute("UPDATE principals SET authz_version=authz_version+1 WHERE id='owner'")
    else:
        raise AssertionError(change)


def asgi(owner):
    return AsyncClient(
        transport=ASGITransport(app=owner.client.app),
        base_url=owner.origin,
        params=binding(owner),
        headers=owner.write,
        cookies={"pa_session": owner.token()},
    )


@pytest.mark.parametrize(
    "change,status,code",
    [
        ("logout", 401, "not_signed_in"),
        ("role", 403, "forbidden"),
        ("membership", 403, "forbidden"),
        ("principal", 401, "not_signed_in"),
        ("generation", 409, "conflict"),
    ],
)
async def test_inflight_access_changes_before_parsing_and_before_effects(
    owner, monkeypatch, change, status, code
):
    def forbidden(*args, **kwargs):
        pytest.fail("A changed session reached the adapter")

    monkeypatch.setattr(MemoryManager, "create", forbidden)

    async def delayed():
        yield b"{"
        change_auth(owner, change)
        yield b"not-json"

    async with asgi(owner) as client:
        error(
            await client.post(
                WRITE, content=delayed(), headers={"Content-Type": "application/json"}
            ),
            status,
            code,
        )


def test_session_revoked_after_a_read_does_not_return_its_contents(owner, monkeypatch):
    note = create(owner, text="private-data")
    real = MemoryManager.open

    def revoke(manager, ref):
        result = real(manager, ref)
        change_auth(owner, "logout")
        return result

    monkeypatch.setattr(MemoryManager, "open", revoke)
    response = post(owner, QUERY, dict(action="open", **ref(note)))
    error(response, 401, "not_signed_in")
    assert "private-data" not in response.text


def test_uncertain_write_after_projection_returns_no_text_and_never_replays(owner, monkeypatch):
    real = MemoryManager.create
    writes = []

    def disconnect(manager, **kwargs):
        writes.append(kwargs["request_id"])
        real(manager, **kwargs)
        raise ConnectionResetError("private-data")

    monkeypatch.setattr(MemoryManager, "create", disconnect)
    result = post(owner, WRITE, dict(CREATE, text="private-data"))
    error(result, 500, "unconfirmed")
    assert writes == [CREATE["request_id"]]
    listing = ok(post(owner, QUERY, {"action": "list"}))
    assert len(listing["items"]) == 1 and "text" not in listing["items"][0]


def test_audio_images_and_project_messages_do_not_receive_personal_proof(make_app):
    from test_ingress import FakeTranscriber
    from web_fake import PNG

    browser = Web(make_app(transcriber=FakeTranscriber()))
    try:
        browser.pair()
        ok(pref(browser))
        for media in (
            {"image": ("picture.png", PNG, "image/png")},
            {"voice": ("voice.webm", bytes(2000), "audio/webm")},
        ):
            ok(
                browser.client.post(
                    "/api/messages",
                    params=binding(browser),
                    headers=browser.write,
                    data={"text": "说明", "memory_version": "1", "voice_seconds": "2.0"},
                    files=media,
                )
            )
        project = browser.app.identities.create_project("owner", "合成项目")
        space = {"space": project.id}
        me = ok(browser.client.get("/api/v3/me", params=space))
        ok(
            browser.client.post(
                "/api/messages",
                params={**space, "page_context": me["page_context"]},
                headers=browser.write,
                data={"text": "项目文本", "memory_version": "1"},
                files={"x": (None, "")},
            )
        )
        shared = browser.app.collaboration.get(project.id)
        project_payload = json.loads(
            shared.db.scalar("SELECT payload FROM events WHERE kind='message'")
        )
        reserved = {"web_session_id", "recall_version", "session_generation", "skip_memory"}
        assert not reserved.intersection(project_payload)
        assert len(browser.events()) == 2
        assert all(not reserved.intersection(event["payload"]) for event in browser.events())
    finally:
        browser.client.close()


async def test_queued_message_cannot_inherit_new_preference_during_form_upload(owner):
    async def body():
        yield b'--example\r\nContent-Disposition: form-data; name="memory_version"\r\n\r\n1\r\n'
        yield b'--example\r\nContent-Disposition: form-data; name="text"\r\n\r\n'
        ok(pref(owner))
        yield b"question\r\n--example--\r\n"

    async with asgi(owner) as client:
        result = await client.post(
            "/api/messages",
            content=body(),
            headers={"Content-Type": "multipart/form-data; boundary=example"},
        )
    assert ok(result)["status"] == "queued"
    assert owner.events()[0]["payload"]["skip_memory"] is True
    assert "recall_version" not in owner.events()[0]["payload"]
    ok(send_current(owner, "new question"))
    assert owner.events()[1]["payload"]["recall_version"] == 1


@pytest.mark.parametrize(
    "change,status", [("logout", 401), ("membership", 403), ("generation", 409)]
)
async def test_message_does_not_move_to_a_different_context_during_form_upload(
    owner, change, status
):
    async def body():
        yield b'--example\r\nContent-Disposition: form-data; name="text"\r\n\r\n'
        change_auth(owner, change)
        yield b"question\r\n--example--\r\n"

    async with asgi(owner) as client:
        response = await client.post(
            "/api/messages",
            content=body(),
            headers={"Content-Type": "multipart/form-data; boundary=example"},
        )
    assert response.status_code == status
    assert not owner.events() and owner.app.transcript.last_id() == 0


def test_cursor_is_bound_to_query_and_snapshot_and_writes_never_redirect(owner):
    create(owner)
    create(owner, request_id="memo-2", text="按地区再细分")
    first = {"action": "list", "limit": 1, "query": "按地区"}
    page = ok(post(owner, QUERY, first))
    assert len(page["items"]) == 1 and page["next_cursor"]
    second = dict(first, cursor=page["next_cursor"])
    page2 = ok(post(owner, QUERY, second))
    assert len(page2["items"]) == 1 and page["items"][0]["id"] != page2["items"][0]["id"]
    error(post(owner, QUERY, dict(second, query="不同搜索")), 409, "conflict")
    create(owner, request_id="memo-3", text="新增内容")
    error(post(owner, QUERY, second), 409, "conflict")
    for endpoint in (QUERY, WRITE):
        response = post(owner, endpoint + "/", dict(CREATE, request_id="no-redirect"))
        assert response.status_code == 400 and "location" not in response.headers
        assert "no-store" in response.headers["cache-control"]
    assert len(ok(post(owner, QUERY, {"action": "list"}))["items"]) == 3


def test_unavailable_preference_degrades_to_no_recall_without_losing_the_message(
    owner, monkeypatch
):
    def lost(_):
        raise OSError("private-identifier")

    monkeypatch.setattr(MemoryManager, "preference", lost)
    error(owner.client.get(BASE, params=binding(owner)), 502, "unavailable")
    response = owner.client.post(
        "/api/messages",
        params=binding(owner),
        headers=owner.write,
        files={"text": (None, "可以继续发送"), "memory_version": (None, "1")},
    )
    assert ok(response)["status"] == "queued"
    (event,) = owner.events()
    assert "recall_version" not in event["payload"]


@pytest.mark.parametrize("change,status", [("logout", 401), ("generation", 409)])
def test_context_revoked_during_voice_conversion_is_rechecked_before_enqueue(
    owner, monkeypatch, change, status
):
    from test_ingress import FakeTranscriber

    transcriber = FakeTranscriber()
    calls = []

    async def convert(*args, **kwargs):
        calls.append(1)
        change_auth(owner, change)
        return "old conversation"

    monkeypatch.setattr(transcriber, "transcribe", convert)
    monkeypatch.setattr(owner.app, "transcriber", transcriber)
    request = dict(
        voice=(bytes(2000), "audio/webm"), voice_seconds=2.0, client_id="voice-message-001"
    )
    response = owner.send(**request)
    assert response.status_code == status and "old conversation" not in response.text
    if change == "logout":
        owner.pair("new-device")
    retry = owner.send(**request)
    assert retry.status_code == 422 and "old conversation" not in retry.text
    assert calls == [1]
    assert not owner.events() and owner.app.transcript.last_id() == 0


def test_openapi_is_stable_across_python_413_phrases(monkeypatch):
    import http.client
    from inspect import unwrap

    from personal_agent.channels.web.contracts import ROUTES
    from personal_agent.channels.web.openapi import document

    exports = []
    for phrase in ("Request Entity Too Large", "Content Too Large"):
        monkeypatch.setitem(http.client.responses, 413, phrase)
        # Rebuild without the shared document cache, as in separate interpreter processes.
        # 跳过共享缓存，分别验证两个解释器版本下的新契约。
        schema = unwrap(document)()
        exports.append(json.dumps(schema, ensure_ascii=False, indent=2))
        operations = [op for path in schema["paths"].values() for op in path.values()]
        assert len(operations) == len(ROUTES)
        for operation in operations:
            assert operation["responses"]["413"]["description"] == "Content Too Large"
    assert exports[0] == exports[1]


def test_openapi_exposes_only_authenticated_scoped_operations():
    from personal_agent.channels.web.openapi import document

    schema = document()
    models = schema["components"]["schemas"]
    for path, method in ((BASE, "get"), (QUERY, "post"), (WRITE, "post"), (MCP, "get")):
        route = schema["paths"][path][method]
        assert route["security"] == [{"browserSession": []}]
        assert "502" in route["responses"]
        query = [p for p in route["parameters"] if p["in"] == "query"]
        assert [p["name"] for p in query] == ["space", "page_context"]
        assert all(p["required"] is (path != MCP) for p in query)
        assert query[1]["schema"]["pattern"] == "^[a-f0-9]{32}$"
        if path == MCP:
            assert query[0]["schema"]["const"] == OWNER_SPACE
        if method == "post":
            assert any(p["name"] == "X-PA" and p["required"] for p in route["parameters"])
            body = route["requestBody"]["content"]["application/json"]["schema"]
            model = models[body["$ref"].rsplit("/", 1)[1]]
            assert model["discriminator"]["propertyName"] == "action"
            actions = set(model["discriminator"]["mapping"])
            assert actions == (
                {"list", "open", "receipt"}
                if path == QUERY
                else {"preference", "create", "correct", "pause", "delete"}
            )
            for ref_path in model["oneOf"]:
                child = models[ref_path["$ref"].rsplit("/", 1)[1]]
                assert child["additionalProperties"] is False and "action" in child["required"]
