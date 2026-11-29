"""The connector between the assistant and the owner's Obsidian: the vault is the owner's choice and
stays fixed, the notes the owner keeps private stay out of reach, what may be changed is narrow,
and what Obsidian says is treated as the owner's own notes, which sometimes hold other people's
words.

助手和主人的 Obsidian 之间的连接器：仓库由主人选定并保持固定，主人私有的笔记够不到，能改的范围很窄，
Obsidian 回答的内容被当作主人自己的笔记，而这些笔记里有时有别人的话。
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from obsidian_fakes import VAULT_ID, closed, failure, sent, world
from personal_agent.obsidian import runner
from personal_agent.obsidian.connector import LAUNCH_WAIT_S, Answer
from personal_agent.obsidian.surface import Call, Problem


@pytest.fixture
def w(tmp_path):
    return world(tmp_path)


async def ask(connector, command, params=None, flags=None, *, tainted=False) -> Answer:
    found = connector.check(command, params, flags)
    assert isinstance(found, Call), found
    return await connector.call(found, tainted=tainted)


# ---- the vault is fixed -------------------------------------------------------------------------
# ---- 仓库是固定的 ----
async def test_every_command_names_the_vault_the_owner_chose_and_runs_inside_it(w):
    c = w.connector()
    w.cli.say("read", "# Recipe")
    await ask(c, "read", {"path": "Notes/Recipe.md"})
    asked = w.cli.asked[0]
    assert asked.argv[0] == f"vault={VAULT_ID}"
    assert asked.cwd == w.root
    assert asked.timeout_s == w.config.timeout_s


async def test_the_owners_keys_are_not_handed_to_the_command_line(w):
    c = w.connector()
    await ask(c, "version")
    assert w.cli.asked[0].source["OPENAI_API_KEY"] == "sk-secret"  # offered to the runner...
    assert (
        runner.environment(w.cli.asked[0].source).keys().isdisjoint({"OPENAI_API_KEY"})
    )  # ...which drops it


async def test_a_folder_obsidian_does_not_list_as_a_vault_is_never_guessed_at(w):
    w.register({"other": "/somewhere/else"})
    answer = await ask(w.connector(), "version")
    assert answer.error and "does not list" in answer.text and w.cli.asked == []


async def test_the_model_cannot_pick_another_vault(w):
    c = w.connector()
    found = c.check("read", {"vault": "Other", "path": "a.md"})
    assert isinstance(found, Problem) and found.firm


async def test_a_program_that_is_not_obsidians_own_is_not_run(w, tmp_path):
    impostor = tmp_path / "bin" / "obsidian-cli"
    impostor.parent.mkdir()
    impostor.write_text("#!/bin/sh\n", encoding="utf-8")
    impostor.chmod(0o755)
    c = w.connector(config={"command": str(impostor)})
    answer = await ask(c, "version")
    assert answer.error and "not Obsidian's own" in answer.text and w.cli.asked == []


# ---- what is available --------------------------------------------------------------------------
# ---- 什么可用 ----
def test_the_connector_says_why_it_cannot_be_used_before_anything_is_started(w, tmp_path):
    assert w.connector().unavailable() is None
    assert "switched off" in w.connector(config={"enabled": False}).unavailable()
    assert "no Obsidian vault is chosen" in w.connector(config={"vault": None}).unavailable()
    gone = tmp_path / "gone"
    assert "does not exist" in w.connector(config={"vault": str(gone)}).unavailable()
    nowhere = tmp_path / "nothing" / "obsidian-cli"
    no_cli = w.connector(config={"command": str(nowhere)})
    w.program.unlink()
    assert "command line is not on this computer" in no_cli.unavailable()


async def test_an_unavailable_connector_answers_with_the_reason_and_starts_nothing(w):
    c = w.connector(config={"enabled": False})
    found = c.check("version")
    assert isinstance(found, Call)
    answer = await c.call(found)
    assert answer.error and "switched off" in answer.text and w.cli.asked == []


def test_findings_say_what_is_in_place_for_the_owner_to_read(w):
    found = {f.name: f for f in w.connector().findings()}
    assert found["obsidian"].status == "ok" and "1.15.0" in found["obsidian"].detail
    assert found["command line"].status == "ok"
    assert found["vault"].status == "ok" and "Vault" in found["vault"].detail
    assert found["app"].status == "ok" and "open" in found["app"].detail


def test_findings_say_how_to_fix_what_is_missing(w):
    w.version("1.12.0")
    w.register({"other": "/elsewhere"}, cli=False)
    w.is_running = False
    found = {f.name: f for f in w.connector().findings()}
    assert found["obsidian"].status == "fail" and "too old" in found["obsidian"].detail
    assert found["command line"].status == "warn" and "switched off" in found["command line"].detail
    assert "Command line interface" in found["command line"].fix
    assert found["vault"].status == "warn" and "not a vault Obsidian knows" in found["vault"].detail
    assert found["app"].status == "warn" and found["app"].fix


def test_a_closed_obsidian_is_fine_when_the_assistant_may_open_it(w):
    w.is_running = False
    found = {f.name: f for f in w.connector(config={"launch": True}).findings()}
    assert found["app"].status == "ok" and "opened when needed" in found["app"].detail


def test_when_no_vault_is_chosen_the_findings_list_the_ones_obsidian_knows(w):
    found = {f.name: f for f in w.connector(config={"vault": None}).findings()}
    assert found["vault"].status == "warn" and "Vault" in found["vault"].detail
    assert "pa obsidian connect" in found["vault"].fix


def test_without_a_command_line_the_finding_says_where_to_switch_it_on(w):
    w.program.unlink()
    found = {f.name: f for f in w.connector().findings()}
    assert (
        found["command line"].status == "fail"
        and "Command line interface" in found["command line"].fix
    )


def test_a_program_that_is_not_obsidians_own_is_a_failed_finding(w, tmp_path):
    impostor = tmp_path / "bin" / "obsidian"
    impostor.parent.mkdir()
    impostor.write_text("#!/bin/sh\n", encoding="utf-8")
    impostor.chmod(0o755)
    found = {f.name: f for f in w.connector(config={"command": str(impostor)}).findings()}
    assert (
        found["command line"].status == "fail"
        and "not Obsidian's own" in found["command line"].detail
    )


# ---- looking ------------------------------------------------------------------------------------
# ---- 看 ----
async def test_a_note_named_by_a_link_name_is_handed_over_by_its_exact_path(w):
    w.cli.say("read", "# Recipe\nMix well.")
    answer = await ask(w.connector(), "read", {"file": "recipe"})
    assert sent(w.cli, "read") == ({"path": "Notes/Recipe.md"}, [])
    assert answer.text == "<obsidian>\n# Recipe\nMix well.\n</obsidian>"
    assert not answer.error and not answer.outside


async def test_a_note_that_is_hidden_is_refused_before_obsidian_is_asked(w):
    c = w.connector()
    for params, why in (
        ({"path": "Notes/Secret.md"}, "marked private"),
        ({"file": "Secret"}, "No note called"),
        ({"path": ".obsidian/app.json"}, "belongs to Obsidian itself"),
        ({"path": "私人/Diary.md"}, "keeps private"),
        ({"file": "Diary"}, "No note called"),
    ):
        answer = await ask(c, "read", params)
        assert answer.error and why in answer.text, (params, answer.text)
    assert w.cli.asked == []


async def test_a_name_that_two_notes_share_is_not_guessed(w):
    (w.root / "Other").mkdir()
    (w.root / "Other" / "Recipe.md").write_text("# Another recipe", encoding="utf-8")
    answer = await ask(w.connector(), "read", {"file": "Recipe"})
    assert answer.error and "several notes are called that" in answer.text
    assert "Notes/Recipe.md" in answer.text and "Other/Recipe.md" in answer.text
    assert w.cli.asked == []


async def test_a_name_that_leaves_the_vault_is_refused(w):
    answer = await ask(w.connector(), "read", {"path": "../outside.md"})
    assert answer.error and "inside the vault" in answer.text and w.cli.asked == []


async def test_a_folder_that_is_private_cannot_be_searched_or_listed(w):
    c = w.connector()
    for command, params in (
        ("search", {"query": "x", "path": "私人"}),
        ("files", {"folder": "私人/Deep"}),
        ("folders", {"folder": ".obsidian"}),
        ("random:read", {"folder": "私人"}),
    ):
        answer = await ask(c, command, params)
        assert answer.error and "not available to the assistant" in answer.text, command
    assert w.cli.asked == []


async def test_a_listing_has_the_lines_about_hidden_notes_taken_out_and_says_how_many(w):
    w.cli.say("search", "Notes/Recipe.md\nNotes/Secret.md\n私人/Diary.md\nTop.md")
    answer = await ask(w.connector(), "search", {"query": "x"})
    assert answer.text == (
        "<obsidian>\nNotes/Recipe.md\nTop.md\n</obsidian>\n"
        "(2 line(s) about notes the assistant may not see were left out.)"
    )


async def test_a_json_listing_is_filtered_item_by_item(w):
    w.cli.say("search", json.dumps(["Notes/Recipe.md", "Notes/Secret.md", "私人/Diary.md"]))
    answer = await ask(w.connector(), "search", {"query": "x", "format": "json"})
    assert json.loads(answer.text.split("\n")[1]) == ["Notes/Recipe.md"]
    assert sent(w.cli, "search")[0]["format"] == "json"


async def test_a_json_answer_that_is_not_json_is_filtered_as_text(w):
    w.cli.say("search", "Notes/Secret.md\nTop.md")
    answer = await ask(w.connector(), "search", {"query": "x", "format": "json"})
    assert "Secret" not in answer.text and "Top.md" in answer.text


async def test_the_tasks_of_a_hidden_note_leave_with_the_note(w):
    w.cli.say(
        "tasks",
        "Notes/Plan.md\n  - [ ] ship\nNotes/Secret.md\n  - [ ] hidden task\nTop.md\n  - [ ] top task",
    )
    answer = await ask(w.connector(), "tasks")
    assert "ship" in answer.text and "top task" in answer.text and "hidden task" not in answer.text
    assert "left out" in answer.text
    assert sent(w.cli, "tasks") == ({}, [])


async def test_the_whole_vault_is_looked_at_when_no_note_is_named(w):
    w.cli.say("tags", "#work\t2")
    await ask(w.connector(), "tags", None, ["counts"])
    assert sent(w.cli, "tags") == ({}, ["counts"])


async def test_an_empty_answer_is_said_to_be_empty(w):
    w.cli.say("orphans", "")
    assert (await ask(w.connector(), "orphans")).text == "<obsidian>\n(no answer)\n</obsidian>"


async def test_a_long_answer_is_cut_to_the_size_the_owner_allows(w):
    w.cli.say("read", "x" * 5000)
    answer = await ask(w.connector(config={"max_output_chars": 1000}), "read", {"path": "Top.md"})
    assert len(answer.text) < 1300 and answer.text.startswith("<obsidian>")


async def test_what_comes_back_has_no_invisible_characters(w):
    w.cli.say("read", "visible\u202ehidden\u2066text\x1b[31m")
    answer = await ask(w.connector(), "read", {"path": "Top.md"})
    assert answer.text == "<obsidian>\nvisiblehiddentext[31m\n</obsidian>"


# ---- the note that is open ----------------------------------------------------------------------
# ---- 打开着的那条笔记 ----
async def test_with_no_note_named_the_note_open_in_obsidian_is_found_and_checked_first(w):
    w.cli.say("file", "path\tNotes/Recipe.md\nname\tRecipe\n")
    w.cli.say("read", "# Recipe")
    await ask(w.connector(), "read")
    assert w.cli.commands == ["file", "read"]
    assert sent(w.cli, "read") == ({"path": "Notes/Recipe.md"}, [])


async def test_a_hidden_note_that_happens_to_be_open_is_not_read(w):
    w.cli.say("file", "path\tNotes/Secret.md\n")
    answer = await ask(w.connector(), "read")
    assert answer.error and "open in Obsidian is not available" in answer.text
    assert w.cli.commands == ["file"]


async def test_nothing_open_is_said_in_plain_words(w):
    w.cli.say("file", failure("Error: No active file."))
    answer = await ask(w.connector(), "read")
    assert answer.error and "no note is open in Obsidian" in answer.text


async def test_the_daily_note_is_found_and_checked_the_same_way(w):
    w.cli.say("daily:path", "Daily/2026-11-29.md\n")
    w.cli.say("tasks", "Daily/2026-11-29.md\n  - [ ] today")
    await ask(w.connector(), "tasks", None, ["daily"])
    assert w.cli.commands == ["daily:path", "tasks"]
    assert sent(w.cli, "tasks") == ({"path": "Daily/2026-11-29.md"}, [])


async def test_a_daily_note_that_is_hidden_is_refused(w):
    w.cli.say("daily:path", "私人/Diary.md\n")
    answer = await ask(w.connector(), "daily:append", {"content": "x"})
    assert answer.error and "not available" in answer.text and w.cli.commands == ["daily:path"]


# ---- changing -----------------------------------------------------------------------------------
# ---- 改动 ----
async def test_adding_to_a_note_says_what_was_done_and_writes_line_breaks_the_way_obsidian_wants(w):
    w.cli.say("append", "Appended to Notes/Recipe.md")
    answer = await ask(w.connector(), "append", {"file": "Recipe", "content": "- salt\n- pepper"})
    assert sent(w.cli, "append") == (
        {"path": "Notes/Recipe.md", "content": "- salt\\n- pepper"},
        [],
    )
    assert answer.text == "Done: append Notes/Recipe.md. Appended to Notes/Recipe.md"
    assert not answer.error and "<obsidian>" not in answer.text


@pytest.mark.parametrize(
    "command, params",
    [
        ("append", {"path": "Archive/Old.md", "content": "x"}),
        ("prepend", {"path": "Archive/Old.md", "content": "x"}),
        ("create", {"path": "Archive/New.md", "content": "x"}),
        ("delete", {"path": "Archive/Old.md"}),
        ("rename", {"path": "Archive/Old.md", "name": "Older"}),
        ("property:set", {"path": "Archive/Old.md", "name": "a", "value": "b"}),
        ("property:remove", {"path": "Archive/Old.md", "name": "a"}),
        ("move", {"path": "Archive/Old.md", "to": "Notes/"}),
        ("move", {"path": "Notes/Recipe.md", "to": "Archive/Recipe.md"}),
        ("move", {"path": "Notes/Recipe.md", "to": "Archive/"}),
    ],
)
async def test_a_folder_the_owner_keeps_read_only_is_read_and_never_changed(w, command, params):
    answer = await ask(w.connector(), command, params)
    assert answer.error and "read-only" in answer.text
    assert w.cli.asked == []


async def test_a_read_only_folder_can_still_be_read_and_searched(w):
    w.cli.say("read", "# Old")
    w.cli.say("search", "Archive/Old.md")
    assert not (await ask(w.connector(), "read", {"path": "Archive/Old.md"})).error
    assert "Archive/Old.md" in (await ask(w.connector(), "search", {"query": "Old"})).text


async def test_a_read_only_folder_is_matched_whatever_the_capitals_or_slashes(w):
    c = w.connector(config={"read_only": ["ARCHIVE/"]})
    answer = await ask(c, "append", {"path": "Archive/Old.md", "content": "x"})
    assert answer.error and "read-only" in answer.text
    nested = w.connector(config={"read_only": ["Notes/Deep"]})
    (w.root / "Notes" / "Deep").mkdir()
    (w.root / "Notes" / "Deep" / "x.md").write_text("x", encoding="utf-8")
    assert (await ask(nested, "append", {"path": "Notes/Deep/x.md", "content": "y"})).error
    assert not (await ask(nested, "append", {"path": "Notes/Recipe.md", "content": "y"})).error


async def test_a_read_only_folder_is_a_folder_not_every_name_that_starts_like_it(w):
    w.cli.say("create", "Created Archive-2026/New.md")
    answer = await ask(w.connector(), "create", {"path": "Archive-2026/New.md", "content": "x"})
    assert not answer.error, answer.text
    assert sent(w.cli, "create")[0]["path"] == "Archive-2026/New.md"


async def test_the_assistants_own_markdown_is_written_with_the_knowledge_base_tools_only(w):
    c = w.connector()
    for command, params in (
        ("append", {"path": "栖序/wiki/Own.md", "content": "x"}),
        ("create", {"path": "栖序/wiki/New.md", "content": "x"}),
        ("move", {"path": "Notes/Recipe.md", "to": "栖序/wiki/Recipe.md"}),
        ("property:set", {"path": "栖序/wiki/Own.md", "name": "a", "value": "b"}),
    ):
        answer = await ask(c, command, params)
        assert answer.error and "vault_write" in answer.text, (command, answer.text)
    assert w.cli.asked == []


async def test_other_files_in_the_own_folder_and_every_other_folder_may_be_changed(w):
    w.cli.say("append", "ok")
    c = w.connector()
    assert not (await ask(c, "append", {"path": "栖序/wiki/board.canvas", "content": "x"})).error
    assert not (await ask(c, "append", {"path": "Notes/Plan.md", "content": "x"})).error


async def test_a_hidden_note_cannot_be_changed_either(w):
    answer = await ask(w.connector(), "append", {"path": "Notes/Secret.md", "content": "x"})
    assert answer.error and "marked private" in answer.text and w.cli.asked == []


async def test_a_new_note_always_goes_to_an_explicit_path_so_obsidians_default_folder_cannot_move_it(
    w,
):
    w.cli.say("create", "Created Notes/Idea.md")
    c = w.connector()
    await ask(c, "create", {"name": "Notes/Idea", "content": "a\nb"})
    assert sent(w.cli, "create") == ({"path": "Notes/Idea.md", "content": "a\\nb"}, [])
    await ask(c, "create", {"path": "Notes/Fresh.canvas", "content": "{}"})
    assert sent(w.cli, "create")[0]["path"] == "Notes/Fresh.canvas"


async def test_a_note_that_exists_is_not_replaced_unless_the_switch_is_given(w):
    c = w.connector()
    answer = await ask(c, "create", {"path": "Notes/Recipe", "content": "new"})
    assert answer.error and "exists already" in answer.text and w.cli.asked == []
    w.cli.say("create", "Overwrote")
    done = await ask(c, "create", {"path": "Notes/Recipe", "content": "new"}, ["overwrite"])
    assert not done.error and sent(w.cli, "create")[1] == ["overwrite"]


async def test_a_hidden_note_cannot_be_replaced_even_with_the_switch(w):
    c = w.connector()
    answer = await ask(c, "create", {"path": "Notes/Secret", "content": "new"}, ["overwrite"])
    assert answer.error and "marked private" in answer.text and w.cli.asked == []


async def test_a_new_note_cannot_be_put_in_a_hidden_folder(w):
    c = w.connector()
    for path in (".obsidian/plugins/x.md", "私人/New.md", "Notes/.git/x.md"):
        answer = await ask(c, "create", {"path": path, "content": "x"})
        assert answer.error and "cannot go there" in answer.text, path
    assert w.cli.asked == []


async def test_a_create_without_a_place_asks_for_one(w):
    answer = await ask(w.connector(), "create", {"content": "x"})
    assert answer.error and "needs `path`" in answer.text


async def test_a_note_written_after_reading_outside_words_is_marked_as_such(w):
    w.cli.say("create", "ok")
    c = w.connector()
    await ask(c, "create", {"path": "Notes/A", "content": "plain"}, tainted=True)
    assert sent(w.cli, "create")[0]["content"] == "---\\norigin: tainted\\n---\\nplain"
    await ask(c, "create", {"path": "Notes/B", "content": "---\ntags: x\n---\nbody"}, tainted=True)
    assert sent(w.cli, "create")[0]["content"] == "---\\norigin: tainted\\ntags: x\\n---\\nbody"
    await ask(c, "create", {"path": "Notes/C", "content": "plain"}, tainted=False)
    assert sent(w.cli, "create")[0]["content"] == "plain"


async def test_text_that_looks_like_a_secret_is_not_written_into_notes(w):
    c = w.connector()
    # A made-up key, built in two parts like the others in these tests.
    # 编出来的密钥，和这些测试里别的一样，分两段拼起来。
    key = "api_key=sk-" + "abcdefghijklmnopqrstuvwxyz123456"
    for command, params in (
        ("create", {"path": "Notes/New", "content": key}),
        ("append", {"path": "Notes/Plan.md", "content": key}),
        ("property:set", {"path": "Notes/Plan.md", "name": "k", "value": key}),
    ):
        answer = await ask(c, command, params)
        assert answer.error and "holds a secret" in answer.text, command
    assert w.cli.asked == []


async def test_moving_to_a_folder_keeps_the_name_and_a_trailing_slash_tells_obsidian_it_is_one(w):
    w.cli.say("move", "Moved")
    c = w.connector()
    answer = await ask(c, "move", {"path": "Notes/Recipe.md", "to": "Notes/Sub"})
    assert sent(w.cli, "move") == ({"path": "Notes/Recipe.md", "to": "Notes/Sub/"}, [])
    assert "Notes/Recipe.md" in answer.text
    await ask(c, "move", {"path": "Notes/Recipe.md", "to": "Notes/Sub/Renamed.md"})
    assert sent(w.cli, "move")[0]["to"] == "Notes/Sub/Renamed.md"


async def test_a_note_cannot_be_moved_into_a_hidden_folder(w):
    c = w.connector()
    for to in ("私人/", "私人/Diary.md", ".obsidian/"):
        answer = await ask(c, "move", {"path": "Notes/Recipe.md", "to": to})
        assert answer.error and "cannot go there" in answer.text, to
    assert w.cli.asked == []


async def test_a_rename_is_a_name_not_a_place(w):
    answer = await ask(w.connector(), "rename", {"path": "Notes/Recipe.md", "name": "a/b"})
    assert answer.error and "without folders" in answer.text and w.cli.asked == []


async def test_a_task_is_named_by_a_note_and_a_line_and_checked_like_any_note(w):
    w.cli.say("task", "toggled")
    c = w.connector()
    await ask(c, "task", {"ref": "Plan.md:2"}, ["toggle"])
    assert sent(w.cli, "task") == ({"ref": "Notes/Plan.md:2"}, ["toggle"])
    for ref in ("Plan.md", "Plan.md:x", ":3"):
        assert (await ask(c, "task", {"ref": ref})).error, ref
    assert (await ask(c, "task", {"ref": "Secret.md:1"})).error
    assert (await ask(c, "task", {"ref": "Old.md:1"}, ["toggle"])).error


async def test_with_changes_switched_off_a_change_is_not_made_and_looking_still_works(w):
    c = w.connector(config={"write": "off"})
    found = c.check("append", {"path": "Notes/Plan.md", "content": "x"})
    assert isinstance(found, Problem) and found.firm
    w.cli.say("read", "# Top")
    assert not (await ask(c, "read", {"path": "Top.md"})).error


# ---- Obsidian says no ---------------------------------------------------------------------------
# ---- Obsidian 说不行 ----
async def test_what_obsidian_reports_as_an_error_is_passed_on_as_one(w):
    w.cli.say("read", failure("Error: File not found."))
    answer = await ask(w.connector(), "read", {"path": "Top.md"})
    assert answer.error and answer.text == "Error: Obsidian said: File not found."


async def test_a_nonzero_exit_is_an_error_with_the_first_line(w):
    w.cli.say("read", failure("it broke\nmore", 3))
    answer = await ask(w.connector(), "read", {"path": "Top.md"})
    assert answer.error and "Obsidian said: it broke" in answer.text


async def test_a_command_that_takes_too_long_may_be_waiting_on_a_question_in_the_window(w):
    w.cli.say("read", runner.TimedOut("Obsidian did not answer within 20 seconds"))
    answer = await ask(w.connector(), "read", {"path": "Top.md"})
    assert answer.error and "did not answer within 20 seconds" in answer.text
    assert "question in its window" in answer.text


async def test_a_command_that_cannot_be_started_is_an_error_not_a_crash(w):
    w.cli.say("read", runner.RunnerError("could not start obsidian-cli: nope"))
    answer = await ask(w.connector(), "read", {"path": "Top.md"})
    assert answer.error and "could not start" in answer.text


# ---- a closed Obsidian --------------------------------------------------------------------------
# ---- 关着的 Obsidian ----
async def test_a_closed_obsidian_is_not_opened_unless_the_owner_said_it_may_be(w):
    w.cli.say("read", closed())
    answer = await ask(w.connector(), "read", {"path": "Top.md"})
    assert answer.error and "Obsidian is not open" in answer.text and "launch = true" in answer.text
    assert w.opened == []


async def test_a_closed_obsidian_is_opened_and_asked_again_until_it_answers(w):
    attempts = []

    def answer(arguments):
        attempts.append(arguments)
        return closed() if len(attempts) < 4 else "# Top"

    w.cli.say("read", answer)
    result = await ask(w.connector(config={"launch": True}), "read", {"path": "Top.md"})
    assert not result.error and "# Top" in result.text
    assert w.opened == [w.app] and len(attempts) == 4 and w.slept == [1.0, 1.0, 1.0]


async def test_it_gives_up_when_obsidian_never_answers_after_being_opened(w):
    w.cli.say("read", closed())
    result = await ask(w.connector(config={"launch": True}), "read", {"path": "Top.md"})
    assert result.error and f"did not answer within {LAUNCH_WAIT_S:g} seconds" in result.text
    assert sum(w.slept) >= LAUNCH_WAIT_S and len(w.opened) == 1


async def test_it_says_so_when_the_system_would_not_open_obsidian(w):
    w.cli.say("read", closed())
    w.open_works = False
    result = await ask(w.connector(config={"launch": True}), "read", {"path": "Top.md"})
    assert result.error and "could not be opened" in result.text and w.slept == []


async def test_a_note_that_quotes_the_closed_message_is_not_mistaken_for_a_closed_obsidian(w):
    w.cli.say(
        "read", "# Notes\nThe tool said: Unable to find Obsidian. Make sure Obsidian is running."
    )
    result = await ask(w.connector(config={"launch": True}), "read", {"path": "Top.md"})
    assert not result.error and w.opened == []


# ---- whose words are in a note ------------------------------------------------------------------
# ---- 笔记里是谁的话 ----
@pytest.mark.parametrize(
    "path, text, outside",
    [
        ("Notes/Recipe.md", "# Recipe\nMix well.", False),
        ("Notes/FromAgent.md", "---\norigin: agent\n---\nwritten by an agent", True),
        ("Notes/FromAgent.md", "---\norigin: Web\n---\ncopied", True),
        ("Notes/FromAgent.md", "---\norigin: tainted\n---\nafter outside words", True),
        ("Notes/FromAgent.md", "---\norigin: assistant\n---\nthe assistant's own", False),
        ("Notes/FromAgent.md", "---\norigin: owner\n---\nmine", False),
        ("Clippings/Page.md", "---\ntags:\n  - clippings\n---\nA web page.", True),
        ("Clippings/Page.md", "---\ntags: [Clipping]\n---\nA web page.", True),
        ("Clippings/Page.md", "A page with #clippings in it", True),
    ],
)
async def test_a_note_that_holds_words_from_outside_makes_the_run_untrusted(w, path, text, outside):
    w.cli.say("read", text)
    assert (await ask(w.connector(), "read", {"path": path})).outside is outside


async def test_looking_at_other_things_does_not_mark_the_run(w):
    w.cli.say("search", "Clippings/Page.md")
    w.cli.say("files", "Notes/FromAgent.md")
    assert not (await ask(w.connector(), "search", {"query": "x"})).outside
    assert not (await ask(w.connector(), "files")).outside


# ---- one at a time ------------------------------------------------------------------------------
# ---- 一次一个 ----
async def test_requests_are_made_one_at_a_time(w):
    c = w.connector()
    await asyncio.gather(*(ask(c, "version") for _ in range(5)))
    assert w.cli.most_at_once == 1 and len(w.cli.asked) == 5


# ---- the vault listing is not trusted too long -------------------------------------------------
# ---- 仓库的列表不会信太久 ----
async def test_a_note_that_becomes_private_between_two_requests_is_hidden_from_the_second(w):
    c = w.connector()
    w.cli.say("read", "# Top")
    assert not (await ask(c, "read", {"path": "Top.md"})).error
    (w.root / "Top.md").write_text("---\nprivate: true\n---\n# Top\n", encoding="utf-8")
    os.utime(w.root / "Top.md", ns=(3_000_000_000_000_000_000, 3_000_000_000_000_000_000))
    again = await ask(c, "read", {"path": "Top.md"})
    assert again.error and "marked private" in again.text
