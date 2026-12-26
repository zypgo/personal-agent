"""Exercise cloud commands in a fresh owner home, without a desktop or live endpoint."""

from __future__ import annotations

import json

import httpx
import pytest

from helpers import invoke
from personal_agent.obsidian import remote_transport

ORIGIN = "https://notes.example.test"
TOKEN = "test-only-opaque-marker"


@pytest.fixture
def instance(home, monkeypatch):
    home.mkdir(parents=True, exist_ok=True)
    for name in ("URL", "TOKEN", "FOLDER", "WRITE", "AGENT"):
        monkeypatch.delenv(f"PA_OBSIDIAN_REMOTE_{name}", raising=False)
    return home


def cloud(*args: str, text: str = "", code: int = 0):
    result = invoke("obsidian", "cloud", *args, input=text)
    assert result.exit_code == code, (result.output, result.exception)
    assert ORIGIN not in result.output and TOKEN not in result.output
    return json.loads(result.output)


def configure(monkeypatch):
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_URL", ORIGIN)
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_TOKEN", TOKEN)
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_FOLDER", "Exchange")


def test_status_is_passive_with_desktop_enabled(instance, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("status tried to open the database, desktop, or remote connection")

    from personal_agent import db
    from personal_agent.obsidian import connector

    monkeypatch.setattr(db, "open_database", unexpected)
    monkeypatch.setattr(connector, "Connector", unexpected)
    monkeypatch.setattr(remote_transport, "GuardedTransport", unexpected)
    (instance / "config.toml").write_text("[obsidian]\nenabled=true\n", encoding="utf-8")
    local, remote = cloud("status")["sources"]
    assert local["state"] == "configured" and remote["state"] == "unconfigured"
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_URL", ORIGIN)
    assert cloud("status")["sources"][1]["state"] == "incomplete"
    configure(monkeypatch)
    remote = cloud("status")["sources"][1]
    assert remote["state"] == "configured" and remote["write"] == "off"
    assert "Exchange" not in str(remote) and "readable" not in remote
    assert not (instance / "state.db").exists() and not (instance / "vault").exists()


def test_active_commands_require_an_explicit_source_and_confirmation(instance):
    assert invoke("obsidian", "cloud", "read", "A.md").exit_code == 2
    assert cloud("list", "--source", "auto", code=2)["error"] == "invalid_request"
    assert cloud("create", "A.md", "--source", "local", code=2)["error"] == "confirmation_required"
    assert (
        invoke("obsidian", "cloud", "append", "--source", "local", "A.md", "--confirm").exit_code
        == 2
    )
    assert not (instance / "state.db").exists()
    assert not (instance / "vault").exists()


def test_local_round_trip_does_not_overwrite_or_duplicate(instance):
    path = "wiki/校对.md"
    local = ["--source", "local"]
    text = "# 校对\n\n- [ ] 复核来源 #复核\n"
    made = cloud("create", path, *local, "--confirm", text=text)
    assert made["created"] and made["source"] == "local"
    assert cloud("check", *local)["readable"]
    assert cloud("list", *local, "--folder", "wiki")["items"][0]["path"] == path
    note = cloud("read", path, *local)
    assert note["text"] == text and note["writable"]
    append = ["append", path, *local, "--confirm", "--rev", note["rev"]]
    assert not cloud(*append, text="新增段落")["created"]
    assert cloud(*append, text="新增段落", code=1)["error"] == "conflict"
    assert (
        cloud("create", path, *local, "--confirm", text="overwrite", code=1)["error"] == "conflict"
    )
    assert cloud("read", path, *local)["text"].count("新增段落") == 1
    assert cloud("search", "新增段落", *local)["items"][0]["path"] == path
    assert cloud("tags", *local)["items"][0]["title"] == "复核"
    assert cloud("tasks", *local)["items"][0]["done"] is False
    assert cloud("backlinks", path, *local)["items"] == []
    assert cloud("daily", *local, code=1)["error"] == "not_found"
    assert cloud("read", path, "--source", "remote", code=1)["error"] == "unconfigured"


@pytest.mark.parametrize("bad", ["../bad.md", ".secret.md", "note.txt", "a%2Fb.md"])
def test_bad_paths_never_create_files(instance, bad):
    result = cloud("create", "--source", "local", bad, "--confirm", text="sample", code=2)
    assert result["error"] == "invalid_request"
    assert not list(instance.rglob("*.md"))


def test_no_write_to_denied_or_private_content(instance):
    (instance / "config.toml").write_text(
        '[vault]\nexclude=["Private"]\n[obsidian]\nread_only=["Archive"]\n', encoding="utf-8"
    )
    for path, text, error in [
        ("Archive/a.md", "sample", "read_only"),
        ("Private/a.md", "sample", "forbidden"),
        ("memo.md", "---\nprivate: true\n---\nbody", "unsafe"),
        ("memo.md", "汉" * 22000, "too_large"),
    ]:
        answer = cloud("create", path, "--source", "local", "--confirm", text=text, code=1)
        assert answer["error"] == error
    assert not list(instance.rglob("*.md"))


def test_child_space_cannot_be_used_as_instance_home(instance, monkeypatch):
    child = instance / "spaces" / ("s_" + "1" * 32)
    child.mkdir(parents=True)
    monkeypatch.setenv("PA_HOME", str(child))
    configure(monkeypatch)
    assert cloud("status", code=1)["error"] == "forbidden"
    assert cloud("check", "--source", "remote", code=1)["error"] == "forbidden"
    assert not list(child.iterdir())


def test_remote_uses_only_the_mock_folder_and_has_no_local_fallback(instance, monkeypatch):
    configure(monkeypatch)
    calls = []

    def reply(req):
        calls.append((req.method, req.url.path))
        assert req.headers["Authorization"] == "Bearer " + TOKEN
        if req.url.path == "/":
            return httpx.Response(
                200,
                json={
                    "service": "Obsidian Local REST API",
                    "authenticated": True,
                    "versions": {"self": "5.6.0"},
                },
            )
        if req.url.path == "/vault/Exchange/":
            return httpx.Response(200, json={"files": ["远端.md"]})
        assert req.url.path == "/vault/Exchange/远端.md"
        return httpx.Response(
            200,
            headers={"Content-Type": "text/markdown", "ETag": '"abc123"'},
            text="Only the remote fixture",
        )

    monkeypatch.setattr(
        remote_transport, "GuardedTransport", lambda policy: httpx.MockTransport(reply)
    )
    remote = ["--source", "remote"]
    assert cloud("check", *remote)["readable"] and calls
    note = cloud("read", "远端.md", *remote)
    assert note["text"] == "Only the remote fixture" and not note["writable"]
    assert (
        cloud("create", "新.md", *remote, "--confirm", text="sample", code=1)["error"]
        == "read_only"
    )
    assert all(method == "GET" for method, _ in calls)
    assert not (instance / "vault").exists()


@pytest.mark.parametrize(
    "failure",
    [
        RuntimeError(ORIGIN + "/" + TOKEN),
        UnicodeDecodeError("utf8", b"\xff", 0, 1, "invalid"),
        KeyboardInterrupt(),
    ],
)
def test_unknown_write_is_not_replayed_or_logged(instance, monkeypatch, failure):
    from personal_agent.obsidian.cloud import CloudVault

    attempted = []

    async def lose_receipt(self, source, action, **params):
        attempted.append((source, action))
        raise failure

    configure(monkeypatch)
    monkeypatch.setattr(CloudVault, "write", lose_receipt)
    result = cloud("create", "A.md", "--source", "remote", "--confirm", text="sample", code=1)
    assert result == {"error": "write_unknown"}
    assert attempted == [("remote", "create")]


def test_empty_server_vault_is_browsable_before_first_create(instance):
    local = ["--source", "local"]
    assert cloud("check", *local, code=1) == {"error": "not_found"}
    assert cloud("list", *local)["items"] == []
    assert not (instance / "vault").exists()
    assert cloud("create", "读书会.md", *local, "--confirm", text="首次记录")["created"]
    assert cloud("check", *local)["readable"]
    assert cloud("read", "读书会.md", *local)["text"] == "首次记录"


def test_remote_explicit_writes_use_distinct_preconditions_and_never_replay(instance, monkeypatch):
    configure(monkeypatch)
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_WRITE", "ask")
    writes = []
    contents = []

    def reply(req):
        assert req.headers["Authorization"] == "Bearer " + TOKEN
        if req.url.path == "/":
            assert req.method == "GET"
            return httpx.Response(
                200,
                json={
                    "service": "Obsidian Local REST API",
                    "authenticated": True,
                    "versions": {"self": "5.6.0"},
                },
            )
        if req.url.path == "/vault/Exchange/":
            assert req.method == "GET"
            return httpx.Response(200, json={"files": ["校对.md"] if contents else []})
        assert req.url.path == "/vault/Exchange/校对.md"
        etag = f'"v{len(contents)}"'
        if req.method == "GET":
            if not contents:
                return httpx.Response(404)
            return httpx.Response(
                200,
                headers={"Content-Type": "text/markdown", "ETag": etag},
                text="\n".join(contents),
            )
        if not contents:
            assert req.method == "PUT" and req.headers["If-None-Match"] == "*"
            assert "If-Match" not in req.headers
        else:
            assert req.method == "POST" and req.headers["If-Match"] == etag
            assert "If-None-Match" not in req.headers
        writes.append(req.method)
        contents.append(req.content.decode())
        if len(writes) == 3:
            raise httpx.ReadTimeout(ORIGIN + TOKEN)
        return httpx.Response(204, headers={"ETag": f'"v{len(contents)}"'})

    monkeypatch.setattr(
        remote_transport, "GuardedTransport", lambda policy: httpx.MockTransport(reply)
    )
    target = ["校对.md", "--source", "remote"]
    assert cloud("create", *target, "--confirm", text="开头")["created"]
    assert cloud("create", *target, "--confirm", text="覆盖", code=1)["error"] == "conflict"
    first = cloud("read", *target)
    assert first["writable"] and first["rev"]
    append = ["append", *target, "--confirm", "--rev"]
    assert not cloud(*append, first["rev"], text="第二行")["created"]
    assert cloud(*append, first["rev"], text="第二行", code=1)["error"] == "conflict"
    current = cloud("read", *target)
    assert current["rev"] != first["rev"]
    assert cloud(*append, current["rev"], text="第三行", code=1) == {"error": "write_unknown"}
    assert cloud("read", *target)["text"] == "开头\n第二行\n第三行"
    assert writes == ["PUT", "POST", "POST"]
    assert not (instance / "vault").exists()
