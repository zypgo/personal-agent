"""Obsidian's official skills, installed as they were published.

Obsidian publishes a set of Agent Skills for working with a vault, in
https://github.com/obsidianmd/obsidian-skills (MIT licence): how Obsidian's Markdown is written
(links, embeds, callouts, properties), how Bases and Canvas files are made, and how the command
line is used. They are ordinary skills (a folder with a `SKILL.md`), so they are installed the way
every skill is: copied, as a reviewed folder, into the skills directory.

What is installed is one exact commit of that repository, not "whatever is newest": the content of
a skill is instructions that every later run trusts, so a new version is something the owner asks
for (`pa obsidian connect --update`), not something that arrives by itself. The commit is recorded
in a marker file next to the skills, so that it is known what is installed and by what.

Obsidian 的官方技能，按发布时的样子安装。

Obsidian 在 https://github.com/obsidianmd/obsidian-skills（MIT 许可）发布了一组用于操作仓库的 Agent
Skills：Obsidian 的 Markdown 怎么写（链接、嵌入、标注、属性），Bases 和 Canvas 文件怎么做，命令行怎么
用。它们是普通技能（一个带 `SKILL.md` 的文件夹），所以按每个技能的方式安装：作为审阅过的文件夹，复制进技
能目录。

装进来的是那个仓库的某一个确切提交，而不是“最新的是什么”：技能的内容是之后每次运行都会信任的指令，所以新
版本是主人要求的事（`pa obsidian connect --update`），而不是自己到来的东西。这个提交会记在技能旁边的一个
标记文件里，这样就知道装了什么、是哪里来的。
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path

from personal_agent.paths import Paths
from personal_agent.skills.install import (
    InstallError,
    fetched_repo,
    inspect_folder,
    install_folder,
    remove_skill,
)

REPO = "https://github.com/obsidianmd/obsidian-skills.git"
COMMIT = "9c9560a870fd490b0e1a847f2c8401a50e2d931d"
"""The version of the repository that was read and chosen (plugin 1.2.3, 2026-11-26)."""
FOLDER = "plugins/obsidian/skills"
CORE = ("obsidian-markdown", "obsidian-bases", "json-canvas", "obsidian-cli")
"""What the assistant uses here: the file formats, and what the command line can do."""
MORE = ("obsidian-headless", "defuddle", "knap")
"""Published too, for tools this product does not run itself: syncing without the app, web page
extraction, templates. Installed only when asked for."""
MARKER = ".obsidian-skills.json"

Fetch = Callable[[str, str | None], AbstractContextManager[Path]]


@dataclass
class Outcome:
    """What an installation did.  一次安装做了什么。"""

    commit: str
    installed: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)


def _marker(paths: Paths) -> Path:
    return paths.skills_dir / MARKER


def recorded(paths: Paths) -> dict[str, object]:
    """What the marker file says was installed; empty when none was.

    标记文件说装了什么；没装过就是空。
    """
    try:
        data = json.loads(_marker(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def installed_names(paths: Paths) -> list[str]:
    """The official skills this product installed, by name.

    本产品装过的官方技能，按名字。
    """
    names = recorded(paths).get("skills")
    if not isinstance(names, list):
        return []
    return [n for n in names if isinstance(n, str)]


def present(paths: Paths) -> list[str]:
    """Those of them still on disk (the owner may have removed some).

    其中还在磁盘上的（主人可能删掉了几个）。
    """
    return [n for n in installed_names(paths) if (paths.skills_dir / n / "SKILL.md").is_file()]


def commit_installed(paths: Paths) -> str:
    value = recorded(paths).get("commit")
    return value if isinstance(value, str) else ""


def _remember(paths: Paths, names: list[str], commit: str) -> None:
    keep = sorted(set(installed_names(paths)) | set(names))
    paths.skills_dir.mkdir(parents=True, exist_ok=True)
    _marker(paths).write_text(
        json.dumps({"repo": REPO, "commit": commit, "skills": keep}, indent=2) + "\n",
        encoding="utf-8",
    )


def install(
    paths: Paths,
    names: tuple[str, ...] = CORE,
    *,
    ref: str | None = COMMIT,
    update: bool = False,
    fetch: Fetch | None = None,
) -> Outcome:
    """Install the named skills from the pinned commit (`ref=None`: the latest).

    A skill that is already there is left alone, unless this product put it there and `update`
    is asked for. A skill that holds scripts is not installed from here (these hold none; a
    newer version that does is for the owner to look at with `pa skills install`).

    从固定的提交安装指定的技能（`ref=None`：最新的）。

    已经在那里的技能不动，除非是本产品装的、并且要求 `update`。带脚本的技能不从这里安装（这些都没有脚
    本；以后某个新版本带了，要主人自己用 `pa skills install` 去看）。
    """
    outcome = Outcome(commit=ref or "")
    ours = set(installed_names(paths))
    opener: Fetch = fetch or (lambda url, version: fetched_repo(url, version))
    with opener(REPO, ref) as clone:
        outcome.commit = ref or _head(clone)
        for name in names:
            folder = clone / FOLDER / name
            review = inspect_folder(folder)
            if not review.ok:
                outcome.skipped[name] = "; ".join(review.errors)
                continue
            if review.scripts:
                outcome.skipped[name] = "it holds scripts: look at it with `pa skills install`"
                continue
            target = paths.skills_dir / review.name
            if target.exists() and not (update and review.name in ours):
                if review.name in ours:
                    outcome.kept.append(review.name)
                else:
                    outcome.skipped[review.name] = (
                        "a skill with that name is there already; it was not touched"
                    )
                continue
            try:
                install_folder(paths, folder, force=target.exists())
            except InstallError as exc:
                outcome.skipped[name] = str(exc)
                continue
            outcome.installed.append(review.name)
    if outcome.installed or outcome.kept:
        _remember(paths, outcome.installed + outcome.kept, outcome.commit)
    return outcome


def _head(clone: Path) -> str:
    import subprocess

    done = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=clone, capture_output=True, text=True, check=False
    )
    return done.stdout.strip()


def remove(paths: Paths) -> list[str]:
    """Take out the official skills this product installed.  拿掉本产品装的官方技能。"""
    gone: list[str] = []
    for name in present(paths):
        with contextlib.suppress(InstallError):
            remove_skill(paths, name)
            gone.append(name)
    with contextlib.suppress(OSError):
        _marker(paths).unlink()
    return gone


def listing(paths: Paths) -> Iterator[tuple[str, bool]]:
    """Each of the core skills and whether it is installed.  每个核心技能，以及它装了没有。"""
    have = set(present(paths))
    for name in CORE:
        yield name, name in have
