"""`pa obsidian`: connect the assistant to your Obsidian vault.

Obsidian's way of working with agents is its own command line plus a set of official skills
(https://github.com/obsidianmd/obsidian-skills). `connect` finds the Obsidian on this computer,
asks which vault, writes the settings, and installs the skills. `status` says what is in place
and what is missing. The separate cloud subcommands work with hosted or remote Markdown.

`pa obsidian`：把助手连到你的 Obsidian 仓库。

Obsidian 与 agent 配合的方式，是它自己的命令行，加一组官方技能
（https://github.com/obsidianmd/obsidian-skills）。`connect` 找到这台电脑上的 Obsidian，问用哪个仓库，
写下设置，装好技能。`status` 检查桌面连接。独立的 `cloud` 子命令按来源访问服务器或远端笔记。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

import typer
from rich.markup import escape

from personal_agent.commands import obsidian_cloud
from personal_agent.commands.common import USAGE, fail, home, say
from personal_agent.config import Config, ConfigError, load_config
from personal_agent.config_edit import ConfigEditError, set_section

if TYPE_CHECKING:
    from personal_agent.obsidian.connector import Connector
    from personal_agent.obsidian.locate import Install, KnownVault
    from personal_agent.paths import Paths

app = typer.Typer(
    help="Obsidian desktop, hosted Markdown and remote notes.",
    invoke_without_command=True,
)
app.add_typer(obsidian_cloud.app, name="cloud")

DEFAULT_FOLDER = "栖序"
MARKS = {"ok": "[green]ok[/green]  ", "warn": "[yellow]warn[/yellow]", "fail": "[red]FAIL[/red]"}
Yes = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]


def _config(paths: Paths) -> Config:
    try:
        return load_config(paths)
    except ConfigError as exc:
        fail(str(exc), code=USAGE)


def _own_folder(paths: Paths, cfg: Config) -> Path:
    return Path(cfg.vault.path) if cfg.vault.path else paths.vault_dir


def _connector(paths: Paths, cfg: Config) -> Connector:
    from personal_agent.obsidian.connector import Connector

    own = _own_folder(paths, cfg) if cfg.vault.enabled else None
    return Connector(cfg.obsidian, cfg.vault, own_folder=own)


def _skills_line(paths: Paths) -> str:
    from personal_agent.obsidian import skills

    names = skills.present(paths)
    if not names:
        return "none yet (`pa obsidian connect` installs them)"
    commit = skills.commit_installed(paths)
    return f"{', '.join(names)}  (official, {commit[:7] or 'unknown version'})"


@app.callback()
def _bare(ctx: typer.Context) -> None:
    """Obsidian: the command line and official skills, for your vault."""
    if ctx.invoked_subcommand is None:
        _show()


@app.command("status")
def status() -> None:
    """What is in place and what is missing (the same as `pa obsidian`)."""
    _show()


def _show() -> None:
    paths = home()
    cfg = _config(paths)
    connector = _connector(paths, cfg)
    obs = cfg.obsidian
    say(f"connector  {'on' if obs.enabled else 'off'}")
    for finding in connector.findings():
        say(f"{MARKS[finding.status]} {finding.name}: {escape(finding.detail)}")
        if finding.fix and finding.status != "ok":
            say(f"       [dim]-> {escape(finding.fix)}[/dim]")
    say(f"skills     {escape(_skills_line(paths))}")
    if connector.root is not None and connector.boundary is not None:
        own = connector.boundary.own
        if own:
            say(f"notes      the assistant keeps its own notes in {escape(own)}/ inside the vault")
        elif cfg.vault.enabled:
            say(
                f"notes      the assistant's own notes are in {escape(str(_own_folder(paths, cfg)))}, "
                "outside the vault"
            )
        if (connector.root / "AGENTS.md").is_file():
            say(
                "rules      the vault has an AGENTS.md: the assistant reads it before it works there"
            )
    settings = [f"write {obs.write}", f"launch {'yes' if obs.launch else 'no'}"]
    if obs.read_only:
        settings.append("read-only " + ", ".join(obs.read_only))
    if cfg.vault.exclude:
        settings.append("private " + ", ".join(cfg.vault.exclude))
    say(f"settings   {escape('; '.join(settings))}")
    if not obs.enabled:
        say("[dim]Run `pa obsidian connect` to set it up.[/dim]")


def _choose(install: Install, cfg: Config, wanted: str | None) -> tuple[Path, KnownVault | None]:
    """The vault to use: the one asked for, the one already chosen, or the only one there is.

    要用的仓库：被点名的、已经选定的，或者仅有的那一个。
    """
    from personal_agent.obsidian.locate import vault_named

    if wanted:
        known = vault_named(install, wanted)
        if known is not None:
            return known.path, known
        guess = Path(wanted).expanduser()
        if guess.is_absolute() and guess.is_dir():
            return guess, None
        listed = ", ".join(v.name for v in install.registry.vaults) or "none"
        fail(f"Obsidian does not know a vault called {wanted!r} (it knows: {listed}).", code=USAGE)
    if cfg.obsidian.vault:
        path = Path(cfg.obsidian.vault)
        return path, vault_named(install, str(path))
    vaults = install.registry.vaults
    if len(vaults) == 1:
        return vaults[0].path, vaults[0]
    if not vaults:
        fail(
            "Obsidian has no vault yet.",
            "Open or create one in Obsidian first (Manage vaults), then run this again.",
            code=USAGE,
        )
    names = "\n".join(f"  {v.name}  {v.path}" for v in vaults)
    fail(f"Obsidian has several vaults; say which with --vault:\n{names}", code=USAGE)


def _folder_name(folder: str) -> str:
    name = folder.strip().strip("/")
    if not name or "/" in name or "\\" in name or name.startswith(".") or ".." in name:
        fail("--folder is one folder name, such as 栖序.", code=USAGE)
    return name


def _writable_config(paths: Paths) -> Path:
    """The config file, made from the default one when there is none yet.

    配置文件；还没有时，用默认的那份来做。
    """
    from personal_agent.config import DEFAULT_CONFIG_TOML

    if not paths.config_file.exists():
        paths.home.mkdir(parents=True, exist_ok=True)
        paths.config_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
        paths.config_file.chmod(0o600)
    return paths.config_file


@app.command("connect")
def connect(
    vault: Annotated[
        str | None,
        typer.Option("--vault", "-v", help="The vault: its name, or its full folder."),
    ] = None,
    folder: Annotated[
        str | None,
        typer.Option(
            "--folder",
            help=f"Where the assistant keeps its own notes inside the vault (default {DEFAULT_FOLDER}).",
        ),
    ] = None,
    no_folder: Annotated[
        bool, typer.Option("--no-folder", help="Leave where the assistant keeps its notes alone.")
    ] = False,
    skills: Annotated[
        str, typer.Option("--skills", help="Which official skills: core, all or none.")
    ] = "core",
    update: Annotated[
        bool, typer.Option("--update", help="Replace skills installed earlier by the pinned ones.")
    ] = False,
    write: Annotated[
        str | None,
        typer.Option("--write", help='"ask": changes wait for your yes; "off": look only.'),
    ] = None,
    read_only: Annotated[
        list[str] | None,
        typer.Option("--read-only", help="A folder in the vault to read but never change."),
    ] = None,
    launch: Annotated[
        bool | None,
        typer.Option(
            "--launch/--no-launch", help="Let the assistant open Obsidian when it is closed."
        ),
    ] = None,
    yes: Yes = False,
) -> None:
    """Find Obsidian, choose the vault, write the settings and install the official skills."""
    from personal_agent.obsidian import locate
    from personal_agent.obsidian import skills as official

    if skills not in ("core", "all", "none"):
        fail("--skills is core, all or none.", code=USAGE)
    if write not in (None, "ask", "off"):
        fail('--write is "ask" or "off".', code=USAGE)
    paths = home()
    cfg = _config(paths)
    install = locate.locate(cfg.obsidian.command)
    if install.cli is None:
        fail(
            "Obsidian's command line was not found on this computer.",
            f"{locate.SETTINGS_HINT} (turn it on and follow the prompt), then run this again.",
        )
    if install.new_enough is False:
        fail(
            f"Obsidian {install.version} is too old for the command line (1.12.7 or later).",
            "Update Obsidian and its installer, then run this again.",
        )
    chosen, known = _choose(install, cfg, vault)
    if not chosen.is_dir():
        fail(f"{chosen} is not a folder.", code=USAGE)

    values: dict[str, object] = {"enabled": True, "vault": str(chosen)}
    if write is not None:
        values["write"] = write
    if launch is not None:
        values["launch"] = launch
    if read_only:
        values["read_only"] = sorted({*cfg.obsidian.read_only, *(r.strip("/") for r in read_only)})
    own_path: Path | None = None
    if not no_folder and (folder is not None or not cfg.vault.path):
        own_path = chosen / _folder_name(DEFAULT_FOLDER if folder is None else folder)

    say(
        f"Obsidian   {escape(install.version or 'version unknown')}  {escape(str(install.app or ''))}"
    )
    say(f"command    {escape(str(install.cli))}")
    say(f"vault      {escape(chosen.name)}  {escape(str(chosen))}")
    if known is None:
        say(
            "[yellow]Obsidian does not list this folder as a vault yet: open it in Obsidian "
            "(Manage vaults > Open folder as vault) before the assistant can use it.[/yellow]"
        )
    if own_path is not None:
        say(f"notes      the assistant keeps its own notes in {escape(str(own_path))}")
        old = _own_folder(paths, cfg)
        if not cfg.vault.path and old.is_dir() and any(old.rglob("*.md")):
            say(
                f"[yellow]There are notes in {escape(str(old))} already: they stay there. "
                "Copy them into the new folder if you want them in Obsidian.[/yellow]"
            )
    elif cfg.vault.path:
        say(f"notes      stay in {escape(cfg.vault.path)}")
    if (chosen / "AGENTS.md").is_file():
        say("rules      the vault has an AGENTS.md: the assistant reads it before it works there")
    say(
        "[dim]What the assistant reads from the vault goes to your model provider, like "
        "everything else it reads. Changes to notes wait for your yes.[/dim]"
    )
    if not yes and not typer.confirm("Write these settings and install the skills?", default=True):
        raise typer.Exit(1)

    config_file = _writable_config(paths)
    try:
        set_section(config_file, "obsidian", values)
        if own_path is not None:
            set_section(config_file, "vault", {"path": str(own_path), "enabled": True})
    except ConfigEditError as exc:
        fail(str(exc))
    say(f"[green]Saved[/green] the settings in {escape(str(config_file))}")

    if skills != "none":
        names = official.CORE if skills == "core" else official.CORE + official.MORE
        try:
            outcome = official.install(paths, names, update=update)
        except Exception as exc:
            say(f"[yellow]The skills were not installed: {escape(str(exc))}[/yellow]")
        else:
            if outcome.installed:
                say(
                    f"[green]Installed[/green] the official skills: {', '.join(outcome.installed)} "
                    f"(obsidianmd/obsidian-skills @ {outcome.commit[:7]})"
                )
            if outcome.kept:
                say(f"already there: {', '.join(outcome.kept)} (`--update` replaces them)")
            for name, why in outcome.skipped.items():
                say(f"[yellow]skipped {escape(name)}: {escape(why)}[/yellow]")

    _verify(paths)
    say(
        "[dim]Restart `pa serve` for the settings to take effect. "
        "`pa obsidian` shows what is in place.[/dim]"
    )


def _verify(paths: Paths) -> None:
    """Ask the running Obsidian one harmless question, if it is open.

    如果 Obsidian 开着，问它一个无害的问题。
    """
    cfg = _config(paths)
    connector = _connector(paths, cfg)
    found = connector.check("vault", {"info": "name"})
    from personal_agent.obsidian.surface import Call

    if not isinstance(found, Call):
        return
    answer = asyncio.run(connector.call(found))
    if answer.error:
        say(
            f"[yellow]Obsidian did not answer yet: {escape(answer.text.removeprefix('Error: '))}[/yellow]"
        )
        return
    name = answer.text.replace("<obsidian>", "").replace("</obsidian>", "").strip().splitlines()
    say(f"[green]Obsidian answers[/green] for the vault {escape(name[-1] if name else '')}.")


@app.command("disconnect")
def disconnect(
    remove_skills: Annotated[
        bool, typer.Option("--remove-skills", help="Also remove the official skills.")
    ] = False,
) -> None:
    """Switch the connector off. Your vault and its notes are left as they are."""
    from personal_agent.obsidian import skills as official

    paths = home()
    _config(paths)
    if not paths.config_file.exists():
        say("Nothing to switch off.")
        return
    try:
        set_section(paths.config_file, "obsidian", {"enabled": False})
    except ConfigEditError as exc:
        fail(str(exc))
    say("The connector is off. Restart `pa serve` for it to take effect.")
    if remove_skills:
        gone = official.remove(paths)
        say(f"Removed the official skills: {', '.join(gone) or 'none were installed'}.")
