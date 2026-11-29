"""Finding Obsidian on this computer: the app, its command line, and the vaults it knows.

Obsidian keeps one small file of its own (`obsidian.json`) that lists every vault it has opened and
whether the command line is switched on. The command line is a program that ships inside the app
(`obsidian-cli`); turning it on in Obsidian's settings links it into a folder on the PATH. Nothing
here starts Obsidian: this only looks.

Each lookup takes the platform, the home folder and the environment as arguments, so the answer
for another system can be tested here.

在这台电脑上找到 Obsidian：应用本身、它的命令行，以及它认识的所有仓库。

Obsidian 自己有一个小文件（`obsidian.json`），列着它打开过的每个仓库，以及命令行有没有打开。命令行是
随应用一起带来的一个程序（`obsidian-cli`）；在 Obsidian 设置里打开它，就会把它链接到 PATH 上的一个文件
夹。这里没有任何东西会启动 Obsidian：只是看一看。

每个查找都把平台、主目录和环境变量当作参数，这样别的系统的答案也能在这里测试。
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from personal_agent.parsing import loads_json

MIN_VERSION = (1, 12, 7)
"""The first installer that has the command line."""
SETTINGS_HINT = "In Obsidian: Settings > General > Command line interface"
PS_TIMEOUT_S = 3.0
SYSTEM_APPS: dict[str, tuple[Path, ...]] = {
    "darwin": (Path("/Applications/Obsidian.app"),),
    "linux": (
        Path("/opt/Obsidian/obsidian"),
        Path("/usr/bin/obsidian"),
        Path("/opt/obsidian/obsidian"),
    ),
}
"""Where the installers put the app for every user (tests point this elsewhere)."""
SYSTEM_LINKS: dict[str, tuple[Path, ...]] = {"darwin": (Path("/usr/local/bin/obsidian"),)}
"""Where Obsidian's own "register the command line" step puts its link."""


@dataclass(frozen=True)
class KnownVault:
    """A vault Obsidian has opened, as it lists it.  Obsidian 打开过的一个仓库，按它的列法。"""

    id: str
    path: Path
    open: bool = False

    @property
    def name(self) -> str:
        return self.path.name


@dataclass(frozen=True)
class Registry:
    """What Obsidian's own file says.  Obsidian 自己的文件里写了什么。"""

    file: Path | None = None
    vaults: tuple[KnownVault, ...] = ()
    cli: bool | None = None
    """Whether the command line is switched on in Obsidian; None when there is no file to say."""


@dataclass(frozen=True)
class Install:
    """Everything found about Obsidian on this computer.  在这台电脑上找到的关于 Obsidian 的一切。"""

    app: Path | None
    version: str
    cli: Path | None
    registry: Registry

    @property
    def installed(self) -> bool:
        return self.app is not None or self.cli is not None

    @property
    def new_enough(self) -> bool | None:
        """Whether the installer has the command line; None when the version is unknown."""
        parsed = parse_version(self.version)
        return None if parsed is None else parsed >= MIN_VERSION


def parse_version(text: str) -> tuple[int, int, int] | None:
    match = re.match(r"\s*v?(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def _home(home: Path | None) -> Path:
    return home if home is not None else Path.home()


def config_dir(
    system: str | None = None, *, home: Path | None = None, env: Mapping[str, str]
) -> Path:
    """Where Obsidian keeps its own settings on this system.

    Obsidian 在这个系统上把它自己的设置放在哪里。
    """
    system = system or sys.platform
    base = _home(home)
    if system == "darwin":
        return base / "Library" / "Application Support" / "obsidian"
    if system == "win32":
        roaming = env.get("APPDATA")
        return (Path(roaming) if roaming else base / "AppData" / "Roaming") / "obsidian"
    configured = env.get("XDG_CONFIG_HOME")
    return (Path(configured) if configured else base / ".config") / "obsidian"


def read_registry(file: Path) -> Registry:
    """Obsidian's list of vaults, and the command line setting. A missing or damaged file is an
    empty answer, not an error.

    Obsidian 的仓库列表，和命令行的设置。文件缺失或损坏，得到的是一个空答案，而不是错误。
    """
    try:
        data = loads_json(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Registry(file=None)
    if not isinstance(data, dict):
        return Registry(file=None)
    vaults: list[KnownVault] = []
    listed = data.get("vaults")
    if isinstance(listed, dict):
        for key, value in listed.items():
            if not isinstance(value, dict):
                continue
            raw = value.get("path")
            if isinstance(raw, str) and raw:
                vaults.append(KnownVault(str(key), Path(raw), bool(value.get("open", False))))
    cli = data.get("cli")
    return Registry(
        file=file,
        vaults=tuple(sorted(vaults, key=lambda v: (v.name.casefold(), v.id))),
        cli=cli if isinstance(cli, bool) else None,
    )


def find_app(
    system: str | None = None, *, home: Path | None = None, env: Mapping[str, str]
) -> Path | None:
    """The Obsidian application, in the places the installers put it.

    Obsidian 应用，在安装程序放它的那些位置。
    """
    system = system or sys.platform
    base = _home(home)
    candidates: list[Path] = []
    if system == "darwin":
        candidates = [*SYSTEM_APPS["darwin"], base / "Applications" / "Obsidian.app"]
    elif system == "win32":
        local = env.get("LOCALAPPDATA")
        root = Path(local) if local else base / "AppData" / "Local"
        candidates = [
            root / "Programs" / "Obsidian" / "Obsidian.exe",
            root / "Obsidian" / "Obsidian.exe",
        ]
    else:
        candidates = list(SYSTEM_APPS["linux"])
    return next((p for p in candidates if p.exists()), None)


def app_version(app: Path | None, system: str | None = None) -> str:
    """The installer's version, when the app says so without being run.

    安装程序的版本，在应用不用运行就能说出来的时候。
    """
    system = system or sys.platform
    if app is None or system != "darwin":
        return ""
    try:
        with (app / "Contents" / "Info.plist").open("rb") as handle:
            info = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, ValueError):
        return ""
    value = info.get("CFBundleShortVersionString") or info.get("CFBundleVersion") or ""
    return value if isinstance(value, str) else ""


def cli_candidates(
    configured: str | None,
    system: str,
    *,
    home: Path | None,
    env: Mapping[str, str],
    app: Path | None,
    which: Callable[[str], str | None],
) -> list[Path]:
    """Where the command line may be, best first: the owner's choice, the PATH, the places
    Obsidian links it to, and the copy inside the app.

    命令行可能在哪里，最好的在前：主人的选择、PATH、Obsidian 链接它的位置，以及应用里面的那一份。
    """
    base = _home(home)
    found: list[Path] = []
    if configured:
        found.append(Path(configured).expanduser())
    for name in ("obsidian", "Obsidian.com") if system == "win32" else ("obsidian",):
        on_path = which(name)
        if on_path:
            found.append(Path(on_path))
    if system == "darwin":
        found.extend(SYSTEM_LINKS["darwin"])
        if app is not None:
            found.append(app / "Contents" / "MacOS" / "obsidian-cli")
    elif system == "win32":
        if app is not None:
            found.append(app.parent / "Obsidian.com")
    else:
        found.append(base / ".local" / "bin" / "obsidian")
    return found


def _is_program(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def find_cli(
    configured: str | None = None,
    system: str | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    app: Path | None = None,
    which: Callable[[str], str | None] | None = None,
) -> Path | None:
    """The first of the candidate programs that exists and can be run.

    候选程序里第一个存在、并且能运行的。
    """
    environ = os.environ if env is None else env
    lookup = which or (lambda name: shutil.which(name, path=environ.get("PATH")))
    for path in cli_candidates(
        configured, system or sys.platform, home=home, env=environ, app=app, which=lookup
    ):
        if _is_program(path):
            return path
    return None


def is_obsidians_own(program: Path, system: str | None = None) -> bool:
    """Whether a program is Obsidian's own command line rather than something that shares the
    name (there is an unrelated package called `obsidian-cli`). Where it can be told from the
    path it is; elsewhere the first command's answer is the proof.

    一个程序是不是 Obsidian 自己的命令行，而不是恰好同名的东西（有一个不相干的包也叫
    `obsidian-cli`）。能从路径看出来的就看路径；别处，以第一条命令的回答为证。
    """
    system = system or sys.platform
    try:
        real = program.resolve()
    except OSError:
        return False
    if system == "darwin":
        return real.name == "obsidian-cli" and any(p.name == "Obsidian.app" for p in real.parents)
    if system == "win32":
        return real.name.lower() in {"obsidian.com", "obsidian.exe"}
    return real.name.lower().startswith("obsidian") and "node_modules" not in real.parts


def locate(
    configured: str | None = None,
    system: str | None = None,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
) -> Install:
    """Look for Obsidian, its command line and its list of vaults.

    找 Obsidian、它的命令行，和它的仓库列表。
    """
    system = system or sys.platform
    environ = os.environ if env is None else env
    app = find_app(system, home=home, env=environ)
    return Install(
        app=app,
        version=app_version(app, system),
        cli=find_cli(configured, system, home=home, env=environ, app=app, which=which),
        registry=read_registry(config_dir(system, home=home, env=environ) / "obsidian.json"),
    )


# ---- is it running ----------------------------------------------------------------------------
# ---- 它在运行吗 ----
def running(system: str | None = None, *, run: Callable[..., Any] = subprocess.run) -> bool | None:
    """Whether Obsidian is open right now; None when that cannot be told. With the app closed the
    command line only says so and stops; it does not open the app.

    Obsidian 现在是不是开着；无从判断时是 None。应用关着时，命令行只是说一声就结束；它不会去打开应用。
    """
    system = system or sys.platform
    if system == "win32":
        command = ["tasklist", "/FI", "IMAGENAME eq Obsidian.exe", "/NH"]
    elif system == "darwin":
        command = ["pgrep", "-x", "Obsidian"]
    else:
        command = ["pgrep", "-x", "obsidian"]
    try:
        done = run(command, capture_output=True, text=True, timeout=PS_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if system == "win32":
        return "obsidian.exe" in str(done.stdout).casefold()
    if done.returncode == 0:
        return True
    return False if done.returncode == 1 else None


def open_app(app: Path | None, system: str | None = None) -> bool:
    """Start Obsidian without bringing it to the front. The command line does not do this by
    itself when the app is closed. True when the system accepted the request (the app may still
    be starting).

    启动 Obsidian，但不把它带到最前面。应用关着的时候，命令行不会自己做这件事。系统接受了请求就是
    True（应用可能还在启动）。
    """
    system = system or sys.platform
    try:
        if system == "darwin":
            done = subprocess.run(
                ["open", "-g", "-a", str(app) if app is not None else "Obsidian"],
                capture_output=True,
                timeout=PS_TIMEOUT_S * 3,
                check=False,
            )
            return done.returncode == 0
        if app is None:
            return False
        subprocess.Popen(
            [str(app)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=system != "win32",
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def vault_named(install: Install, wanted: str) -> KnownVault | None:
    """A vault by its folder name, its id or its full path.

    按文件夹名、id 或完整路径找一个仓库。
    """
    text = wanted.strip()
    if not text:
        return None
    expanded = Path(text).expanduser()
    for known in install.registry.vaults:
        if known.id == text or known.path == expanded or known.name == text:
            return known
    folded = text.casefold()
    return next((v for v in install.registry.vaults if v.name.casefold() == folded), None)
