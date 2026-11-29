"""What the Obsidian connector may touch in the vault: the line the knowledge base draws.

Obsidian 连接器能碰仓库里的什么：知识库画的那条线。
"""

from __future__ import annotations

import os
import unicodedata

import pytest

from personal_agent.obsidian.boundary import Boundary, clean

FILES = {
    "Top.md": "# Top\n",
    "Plan.md": "# The other Plan\n",
    "Notes/Recipe.md": "# Recipe\n",
    "Notes/Plan.md": "# Plan\n- [ ] ship\n",
    "Notes/Secret.md": "---\nprivate: true\n---\nnobody reads this\n",
    "Notes/board.canvas": "{}",
    "私人/Diary.md": "diary",
    "私人/Deep/More.md": "more",
    "栖序/wiki/Own.md": "own note",
    "栖序/wiki/board.canvas": "{}",
    ".obsidian/app.json": "{}",
    ".trash/old.md": "old",
    "Notes/.git/config": "x",
    "Notes/.hidden.md": "x",
}


@pytest.fixture
def root(tmp_path):
    base = tmp_path / "Vault"
    for rel, text in FILES.items():
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return base


@pytest.fixture
def boundary(root):
    return Boundary(root, exclude=["私人"], own=root / "栖序")


# ---- paths --------------------------------------------------------------------------------------
# ---- 路径 ----
@pytest.mark.parametrize(
    "value, expected",
    [
        ("Notes/Recipe.md", "Notes/Recipe.md"),
        ("  ./Notes\\Recipe.md ", "Notes/Recipe.md"),
        ("Notes//Recipe.md", "Notes/Recipe.md"),
        ("../outside.md", None),
        ("Notes/../../outside.md", None),
        ("/etc/passwd", None),
        ("C:/Windows/x.md", None),
        ("", None),
        ("a\x00b.md", None),
        ("Café.md", "Café.md"),
    ],
)
def test_a_path_is_inside_the_vault_with_slashes_only_or_it_is_nothing(value, expected):
    assert clean(value) == expected


def test_a_name_is_compared_the_same_whichever_way_the_system_spelled_its_accents():
    decomposed = unicodedata.normalize("NFD", "Café.md")
    assert clean(decomposed) == unicodedata.normalize("NFC", "Café.md")


# ---- what is hidden -----------------------------------------------------------------------------
# ---- 隐藏什么 ----
@pytest.mark.parametrize(
    "rel, why",
    [
        (".obsidian/app.json", "belongs to Obsidian itself"),
        (".trash/old.md", "belongs to Obsidian itself"),
        ("Notes/.git/config", "belongs to Obsidian itself"),
        ("私人/Diary.md", "keeps private"),
        ("私人/Deep/More.md", "keeps private"),
        ("私人", "keeps private"),
        ("Notes/Recipe.md", None),
        ("Top.md", None),
        ("栖序/wiki/Own.md", None),
    ],
)
def test_hidden_folders_and_the_owners_private_folders_are_out_of_reach(boundary, rel, why):
    found = boundary.folder_hidden(rel)
    assert (found is None) if why is None else (found is not None and why in found)


def test_a_note_named_like_a_private_folder_is_a_note_not_the_folder(root):
    (root / "私人.md").write_text("a note about the folder", encoding="utf-8")
    boundary = Boundary(root, exclude=["私人"])
    assert boundary.folder_hidden("私人.md") is None
    assert boundary.folder_hidden("私人/Diary.md") is not None


def test_capital_letters_and_a_trailing_slash_do_not_matter_in_the_list_of_private_folders(root):
    boundary = Boundary(root, exclude=["NOTES/"])
    assert boundary.folder_hidden("Notes/Recipe.md") is not None
    assert boundary.folder_hidden("notes/recipe.md") is not None
    assert boundary.folder_hidden("Top.md") is None


def test_a_note_is_private_when_its_own_properties_say_so(boundary, root):
    assert boundary.is_private("Notes/Secret.md")
    assert boundary.hidden("Notes/Secret.md") == "the note is marked private"
    assert not boundary.is_private("Notes/Recipe.md")
    assert boundary.hidden("Notes/Recipe.md") is None
    assert not boundary.is_private("Notes/board.canvas")
    assert not boundary.is_private("Notes/Missing.md")


def test_a_note_marked_private_after_it_was_first_looked_at_is_hidden_from_then_on(boundary, root):
    note = root / "Notes" / "Recipe.md"
    assert boundary.hidden("Notes/Recipe.md") is None
    note.write_text("---\nprivate: true\n---\nnow private\n", encoding="utf-8")
    os.utime(note, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
    assert boundary.hidden("Notes/Recipe.md") == "the note is marked private"
    note.write_text("# Recipe again\n", encoding="utf-8")
    os.utime(note, ns=(2_000_000_000_000_000_000, 2_000_000_000_000_000_000))
    assert boundary.hidden("Notes/Recipe.md") is None


# ---- the assistant's own folder ----------------------------------------------------------------
# ---- 助手自己的文件夹 ----
def test_the_assistants_own_folder_is_found_inside_the_vault(root, tmp_path):
    assert Boundary(root, own=root / "栖序").own == "栖序"
    assert Boundary(root, own=root / "a" / "b").own == "a/b"
    assert Boundary(root, own=tmp_path / "elsewhere").own == ""
    assert Boundary(root, own=None).own == ""
    assert Boundary(root, own=root).own == ""


def test_markdown_in_the_own_folder_is_written_with_the_knowledge_base_tools_only(boundary):
    assert boundary.inside_own_folder("栖序/wiki/Own.md")
    assert boundary.inside_own_folder("栖序")
    assert not boundary.inside_own_folder("栖序2/a.md")
    assert not boundary.inside_own_folder("Notes/Recipe.md")
    assert boundary.protects_from_command_line("栖序/wiki/Own.md")
    assert boundary.protects_from_command_line("栖序/WIKI/OWN.MD")
    assert not boundary.protects_from_command_line("栖序/wiki/board.canvas")
    assert not boundary.protects_from_command_line("Notes/Recipe.md")


# ---- what there is ------------------------------------------------------------------------------
# ---- 有什么 ----
def test_the_listing_leaves_out_hidden_and_private_folders_and_dot_files(boundary):
    found = boundary.files()
    assert found == sorted(found)
    assert "Notes/Recipe.md" in found and "栖序/wiki/Own.md" in found and "Top.md" in found
    assert "Notes/Secret.md" in found  # marked private: looked at per note, not per folder
    assert not [f for f in found if f.startswith(("私人", ".obsidian", ".trash"))]
    assert "Notes/.hidden.md" not in found and "Notes/.git/config" not in found


def test_the_listing_does_not_follow_links_out_of_the_vault(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "stolen.md").write_text("outside", encoding="utf-8")
    try:
        (root / "Link").symlink_to(outside, target_is_directory=True)
        (root / "Notes" / "peek.md").symlink_to(outside / "stolen.md")
    except (OSError, NotImplementedError):
        pytest.skip("this system does not allow links")
    found = Boundary(root).files()
    assert not [f for f in found if f.startswith("Link/")]
    assert "Notes/peek.md" not in found


def test_the_listing_is_reused_for_a_few_seconds_and_then_taken_again(root):
    now = [100.0]
    boundary = Boundary(root, now=lambda: now[0])
    first = boundary.files()
    (root / "Late.md").write_text("late", encoding="utf-8")
    now[0] = 101.0
    assert boundary.files() == first
    now[0] = 110.0
    assert "Late.md" in boundary.files()


def test_exists_means_a_file_not_a_folder_and_not_a_link(boundary):
    assert boundary.exists("Notes/Recipe.md")
    assert not boundary.exists("Notes")
    assert not boundary.exists("Notes/Nope.md")


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Recipe", ["Notes/Recipe.md"]),
        ("recipe.MD", ["Notes/Recipe.md"]),
        ("Notes/Recipe", ["Notes/Recipe.md"]),
        ("notes/recipe.md", ["Notes/Recipe.md"]),
        ("Plan", ["Plan.md"]),
        ("Notes/Plan", ["Notes/Plan.md"]),
        ("board.canvas", ["Notes/board.canvas", "栖序/wiki/board.canvas"]),
        ("wiki/Own", ["栖序/wiki/Own.md"]),
        ("Nothing", []),
        ("../Top", []),
        ("", []),
    ],
)
def test_a_name_finds_the_notes_a_link_would_find_nearest_first(boundary, name, expected):
    assert boundary.resolve(name) == expected


def test_the_same_name_in_several_folders_is_every_one_of_them_nearest_first(root):
    for rel in ("B/C/Dup.md", "A/Dup.md", "A/Deeper/Dup.md"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("dup", encoding="utf-8")
    assert Boundary(root).resolve("Dup") == ["A/Dup.md", "A/Deeper/Dup.md", "B/C/Dup.md"]
    assert Boundary(root).resolve("Deeper/Dup") == ["A/Deeper/Dup.md"]


def test_a_name_in_another_spelling_of_the_same_accents_still_finds_the_note(root):
    (root / "Café.md").write_text("coffee", encoding="utf-8")
    boundary = Boundary(root)
    assert boundary.resolve(unicodedata.normalize("NFD", "Café")) == ["Café.md"]


# ---- answers ------------------------------------------------------------------------------------
# ---- 答案 ----
def test_lines_about_hidden_notes_are_taken_out_of_a_listing(boundary):
    text = "\n".join(
        [
            "Notes/Recipe.md",
            "Notes/Secret.md",
            "私人/Diary.md",
            "- Top.md",
            "Notes/Plan.md\t3",
            "私人/Deep/More.md: 2 matches",
            "Notes/Missing.md",
            "plain words that name no note",
        ]
    )
    kept, dropped = boundary.filter_text(text)
    assert kept.splitlines() == [
        "Notes/Recipe.md",
        "- Top.md",
        "Notes/Plan.md\t3",
        "Notes/Missing.md",
        "plain words that name no note",
    ]
    assert dropped == 3


def test_what_belongs_to_a_hidden_note_goes_with_it_in_a_grouped_answer(boundary):
    text = "\n".join(
        [
            "Notes/Plan.md",
            "  - [ ] ship",
            "Notes/Secret.md",
            "  - [ ] a hidden task",
            "  - [x] another",
            "Top.md",
            "  - [ ] top task",
        ]
    )
    kept, dropped = boundary.filter_text(text, grouped=True)
    assert kept.splitlines() == ["Notes/Plan.md", "  - [ ] ship", "Top.md", "  - [ ] top task"]
    assert dropped == 3


def test_items_that_name_a_hidden_note_are_taken_out_of_a_json_answer(boundary):
    value = [
        {"path": "Notes/Recipe.md", "count": 1},
        {"path": "Notes/Secret.md", "count": 2},
        {"file": "私人/Diary.md", "count": 3},
        "Top.md",
        "私人/Deep/More.md",
        {"name": "tag", "notes": ["Notes/Plan.md", "Notes/Secret.md"]},
    ]
    kept, dropped = boundary.filter_json(value)
    assert kept == [
        {"path": "Notes/Recipe.md", "count": 1},
        "Top.md",
        {"name": "tag", "notes": ["Notes/Plan.md"]},
    ]
    assert dropped == 4
    assert boundary.filter_json({"a": 1}) == ({"a": 1}, 0)
    assert boundary.filter_json("text") == ("text", 0)
