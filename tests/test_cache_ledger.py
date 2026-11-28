"""The record of what every model call read from, and wrote into, the provider's prompt cache.

每次模型调用从提供方的提示词缓存里读了什么、往里写了什么的记录。
"""

from __future__ import annotations

import sqlite3

import pytest

from personal_agent.core.cachereport import build_report
from personal_agent.core.runs import CacheNote, RunStore
from personal_agent.db import MIGRATIONS, open_database
from personal_agent.harness.cachewatch import (
    COLD,
    HISTORY,
    IDLE,
    INSTRUCTIONS,
    LAYOUT,
    MEMORY,
    MODEL,
    PROVIDER,
    SUMMARY,
    TIER,
    TOOLS,
    WINDOW,
    CacheWatch,
    Shape,
    changed,
    digest,
    item_digest,
    judge,
    shape_of,
    tools_digest,
)


@pytest.fixture
def runs(db, clock):
    return RunStore(db, clock)


def start(runs) -> str:
    return runs.start(
        session_key="main", trigger="message", profile="full", model="gpt-6.1-sol", event_ids=[]
    )


# ---- the table -------------------------------------------------------------------------------
# ---- 表 ----
def test_rows_from_before_the_ledger_are_kept_and_say_so(tmp_path):
    """An upgrade must not lose the usage that was recorded, nor invent what it did not know.

    升级不能丢掉已经记下的用量，也不能编造它当时不知道的东西。
    """
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    for number, script in enumerate(MIGRATIONS[:-1], start=1):
        if callable(script):
            old.execute("BEGIN IMMEDIATE")
            script(old)
            old.execute(f"PRAGMA user_version = {number}")
            old.execute("COMMIT")
        else:
            old.executescript(
                f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;"
            )
    old.execute(
        "INSERT INTO usage_events(run_id, at, requests, input_tokens, cached_tokens, "
        "output_tokens, cost_usd) VALUES ('r1', 100.0, 1, 5000, 4000, 20, 0.5)"
    )
    old.commit()
    old.close()

    db = open_database(path)
    try:
        row = db.one("SELECT * FROM usage_events WHERE run_id = 'r1'")
        assert row["input_tokens"] == 5000 and row["cost_usd"] == 0.5
        assert (row["source"], row["model"], row["layout"], row["miss"]) == ("", "", "", None)
        assert row["cache_write_tokens"] == 0 and row["lost_tokens"] == 0
    finally:
        db.close()


def test_a_usage_row_remembers_what_the_request_was_made_of(runs, db):
    run_id = start(runs)
    note = CacheNote(
        layout="layered",
        tools="abc",
        static="def",
        memory="ghi",
        items=4,
        written=900,
        written_12h=800,
        miss="memory",
        lost=1200,
    )
    runs.add_usage(
        run_id,
        input_tokens=6000,
        cached_tokens=4000,
        output_tokens=10,
        cost_usd=0.01,
        source="agent",
        model="gpt-6.1-sol",
        cache=note,
    )
    row = db.one("SELECT * FROM usage_events")
    assert (row["source"], row["model"], row["layout"]) == ("agent", "gpt-6.1-sol", "layered")
    assert (row["tools_fp"], row["static_fp"], row["memory_fp"]) == ("abc", "def", "ghi")
    assert (row["items_n"], row["cache_write_tokens"], row["cache_write_12h_tokens"]) == (
        4,
        900,
        800,
    )
    assert (row["miss"], row["lost_tokens"]) == ("memory", 1200)


def test_a_usage_row_without_a_note_is_still_a_usage_row(runs, db):
    run_id = start(runs)
    runs.add_usage(run_id, input_tokens=10, cost_usd=0.001, source="guardian")
    row = db.one("SELECT * FROM usage_events")
    assert row["source"] == "guardian" and row["layout"] == "" and row["miss"] is None
    assert runs.get(run_id).input_tokens == 10


# ---- fingerprints ----------------------------------------------------------------------------
# ---- 指纹 ----
def shape(**changes) -> Shape:
    base = {
        "layout": "layered",
        "tools": "t1",
        "static": "s1",
        "memory": "m1",
        "items": ("a", "b", "c"),
    }
    base.update(changes)
    return Shape(**base)


def test_a_fingerprint_is_stable_and_short():
    assert digest("hello") == digest("hello") != digest("hellO")
    assert len(digest("hello")) == 10
    assert item_digest({"role": "user", "content": "x"}) == item_digest(
        {"content": "x", "role": "user"}
    )
    assert item_digest("x") != item_digest("y")


def test_an_item_the_json_encoder_cannot_handle_still_gets_a_fingerprint():
    circular: dict = {}
    circular["me"] = circular
    assert len(item_digest(circular)) == 8


class Tool:
    def __init__(self, name: str, description: str = "", schema: dict | None = None):
        self.name = name
        self.description = description
        self.params_json_schema = schema or {}


def test_the_order_of_the_tools_is_part_of_the_fingerprint():
    a, b = Tool("a"), Tool("b")
    assert tools_digest([a, b]) != tools_digest([b, a])
    assert tools_digest([a, b]) == tools_digest([Tool("a"), Tool("b")])


def test_a_changed_description_or_schema_is_a_changed_tool():
    base = tools_digest([Tool("a", "does x", {"type": "object"})])
    assert base != tools_digest([Tool("a", "does y", {"type": "object"})])
    assert base != tools_digest([Tool("a", "does x", {"type": "string"})])


def test_a_tool_without_a_schema_is_still_fingerprinted():
    class Hosted:
        pass

    assert len(tools_digest([Hosted()])) == 10


# ---- naming the first thing that changed ----------------------------------------------------
# ---- 指出第一个变了的东西 ----
@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"layout": "classic"}, LAYOUT),
        ({"tools": "t2"}, TOOLS),
        ({"static": "s2"}, INSTRUCTIONS),
        ({"memory": "m2"}, MEMORY),
        ({"items": ("a", "X", "c")}, HISTORY),
        ({"items": ("b", "c", "d")}, WINDOW),
        ({"items": ("a", "b", "c", "d")}, None),
    ],
)
def test_the_first_thing_that_changed_is_named(changes, reason):
    assert changed(shape(), shape(**changes)) == reason


def test_the_earlier_part_of_the_prompt_is_blamed_first():
    """The tools come before the rules, which come before the notes: a change early in the prompt
    is the one that made everything after it miss.

    工具在规则之前，规则在笔记之前：提示词里靠前的变化，才是让它之后的一切都落空的那个。
    """
    assert changed(shape(), shape(tools="t2", static="s2", memory="m2")) == TOOLS
    assert changed(shape(), shape(static="s2", memory="m2")) == INSTRUCTIONS


def test_dropping_the_oldest_items_is_a_slide_but_losing_a_middle_one_is_not():
    before = shape(items=("a", "b", "c", "d"))
    assert changed(before, shape(items=("c", "d", "e"))) == WINDOW
    assert changed(before, shape(items=("a", "c", "d"))) == HISTORY


def test_an_empty_history_is_never_called_a_slide():
    assert changed(shape(items=()), shape(items=())) is None
    assert changed(shape(items=("a",)), shape(items=())) == HISTORY


# ---- the verdict on one request --------------------------------------------------------------
# ---- 对一次请求的结论 ----
def verdict(
    watch: CacheWatch,
    *,
    shape_: Shape,
    input_tokens: int,
    cached: int,
    at: float,
    session: str = "s",
    profile: str = "full",
    model: str = "m",
    tier: str = "",
) -> CacheNote:
    pending = watch.before(
        session=session, profile=profile, shape=shape_, at=at, model=model, tier=tier
    )
    return watch.after(
        pending,
        input_tokens=input_tokens,
        cached_tokens=cached,
        written=0,
        written_12h=0,
        answered_at=at + 1,
    )


def test_the_first_request_of_a_conversation_is_cold():
    note = verdict(CacheWatch(), shape_=shape(), input_tokens=5000, cached=0, at=0)
    assert note.miss == COLD and note.lost == 0


def test_a_request_that_read_the_previous_one_is_a_hit():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=5000, cached=0, at=0)
    note = verdict(
        watch, shape_=shape(items=("a", "b", "c", "d")), input_tokens=5200, cached=5000, at=10
    )
    assert note.miss is None and note.lost == 0


def test_a_read_a_little_short_of_the_previous_request_is_still_a_hit():
    """The API reads in steps, and a few hundred tokens are not worth a line in a report.

    API 按步长读取，几百个 token 不值得在报告里占一行。
    """
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0)
    note = verdict(watch, shape_=shape(), input_tokens=20_300, cached=19_700, at=10)
    assert note.miss is None


def test_a_request_that_read_far_less_is_a_miss_that_says_how_much_was_paid_again():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0)
    note = verdict(watch, shape_=shape(memory="m2"), input_tokens=20_300, cached=11_000, at=10)
    assert note.miss == MEMORY and note.lost == 9_000


def test_a_miss_after_the_cache_expired_is_only_idle():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0)
    note = verdict(watch, shape_=shape(memory="m2"), input_tokens=20_300, cached=0, at=2000)
    assert note.miss == IDLE


def test_a_miss_with_nothing_changed_is_the_providers():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0)
    note = verdict(watch, shape_=shape(), input_tokens=20_300, cached=0, at=10)
    assert note.miss == PROVIDER and note.lost == 20_000


def test_a_different_model_is_named_before_anything_else():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0, model="a")
    note = verdict(watch, shape_=shape(tools="t2"), input_tokens=20_000, cached=0, at=10, model="b")
    assert note.miss == MODEL


def test_another_service_tier_is_named_because_each_tier_reads_only_its_own_cache():
    """Measured on the real API: a prefix written on Fast is not read by a standard request.

    在真实 API 上量过：在 Fast 上写下的前缀，标准档的请求读不到。
    """
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0, tier="priority")
    note = verdict(watch, shape_=shape(), input_tokens=20_300, cached=0, at=10, tier="")
    assert note.miss == TIER and note.lost == 20_000
    # the next request, on the same tier as that one, is back to reading the cache
    again = verdict(watch, shape_=shape(), input_tokens=20_600, cached=20_300, at=20, tier="")
    assert again.miss is None


def test_a_request_that_still_read_the_cache_is_not_blamed_on_its_tier():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0, tier="")
    note = verdict(
        watch, shape_=shape(), input_tokens=20_300, cached=20_000, at=10, tier="priority"
    )
    assert note.miss is None


def test_requests_too_small_to_be_cached_get_no_verdict():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=600, cached=0, at=0)
    note = verdict(watch, shape_=shape(), input_tokens=700, cached=0, at=10)
    assert note.miss is None


def test_a_summary_explains_the_next_request_reading_less():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0)
    watch.rewrote("s", SUMMARY)
    note = verdict(watch, shape_=shape(items=("S", "z")), input_tokens=8000, cached=3000, at=10)
    assert note.miss == SUMMARY
    # and only the next one: a summary is not the excuse for every later miss
    again = verdict(watch, shape_=shape(items=("S", "z", "y")), input_tokens=8100, cached=0, at=20)
    assert again.miss == PROVIDER


def test_a_cleared_conversation_starts_cold_again():
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0)
    watch.forget("s")
    note = verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=10)
    assert note.miss == COLD


def test_a_cold_conversation_whose_tools_changed_since_the_last_of_its_kind_says_so():
    """A wake-up has no earlier request of its own, but the last one of its kind shows whether the
    start of the prompt it shares with the others was changed.

    一次唤醒自己没有更早的请求，但同类的上一个请求，能显示它和别的运行共用的那个提示词开头有没有被改过。
    """
    watch = CacheWatch()
    verdict(watch, shape_=shape(), input_tokens=20_000, cached=0, at=0, session="one")
    note = verdict(
        watch, shape_=shape(tools="t2"), input_tokens=20_000, cached=0, at=10, session="two"
    )
    assert note.miss == TOOLS
    other_kind = verdict(
        watch,
        shape_=shape(tools="t3"),
        input_tokens=20_000,
        cached=0,
        at=20,
        session="three",
        profile="scheduled",
    )
    assert other_kind.miss == COLD


def test_the_note_carries_the_shape_and_the_split_of_what_was_written():
    watch = CacheWatch()
    pending = watch.before(session="s", profile="full", shape=shape(), at=0, model="m")
    note = watch.after(
        pending,
        input_tokens=5000,
        cached_tokens=0,
        written=4000,
        written_12h=3000,
        answered_at=1,
    )
    assert (note.layout, note.tools, note.static, note.memory) == ("layered", "t1", "s1", "m1")
    assert (note.items, note.written, note.written_12h) == (3, 4000, 3000)


def test_the_watch_forgets_the_oldest_conversations_beyond_its_capacity():
    watch = CacheWatch(capacity=2)
    for session in ("a", "b", "c"):
        verdict(watch, shape_=shape(), input_tokens=5000, cached=0, at=0, session=session)
    assert (
        verdict(watch, shape_=shape(), input_tokens=5000, cached=0, at=1, session="a").miss == COLD
    )
    assert (
        verdict(watch, shape_=shape(), input_tokens=5200, cached=5000, at=2, session="c").miss
        is None
    )


def test_shape_of_fingerprints_every_part():
    tools = [Tool("a")]
    one = shape_of(layout="layered", tools=tools, static="s", memory="m", items=["x", "y"])
    two = shape_of(layout="layered", tools=tools, static="s", memory="m", items=["x", "y"])
    assert one == two and len(one.items) == 2
    assert one != shape_of(layout="layered", tools=tools, static="s", memory="M", items=["x", "y"])


def test_judge_never_blames_a_request_for_what_nobody_can_know():
    """A request with no request before it, no earlier one of its kind, is simply cold."""
    watch = CacheWatch()
    pending = watch.before(session="s", profile="full", shape=shape(), at=0, model="m")
    assert judge(pending, input_tokens=9000, cached_tokens=0) == (COLD, 0)


# ---- the report ------------------------------------------------------------------------------
# ---- 报告 ----
def spend(runs, **fields) -> None:
    run_id = fields.pop("run_id", None) or start(runs)
    runs.add_usage(run_id, **fields)


def test_an_empty_ledger_makes_an_empty_report(db):
    report = build_report(db, since=0, until=10**10)
    assert report.total.requests == 0 and report.misses == [] and report.judged == 0


def test_the_report_adds_up_what_the_cache_saved(runs, db, clock):
    from personal_agent.harness.pricing import cost_usd

    cost_cold = cost_usd(
        "gpt-6.1-sol", input_tokens=10_000, output_tokens=100, cache_write_tokens=10_000
    )
    cost_warm = cost_usd(
        "gpt-6.1-sol", input_tokens=10_200, output_tokens=100, cached_tokens=10_000
    )
    spend(
        runs,
        input_tokens=10_000,
        output_tokens=100,
        cost_usd=cost_cold,
        source="agent",
        model="gpt-6.1-sol",
        cache=CacheNote(layout="layered", written=10_000, miss=COLD),
    )
    spend(
        runs,
        input_tokens=10_200,
        cached_tokens=10_000,
        output_tokens=100,
        cost_usd=cost_warm,
        source="agent",
        model="gpt-6.1-sol",
        cache=CacheNote(layout="layered"),
    )
    report = build_report(db, since=0, until=clock.now() + 1)

    assert report.total.requests == 2
    assert report.total.input_tokens == 20_200 and report.total.cached_tokens == 10_000
    assert report.total.read_share == pytest.approx(10_000 / 20_200)
    assert report.total.cost_usd == pytest.approx(cost_cold + cost_warm)
    # what the same two requests would have cost with no cache at all: every input token at the
    # plain price
    without = cost_usd("gpt-6.1-sol", input_tokens=10_000, output_tokens=100) + cost_usd(
        "gpt-6.1-sol", input_tokens=10_200, output_tokens=100
    )
    assert report.total.uncached_usd == pytest.approx(without)
    assert report.total.saved_usd == pytest.approx(without - cost_cold - cost_warm)
    assert report.by_layout["layered"].requests == 2
    assert report.judged == 2 and report.ok_requests == 1
    assert [m.reason for m in report.misses] == [COLD]


def test_the_report_counts_the_other_kinds_of_call_apart(runs, db, clock):
    spend(runs, input_tokens=500, cost_usd=0.001, source="guardian", model="gpt-6-luna")
    spend(runs, input_tokens=9000, cost_usd=0.01, source="compaction", model="gpt-6-luna")
    spend(runs, requests=0, cost_usd=0.01, source="search")
    report = build_report(db, since=0, until=clock.now() + 1)
    assert set(report.by_source) == {"guardian", "compaction", "search"}
    assert report.by_source["search"].requests == 0
    assert report.by_layout == {}


def test_a_miss_is_priced_at_what_paying_for_it_again_cost_extra(runs, db, clock):
    spend(
        runs,
        input_tokens=20_000,
        cost_usd=0.04,
        source="agent",
        model="gpt-6.1-sol",
        cache=CacheNote(layout="layered", miss=MEMORY, lost=10_000),
    )
    [miss] = build_report(db, since=0, until=clock.now() + 1).misses
    assert miss.reason == MEMORY and not miss.expected
    assert miss.lost_tokens == 10_000
    assert miss.extra_usd == pytest.approx(10_000 * (2.0 - 0.10) / 1e6)


def test_misses_are_listed_in_the_order_of_the_prompt(runs, db, clock):
    for reason in (PROVIDER, MEMORY, COLD, TOOLS):
        spend(
            runs,
            input_tokens=100,
            source="agent",
            model="gpt-6.1-sol",
            cache=CacheNote(layout="layered", miss=reason),
        )
    reasons = [m.reason for m in build_report(db, since=0, until=clock.now() + 1).misses]
    assert reasons == [COLD, TOOLS, MEMORY, PROVIDER]


def test_rows_from_before_the_ledger_claim_no_saving(runs, db, clock):
    spend(runs, input_tokens=9000, cached_tokens=8000, cost_usd=0.02)
    report = build_report(db, since=0, until=clock.now() + 1)
    assert report.by_source["earlier"].requests == 1
    assert report.total.saved_usd == 0
    assert report.unpriced_requests == 1


def test_only_the_asked_for_period_is_counted(runs, db, clock):
    spend(runs, input_tokens=100, cost_usd=0.01, source="agent", model="gpt-6.1-sol")
    clock.advance(10 * 86400)
    spend(runs, input_tokens=200, cost_usd=0.02, source="agent", model="gpt-6.1-sol")
    last_week = build_report(db, since=clock.now() - 7 * 86400, until=clock.now() + 1)
    assert last_week.total.input_tokens == 200


def test_the_report_can_be_turned_into_plain_data(runs, db, clock):
    spend(
        runs,
        input_tokens=2000,
        cached_tokens=1000,
        cost_usd=0.01,
        source="agent",
        model="gpt-6.1-sol",
        cache=CacheNote(layout="layered", miss=PROVIDER, lost=500),
    )
    data = build_report(db, since=0, until=clock.now() + 1).to_json()
    assert data["total"]["read_share"] == 0.5
    assert data["misses"][0]["reason"] == PROVIDER and data["misses"][0]["expected"] is False
    assert data["by_layout"]["layered"]["requests"] == 1
