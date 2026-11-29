"""What the connector may touch inside the vault: the same line the knowledge base draws.

The notes in a vault belong to the owner, and some of them the owner keeps from the assistant: a
folder listed in `[vault] exclude`, a note with `private: true` in its properties, and the hidden
folders Obsidian itself uses (`.obsidian`, `.trash`, `.git`). The knowledge base honours that for
the notes it manages. The connector reaches the whole vault, so it honours the same rule here:

- A command that names a note is checked before it runs, and is given the exact path that was
  checked (never a name that Obsidian might resolve to another note).
- A command that lists notes has the lines about hidden notes taken out of its answer.
- Notes the assistant keeps for itself (its own folder, `[vault] path`) are written with the
  knowledge-base tools, which keep a history and mark whose words a note holds; the command line
  does not write Markdown there.

This is a best effort where an answer does not say which note a line comes from: tag and property
names, and counts, are for the whole vault.

连接器能碰仓库里的什么：和知识库画的是同一条线。

仓库里的笔记是主人的，其中一些主人不想给助手看：`[vault] exclude` 里列的文件夹、属性里写着
`private: true` 的笔记，以及 Obsidian 自己用的隐藏文件夹（`.obsidian`、`.trash`、`.git`）。知识库对它管理
的笔记遵守这个规则。连接器能够到整个仓库，所以在这里遵守同一个规则：

- 指名一条笔记的命令，在运行前先检查，并且拿到的是检查过的那条确切路径（绝不是 Obsidian 可能解析成另一
  条笔记的名字）。
- 列出笔记的命令，答案里关于隐藏笔记的那些行会被拿掉。
- 助手给自己留的笔记（它自己的文件夹，`[vault] path`），用知识库的工具来写，那边有历史记录，也会标明笔记
  里是谁的话；命令行不在那里写 Markdown。

答案没有说明某一行来自哪条笔记时，只能尽力而为：标签和属性的名字，以及数量，是整个仓库的。
"""

from __future__ import annotations

import os
import re
import stat
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from personal_agent.vault import note as md
from personal_agent.vault.index import INDEX_BYTES, exclude_key

NOTE_SUFFIXES = (".md", ".canvas", ".base")
MAX_FILES = 60_000
LISTING_TTL_S = 3.0
MAX_AMBIGUOUS_SHOWN = 4

_BULLET = re.compile(r"^\s*[-*]\s")
_LINE_LEAD = re.compile(
    r"^(?P<indent>\s*)(?P<bullet>[-*]\s+)?(?P<path>[^\t]+?\.(?:md|canvas|base))(?=$|[\t:\s(\[,|])"
)


def clean(value: str) -> str | None:
    """A path inside the vault as it is compared and handed on: slashes only, no `..`, not
    absolute. None when it is none of those.

    仓库里的一个路径，按比较和传递的方式处理：只有斜杠，没有 `..`，不是绝对路径。不是的话是 None。
    """
    text = unicodedata.normalize("NFC", value.strip()).replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    if not text or text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    parts = PurePosixPath(text).parts
    if not parts or any(p in ("..", "") for p in parts) or "\x00" in text:
        return None
    return "/".join(parts)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


class Boundary:
    """The vault folder and what in it is out of reach.  仓库文件夹，以及里面够不到的部分。"""

    def __init__(
        self,
        root: Path,
        *,
        exclude: Sequence[str] = (),
        own: Path | None = None,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        self.root = root
        self.exclude = frozenset(key for key in map(exclude_key, exclude) if key)
        self.own = self._own_prefix(root, own)
        self._now = now
        self._listing: tuple[float, list[str], bool] | None = None
        self._private: dict[str, tuple[int, int, bool]] = {}

    @staticmethod
    def _own_prefix(root: Path, own: Path | None) -> str:
        """Where the assistant's own folder is inside the vault ("" when it is not inside).

        助手自己的文件夹在仓库里的位置（不在里面时是 ""）。
        """
        if own is None:
            return ""
        try:
            inside = own.resolve().relative_to(root.resolve())
        except (ValueError, OSError):
            return ""
        return unicodedata.normalize("NFC", inside.as_posix()).strip(".")

    # ---- what is hidden ----------------------------------------------------------------------
    def folder_hidden(self, rel: str) -> str | None:
        parts = rel.split("/")
        for end, part in enumerate(parts, start=1):
            if part.startswith("."):
                return "it is in a folder that belongs to Obsidian itself"
            is_a_note = end == len(parts) and part.lower().endswith(NOTE_SUFFIXES)
            if not is_a_note and exclude_key("/".join(parts[:end])) in self.exclude:
                return "it is in a folder the owner keeps private"
        return None

    def is_private(self, rel: str) -> bool:
        """Whether a note's properties mark it private. Read from the start of the file, and
        remembered while the file does not change.

        一条笔记的属性是否把它标成私有。从文件开头读，文件没变时记住结果。
        """
        if not rel.lower().endswith(".md"):
            return False
        full = self.root / rel
        try:
            info = full.stat()
        except OSError:
            return False
        known = self._private.get(rel)
        if known is not None and known[0] == info.st_mtime_ns and known[1] == info.st_size:
            return known[2]
        try:
            with full.open("rb") as handle:
                text = handle.read(INDEX_BYTES).decode("utf-8", errors="replace")
        except OSError:
            return False
        flagged = md.declares_private(md.parse(text))
        if len(self._private) > 20_000:
            self._private.clear()
        self._private[rel] = (info.st_mtime_ns, info.st_size, flagged)
        return flagged

    def hidden(self, rel: str) -> str | None:
        """Why the assistant may not touch this path, or None when it may.

        助手为什么不能碰这个路径，能碰时是 None。
        """
        return self.folder_hidden(rel) or (
            "the note is marked private" if self.is_private(rel) else None
        )

    def inside_own_folder(self, rel: str) -> bool:
        if not self.own:
            return False
        return rel == self.own or rel.startswith(self.own + "/")

    def protects_from_command_line(self, rel: str) -> bool:
        """Markdown in the assistant's own folder is written with the knowledge-base tools.

        助手自己文件夹里的 Markdown，用知识库的工具写。
        """
        return self.inside_own_folder(rel) and rel.lower().endswith(".md")

    # ---- what there is ------------------------------------------------------------------------
    def files(self) -> list[str]:
        """Every file in the vault outside the hidden folders, newest listing within seconds.

        仓库里隐藏文件夹之外的每个文件；几秒内用上一次的列表。
        """
        now = self._now()
        if self._listing is not None and now - self._listing[0] < LISTING_TTL_S:
            return self._listing[1]
        found: list[str] = []
        cut = False
        for dirpath, dirnames, filenames in os.walk(self.root, followlinks=False):
            here = Path(dirpath)
            prefix = (
                ""
                if here == self.root
                else unicodedata.normalize("NFC", here.relative_to(self.root).as_posix())
            )
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and exclude_key(f"{prefix}/{d}" if prefix else d) not in self.exclude
            )
            for name in filenames:
                if name.startswith("."):
                    continue
                try:
                    mode = (here / name).lstat().st_mode
                except OSError:
                    continue
                if not stat.S_ISREG(mode):
                    continue
                found.append(unicodedata.normalize("NFC", f"{prefix}/{name}" if prefix else name))
                if len(found) >= MAX_FILES:
                    cut = True
                    break
            if cut:
                break
        found.sort()
        self._listing = (now, found, cut)
        return found

    def exists(self, rel: str) -> bool:
        try:
            return stat.S_ISREG((self.root / rel).lstat().st_mode)
        except OSError:
            return False

    def resolve(self, name: str) -> list[str]:
        """The notes a name can mean, as a link would find them: by path, or by file name anywhere
        in the vault. `.md` may be left off.

        一个名字可能指哪些笔记，像链接那样找：按路径，或按仓库里任意位置的文件名。`.md` 可以不写。
        """
        wanted = _fold(clean(name) or "")
        if not wanted:
            return []
        files = self.files()
        bare = wanted if wanted.endswith(".md") else wanted + ".md"
        exact = [f for f in files if _fold(f) in (wanted, bare)]
        if exact:
            return exact
        if "/" in wanted:
            tail = "/" + wanted
            tail_md = "/" + bare
            return sorted(
                (f for f in files if _fold(f).endswith((tail, tail_md))),
                key=lambda f: (f.count("/"), f),
            )
        found = [f for f in files if _fold(f.rsplit("/", 1)[-1]) in (wanted, bare)]
        return sorted(found, key=lambda f: (f.count("/"), f))

    # ---- answers -------------------------------------------------------------------------------
    def keeps(self, rel: str, cache: dict[str, bool]) -> bool:
        if rel not in cache:
            cache[rel] = self.hidden(rel) is None
        return cache[rel]

    def filter_text(self, text: str, *, grouped: bool = False) -> tuple[str, int]:
        """The answer with the lines about hidden notes taken out, and how many there were.

        With `grouped`, a note's name stands on its own line and what belongs to it (tasks,
        matches) follows indented: they go together.

        把关于隐藏笔记的那些行拿掉之后的答案，以及拿掉了多少行。

        带 `grouped` 时，笔记的名字单独一行，属于它的东西（任务、匹配）缩进跟在后面：它们一起拿掉。
        """
        kept: list[str] = []
        dropped = 0
        verdicts: dict[str, bool] = {}
        skipping = False  # inside what belongs to a hidden note / 在一条隐藏笔记名下
        for line in text.splitlines():
            match = _LINE_LEAD.match(line)
            rel = clean(match.group("path")) if match is not None else None
            named = rel is not None and self.exists(rel)
            hidden = named and rel is not None and not self.keeps(rel, verdicts)
            if grouped and line.strip() and not line[:1].isspace() and not _BULLET.match(line):
                skipping = hidden  # a note's name starts a new block / 笔记的名字开始新的一块
            if hidden or (grouped and skipping):
                dropped += 1
                continue
            kept.append(line)
        return "\n".join(kept), dropped

    def filter_json(self, value: Any) -> tuple[Any, int]:
        """A JSON answer without the items that name a hidden note.

        不含指名了隐藏笔记的那些条目的 JSON 答案。
        """
        verdicts: dict[str, bool] = {}
        return self._json(value, verdicts)

    def _json(self, value: Any, verdicts: dict[str, bool]) -> tuple[Any, int]:
        if isinstance(value, list):
            items: list[Any] = []
            dropped = 0
            for item in value:
                if self._names_hidden(item, verdicts):
                    dropped += 1
                    continue
                kept, inner = self._json(item, verdicts)
                items.append(kept)
                dropped += inner
            return items, dropped
        if isinstance(value, dict):
            members: dict[str, Any] = {}
            dropped = 0
            for key, item in value.items():
                kept, inner = self._json(item, verdicts)
                members[key] = kept
                dropped += inner
            return members, dropped
        return value, 0

    def _names_hidden(self, item: Any, verdicts: dict[str, bool]) -> bool:
        for candidate in self._named(item):
            rel = clean(candidate)
            if rel is not None and self.exists(rel) and not self.keeps(rel, verdicts):
                return True
        return False

    @staticmethod
    def _named(item: Any) -> Iterator[str]:
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            for key in ("path", "file"):
                value = item.get(key)
                if isinstance(value, str):
                    yield value
