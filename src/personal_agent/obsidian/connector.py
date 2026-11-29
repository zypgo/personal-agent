"""The connector: what the assistant asks of Obsidian, checked, run, and answered.

A request goes through the same steps every time:

1. `surface.parse` accepts only a command the connector offers, with parameters it takes.
2. The note it works on is found *here* (by name like a link would, or the one open in Obsidian)
   and checked against `boundary`: hidden folders, folders the owner keeps private, notes marked
   private, the assistant's own folder, folders that are read-only. Obsidian is then given the
   exact path that was checked, so it cannot resolve the request to another note.
3. The command runs in the vault's folder, with the vault named first so that Obsidian answers for
   that vault or not at all.
4. The answer is cleaned up: lines about hidden notes are taken out, long answers are cut, and
   what holds words from outside the owner's hand is marked as such.

Nothing in here starts Obsidian unless `[obsidian] launch` says so.

连接器：助手向 Obsidian 要什么，检查、运行、回答。

每个请求都走同样的几步：

1. `surface.parse` 只接受连接器提供的命令，带着它接受的参数。
2. 它要处理的那条笔记在*这里*找（像链接那样按名字，或者 Obsidian 里打开的那一条），并用 `boundary` 检
   查：隐藏文件夹、主人保密的文件夹、标成私有的笔记、助手自己的文件夹、只读的文件夹。然后交给 Obsidian
   的是检查过的那条确切路径，所以它不可能把请求解析成另一条笔记。
3. 命令在仓库文件夹里运行，仓库的名字放在最前面，这样 Obsidian 要么为那个仓库回答，要么不回答。
4. 答案经过整理：关于隐藏笔记的行拿掉，太长的答案截断，含有主人亲手之外的话的内容标出来。

除非 `[obsidian] launch` 这么说，这里没有任何东西会启动 Obsidian。
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from personal_agent.config import ObsidianConfig, VaultConfig
from personal_agent.obsidian import locate, runner
from personal_agent.obsidian.boundary import NOTE_SUFFIXES, Boundary, clean
from personal_agent.obsidian.surface import Call, Problem, parse
from personal_agent.parsing import loads_json
from personal_agent.security.redact import find_secrets
from personal_agent.security.sanitize import clipped, fenced, strip_invisible
from personal_agent.vault import note as md
from personal_agent.vault.index import OUTSIDE_ORIGINS, exclude_key

INSTALL_TTL_S = 15.0
LAUNCH_WAIT_S = 60.0
LAUNCH_POLL_S = 1.0
OUTSIDE_TAGS = frozenset({"clippings", "clipping"})
"""What Obsidian's Web Clipper tags a page with: the note holds words from the web."""
FOLDER_PATH = frozenset({"search", "search:context", "folder"})
"""Commands whose `path` is a folder, not a note."""
VAULT_WIDE = frozenset({"tags", "aliases", "properties", "tasks"})
"""Commands that look at the whole vault unless told to look at one note."""
GROUPED = frozenset({"tasks", "tag", "unresolved"})
"""Commands whose answer names a note on a line of its own and lists what is in it below."""
TOLD_NOT_FOUND = "No note called {name!r} that the assistant may open."

Status = Literal["ok", "warn", "fail"]
RunFn = Callable[..., Awaitable[runner.Output]]


@dataclass(frozen=True)
class Answer:
    """What the assistant is told.  告诉助手的内容。"""

    text: str
    error: bool = False
    outside: bool = False
    """It holds words that did not come from the owner's own hand."""


@dataclass(frozen=True)
class Finding:
    """One thing about the connection, for `pa obsidian` and the doctor.

    关于连接的一件事，给 `pa obsidian` 和 doctor 看。
    """

    name: str
    status: Status
    detail: str
    fix: str = ""


@dataclass
class _Plan:
    argv: list[str]
    targets: list[str]
    label: str
    json: bool = False


class _Stop(Exception):
    """A request that cannot be carried out; the message says why.  无法执行的请求；消息说明原因。"""


def _env_of(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    return os.environ if environ is None else environ


def _without(flags: tuple[str, ...], *names: str) -> tuple[str, ...]:
    return tuple(f for f in flags if f not in names)


class Connector:
    """One owner's Obsidian: the vault chosen in `[obsidian]`, reached through its command line.

    一位主人的 Obsidian：`[obsidian]` 里选的那个仓库，通过它的命令行来够到。
    """

    def __init__(
        self,
        config: ObsidianConfig,
        vault_config: VaultConfig | None = None,
        *,
        own_folder: Path | None = None,
        environ: Mapping[str, str] | None = None,
        system: str | None = None,
        home: Path | None = None,
        which: Callable[[str], str | None] | None = None,
        run: RunFn = runner.run,
        running: Callable[[], bool | None] | None = None,
        open_app: Callable[[Path | None], bool] | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.cfg = config
        self.environ = _env_of(environ)
        self.system = system
        self.home = home
        self._which = which
        self._run_process = run
        self._running = running or (lambda: locate.running(system))
        self._open_app = open_app or (lambda app: locate.open_app(app, system))
        self._sleep = sleep
        self._clock = clock
        self.root: Path | None = Path(config.vault) if config.vault else None
        self.exclude = tuple(vault_config.exclude) if vault_config is not None else ()
        self.read_only = frozenset(k for k in map(exclude_key, config.read_only) if k)
        self.boundary: Boundary | None = (
            Boundary(self.root, exclude=self.exclude, own=own_folder, now=clock)
            if self.root is not None
            else None
        )
        self._install: tuple[float, locate.Install] | None = None
        self._lock = asyncio.Lock()

    # ---- what there is ------------------------------------------------------------------------
    def install(self, *, fresh: bool = False) -> locate.Install:
        now = self._clock()
        if fresh or self._install is None or now - self._install[0] > INSTALL_TTL_S:
            found = locate.locate(
                self.cfg.command,
                self.system,
                home=self.home,
                env=self.environ,
                which=self._which,
            )
            self._install = (now, found)
        return self._install[1]

    def known_vault(self) -> locate.KnownVault | None:
        """Obsidian's own entry for the chosen folder.  Obsidian 自己对选定文件夹的那一条记录。"""
        if self.root is None:
            return None
        listed = self.install().registry.vaults
        for known in listed:
            if _same_folder(known.path, self.root):
                return known
        return None

    def unavailable(self) -> str | None:
        """Why the tool cannot be offered at all right now (nothing is started to find out).

        这个工具现在为什么根本不能提供（为了弄清楚不会启动任何东西）。
        """
        if not self.cfg.enabled:
            return "the Obsidian connector is switched off"
        if self.root is None:
            return "no Obsidian vault is chosen ([obsidian] vault)"
        if not self.root.is_dir():
            return "the Obsidian vault folder does not exist"
        if self.install().cli is None:
            return "Obsidian's command line is not on this computer"
        return None

    def findings(self) -> list[Finding]:
        """What is in place and what is missing, in words the owner can act on.

        什么已经就位、什么缺着，用主人能照着做的话说。
        """
        out: list[Finding] = []
        found = self.install(fresh=True)
        if found.app is None:
            out.append(
                Finding(
                    "obsidian",
                    "warn" if found.cli is None else "ok",
                    "the Obsidian app was not found where installers put it",
                    "Install it from https://obsidian.md",
                )
            )
        else:
            version = found.version or "version unknown"
            if found.new_enough is False:
                out.append(
                    Finding(
                        "obsidian",
                        "fail",
                        f"{version} is too old for the command line (it needs 1.12.7 or later)",
                        "Update Obsidian, then use its installer to update (Settings > General).",
                    )
                )
            else:
                out.append(Finding("obsidian", "ok", f"{version} ({found.app})"))
        out.append(self._cli_finding(found))
        out.extend(self._vault_findings(found))
        running = self._app_finding()
        if running is not None:
            out.append(running)
        return out

    def _cli_finding(self, found: locate.Install) -> Finding:
        if found.cli is None:
            return Finding(
                "command line",
                "fail",
                "not found",
                f"{locate.SETTINGS_HINT} (turn it on and follow the prompt), then run `pa obsidian status`.",
            )
        if not locate.is_obsidians_own(found.cli, self.system):
            return Finding(
                "command line",
                "fail",
                f"{found.cli} is not Obsidian's own program (another program shares the name)",
                "Set [obsidian] command to the one inside Obsidian.app, or fix the PATH.",
            )
        if found.registry.cli is False:
            return Finding(
                "command line",
                "warn",
                f"{found.cli}, but it is switched off in Obsidian",
                f"{locate.SETTINGS_HINT}: turn it on.",
            )
        return Finding("command line", "ok", str(found.cli))

    def _vault_findings(self, found: locate.Install) -> list[Finding]:
        if self.root is None:
            listed = ", ".join(v.name for v in found.registry.vaults) or "none listed"
            return [
                Finding(
                    "vault",
                    "warn",
                    f"not chosen yet (Obsidian knows: {listed})",
                    "Run: pa obsidian connect",
                )
            ]
        out: list[Finding] = []
        if not self.root.is_dir():
            out.append(
                Finding("vault", "fail", f"{self.root} does not exist", "Run: pa obsidian connect")
            )
        elif self.known_vault() is None:
            out.append(
                Finding(
                    "vault",
                    "warn",
                    f"{self.root} is not a vault Obsidian knows",
                    "In Obsidian: Manage vaults > Open folder as vault, then run `pa obsidian status`.",
                )
            )
        else:
            out.append(Finding("vault", "ok", f"{self.root.name} ({self.root})"))
        return out

    def _app_finding(self) -> Finding | None:
        state = self._running()
        if state is None:
            return None
        if state:
            return Finding("app", "ok", "Obsidian is open")
        if self.cfg.launch:
            return Finding("app", "ok", "Obsidian is not open (it is opened when needed)")
        return Finding(
            "app", "warn", "Obsidian is not open", "Open Obsidian to use the live commands."
        )

    # ---- a request ----------------------------------------------------------------------------
    def check(self, command: Any, params: Any = None, flags: Any = None) -> Call | Problem:
        """The request as the connector understands it, or why it cannot be made.

        连接器理解的这个请求，或者它为什么做不了。
        """
        return parse(command, params, flags, writes_allowed=self.cfg.write != "off")

    async def call(self, call: Call, *, tainted: bool = False) -> Answer:
        """Carry out a request that `check` accepted.  执行一个 `check` 接受了的请求。"""
        why = self.unavailable()
        if why is not None or self.boundary is None or self.root is None:
            return Answer(f"Error: {why or 'the Obsidian connector is not set up'}.", error=True)
        async with self._lock:
            try:
                plan = await self._plan(call, tainted)
                out = await self._run(plan.argv)
            except _Stop as stop:
                return Answer(f"Error: {stop}", error=True)
            except runner.TimedOut as exc:
                return Answer(
                    f"Error: {exc}. It may be showing a question in its window (about updating "
                    "links, for example): look at it, then ask again.",
                    error=True,
                )
            except runner.RunnerError as exc:
                return Answer(f"Error: {exc}.", error=True)
        return self._answer(call, plan, out)

    # ---- planning -----------------------------------------------------------------------------
    async def _plan(self, call: Call, tainted: bool) -> _Plan:
        assert self.boundary is not None
        params = dict(call.params)
        flags = call.flags
        name = call.command
        targets: list[str] = []
        label = name

        folders = ("folder", "path") if name in FOLDER_PATH else ("folder",)
        for key in folders:
            if key in params and params[key].strip():
                params[key] = self._folder(key, params[key])
            elif key in params:
                del params[key]

        if name == "create":
            rel = self._created(call, params)
            targets.append(rel)
            params["path"] = rel
            if tainted and "content" in params:
                params["content"] = _stamped(params["content"])
        elif name in ("daily:append", "daily:prepend"):
            targets.append(await self._daily())
        elif name == "task" and "ref" in params:
            targets.append(self._ref(params))
        elif call.targets_note and name not in FOLDER_PATH:
            noted, flags = await self._note(call, params, flags)
            if noted is not None:
                targets.append(noted)
                params.pop("file", None)
                params["path"] = noted
                label = f"{name} {noted}"
        if name == "move":
            targets.append(self._moved_to(params, targets[0] if targets else ""))
        elif name == "rename":
            self._renamed(params, targets[0] if targets else "")

        if call.writes:
            for rel in targets:
                self._allow(rel, call)
            for key in ("content", "value"):
                if key in params and find_secrets(params[key]):
                    raise _Stop(
                        "the text looks like it holds a secret (a key, token or password); "
                        "notes do not keep those."
                    )
        wants_json = params.get("format") == "json"
        argv = [name, *(f"{k}={v}" for k, v in params.items()), *flags]
        return _Plan(argv, targets, label, wants_json)

    def _folder(self, key: str, value: str) -> str:
        assert self.boundary is not None
        rel = clean(value.strip().rstrip("/"))
        if rel is None:
            raise _Stop(f"`{key}` is a folder inside the vault, such as Projects/2026.")
        why = self.boundary.folder_hidden(rel)
        if why:
            raise _Stop(f"that folder is not available to the assistant: {why}.")
        return rel

    def _allow(self, rel: str, call: Call) -> None:
        """Whether this command may change the note at `rel`; says why not if it may not.

        这条命令能不能改 `rel` 这条笔记；不能就说为什么。
        """
        assert self.boundary is not None
        if not call.writes:
            return
        if self.boundary.protects_from_command_line(rel):
            raise _Stop(
                "that note is in the assistant's own folder: write it with vault_write, "
                "which keeps a history and marks whose words a note holds."
            )
        key = exclude_key(rel)
        if any(key == f or key.startswith(f + "/") for f in self.read_only):
            raise _Stop(
                f"{rel} is in a folder the owner keeps read-only "
                "([obsidian] read_only): the assistant may read it, not change it."
            )

    def _created(self, call: Call, params: dict[str, str]) -> str:
        """Where a new note goes: always an explicit path, so Obsidian's own choice of folder for
        new notes cannot put it somewhere else.

        新笔记放在哪里：永远是明确的路径，这样 Obsidian 自己为新笔记选的文件夹，不会把它放到别处。
        """
        assert self.boundary is not None
        raw = params.pop("path", None) or params.pop("name", None)
        if not raw or not raw.strip():
            raise _Stop("`create` needs `path`: where the note goes, such as Projects/Plan.md.")
        rel = clean(raw)
        if rel is None:
            raise _Stop("`path` is a place inside the vault, such as Projects/Plan.md.")
        if not rel.lower().endswith(NOTE_SUFFIXES):
            rel += ".md"
        why = self.boundary.folder_hidden(rel)
        if why:
            raise _Stop(f"a note cannot go there: {why}.")
        if self.boundary.exists(rel):
            if "overwrite" not in call.flags:
                raise _Stop(
                    f"{rel} exists already: add to it with `append`, or use the `overwrite` "
                    "switch to replace it."
                )
            self._visible(rel, name_given=True)
        return rel

    async def _note(
        self, call: Call, params: dict[str, str], flags: tuple[str, ...]
    ) -> tuple[str | None, tuple[str, ...]]:
        """The note a command works on, checked. None when it looks at the whole vault.

        一条命令要处理的那条笔记，检查过的。它看整个仓库时是 None。
        """
        assert self.boundary is not None
        if "path" in params:
            rel = clean(params["path"])
            if rel is None:
                raise _Stop("`path` is a place inside the vault, such as Notes/Recipe.md.")
            self._visible(rel, name_given=True)
            return rel, flags
        if "file" in params:
            found = self.boundary.resolve(params["file"])
            usable = [f for f in found if self.boundary.hidden(f) is None]
            if not usable:
                raise _Stop(TOLD_NOT_FOUND.format(name=params["file"]))
            if len(usable) > 1:
                shown = ", ".join(usable[:4]) + (" ..." if len(usable) > 4 else "")
                raise _Stop(f"several notes are called that ({shown}); say which with `path`.")
            return usable[0], flags
        if "daily" in flags and call.command in ("tasks", "task"):
            rel = await self._daily()
            return rel, _without(flags, "daily")
        active = "active" in flags
        if active or (call.targets_note and call.command not in VAULT_WIDE):
            rel = await self._active()
            return rel, _without(flags, "active")
        return None, flags

    def _visible(self, rel: str, *, name_given: bool = False) -> None:
        assert self.boundary is not None
        why = self.boundary.hidden(rel)
        if why:
            if name_given:
                raise _Stop(f"that note is not available to the assistant: {why}.")
            raise _Stop(
                f"the note that is open in Obsidian is not available to the assistant: {why}."
            )

    async def _active(self) -> str:
        out = await self._run(["file"])
        if out.failed:
            raise _Stop(
                "no note is open in Obsidian; give `file` (a note's name) or `path`."
                if "active file" in out.text.lower()
                else out.problem
            )
        found = re.search(r"^path\s+(.+)$", out.text, re.M)
        rel = clean(found.group(1)) if found else None
        if rel is None:
            raise _Stop("Obsidian did not say which note is open; give `file` or `path`.")
        self._visible(rel)
        return rel

    async def _daily(self) -> str:
        out = await self._run(["daily:path"])
        rel = (
            clean(out.text.strip().splitlines()[0]) if out.text.strip() and not out.failed else None
        )
        if rel is None:
            raise _Stop("Obsidian did not say where the daily note is.")
        self._visible(rel)
        return rel

    def _ref(self, params: dict[str, str]) -> str:
        assert self.boundary is not None
        ref = params["ref"]
        where, _, line = ref.rpartition(":")
        if not where or not line.isdigit():
            raise _Stop("`ref` is a note and a line, such as Recipe.md:8.")
        rel = self._by_name(where)
        params["ref"] = f"{rel}:{line}"
        return rel

    def _by_name(self, name: str) -> str:
        assert self.boundary is not None
        usable = [f for f in self.boundary.resolve(name) if self.boundary.hidden(f) is None]
        if len(usable) != 1:
            raise _Stop(
                TOLD_NOT_FOUND.format(name=name)
                if not usable
                else "several notes are called that; say which with `path`."
            )
        return usable[0]

    def _moved_to(self, params: dict[str, str], source: str) -> str:
        assert self.boundary is not None
        target = params["to"].strip()
        folder_only = target.endswith("/") or not target.lower().endswith(NOTE_SUFFIXES)
        rel = clean(target.rstrip("/"))
        if rel is None:
            raise _Stop("`to` is a folder or a path inside the vault.")
        destination = f"{rel}/{source.rsplit('/', 1)[-1]}" if folder_only and source else rel
        why = self.boundary.folder_hidden(destination)
        if why:
            raise _Stop(f"a note cannot go there: {why}.")
        params["to"] = rel + ("/" if folder_only else "")
        return destination

    def _renamed(self, params: dict[str, str], source: str) -> None:
        if "/" in params["name"] or "\\" in params["name"]:
            raise _Stop("`name` is a file name without folders; use `move` to change the folder.")
        if source:
            self._visible(source)

    # ---- running ------------------------------------------------------------------------------
    def _program(self) -> Path:
        found = self.install().cli
        if found is None:
            raise _Stop("Obsidian's command line was not found on this computer")
        if not locate.is_obsidians_own(found, self.system):
            raise _Stop(f"{found} is not Obsidian's own command line")
        return found

    def _vault_ref(self) -> str:
        known = self.known_vault()
        if known is None:
            raise _Stop(
                f"Obsidian does not list {self.root} as a vault; open that folder as a vault in "
                "Obsidian (Manage vaults > Open folder as vault)"
            )
        return known.id

    async def _once(self, argv: list[str]) -> runner.Output:
        assert self.root is not None
        program = self._program()
        return await self._run_process(
            program,
            [f"vault={self._vault_ref()}", *argv],
            cwd=self.root,
            timeout_s=self.cfg.timeout_s,
            max_bytes=self.cfg.max_output_chars * 4 + 65_536,
            source=self.environ,
        )

    async def _run(self, argv: list[str]) -> runner.Output:
        out = await self._once(argv)
        if not out.not_running:
            return out
        if not self.cfg.launch:
            raise _Stop(
                "Obsidian is not open. Open it and ask again (or set [obsidian] launch = true "
                "and the assistant opens it)"
            )
        if not self._open_app(self.install().app):
            raise _Stop("Obsidian could not be opened")
        deadline = self._clock() + LAUNCH_WAIT_S
        while self._clock() < deadline:
            await self._sleep(LAUNCH_POLL_S)
            out = await self._once(argv)
            if not out.not_running:
                return out
        raise _Stop(f"Obsidian was opened but did not answer within {LAUNCH_WAIT_S:g} seconds")

    # ---- answering ----------------------------------------------------------------------------
    def _answer(self, call: Call, plan: _Plan, out: runner.Output) -> Answer:
        assert self.boundary is not None
        if out.failed:
            return Answer(f"Error: Obsidian said: {out.problem}", error=True)
        text = strip_invisible(out.text).rstrip()
        left_out = 0
        if call.spec.listing and text:
            if plan.json:
                text, left_out = self._filter_json(text)
            else:
                text, left_out = self.boundary.filter_text(text, grouped=call.command in GROUPED)
        outside = False
        if call.command in ("read", "random:read") and text:
            outside = self._outside(plan.targets[0] if plan.targets else "", text)
        if call.writes:
            where = plan.targets[0] if plan.targets else ""
            text = f"Done: {call.command} {where}".rstrip() + (f". {text}" if text else ".")
        elif not text:
            text = "(no answer)"
        text = clipped(text, self.cfg.max_output_chars)
        body = text if call.writes else fenced("obsidian", text)
        if left_out:
            # The connector's own remark stands outside the fence: it is not Obsidian's text
            # 连接器自己的说明放在围栏外面：它不是 Obsidian 的文字
            body += f"\n({left_out} line(s) about notes the assistant may not see were left out.)"
        return Answer(body, outside=outside)

    def _filter_json(self, text: str) -> tuple[str, int]:
        assert self.boundary is not None
        try:
            value = loads_json(text)
        except ValueError:
            return self.boundary.filter_text(text)
        import json

        kept, dropped = self.boundary.filter_json(value)
        return json.dumps(kept, ensure_ascii=False), dropped

    def _outside(self, rel: str, text: str) -> bool:
        """Whether a note holds words from outside: it says so itself (`origin`), or it is a page
        the Web Clipper saved (tagged `clippings`).

        一条笔记里是否有外部的话：它自己这么说（`origin`），或者它是 Web Clipper 存下来的网页（标了
        `clippings`）。
        """
        parsed = md.parse(text)
        origin = parsed.front.get("origin")
        if isinstance(origin, str) and origin.strip().casefold() in OUTSIDE_ORIGINS:
            return True
        tags = {t.casefold().lstrip("#") for t in md.tags_of(parsed)}
        return bool(tags & OUTSIDE_TAGS)


def _same_folder(a: Path, b: Path) -> bool:
    try:
        return a.resolve() == b.resolve()
    except OSError:
        return a == b


def _stamped(content: str) -> str:
    """A new note's text with `origin: tainted` in its properties: the run had read outside words.
    `content` is already in the command line's form (line breaks written as `\\n`).

    一条新笔记的文本，属性里带上 `origin: tainted`：这次运行读过外部的话。`content` 已经是命令行
    要的形式（换行写成 `\\n`）。
    """
    if content.startswith("---\\n"):
        return "---\\norigin: tainted\\n" + content[len("---\\n") :]
    return "---\\norigin: tainted\\n---\\n" + content
