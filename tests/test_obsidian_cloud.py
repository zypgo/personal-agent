"""Two explicit sources, tested with a temporary volume and no device or network."""

from __future__ import annotations

import asyncio
import json
import os
import threading
from dataclasses import replace
from datetime import timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest

from personal_agent.collaboration.store import IdentityStore
from personal_agent.config import Config, ObsidianConfig, VaultConfig
from personal_agent.obsidian import cloud, hosted
from personal_agent.obsidian.cloud import (
    LOCAL_ACTIONS,
    REMOTE_ACTIONS,
    CloudError,
    CloudVault,
    OwnerContext,
    check_guard,
    validate_path,
)
from personal_agent.vault.store import Vault


def allowed():
    return True


@pytest.fixture
def owner(tmp_path, db, clock):
    cfg = Config(
        vault=VaultConfig(exclude=["隐藏", "wiki/Excluded"]),
        obsidian=ObsidianConfig(read_only=["Archive", "wiki/参考"]),
    )
    vault = Vault(
        tmp_path / "volume" / "vault",
        db,
        cfg.vault,
        clock,
        tz=timezone(timedelta(hours=8)),
        lock_path=tmp_path / "run" / "vault.lock",
    )
    return OwnerContext(config=cfg, vault=vault, identities=IdentityStore(db, clock))


@pytest.fixture
def api(owner):
    return CloudVault(owner, environ={})


def remote_stub():
    remote = Mock()
    remote.status.return_value = {
        "source": "remote",
        "state": "configured",
        "write": "ask",
        "actions": list(REMOTE_ACTIONS),
        "unexpected": "private",
    }
    remote.query = AsyncMock()
    remote.write = AsyncMock()
    return remote


def put(root, path, text):
    full = root / path
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(text, encoding="utf-8")
    return full


async def read(api, path):
    return await api.query("local", "read", path=path, guard=allowed)


async def create(api, path, text="first"):
    return await api.write("local", "create", path=path, text=text, confirm=True, guard=allowed)


async def append(api, path, text, rev):
    return await api.write(
        "local", "append", path=path, text=text, rev=rev, confirm=True, guard=allowed
    )


async def test_passive_status_is_configuration_only_and_does_not_bootstrap_a_vault(owner, api):
    empty = OwnerContext(config=owner.config)
    assert (
        api.status()
        == CloudVault(empty, environ={}).status()
        == {
            "sources": [
                {
                    "source": "local",
                    "state": "configured",
                    "write": "ask",
                    "actions": list(LOCAL_ACTIONS),
                },
                {"source": "remote", "state": "unconfigured", "write": "off", "actions": []},
            ]
        }
    )
    with pytest.raises(CloudError, match="forbidden"):
        await CloudVault(empty, environ={}).query("local", "check", guard=allowed)
    with pytest.raises(CloudError, match="not_found"):
        await api.query("local", "check", guard=allowed)
    assert (await api.query("local", "list", guard=allowed))["items"] == []
    with pytest.raises(CloudError, match="unconfigured"):
        await api.query("remote", "check", guard=allowed)
    assert not owner.vault.root.exists()
    assert not owner.vault._lock_path.exists()


def test_status_exposes_neither_the_remote_configuration_nor_fabricated_reachability(owner):
    config = {"PA_OBSIDIAN_REMOTE_URL": "https://gateway.invalid"}
    assert CloudVault(owner, environ=config).status()["sources"][1]["state"] == "incomplete"
    config.update(PA_OBSIDIAN_REMOTE_TOKEN="synthetic-credential", PA_OBSIDIAN_REMOTE_FOLDER="共享")
    api = CloudVault(owner, environ=config)
    assert api.status()["sources"][1] == {
        "source": "remote",
        "state": "configured",
        "write": "off",
        "actions": list(REMOTE_ACTIONS),
    }
    assert all(
        value not in json.dumps(api.status(), ensure_ascii=False) for value in config.values()
    )


async def test_works_on_existing_app_vault_without_desktop_and_rejects_child_spaces(make_app):
    app = make_app(config=Config())
    assert app.obsidian is None and app.vault is not None
    api = CloudVault(app, environ={})
    await create(api, "直接写入.md", "可在原知识库看见")
    assert app.vault.read("直接写入").text == "可在原知识库看见"
    child = app.collaboration.get(app.identities.create_project("owner", "共享空间").id)
    remote = remote_stub()
    with pytest.raises(CloudError, match="forbidden"):
        CloudVault(child, remote=remote, environ={}).status()
    with pytest.raises(CloudError, match="forbidden"):
        await CloudVault(child, remote=remote, environ={}).query("remote", "check", guard=allowed)
    remote.status.assert_not_called()


async def test_scope_guard_is_strict_and_checked_on_both_sides_of_a_remote_read(owner, db):
    remote = remote_stub()
    for actor in (replace(owner, space_owner_id="another"), replace(owner, space_id="other")):
        with pytest.raises(CloudError, match="forbidden"):
            await CloudVault(actor, remote=remote, environ={}).query(
                "remote", "check", guard=allowed
            )
    api = CloudVault(owner, remote=remote, environ={})
    for guard in (lambda: 1, lambda: False, lambda: 1 / 0):
        with pytest.raises(CloudError, match="forbidden"):
            await api.query("remote", "check", guard=guard)
    remote.status.assert_not_called()

    async def change_generation(action, *, guard, **kwargs):
        check_guard(guard)
        db.execute("UPDATE principals SET authz_version=authz_version+1 WHERE id='owner'")
        return {"readable": True, "write": "off"}

    remote.query.side_effect = change_generation
    with pytest.raises(CloudError, match="forbidden"):
        await api.query("remote", "check", guard=allowed)
    remote.query.assert_awaited_once()


async def test_sources_are_independent_no_fallback_no_replay_and_no_error_details(owner):
    remote = remote_stub()
    api = CloudVault(owner, remote=remote, environ={})
    await create(api, "same.md")
    remote.status.assert_not_called()
    remote.query.side_effect = RuntimeError("synthetic upstream details")
    remote.write.side_effect = TimeoutError("synthetic upstream details")
    with pytest.raises(CloudError, match=r"^unavailable$") as failure:
        await api.query("remote", "read", path="same.md", guard=allowed)
    assert "upstream" not in repr(failure.value)
    with pytest.raises(CloudError, match=r"^write_unknown$"):
        await api.write(
            "remote", "create", path="other.md", text="never local", confirm=True, guard=allowed
        )
    remote.query.assert_awaited_once()
    remote.write.assert_awaited_once()
    assert not (owner.vault.root / "other.md").exists()
    with pytest.raises(CloudError, match="unsupported"):
        await api.query("remote", "daily", guard=allowed)
    config = owner.config.model_copy(update={"vault": VaultConfig(enabled=False)})
    api = CloudVault(replace(owner, config=config, vault=None), remote=remote, environ={})
    assert api.status()["sources"][0] == {
        "source": "local",
        "state": "disabled",
        "write": "off",
        "actions": [],
    }
    with pytest.raises(CloudError, match="disabled"):
        await read(api, "same.md")
    remote.query.side_effect = None
    remote.query.return_value = {"readable": True, "write": "off"}
    assert await api.query("remote", "check", guard=allowed) == {
        "source": "remote",
        "action": "check",
        "readable": True,
        "write": "off",
    }


async def test_fresh_volume_versioned_append_owner_history_and_conflicts(api, owner):
    path = "wiki/起点.md"
    body = "---\norigin: web\ntags: [起点]\n---\n# 起点\n"
    created = await create(api, path, body)
    assert created["source"] == "local" and created["created"]
    assert (await api.query("local", "check", guard=allowed))["readable"] is True
    note = await read(api, path)
    assert note["text"] == body and note["rev"] == created["rev"] and note["writable"]
    assert note["tags"] == ["起点"] and not note["truncated"]
    with pytest.raises(CloudError, match="conflict"):
        await create(api, path, "replace")
    await create(api, "同文.md", body)
    with pytest.raises(CloudError, match="conflict"):
        await append(api, "同文.md", "wrong path", note["rev"])
    sent = await append(api, path, "新一行", note["rev"])
    assert not sent["created"] and sent["rev"] != note["rev"]
    again = await read(CloudVault(owner, environ={}), path)
    assert again["rev"] == sent["rev"] and again["text"].startswith(body)
    assert again["text"].endswith("新一行\n")
    assert owner.vault.read(path).outside
    with pytest.raises(CloudError, match="conflict"):
        await append(api, path, "重发", note["rev"])
    history = owner.vault.history(path)
    assert [(v["action"], v["actor"]) for v in history] == [("append", "user"), ("create", "user")]
    assert history[0]["before"] == body
    full = owner.vault.root / path
    full.unlink()
    with pytest.raises(CloudError, match="conflict"):
        await append(api, path, "不能重新建", sent["rev"])
    assert not full.exists() and owner.vault.history(path) == history


async def test_two_concurrent_writes_share_the_vault_lock_and_only_one_commits(api, owner):
    path = "并发.md"
    await create(api, path)
    rev = (await read(api, path))["rev"]
    results = await asyncio.gather(
        append(api, path, "one", rev), append(api, path, "two", rev), return_exceptions=True
    )
    assert sum(isinstance(r, dict) for r in results) == 1
    assert [r.code for r in results if isinstance(r, CloudError)] == ["conflict"]
    assert len(owner.vault.history(path)) == 2


async def test_lost_membership_before_write_prevents_mutation(owner, api, monkeypatch, db):
    def revoke(path):
        db.execute("UPDATE memberships SET version=version+1 WHERE principal_id='owner'")
        return None

    monkeypatch.setattr(owner.vault, "read_text", revoke)
    with pytest.raises(CloudError, match="forbidden"):
        await create(api, "withdrawn.md")
    assert not owner.vault.root.exists()
    assert not owner.vault.recent()


async def test_timeout_does_not_leave_a_late_write_running(owner, api, monkeypatch):
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    original = hosted.HostedVault.write

    def delayed(self, action, **kwargs):
        entered.set()
        try:
            release.wait(3)
            return original(self, action, **kwargs)
        finally:
            finished.set()

    monkeypatch.setattr(hosted.HostedVault, "write", delayed)
    monkeypatch.setattr(cloud, "TIMEOUT_S", 0.1)
    try:
        with pytest.raises(CloudError, match="write_unknown"):
            await create(api, "timeout.md")
    finally:
        release.set()
    assert entered.is_set() and await asyncio.to_thread(finished.wait, 3)
    assert not owner.vault.root.exists() and not owner.vault.recent()


async def test_link_graph_browse_search_and_aggregates_hide_private_sources(owner, api):
    root = owner.vault.root
    put(root, "资料/公开.md", "# 公开\n[[清单#项目|项目]] [[保密]]\n#起点")
    put(
        root,
        "清单.md",
        "---\ntags: [起点, 计划]\n---\n# 清单\n- [ ] 核对材料\n"
        "- [x] 已登记\n```md\n- [x] 代码块\n```\n%%\n- [ ] 注释\n%%\n[[公开]]\n",
    )
    put(
        root,
        "archive/保密.md",
        "---\nprivate: true\n---\n# 独特秘密\n[[清单]]\n#隐私\n- [ ] 不能见",
    )
    put(root, "隐藏/内部.md", "# 内部\n#隐私\n- [ ] 不能见\n[[清单]]")
    put(root, "wiki/exclUDED/内部.md", "[[清单]]")
    put(root, "自动/目录.md", "---\ngenerated: true\n---\n[[清单]]")
    put(root, ".obsidian/state.md", "[[清单]]")
    put(root, "图片.png", "不能见")
    put(root, "daily/2023-11-15.md", "# 今天\n[[清单]]")
    listing = await api.query("local", "list", guard=allowed)
    assert [row["path"] for row in listing["items"]] == ["daily", "资料", "清单.md"]
    assert not listing["truncated"] and listing["next_offset"] is None
    first = await api.query("local", "list", limit=2, guard=allowed)
    assert first["truncated"] and first["next_offset"] == 2
    second = await api.query("local", "list", limit=2, offset=first["next_offset"], guard=allowed)
    assert first["items"] + second["items"] == listing["items"]
    assert second["next_offset"] is None and not second["truncated"]
    assert (await read(api, "资料/公开.md"))["links"] == ["清单.md"]
    note = await read(api, "清单.md")
    assert note["backlinks"] == ["daily/2023-11-15.md", "资料/公开.md"]
    assert note["links"] == ["资料/公开.md"]
    back = await api.query("local", "backlinks", path="清单.md", guard=allowed)
    assert [item["path"] for item in back["items"]] == note["backlinks"]
    search = await api.query("local", "search", query="核对材料", guard=allowed)
    assert len(search["items"]) == 1 and search["items"][0]["path"] == "清单.md"
    assert "核对材料" in search["items"][0]["snippet"]
    for query in ("不能见", "独特秘密", "隐私"):
        assert not (await api.query("local", "search", query=query, guard=allowed))["items"]
    tags = await api.query("local", "tags", guard=allowed)
    assert tags["items"] == [
        {"kind": "tag", "title": "起点", "count": 2},
        {"kind": "tag", "title": "计划", "count": 1},
    ]
    tasks = await api.query("local", "tasks", guard=allowed)
    assert tasks["items"] == [
        {"kind": "task", "path": "清单.md", "title": "核对材料", "line": 5, "done": False},
        {"kind": "task", "path": "清单.md", "title": "已登记", "line": 6, "done": True},
    ]
    assert not (await api.query("local", "tasks", path="资料", guard=allowed))["items"]
    today = await api.query("local", "daily", guard=allowed)
    assert today["path"] == "daily/2023-11-15.md" and today["title"] == "今天"
    owner.vault.clock.advance(86_400)
    with pytest.raises(CloudError, match="not_found"):
        await api.query("local", "daily", guard=allowed)
    assert not (root / "daily/2023-11-16.md").exists()


async def test_a_cached_public_entry_is_rechecked_even_when_size_and_mtime_stay_unchanged(
    owner, api
):
    root = owner.vault.root
    put(root, "target.md", "# Target")
    content = "---\nprivate: 0\n---\n# formerly public\n- [ ] action\n#visible\n[[target]]"
    full = put(root, "retired.md", content)
    assert (await read(api, "target.md"))["backlinks"] == ["retired.md"]
    before = full.stat()
    full.write_text(content.replace("private: 0", "private: 1"), encoding="utf-8")
    os.utime(full, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (await read(api, "target.md"))["backlinks"] == []
    for action, params in [
        ("list", {}),
        ("search", {"query": "public"}),
        ("backlinks", {"path": "target.md"}),
        ("tags", {}),
        ("tasks", {}),
    ]:
        value = await api.query("local", action, guard=allowed, **params)
        assert all(token not in json.dumps(value) for token in ("retired", "visible", "formerly"))
    with pytest.raises(CloudError, match="forbidden"):
        await read(api, "retired.md")


@pytest.mark.parametrize(
    "flag",
    [
        "private: true",
        "private: yes",
        "private: '是'",
        "Private: ON",
        "private: true\nprivate: false",
        "private: true\ninvalid: [",
        "private: 1\n" + "comment: test\n" * 205,
    ],
)
async def test_private_frontmatter_is_not_a_read_or_write_channel(owner, api, flag):
    text = f"---\n{flag}\n---\n# 秘密\n- [ ] 待办"
    original = put(owner.vault.root, "closed.md", text)
    for action in ("read", "backlinks"):
        with pytest.raises(CloudError, match=r"forbidden|not_found"):
            await api.query("local", action, path="closed.md", guard=allowed)
    assert not (await api.query("local", "list", guard=allowed))["items"]
    assert not (await api.query("local", "tasks", guard=allowed))["items"]
    with pytest.raises(CloudError, match="unsafe"):
        await create(api, "new.md", text)
    with pytest.raises(CloudError, match="forbidden"):
        await append(api, "closed.md", "another line", "guessed")
    assert original.read_text(encoding="utf-8") == text and not owner.vault.recent()


async def test_secrets_are_rejected_in_paths_notes_queries_metadata_and_new_content(owner):
    synthetic = "training-value-for-fixtures"
    secret = "password: " + "sample" * 4
    env = {
        "PA_OBSIDIAN_REMOTE_TOKEN": synthetic,
        "PA_OBSIDIAN_REMOTE_URL": "https://example.invalid",
    }
    api = CloudVault(owner, environ=env)
    for n, value in enumerate((secret, synthetic, "EXAMPLE.invalid")):
        path = f"protected{n}.md"
        put(owner.vault.root, path, "# public\n" + value)
        with pytest.raises(CloudError, match="unsafe") as denied:
            await read(api, path)
        assert value not in str(denied.value)
        with pytest.raises(CloudError, match="unsafe"):
            await create(api, "new.md", value)
        with pytest.raises(CloudError, match="unsafe"):
            await api.query("local", "search", query=value, guard=allowed)
    with pytest.raises(CloudError, match="unsafe"):
        await create(api, f"{synthetic}.md")
    assert not (await api.query("local", "list", guard=allowed))["items"]
    assert not (await api.query("local", "search", query="public", guard=allowed))["items"]
    assert not owner.vault.recent()


async def test_symlink_file_folder_root_and_extra_hardlinks_are_blocked(owner, api, tmp_path):
    root = owner.vault.root
    root.mkdir(parents=True)
    outside = put(tmp_path, "elsewhere/original.md", "外部")
    (root / "linked.md").symlink_to(outside)
    (root / "folder").symlink_to(outside.parent, target_is_directory=True)
    (root / "hard.md").hardlink_to(outside)
    for path in ("linked.md", "folder/original.md", "hard.md"):
        with pytest.raises(CloudError, match="forbidden"):
            await read(api, path)
        with pytest.raises(CloudError, match="forbidden"):
            await append(api, path, "no", "guessed")
    with pytest.raises(CloudError, match="forbidden"):
        await create(api, "folder/create.md")
    assert not (await api.query("local", "list", guard=allowed))["items"]
    root.rename(tmp_path / "saved")
    root.symlink_to(outside.parent, target_is_directory=True)
    for action in ("check", "list", "tasks"):
        with pytest.raises(CloudError, match="forbidden"):
            await api.query("local", action, guard=allowed)
    with pytest.raises(CloudError, match="forbidden"):
        await create(api, "create.md")
    assert outside.read_text(encoding="utf-8") == "外部"
    assert not (outside.parent / "create.md").exists()


async def test_exclude_readonly_generated_and_global_restrictions(owner, api):
    for path in ("隐藏/不读.md", "Wiki/EXCLUDED/x.md", "Wiki/Log.md", "WIKI/index.md"):
        with pytest.raises(CloudError, match="forbidden"):
            await create(api, path)
    for path in ("archive/只读.md", "WIKI/参考/子目录/读我.md"):
        put(owner.vault.root, path, "# existing")
        note = await read(api, path)
        assert not note["writable"] and not note["rev"]
        with pytest.raises(CloudError, match="read_only"):
            await append(api, path, "stop", "guess")
        with pytest.raises(CloudError, match="read_only"):
            await create(api, path)
    await create(api, "ArchiveMore/正常.md")
    for config in (
        Config(obsidian=ObsidianConfig(write="off")),
        owner.config.model_copy(
            update={"policy": owner.config.policy.model_copy(update={"mode": "read_only"})}
        ),
    ):
        remote = remote_stub()
        locked = CloudVault(replace(owner, config=config), remote=remote, environ={})
        assert all(s["write"] == "off" for s in locked.status()["sources"])
        for source in ("local", "remote"):
            with pytest.raises(CloudError, match="read_only"):
                await locked.write(
                    source, "create", text="x", path="x.md", confirm=True, guard=allowed
                )
        remote.write.assert_not_called()


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/a.md",
        "C:/a.md",
        "\\root\\x.md",
        "../public.md",
        "a/../x.md",
        ".trash/one.md",
        "one//two.md",
        " /x.md",
        "one./x.md",
        "one /x.md",
        "x.md ",
        "x",
        "x.pdf",
        "x.md.txt",
        "a%2fb.md",
        "a%252fb.md",
        "a.md#section",
        "x?url.md",
        "a\x00b.md",
        "a\n.md",
        "a\u202eb.md",
        "a\ud800.md",
        "a\uff0fb.md",
        "\uff0e\uff0e/a.md",
        "长" * 67 + ".md",
    ],
)
def test_ambiguous_or_non_markdown_note_paths_fail_closed(path):
    with pytest.raises(CloudError, match="invalid_request"):
        validate_path(path)


async def test_strict_actions_input_types_confirmation_and_limits(api, owner):
    for source, action, kwargs in [
        ("", "list", {}),
        ("guess", "list", {}),
        ("local", "sync", {}),
        ("local", "list", {"limit": True}),
        ("local", "list", {"limit": 51}),
        ("local", "list", {"offset": False}),
        ("local", "list", {"offset": 5001}),
        ("local", "search", {"query": "  "}),
        ("local", "search", {"query": "x" * 201}),
        ("local", "daily", {"path": "other"}),
        ("local", "check", {"query": "x"}),
        ("local", "read", {"path": "x.md", "limit": 1}),
        ("local", "backlinks", {}),
        ("local", "read", {"path": "a/b/c/d/e/f/x.md"}),
    ]:
        with pytest.raises(CloudError, match="invalid_request"):
            await api.query(source, action, guard=allowed, **kwargs)
    for action, text, rev, confirm, code in [
        ("replace", "x", "", True, "invalid_request"),
        ("create", " ", "", True, "invalid_request"),
        ("create", "ok", "", 1, "forbidden"),
        ("append", "ok", "rev", False, "forbidden"),
        ("append", "ok", "", True, "invalid_request"),
        ("append", "ok", "r\nv", True, "invalid_request"),
        ("append", "ok", "r" * 257, True, "invalid_request"),
        ("create", "ok", "r", True, "invalid_request"),
        ("create", "字" * 22_000, "", True, "too_large"),
        ("create", "a\ud800", "", True, "unsafe"),
        ("create", "a\x1b[31m", "", True, "unsafe"),
    ]:
        with pytest.raises(CloudError, match=code):
            await api.write(
                "local", action, path="a.md", text=text, rev=rev, confirm=confirm, guard=allowed
            )
    assert not owner.vault.root.exists()


async def test_truncated_and_lossy_reads_do_not_grant_an_append_version(api, owner, monkeypatch):
    root = owner.vault.root
    full = put(root, "big.md", "z" * (hosted.MAX_VIEW_CHARS + 1))
    big = await read(api, "big.md")
    assert big["truncated"] and not big["rev"] and not big["writable"]
    assert len(big["text"]) == hosted.MAX_VIEW_CHARS
    full.write_bytes(b"windows\r\n")
    note = await read(api, "big.md")
    assert not note["writable"] and not note["rev"]
    assert full.read_bytes() == b"windows\r\n"
    monkeypatch.setattr(hosted, "MAX_SCAN_BYTES", 1)
    page = await api.query("local", "list", guard=allowed)
    assert not page["items"] and page["truncated"] and page["next_offset"] is None


@pytest.mark.parametrize("protection", ["excluded", "read_only", "private", "symlink"])
async def test_confirmed_write_does_not_touch_a_protected_automatic_log(
    owner, tmp_path, protection, caplog
):
    config = Config(
        vault=VaultConfig(exclude=["wiki"] if protection == "excluded" else []),
        obsidian=ObsidianConfig(read_only=["wiki"] if protection == "read_only" else []),
    )
    vault = Vault(owner.vault.root, owner.vault.db, config.vault, owner.vault.clock)
    api = CloudVault(replace(owner, config=config, vault=vault), environ={})
    text = "---\nprivate: true\n---\n" if protection == "private" else "# Untouched\n"
    log = put(vault.root, "wiki/log.md", text)
    if protection == "symlink":
        log.unlink()
        log.symlink_to(put(tmp_path, "outside/log.md", text))
    await create(api, "raw/记录.md")
    assert log.read_text(encoding="utf-8") == text
    assert "记录" not in caplog.text
    assert vault.history("raw/记录.md")[0]["actor"] == "user"


async def test_failure_before_atomic_replace_rolls_back_history_and_old_markdown(
    api, owner, monkeypatch
):
    path = "wiki/回滚.md"
    original = await create(api, path, "# 保留原文")
    history = owner.vault.history(path)
    writes = []

    def fail(full, text):
        writes.append(full.name)
        raise OSError("synthetic storage failure")

    monkeypatch.setattr(owner.vault, "_write_file", fail)
    with pytest.raises(CloudError, match="write_unknown"):
        await append(api, path, "不应写入", original["rev"])
    assert writes == ["回滚.md"]
    assert owner.vault.history(path) == history
    assert owner.vault.read_text(path) == "# 保留原文"


async def test_the_locked_final_check_rejects_a_disappearing_target_and_preserves_empty_notes(
    owner, api, monkeypatch
):
    path = "empty.md"
    full = put(owner.vault.root, path, "")
    version = (await read(api, path))["rev"]
    with pytest.raises(CloudError, match="invalid_request"):
        await append(api, path, "\n\t  ", version)
    assert full.read_bytes() == b"" and not owner.vault.recent()
    original = owner.vault.write

    def remove_between_reads(*args, **kwargs):
        full.unlink()
        return original(*args, **kwargs)

    monkeypatch.setattr(owner.vault, "write", remove_between_reads)
    with pytest.raises(CloudError, match="conflict"):
        await append(api, path, "禁止隐式重建", version)
    assert not full.exists() and not owner.vault.recent()


async def test_write_guard_runs_inside_the_lock_immediately_before_history(
    api, owner, db, monkeypatch
):
    path = "wiki/双重检查.md"
    created = await create(api, path)
    original = owner.vault._check_text

    def revoke_after_validation(text, actor):
        value = original(text, actor)
        if actor == "system":
            db.execute("UPDATE principals SET authz_version=authz_version+1 WHERE id='owner'")
        return value

    monkeypatch.setattr(owner.vault, "_check_text", revoke_after_validation)
    with pytest.raises(CloudError, match="forbidden"):
        await append(api, path, "授权已改变", created["rev"])
    assert owner.vault.read_text(path) == "first"
    assert len(owner.vault.history(path)) == 1


def test_existing_vault_defaults_keep_history_and_change_log_and_skip_no_ops(owner):
    from personal_agent.memory.store import Actor
    from personal_agent.vault.store import LOG_NOTE

    vault = owner.vault
    path = "wiki/旧入口.md"
    original = vault.write(path, "保留", actor=Actor.USER)
    log = vault.read_text(LOG_NOTE)
    assert "[[wiki/旧入口]]" in log
    before_save = Mock()
    same = vault.write(
        path, "保留", actor=Actor.USER, mode="replace", rev=original.rev, before_save=before_save
    )
    assert same.rev == original.rev and same.version is None
    before_save.assert_not_called()
    assert len(vault.history(path)) == 1 and vault.read_text(LOG_NOTE) == log
    before_save.side_effect = CloudError("forbidden")
    with pytest.raises(CloudError, match="forbidden"):
        vault.write(path, "取消", mode="append", actor=Actor.USER, before_save=before_save)
    before_save.assert_called_once_with("保留", "保留\n\n取消\n")
    assert vault.read_text(path) == "保留" and vault.read_text(LOG_NOTE) == log
    assert len(vault.history(path)) == 1


async def test_existing_index_refreshes_at_most_once_per_operation_and_writes_do_not_scan(
    owner, api, monkeypatch
):
    vault = owner.vault
    for n in range(30):
        put(vault.root, f"wiki/a{n}.md", f"# 标题{n}\n- [ ] 操作\n#标签\n[[目录]]")
    put(vault.root, "目录.md", "# 目录")
    refresh = Mock(wraps=vault.index.refresh)
    rebuild = Mock(wraps=vault.index._rebuild_maps)
    monkeypatch.setattr(vault.index, "refresh", refresh)
    monkeypatch.setattr(vault.index, "_rebuild_maps", rebuild)
    for action, args in [
        ("list", {"path": "wiki"}),
        ("read", {"path": "目录.md"}),
        ("search", {"query": "标题"}),
        ("tags", {}),
        ("tasks", {}),
        ("backlinks", {"path": "目录.md"}),
    ]:
        refresh.reset_mock()
        guard = Mock(return_value=True)
        await api.query("local", action, **args, guard=guard)
        assert refresh.call_count == 1 and rebuild.call_count == 1
        assert 2 <= guard.call_count <= 4
    refresh.reset_mock()
    await create(api, "wiki/new.md")
    refresh.assert_not_called()
    assert not (vault.root / "wiki/log.md").exists()


async def test_filtered_search_page_still_advances_to_a_safe_hit(owner, api):
    first = put(owner.vault.root, "filtered.md", "# orchard\norchard\npassword: " + "sample" * 4)
    second = put(owner.vault.root, "safe.md", "# orchard\norchard")
    os.utime(first, (1_700_000_000, 1_700_000_000))
    os.utime(second, (1_600_000_000, 1_600_000_000))
    page = await api.query("local", "search", query="orchard", limit=1, guard=allowed)
    assert page["items"] == [] and page["truncated"] and page["next_offset"] == 1
    more = await api.query("local", "search", query="orchard", limit=1, offset=1, guard=allowed)
    assert more["items"][0]["path"] == "safe.md" and more["next_offset"] is None
    assert not (await api.query("local", "search", query="!!!", guard=allowed))["items"]


@pytest.mark.parametrize(
    "original",
    [
        b"a\rb",
        b"a\r\nb",
        b"\xef\xbb\xbf# Title",
        b"bad\xfftext",
        b"last\n\n\n",
    ],
)
async def test_noncanonical_original_bytes_are_preserved(owner, api, original):
    path = "preserve.md"
    full = put(owner.vault.root, path, "")
    full.write_bytes(original)
    note = await read(api, path)
    assert not note["writable"] and not note["rev"]
    with pytest.raises(CloudError, match="conflict"):
        await append(api, path, "no", "guessed")
    assert full.read_bytes() == original and not owner.vault.recent()


async def test_unsafe_yaml_is_rejected_before_loading_or_dispatching(owner, monkeypatch):
    remote = remote_stub()
    api = CloudVault(owner, remote=remote, environ={})
    properties = "---\nbase: &base {title: test}\ncopy: *base\n---\n# Text"
    assert cloud.ambiguous_front(properties)
    assert not cloud.ambiguous_front("---\ntitle: 'A * B'\n---\n# Text")
    parse = Mock(side_effect=AssertionError("unsafe input was loaded"))
    monkeypatch.setattr(cloud.md, "parse", parse)
    for source in ("remote", "local"):
        with pytest.raises(CloudError, match="unsafe"):
            await api.write(
                source, "create", path="no.md", text=properties, confirm=True, guard=allowed
            )
    parse.assert_not_called()
    remote.write.assert_not_called()
    assert not owner.vault.root.exists()


async def test_instance_or_owner_access_change_fails_closed(make_app):
    app = make_app(config=Config())
    remote = remote_stub()

    async def swap_vault(*args, **kwargs):
        app.vault = None
        return {"readable": True, "write": "off"}

    remote.query.side_effect = swap_vault
    api = CloudVault(app, remote=remote, environ={})
    with pytest.raises(CloudError, match="forbidden"):
        await api.query("remote", "check", guard=allowed)
    app.db.execute("UPDATE principals SET is_admin=0 WHERE id='owner'")
    with pytest.raises(CloudError, match="forbidden"):
        await api.query("remote", "check", guard=allowed)
    remote.query.assert_awaited_once()


async def test_file_and_directory_read_only_bits_are_respected_even_when_replacement_would_work(
    owner, api
):
    root = owner.vault.root
    path = "可读.md"
    full = put(root, path, "保留")
    rev = (await read(api, path))["rev"]
    original_mode = root.stat().st_mode
    try:
        full.chmod(0o444)
        assert not (await read(api, path))["writable"]
        with pytest.raises(CloudError, match="read_only"):
            await append(api, path, "拒绝", rev)
        full.chmod(0o600)
        root.chmod(0o555)
        assert (await api.query("local", "check", guard=allowed))["write"] == "off"
        assert not (await read(api, path))["writable"]
        with pytest.raises(CloudError, match="read_only"):
            await create(api, "子目录/不写.md")
    finally:
        root.chmod(original_mode)
    assert full.read_text(encoding="utf-8") == "保留" and not owner.vault.recent()


async def test_untrusted_control_characters_never_reach_titles_or_search_results(owner, api):
    root = owner.vault.root
    put(root, "unsafe.md", "# state\n\x1b[31m")
    put(root, "title.md", '---\ntitle: "state\\u202e"\n---\nvisible')
    for path in ("unsafe.md", "title.md"):
        with pytest.raises(CloudError, match="unsafe"):
            await read(api, path)
    assert not (await api.query("local", "list", guard=allowed))["items"]
    assert not (await api.query("local", "search", query="state", guard=allowed))["items"]


async def test_previous_revision_does_not_follow_an_identical_replacement_or_different_volume(
    owner, api, tmp_path
):
    path, content = "same.md", "identical-synthetic-content"
    receipt = await create(api, path, content)
    assert content not in str(receipt)
    original = owner.vault.root / path
    replacement = put(owner.vault.root, "replacement.md", content)
    stamp = original.stat().st_mtime_ns
    os.utime(replacement, ns=(stamp, stamp))
    replacement.replace(original)
    with pytest.raises(CloudError, match="conflict") as failed:
        await append(api, path, "not-for-the-replacement", receipt["rev"])
    assert "not-for-the-replacement" not in repr(failed.value)
    other = Vault(
        tmp_path / "another-volume", owner.vault.db, owner.config.vault, owner.vault.clock
    )
    put(other.root, path, content)
    other_api = CloudVault(replace(owner, vault=other), environ={})
    with pytest.raises(CloudError, match="conflict"):
        await append(other_api, path, "wrong volume", (await read(api, path))["rev"])
    assert other.read_text(path) == owner.vault.read_text(path) == content


async def test_new_note_appearing_during_final_validation_survives(owner, api, monkeypatch):
    path = "appeared.md"
    check_text = owner.vault._check_text

    def insert_during_preflight(text, actor):
        if actor == "system":
            put(owner.vault.root, path, "another writer")
        return check_text(text, actor)

    monkeypatch.setattr(owner.vault, "_check_text", insert_during_preflight)
    with pytest.raises(CloudError, match="conflict"):
        await create(api, path, "local proposal")
    assert owner.vault.read_text(path) == "another writer" and not owner.vault.recent()


async def test_restricted_folder_changed_during_write_is_rechecked_before_history(
    owner, api, monkeypatch
):
    check_text = owner.vault._check_text

    def make_read_only(text, actor):
        if actor == "system":
            owner.config.obsidian.read_only.append("publish")
        return check_text(text, actor)

    monkeypatch.setattr(owner.vault, "_check_text", make_read_only)
    with pytest.raises(CloudError, match="forbidden"):
        await create(api, "publish/draft.md")
    assert not owner.vault.root.exists() and not owner.vault.recent()
