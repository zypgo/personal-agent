"""Synthetic Local REST API responses, with no credentials, DNS, files or devices.

用合成的 Local REST API 响应验证分享目录边界，不接触真实凭据、网络或笔记。
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import quote

import httpx
import pytest

from personal_agent.collaboration.store import IdentityStore
from personal_agent.config import Config, VaultConfig
from personal_agent.obsidian import remote_transport as wire
from personal_agent.obsidian.cloud import CloudError, CloudVault, OwnerContext
from personal_agent.obsidian.remote import RemoteVault
from personal_agent.security.ssrf import NetPolicy

ORIGIN = "https://notes.example.invalid:8443"
SCOPE = "资料/分享 & 协作"
PREFIX = f"/vault/{SCOPE}/"
ENV = {
    "PA_OBSIDIAN_REMOTE_URL": ORIGIN,
    "PA_OBSIDIAN_REMOTE_TOKEN": "fixture-only",
    "PA_OBSIDIAN_REMOTE_FOLDER": SCOPE,
    "PA_OBSIDIAN_REMOTE_WRITE": "ask",
}


def vault(*, exclude=(), read_only=(), **values):
    return RemoteVault.from_env({**ENV, **values}, exclude=exclude, read_only=read_only)


def allowed():
    return True


async def query(remote, action, path="", *, term="", limit=20, offset=0, guard=allowed):
    return await remote.query(
        action, path=path, query=term, limit=limit, offset=offset, guard=guard
    )


async def create(remote, path, text="已确认", *, guard=allowed):
    return await remote.write("create", path=path, text=text, rev="", guard=guard)


async def append(remote, path, rev, text="追加", *, guard=allowed):
    return await remote.write("append", path=path, text=text, rev=rev, guard=guard)


def etag(text):
    return '"' + hashlib.sha256(text.encode()).hexdigest()[:6] + '"'


class Gateway:
    def __init__(self):
        self.info = {
            "status": "OK",
            "service": "Obsidian Local REST API",
            "authenticated": True,
            "versions": {"self": "5.6.0"},
        }
        self.notes = {"示例.md": "# 标题\n正文"}
        self.extra = []
        self.requests = []
        self.custom = {}

    @property
    def writes(self):
        return [req for req in self.requests if req.method != "GET"]

    def __call__(self, req):
        self.requests.append(req)
        assert req.headers["authorization"] == "Bearer " + ENV["PA_OBSIDIAN_REMOTE_TOKEN"]
        assert req.headers["accept-encoding"] == "identity"
        assert req.url.scheme == "https" and req.url.host == "notes.example.invalid"
        assert req.url.port == 8443 and not req.url.query and not req.url.fragment
        assert not {"cookie", "referer", "proxy-authorization"}.intersection(req.headers)
        assert req.url.path == "/" or req.url.path.startswith(PREFIX)
        assert req.url.raw_path == quote(req.url.path, safe="/").encode()
        route = req.method, req.url.path
        if route in self.custom:
            return self.custom[route](req)
        if req.url.path == "/":
            assert req.method == "GET"
            return httpx.Response(200, json=self.info, headers={"Set-Cookie": "ignored=1"})
        path = req.url.path.removeprefix(PREFIX)
        if req.method == "GET":
            if not path or path.endswith("/"):
                entries = set()
                for key in self.notes:
                    if key.startswith(path):
                        name, sep, _ = key[len(path) :].partition("/")
                        entries.add(name + sep)
                return httpx.Response(
                    200, json={"files": sorted(entries) + (self.extra if not path else [])}
                )
            assert req.headers["accept"] == "text/markdown"
            if path not in self.notes:
                return httpx.Response(404, json={"errorCode": 40400})
            return httpx.Response(
                200,
                content=self.notes[path].encode(),
                headers={
                    "Content-Type": "text/markdown; charset=utf-8",
                    "ETag": etag(self.notes[path]),
                },
            )
        assert req.headers["content-type"].startswith("text/markdown")
        text = req.content.decode()
        if req.method == "POST":
            assert "if-none-match" not in req.headers and path in self.notes
            assert req.headers["if-match"] == etag(self.notes[path])
            if not self.notes[path].endswith("\n"):
                self.notes[path] += "\n"
            self.notes[path] += text
        else:
            assert req.method == "PUT" and path not in self.notes
            assert "if-match" not in req.headers and req.headers["if-none-match"] == "*"
            self.notes[path] = text
        return httpx.Response(204, headers={"ETag": etag(self.notes[path])})


@pytest.fixture
def gateway(monkeypatch):
    gateway = Gateway()

    def transport(policy):
        assert policy == NetPolicy()
        return httpx.MockTransport(gateway)

    monkeypatch.setattr(wire, "GuardedTransport", transport)
    return gateway


def test_status_is_passive_and_does_not_disclose_the_target(monkeypatch):
    monkeypatch.setattr(wire, "GuardedTransport", lambda _: pytest.fail("network during status"))
    empty = RemoteVault.from_env({}, exclude=(), read_only=())
    assert empty.status() == {
        "source": "remote",
        "state": "unconfigured",
        "write": "off",
        "actions": [],
    }
    remote = vault()
    assert remote.status() == {
        "source": "remote",
        "state": "configured",
        "write": "ask",
        "actions": ["check", "list", "search", "read"],
    }
    assert all(
        value not in repr(remote) for value in (ORIGIN, SCOPE, ENV["PA_OBSIDIAN_REMOTE_TOKEN"])
    )
    for mode in ("", "off", "true", "auto", "ASK", " ask"):
        assert vault(PA_OBSIDIAN_REMOTE_WRITE=mode).status()["write"] == "off"
    assert vault(exclude=["资料"]).status()["state"] == "incomplete"
    assert vault(read_only=["资料"]).status()["write"] == "off"


@pytest.mark.parametrize(
    "key, value",
    [
        ("URL", ""),
        ("URL", "http://notes.example.invalid"),
        ("URL", ORIGIN + "/api"),
        ("URL", ORIGIN + "?"),
        ("URL", ORIGIN + "#"),
        ("URL", ORIGIN + "/?key=x"),
        ("URL", "https://a:b@notes.example.invalid/"),
        ("URL", "https://notes.example.invalid:"),
        ("URL", "https://localhost"),
        ("URL", "https://metadata.google.internal"),
        ("URL", "https://metadata.goog"),
        ("URL", "https://127.0.0.1"),
        ("URL", "https://[::ffff:127.0.0.1]"),
        ("URL", "https://169.254.169.254"),
        ("URL", "https://127.1"),
        ("URL", "https://notes.example.invalid/%2e%2e/"),
        ("TOKEN", ""),
        ("TOKEN", "bad\r\nX-Unsafe: 1"),
        ("TOKEN", "Bearer another"),
        ("FOLDER", ""),
        ("FOLDER", "/"),
        ("FOLDER", "x/.."),
        ("FOLDER", "a//b"),
        ("FOLDER", ".obsidian"),
        ("FOLDER", "a%2fb"),
        ("FOLDER", "a.md/heading"),
    ],
)
async def test_bad_configuration_never_makes_a_request(gateway, key, value):
    remote = vault(**{f"PA_OBSIDIAN_REMOTE_{key}": value})
    assert remote.status() == {
        "source": "remote",
        "state": "incomplete",
        "write": "off",
        "actions": [],
    }
    with pytest.raises(CloudError, match=r"^incomplete$"):
        await query(remote, "check")
    assert not gateway.requests


@pytest.mark.parametrize(
    "path",
    [
        "../other.md",
        "a/.secret/n.md",
        "a%252F..%2fother.md",
        "/absolute.md",
        "a\\b.md",
        "x.md/foo.md",
        "windows:stream.md",
        "file.md/heading/section.md",
        "a//b.md",
        "a/.. /b.md",
        "a./b.md",
        "a/\uff0e\uff0e/b.md",
        "a\uff0fb.md",
        "secret\u202e.md",
        "OBSIDI~1/config.md",
        "aux.md",
        "x.png",
        "x.md?view=1",
        "a.md#secret",
        "a\nname.md",
        "a.md/",
        "private/a.md",
        "Archive/Hidden/x.md",
    ],
)
async def test_bad_target_rejected_locally_for_reads_and_writes(gateway, path):
    remote = vault(exclude=["PRIVATE", f"{SCOPE}/archive/hidden"])
    with pytest.raises(CloudError):
        await query(remote, "read", path)
    with pytest.raises(CloudError):
        await create(remote, path)
    assert not gateway.requests


async def test_check_requires_authorized_service_and_real_folder_read(gateway):
    remote = vault()
    assert await query(remote, "check") == {"readable": True, "write": "ask"}
    assert [req.url.path for req in gateway.requests] == ["/", PREFIX]
    gateway.custom["GET", PREFIX] = lambda _: httpx.Response(404)
    with pytest.raises(CloudError, match=r"^not_found$"):
        await query(remote, "check")
    for key, value, error in (
        ("service", "Another service", "unsupported"),
        ("authenticated", 1, "forbidden"),
        ("authenticated", False, "forbidden"),
        ("manifest", {"id": "other", "version": "5.6.0"}, "unsupported"),
    ):
        gateway.requests.clear()
        previous = dict(gateway.info)
        gateway.info[key] = value
        with pytest.raises(CloudError, match=error):
            await query(remote, "check")
        assert [r.url.path for r in gateway.requests] == ["/"]
        gateway.info = previous
    assert remote.status()["state"] == "configured"


async def test_relative_names_filtered_before_display_and_scope_search_keeps_term_local(gateway):
    gateway.notes = {
        ".obsidian/unsafe.md": "x",
        "无关.pdf": "x",
        "忽略/内容.md": "x",
        "已排除/私密.md": "x",
        "记录.md": "# 记录\n素材 Needle",
        "目录/资料 + 样本.md": "---\ntitle: 正文标题\n---\na NeEdLe here",
        "不公开.md": "---\nprivate: true\n---\nneedle",
        "带口令.md": ENV["PA_OBSIDIAN_REMOTE_TOKEN"],
        "地址.md": ORIGIN,
    }
    gateway.extra = ["../", "x/y.md", "a%2fb.md", "记录.md", "x.md/heading/", "a\\b.md"]
    remote = vault(exclude=["忽略", SCOPE + "/已排除"])
    listing = await query(remote, "list")
    assert {item["path"] for item in listing["items"]} == {"记录.md", "目录"}
    assert not listing["truncated"] and listing["next_offset"] is None
    search = await query(remote, "search", term="NEEDLE")
    assert [item["path"] for item in search["items"]] == ["记录.md", "目录/资料 + 样本.md"]
    assert search["items"][1]["title"] == "正文标题"
    assert "NeEdLe" in search["items"][1]["snippet"]
    assert all("needle" not in str(req.url).lower() and not req.content for req in gateway.requests)
    returned = json.dumps([listing, search], ensure_ascii=False)
    for hidden in ("私密", "不公开", "带口令", "地址", SCOPE, ORIGIN):
        assert hidden not in returned
    assert all(
        not any(
            key in req.url.path for key in (".obsidian", "已排除", "忽略", "无关", "x/y", "x.md/")
        )
        for req in gateway.requests
    )
    reqs = len(gateway.requests)
    result = await query(remote, "search", "目录", term="needle")
    assert len(result["items"]) == 1
    assert [req.url.path for req in gateway.requests[reqs:]] == [
        "/",
        PREFIX,
        PREFIX + "目录/",
        PREFIX + "目录/资料 + 样本.md",
    ]


@pytest.mark.parametrize(
    "body",
    [
        "---\nprivate: true\n---\n秘密",
        "\ufeff---\r\nPrivate: YES\r\n---\r\nx",
        "---\nprivate: true",
        "---\nprivate: true\nprivate: false\n---\nx",
        "---\nshared: &props {x: 1}\ncopy: *props\n---\nx",
        "---\na: [\n---\nx",
        "---\n" + "x: a\n" * 300 + "private: true\n---",
        "token: " + "x" * 24,
        ENV["PA_OBSIDIAN_REMOTE_TOKEN"],
        ORIGIN,
        "a\x1b[0m",
        "x\x00y",
    ],
)
async def test_hidden_notes_are_not_listed_searched_created_or_appended(gateway, body):
    remote = vault()
    rev = (await query(remote, "read", "示例.md"))["rev"]
    gateway.notes["示例.md"] = body
    assert (await query(remote, "list"))["items"] == []
    assert (await query(remote, "search", term="示例"))["items"] == []
    with pytest.raises(CloudError, match="unsafe"):
        await query(remote, "read", "示例.md")
    with pytest.raises(CloudError, match="unsafe"):
        await append(remote, "示例.md", rev)
    with pytest.raises(CloudError, match="unsafe"):
        await create(remote, "新建.md", body)
    assert not gateway.writes


@pytest.mark.parametrize("version", [None, "5.4.0", "5.5.9", "5.6", "5.6.0-pre", "5.6.0x", "6.0.0"])
async def test_unknown_or_older_versions_allow_reads_but_never_send_writes(gateway, version):
    gateway.info["versions"]["self"] = version
    remote = vault()
    assert (await query(remote, "check"))["write"] == "off"
    note = await query(remote, "read", "示例.md")
    assert note["text"] and not note["writable"] and not note["rev"]
    with pytest.raises(CloudError, match=r"^read_only$"):
        await create(remote, "新建.md")
    with pytest.raises(CloudError, match=r"^read_only$"):
        await append(remote, "示例.md", "stale")
    assert not gateway.writes


@pytest.mark.parametrize(
    "tag", ["", "*", '"*"', "bare", 'W/"weak"', '"v1", "v2"', '""', '"v1\r\nX: 1"']
)
async def test_no_weak_multiple_or_unsafe_etag_for_append(gateway, tag):
    remote = vault()
    rev = (await query(remote, "read", "示例.md"))["rev"]
    gateway.custom["GET", PREFIX + "示例.md"] = lambda _: httpx.Response(
        200, text="content", headers={"ETag": tag, "Content-Type": "text/markdown"}
    )
    note = await query(remote, "read", "示例.md")
    assert not note["writable"] and note["rev"] == ""
    with pytest.raises(CloudError, match=r"^read_only$"):
        await append(remote, "示例.md", rev)
    assert not gateway.writes


async def test_plain_text_fallback_is_readable_but_cannot_authorize_an_append(gateway):
    remote = vault()
    rev = (await query(remote, "read", "示例.md"))["rev"]
    gateway.custom["GET", PREFIX + "示例.md"] = lambda _: httpx.Response(
        200, text="plain text", headers={"ETag": '"a1b2c3"'}
    )
    note = await query(remote, "read", "示例.md")
    assert note["text"] == "plain text" and not note["writable"] and not note["rev"]
    with pytest.raises(CloudError, match="read_only"):
        await append(remote, "示例.md", rev)
    assert not gateway.writes


async def test_exactly_full_note_never_offers_a_write_that_cannot_fit(gateway):
    gateway.notes["full.md"] = "x" * wire.NOTE_BYTES
    remote = vault()
    note = await query(remote, "read", "full.md")
    assert len(note["text"]) == wire.NOTE_BYTES
    assert not note["writable"] and not note["rev"]
    gateway.notes["full.md"] = gateway.notes["full.md"][:-2]
    note = await query(remote, "read", "full.md")
    assert note["writable"]
    with pytest.raises(CloudError, match="too_large"):
        await append(remote, "full.md", note["rev"], "字")
    assert not gateway.writes


async def test_create_only_in_existing_parent_and_append_after_fresh_read(gateway):
    gateway.notes["子 目录/原有.md"] = "original"
    gateway.info["manifest"] = {"id": "obsidian-local-rest-api", "version": "5.6.0"}
    remote = vault()
    path = "子 目录/研究 + A.md"
    result = await create(remote, path, "初稿")
    assert result == {"path": path, "created": True, "rev": ""}
    assert [req.method for req in gateway.requests] == ["GET", "GET", "GET", "GET", "PUT"]
    assert gateway.requests[-2].url.path == PREFIX + path
    assert gateway.requests[-1].url == gateway.requests[-2].url
    note = await query(remote, "read", path)
    assert note["writable"] and note["rev"] and note["rev"] != etag("初稿")
    assert note["text"] == "初稿" and note["title"] == "研究 + A"
    assert await append(remote, path, note["rev"]) == {"path": path, "created": False, "rev": ""}
    assert gateway.notes[path] == "初稿\n追加"
    assert gateway.writes[-1].headers["if-match"] == etag("初稿")
    with pytest.raises(CloudError, match=r"^conflict$"):
        await append(remote, path, note["rev"])
    with pytest.raises(CloudError, match=r"^conflict$"):
        await create(remote, path)
    with pytest.raises(CloudError, match=r"^not_found$"):
        await create(remote, "缺少父目录/新建.md")
    assert [req.method for req in gateway.writes] == ["PUT", "POST"]


async def test_read_only_and_forged_revisions_do_not_authorize_writes(gateway):
    gateway.notes["别名.md"] = gateway.notes["示例.md"]
    gateway.notes["只读/示例.md"] = gateway.notes["示例.md"]
    remote = vault(read_only=[SCOPE + "/只读"])
    note = await query(remote, "read", "只读/示例.md")
    assert not note["writable"] and not note["rev"]
    gateway.requests.clear()
    with pytest.raises(CloudError, match="read_only"):
        await create(remote, "只读/受限.md")
    with pytest.raises(CloudError, match="read_only"):
        await create(vault(PA_OBSIDIAN_REMOTE_WRITE="off"), "新笔记.md")
    assert not gateway.requests
    note = await query(remote, "read", "示例.md")
    with pytest.raises(CloudError, match="conflict"):
        await append(remote, "别名.md", note["rev"])
    with pytest.raises(CloudError, match="conflict"):
        await append(remote, "示例.md", etag(note["text"]))
    gateway.custom["GET", PREFIX + "示例.md"] = lambda _: httpx.Response(
        200, text="changed", headers={"ETag": etag(note["text"]), "Content-Type": "text/markdown"}
    )
    with pytest.raises(CloudError, match="conflict"):
        await append(remote, "示例.md", note["rev"])
    assert not gateway.writes


@pytest.mark.parametrize("method", ["PUT", "POST"])
@pytest.mark.parametrize(
    "status, code",
    [
        (412, "conflict"),
        (409, "conflict"),
        (500, "write_unknown"),
        (204, "write_unknown"),
        (307, "write_unknown"),
        (200, "write_unknown"),
        (403, "forbidden"),
        (405, "unsupported"),
    ],
)
async def test_conflicts_and_uncertain_results_never_fall_back_or_retry(
    gateway, method, status, code
):
    remote = vault()
    path = "示例.md" if method == "POST" else "新建.md"
    gateway.custom[method, PREFIX + path] = lambda _: httpx.Response(
        status, headers={"Location": "https://redirect.invalid/"}
    )
    with pytest.raises(CloudError, match=r"^" + code + "$"):
        if method == "POST":
            note = await query(remote, "read", path)
            await append(remote, path, note["rev"])
        else:
            await create(remote, path)
    assert [req.method for req in gateway.writes] == [method]
    assert gateway.requests[-1] is gateway.writes[0]


async def test_guard_rechecked_after_preflight_and_when_result_arrives(gateway):
    remote = vault()
    with pytest.raises(CloudError, match="forbidden"):
        await query(remote, "check", guard=lambda: 1)
    assert not gateway.requests
    with pytest.raises(CloudError, match="forbidden"):
        await create(remote, "新建.md", guard=lambda: len(gateway.requests) < 3)
    assert len(gateway.requests) == 3 and not gateway.writes
    gateway.requests.clear()
    with pytest.raises(CloudError, match="forbidden"):
        await query(remote, "read", "示例.md", guard=lambda: len(gateway.requests) < 3)
    assert len(gateway.requests) == 3


async def test_pagination_skips_private_candidates_and_caps_work_per_call(gateway):
    gateway.notes = {f"{i:03}.md": "search" for i in range(88)}
    gateway.notes["001.md"] = "---\nprivate: true\n---\nsearch"
    remote = vault()
    for action in ("list", "search"):
        term = "search" if action == "search" else ""
        start = 0
        found = []
        for _ in range(5):
            gateway.requests.clear()
            result = await query(remote, action, term=term, offset=start, limit=50)
            assert len(gateway.requests) <= wire.MAX_REQUESTS
            found.extend(item["path"] for item in result["items"])
            if not result["truncated"]:
                assert result["next_offset"] is None
                break
            assert start < result["next_offset"] <= 5000
            start = result["next_offset"]
        assert found == [name for name in gateway.notes if name != "001.md"]


async def test_page_indicates_a_hard_walk_limit_and_skips_oversized_notes(gateway):
    gateway.notes = {f"{i:02}/title.md": "present" for i in range(18)}
    gateway.notes["huge.md"] = "a" * (wire.NOTE_BYTES + 1)
    remote = vault()
    first = await query(remote, "search", term="present")
    assert first["truncated"] and first["next_offset"] is None
    assert 0 < len(first["items"]) < 18
    with pytest.raises(CloudError, match="too_large"):
        await query(remote, "read", "huge.md")


async def test_owner_facade_requires_confirmation_and_never_needs_a_hosted_vault(
    gateway, db, clock
):
    owner = OwnerContext(
        config=Config(vault=VaultConfig(enabled=False)),
        identities=IdentityStore(db, clock),
    )
    cloud = CloudVault(owner, environ=ENV)
    assert [row["state"] for row in cloud.status()["sources"]] == ["disabled", "configured"]
    with pytest.raises(CloudError, match="forbidden"):
        await cloud.write(
            "remote", "create", path="One.md", text="Hello", confirm=False, guard=allowed
        )
    assert not gateway.requests
    made = await cloud.write(
        "remote", "create", path="One.md", text="Hello", confirm=True, guard=allowed
    )
    assert made == {
        "source": "remote",
        "action": "create",
        "path": "One.md",
        "created": True,
        "rev": "",
    }
    note = await cloud.query("remote", "read", path="One.md", guard=allowed)
    assert note["source"] == "remote" and note["action"] == "read" and note["writable"]
    saved = await cloud.write(
        "remote",
        "append",
        path="One.md",
        text="World",
        confirm=True,
        rev=note["rev"],
        guard=allowed,
    )
    assert saved["created"] is False and gateway.notes["One.md"] == "Hello\nWorld"
    assert all(
        value not in str([made, note, saved])
        for value in (SCOPE, ORIGIN, ENV["PA_OBSIDIAN_REMOTE_TOKEN"])
    )


@pytest.mark.parametrize("setting", ["URL", "FOLDER", "TOKEN", "WRITE", "exclude", "read_only"])
async def test_reconfiguration_or_revocation_during_preflight_stops_the_commit(gateway, setting):
    settings = dict(ENV)
    rules = {"exclude": [], "read_only": []}
    remote = RemoteVault.from_env(settings, **rules)

    def revoke(_):
        if setting in rules:
            rules[setting].append(SCOPE)
        else:
            del settings["PA_OBSIDIAN_REMOTE_" + setting]
        return httpx.Response(404)

    gateway.custom["GET", PREFIX + "new.md"] = revoke
    with pytest.raises(CloudError, match="forbidden"):
        await create(remote, "new.md")
    assert not gateway.writes and len(gateway.requests) == 3


async def test_mismatched_file_and_section_replies_cannot_be_appended(gateway):
    remote = vault()
    path = "示例.md"
    expected = quote(SCOPE + "/" + path)
    headers = {
        "Content-Type": "text/markdown",
        "Content-Disposition": f'attachment; filename="{expected}"',
        "ETag": '"good"',
    }
    gateway.custom["GET", PREFIX + path] = lambda _: httpx.Response(
        200, text="text", headers=headers
    )
    note = await query(remote, "read", path)
    assert note["writable"]
    headers["Content-Disposition"] = 'attachment; filename="other.md"'
    with pytest.raises(CloudError, match="unsafe"):
        await append(remote, path, note["rev"])
    headers["Content-Location"] = "Section.md"
    with pytest.raises(CloudError, match="unsafe"):
        await query(remote, "read", path)
    assert not gateway.writes


async def test_a_missing_directory_entry_never_authorizes_an_overwrite(gateway):
    gateway.custom["GET", PREFIX] = lambda _: httpx.Response(200, json={"files": []})
    with pytest.raises(CloudError, match="conflict"):
        await create(vault(), "示例.md")
    assert gateway.requests[-1].url.path == PREFIX + "示例.md"
    assert not gateway.writes


async def test_total_byte_budget_yields_a_continuation_even_without_a_search_hit(
    gateway, monkeypatch
):
    monkeypatch.setattr(wire, "MAX_BYTES", wire.NOTE_BYTES + 1024)
    gateway.notes = {"a.md": "z" * 2048, "b.md": "target"}
    first = await query(vault(), "search", term="target")
    assert first == {"items": [], "truncated": True, "next_offset": 1}
    second = await query(vault(), "search", term="target", offset=first["next_offset"])
    assert [item["path"] for item in second["items"]] == ["b.md"]
    assert not second["truncated"] and second["next_offset"] is None


@pytest.mark.parametrize(
    "raw",
    [
        b'{"files":[],"files":["other.md"]}',
        b'{"files":[{"symlink":true}]}',
        b'{"files":"a.md"}',
        b"null",
        b'{"files":[',
        b'{"files":["\xff"]}',
    ],
)
async def test_malformed_or_ambiguous_listing_prevents_access(gateway, raw):
    gateway.custom["GET", PREFIX] = lambda _: httpx.Response(
        200, content=raw, headers={"content-type": "application/json"}
    )
    with pytest.raises(CloudError, match="unavailable"):
        await create(vault(), "new.md")
    assert [r.url.path for r in gateway.requests] == ["/", PREFIX]
