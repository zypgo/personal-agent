"""The part of Obsidian's command line the assistant is offered.

The command line can do anything Obsidian can: edit notes, but also run JavaScript inside the app
(`eval`), install plugins and themes, publish the vault to the internet, restore old versions.
Only a short list of those is offered, each with the parameters and switches it takes, split into
commands that look and commands that change something. A command that is not on the list is
refused with the reason, whatever it is called and however it is asked for: that is what makes
"the assistant may use Obsidian" a narrow thing to say yes to.

The list follows Obsidian's own reference (https://help.obsidian.md/cli) and the `obsidian-cli`
skill in https://github.com/obsidianmd/obsidian-skills.

助手可以用到的 Obsidian 命令行的那一部分。

命令行能做 Obsidian 能做的一切：改笔记，但也能在应用里运行 JavaScript（`eval`）、安装插件和主题、把仓
库发布到互联网、恢复旧版本。只提供其中很短的一份清单，每条命令都带着它接受的参数和开关，分成“看”的命令
和“改”的命令。不在清单上的命令，不管叫什么、怎么要，都会连同原因一起被拒绝：这就是“允许助手用
Obsidian”成为一件范围很窄的事的原因。

这份清单依照 Obsidian 自己的参考文档（https://help.obsidian.md/cli），和
https://github.com/obsidianmd/obsidian-skills 里的 `obsidian-cli` 技能。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Kind = Literal["read", "write"]

MAX_CONTENT_BYTES = 4_000
"""Obsidian's own advice: text longer than about 4 KB is better written straight to the file."""
MAX_VALUE_CHARS = 1_000
MAX_LIMIT = 200

_KEY = re.compile(r"[A-Za-z][A-Za-z0-9]{0,23}")
_FLAG = re.compile(r"[a-z]{2,16}")
_COMMAND = re.compile(r"[a-z]{2,16}(?::[a-z]{2,16})?")


@dataclass(frozen=True)
class Spec:
    """One command the assistant may use.  助手可以用的一条命令。"""

    name: str
    kind: Kind
    params: frozenset[str] = frozenset()
    flags: frozenset[str] = frozenset()
    required: frozenset[str] = frozenset()
    note: bool = False
    """Takes `file` or `path` (the note being looked at when neither is given)."""
    listing: bool = False
    """Its answer names notes, one in front of each line, so what is hidden can be taken out."""


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


def _spec(
    name: str,
    kind: Kind,
    params: str = "",
    flags: str = "",
    *,
    required: str = "",
    note: bool = False,
    listing: bool = False,
) -> Spec:
    return Spec(name, kind, _words(params), _words(flags), _words(required), note, listing)


_SPECS = (
    # ---- looking ----
    _spec("help", "read"),
    _spec("version", "read"),
    _spec("vault", "read", "info"),
    _spec("file", "read", "file path", note=True),
    _spec("files", "read", "folder ext", "total", listing=True),
    _spec("folder", "read", "path info", required="path"),
    _spec("folders", "read", "folder", "total", listing=True),
    _spec("read", "read", "file path", note=True),
    _spec("open", "read", "file path", "newtab", note=True),
    _spec("outline", "read", "file path format", "total", note=True),
    _spec("wordcount", "read", "file path", "words characters", note=True),
    _spec(
        "search", "read", "query path limit format", "total case", required="query", listing=True
    ),
    _spec(
        "search:context",
        "read",
        "query path limit format",
        "case",
        required="query",
        listing=True,
    ),
    _spec("backlinks", "read", "file path format", "counts total", note=True, listing=True),
    _spec("links", "read", "file path", "total", note=True, listing=True),
    _spec("unresolved", "read", "format", "total counts verbose", listing=True),
    _spec("orphans", "read", flags="total", listing=True),
    _spec("deadends", "read", flags="total", listing=True),
    _spec("tags", "read", "file path sort format", "total counts active", note=True),
    _spec("tag", "read", "name", "total verbose", required="name", listing=True),
    _spec("aliases", "read", "file path", "total verbose active", note=True),
    _spec("properties", "read", "file path name sort format", "total counts active", note=True),
    _spec("property:read", "read", "name file path", required="name", note=True),
    _spec(
        "tasks",
        "read",
        "file path status format",
        "total done todo verbose active daily",
        note=True,
        listing=True,
    ),
    _spec("daily:path", "read"),
    _spec("daily:read", "read"),
    _spec("diff", "read", "file path from to filter", note=True),
    _spec("history", "read", "file path", note=True),
    _spec("history:read", "read", "file path version", note=True),
    _spec("random:read", "read", "folder"),
    _spec("recents", "read", flags="total", listing=True),
    _spec("bases", "read", listing=True),
    _spec("bookmarks", "read", "format", "total verbose", listing=True),
    _spec("templates", "read", flags="total"),
    _spec("template:read", "read", "name title", "resolve", required="name"),
    _spec("plugins", "read", "filter format", "versions"),
    _spec("plugins:enabled", "read", "filter format", "versions"),
    _spec("plugin", "read", "id", required="id"),
    _spec("sync:status", "read"),
    # ---- changing ----
    _spec("create", "write", "name path content template", "overwrite open newtab", note=False),
    _spec("append", "write", "file path content heading", "inline", required="content", note=True),
    _spec("prepend", "write", "file path content heading", "inline", required="content", note=True),
    _spec("move", "write", "file path to", required="to", note=True),
    _spec("rename", "write", "file path name", required="name", note=True),
    _spec("delete", "write", "file path", note=True),
    _spec("daily:append", "write", "content heading", "inline open", required="content"),
    _spec("daily:prepend", "write", "content heading", "inline open", required="content"),
    _spec("property:set", "write", "name value type file path", required="name value", note=True),
    _spec("property:remove", "write", "name file path", required="name", note=True),
)

SPECS: Mapping[str, Spec] = {spec.name: spec for spec in _SPECS}

TASK_CHANGES = frozenset({"status", "toggle", "done", "todo"})
"""`task` shows a task, or (with any of these) changes one."""
_TASK = _spec(
    "task",
    "read",
    "ref file path line status",
    "toggle daily done todo",
    note=True,
)

DENIED: Mapping[str, str] = {
    "eval": "it runs JavaScript inside Obsidian, with the reach of all your plugins",
    "dev": "the developer commands run code and read the screen inside Obsidian",
    "devtools": "it opens Obsidian's developer tools",
    "command": "it runs any Obsidian or plugin command, whatever that does",
    "commands": "it lists commands that the assistant is not offered",
    "hotkey": "keyboard shortcuts are not the assistant's to read",
    "hotkeys": "keyboard shortcuts are not the assistant's to read",
    "plugin": "installing, switching on or reloading a plugin changes what runs inside Obsidian",
    "plugins:restrict": "it changes whether community plugins may run",
    "theme": "themes are changed by you",
    "themes": "themes are changed by you",
    "snippet": "style snippets are changed by you",
    "snippets": "style snippets are changed by you",
    "publish": "publishing puts notes on the internet",
    "sync": "Obsidian Sync is yours to pause, resume or restore from",
    "history:restore": "restoring an old version replaces a note; ask the owner to do it in Obsidian",
    "history:open": "it opens a window the assistant cannot see",
    "workspace": "layouts are changed by you",
    "workspaces": "layouts are changed by you",
    "tab": "tabs are changed by you",
    "tabs": "tabs are yours",
    "web": "it opens a web page inside Obsidian",
    "vaults": "the connector works with the one vault you chose",
    "vault:open": "the connector works with the one vault you chose",
    "reload": "it reloads Obsidian's window",
    "restart": "it restarts Obsidian",
    "template:insert": "it inserts into whichever note happens to be open; use `create` with a template",
    "random": "it opens a note at random; `random:read` reads one",
    "unique": "use `create` with a path instead",
    "bookmark": "bookmarks are yours",
    "daily": "it opens (and may create) the daily note; use `daily:read` or `daily:append`",
    "search:open": "it opens the search window",
    "base:create": "use `create` with a path instead",
    "base:query": "a Base's answer cannot be checked against your private notes",
    "base:views": "it needs a Base open in the window",
}
"""What is refused, by the command or by the part before the colon, and why."""


def _denial(command: str) -> str | None:
    if command in DENIED:
        return DENIED[command]
    head = command.split(":", 1)[0]
    return DENIED.get(head)


def offered() -> tuple[list[str], list[str]]:
    """The commands that look and the commands that change, for the tool's description.

    “看”的命令和“改”的命令，给工具的描述用。
    """
    looking = [*(n for n, s in SPECS.items() if s.kind == "read"), "task"]
    changing = [n for n, s in SPECS.items() if s.kind == "write"]
    return sorted(looking), sorted(changing)


@dataclass(frozen=True)
class Call:
    """A command that passed the first look: known, with parameters it takes.

    通过了第一眼检查的命令：已知，带着它接受的参数。
    """

    spec: Spec
    params: dict[str, str]
    flags: tuple[str, ...]

    @property
    def command(self) -> str:
        return self.spec.name

    @property
    def writes(self) -> bool:
        return self.spec.kind == "write"

    @property
    def targets_note(self) -> bool:
        return self.spec.note


def _text(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, int | float):
        return str(value)
    return None


def normalise_content(text: str) -> str | None:
    """The text as Obsidian's command line wants it: line breaks and tabs written as `\\n` and
    `\\t`. A text that already holds those two-character sequences cannot be sent, because the
    command line would turn them into line breaks and there is no way to say "really a backslash".

    按 Obsidian 命令行想要的样子：换行和制表符写成 `\\n` 和 `\\t`。已经含有这两个字符序列的文本没法发
    出去，因为命令行会把它们变成换行，而且没有办法说“这真的是一个反斜杠”。
    """
    if "\\n" in text or "\\t" in text:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n").replace("\t", "\\t")


@dataclass(frozen=True)
class Problem:
    """Why a request cannot be made. `firm` marks a rule (a command that is never offered, a
    setting that says no) as opposed to a slip the model can fix by asking differently.

    一个请求为什么做不了。`firm` 标出这是一条规则（一条永远不提供的命令，一个说不的设置），而不是模型
    换个问法就能改正的失误。
    """

    text: str
    firm: bool = False


def parse(
    command: Any, params: Any = None, flags: Any = None, *, writes_allowed: bool = True
) -> Call | Problem:
    """Check a command the model asked for. Returns the call, or why it cannot be made.

    检查模型要的一条命令。返回这次调用，或者它为什么做不了。
    """
    name = command.strip().lower() if isinstance(command, str) else ""
    if not name or not _COMMAND.fullmatch(name):
        return Problem("command is the name of an Obsidian command, such as read or search.")
    if name == "task":
        spec = _TASK
    else:
        found = SPECS.get(name)
        if found is None:
            why = _denial(name)
            if why:
                return Problem(f"`{name}` is not offered: {why}.", firm=True)
            looking, changing = offered()
            return Problem(
                f"`{name}` is not a command the connector offers. To look: {', '.join(looking)}. "
                f"To change: {', '.join(changing)}."
            )
        spec = found
    if params is not None and not isinstance(params, Mapping):
        return Problem("params is an object of name: value pairs.")
    given: dict[str, str] = {}
    for raw_key, raw in (params or {}).items():
        key = str(raw_key)
        if key == "vault":
            return Problem("the vault is fixed by the owner's settings; leave `vault` out.", True)
        if not _KEY.fullmatch(key) or key not in spec.params:
            allowed = ", ".join(sorted(spec.params)) or "none"
            return Problem(f"`{name}` does not take `{key}`. It takes: {allowed}.")
        value = _text(raw)
        if value is None:
            return Problem(f"`{key}` must be text.")
        if "\x00" in value:
            return Problem(f"`{key}` holds a character that cannot be sent.")
        given[key] = value
    if flags is not None and (isinstance(flags, str) or not isinstance(flags, Sequence)):
        return Problem('flags is a list of switch names, such as ["total"].')
    chosen: list[str] = []
    for raw_flag in flags or []:
        flag = raw_flag.strip().lower() if isinstance(raw_flag, str) else ""
        if flag == "permanent":
            return Problem(
                "nothing is deleted for good here; `delete` moves a note to Obsidian's trash.",
                True,
            )
        if not _FLAG.fullmatch(flag) or flag not in spec.flags:
            allowed = ", ".join(sorted(spec.flags)) or "none"
            return Problem(f"`{name}` has no switch `{flag or raw_flag}`. It has: {allowed}.")
        if flag not in chosen:
            chosen.append(flag)
    for need in sorted(spec.required):
        if not given.get(need, "").strip():
            return Problem(f"`{name}` needs `{need}`.")
    if "file" in given and "path" in given:
        return Problem("give either `file` (a note's name) or `path` (where it is), not both.")
    for key, value in given.items():
        if key == "content":
            fixed = normalise_content(value)
            if fixed is None:
                return Problem(
                    "the text has a backslash followed by n or t, which Obsidian's command line "
                    "would turn into a line break. Reword it, or have the owner paste it."
                )
            if len(fixed.encode("utf-8")) > MAX_CONTENT_BYTES:
                return Problem(
                    f"text longer than about {MAX_CONTENT_BYTES // 1000} KB is not sent through "
                    "the command line; send it in several pieces with `append`."
                )
            given[key] = fixed
        elif len(value) > MAX_VALUE_CHARS or "\n" in value or "\r" in value:
            return Problem(f"`{key}` is too long or has line breaks.")
    if "limit" in given:
        try:
            if not 1 <= int(given["limit"]) <= MAX_LIMIT:
                raise ValueError
        except ValueError:
            return Problem(f"limit is a number from 1 to {MAX_LIMIT}.")
    if name == "task" and (TASK_CHANGES & set(chosen) or "status" in given):
        spec = Spec("task", "write", spec.params, spec.flags, spec.required, note=True)
    if spec.kind == "write" and not writes_allowed:
        return Problem(
            "changing notes is switched off in the owner's settings ([obsidian] write).", True
        )
    return Call(spec, given, tuple(chosen))
