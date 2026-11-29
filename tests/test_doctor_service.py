"""`pa doctor` and the background service: say something only when a service was asked for, and
then only what the owner can act on.

`pa doctor` 和后台服务：只有在要求过服务的时候才开口，而且只说主人可以采取行动的内容。
"""

from __future__ import annotations

import pytest

from personal_agent import doctor
from personal_agent.config import Config, ObsidianConfig, VaultConfig
from personal_agent.doctor import _service_checks, _service_reach_checks
from personal_agent.launchd import ServiceManager
from test_launchd import WAITING, FakeLaunchctl


@pytest.fixture
def where(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "somebody"))
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    return tmp_path


def installed(paths, where, *, loaded=True, program=None, fake=None):
    """A manager whose job file is on disk, running `program` (default: a program that exists).

    一个管理器，它的任务文件在磁盘上，运行 `program`（默认：一个存在的程序）。
    """
    if program is None:
        program = where / "tools" / "bin" / "python"
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text("")
        program.chmod(0o755)
    fake = fake or FakeLaunchctl(loaded=loaded)
    manager = ServiceManager(
        paths,
        launchctl=fake,
        agents=where / "agents",
        uid=501,
        python=str(program),
        platform="darwin",
        probe=lambda _p: None,
        linter=lambda _f: None,
        sleep=lambda _s: None,
    )
    manager.install(grace_s=30, start=False)
    return manager, fake


def only(checks):
    [check] = checks
    assert check.name == "background service"
    return check


def test_nothing_is_said_when_no_service_was_asked_for(paths, where):
    manager = ServiceManager(
        paths, launchctl=FakeLaunchctl(), agents=where / "agents", platform="darwin"
    )
    assert _service_checks(paths, manager) == []


def test_nothing_is_said_off_a_mac(paths, where, monkeypatch):
    manager, _ = installed(paths, where)
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    assert _service_checks(paths, manager) == []


def test_a_running_service_is_fine_and_its_process_is_named(paths, where):
    manager, _ = installed(paths, where)
    check = only(_service_checks(paths, manager))
    assert check.status == "ok" and "pid 689" in check.detail


def test_a_job_file_that_is_not_loaded_says_how_to_load_it(paths, where):
    manager, _ = installed(paths, where, loaded=False)
    check = only(_service_checks(paths, manager))
    assert check.status == "warn" and "not loaded" in check.detail
    assert "pa service install" in check.fix


def test_a_loaded_job_that_is_not_running_points_at_its_log(paths, where):
    fake = FakeLaunchctl(loaded=True)
    fake.printed = WAITING
    manager, _ = installed(paths, where, fake=fake)
    check = only(_service_checks(paths, manager))
    assert (
        check.status == "warn" and "not running" in check.detail and "last exit 1" in check.detail
    )
    assert "pa service logs --launchd" in check.fix


def test_a_program_that_has_moved_away_is_named(paths, where):
    manager, _ = installed(paths, where)
    program = manager.installed_python()
    assert program is not None
    import os

    os.remove(program)
    check = only(_service_checks(paths, manager))
    assert check.status == "warn" and program in check.detail and "no longer exists" in check.detail
    assert "pa service install" in check.fix


def test_a_program_in_a_protected_folder_is_named(paths, where, monkeypatch):
    monkeypatch.setenv("HOME", str(where))
    program = where / "Desktop" / "project" / ".venv" / "bin" / "python"
    program.parent.mkdir(parents=True)
    program.write_text("")
    program.chmod(0o755)
    manager, _ = installed(paths, where, program=program)
    check = only(_service_checks(paths, manager))
    assert check.status == "warn" and "Desktop" in check.detail and "uv tool install" in check.fix


def test_a_job_file_written_by_something_else_is_reported_not_trusted(paths, where):
    manager, _ = installed(paths, where)
    manager.plist_file.write_text("not a plist")
    check = only(_service_checks(paths, manager))
    assert check.status == "warn" and "not a job file this version wrote" in check.detail


def test_a_job_file_that_runs_something_else_is_reported_too(paths, where):
    import plistlib

    manager, _ = installed(paths, where)
    manager.plist_file.write_bytes(plistlib.dumps({"ProgramArguments": ["/bin/echo", "hi"]}))
    assert "not a job file this version wrote" in only(_service_checks(paths, manager)).detail


def test_the_check_is_part_of_the_capability_checks(paths, where, monkeypatch):
    monkeypatch.setattr(
        doctor, "_service_checks", lambda p: [doctor.Check("background service", "ok")]
    )
    assert "background service" in [c.name for c in doctor.capability_checks(paths)]


def test_the_installed_interpreter_is_the_one_before_the_module_flag(paths, where):
    manager, _ = installed(paths, where)
    assert manager.installed_python() == manager.installed_program()[0]
    keep, _ = installed(paths, where)
    keep.install(grace_s=30, start=False, keep_awake=True)
    assert keep.installed_program()[0] == "/usr/bin/caffeinate"
    assert keep.installed_python() == keep.installed_program()[2]
    keep.plist_file.write_text("garbage")
    assert keep.installed_python() is None


def test_a_status_that_cannot_be_read_is_reported_not_raised(paths, where):
    manager, _ = installed(paths, where)
    # `status()` 现在会拒绝，就像 launchd 够不着时那样
    manager.platform = "linux"  # `status()` now refuses, as it does when launchd is out of reach
    check = only(_service_checks(paths, manager))
    assert check.status == "warn" and "LaunchAgent" in check.detail


# ---- notes the service cannot read --------------------------------------------------------------
# ---- 服务读不到的笔记 ----
def notes_in(where, folder: str, *, connector=True, knowledge_base=True) -> Config:
    here = where / "somebody" / folder / "notes"
    return Config(
        vault=VaultConfig(path=str(here), enabled=knowledge_base),
        obsidian=ObsidianConfig(enabled=connector, vault=str(here)),
    )


def test_notes_in_a_protected_folder_are_named_once_a_service_is_installed(paths, where):
    manager, _ = installed(paths, where)
    found = _service_reach_checks(paths, notes_in(where, "Downloads"), manager)
    assert [c.name for c in found] == [
        "background service and the knowledge base",
        "background service and the Obsidian vault",
    ]
    assert all(c.status == "warn" and "Downloads" in c.detail for c in found)
    assert "pa serve" in found[0].fix and "Manage vaults" in found[0].fix


def test_notes_anywhere_else_are_fine(paths, where):
    manager, _ = installed(paths, where)
    assert _service_reach_checks(paths, notes_in(where, "Notes"), manager) == []


def test_the_obsidian_vault_is_looked_at_only_when_the_connector_is_on(paths, where):
    manager, _ = installed(paths, where)
    found = _service_reach_checks(paths, notes_in(where, "Documents", connector=False), manager)
    assert [c.name for c in found] == ["background service and the knowledge base"]


def test_a_switched_off_knowledge_base_is_not_looked_at(paths, where):
    manager, _ = installed(paths, where)
    cfg = notes_in(where, "Desktop", knowledge_base=False)
    assert [c.name for c in _service_reach_checks(paths, cfg, manager)] == [
        "background service and the Obsidian vault"
    ]


def test_without_a_service_there_is_nothing_to_warn_about(paths, where):
    manager = ServiceManager(
        paths, launchctl=FakeLaunchctl(), agents=where / "agents", platform="darwin"
    )
    assert _service_reach_checks(paths, notes_in(where, "Downloads"), manager) == []


def test_off_a_mac_there_is_nothing_to_warn_about(paths, where, monkeypatch):
    manager, _ = installed(paths, where)
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    assert _service_reach_checks(paths, notes_in(where, "Downloads"), manager) == []


def test_the_notes_check_is_part_of_the_capability_checks(paths, where, monkeypatch):
    monkeypatch.setattr(doctor, "_service_checks", lambda p: [])
    monkeypatch.setattr(
        doctor,
        "_service_reach_checks",
        lambda p, c: [doctor.Check("background service and the knowledge base", "warn")],
    )
    assert "background service and the knowledge base" in [
        c.name for c in doctor.capability_checks(paths)
    ]
