"""The `[obsidian]` settings, and what `pa doctor` says about the connection.

`[obsidian]` 设置，以及 `pa doctor` 对这条连接说了什么。
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from obsidian_fakes import on_this_machine, world
from personal_agent.config import Config, ObsidianConfig
from personal_agent.doctor import capability_checks
from personal_agent.obsidian import skills
from personal_agent.paths import Paths


# ---- the settings -------------------------------------------------------------------------------
# ---- 设置 ----
def test_the_connector_is_off_until_the_owner_turns_it_on_and_asks_before_it_changes_a_note():
    config = Config().obsidian
    assert config == ObsidianConfig()
    assert not config.enabled and config.vault is None and config.command is None
    assert config.write == "ask" and config.read_only == [] and not config.launch


def test_a_home_folder_mark_is_expanded_and_a_blank_means_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert ObsidianConfig(vault="~/Notes").vault == str(tmp_path / "Notes")
    assert ObsidianConfig(command="~/bin/obsidian").command == str(tmp_path / "bin" / "obsidian")
    assert ObsidianConfig(vault="   ").vault is None and ObsidianConfig(command="").command is None


def test_the_vault_is_a_full_folder_not_a_name_or_a_relative_path():
    for bad in ("Notes", "./Notes", "../Notes"):
        with pytest.raises(ValidationError, match="full folder path"):
            ObsidianConfig(vault=bad)


def test_read_only_folders_are_folders_inside_the_vault():
    assert ObsidianConfig(read_only=[" 参考资料/ ", "Archive/2024"]).read_only == [
        "参考资料",
        "Archive/2024",
    ]
    for bad in ("", "  ", "../outside", "a/../b", "/etc"):
        with pytest.raises(ValidationError, match="read_only lists folders"):
            ObsidianConfig(read_only=[bad])


@pytest.mark.parametrize(
    "field, value",
    [
        ("timeout_s", 2.9),
        ("timeout_s", 121),
        ("max_output_chars", 999),
        ("max_output_chars", 200_001),
        ("write", "yes"),
    ],
)
def test_the_limits_have_sensible_bounds(field, value):
    with pytest.raises(ValidationError):
        ObsidianConfig(**{field: value})
    assert ObsidianConfig(timeout_s=3.0, max_output_chars=1_000).timeout_s == 3.0


def test_a_setting_that_is_not_there_is_a_mistake_not_ignored():
    with pytest.raises(ValidationError):
        Config.model_validate({"obsidian": {"enabled": True, "vualt": "/x"}})


# ---- pa doctor ----------------------------------------------------------------------------------
# ---- pa doctor ----
@pytest.fixture
def machine(tmp_path, monkeypatch):
    built = world(tmp_path / "obsidian")
    on_this_machine(monkeypatch, built)
    paths = Paths.resolve(tmp_path / "home")
    paths.ensure()
    return built, paths


def checks(built, paths: Paths, *, enabled=True, **changes):
    """Write the settings the way an owner would and ask the doctor.  像主人那样写下设置，再问 doctor。"""
    settings = {**built.config.model_dump(), "enabled": enabled, **changes}
    lines = ["[obsidian]"] + [
        # a JSON string, list, number or true/false is also a TOML one
        f"{key} = {json.dumps(value, ensure_ascii=False)}"
        for key, value in settings.items()
        if value is not None
    ]
    paths.config_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {c.name: c for c in capability_checks(paths)}


def test_nothing_is_said_about_obsidian_when_the_connector_is_off(machine):
    built, paths = machine
    assert not [n for n in checks(built, paths, enabled=False) if n.startswith("obsidian")]


def test_everything_in_place_is_a_list_of_oks(machine):
    built, paths = machine
    clone = paths.home / "clone"
    for name in skills.CORE:
        (clone / skills.FOLDER / name).mkdir(parents=True)
        (clone / skills.FOLDER / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Does {name}.\n---\nBody\n", encoding="utf-8"
        )
    skills.install(paths, fetch=lambda url, ref: contextlib.nullcontext(clone))
    found = checks(built, paths)
    for name in (
        "obsidian obsidian",
        "obsidian command line",
        "obsidian vault",
        "obsidian app",
        "obsidian skills",
    ):
        assert found[name].status == "ok", (name, found[name])
    assert "1.15.0" in found["obsidian obsidian"].detail
    assert "obsidian-cli" in found["obsidian skills"].detail


def test_missing_skills_are_a_warning_that_says_how_to_get_them(machine):
    built, paths = machine
    found = checks(built, paths)["obsidian skills"]
    assert found.status == "warn" and "pa obsidian connect" in found.fix


def test_a_vault_obsidian_does_not_know_is_a_warning_that_says_what_to_do(machine):
    built, paths = machine
    built.register({"x": "/elsewhere"})
    found = checks(built, paths)["obsidian vault"]
    assert found.status == "warn" and "Open folder as vault" in found.fix


def test_no_command_line_is_a_failure_that_says_where_to_switch_it_on(machine):
    built, paths = machine
    built.program.unlink()
    found = checks(built, paths, command=None)["obsidian command line"]
    assert found.status == "fail" and "Command line interface" in found.fix


def test_a_vault_that_is_not_chosen_yet_is_a_warning_naming_the_ones_obsidian_knows(machine):
    built, paths = machine
    found = checks(built, paths, vault=None)["obsidian vault"]
    assert found.status == "warn" and "pa obsidian connect" in found.fix and "Vault" in found.detail


def test_a_config_that_cannot_be_read_leaves_the_checks_to_the_static_ones(machine):
    _built, paths = machine
    paths.config_file.write_text("[obsidian]\nvault = 5\n", encoding="utf-8")
    assert capability_checks(paths) == []


def test_the_vault_folder_in_the_checks_is_the_one_the_owner_chose(machine):
    built, paths = machine
    found = checks(built, paths)["obsidian vault"]
    assert Path(str(built.root)).name in found.detail
