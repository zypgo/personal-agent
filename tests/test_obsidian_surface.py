"""The part of Obsidian's command line the assistant is offered: what is refused, and why.

助手可以用到的 Obsidian 命令行的那一部分：什么会被拒绝，以及为什么。
"""

from __future__ import annotations

import pytest

from personal_agent.obsidian.surface import (
    DENIED,
    MAX_CONTENT_BYTES,
    SPECS,
    Call,
    Problem,
    normalise_content,
    offered,
    parse,
)


def call(command, params=None, flags=None, **kwargs) -> Call:
    found = parse(command, params, flags, **kwargs)
    assert isinstance(found, Call), found
    return found


def problem(command, params=None, flags=None, **kwargs) -> Problem:
    found = parse(command, params, flags, **kwargs)
    assert isinstance(found, Problem), found
    return found


# ---- what is offered ---------------------------------------------------------------------------
# ---- 提供什么 ----
def test_the_offer_is_a_short_list_split_into_looking_and_changing():
    looking, changing = offered()
    assert "read" in looking and "search" in looking and "task" in looking
    assert {"append", "create", "move", "delete", "property:set"} <= set(changing)
    assert not set(looking) & set(changing)
    assert looking == sorted(looking) and changing == sorted(changing)


def test_nothing_that_runs_code_or_changes_what_runs_is_on_the_list():
    looking, changing = offered()
    for name in DENIED:
        # `plugin` is the one name on both: it only reads (`plugin:install` is what is denied)
        assert name == "plugin" or name not in {*looking, *changing}
    assert not any(name.startswith(("dev", "eval", "publish", "theme")) for name in SPECS)
    # what is left of the families that change things is the look at their state
    assert SPECS["sync:status"].kind == "read"
    assert all(spec.kind == "read" for name, spec in SPECS.items() if name.startswith("plugin"))


@pytest.mark.parametrize(
    "command",
    [
        "eval",
        "dev:console",
        "devtools",
        "command",
        "plugin:install",
        "plugin:enable",
        "plugins:restrict",
        "theme:install",
        "snippet:enable",
        "publish:add",
        "sync:restore",
        "sync",
        "history:restore",
        "web",
        "vault:open",
        "vaults",
        "reload",
        "restart",
        "template:insert",
        "daily",
        "base:query",
    ],
)
def test_what_could_run_code_or_leave_the_vault_is_refused_for_good_with_the_reason(command):
    found = problem(command)
    assert found.firm and "is not offered" in found.text and command in found.text


def test_a_command_that_is_only_unknown_is_a_slip_and_the_answer_lists_what_there_is():
    found = problem("frobnicate")
    assert not found.firm
    assert "To look:" in found.text and "To change:" in found.text and "append" in found.text


@pytest.mark.parametrize(
    "command", [None, "", "  ", 5, "re ad", "../x", "read;ls", "x" * 40, ["read"]]
)
def test_a_command_must_be_a_plain_name(command):
    assert "is the name of an Obsidian command" in problem(command).text


def test_case_and_spaces_around_the_name_do_not_matter():
    assert call("  READ ", {"file": "a"}).command == "read"


# ---- parameters and switches -------------------------------------------------------------------
# ---- 参数和开关 ----
def test_parameters_are_checked_against_what_the_command_takes():
    found = call("search", {"query": "x", "limit": 5, "path": "Notes"}, ["total", "case"])
    assert found.params == {"query": "x", "limit": "5", "path": "Notes"}
    assert found.flags == ("total", "case")
    assert "does not take `bogus`" in problem("read", {"bogus": "1"}).text
    assert "It takes: file, path" in problem("read", {"query": "x"}).text
    assert "has no switch `total`" in problem("read", None, ["total"]).text


@pytest.mark.parametrize("value", [True, ["a"], {"a": 1}, None])
def test_a_parameter_is_text_or_a_number(value):
    assert "must be text" in problem("read", {"file": value}).text


def test_the_vault_is_chosen_by_the_owner_never_by_the_model():
    found = problem("read", {"vault": "Other", "file": "a"})
    assert found.firm and "fixed by the owner" in found.text


def test_params_and_flags_have_the_shapes_they_are_said_to_have():
    assert "object" in problem("read", ["file"]).text
    assert "list of switch names" in problem("search", {"query": "x"}, "total").text
    assert "list of switch names" in problem("search", {"query": "x"}, {"total": True}).text


def test_a_name_and_a_path_together_are_a_mistake_and_a_required_one_cannot_be_blank():
    assert "either `file`" in problem("read", {"file": "a", "path": "a.md"}).text
    assert "needs `query`" in problem("search", {"query": "  "}).text
    assert "needs `content`" in problem("append", {"file": "a"}).text
    assert "needs `path`" in problem("folder").text


def test_a_nul_byte_and_line_breaks_in_a_plain_value_are_refused():
    assert "cannot be sent" in problem("read", {"file": "a\x00b"}).text
    assert "line breaks" in problem("read", {"file": "a\nb"}).text
    assert "too long" in problem("read", {"file": "a" * 1001}).text


@pytest.mark.parametrize(
    "limit, ok",
    [(1, True), (200, True), ("15", True), (0, False), (201, False), ("many", False), (2.5, False)],
)
def test_limit_is_a_number_from_one_to_the_most_there_is_room_for(limit, ok):
    found = parse("search", {"query": "x", "limit": limit})
    assert isinstance(found, Call) is ok
    if not ok:
        assert "limit is a number" in found.text


def test_deleting_for_good_is_not_an_option():
    found = problem("delete", {"path": "a.md"}, ["permanent"])
    assert found.firm and "trash" in found.text
    assert call("delete", {"path": "a.md"}).writes


# ---- the text that is written ------------------------------------------------------------------
# ---- 写进去的文字 ----
def test_line_breaks_and_tabs_are_written_the_way_the_command_line_wants_them():
    assert normalise_content("a\nb\r\nc\rd\te") == "a\\nb\\nc\\nd\\te"
    found = call("append", {"path": "a.md", "content": "one\ntwo"})
    assert found.params["content"] == "one\\ntwo"


def test_text_that_already_holds_a_backslash_n_cannot_be_sent_because_it_would_become_a_break():
    assert normalise_content("C:\\new") is None
    assert normalise_content("a\\tb") is None
    assert "Reword it" in problem("append", {"path": "a.md", "content": "C:\\notes"}).text
    # a backslash on its own is harmless / 单独的反斜杠没有问题
    assert normalise_content("a\\b") == "a\\b"


def test_long_text_is_sent_in_pieces_and_the_size_is_counted_in_bytes():
    assert call("append", {"path": "a.md", "content": "x" * MAX_CONTENT_BYTES})
    assert (
        "several pieces"
        in problem("append", {"path": "a.md", "content": "x" * (MAX_CONTENT_BYTES + 1)}).text
    )
    # 1,400 Chinese characters are 4,200 bytes / 1400 个汉字是 4200 字节
    assert "several pieces" in problem("append", {"path": "a.md", "content": "字" * 1400}).text


# ---- changing, and being told not to ------------------------------------------------------------
# ---- 改动，以及被告知不要 ----
def test_changing_commands_are_writes_and_looking_ones_are_not():
    assert call("append", {"path": "a.md", "content": "x"}).writes
    assert call("property:set", {"name": "a", "value": "b", "path": "a.md"}).writes
    assert not call("read", {"path": "a.md"}).writes
    assert call("read", {"path": "a.md"}).targets_note
    assert not call("search", {"query": "x"}).targets_note  # a search looks at the whole vault


def test_a_task_is_looked_at_until_it_is_asked_to_change():
    assert not call("task", {"file": "a", "line": 3}).writes
    for flags, params in ((["toggle"], {}), (["done"], {}), (["todo"], {}), ([], {"status": "x"})):
        assert call("task", {"file": "a", "line": 3, **params}, flags).writes


def test_with_changes_switched_off_looking_still_works_and_changing_is_refused_for_good():
    assert isinstance(parse("read", {"path": "a.md"}, writes_allowed=False), Call)
    assert isinstance(parse("task", {"file": "a", "line": 1}, writes_allowed=False), Call)
    for command, params, flags in (
        ("append", {"path": "a.md", "content": "x"}, None),
        ("create", {"path": "a.md"}, None),
        ("task", {"file": "a", "line": 1}, ["toggle"]),
    ):
        found = parse(command, params, flags, writes_allowed=False)
        assert isinstance(found, Problem) and found.firm and "switched off" in found.text
