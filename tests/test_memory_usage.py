"""Which notes earn their place: counting opens, note metadata, and the budget of the index.

Codex caps the memory summary it injects (2,500 tokens) and picks what to remember by use; letta-code
and Anthropic's always-on guide both have a scheduled process curate memory. For that process to
prune by evidence, the store counts how many runs open each note, and keeps what it knows about each
note outside the note itself. What must hold: only the agent's own looking counts (not the nightly
pass's, not the owner's), a run counts once however often it looks, a failure to count never becomes
a failed `view`, deleting or renaming a note takes its count with it, and the index is cut by tokens
at the same line `pa doctor` reports.

哪些笔记配得上它的位置：数打开次数、笔记元数据、以及索引的预算。

Codex 给它注入的记忆摘要设了上限（2,500 token），并按使用情况挑要记的；letta-code 和 Anthropic 的
始终在线指南，都有一个定时的流程来整理记忆。为了让那个流程能凭证据修剪，store 数每篇笔记被多少次运行
打开，并把它知道的关于每篇笔记的情况，放在笔记本身之外。必须成立的是：只有 agent 自己的查看才算（整理
那一遍的不算，主人的不算）；一次运行不管看多少次，只算一次；数不上，绝不会变成一次失败的 `view`；删除
或改名，会带走它的计数；索引按 token 切，切口和 `pa doctor` 报告的是同一行。
"""

from __future__ import annotations

import sqlite3

import pytest

from personal_agent.clock import ManualClock
from personal_agent.config import Config, MemoryConfig
from personal_agent.doctor import _index_check, static_checks
from personal_agent.memory.store import (
    INDEX_PATH,
    USAGE_SINCE,
    Actor,
    MemoryStore,
    index_tokens,
)

NOTE = "/memories/state/cars.md"


@pytest.fixture
def store(paths, db, clock) -> MemoryStore:
    return MemoryStore(paths, db, MemoryConfig(), clock)


def make(store: MemoryStore, path: str = NOTE, text: str = "# cars\nthe blue one is a Golf\n"):
    store.write_text(path, text, actor=Actor.USER)


def look(store: MemoryStore, path: str = NOTE, run: str | None = "r1", actor=Actor.AGENT) -> str:
    return store.execute({"command": "view", "path": path}, actor=actor, run_id=run)


def reads(db, path: str = NOTE) -> int:
    row = db.one("SELECT reads FROM memory_usage WHERE path = ?", (path,))
    return 0 if row is None else row["reads"]


# ---- counting opens -------------------------------------------------------------------------
def test_a_run_that_opens_a_note_counts_once(store, db):
    make(store)
    assert "the blue one" in look(store)
    assert reads(db) == 1


def test_looking_again_in_the_same_run_does_not_count_again(store, db):
    make(store)
    look(store, run="r1")
    look(store, run="r1")
    assert reads(db) == 1
    look(store, run="r2")
    assert reads(db) == 2


def test_a_view_without_a_run_counts_every_time(store, db):
    make(store)
    look(store, run=None)
    look(store, run=None)
    assert reads(db) == 2


def test_the_last_open_is_remembered_with_its_run_and_time(store, db, clock: ManualClock):
    make(store)
    clock.set(1_000.0)
    look(store, run="r1")
    clock.set(2_000.0)
    look(store, run="r2")
    row = db.row("SELECT * FROM memory_usage WHERE path = ?", (NOTE,))
    assert (row["reads"], row["last_read_at"], row["last_run_id"]) == (2, 2_000.0, "r2")


@pytest.mark.parametrize("actor", [Actor.DREAM, Actor.USER, Actor.SYSTEM])
def test_only_the_agents_own_looking_counts(store, db, actor):
    make(store)
    look(store, actor=actor)
    assert reads(db) == 0


def test_a_directory_listing_and_a_missing_file_count_for_nothing(store, db):
    make(store)
    look(store, "/memories/state")
    look(store, "/memories/state/nope.md")
    look(store, "../../etc/passwd")
    assert db.scalar("SELECT COUNT(*) FROM memory_usage") == 0


def test_viewing_with_a_range_counts_like_any_other_look(store, db):
    make(store, text="a\nb\nc\n")
    store.execute({"command": "view", "path": NOTE, "view_range": [2, 3]}, run_id="r1")
    assert reads(db) == 1


def test_editing_a_note_is_not_opening_it(store, db):
    make(store)
    store.execute(
        {"command": "str_replace", "path": NOTE, "old_str": "Golf", "new_str": "Polo"},
        actor=Actor.AGENT,
        run_id="r1",
    )
    assert reads(db) == 0


def test_a_failure_to_count_never_becomes_a_failed_view(store, db, monkeypatch):
    make(store)
    original = db.execute

    def broken(sql, params=()):
        if "memory_usage" in sql:
            raise sqlite3.OperationalError("database is locked")
        return original(sql, params)

    monkeypatch.setattr(db, "execute", broken)
    assert "the blue one" in look(store)


# ---- deleting and renaming ------------------------------------------------------------------
def test_deleting_a_note_takes_its_count_with_it(store, db):
    make(store)
    look(store)
    assert store.execute({"command": "delete", "path": NOTE}, actor=Actor.AGENT) is not None
    assert reads(db) == 0


def test_deleting_a_folder_takes_the_counts_of_everything_in_it(store, db):
    make(store, "/memories/state/trips/rome.md")
    make(store, "/memories/state/trips/oslo.md")
    make(store, "/memories/state/trips-old.md")  # shares a prefix, is not inside it
    for path in ("trips/rome.md", "trips/oslo.md", "trips-old.md"):
        look(store, f"/memories/state/{path}")
    store.execute({"command": "delete", "path": "/memories/state/trips"}, actor=Actor.AGENT)
    assert reads(db, "/memories/state/trips/rome.md") == 0
    assert reads(db, "/memories/state/trips/oslo.md") == 0
    assert reads(db, "/memories/state/trips-old.md") == 1


def test_renaming_a_note_moves_its_count(store, db):
    make(store)
    look(store)
    store.execute(
        {"command": "rename", "old_path": NOTE, "new_path": "/memories/state/autos.md"},
        actor=Actor.AGENT,
    )
    assert reads(db) == 0
    assert reads(db, "/memories/state/autos.md") == 1


def test_renaming_a_folder_moves_the_counts_inside_it(store, db):
    make(store, "/memories/state/trips/rome.md")
    look(store, "/memories/state/trips/rome.md")
    store.execute(
        {
            "command": "rename",
            "old_path": "/memories/state/trips",
            "new_path": "/memories/state/tour",
        },
        actor=Actor.AGENT,
    )
    assert reads(db, "/memories/state/tour/rome.md") == 1
    assert reads(db, "/memories/state/trips/rome.md") == 0


def test_undoing_a_run_that_created_a_note_drops_the_count_too(store, db):
    store.execute(
        {"command": "create", "path": NOTE, "file_text": "hello\n"}, actor=Actor.AGENT, run_id="r9"
    )
    look(store, run="r10")
    assert reads(db) == 1
    store.revert_run("r9")
    assert reads(db) == 0


# ---- when counting began --------------------------------------------------------------------
def test_counting_starts_the_first_time_anyone_asks_and_never_moves(store, db, clock):
    clock.set(5_000.0)
    assert store.watching_since() == 5_000.0
    clock.set(9_000.0)
    assert store.watching_since() == 5_000.0
    assert db.kv_get(USAGE_SINCE) == "5000.0"


def test_a_note_opened_before_the_count_began_is_not_called_unopened(store, clock):
    """The first look starts the clock, so that "nobody opened it" can only mean "nobody opened it
    since we started looking".

    第一次查看让计时开始，这样“没人打开过它”只可能是“从我们开始看起，没人打开过它”。
    """
    clock.set(100.0)
    make(store)
    since = store.watching_since()
    assert since == 100.0
    clock.set(100.0 + 30 * 86_400)
    assert store.watching_since() == since


def test_starting_up_records_when_counting_began(store, clock):
    clock.set(7_000.0)
    store.recover()
    assert store.watching_since() == 7_000.0


def test_an_unreadable_start_time_is_replaced_not_trusted(store, db, clock):
    db.kv_set(USAGE_SINCE, "yesterday", now=0.0)
    clock.set(8_000.0)
    assert store.watching_since() == 8_000.0


# ---- what is known about a note -------------------------------------------------------------
def test_notes_say_who_wrote_and_changed_them_and_when(store, db, clock):
    clock.set(1_000.0)
    store.write_text("/memories/state/cars.md", "v1\n", actor=Actor.AGENT, run_id="a")
    clock.set(2_000.0)
    store.write_text("/memories/state/cars.md", "v2 is longer\n", actor=Actor.DREAM, run_id="b")
    clock.set(3_000.0)
    look(store, run="c")
    (note,) = [n for n in store.notes() if n.path == "/memories/state/cars.md"]
    assert note.created_at == 1_000.0 and note.created_by == "agent"
    assert note.changed_at == 2_000.0 and note.changed_by == "dream"
    assert note.size == len("v2 is longer\n")
    assert note.reads == 1 and note.last_read_at == 3_000.0


def test_a_note_nobody_opened_has_no_reads_and_no_last_read(store):
    make(store)
    (note,) = [n for n in store.notes() if n.path == NOTE]
    assert note.reads == 0 and note.last_read_at is None


def test_notes_only_lists_the_agents_own_files_sorted_by_path(store):
    make(store, "/memories/state/b.md")
    make(store, "/memories/state/a.md")
    make(store, "/memories/state/tasks/t1.md")
    store.write_text("/memories/preferences/instructions.md", "mine\n", actor=Actor.USER)
    paths = [n.path for n in store.notes()]
    assert paths == sorted(paths)
    assert "/memories/state/a.md" in paths and "/memories/state/tasks/t1.md" in paths
    assert not any(p.startswith("/memories/preferences") for p in paths)


def test_a_renamed_note_keeps_a_history_that_starts_at_the_rename(store, clock):
    clock.set(1_000.0)
    make(store)
    clock.set(2_000.0)
    store.execute(
        {"command": "rename", "old_path": NOTE, "new_path": "/memories/state/autos.md"},
        actor=Actor.AGENT,
    )
    (note,) = [n for n in store.notes() if n.path == "/memories/state/autos.md"]
    assert note.changed_at == 2_000.0 and note.changed_by == "agent"


def test_the_notes_stay_plain_markdown(store, paths):
    make(store)
    look(store)
    store.notes()
    assert (paths.state_dir / "cars.md").read_text() == "# cars\nthe blue one is a Golf\n"


# ---- the index budget -----------------------------------------------------------------------
def write_index(store: MemoryStore, lines: list[str]) -> None:
    store.write_text(INDEX_PATH, "\n".join(lines), actor=Actor.SYSTEM)


def test_the_index_is_cut_by_tokens_where_the_count_says(paths, db, clock):
    small = MemoryStore(paths, db, MemoryConfig(index_max_tokens=200), clock)
    lines = [f"- 话题{n:02d}：" + "说明" * 10 for n in range(30)]
    each = index_tokens(lines[0])
    assert each == 24  # 23 Chinese characters (the colon is wide too), and "- 00" is one token
    write_index(small, lines)
    shown = small.load_index().split("\n")
    kept = [line for line in shown if line.startswith("- ")]
    assert len(kept) == 200 // each == 8  # a ninth line would pass 200
    assert "22 more lines not shown" in shown[-1]


def test_an_index_exactly_as_big_as_the_cap_is_shown_whole(paths, db, clock):
    small = MemoryStore(paths, db, MemoryConfig(index_max_tokens=200), clock)
    lines = ["- " + "x" * 78 for _ in range(10)]  # 80 characters: 20 tokens each
    assert index_tokens("\n".join(lines)) == 200
    write_index(small, lines)
    assert small.load_index() == "\n".join(lines)
    write_index(small, [*lines, "- one more"])
    shown = small.load_index().split("\n")
    assert len(shown) == 11 and "1 more lines not shown" in shown[-1]


def test_the_cut_and_the_reported_size_agree(paths, db, clock):
    store = MemoryStore(paths, db, MemoryConfig(index_max_tokens=500), clock)
    lines = [f"- topic {n}: see state/topic-{n}.md for the details" for n in range(80)]
    write_index(store, lines)
    used, shown = store.index_use()
    assert shown == 500 and used == index_tokens("\n".join(lines)) and used > 500
    kept = [line for line in store.load_index().split("\n") if line.startswith("- ")]
    assert index_tokens("\n".join(kept)) <= 500 < index_tokens("\n".join(lines[: len(kept) + 1]))


def test_a_short_index_is_shown_whole(store):
    write_index(store, ["- cars: state/cars.md", "- trips: state/trips.md"])
    assert store.load_index() == "- cars: state/cars.md\n- trips: state/trips.md"
    used, shown = store.index_use()
    assert 0 < used < shown


def test_no_index_costs_nothing(store):
    assert store.index_use() == (0, MemoryConfig().index_max_tokens)


def test_chinese_costs_a_token_a_character_and_english_four_characters(store):
    assert index_tokens("你好世界") == 4
    assert index_tokens("a" * 40) == 10
    assert index_tokens("a\nb") == 2  # every line is at least a token if it has anything
    assert index_tokens("") == 0


def test_the_token_cap_has_a_floor_so_the_index_cannot_be_switched_off_by_accident():
    with pytest.raises(ValueError):
        MemoryConfig(index_max_tokens=10)


# ---- what `pa doctor` says ------------------------------------------------------------------
def doctor_says(paths, text: str | bytes | None, cap: int = 400):
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    index = paths.state_dir / "MEMORY.md"
    if isinstance(text, bytes):
        index.write_bytes(text)
    elif text is not None:
        index.write_text(text, encoding="utf-8")
    return _index_check(paths, Config(memory=MemoryConfig(index_max_tokens=cap)))


def topics(count: int) -> str:
    return "\n".join(f"- topic {n}: state/t{n}.md" for n in range(count))  # about 6 tokens each


def test_doctor_is_content_while_the_index_has_room(paths):
    check = doctor_says(paths, topics(20))
    assert check.name == "memory index" and check.status == "ok"
    assert "of the 400 tokens that go with every request" in check.detail


def test_doctor_warns_when_the_index_is_nearly_full(paths):
    check = doctor_says(paths, topics(55))  # about 330 of 400
    assert check.status == "warn" and "nearly full" in check.detail
    assert "tidy-up pass shortens it" in check.fix


def test_doctor_warns_that_the_rest_is_cut_off_when_it_is_over(paths):
    check = doctor_says(paths, topics(100))
    assert check.status == "warn" and "the rest is cut off" in check.detail


def test_doctor_has_nothing_to_say_about_a_missing_index(paths):
    check = doctor_says(paths, None)
    assert check.status == "ok" and "about 0 of the 400" in check.detail


def test_doctor_does_not_fail_on_an_index_that_is_not_text(paths):
    check = doctor_says(paths, b"\xff\xfe\x00bad")
    assert check.status == "warn" and "MEMORY.md cannot be read" in check.detail


def test_the_index_check_is_part_of_the_static_checks(paths):
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    assert "memory index" in [c.name for c in static_checks(paths)]
