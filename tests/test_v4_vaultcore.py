"""Owner-only memory. All files, identities and runs come from an isolated test App."""

from __future__ import annotations

import time

import pytest

from personal_agent.collaboration.models import AccessDenied
from personal_agent.memory.manager import ManagementError, MemoryManager, Preference, Ref


def manager(app, guard=lambda: None):
    return MemoryManager(
        app, principal_id=app.space_owner_id, guard=guard, **app.actor_snapshot(app.space_owner_id)
    )


def ref(item):
    return Ref(item["id"], item["generation"], item["revision"])


def create(mgr, text="周报口径按地区", request_id="first"):
    return mgr.create(title="备忘", text=text, request_id=request_id)


def scan(mgr, version=1, terms=("周报", "口径"), **kwargs):
    return mgr.candidates(
        terms=terms, recall_version=version, deadline=time.monotonic() + 0.05, **kwargs
    )


def states(mgr, *refs):
    return mgr.states(refs, deadline=time.monotonic() + 0.02)


def verify(mgr, *refs, version=1):
    return mgr.verify(refs, recall_version=version, deadline=time.monotonic() + 0.02)


def test_personal_lifecycle_and_no_usage_credit(make_app):
    app = make_app()
    m = manager(app)
    assert m.preference() == Preference(False, 0)
    item = create(m)
    assert create(m) == item
    old = ref(item)
    assert m.open(old)["text"] == "周报口径按地区"
    assert not scan(m)
    assert m.set_preference(enabled=True, version=0) == Preference(True, 1)
    assert [n.text for n in scan(m)] == ["周报口径按地区"]
    assert verify(m, old)
    edit = dict(line_start=1, line_end=1, expected=item["text"], replacement="周报口径按产品线")
    new = ref(m.correct(old, **edit))
    assert new.id == old.id and new.revision > old.revision
    with pytest.raises(ManagementError, match="conflict"):
        m.correct(old, **edit)
    assert states(m, old, new) == ("updated", "current")
    assert [n.text for n in scan(m)] == ["周报口径按产品线"]
    assert not verify(m, old)
    paused = ref(m.pause(new, paused=True))
    assert paused.generation > new.generation
    assert not scan(m) and states(m, new) == ("paused",)
    assert m.list_notes()["items"][0]["paused"]
    assert m.open(paused)["text"] == "周报口径按产品线"
    active = ref(m.pause(paused, paused=False))
    assert verify(m, active) and not verify(m, new)
    m.set_preference(enabled=False, version=1)
    m.set_preference(enabled=True, version=2)
    assert not scan(m, 1) and scan(m, 3)
    with pytest.raises(ManagementError, match="invalid"):
        m.delete(active, confirm=False)
    assert m.delete(active, confirm=True) == {
        "id": active.id,
        "generation": active.generation,
        "revision": active.revision,
        "status": "removed",
    }
    assert states(m, active) == ("removed",)
    assert not scan(m, 3)
    assert not m.list_notes()["items"]
    assert app.db.scalar("SELECT count(*) FROM memory_usage") == 0


def test_project_owner_is_denied(make_app):
    app = make_app()
    project = app.identities.create_project(app.space_owner_id, "Example")
    with pytest.raises(AccessDenied):
        manager(app.collaboration.get(project.id)).list_notes()


@pytest.mark.parametrize(
    ("original", "first", "last", "expected", "result"),
    [
        ("甲\n\n乙\u2028丙\n", 2, 3, "\n乙\u2028丙", "甲\n丁\n"),
        ("甲\n乙\n\n", 2, 3, "乙\n", "甲\n丁\n"),
        ("甲\n\n", 2, 2, "", "甲\n丁\n"),
        ("甲\n甲", 2, 2, "甲", "甲\n丁"),
    ],
)
def test_exact_line_correction(make_app, original, first, last, expected, result):
    m = manager(make_app())
    before = ref(create(m, original))
    out = m.correct(before, line_start=first, line_end=last, expected=expected, replacement="丁")
    assert out["text"] == result


def test_other_personal_app_is_isolated_and_revocation_wins(make_app):
    app = make_app()
    identities = app.identities
    project = identities.create_project("owner", "Example")
    invite = identities.create_member_invite("owner", project.id)
    user = identities.redeem_member(invite.code, label="Sample").principal.id
    child = app.collaboration.get(identities.personal_space(user).id)
    root = manager(app)
    own = manager(child)
    main = ref(create(root))
    other = ref(create(own, "周报口径按产品线"))
    assert main.id != other.id
    own.set_preference(enabled=True, version=0)
    assert not root.preference().enabled
    assert [note.text for note in scan(own)] == ["周报口径按产品线"]
    assert states(root, other) == ("unavailable",)
    with pytest.raises(ManagementError, match="not_found"):
        own.open(main)
    with pytest.raises(AccessDenied):
        MemoryManager(
            child, principal_id="owner", guard=lambda: None, **app.actor_snapshot("owner")
        ).list_notes()
    identities.disable_principal("owner", user)
    with pytest.raises(AccessDenied):
        own.delete(other, confirm=True)
    with pytest.raises(AccessDenied):
        own.states([other], deadline=time.monotonic() + 0.02)


def test_guard_revoked_during_write_does_not_commit(make_app):
    app = make_app()
    calls = 0

    def revoke():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise AccessDenied()

    with pytest.raises(AccessDenied):
        create(manager(app, revoke))
    assert manager(app).list_notes()["items"] == []
    assert not list(app.paths.state_dir.glob("note-*.md"))
    assert not app.db.scalar("SELECT count(*) FROM kv WHERE key LIKE 'memory:ref:%'")


def test_guard_revoked_during_output_returns_no_data(make_app):
    app = make_app()
    note = ref(create(manager(app)))
    calls = 0

    def revoke():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise AccessDenied()

    with pytest.raises(AccessDenied):
        manager(app, revoke).open(note)


@pytest.mark.parametrize("bad", [True, 0, -1, 1.0, "1", 2**53])
def test_strict_revision_membership_and_generation(make_app, bad):
    app = make_app()
    m = manager(app)
    note = ref(create(m))
    for forged in (Ref(note.id, note.generation, bad), Ref(note.id, bad, note.revision)):
        with pytest.raises(ManagementError, match="invalid"):
            m.delete(forged, confirm=True)
        assert not verify(m, forged)
    assert m.open(note)
    with pytest.raises(AccessDenied):
        MemoryManager(
            app,
            principal_id="owner",
            membership_version=bad,
            principal_version=1,
            guard=lambda: None,
        ).preference()


def test_preference_is_explicit_and_cas_protected(make_app):
    app = make_app()
    m = manager(app)
    assert m.set_preference(enabled=False, version=0) == Preference(False, 0)
    assert m.set_preference(enabled=True, version=0) == Preference(True, 1)
    for bad in (1, "1", None):
        with pytest.raises(ManagementError, match="invalid"):
            m.set_preference(enabled=bad, version=1)
    with pytest.raises(ManagementError, match="conflict"):
        m.set_preference(enabled=False, version=0)
    with pytest.raises(ManagementError, match="invalid"):
        m.set_preference(enabled=False, version=True)
    create(m)
    assert not scan(m, True)
    app.db.kv_set("memory:auto-lookup", '{"enabled":true,"version":true}')
    assert not scan(m)
    assert m.list_notes()["items"]
    with pytest.raises(ManagementError, match="unavailable"):
        m.preference()


def test_direct_edit_conflicts_and_refresh_imports_exact_bytes(make_app):
    app = make_app()
    m = manager(app)
    old = ref(create(m))
    m.set_preference(enabled=True, version=0)
    actual = next(app.paths.state_dir.glob("note-*.md"))
    edited = "首行\r\n周报口径按产品线\r尾部\n"
    actual.write_bytes(edited.encode())
    assert not scan(m)
    assert not verify(m, old)
    assert states(m, old) == ("unavailable",)
    with pytest.raises(ManagementError, match="conflict"):
        m.delete(old, confirm=True)
    assert actual.read_bytes() == edited.encode()
    refreshed = ref(m.list_notes()["items"][0])
    assert refreshed.id == old.id and refreshed.revision > old.revision
    after = m.correct(
        refreshed, line_start=2, line_end=2, expected="周报口径按产品线", replacement="新口径"
    )
    assert after["text"] == "首行\n新口径\n尾部\n"
    assert actual.read_bytes() == "首行\r\n新口径\r尾部\n".encode()


def test_rename_directory_preserves_pause_origin_and_recreation_gets_new_id(make_app):
    app = make_app()
    m = manager(app)
    app.memory.write_text("/memories/state/old/a.md", "周报口径")
    original = m.list_notes()["items"][0]
    paused = ref(m.pause(ref(original), paused=True))
    app.memory.rename("/memories/state/old", "/memories/state/new")
    moved = m.list_notes()["items"][0]
    assert moved["id"] == paused.id and moved["generation"] > paused.generation
    assert moved["paused"] and moved["source"] == original["source"]
    m.set_preference(enabled=True, version=0)
    assert not scan(m)
    m.delete(ref(moved), confirm=True)
    app.memory.write_text("/memories/state/new/a.md", "周报口径")
    new = m.list_notes()["items"][0]
    assert new["id"] != paused.id
    assert states(m, paused) == ("removed",)
    with pytest.raises(ManagementError, match="not_found"):
        m.open(paused)


def test_explicit_search_open_and_auto_are_separate(make_app):
    app = make_app()
    m = manager(app)
    first = create(m)
    assert m.list_notes(query="口径")["items"][0]["hit"]["line_start"] == 1
    assert not scan(m)
    paused = ref(m.pause(ref(first), paused=True))
    assert not m.list_notes(query="口径")["items"]
    assert m.list_notes(query="口径", include_paused=True)["items"][0]["paused"]
    assert m.open(paused)["text"] == first["text"]
    assert not app.db.scalar("SELECT count(*) FROM memory_usage")


def test_projection_failure_never_claims_success_or_replays(make_app, monkeypatch):
    app = make_app()
    m = manager(app)
    m.set_preference(enabled=True, version=0)
    recover = app.memory._journal.recover
    monkeypatch.setattr(app.memory._journal, "recover", lambda: None)
    for _ in range(2):
        with pytest.raises(ManagementError, match="unconfirmed"):
            create(m)
    assert app.db.scalar("SELECT count(*) FROM memory_versions WHERE path LIKE '%/note-%'") == 1
    assert not scan(m)
    monkeypatch.setattr(app.memory._journal, "recover", recover)
    recover()
    first = create(m)
    assert ref(first) == ref(m.list_notes()["items"][0])
    monkeypatch.setattr(app.memory._journal, "recover", lambda: None)
    with pytest.raises(ManagementError, match="unconfirmed"):
        m.delete(ref(first), confirm=True)
    assert states(m, ref(first)) == ("unavailable",)
    recover()
    assert states(m, ref(first)) == ("removed",)
    with pytest.raises(ManagementError, match="unconfirmed"):
        create(m)
    assert not m.list_notes()["items"]


def test_earlier_run_cannot_republish_reviewed_note(make_app):
    app = make_app()
    path = "/memories/state/reviewed.md"
    app.memory.write_text(path, "周报口径按地区")
    m = manager(app)
    before = ref(m.list_notes()["items"][0])
    run_args = dict(session_key="main", trigger="message", profile="full", model=None, event_ids=[])
    old = app.runs.start(**run_args)
    m.delete(before, confirm=True)
    command = {"command": "create", "path": path, "file_text": "stale"}
    assert app.memory.execute(command, run_id=old).startswith("Error:")
    assert app.memory.read_text(path) is None
    new = app.runs.start(**run_args)
    assert not app.memory.execute(command, run_id=new).startswith("Error:")


@pytest.mark.parametrize("change", ["pause", "hand_edit", "rename_after_review"])
def test_stale_tidy_up_cannot_remove_a_reviewed_note(make_app, change):
    from personal_agent.memory.store import Actor

    app = make_app()
    m = manager(app)
    path = "/memories/state/folder/demo.md"
    app.memory.write_text(path, "周报口径按地区")
    before = ref(m.list_notes()["items"][0])
    args = dict(session_key="main", trigger="message", profile="full", model=None, event_ids=[])
    old = app.runs.start(**args)
    if change == "pause":
        m.pause(before, paused=True)
    elif change == "hand_edit":
        (app.paths.state_dir / "folder" / "demo.md").write_text("周报口径按产品线")
        assert m.list_notes()["items"][0]["revision"] > before.revision
    else:
        m.correct(
            before,
            line_start=1,
            line_end=1,
            expected="周报口径按地区",
            replacement="周报口径按产品线",
        )
        app.memory.rename("/memories/state/folder", "/memories/state/other", actor=Actor.USER)
        path = "/memories/state/other/demo.md"
    cmd = {"command": "delete", "path": path}
    assert app.memory.execute(cmd, actor=Actor.DREAM, run_id=old).startswith("Error:")
    assert app.memory.read_text(path)
    new = app.runs.start(**args)
    assert not app.memory.execute(cmd, actor=Actor.DREAM, run_id=new).startswith("Error:")


def test_old_undo_cannot_remove_owner_paused_note_after_reopen(make_app):
    from personal_agent.memory.store import Actor, MemoryConflictError

    app = make_app()
    m = manager(app)
    path = "/memories/state/prior.md"
    run = app.runs.start(
        session_key="main", trigger="message", profile="full", model=None, event_ids=[]
    )
    app.memory.write_text(path, "周报口径按地区", actor=Actor.AGENT, run_id=run)
    paused = ref(m.pause(ref(m.list_notes()["items"][0]), paused=True))
    reopened = make_app()
    with pytest.raises(MemoryConflictError):
        reopened.memory.revert_run(run)
    assert manager(reopened).open(paused)["paused"]


def test_no_false_source_and_no_links_after_historical_cleanup(make_app):
    app = make_app()
    m = manager(app)
    msg = app.transcript.add_in("web", "周报口径按产品线")
    actual = m.create(title="摘要", text="按产品线", request_id="chat", source={"turn_id": msg.id})
    assert actual["source"] == {"kind": "chat", "turn_id": msg.id}
    unmatched = m.create(
        title="摘要", text="按地区", request_id="other", source={"turn_id": msg.id}
    )
    assert "turn_id" not in unmatched["source"]
    corrected = m.correct(
        ref(actual), line_start=1, line_end=1, expected="按产品线", replacement="按地区"
    )
    assert corrected["source"] == actual["source"]
    app.db.execute("DELETE FROM transcript WHERE id=?", (msg.id,))
    assert "turn_id" not in m.open(ref(corrected))["source"]


def test_external_delete_then_same_name_never_revives_old_ref(make_app):
    app = make_app()
    m = manager(app)
    item = create(m)
    actual = next(app.paths.state_dir.glob("note-*.md"))
    actual.unlink()
    assert m.list_notes()["items"] == []
    assert states(m, ref(item)) == ("removed",)
    actual.write_text(item["text"])
    now = m.list_notes()["items"][0]
    assert now["id"] != item["id"]
    assert now["source"] == {"kind": "external"} and now["paused"]
    with pytest.raises(ManagementError, match="not_found"):
        m.open(ref(item))


def test_edit_while_replacing_never_overwrites_owner_bytes(make_app, monkeypatch):
    app = make_app()
    m = manager(app)
    item = create(m)
    journal = app.memory._journal
    actual = next(app.paths.state_dir.glob("note-*.md"))
    original = journal._replace

    def changed(path, data):
        actual.write_text("owner intervened")
        original(path, data)

    monkeypatch.setattr(journal, "_replace", changed)
    with pytest.raises(ManagementError, match="unconfirmed"):
        m.correct(
            ref(item), line_start=1, line_end=1, expected=item["text"], replacement="web edit"
        )
    assert actual.read_text() == "owner intervened"
    monkeypatch.setattr(journal, "_replace", original)
    app.memory.recover()
    assert m.open(ref(m.list_notes()["items"][0]))["text"] == "owner intervened"


def test_only_bounded_ordinary_candidates_without_fallback(make_app, monkeypatch):
    app = make_app()
    m = manager(app)
    path = "/memories/state/first.md"
    app.memory.write_text(path, "周报口径按产品线")
    for suffix in ["MEMORY.md", "proposals.md", "tasks/a.md", "knowledge/a.md", "other.bin"]:
        app.memory.write_text("/memories/state/" + suffix, "周报口径按地区")
    for i in range(3):
        app.memory.write_text(f"/memories/state/recent-{i}.md", "周报 没有第二个词")
    m.set_preference(enabled=True, version=0)
    monkeypatch.setattr(app.memory, "notes", lambda: pytest.fail("unexpected full inventory"))
    monkeypatch.setattr(m.journal, "get", lambda *_: pytest.fail("unbounded read"))
    monkeypatch.setattr(m.journal, "disk", lambda *_: pytest.fail("unbounded disk read"))
    result = scan(m, limit=1)
    assert len(result) == 1 and result[0].title == "first"
    assert m.last_scan.documents == 4 and m.last_scan.batches == 1
    assert m.last_scan.candidates == 1
    assert m.last_scan.candidate_bytes == m.last_scan.disk_bytes == len(result[0].text.encode())
    assert not scan(m, max_bytes=1) and not m.last_scan.candidates
    assert not scan(m, terms=())
    assert not scan(m, terms=("周",)) and not m.last_scan.documents
    assert not scan(m, terms=("a" * 33,))
    assert not scan(m, terms=("aa", "bb", "cc", "dd"))
    assert not scan(m, terms=("not-present",))
    assert not scan(m, limit=True)
    assert not m.candidates(terms=("周报",), recall_version=1, deadline=time.monotonic() - 1)
    assert m.last_scan.timed_out
    assert not m.verify([result[0]], recall_version=1, deadline=0)


def test_compact_matches_survive_the_byte_limit_then_tie_by_id(make_app):
    app = make_app()
    m = manager(app)
    # Put the weakest full match first by ID, regardless of the generated note IDs.
    notes = sorted((ref(create(m, "初稿", f"draft-{i}")) for i in range(4)), key=lambda n: n.id)
    texts = ("测站水位" + "旧记录" * 32 + "River", "RIVER测站", "水位RIVER测站", "river测站水位")
    for note, text in zip(notes, texts, strict=True):
        m.correct(note, line_start=1, line_end=1, expected="初稿", replacement=text)
    m.set_preference(enabled=True, version=0)
    terms = ("River", "测站", "水位")
    winners = scan(m, terms=terms, limit=2)
    assert [n.id for n in winners] == [notes[2].id, notes[3].id]
    assert m.last_scan.documents == 4 and m.last_scan.batches == 1
    assert m.last_scan.disk_bytes == m.last_scan.candidate_bytes == len("".join(texts[2:]).encode())
    # With room for just one equal-width result, the query order cannot change the winner.
    (winner,) = scan(m, terms=terms[::-1], max_bytes=len(texts[2].encode()))
    assert winner.id == notes[2].id and m.last_scan.candidates == 1
    assert not app.db.scalar("SELECT count(*) FROM memory_usage")


def test_title_coverage_and_rarity_precede_proximity(make_app):
    m = manager(make_app())
    terms = ("北侧", "管线", "阀门")
    # Without full coverage the rarer pair outranks a compact, common pair.
    rare = create(m, "北侧" + "旧记录" * 32 + "阀门", "rare")
    create(m, "北侧管线", "common")
    create(m, "管线", "other")
    m.set_preference(enabled=True, version=0)
    assert [n.id for n in scan(m, terms=terms, limit=1)] == [rare["id"]]
    body = create(m, "北侧管线阀门", "body")
    split = m.create(title="北侧", text="管线阀门", request_id="split")
    title = m.create(title="北侧管线阀门", text="已检修", request_id="title")
    assert [n.id for n in scan(m, terms=terms)] == [title["id"], split["id"], body["id"]]
    m.pause(ref(title), paused=True)
    assert [n.id for n in scan(m, terms=terms, limit=1)] == [split["id"]]


def test_credential_binary_and_linked_notes_are_not_exposed(make_app):
    app = make_app()
    m = manager(app)
    actual = app.paths.state_dir
    fake = "sk-" + "y" * 42
    with pytest.raises(ManagementError, match="invalid"):
        create(m, "周报 " + fake)
    app.memory.write_text("/memories/state/hard.md", "周报口径")
    (actual / "another.md").hardlink_to(actual / "hard.md")
    app.memory.write_text("/memories/state/link.md", "周报口径")
    (actual / "link.md").unlink()
    (actual / "link.md").symlink_to(actual / "hard.md")
    (actual / "secret.md").write_text(fake)
    (actual / "broken.md").write_bytes(b"\xff")
    (actual / ".private.md").write_text("周报")
    (actual / "binary.md").write_bytes(b"abc\x00def")
    (actual / "large.md").write_text("x" * 65537)
    (actual / "README.exe").write_text("周报")
    m.set_preference(enabled=True, version=0)
    assert not scan(m)
    page = m.list_notes()
    assert page["partial"] and not page["items"]
    assert fake not in repr(page)
    assert not app.db.one("SELECT 1 FROM memory_documents WHERE path LIKE '%/secret.md'")


def test_replaced_directory_and_corrupt_control_never_grant_access(make_app, tmp_path):
    app = make_app()
    m = manager(app)
    key = "/memories/state/sub/info.md"
    app.memory.write_text(key, "周报口径")
    note = ref(m.list_notes()["items"][0])
    m.set_preference(enabled=True, version=0)
    actual = app.paths.state_dir / "sub"
    moved = tmp_path / "out"
    actual.rename(moved)
    actual.symlink_to(moved, target_is_directory=True)
    assert not scan(m)
    assert not verify(m, note)
    assert not m.list_notes()["items"]
    with pytest.raises(ManagementError):
        m.delete(note, confirm=True)
    assert (moved / "info.md").read_text() == "周报口径"
    actual.unlink()
    moved.rename(actual)
    app.db.kv_set("memory:note:" + key, '{"paused":"false"}')
    assert not scan(m) and not verify(m, note)
    assert not m.list_notes()["items"]


def test_cursor_binds_filters_and_drift_never_repeats_pages(make_app):
    app = make_app()
    m = manager(app)
    for i in range(5):
        app.memory.write_text(f"/memories/state/{i}.md", f"笔记 {i}")
    first = m.list_notes(limit=2)
    cursor = first["next_cursor"]
    assert cursor and first["partial"]
    second = m.list_notes(limit=2, cursor=cursor)
    last = m.list_notes(limit=2, cursor=second["next_cursor"])
    all_ids = [item["id"] for page in (first, second, last) for item in page["items"]]
    assert len(set(all_ids)) == len(all_ids) == 5
    assert not last["partial"] and last["next_cursor"] is None
    with pytest.raises(ManagementError, match="conflict"):
        m.list_notes(limit=2, query="changed", cursor=cursor)
    m.pause(ref(first["items"][0]), paused=True)
    with pytest.raises(ManagementError, match="conflict"):
        m.list_notes(limit=2, cursor=cursor)
    cursor = m.list_notes(limit=2)["next_cursor"]
    app.clock.advance(901)
    with pytest.raises(ManagementError, match="conflict"):
        m.list_notes(limit=2, cursor=cursor)


def test_current_check_uses_expiration_and_prior_absence_is_not_success(make_app, clock):
    from dataclasses import replace

    app = make_app()
    m = manager(app)
    note = ref(create(m))
    key = app.db.kv_get("memory:ref:" + note.id)
    m.journal.put_control(key, replace(m.journal.control(key), expires_at=clock.now() + 2))
    m.set_preference(enabled=True, version=0)
    assert scan(m) and verify(m, note)
    clock.advance(2)
    assert not scan(m)
    assert states(m, note) == ("expired",)
    assert not verify(m, note)
    assert m.open(note)["expired"] is True
    assert states(m, Ref("0" * 32, 1, 1)) == ("unavailable",)
    assert not verify(m, note, note)


def test_cross_connection_review_excludes_late_writer_and_repeated_id(make_app):
    app = make_app()
    other = make_app()
    first, second = manager(app), manager(other)
    before = create(first)
    assert create(second) == before
    with pytest.raises(ManagementError, match="conflict"):
        create(second, "another topic")
    old = ref(before)
    assert second.open(old) == before
    edit = dict(line_start=1, line_end=1, expected=before["text"], replacement="周报口径按产品线")
    updated = second.correct(old, **edit)
    with pytest.raises(ManagementError, match="conflict"):
        first.correct(old, **edit)
    with pytest.raises(ManagementError, match="conflict"):
        first.delete(old, confirm=True)
    assert first.open(ref(updated)) == updated
    assert len(first.list_notes()["items"]) == 1
    assert first.set_preference(enabled=True, version=0) == Preference(True, 1)
    assert [x.text for x in scan(second)] == ["周报口径按产品线"]


def test_newer_generation_wins_during_final_verification(make_app, monkeypatch):
    app = make_app()
    m = manager(app)
    initial = ref(create(m))
    m.set_preference(enabled=True, version=0)
    check = m.states

    def states_then_pause(*args, **kwargs):
        checked = check(*args, **kwargs)
        manager(app).pause(initial, paused=True)
        return checked

    monkeypatch.setattr(m, "states", states_then_pause)
    assert not verify(m, initial)


@pytest.mark.parametrize("action", ["candidates", "verify"])
def test_revocation_at_the_final_control_check_returns_nothing(make_app, monkeypatch, action):
    app = make_app()
    revoked = False

    def guard():
        if revoked:
            raise AccessDenied()

    m = manager(app, guard)
    item = ref(create(m))
    m.set_preference(enabled=True, version=0)
    check = m._unchanged

    def check_then_revoke(*args):
        nonlocal revoked
        allowed = check(*args)
        revoked = True
        return allowed

    monkeypatch.setattr(m, "_unchanged", check_then_revoke)
    with pytest.raises(AccessDenied):
        if action == "candidates":
            scan(m)
        else:
            verify(m, item)


def test_bad_term_and_deadline_rejected_before_lookup(make_app):
    app = make_app()
    m = manager(app)
    create(m)
    m.set_preference(enabled=True, version=0)
    assert not scan(m, terms=(" " * 64 + "周报",))
    assert m.last_scan.documents == 0
    assert not m.candidates(terms=("周报",), recall_version=1, deadline=2**1024)


def test_exhausted_generation_or_revision_is_never_written(make_app):
    from dataclasses import replace

    from personal_agent.memory.journal import MAX_INT

    app = make_app()
    m = manager(app)
    original = ref(create(m))
    key = app.db.kv_get("memory:ref:" + original.id)
    ctl = m.journal.control(key)
    m.journal.put_control(key, replace(ctl, generation=MAX_INT))
    ref_at_limit = replace(original, generation=MAX_INT)
    with pytest.raises(ManagementError, match="unavailable"):
        m.pause(ref_at_limit, paused=True)
    assert m.open(ref_at_limit)["paused"] is False
    app.db.execute(
        "UPDATE memory_documents SET revision=?,projected_revision=? WHERE path=?",
        (MAX_INT, MAX_INT, key),
    )
    ref_at_limit = replace(ref_at_limit, revision=MAX_INT)
    with pytest.raises(ManagementError, match="unavailable"):
        m.delete(ref_at_limit, confirm=True)
    assert m.open(ref_at_limit)["text"] == "周报口径按地区"


def test_off_on_race_during_scan_drops_all_candidates(make_app, monkeypatch):
    app = make_app()
    m = manager(app)
    create(m)
    m.set_preference(enabled=True, version=0)
    read = m._read_batch

    def read_then_switch(*args):
        candidates = read(*args)
        assert candidates
        another = manager(app)
        another.set_preference(enabled=False, version=1)
        another.set_preference(enabled=True, version=2)
        return candidates

    monkeypatch.setattr(m, "_read_batch", read_then_switch)
    assert not scan(m)
    assert m.preference() == Preference(True, 3)


def test_lock_and_deadline_fail_closed_without_a_fallback(make_app, monkeypatch):
    import sqlite3
    from types import SimpleNamespace

    from personal_agent.memory import manager as module

    m = manager(make_app())
    create(m)
    m.set_preference(enabled=True, version=0)

    def busy(*args, **kwargs):
        assert kwargs["timeout"] == 0
        assert args[0].endswith("?mode=ro")
        raise sqlite3.OperationalError("locked")

    with monkeypatch.context() as patch:
        patch.setattr(module.sqlite3, "connect", busy)
        assert not scan(m)
        assert not m.last_scan.candidate_bytes
    now = 1.0
    original = m._prefilter

    def late(*args):
        nonlocal now
        selected = original(*args)
        now += 0.036
        return selected

    monkeypatch.setattr(m, "_prefilter", late)
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: now))
    assert not m.candidates(terms=("周报",), recall_version=1, deadline=1.05)
    assert m.last_scan.timed_out
    assert not m.last_scan.candidate_bytes


def test_old_projected_note_can_be_enrolled_without_materializing_other_content(make_app):
    app = make_app()
    key = "/memories/state/preupgrade.md"
    app.memory.write_text(key, "周报口径")
    # Model the prior schema, which had no note controls.
    app.db.execute("DELETE FROM kv WHERE key GLOB 'memory:note:*' OR key GLOB 'memory:ref:*'")
    m = manager(app)
    assert not scan(m)
    m.set_preference(enabled=True, version=0)
    assert [note.title for note in scan(m)] == ["preupgrade"]
    assert m.list_notes()["items"][0]["source"] == {"kind": "unknown"}


def test_legacy_files_and_usage_read_stay_separate(make_app):
    app = make_app()
    legacy = app.paths.state_dir / "manual.md"
    legacy.write_text("A weekly verification note")
    m = manager(app)
    m.set_preference(enabled=True, version=0)
    assert not scan(m, terms=("weekly",))
    item = m.list_notes()["items"][0]
    assert item["paused"] and item["source"] == {"kind": "external"}
    active = m.pause(ref(item), paused=False)
    (found,) = scan(m, terms=("WEEKLY",))
    assert Ref(found.id, found.generation, found.revision) == ref(active)
    assert m.open(ref(active))["text"] == legacy.read_text()
    assert not app.db.scalar("SELECT count(*) FROM memory_usage")


def test_broken_control_cannot_turn_a_paused_note_back_on(make_app):
    app = make_app()
    m = manager(app)
    paused = m.pause(ref(create(m)), paused=True)
    key = app.db.kv_get("memory:ref:" + paused["id"])
    app.db.execute("DELETE FROM kv WHERE key=?", ("memory:note:" + key,))
    m.set_preference(enabled=True, version=0)
    assert not scan(m)
    assert not m.list_notes()["items"]
    assert not scan(m)


@pytest.mark.parametrize(
    "value", ["week\x01end", "pass\u200bword=" + "x" * 24, "s\u2060k-" + "a" * 40]
)
def test_control_characters_and_disguised_credentials_are_not_accepted(make_app, value):
    m = manager(make_app())
    with pytest.raises(ManagementError, match="invalid"):
        create(m, value)
    assert not m.list_notes()["items"]


def test_multibyte_and_request_limits_reject_instead_of_clipping(make_app):
    app = make_app()
    m = manager(app)
    with pytest.raises(ManagementError, match="too_large"):
        create(m, "字" * 21846)
    with pytest.raises(ManagementError, match="invalid"):
        m.create(title="示例\n第二行", text="ok", request_id="bad-title")
    with pytest.raises(ManagementError, match="invalid"):
        create(m, request_id="../note")
    title = "𠮷" * 120
    text = "字" * 21845 + "x"
    assert len(text.encode()) == 65536
    item = m.create(title=title, text=text, request_id="max")
    assert m.open(ref(item))["title"] == title
    assert m.open(ref(item))["text"] == text


def test_no_secrets_or_implicit_reads_of_unrelated_templates(make_app, monkeypatch):
    app = make_app()
    app.memory.write_text("/memories/state/MEMORY.md", "leave unchanged")
    app.memory.write_text("/memories/state/tasks/t.md", "# Task")
    journal = app.memory._journal
    m = manager(app)
    key = "/memories/state/relevant.md"
    app.memory.write_text(key, "weekly check")
    note = ref(m.list_notes()["items"][0])
    with monkeypatch.context() as patch:
        patch.setattr(journal, "entries", lambda *_: pytest.fail("must not import all files"))
        patch.setattr(journal, "disk", lambda *_: pytest.fail("must not do unbounded I/O"))
        corrected = m.correct(
            note, line_start=1, line_end=1, expected="weekly check", replacement="accurate"
        )
        m.delete(ref(corrected), confirm=True)
    assert app.memory.read_text("/memories/state/MEMORY.md") == "leave unchanged"
    assert app.memory.read_text("/memories/state/tasks/t.md") == "# Task"


def test_owner_refresh_does_not_enter_other_trees(make_app, monkeypatch):
    import os

    app = make_app()
    m = manager(app)
    ordinary = app.paths.state_dir / "folder"
    ordinary.mkdir()
    (ordinary / "ok.md").write_text("周报口径")
    excluded = ("knowledge", "tasks", "node_modules", ".hidden", "TASKS")
    for name in excluded:
        other = ordinary / name
        other.mkdir(exist_ok=True)
        (other / "elsewhere.md").write_text("other purposes")
    opened = os.open

    def check(path, *args, **kwargs):
        assert path not in excluded
        return opened(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", check)
        assert [item["title"] for item in m.list_notes()["items"]] == ["ok"]


def test_owner_refresh_pages_across_130_files_and_empty_search_windows(make_app):
    app = make_app()
    m = manager(app)
    names = [f"n-{i:03d}" for i in range(130)]
    for name in names:
        text = "周报口径按产品线" if name == names[-1] else "其他内容"
        (app.paths.state_dir / (name + ".md")).write_text(text)
    items = []
    cursor = None
    for count in [20] * 6 + [10]:
        page = m.list_notes(cursor=cursor)
        assert len(page["items"]) == count
        items.extend(page["items"])
        cursor = page["next_cursor"]
        assert page["partial"] == bool(cursor)
    assert cursor is None
    assert [item["title"] for item in items] == names
    assert len({item["id"] for item in items}) == 130
    for count in [0, 0, 1]:
        page = m.list_notes(query="周报口径", include_paused=True, cursor=cursor)
        assert len(page["items"]) == count
        cursor = page["next_cursor"]
        assert page["partial"] == bool(cursor)
    assert not cursor and page["items"][0]["id"] == items[-1]["id"]
    assert not app.db.scalar("SELECT count(*) FROM memory_usage")


def test_corrupt_create_receipt_never_replays(make_app):
    app = make_app()
    m = manager(app)
    first = create(m)
    app.db.execute("UPDATE kv SET value='' WHERE key GLOB 'memory:create:*'")
    with pytest.raises(ManagementError, match="unconfirmed"):
        create(m)
    assert [ref(item) for item in m.list_notes()["items"]] == [ref(first)]


def test_post_commit_failure_keeps_private_details_out_of_logs(make_app, monkeypatch, caplog):
    app = make_app()
    m = manager(app)

    def failed():
        raise OSError("private-projection-marker")

    monkeypatch.setattr(m.journal, "recover", failed)
    with pytest.raises(ManagementError, match="unconfirmed"):
        create(m)
    assert "private-projection-marker" not in caplog.text
    assert "post-commit projection failed" in caplog.text
    assert app.db.scalar("SELECT count(*) FROM memory_versions WHERE path LIKE '%/note-%'") == 1
