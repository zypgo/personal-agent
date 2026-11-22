"""Shell commands that never run, whatever the mode, the rules or the owner's approval.

Only the ones that wreck a machine: formatting or repartitioning a disk, `rm -rf` on the root, a
home directory or a system directory, a fork bomb, and writing straight to a disk device. Anything
else goes on to the policy, which asks the owner, and to the sandbox, which limits what a command
can reach.

It reads the command text, so it catches commands that say what they do. Quotes, backslashes and
`${IFS}` are stripped before matching, so `r"m" -rf /` and `rm${IFS}-rf${IFS}/` are seen for what
they are, and a harmless command that merely *mentions* a dangerous one is refused too.

无论什么模式、规则或主人的批准，都永远不会运行的 shell 命令。

只收那些会毁掉一台机器的：格式化或重新分区磁盘、对根目录、家目录或系统目录执行 `rm -rf`、fork 炸弹，
以及直接往磁盘设备里写。其他任何东西，会继续交给策略（它会去问主人），和沙箱（它限制命令能碰到什么）。

它读的是命令文本，所以能抓到把自己做的事写明白的命令。匹配之前会去掉引号、反斜杠和 `${IFS}`，所以
`r"m" -rf /` 和 `rm${IFS}-rf${IFS}/` 都会被看穿，一个只是*提到*危险命令的无害命令，也同样会被拒绝。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DENIED_SUFFIX = "; this is blocked and cannot be approved"

# Programs that are refused whatever their arguments (matched on the program's base name).
# 无论参数是什么都一律拒绝的程序（按程序的基本名匹配）。
FORBIDDEN_PROGRAMS = {
    "fdisk": "formatting or repartitioning a disk",
    "gdisk": "formatting or repartitioning a disk",
    "parted": "formatting or repartitioning a disk",
    "wipefs": "formatting or repartitioning a disk",
    "mke2fs": "formatting a disk",
}
FORBIDDEN_PREFIXES = {
    "mkfs": "formatting a disk",  # mkfs, mkfs.ext4, ... / mkfs、mkfs.ext4 等
    "newfs": "formatting a disk",  # newfs, newfs_apfs, ... / newfs、newfs_apfs 等
}
DISKUTIL_VERBS = (
    "erase",
    "partition",
    "repartition",
    "reformat",
    "zero",
    "random",
    "secure",
    "apfs",
)

# Directories whose recursive deletion is never acceptable.
# 绝不接受对其递归删除的目录。
TOP_LEVEL_DIRS = frozenset(
    [
        "bin",
        "sbin",
        "usr",
        "etc",
        "var",
        "lib",
        "opt",
        "system",
        "library",
        "applications",
        "users",
        "home",
        "private",
        "volumes",
        "dev",
        "root",
        "boot",
        "srv",
    ]
)
# The programs whose arguments are inspected. Everything else is judged by its name alone, which
# keeps a long run of wrappers (`eval eval eval ...`) from costing a pass over the rest per word.
# 会检查参数的程序。其他的一律只凭名字判断，这样一长串包装器（`eval eval eval ...`）就不会让每个词都
# 多扫一遍其余的内容。
_INSPECTS_ARGUMENTS = frozenset({"rm", "diskutil", "find"})

_DISK_WRITE = re.compile(
    r"\bof=/dev/(?!null\b|zero\b|stdout\b|stderr\b|tty\b|fd/)"
    r"|>\s*/dev/(?:sd|hd|nvme|disk|rdisk|mmcblk|vd|xvd|loop|mapper|dm-)"
)
# `:(){ :|:& };:` and kin. Bounded gaps and a left anchor keep the scan linear: the commands arrive
# from a model (or from text a model has read), and an unbounded `[^}]*` tried at every `f(){` is
# quadratic.
# `:(){ :|:& };:` 及其同类。有界的间隔和左锚点让扫描保持线性：命令来自模型（或来自模型读到的文字），
# 而在每个 `f(){` 处都试一遍不限长的 `[^}]*`，是平方级的。
_FORK_BOMB = re.compile(
    r"(?<![\w:.-])([\w:.-]{1,40})\s*\(\s*\)\s*\{[^}]{0,300}\1\s*\|\s*\1[^}]{0,300}&[^}]{0,300}\}"
)
_ASSIGNMENT = re.compile(r"[a-z_][a-z0-9_]*=")
_NUMBER = re.compile(r"\d+(?:\.\d+)?[smhd]?")
_SHELL_C = re.compile(r"-[a-z]*c")
# Programs that run another program, so that what follows them is a command too.
# 会运行另一个程序的程序，所以跟在它们后面的也是一条命令。
WRAPPERS = frozenset(
    [
        "env",
        "command",
        "exec",
        "nohup",
        "time",
        "nice",
        "ionice",
        "xargs",
        "builtin",
        "eval",
        "timeout",
        "stdbuf",
        "then",
        "do",
        "else",
        "if",
        "while",
        "until",
        "!",
        "{",
    ]
)
SHELL_NAMES = frozenset(["sh", "bash", "zsh", "dash", "ksh", "fish"])


def normalize(command: str, *, fold: bool = True) -> str:
    """The command as it will behave, not as it is written: lowercased (unless `fold` is false),
    quotes and backslashes removed, `${IFS}` turned into the space it stands for.

    命令实际的行为，而不是它的写法：转成小写（除非 `fold` 为 false）、去掉引号和反斜杠、把 `${IFS}`
    变成它所代表的空格。
    """
    text = (command.lower() if fold else command).replace("\\\n", " ")
    text = re.sub(r"(?i)\$\{?ifs\}?", " ", text)
    text = re.sub(r"[\\'\"]", "", text)
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def _segments(text: str) -> list[list[str]]:
    """Simple commands as lists of words (split at ; & | newlines, subshells and backticks).

    简单命令，表示成词的列表（在 ; & | 换行、子 shell 和反引号处切开）。
    """
    return [parts.split() for parts in re.split(r"[;&|\n`()]+", text) if parts.strip()]


def _base(word: str) -> str:
    return word.rsplit("/", 1)[-1]


def command_positions(words: list[str]) -> list[int]:
    """Which words of a simple command are run as programs: the first one, what follows a wrapper
    such as `env` or `xargs`, and what follows `sh -c`. Words that are merely arguments
    (`grep reboot logs`, `git commit -m "rm -rf /"`) are not.

    一条简单命令里，哪些词是作为程序运行的：第一个，跟在 `env` 或 `xargs` 这类包装器后面的，以及跟在
    `sh -c` 后面的。只是参数的词（`grep reboot logs`、`git commit -m "rm -rf /"`）不算。
    """
    found: list[int] = []
    expect, wrapped, shell = True, False, False
    for i, word in enumerate(words):
        if expect:
            if _ASSIGNMENT.match(word) or (
                wrapped and (word.startswith("-") or _NUMBER.fullmatch(word))
            ):
                continue
            found.append(i)
            program = _base(word)
            wrapped, shell = program in WRAPPERS, program in SHELL_NAMES
            expect = wrapped
        elif shell and _SHELL_C.fullmatch(word):
            expect, wrapped, shell = True, False, False
    return found


def simple_commands(command: str) -> list[str]:
    """Every program a shell line runs, each with its arguments, as text. `cd x && env A=1 rm -rf y
    | tee z` gives `cd x`, `env A=1 rm -rf y`, `rm -rf y` and `tee z`; `sh -c 'git push'` gives
    `git push` too, and `/bin/rm -rf y` is also given as `rm -rf y`. Quotes and backslashes are taken
    away as `normalize` does, but the case stays: a rule someone wrote for `git push` is case-sensitive.

    This is what a rule *about commands* needs to be tried on. It reads the text, so a command built
    at run time is not in it: rules are a convenience over the sandbox, not a replacement for it.

    一行 shell 运行的每个程序，各自连同它的参数，表示成文本。`cd x && env A=1 rm -rf y | tee z` 得到
    `cd x`、`env A=1 rm -rf y`、`rm -rf y` 和 `tee z`；`sh -c 'git push'` 也得到 `git push`，
    `/bin/rm -rf y` 也会以 `rm -rf y` 给出。引号和反斜杠像 `normalize` 那样去掉，但保留大小写：别人
    为 `git push` 写的规则是区分大小写的。

    这就是一条*关于命令的规则*需要拿去试的内容。它读的是文本，所以运行时才拼出来的命令不在里面：规则
    是对沙箱的一种方便，不是替代它。
    """
    text = normalize(command, fold=False)
    found: list[str] = []
    for words in _segments(text):
        for i in command_positions([w.lower() for w in words]):
            found.append(" ".join(words[i:]))
            if "/" in words[i]:  # `/bin/rm -rf y` is `rm -rf y` / `/bin/rm -rf y` 就是 `rm -rf y`
                found.append(" ".join([_base(words[i]), *words[i + 1 :]]))
    return found


def _lexical(path: str) -> str:
    """The path as the shell reads it before touching the disk: `//etc`, `/./etc`, `/etc/.` and
    `/tmp/../etc` all name `/etc`.

    shell 在碰磁盘之前读到的路径：`//etc`、`/./etc`、`/etc/.` 和 `/tmp/../etc` 都指向 `/etc`。
    """
    absolute = path.startswith("/")
    kept: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part != ".." or (kept and kept[-1] != ".."):
            if part == "..":
                kept.pop()
            else:
                kept.append(part)
        elif not absolute:
            # 相对路径可以爬到它出发的位置之上
            kept.append(part)  # a relative path can climb above where it started
    joined = "/".join(kept)
    return f"/{joined}" if absolute else joined or "."


def _sensitive_target(word: str, homes: tuple[str, ...]) -> bool:
    """Whether `word` names something a recursive delete may not be pointed at, however it is
    spelled: it is judged as written and with its `.` and `..` worked out.

    `word` 是不是指向一个不能对它做递归删除的东西，不管怎么写：按写出来的样子判断，也按算出 `.` 和
    `..` 之后的样子判断。
    """
    return _sensitive(word, homes) or _sensitive(_lexical(word), homes)


def _sensitive(word: str, homes: tuple[str, ...]) -> bool:
    """The root, a home directory (or one of its direct children), a top-level system directory,
    or the parent of the working directory.

    根目录、家目录（或它的直接子目录）、顶层的系统目录，或者工作目录的父目录。
    """
    path = word
    while len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    for glob in ("/.*", "/*"):
        if path.endswith(glob):
            path = path[: -len(glob)]
            break
    if path in ("", "/") or re.fullmatch(r"(?:\.\./?)+\*?", path) or path == "..":
        return True
    for home in ("~", "$home", "${home}", *homes):
        if path == home:
            return True
        if path.startswith(home + "/") and "/" not in path[len(home) + 1 :]:
            return True
    if re.fullmatch(r"/(?:users|home)/[^/]+", path):
        return True
    top = re.fullmatch(r"/([^/]+)", path)
    return bool(top and top.group(1) in TOP_LEVEL_DIRS)


def _recursive(flags: list[str]) -> bool:
    return any(
        f == "--recursive" or (f.startswith("-") and not f.startswith("--") and "r" in f)
        for f in flags
    )


def _check_segment(words: list[str], homes: tuple[str, ...]) -> str | None:
    for i in command_positions(words):
        program = _base(words[i])
        if program in FORBIDDEN_PROGRAMS:
            return f"{FORBIDDEN_PROGRAMS[program]} ({program})"
        for prefix, why in FORBIDDEN_PREFIXES.items():
            if program.startswith(prefix):
                return f"{why} ({program})"
        if program not in _INSPECTS_ARGUMENTS:
            continue
        rest = words[i + 1 :]
        if program == "diskutil" and any(w.startswith(DISKUTIL_VERBS) for w in rest):
            return "erasing or repartitioning a disk (diskutil)"

        flags = [w for w in rest if w.startswith("-")]
        targets = [w for w in rest if not w.startswith("-")]
        if program == "rm" and "--no-preserve-root" in flags:
            return "deleting without the root-directory safeguard (rm --no-preserve-root)"
        if (
            program == "rm"
            and _recursive(flags)
            and any(_sensitive_target(t, homes) for t in targets)
        ):
            return "recursive rm on the root, a home directory or a system directory"
        if program == "find" and any(w in ("-delete", "-exec", "-execdir") for w in rest):
            roots = []
            for w in rest:
                if w.startswith(("-", "(", "!")):
                    break
                roots.append(w)
            if any(_sensitive_target(t, homes) for t in roots):
                return "mass deletion across the root, a home directory or a system directory"
    return None


def check_command(command: str) -> str | None:
    """Why this shell command must never run, or None when it may go on to the policy.

    这条 shell 命令为什么永远不能运行，如果可以继续交给策略就返回 None。
    """
    text = normalize(command)
    if not text:
        return None

    homes = tuple({str(Path.home()).lower(), os.path.expanduser("~").lower()})
    reason: str | None = None
    for words in _segments(text):
        reason = _check_segment(words, homes)
        if reason:
            break

    if reason is None:
        checks = (
            (_FORK_BOMB.search, "a fork bomb"),
            (_DISK_WRITE.search, "writing directly to a disk device"),
        )
        reason = next((why for found, why in checks if found(text)), None)

    return f"{reason}{DENIED_SUFFIX}" if reason else None
