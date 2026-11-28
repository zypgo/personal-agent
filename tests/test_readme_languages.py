"""The four READMEs stay four versions of one page.

A README that links to a page that is not there, shows a picture that is not there, names an old
version, or offers a language switch that does not switch is worse than a short one. These checks
look at the files, so a translation that falls behind is a red test and not a surprise on GitHub.

四份 README 要保持是同一页的四个版本：链接和图片都在、版本号是当前的、语言切换真的能切换。
这些检查直接看文件，翻译落后了，是一个红的测试，而不是到了 GitHub 上才发现。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import personal_agent

ROOT = Path(__file__).resolve().parent.parent
LANGUAGES = {
    "README.md": "English",
    "README.zh-CN.md": "简体中文",
    "README.zh-TW.md": "繁體中文",
    "README.ja.md": "日本語",
}
# The pages a reader is sent to, written in markdown ( ](path) ) or in html ( src="path" ).
# 读者被送去的那些页面，写成 markdown（ ](path) ）或 html（ src="path" ）。
TARGET = re.compile(r"\]\(([^)\s]+)\)|(?:src|href)=\"([^\"]+)\"")


def read(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def local_targets(text: str) -> set[str]:
    """The files the page points at: no web addresses, no anchors, no query strings.

    页面指向的文件：没有网址，没有锚点，没有查询字符串。
    """
    found = set()
    for markdown, html in TARGET.findall(text):
        target = markdown or html
        if re.match(r"[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            continue
        found.add(target.split("#")[0].split("?")[0])
    return {target for target in found if target}


@pytest.mark.parametrize("name", LANGUAGES)
def test_every_link_and_picture_is_a_file_that_exists(name: str) -> None:
    missing = sorted(target for target in local_targets(read(name)) if not (ROOT / target).exists())
    assert not missing, f"{name} points at files that are not there: {missing}"


@pytest.mark.parametrize("name", LANGUAGES)
def test_the_language_switch_names_the_others_and_marks_this_one(name: str) -> None:
    head = "\n".join(read(name).splitlines()[:25])
    for other, label in LANGUAGES.items():
        if other == name:
            assert f"<b>{label}</b>" in head, f"{name} does not mark its own language"
        else:
            assert f'<a href="{other}">{label}</a>' in head, f"{name} cannot switch to {label}"


@pytest.mark.parametrize("name", LANGUAGES)
def test_the_version_in_the_badge_is_the_version_of_the_program(name: str) -> None:
    badge = re.search(r"badge/version-([0-9.]+)-", read(name))
    assert badge, f"{name} has no version badge"
    assert badge.group(1) == personal_agent.__version__


def test_the_four_versions_send_the_reader_to_the_same_documents() -> None:
    documents = {
        name: {
            t for t in local_targets(read(name)) if t.endswith(".md") and not t.startswith("README")
        }
        for name in LANGUAGES
    }
    english = documents["README.md"]
    assert len(english) > 20, "the English README links to almost nothing: the pattern changed"
    for name, targets in documents.items():
        assert targets == english, (
            f"{name} differs from the English README: "
            f"only here {sorted(targets - english)}, only there {sorted(english - targets)}"
        )


def test_the_four_versions_show_the_same_pictures() -> None:
    pictures = {
        name: {t for t in local_targets(read(name)) if t.endswith((".png", ".svg"))}
        for name in LANGUAGES
    }
    # The icon, the three screenshots and the still of the product film.
    # 图标、三张截图，和产品短片的封面图。
    assert len(pictures["README.md"]) == 5
    assert all(found == pictures["README.md"] for found in pictures.values())


def test_the_pages_that_were_moved_out_of_the_readme_are_there() -> None:
    for name in ("CHANGELOG.md", "docs/CLI.md", "docs/DEVELOPMENT.md", "docs/DESIGN.md"):
        assert (ROOT / name).is_file(), name
    assert read("CHANGELOG.md").startswith("# 版本记录")
