"""A stand-in for Obsidian: an installation on disk, a vault with some notes, and a command line
that answers from a script. Shared by the tests of the Obsidian connector.

Obsidian 的替身：磁盘上的一份安装、一个有几条笔记的仓库，和一个照剧本回答的命令行。给测试 Obsidian
连接器的各个测试共用。
"""

from __future__ import annotations

import asyncio
import json
import plistlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from personal_agent.config import ObsidianConfig, VaultConfig
from personal_agent.obsidian import locate, runner
from personal_agent.obsidian.connector import Connector

VAULT_ID = "abc123"

NOTES = {
    "Notes/Recipe.md": "# Recipe\nMix well.\n",
    "Notes/Plan.md": "---\ntags: [work]\n---\n# Plan\n- [ ] ship\n",
    "Notes/Secret.md": "---\nprivate: true\n---\nnobody reads this\n",
    "Notes/FromAgent.md": "---\norigin: agent\n---\nan agent wrote this\n",
    "Notes/board.canvas": "{}",
    "Clippings/Page.md": "---\ntags:\n  - clippings\n---\nA web page.\n",
    "Archive/Old.md": "# Old\nhistory\n",
    "Daily/2026-11-29.md": "# Today\n",
    "私人/Diary.md": "diary",
    "栖序/wiki/Own.md": "---\norigin: assistant\n---\nown note\n",
    "栖序/wiki/board.canvas": "{}",
    "Top.md": "# Top\n",
}


@dataclass
class Asked:
    argv: list[str]
    cwd: Path
    timeout_s: float
    max_bytes: int
    source: dict[str, str]


@dataclass
class Cli:
    """Answers by the command (the word after `vault=...`). An answer is text (what is printed,
    exit 0), an `Output`, an exception to raise, or a function of the arguments returning one of
    those. Everything it was asked is kept in `asked`.

    按命令（`vault=...` 后面那个词）回答。回答可以是文字（打印的内容，退出 0）、一个 `Output`、一个要
    抛出的异常，或者一个以参数为输入、返回上面这些之一的函数。被问过的一切都存在 `asked` 里。
    """

    answers: dict[str, Any] = field(default_factory=dict)
    asked: list[Asked] = field(default_factory=list)
    running_now: int = 0
    most_at_once: int = 0

    def say(self, command: str, answer: Any) -> None:
        self.answers[command] = answer

    @property
    def commands(self) -> list[str]:
        return [a.argv[1] for a in self.asked if len(a.argv) > 1]

    def last(self, command: str) -> list[str]:
        """The arguments of the last request for `command`, without the `vault=` one.

        最后一次对 `command` 的请求的参数，不含 `vault=` 那个。
        """
        found = [a.argv[1:] for a in self.asked if len(a.argv) > 1 and a.argv[1] == command]
        assert found, f"{command} was never asked: {self.commands}"
        return found[-1]

    async def __call__(
        self,
        program: Path,
        arguments: list[str],
        *,
        cwd: Path,
        timeout_s: float,
        max_bytes: int,
        source: dict[str, str],
    ) -> runner.Output:
        self.asked.append(Asked(list(arguments), cwd, timeout_s, max_bytes, dict(source)))
        self.running_now += 1
        self.most_at_once = max(self.most_at_once, self.running_now)
        try:
            await asyncio.sleep(0)
            command = arguments[1] if len(arguments) > 1 else ""
            answer = self.answers.get(command, "")
            while callable(answer):
                answer = answer(arguments[1:])
            if isinstance(answer, BaseException):
                raise answer
            if isinstance(answer, runner.Output):
                return answer
            return runner.Output(str(answer), 0)
        finally:
            self.running_now -= 1


def sent(cli: Cli, command: str) -> tuple[dict[str, str], list[str]]:
    """What was asked for `command`, as (parameters, switches): the order of the words is not part
    of what the connector promises.

    对 `command` 问了什么，以（参数，开关）的形式：词的先后顺序不是连接器承诺的内容。
    """
    arguments = cli.last(command)[1:]
    params = dict(a.split("=", 1) for a in arguments if "=" in a)
    return params, [a for a in arguments if "=" not in a]


def failure(text: str, code: int = 0) -> runner.Output:
    return runner.Output(text, code)


def closed() -> runner.Output:
    return runner.Output(
        "Unable to find Obsidian. Please make sure Obsidian is running and try again.", 1
    )


@dataclass
class World:
    """An Obsidian installation and a vault, on disk.  磁盘上的一份 Obsidian 安装和一个仓库。"""

    home: Path
    root: Path
    app: Path
    program: Path
    registry: Path
    cli: Cli
    config: ObsidianConfig
    vault_config: VaultConfig
    clock_now: list[float] = field(default_factory=lambda: [0.0])
    opened: list[Path | None] = field(default_factory=list)
    slept: list[float] = field(default_factory=list)
    is_running: bool | None = True
    open_works: bool = True
    opens_after: int = 0
    """How many polls go by before Obsidian answers after it was opened (the CLI is scripted
    by the test; this only counts)."""

    def connector(self, **changes: Any) -> Connector:
        config = self.config.model_copy(update=changes.pop("config", {}))
        kwargs: dict[str, Any] = {
            "own_folder": self.root / "栖序",
            "environ": {"PATH": "/usr/bin", "OPENAI_API_KEY": "sk-secret"},
            "system": "darwin",
            "home": self.home,
            "which": lambda name: None,
            "run": self.cli,
            "running": lambda: self.is_running,
            "open_app": self._open,
            "sleep": self._sleep,
            "clock": lambda: self.clock_now[0],
        }
        kwargs.update(changes)
        return Connector(config, self.vault_config, **kwargs)

    def _open(self, app: Path | None) -> bool:
        self.opened.append(app)
        return self.open_works

    async def _sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.clock_now[0] += seconds

    def register(self, vaults: dict[str, str] | None = None, *, cli: bool | None = True) -> None:
        listed = vaults if vaults is not None else {VAULT_ID: str(self.root)}
        data: dict[str, Any] = {"vaults": {k: {"path": v} for k, v in listed.items()}}
        if cli is not None:
            data["cli"] = cli
        self.registry.write_text(json.dumps(data), encoding="utf-8")

    def version(self, text: str) -> None:
        (self.app / "Contents" / "Info.plist").write_bytes(
            plistlib.dumps({"CFBundleShortVersionString": text})
        )


def write_notes(root: Path, notes: dict[str, str] | None = None) -> None:
    for rel, text in (notes if notes is not None else NOTES).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def world(tmp_path: Path, *, notes: dict[str, str] | None = None, **config: Any) -> World:
    """The installation as the macOS installer leaves it, and a registered vault with notes.

    macOS 安装程序留下的那份安装，加上一个登记过的、有笔记的仓库。
    """
    home = tmp_path / "home"
    app = home / "Applications" / "Obsidian.app"
    program = app / "Contents" / "MacOS" / "obsidian-cli"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    program.chmod(0o755)
    (app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": "1.15.0"})
    )
    support = locate.config_dir("darwin", home=home, env={})
    support.mkdir(parents=True)
    root = tmp_path / "Vault"
    root.mkdir()
    write_notes(root, notes)
    settings: dict[str, Any] = {
        "enabled": True,
        "vault": str(root),
        "command": str(program),
        "read_only": ["Archive"],
    }
    settings.update(config)
    built = World(
        home=home,
        root=root,
        app=app,
        program=program,
        registry=support / "obsidian.json",
        cli=Cli(),
        config=ObsidianConfig(**settings),
        vault_config=VaultConfig(exclude=["私人"]),
    )
    built.register()
    return built


def on_this_machine(monkeypatch: Any, built: World, *, running: bool | None = True) -> None:
    """Make every look at "this computer" (the code that finds Obsidian, and asks whether it is
    open) see the made-up installation instead.

    让每一次“看这台电脑”（找到 Obsidian、问它开着没有的代码），都看到那份虚构的安装。
    """
    real = locate.locate

    def find(configured: str | None = None, system: str | None = None, **kw: Any) -> locate.Install:
        return real(configured, "darwin", home=built.home, env={"PATH": ""}, which=lambda n: None)

    monkeypatch.setattr(locate, "locate", find)
    monkeypatch.setattr(locate, "running", lambda system=None, **kw: running)
