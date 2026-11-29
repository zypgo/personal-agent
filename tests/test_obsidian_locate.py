"""Finding Obsidian on a computer: the app, its command line, its list of vaults, whether it is open.

在一台电脑上找到 Obsidian：应用、它的命令行、它的仓库列表，以及它开着没有。
"""

from __future__ import annotations

import json
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

from personal_agent.obsidian import locate
from personal_agent.obsidian.locate import Install, KnownVault, Registry


def executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def mac(tmp_path):
    """A home with Obsidian installed the way the macOS installer does it.

    按 macOS 安装程序的方式装了 Obsidian 的家目录。
    """
    home = tmp_path / "home"
    app = home / "Applications" / "Obsidian.app"
    cli = executable(app / "Contents" / "MacOS" / "obsidian-cli")
    (app / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleShortVersionString": "1.15.0"})
    )
    support = home / "Library" / "Application Support" / "obsidian"
    support.mkdir(parents=True)
    return home, app, cli, support


# ---- versions and the list of vaults ------------------------------------------------------------
# ---- 版本和仓库列表 ----
@pytest.mark.parametrize(
    "text, expected",
    [
        ("1.15.0", (1, 15, 0)),
        ("v1.12.7", (1, 12, 7)),
        ("  1.9", (1, 9, 0)),
        ("1.15.1 (installer 1.15.0)", (1, 15, 1)),
        ("", None),
        ("latest", None),
    ],
)
def test_a_version_is_read_from_the_front_of_what_the_program_says(text, expected):
    assert locate.parse_version(text) == expected


@pytest.mark.parametrize(
    "version, enough",
    [("1.12.7", True), ("1.15.0", True), ("2.0", True), ("1.12.6", False), ("", None)],
)
def test_the_command_line_needs_an_installer_from_1_12_7(version, enough):
    assert Install(None, version, None, Registry()).new_enough is enough


def test_the_registry_lists_the_vaults_obsidian_has_opened_and_the_command_line_setting(tmp_path):
    file = tmp_path / "obsidian.json"
    file.write_text(
        json.dumps(
            {
                "vaults": {
                    "b2": {"path": "/notes/beta", "ts": 1, "open": True},
                    "a1": {"path": "/notes/Alpha"},
                    "bad": "not a vault",
                    "nopath": {"ts": 3},
                },
                "cli": True,
            }
        ),
        encoding="utf-8",
    )
    found = locate.read_registry(file)
    assert found.file == file and found.cli is True
    assert [(v.id, v.name, v.open) for v in found.vaults] == [
        ("a1", "Alpha", False),
        ("b2", "beta", True),
    ]


@pytest.mark.parametrize("content", [None, "{not json", "[]", '"text"'])
def test_a_missing_or_damaged_registry_is_an_empty_answer_not_an_error(tmp_path, content):
    file = tmp_path / "obsidian.json"
    if content is not None:
        file.write_text(content, encoding="utf-8")
    found = locate.read_registry(file)
    assert found == Registry(file=None) and found.cli is None and not found.vaults


def test_the_command_line_setting_is_unknown_unless_the_file_says(tmp_path):
    file = tmp_path / "obsidian.json"
    file.write_text(json.dumps({"vaults": {}, "cli": "yes"}), encoding="utf-8")
    assert locate.read_registry(file).cli is None
    file.write_text(json.dumps({"vaults": {}, "cli": False}), encoding="utf-8")
    assert locate.read_registry(file).cli is False


@pytest.mark.parametrize(
    "system, env, expected",
    [
        ("darwin", {}, "Library/Application Support/obsidian"),
        ("linux", {}, ".config/obsidian"),
        ("linux", {"XDG_CONFIG_HOME": "/xdg"}, "/xdg/obsidian"),
        ("win32", {"APPDATA": "/roaming"}, "/roaming/obsidian"),
        ("win32", {}, "AppData/Roaming/obsidian"),
    ],
)
def test_obsidian_keeps_its_settings_where_each_system_keeps_them(tmp_path, system, env, expected):
    found = locate.config_dir(system, home=tmp_path, env=env)
    assert found.as_posix().endswith(expected)


@pytest.fixture
def known():
    return Install(
        None,
        "",
        None,
        Registry(
            vaults=(
                KnownVault("id1", Path("/notes/Alpha")),
                KnownVault("id2", Path("/notes/Beta")),
            )
        ),
    )


@pytest.mark.parametrize(
    "wanted, expected",
    [
        ("id2", "id2"),
        ("Alpha", "id1"),
        ("alpha", "id1"),
        ("/notes/Beta", "id2"),
        ("  Beta ", "id2"),
        ("Gamma", None),
        ("", None),
    ],
)
def test_a_vault_is_found_by_its_id_its_folder_name_or_its_full_path(known, wanted, expected):
    found = locate.vault_named(known, wanted)
    assert (found.id if found else None) == expected


# ---- the app and its command line ---------------------------------------------------------------
# ---- 应用和它的命令行 ----
def test_the_app_the_version_and_the_command_line_are_found_where_the_macos_installer_puts_them(
    mac,
):
    home, app, cli, support = mac
    (support / "obsidian.json").write_text(
        json.dumps({"vaults": {}, "cli": True}), encoding="utf-8"
    )
    found = locate.locate(None, "darwin", home=home, env={}, which=lambda name: None)
    assert found.app == app and found.version == "1.15.0" and found.new_enough
    assert found.cli == cli and found.registry.cli is True and found.installed


def test_the_command_line_is_looked_for_in_the_owners_choice_then_the_path_then_the_app(
    mac, tmp_path
):
    home, app, bundled, _ = mac
    on_path = executable(tmp_path / "bin" / "obsidian")
    chosen = executable(tmp_path / "mine" / "obsidian")
    base = {"home": home, "env": {}}
    assert locate.find_cli(None, "darwin", app=app, which=lambda n: None, **base) == bundled
    assert locate.find_cli(None, "darwin", app=app, which=lambda n: str(on_path), **base) == on_path
    assert (
        locate.find_cli(str(chosen), "darwin", app=app, which=lambda n: str(on_path), **base)
        == chosen
    )


def test_a_candidate_that_is_not_a_program_is_passed_over(mac, tmp_path):
    home, app, bundled, _ = mac
    not_a_program = tmp_path / "bin" / "obsidian"
    not_a_program.parent.mkdir()
    not_a_program.write_text("text", encoding="utf-8")
    not_a_program.chmod(0o644)
    found = locate.find_cli(
        str(tmp_path / "missing"),
        "darwin",
        home=home,
        env={},
        app=app,
        which=lambda n: str(not_a_program),
    )
    assert found == bundled


def test_nothing_is_found_on_a_computer_without_obsidian(tmp_path):
    found = locate.locate(None, "linux", home=tmp_path, env={"PATH": ""}, which=lambda n: None)
    assert found.cli is None and found.registry == Registry(file=None)
    assert found.app is None and not found.installed


def test_the_darwin_version_comes_from_the_app_without_running_it(mac, tmp_path):
    _, app, _, _ = mac
    assert locate.app_version(app, "darwin") == "1.15.0"
    assert locate.app_version(app, "linux") == ""
    assert locate.app_version(None, "darwin") == ""
    broken = tmp_path / "Broken.app"
    (broken / "Contents").mkdir(parents=True)
    (broken / "Contents" / "Info.plist").write_text("not a plist", encoding="utf-8")
    assert locate.app_version(broken, "darwin") == ""


def test_only_obsidians_own_program_counts_not_one_that_shares_the_name(mac, tmp_path):
    bundled = mac[2]
    link = tmp_path / "bin" / "obsidian"
    link.parent.mkdir()
    link.symlink_to(bundled)
    assert locate.is_obsidians_own(bundled, "darwin")
    assert locate.is_obsidians_own(link, "darwin")
    other = executable(tmp_path / "node_modules" / ".bin" / "obsidian-cli")
    assert not locate.is_obsidians_own(other, "darwin")
    assert not locate.is_obsidians_own(other, "linux")
    assert locate.is_obsidians_own(executable(tmp_path / "opt" / "Obsidian" / "obsidian"), "linux")
    assert locate.is_obsidians_own(executable(tmp_path / "x" / "Obsidian.com"), "win32")
    assert not locate.is_obsidians_own(executable(tmp_path / "x" / "tool.exe"), "win32")


# ---- is it open ---------------------------------------------------------------------------------
# ---- 开着没有 ----
class Done:
    def __init__(self, code: int, out: str = "") -> None:
        self.returncode = code
        self.stdout = out


def test_obsidian_is_open_when_its_process_is_there(monkeypatch):
    asked: list[list[str]] = []

    def run(command, **kwargs):
        asked.append(command)
        return Done(0)

    assert locate.running("darwin", run=run) is True
    assert locate.running("linux", run=lambda c, **k: Done(1)) is False
    assert locate.running("linux", run=lambda c, **k: Done(2)) is None
    assert asked == [["pgrep", "-x", "Obsidian"]]


def test_a_system_that_cannot_say_gives_none_not_an_error():
    def broken(command, **kwargs):
        raise FileNotFoundError("pgrep")

    def hangs(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 3)

    assert locate.running("darwin", run=broken) is None
    assert locate.running("linux", run=hangs) is None


def test_on_windows_the_task_list_is_read():
    yes = Done(0, "Obsidian.exe      1234 Console  1   90,000 K")
    assert locate.running("win32", run=lambda c, **k: yes) is True
    assert (
        locate.running("win32", run=lambda c, **k: Done(0, "INFO: No tasks are running")) is False
    )


def test_the_app_is_started_in_the_background_without_taking_the_screen(mac, monkeypatch):
    _, app, _, _ = mac
    asked: list[list[str]] = []

    def fake_run(command, **kwargs):
        asked.append(command)
        return Done(0 if "Obsidian.app" in command[-1] else 1)

    monkeypatch.setattr(locate.subprocess, "run", fake_run)
    assert locate.open_app(app, "darwin") is True
    assert asked[-1] == ["open", "-g", "-a", str(app)]
    assert locate.open_app(None, "darwin") is False  # asked for the name: this fake says no
    assert asked[-1] == ["open", "-g", "-a", "Obsidian"]


def test_without_an_app_there_is_nothing_to_start_on_the_other_systems():
    assert locate.open_app(None, "linux") is False
    assert locate.open_app(None, "win32") is False


def test_a_system_that_refuses_to_start_it_is_a_no_not_a_crash(monkeypatch, tmp_path):
    def refuse(*args, **kwargs):
        raise OSError("no")

    monkeypatch.setattr(locate.subprocess, "run", refuse)
    monkeypatch.setattr(locate.subprocess, "Popen", refuse)
    assert locate.open_app(tmp_path, "darwin") is False
    assert locate.open_app(tmp_path / "obsidian", "linux") is False


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell")
def test_a_started_app_on_linux_is_left_to_run_on_its_own(monkeypatch, tmp_path):
    started: list[dict] = []

    class Popen:
        def __init__(self, command, **kwargs):
            started.append({"command": command, **kwargs})

    monkeypatch.setattr(locate.subprocess, "Popen", Popen)
    app = executable(tmp_path / "obsidian")
    assert locate.open_app(app, "linux") is True
    assert started[0]["command"] == [str(app)] and started[0]["start_new_session"] is True
