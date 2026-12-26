"""Exercise both vaults through ASGI, with an in-memory Obsidian 5.6 peer.

从页面的真实路由验证两种笔记来源。仅网关传输使用内存替身。
"""

from __future__ import annotations

from contextlib import closing
from urllib.parse import quote

import httpx
import pytest

from personal_agent.config import Config, ObsidianConfig, VaultConfig
from personal_agent.obsidian import remote_transport
from web_fake import Web


@pytest.mark.parametrize("deployment", ["railway", "public", "desktop"])
def test_only_the_local_desktop_receives_paths_and_open_links(make_app, monkeypatch, deployment):
    for key in (
        "RAILWAY_ENVIRONMENT",
        "RAILWAY_ENVIRONMENT_ID",
        "RAILWAY_SERVICE_ID",
        "RAILWAY_DEPLOYMENT_ID",
        "RAILWAY_PRIVATE_DOMAIN",
        "PA_CONTROL_ONLY",
        "RAILWAY_PROJECT_ID",
        "RAILWAY_PUBLIC_DOMAIN",
        "PA_WEB_PUBLIC_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    if deployment == "railway":
        monkeypatch.setenv("RAILWAY_ENVIRONMENT", "acceptance")
        monkeypatch.setenv("RAILWAY_SERVICE_ID", "synthetic")
    public_url = "https://studio.example.invalid" if deployment == "public" else None
    app = make_app()
    owner = Web(app, public_url=public_url)
    with closing(owner.client) as client:
        owner.pair()
        path = "wiki/留在服务器.md"
        saved = client.post(
            "/api/v3/vault/note",
            json={"mode": "create", "path": path, "text": "一行合成笔记"},
            headers=owner.write,
        )
        read = client.get("/api/v3/vault/note", params={"path": path})
        status = client.get("/api/v3/vault")
        assert [r.status_code for r in (status, saved, read)] == [200, 200, 200]
        root = str(app.vault.root)
        actual = [
            status.json().get("root"),
            *(r.json()["note"].get("obsidian") for r in (saved, read)),
        ]
        assert all(r.json()["note"]["path"] == path for r in (saved, read))
        if deployment == "desktop":
            link = "obsidian://open?path=" + quote(str(app.vault.root / path), safe="")
            assert actual == [root, link, link]
        else:
            assert [bool(value) for value in actual] == [False, False, False]
            for response in (status, saved, read):
                assert all(
                    s not in response.text for s in (root, quote(root, safe=""), "obsidian://")
                )


API = "/api/v3/obsidian"
ORIGIN = "https://notes.example.invalid"
SHARE = "合成共享区"
PREFIX = f"/vault/{SHARE}/"
NOTE = "wiki/工作 日志.md"
TWIN = "wiki/另一篇.md"
PRIVATE = "wiki/私人记录.md"
MARKER = "仅用于离线验收的私密正文"
BODY = "一条远端记录"
LOCAL = "一条服务器记录"


class Peer:
    """Simulate the required 5.6 routes in memory.

    仅在内存中模拟用到的 5.6 接口。
    """

    def __init__(self):
        self.docs = {NOTE: BODY, TWIN: BODY, PRIVATE: "---\nprivate: true\n---\n" + MARKER}
        self.calls = []
        self.writes = []
        self.revisions = {}
        self.version = "5.6.0"
        self.weak = False
        self.on_note = None
        self.note_denial = None
        self.outcome = "ok"
        self.credential = "fixture-" + "gateway-only"

    def etag(self, text):
        number = self.revisions.setdefault(text, len(self.revisions) + 1)
        return f'"v{number}"'

    def handle(self, req):
        url, method = req.url, req.method
        assert (url.scheme, url.host, url.port) == ("https", "notes.example.invalid", None)
        assert not url.query and not url.fragment and not req.headers.get("cookie")
        assert req.headers["authorization"] == "Bearer " + self.credential
        self.calls.append((method, url.path))
        if url.path == "/":
            assert method == "GET"
            return httpx.Response(
                200,
                json={
                    "status": "OK",
                    "authenticated": True,
                    "service": "Obsidian Local REST API",
                    "manifest": {"id": "obsidian-local-rest-api", "version": self.version},
                    "versions": {"self": self.version},
                },
            )
        assert url.path.startswith(PREFIX)
        assert url.raw_path == quote(url.path, safe="/").encode()
        key = url.path.removeprefix(PREFIX)
        if url.path.endswith("/"):
            assert method == "GET"
            files = set()
            for name in self.docs:
                if name.startswith(key):
                    base, sep, _ = name.removeprefix(key).partition("/")
                    files.add(base + sep)
            return httpx.Response(200, json={"files": sorted(files)})

        old = self.docs.get(key)
        if method == "GET":
            if old is None:
                return httpx.Response(404)
            if self.on_note:
                self.on_note()
            if self.note_denial:
                return httpx.Response(self.note_denial, text=MARKER)
            return httpx.Response(
                200,
                content=old.encode(),
                headers={
                    "Content-Type": "text/markdown",
                    "ETag": ("W/" if self.weak else "") + self.etag(old),
                },
            )

        assert req.headers["content-type"].startswith("text/markdown")
        self.writes.append((method, key))
        text = req.content.decode()
        if method == "PUT":
            assert req.headers["if-none-match"] == "*" and "if-match" not in req.headers
            if old is not None:
                return httpx.Response(412)
            self.docs[key] = text
        else:
            assert method == "POST" and old is not None and "if-none-match" not in req.headers
            assert req.headers["if-match"] == self.etag(old)
            if self.outcome == "concurrent":
                self.docs[key] = "另一个窗口保存的版本"
                return httpx.Response(412)
            self.docs[key] = old + ("" if old.endswith("\n") else "\n") + text

        if self.outcome == "lost":
            raise httpx.ReadError("synthetic acknowledgement lost", request=req)
        return httpx.Response(204, headers={"ETag": self.etag(self.docs[key])})


@pytest.fixture
def session(make_app, monkeypatch):
    peer = Peer()
    for name, value in {
        "URL": ORIGIN,
        "TOKEN": peer.credential,
        "FOLDER": SHARE,
        "WRITE": "ask",
    }.items():
        monkeypatch.setenv("PA_OBSIDIAN_REMOTE_" + name, value)
    monkeypatch.setattr(
        remote_transport, "GuardedTransport", lambda policy: httpx.MockTransport(peer.handle)
    )
    app = make_app(
        config=Config(
            vault=VaultConfig(exclude=["排除"]), obsidian=ObsidianConfig(read_only=["档案"])
        )
    )
    owner = Web(app)
    with closing(owner.client):
        owner.pair()
        yield owner, peer


def call(web, source, action, *, status=200, space=None, **kwargs):
    suffix = "/write" if action in ("create", "append") else "/query"
    response = web.client.post(
        API + suffix,
        params={"space": space} if space else {},
        json={"source": source, "action": action, **kwargs},
        headers=web.write,
    )
    assert response.status_code == status, (action, status, response.status_code)
    result = response.json()
    if status == 200:
        assert (result["source"], result["action"]) == (source, action)
    else:
        assert set(result) == {"error"}
    return result


def test_owner_only_and_passive_even_with_a_configured_peer(session):
    web, peer = session
    app = web.app
    result = web.client.get(API)
    assert result.status_code == 200
    assert [(s["source"], s["state"], s["write"]) for s in result.json()["sources"]] == [
        ("local", "configured", "ask"),
        ("remote", "configured", "ask"),
    ]
    assert all(term not in result.text for term in (ORIGIN, SHARE, peer.credential, "readable"))
    directory = app.identities
    project = directory.create_project("owner", "协作验收")
    invitation = directory.create_member_invite("owner", project.id)
    member = directory.redeem_member(invitation.code, label="另一位成员").principal
    user = Web(app)
    with closing(user.client):
        assert_access_denied(user, None, 401, "not_signed_in")
        user.client.cookies.set("pa_session", app.web_auth.create_session(member.id).token)
        own = directory.personal_space(member.id)
        for client, space in (
            (web, project.id),
            (user, own.id),
            (user, project.id),
            (user, app.space_id),
        ):
            assert_access_denied(client, space, 403, "forbidden")
    assert peer.calls == []
    assert not (app.vault.root / "wiki/新建.md").exists()


def assert_access_denied(web, space, status, error):
    expected = {"error": error}
    response = web.client.get(API, params={"space": space} if space else {})
    assert response.status_code == status and response.json() == expected
    for source in ("local", "remote"):
        assert call(web, source, "check", space=space, status=status) == expected
        result = call(
            web,
            source,
            "create",
            space=space,
            path="wiki/新建.md",
            text="测试",
            confirm=True,
            status=status,
        )
        assert result == expected


def test_same_path_requires_its_own_source_and_revision(session):
    web, peer = session
    call(web, "local", "create", path=NOTE, text=LOCAL, confirm=True)
    local = call(web, "local", "read", path=NOTE)
    assert LOCAL in local["text"] and peer.calls == []
    remote = call(web, "remote", "read", path=NOTE)
    assert remote["text"] == BODY and remote["writable"]
    assert remote["rev"] and remote["rev"] != local["rev"]
    for source, path, rev in [
        ("remote", NOTE, local["rev"]),
        ("local", NOTE, remote["rev"]),
        ("remote", TWIN, remote["rev"]),
    ]:
        result = call(
            web, source, "append", path=path, text="拒绝错配", rev=rev, confirm=True, status=409
        )
        assert result["error"] == "conflict"
    assert not peer.writes
    call(web, "remote", "append", path=NOTE, text="追加一次", rev=remote["rev"], confirm=True)
    assert call(web, "remote", "read", path=NOTE)["text"] == BODY + "\n追加一次"
    assert call(web, "local", "read", path=NOTE)["text"] == local["text"]
    assert peer.docs[TWIN] == BODY and peer.writes == [("POST", NOTE)]


def test_explicit_create_and_confirmed_append_have_no_automatic_retry(session):
    web, peer = session
    path = "wiki/新记录.md"
    call(web, "remote", "create", path=path, text=BODY, confirm=False, status=400)
    assert not peer.calls
    created = call(web, "remote", "create", path=path, text=BODY, confirm=True)
    assert created["created"] and peer.writes == [("PUT", path)]
    rev = call(web, "remote", "read", path=path)["rev"]
    peer.outcome = "lost"
    result = call(
        web, "remote", "append", path=path, rev=rev, text="一次", confirm=True, status=500
    )
    assert result["error"] == "write_unknown"
    assert peer.writes == [("PUT", path), ("POST", path)]
    assert peer.docs[path] == BODY + "\n一次"
    assert peer.calls[-1] == ("POST", PREFIX + path)
    assert call(web, "local", "list")["items"] == []


def test_conflict_after_a_valid_preflight_keeps_the_other_edit(session):
    web, peer = session
    rev = call(web, "remote", "read", path=NOTE)["rev"]
    peer.outcome = "concurrent"
    result = call(
        web, "remote", "append", path=NOTE, rev=rev, text="待追加", confirm=True, status=409
    )
    assert result["error"] == "conflict"
    assert peer.writes == [("POST", NOTE)]
    assert peer.docs[NOTE] == "另一个窗口保存的版本"


@pytest.mark.parametrize("action", ["read", "append"])
def test_revocation_during_the_note_read_suppresses_content_and_commit(session, action):
    web, peer = session
    rev = call(web, "remote", "read", path=NOTE)["rev"]
    token = web.token()
    peer.calls.clear()
    peer.on_note = lambda: web.app.web_auth.revoke_token(token)
    change = {"rev": rev, "confirm": True, "text": "撤权后不能写"} if action == "append" else {}
    result = call(web, "remote", action, path=NOTE, status=401, **change)
    assert result == {"error": "not_signed_in"}
    assert peer.calls[-1] == ("GET", PREFIX + NOTE)
    assert not peer.writes and peer.docs[NOTE] == BODY
    assert web.client.get(API).status_code == 401


@pytest.mark.parametrize(
    ("denial", "change", "status", "error"),
    [
        (401, None, 400, "unsafe"),
        (403, None, 400, "unsafe"),
        (403, "session", 401, "not_signed_in"),
        (403, "membership", 403, "forbidden"),
    ],
)
def test_gateway_denial_cannot_mask_lost_access(session, denial, change, status, error):
    web, peer = session
    rev = call(web, "remote", "read", path=NOTE)["rev"]
    peer.calls.clear()
    peer.note_denial = denial
    if change == "session":
        token = web.token()
        peer.on_note = lambda: web.app.web_auth.revoke_token(token)
    elif change == "membership":
        peer.on_note = lambda: web.app.db.execute(
            "UPDATE memberships SET version = version + 1 WHERE space_id = ?", (web.app.space_id,)
        )
    result = call(
        web,
        "remote",
        "append",
        path=NOTE,
        rev=rev,
        text="应保留的草稿",
        confirm=True,
        status=status,
    )
    assert result == {"error": error}
    assert peer.calls.count(("GET", PREFIX + NOTE)) == 1
    assert not peer.writes and peer.docs[NOTE] == BODY
    if change is None:
        assert web.client.get(API).status_code == 200
        peer.note_denial = None
        assert call(web, "remote", "read", path=NOTE)["text"] == BODY


def test_private_notes_stay_out_of_both_discovery_surfaces_and_the_log(session, caplog):
    web, peer = session
    caplog.set_level("INFO")
    vault = web.app.vault
    vault.put(PRIVATE, peer.docs[PRIVATE])
    vault.put(NOTE, LOCAL)
    peer.docs["排除/私有.md"] = MARKER
    peer.docs["wiki/附件.pdf"] = MARKER
    peer.docs["wiki/.缓存.md"] = MARKER
    for source, paths in (("local", {NOTE}), ("remote", {NOTE, TWIN})):
        listed = call(web, source, "list", path="wiki")
        assert {row["path"] for row in listed["items"]} == paths
        found = call(web, source, "search", query=MARKER)
        assert not found["items"]
        assert all(term not in str(listed) + str(found) for term in (MARKER, PRIVATE, SHARE))
    assert all(
        name not in path
        for _, path in peer.calls
        for name in ("排除/", "附件.pdf", ".缓存.md", MARKER)
    )
    assert not (vault.root / TWIN).exists()
    assert all(value not in caplog.text for value in (MARKER, BODY, peer.credential, SHARE, ORIGIN))


def test_server_volume_and_read_only_folder_obey_the_same_api(session, tmp_path):
    web, peer = session
    vault = web.app.vault
    target = tmp_path / "synthetic.md"
    target.write_text(MARKER, encoding="utf-8")
    vault.put(NOTE, LOCAL)
    linked = "wiki/外部引用.md"
    (vault.root / linked).symlink_to(target)
    result = call(web, "local", "read", path=linked, status=400)
    assert result == {"error": "unsafe"}
    assert LOCAL in call(web, "local", "read", path=NOTE)["text"]
    for source in ("local", "remote"):
        result = call(
            web, source, "create", path="档案/只读.md", text=BODY, confirm=True, status=409
        )
        assert result["error"] == "read_only"
    assert not peer.calls and not (vault.root / "档案/只读.md").exists()
    assert target.read_text(encoding="utf-8") == MARKER


def test_remote_configuration_is_not_a_live_check_or_a_local_fallback(session, monkeypatch):
    web, peer = session
    web.app.vault.put(NOTE, LOCAL)
    monkeypatch.delenv("PA_OBSIDIAN_REMOTE_TOKEN")
    state = web.client.get(API).json()["sources"]
    remote = next(item for item in state if item["source"] == "remote")
    assert remote["state"] == "incomplete" and not remote["actions"] and remote["write"] == "off"
    assert call(web, "remote", "read", path=NOTE, status=409) == {"error": "incomplete"}
    assert LOCAL in call(web, "local", "read", path=NOTE)["text"]
    assert not peer.calls


def test_an_older_plugin_and_a_weak_version_allow_reading_only(session):
    web, peer = session
    peer.version = "5.5.0"
    check = call(web, "remote", "check")
    assert check["readable"] and check["write"] == "off"
    old = call(web, "remote", "read", path=NOTE)
    assert old["text"] == BODY and not old["writable"]
    peer.version = "5.6.0"
    current = call(web, "remote", "read", path=NOTE)
    assert current["writable"]
    peer.weak = True
    weak = call(web, "remote", "read", path=NOTE)
    assert not weak["writable"] and weak["text"] == BODY
    result = call(
        web,
        "remote",
        "append",
        path=NOTE,
        text="远端只读",
        rev=current["rev"],
        confirm=True,
        status=409,
    )
    assert result["error"] == "read_only"
    assert not peer.writes and peer.docs[NOTE] == BODY


def test_bounded_search_resumes_across_a_stable_share_without_duplication(session):
    web, peer = session
    peer.docs = {f"wiki/笔记{i:03}.md": f"检索样本 {i}" for i in range(82)}
    seen = []
    offset = 0
    for _ in range(5):
        peer.calls.clear()
        page = call(web, "remote", "search", query="检索样本", limit=50, offset=offset)
        assert 1 <= len(peer.calls) <= 40
        assert all(method == "GET" and "检索样本" not in path for method, path in peer.calls)
        seen.extend(row["path"] for row in page["items"])
        if not page["truncated"]:
            assert page["next_offset"] is None
            break
        assert page["next_offset"] is not None and page["next_offset"] > offset
        offset = page["next_offset"]
    assert not page["truncated"] and offset
    assert len(seen) == len(set(seen)) == len(peer.docs)
    assert set(seen) == set(peer.docs)


def test_write_limit_is_utf8_bytes_even_when_the_envelope_is_larger(session):
    web, peer = session
    text = "笺" * 21_845 + "\n"
    assert len(text.encode()) == 65_536
    path = "wiki/字节边界.md"
    oversized = call(web, "remote", "create", path=path, text=text + "字", confirm=True, status=413)
    assert oversized == {"error": "too_large"} and not peer.calls
    created = call(web, "remote", "create", path=path, text=text, confirm=True)
    assert created["created"] and peer.docs[path] == text
    assert peer.writes == [("PUT", path)]


def test_long_volume_read_is_truthfully_truncated_and_cannot_be_appended(session):
    web, peer = session
    original = "# 已有长文\n" + ("验收文本\n" * 14_000) + "末尾校验\n"
    web.app.vault.put(NOTE, original)
    note = call(web, "local", "read", path=NOTE)
    assert note["truncated"] and not note["writable"] and not note["rev"]
    assert original.startswith(note["text"]) and len(note["text"]) == 65_536
    assert "末尾校验" not in note["text"]
    assert web.app.vault.read_text(NOTE) == original
    assert not peer.calls
