"""The agent's notes as one conversation is shown them: kept the same while that is cheap.

一段对话看到的、agent 自己的笔记：在保持不变还便宜的时候，保持不变。
"""

from __future__ import annotations

import pytest

from personal_agent.harness.cachewatch import LIFETIME_S
from personal_agent.harness.memoryview import (
    MAX_AGE_S,
    MAX_NAMES,
    SWEEP_EVERY_S,
    MemoryViews,
    Snapshot,
    describe_change,
)

INDEX = "# Index\n- flights: see flights.md"
TASKS = "- tasks/photos.md: Sort the photos [status: waiting]\n- tasks/tax.md: File taxes [status: open]"


@pytest.fixture
def views(db):
    return MemoryViews(db)


def resolve(views, *, index=INDEX, tasks=TASKS, epoch=0, last=None, now=1000.0, **more):
    return views.resolve(
        "s", index=index, tasks=tasks, epoch=epoch, last_activity=last, now=now, **more
    )


# ---- describing a change -------------------------------------------------------------------
# ---- 描述一处变化 ----
def snapshot(index=INDEX, tasks=TASKS) -> Snapshot:
    return Snapshot(epoch=0, index=index, tasks=tasks, at=0.0)


def test_nothing_is_said_when_nothing_changed():
    assert describe_change(snapshot(), INDEX, TASKS) is None


def test_an_edit_of_the_index_is_said():
    text = describe_change(snapshot(), INDEX + "\n- new line", TASKS)
    assert text and "the memory index (/memories/state/MEMORY.md) was edited" in text
    assert "Read /memories/state/" in text


def test_new_updated_and_finished_tasks_are_named():
    now = (
        "- tasks/photos.md: Sort the photos [status: done by the owner]\n"
        "- tasks/trip.md: Plan the trip [status: open]"
    )
    text = describe_change(snapshot(), INDEX, now)
    assert text
    assert "new open tasks: tasks/trip.md" in text
    assert "tasks updated: tasks/photos.md" in text
    assert "no longer open: tasks/tax.md" in text


def test_a_long_list_of_tasks_is_counted_after_a_few_names():
    many = "\n".join(f"- tasks/t{i}.md: Job {i} [status: open]" for i in range(MAX_NAMES + 4))
    text = describe_change(snapshot(tasks=""), INDEX, many)
    assert text and "and 4 more" in text
    assert f"tasks/t{MAX_NAMES - 1}.md" in text and f"tasks/t{MAX_NAMES}.md" not in text


def test_a_line_that_is_not_a_task_line_is_ignored():
    assert describe_change(snapshot(tasks="noise"), INDEX, "other noise") is None


# ---- keeping a view ------------------------------------------------------------------------
# ---- 保持一个视图 ----
def test_the_first_look_takes_the_notes_as_they_are(views):
    view = resolve(views)
    assert INDEX in view.memory and "Sort the photos" in view.memory
    assert view.fresh and view.notice == () and view.token is None


def test_the_same_conversation_keeps_what_it_was_shown_and_is_told_what_changed(views):
    first = resolve(views, last=None, now=1000.0)
    later = resolve(views, index=INDEX + "\n- a note taken since", last=1100.0, now=1200.0)
    assert later.memory == first.memory
    assert "a note taken since" not in later.memory
    assert not later.fresh
    [notice] = later.notice
    assert "the memory index" in notice and later.token


def test_a_notice_is_said_once_after_it_is_marked_as_told(views):
    resolve(views, now=1000.0)
    changed = INDEX + "\n- a note taken since"
    said = resolve(views, index=changed, last=1100.0, now=1200.0)
    assert said.notice
    views.told("s", said.token)
    again = resolve(views, index=changed, last=1200.0, now=1300.0)
    assert again.notice == () and again.token is None


def test_a_notice_that_was_not_stored_is_said_again(views):
    """If the message that carried it never reached the log, nothing was said yet.

    如果带着它的那条消息没有进到日志里，就等于什么都还没说。
    """
    resolve(views, now=1000.0)
    changed = INDEX + "\n- a note taken since"
    resolve(views, index=changed, last=1100.0, now=1200.0)
    again = resolve(views, index=changed, last=1100.0, now=1300.0)
    assert again.notice


def test_a_further_change_of_another_kind_is_said_even_after_an_earlier_one(views):
    resolve(views, now=1000.0)
    one = resolve(views, index=INDEX + "\n- one", last=1100.0, now=1200.0)
    views.told("s", one.token)
    more = TASKS + "\n- tasks/new.md: Something new [status: open]"
    two = resolve(views, index=INDEX + "\n- one", tasks=more, last=1200.0, now=1300.0)
    assert two.notice and two.token != one.token
    assert "tasks/new.md" in two.notice[0] and "the memory index" in two.notice[0]


def test_a_second_edit_of_the_index_is_not_announced_again(views):
    """The model has been told that the index it was shown is out of date, and where to read the
    current one; saying it for every further edit would only add noise to every message.

    模型已经被告知它看到的索引过期了，也被告知去哪里读当前的；之后每改一次都再说一遍，只会给每条消息添噪音。
    """
    resolve(views, now=1000.0)
    one = resolve(views, index=INDEX + "\n- one", last=1100.0, now=1200.0)
    views.told("s", one.token)
    two = resolve(views, index=INDEX + "\n- one\n- two", last=1200.0, now=1300.0)
    assert two.notice == ()


def test_a_conversation_that_was_summarised_takes_the_notes_again(views):
    first = resolve(views, epoch=0, now=1000.0)
    after = resolve(views, index=INDEX + "\n- new", epoch=17, last=1100.0, now=1200.0)
    assert after.fresh and after.memory != first.memory and after.notice == ()


def test_a_conversation_that_went_quiet_takes_the_notes_again(views):
    resolve(views, now=1000.0)
    changed = INDEX + "\n- new"
    still = resolve(views, index=changed, last=1000.0, now=1000.0 + LIFETIME_S - 1)
    assert not still.fresh
    after = resolve(views, index=changed, last=1000.0, now=1000.0 + LIFETIME_S + 1)
    assert after.fresh and "- new" in after.memory and after.notice == ()


def test_a_conversation_that_never_stops_still_takes_the_notes_now_and_then(views):
    resolve(views, now=1000.0)
    changed = INDEX + "\n- new"
    just_before = 1000.0 + MAX_AGE_S - 1
    assert not resolve(views, index=changed, last=just_before - 5, now=just_before).fresh
    after = 1000.0 + MAX_AGE_S + 1
    assert resolve(views, index=changed, last=after - 5, now=after).fresh


def test_a_view_that_was_refreshed_is_the_one_kept_from_then_on(views):
    resolve(views, now=1000.0)
    changed = INDEX + "\n- new"
    resolve(views, index=changed, epoch=3, last=1100.0, now=1200.0)
    later = resolve(views, index=changed + "\n- newer", epoch=3, last=1200.0, now=1300.0)
    assert "- new" in later.memory and "- newer" not in later.memory
    assert not later.fresh


def test_a_conversation_nobody_has_written_in_yet_takes_the_notes(views):
    resolve(views, now=1000.0)
    again = resolve(views, index=INDEX + "\n- new", last=None, now=1001.0)
    assert again.fresh and "- new" in again.memory


def test_each_conversation_has_its_own_view(views):
    views.resolve("a", index="A", tasks="", epoch=0, last_activity=None, now=0.0)
    views.resolve("b", index="B", tasks="", epoch=0, last_activity=None, now=0.0)
    a = views.resolve("a", index="A2", tasks="", epoch=0, last_activity=1.0, now=2.0)
    b = views.resolve("b", index="B2", tasks="", epoch=0, last_activity=1.0, now=2.0)
    assert "A" in a.memory and "A2" not in a.memory
    assert "B" in b.memory and "B2" not in b.memory


def test_with_freezing_off_the_notes_are_always_the_current_ones(views):
    resolve(views, now=1000.0, freeze=False)
    view = resolve(views, index=INDEX + "\n- new", last=1100.0, now=1200.0, freeze=False)
    assert "- new" in view.memory and view.notice == ()
    # nothing is kept, so turning freezing on later starts from the notes as they are then
    on = resolve(views, index=INDEX + "\n- newer", last=1200.0, now=1300.0)
    assert on.fresh and "- newer" in on.memory


def test_a_damaged_record_is_treated_as_no_record(views, db):
    db.kv_set("memview:s", "not json at all")
    view = resolve(views, now=1000.0)
    assert view.fresh and INDEX in view.memory
    db.kv_set("memview:s", '{"epoch": "x"}')
    assert resolve(views, now=1001.0, last=1000.0).fresh


def test_telling_is_a_no_op_without_a_notice_or_a_record(views):
    views.told("nobody", "abc")
    views.told("s", None)
    resolve(views, now=1000.0)
    views.told("s", None)
    assert resolve(views, index=INDEX + "\n- x", last=1001.0, now=1002.0).fresh is not True


def test_a_dropped_view_is_taken_again(views):
    resolve(views, now=1000.0)
    views.drop("s")
    assert resolve(views, index=INDEX + "\n- new", last=1001.0, now=1002.0).fresh


# ---- clearing out what nobody can use ---------------------------------------------------------
# ---- 清掉没人能用的 ----
def rows(db) -> list[str]:
    return [
        r["key"] for r in db.query("SELECT key FROM kv WHERE key LIKE 'memview:%' ORDER BY key")
    ]


def look(views, session, now):
    return views.resolve(session, index=INDEX, tasks=TASKS, epoch=0, last_activity=None, now=now)


def test_a_snapshot_older_than_any_conversation_may_keep_is_removed(db, views):
    look(views, "old", 1000.0)
    look(views, "newer", 1000.0 + MAX_AGE_S - 60)
    assert rows(db) == ["memview:newer", "memview:old"]

    # a look at another conversation, long enough after, clears what is too old to be of use
    look(views, "today", 1000.0 + MAX_AGE_S + SWEEP_EVERY_S)
    assert rows(db) == ["memview:newer", "memview:today"]


def test_the_sweep_is_asked_for_often_and_done_rarely(db, views):
    start = 1_000_000.0
    assert views.sweep(start) == 0  # nothing there yet; it counts as the sweep for this hour
    db.kv_set("memview:ghost", "{}", now=start - 2 * MAX_AGE_S)
    assert views.sweep(start + 60) == 0  # asked again a minute later: not done
    assert "memview:ghost" in rows(db)
    assert views.sweep(start + SWEEP_EVERY_S) == 1
    assert "memview:ghost" not in rows(db)


def test_the_sweep_leaves_other_keys_alone(db, views):
    db.kv_set("maintenance:last", "{}", now=0.0)
    db.kv_set("dream:pending:r1", "{}", now=0.0)
    look(views, "a", 0.0)
    assert views.sweep(10 * MAX_AGE_S) == 1
    assert db.kv_get("maintenance:last") == "{}" and db.kv_get("dream:pending:r1") == "{}"


def test_a_conversation_that_comes_back_after_its_snapshot_was_swept_just_takes_a_new_one(views):
    first = look(views, "s", 0.0)
    views.sweep(10 * MAX_AGE_S)
    again = views.resolve(
        "s", index=INDEX, tasks=TASKS, epoch=0, last_activity=10 * MAX_AGE_S - 5, now=10 * MAX_AGE_S
    )
    assert again.fresh and again.memory == first.memory
