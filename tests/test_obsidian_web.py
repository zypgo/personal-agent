"""Owner-only Obsidian requests, isolated ASGI sessions and temporary notes.

只用内存请求、隔离会话和临时笔记验证主人专用接口。
"""

from __future__ import annotations

import asyncio
import json
from functools import partialmethod
from urllib.parse import quote

import pytest
from httpx import ASGITransport, AsyncClient

from personal_agent.channels.web.api import body_limit_for
from personal_agent.channels.web.openapi import document
from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE
from personal_agent.config import Config, VaultConfig, WebConfig
from personal_agent.obsidian import cloud
from web_fake import Web

BASE = "/api/v3/obsidian"
QUERY = BASE + "/query"
WRITE = BASE + "/write"
NOTE = "wiki/笔记.md"
CREATE = {"source": "local", "action": "create", "path": NOTE, "text": "正文", "confirm": True}
READ = {"source": "local", "action": "read", "path": NOTE}


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    # The adapter gets only synthetic settings, even on a configured development machine.
    # 即使开发机已有连接配置，适配器也只能看到测试输入。
    env = {}
    original = cloud.CloudVault.__init__
    monkeypatch.setattr(cloud.CloudVault, "__init__", partialmethod(original, environ=env))
    return env


@pytest.fixture
def owner(make_app):
    web = Web(make_app())
    web.pair()
    yield web
    web.client.close()


def post(web, endpoint, data, **kwargs):
    return web.client.post(endpoint, headers=web.write, json=data, **kwargs)


def assert_error(response, status, code):
    assert response.status_code == status
    assert response.json() == {"error": code}
    assert "no-store" in response.headers["cache-control"]


def test_status_is_passive_private_and_distinguishes_configured_from_readable(
    owner, environment, monkeypatch
):
    def forbidden(*args, **kwargs):
        pytest.fail("Status touched a note or initiated a request.")

    from personal_agent.obsidian import remote

    monkeypatch.setattr(remote, "exchange", forbidden)
    monkeypatch.setattr(owner.app.vault, "entries", forbidden)
    monkeypatch.setattr(owner.app.vault, "stats", forbidden)
    monkeypatch.setattr(owner.app.vault, "read", forbidden)
    root = owner.app.vault.root
    existed = root.exists()
    for change, state in (
        ({}, "unconfigured"),
        ({"PA_OBSIDIAN_REMOTE_URL": "https://gateway.invalid"}, "incomplete"),
        (
            {"PA_OBSIDIAN_REMOTE_TOKEN": "synthetic-only", "PA_OBSIDIAN_REMOTE_FOLDER": "共享"},
            "configured",
        ),
    ):
        environment.update(change)
        response = owner.client.get(BASE, params={"space": OWNER_SPACE})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "private, no-store"
        local, other = response.json()["sources"]
        assert local["source"] == "local" and local["state"] == "configured"
        assert other == {
            "source": "remote",
            "state": state,
            "write": "off",
            "actions": list(cloud.REMOTE_ACTIONS) if state == "configured" else [],
        }
        assert "readable" not in response.text
        assert all(value not in response.text for value in (*environment.values(), str(root)))
        assert root.exists() == existed
    head = owner.client.head(BASE)
    assert head.status_code == 200 and not head.content


def test_owner_creation_read_search_append_and_conflict_do_not_switch_source(owner):
    first = post(owner, WRITE, CREATE)
    assert first.status_code == 200
    assert first.json()["created"] is True and first.json()["path"] == NOTE
    assert "正文" not in first.text
    note = post(owner, QUERY, READ).json()
    assert note["source"] == "local" and note["writable"] and not note["truncated"]
    assert note["rev"] and note["rev"] == first.json()["rev"]
    assert "正文" in note["text"]
    append = {**CREATE, "action": "append", "rev": note["rev"], "text": "补充"}
    changed = post(owner, WRITE, append)
    assert changed.status_code == 200 and changed.json()["created"] is False
    assert changed.json()["rev"] != note["rev"]
    assert_error(post(owner, WRITE, CREATE), 409, "conflict")
    assert_error(post(owner, WRITE, append), 409, "conflict")
    found = post(owner, QUERY, {"source": "local", "action": "search", "query": "补充"})
    assert found.status_code == 200 and found.json()["items"][0]["path"] == NOTE
    assert found.request.url.query == b""
    assert_error(post(owner, QUERY, {**READ, "source": "remote"}), 409, "unconfigured")
    assert_error(post(owner, WRITE, {**append, "source": "remote"}), 409, "unconfigured")
    assert post(owner, QUERY, READ).json()["text"].count("补充") == 1


def test_no_authority_no_body_no_child_initialization(owner, monkeypatch):
    root = owner.app
    project = root.identities.create_project(OWNER_ID, "合成项目")
    invite = root.identities.create_member_invite(OWNER_ID, project.id, role="owner")
    other = root.identities.redeem_member(invite.code, label="合成人员").principal
    personal = root.identities.personal_space(other.id)
    root.db.execute("UPDATE principals SET is_admin = 1 WHERE id = ?", (other.id,))

    def forbidden(*args, **kwargs):
        pytest.fail("An unauthorized request tried to access a vault or another app.")

    monkeypatch.setattr(cloud, "CloudVault", forbidden)
    monkeypatch.setattr(root.collaboration, "get", forbidden)
    guest = Web(root)
    try:
        for endpoint in (QUERY, WRITE):
            assert_error(
                guest.client.post(endpoint, content="bad", headers=guest.write),
                401,
                "not_signed_in",
            )
        assert_error(guest.client.get(BASE), 401, "not_signed_in")
        guest.client.cookies.set("pa_session", root.web_auth.create_session(other.id).token)
        for browser, spaces in (
            (owner, [project.id, personal.id, ""]),
            (guest, [None, project.id, personal.id, OWNER_SPACE]),
        ):
            for space in spaces:
                params = {"space": space} if space is not None else {}
                assert_error(browser.client.get(BASE, params=params), 403, "forbidden")
                for endpoint in (QUERY, WRITE):
                    response = browser.client.post(
                        endpoint, content="bad", headers=browser.write, params=params
                    )
                    assert_error(response, 403, "forbidden")
        assert_error(
            owner.client.get(BASE, params={"space": [project.id, OWNER_SPACE]}), 403, "forbidden"
        )
    finally:
        guest.client.close()


@pytest.mark.parametrize("endpoint", [QUERY, WRITE])
def test_owner_posts_require_origin_marker_and_json(owner, endpoint):
    data = READ if endpoint == QUERY else CREATE
    for headers in (
        {"Origin": owner.origin},
        {"X-PA": "1"},
        {**owner.write, "Origin": "https://elsewhere.invalid"},
        {**owner.write, "Sec-Fetch-Site": "cross-site"},
    ):
        response = owner.client.post(endpoint, json=data, headers=headers)
        assert response.status_code == 403
        assert "no-store" in response.headers["cache-control"]
    assert_error(
        owner.client.post(endpoint, headers=owner.write, content=json.dumps(data)),
        400,
        "invalid_request",
    )
    assert_error(post(owner, endpoint, data, params={"path": NOTE}), 400, "invalid_request")
    assert not (owner.app.vault.root / NOTE).exists()


def test_ambiguous_headers_and_redirects_never_replay_private_requests(owner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("An ambiguous request reached an adapter.")

    monkeypatch.setattr(cloud, "CloudVault", forbidden)
    for route, data in ((QUERY, READ), (WRITE, CREATE)):
        for duplicate in (
            ("Origin", "https://elsewhere.invalid"),
            ("X-PA", "0"),
            ("Sec-Fetch-Site", "cross-site"),
            ("Content-Type", "text/plain"),
        ):
            headers = [
                *owner.write.items(),
                ("Sec-Fetch-Site", "same-origin"),
                ("Content-Type", "application/json"),
                duplicate,
            ]
            assert_error(
                owner.client.post(route, headers=headers, json=data), 400, "invalid_request"
            )
        response = post(owner, route + "/", data)
        assert_error(response, 400, "invalid_request")
        assert "location" not in response.headers
    assert_error(owner.client.get(BASE + "/"), 400, "invalid_request")


def test_strict_bodies_never_reach_the_adapter_or_expose_bad_input(owner, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("An invalid body reached the adapter.")

    monkeypatch.setattr(cloud, "CloudVault", forbidden)
    bad = [
        {},
        {"action": "check"},
        {"source": "local"},
        {**READ, "source": "other"},
        {**READ, "action": "delete"},
        {**READ, "path": "目录/../a.md"},
        {**READ, "path": "a%2fb.md"},
        {**READ, "path": ".hidden/a.md"},
        {**READ, "path": "/绝对.md"},
        {**READ, "path": "x.txt"},
        {**READ, "path": ""},
        {**READ, "url": "https://bad.invalid"},
        {**READ, "actor": OWNER_ID},
        {**READ, "guard": True},
        {**READ, "action": "check"},
        {**READ, "action": "daily"},
        {**READ, "query": ""},
        {**READ, "action": "search", "query": "  "},
        {**READ, "action": "search", "query": "查" * 201},
        {**READ, "limit": 20},
    ]
    listing = {"source": "remote", "action": "list"}
    for key, values in (("limit", [0, 51, False, 2.0, "2"]), ("offset", [-1, 5001, True, "2"])):
        bad.extend({**listing, key: value} for value in values)
    for data in bad:
        assert_error(post(owner, QUERY, data), 400, "invalid_request")
    for data in (
        {key: value for key, value in CREATE.items() if key != "confirm"},
        *({**CREATE, "confirm": x} for x in (None, False, 1, "true", [])),
        {**CREATE, "text": " "},
        {**CREATE, "text": 42},
        {**CREATE, "action": "append"},
        {**CREATE, "action": "replace"},
        {**CREATE, "rev": "stale"},
        {**CREATE, "action": "append", "rev": "v\r\n"},
        {**CREATE, "action": "append", "rev": "v" * 257},
        {**CREATE, "token": "synthetic-never-echo"},
        {**CREATE, "space": OWNER_SPACE},
        {**CREATE, "path": "dir\\a.md"},
    ):
        assert_error(post(owner, WRITE, data), 400, "invalid_request")
    headers = {**owner.write, "Content-Type": "application/json"}
    for raw in (
        b"not json",
        b"[]",
        b"\xff",
        b'{"confirm":false,' + json.dumps(CREATE).encode()[1:],
    ):
        assert_error(owner.client.post(WRITE, headers=headers, content=raw), 400, "invalid_request")


def test_the_envelope_is_larger_only_on_the_exact_write_route(owner):
    limit = body_limit_for(owner.app)
    assert limit("POST", WRITE) == 416 * 1024
    for path in (BASE, QUERY, WRITE + "/", WRITE + "-other", "/api/v3/vault/note"):
        assert limit("POST", path) == 64 * 1024
    assert limit("GET", WRITE) == 64 * 1024
    text = "字" * 21845 + "!"
    assert len(text.encode()) == 65536
    assert_error(post(owner, WRITE, {**CREATE, "text": text + "!"}), 413, "too_large")
    assert not (owner.app.vault.root / NOTE).exists()
    raw = json.dumps({**CREATE, "text": text}).encode()
    headers = {**owner.write, "Content-Type": "application/json"}
    assert len(raw) > 65536
    assert owner.client.post(WRITE, headers=headers, content=raw).status_code == 200
    assert post(owner, QUERY, READ).json()["text"].strip() == text
    large = b" " * (416 * 1024 + 1)
    assert owner.client.post(WRITE, content=large, headers=headers).status_code == 413
    assert (
        owner.client.post(
            WRITE, content=iter([large[:-1], large[-1:]]), headers=headers
        ).status_code
        == 413
    )


def change_access(owner, change):
    root = owner.app
    if change == "session":
        root.web_auth.revoke_token(owner.token())
    elif change == "principal":
        root.db.execute(
            "UPDATE principals SET authz_version = authz_version + 1 WHERE id = ?", (OWNER_ID,)
        )
    elif change == "membership":
        root.db.execute(
            "UPDATE memberships SET version = version + 1 WHERE space_id = ?", (OWNER_SPACE,)
        )
    elif change == "admin":
        root.db.execute("UPDATE principals SET is_admin = 0 WHERE id = ?", (OWNER_ID,))
    elif change == "role":
        root.db.execute("UPDATE memberships SET role='member' WHERE space_id = ?", (OWNER_SPACE,))
    else:
        raise AssertionError(change)


def asgi(owner):
    return AsyncClient(
        transport=ASGITransport(app=owner.client.app),
        base_url=owner.origin,
        headers={**owner.write, "Content-Type": "application/json"},
        cookies={"pa_session": owner.token()},
    )


@pytest.mark.parametrize("change", ["session", "principal", "membership", "admin", "role"])
async def test_change_while_reading_the_body_stops_work_before_validation(
    owner, monkeypatch, change
):
    def forbidden(*args, **kwargs):
        pytest.fail("The revoked request reached an adapter.")

    monkeypatch.setattr(cloud, "CloudVault", forbidden)

    async def slow_body():
        yield b"{"
        change_access(owner, change)
        yield b"not valid JSON"

    async with asgi(owner) as client:
        response = await client.post(WRITE, content=slow_body())
    if change in ("session", "principal"):
        assert_error(response, 401, "not_signed_in")
    else:
        assert_error(response, 403, "forbidden")


@pytest.mark.parametrize("endpoint", [QUERY, WRITE])
@pytest.mark.parametrize("change", ["session", "membership", "admin"])
def test_adapter_guard_and_final_response_both_recheck_owner(owner, monkeypatch, endpoint, change):
    checks = []

    async def paused(self, *, guard, **data):
        checks.append(guard())
        await asyncio.sleep(0)
        change_access(owner, change)
        checks.append(guard())
        if endpoint == WRITE:
            return {**READ, "action": "create", "created": True, "rev": "never-visible"}
        return {
            **READ,
            "text": "never-visible",
            "rev": "old",
            "title": "笔记",
            "writable": True,
            "truncated": False,
        }

    monkeypatch.setattr(cloud.CloudVault, "write" if endpoint == WRITE else "query", paused)
    response = post(owner, endpoint, CREATE if endpoint == WRITE else READ)
    assert checks == [True, False]
    assert "never-visible" not in response.text
    if change == "session":
        assert_error(response, 401, "not_signed_in")
    else:
        assert_error(response, 403, "forbidden")


async def test_two_simultaneous_confirmations_never_append_twice(owner):
    async with asgi(owner) as client:
        first = await client.post(WRITE, json=CREATE)
        append = {**CREATE, "text": "只写一遍", "action": "append", "rev": first.json()["rev"]}
        pair = await asyncio.gather(
            client.post(WRITE, json=append), client.post(WRITE, json=append)
        )
        assert sorted(r.status_code for r in pair) == [200, 409]
        read = await client.post(QUERY, json=READ)
        assert read.json()["text"].count("只写一遍") == 1


async def test_anonymous_requests_do_not_even_consume_a_streamed_body(owner):
    async def unexpected():
        pytest.fail("Authentication must precede reading the body.")
        yield b""

    async with AsyncClient(
        transport=ASGITransport(app=owner.client.app),
        base_url=owner.origin,
        headers={**owner.write, "Content-Type": "application/json"},
    ) as client:
        for endpoint in (QUERY, WRITE):
            assert_error(await client.post(endpoint, content=unexpected()), 401, "not_signed_in")


def test_owner_can_browse_paginate_and_follow_only_visible_relations(owner):
    notes = (
        (NOTE, "# 笔记\n\n- [ ] 核对\n\n#标记\n"),
        ("wiki/索引.md", "# 索引\n\n[[笔记]]\n"),
    )
    for path, text in notes:
        assert post(owner, WRITE, {**CREATE, "path": path, "text": text}).status_code == 200
    listing = {"source": "local", "action": "list", "path": "wiki", "limit": 1}
    first = post(owner, QUERY, listing).json()
    assert first["truncated"] and len(first["items"]) == 1
    second = post(owner, QUERY, {**listing, "offset": first["next_offset"]}).json()
    assert second["next_offset"] is None and len(second["items"]) == 1
    assert {page["items"][0]["path"] for page in (first, second)} == {path for path, _ in notes}
    linked = post(owner, QUERY, {**READ, "action": "backlinks"}).json()
    assert linked["items"][0]["path"] == "wiki/索引.md"
    tasks = post(owner, QUERY, {"source": "local", "action": "tasks"}).json()
    assert tasks["items"][0]["kind"] == "task" and tasks["items"][0]["done"] is False
    assert tasks["items"][0]["line"] >= 1 and tasks["items"][0]["title"] == "核对"
    tags = post(owner, QUERY, {"source": "local", "action": "tags"}).json()
    assert any(row["kind"] == "tag" and row["title"] == "标记" for row in tags["items"])


def test_remote_is_explicit_and_errors_never_echo_or_trigger_fallback(
    owner, environment, monkeypatch, caplog
):
    from personal_agent.obsidian.remote import RemoteVault

    environment.update(
        PA_OBSIDIAN_REMOTE_URL="https://gateway.invalid",
        PA_OBSIDIAN_REMOTE_TOKEN="synthetic-token",
        PA_OBSIDIAN_REMOTE_FOLDER="隔离分享",
        PA_OBSIDIAN_REMOTE_WRITE="ask",
    )
    calls = []

    async def query(self, action, *, guard, **kwargs):
        calls.append((action, guard()))
        if action == "check":
            return {"readable": True, "write": "ask"}
        raise RuntimeError("gateway.invalid/隔离分享 synthetic-token never-log-this")

    async def write(self, action, *, guard, **kwargs):
        calls.append((action, guard()))
        raise TimeoutError("never-log-this")

    monkeypatch.setattr(RemoteVault, "query", query)
    monkeypatch.setattr(RemoteVault, "write", write)
    assert owner.client.get(BASE).json()["sources"][1]["state"] == "configured"
    assert calls == []
    checked = post(owner, QUERY, {"source": "remote", "action": "check"})
    assert checked.json() == {
        "source": "remote",
        "action": "check",
        "readable": True,
        "write": "ask",
    }
    assert_error(post(owner, QUERY, {**READ, "source": "remote"}), 502, "unavailable")
    assert_error(post(owner, WRITE, {**CREATE, "source": "remote"}), 500, "write_unknown")
    assert calls == [("check", True), ("read", True), ("create", True)]
    assert not (owner.app.vault.root / NOTE).exists()
    for marker in ("never-log-this", "gateway.invalid", "synthetic-token", "隔离分享"):
        assert marker not in caplog.text


@pytest.mark.parametrize(
    "reason,status", [("timeout", 504), ("not_found", 404), ("read_only", 409)]
)
def test_only_safe_error_codes_cross_the_boundary(owner, monkeypatch, reason, status):
    async def fail(self, **kwargs):
        raise cloud.CloudError(reason)

    monkeypatch.setattr(cloud.CloudVault, "query", fail)
    assert_error(post(owner, QUERY, READ), status, reason)


@pytest.mark.parametrize("endpoint", [QUERY, WRITE])
def test_source_denial_keeps_the_owner_session_but_never_hides_revocation(
    owner, monkeypatch, endpoint
):
    revoked = False

    async def deny(self, **kwargs):
        if revoked:
            change_access(owner, "membership")
        raise cloud.CloudError("forbidden")

    monkeypatch.setattr(cloud.CloudVault, "write" if endpoint == WRITE else "query", deny)
    data = CREATE if endpoint == WRITE else READ
    assert_error(post(owner, endpoint, data), 400, "unsafe")
    assert owner.client.get(BASE).status_code == 200
    revoked = True
    assert_error(post(owner, endpoint, data), 403, "forbidden")


def test_excluded_folder_does_not_reveal_a_note_or_sign_the_owner_out(make_app):
    site = Web(make_app(config=Config(vault=VaultConfig(exclude=["wiki"]))))
    try:
        site.pair()
        assert_error(post(site, QUERY, READ), 400, "unsafe")
        assert_error(post(site, WRITE, CREATE), 400, "unsafe")
        assert site.client.get(BASE).status_code == 200
        assert not (site.app.vault.root / NOTE).exists()
    finally:
        site.client.close()


def test_malformed_or_cross_source_replies_are_not_sent_to_the_browser(owner, monkeypatch, caplog):
    async def forged_query(self, **kwargs):
        return {"source": "remote", "action": "check", "readable": True, "write": "ask"}

    async def forged_receipt(self, **kwargs):
        return {
            "source": "local",
            "action": "create",
            "path": NOTE,
            "rev": "",
            "created": True,
            "token": "never-return-this",
        }

    def forged_status(self):
        return {"sources": [], "url": "https://never-return-this.invalid"}

    monkeypatch.setattr(cloud.CloudVault, "query", forged_query)
    monkeypatch.setattr(cloud.CloudVault, "write", forged_receipt)
    monkeypatch.setattr(cloud.CloudVault, "status", forged_status)
    assert_error(owner.client.get(BASE), 502, "unavailable")
    assert_error(post(owner, QUERY, {"source": "local", "action": "check"}), 502, "unavailable")
    assert_error(post(owner, WRITE, CREATE), 500, "write_unknown")
    assert "never-return-this" not in caplog.text


def test_a_truncated_result_is_read_only_and_paths_in_results_stay_relative(owner, monkeypatch):
    response = {
        **READ,
        "text": "部分",
        "title": "标题",
        "truncated": True,
        "writable": True,
        "rev": "old",
    }

    async def reply(self, **kwargs):
        return response

    monkeypatch.setattr(cloud.CloudVault, "query", reply)
    result = post(owner, QUERY, READ).json()
    assert not result["writable"] and not result["rev"]
    response["backlinks"] = ["../outside.md"]
    assert_error(post(owner, QUERY, READ), 502, "unavailable")
    listing = {"source": "local", "action": "list"}
    response = {
        **listing,
        "items": [{"kind": "note", "path": "/outside.md", "title": "outside"}],
        "truncated": False,
        "next_offset": None,
    }
    assert_error(post(owner, QUERY, listing), 502, "unavailable")


@pytest.mark.parametrize(
    "mode",
    [
        "RAILWAY_SERVICE_ID",
        "RAILWAY_PUBLIC_DOMAIN",
        "PA_CONTROL_ONLY",
        "public",
        "forwarded",
        "lan",
    ],
)
def test_hosted_or_public_legacy_vault_never_gives_the_browser_a_desktop_path(
    make_app, monkeypatch, mode
):
    headers = {}
    web = WebConfig()
    if mode == "public":
        web = WebConfig(public_url="https://workspace.invalid")
    elif mode == "lan":
        web = WebConfig(host="0.0.0.0")
    elif mode == "forwarded":
        headers["X-Forwarded-Host"] = "workspace.invalid"
    else:
        monkeypatch.setenv(mode, "1")
    app = make_app(config=Config(web=web))
    site = Web(app)
    try:
        site.pair()
        path = "/api/v3/vault/note"
        saved = site.client.post(
            path,
            headers={**site.write, **headers},
            json={"path": NOTE, "text": "正文", "mode": "create"},
        )
        opened = site.client.get(path, params={"path": NOTE}, headers=headers)
        status = site.client.get("/api/v3/vault", headers=headers)
        root = str(app.vault.root)
        for response in (saved, opened, status):
            assert response.status_code == 200
            assert root not in response.text and quote(root, safe="") not in response.text
            assert "obsidian://" not in response.text
        assert status.json()["root"] is None
        for response in (saved, opened):
            assert response.json()["note"]["obsidian"] is None
            assert response.json()["note"]["path"] == NOTE
    finally:
        site.client.close()


async def test_a_nonlocal_peer_cannot_get_a_desktop_uri_via_a_loopback_host_header(owner):
    assert post(owner, WRITE, CREATE).status_code == 200
    async with AsyncClient(
        transport=ASGITransport(app=owner.client.app, client=("192.0.2.1", 54321)),
        base_url=owner.origin,
        cookies={"pa_session": owner.token()},
    ) as client:
        status = await client.get("/api/v3/vault")
        opened = await client.get("/api/v3/vault/note", params={"path": NOTE})
    assert status.json()["root"] is None
    assert opened.json()["note"]["obsidian"] is None


def test_disabled_local_vault_still_has_a_passive_remote_status(make_app):
    site = Web(make_app(config=Config(vault=VaultConfig(enabled=False))))
    try:
        site.pair()
        local, remote = site.client.get(BASE).json()["sources"]
        assert local == {"source": "local", "state": "disabled", "actions": [], "write": "off"}
        assert remote["state"] == "unconfigured"
        assert_error(post(site, QUERY, READ), 409, "disabled")
        assert_error(post(site, WRITE, CREATE), 409, "disabled")
    finally:
        site.client.close()


def test_schema_exposes_only_the_owner_space_and_explicit_operation_bodies():
    schema = document()
    for path, method in ((BASE, "get"), (QUERY, "post"), (WRITE, "post")):
        operation = schema["paths"][path][method]
        assert operation["security"] == [{"browserSession": []}]
        query = [p for p in operation["parameters"] if p["in"] == "query"]
        assert [p["name"] for p in query] == ["space", "page_context"]
        assert query[0]["schema"]["const"] == OWNER_SPACE
        assert query[1]["required"] is False
        assert query[1]["schema"] == {"type": "string", "pattern": "^[a-f0-9]{32}$"}
        assert {"401", "403", "500", "502", "504"} <= operation["responses"].keys()
        if method == "post":
            assert any(p["name"] == "X-PA" and p["required"] for p in operation["parameters"])
            ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
            model = schema["components"]["schemas"][ref.rsplit("/", 1)[1]]
            assert model["additionalProperties"] is False
            assert {"source", "action"} <= set(model["required"])
            assert not {"url", "token", "actor", "guard", "space"} & model["properties"].keys()
    change = schema["components"]["schemas"]["ObsidianWrite"]
    assert change["properties"]["confirm"]["const"] is True
    assert "confirm" in change["required"]
