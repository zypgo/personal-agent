"""`pa obsidian`: connect the assistant to the owner's vault, see what is in place, switch it off. It
writes settings and installs the official skills; it never changes a note.

`pa obsidian`：把助手连到主人的仓库，看看什么已经就位，把它关掉。它写下设置、装好官方技能；绝不改一条笔记。
"""

from __future__ import annotations

import contextlib
import tomllib
from pathlib import Path

import pytest

from helpers import invoke
from obsidian_fakes import closed, on_this_machine, world
from personal_agent.commands import obsidian as command
from personal_agent.config import DEFAULT_CONFIG_TOML, load_config
from personal_agent.obsidian import locate, skills
from personal_agent.obsidian.connector import Connector
from personal_agent.paths import Paths


def flat(output: str) -> str:
    return " ".join(output.split())


@pytest.fixture
def machine(tmp_path, monkeypatch, home):
    """The owner's computer with Obsidian on it, and an agent home that is set up.

    装着 Obsidian 的主人的电脑，和一个已经设置好的 agent 家目录。
    """
    built = world(tmp_path / "obsidian")
    on_this_machine(monkeypatch, built)
    paths = Paths.resolve(home)
    paths.ensure()
    paths.config_file.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")  # what `pa init` leaves

    def connector(where, cfg):
        own = Path(cfg.vault.path) if cfg.vault.path else where.vault_dir
        return Connector(
            cfg.obsidian,
            cfg.vault,
            own_folder=own if cfg.vault.enabled else None,
            run=built.cli,
            system="darwin",
            home=built.home,
            which=lambda name: None,
            running=lambda: True,
            open_app=lambda app: False,
        )

    monkeypatch.setattr(command, "_connector", connector)
    clone = tmp_path / "skills-upstream"
    for name in skills.CORE + skills.MORE:
        (clone / skills.FOLDER / name).mkdir(parents=True)
        (clone / skills.FOLDER / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Does {name}.\n---\nBody\n", encoding="utf-8"
        )
    monkeypatch.setattr(skills, "fetched_repo", lambda url, ref=None: contextlib.nullcontext(clone))
    built.cli.say("vault", "Vault")
    built.paths = paths
    return built


def settings(machine) -> dict:
    return tomllib.loads(machine.paths.config_file.read_text(encoding="utf-8"))


# ---- looking ------------------------------------------------------------------------------------
# ---- 查看 ----
def test_without_a_home_it_says_to_run_init_first(home):
    result = invoke("obsidian")
    assert result.exit_code == 2 and "pa init" in flat(result.output)


def test_the_status_is_what_the_bare_command_shows_and_what_the_messages_send_you_to(machine):
    assert invoke("obsidian", "status").output == invoke("obsidian").output
    assert invoke("obsidian", "status").exit_code == 0


def test_before_it_is_set_up_the_status_says_what_there_is_and_how_to_connect(machine):
    out = flat(invoke("obsidian").output)
    assert "connector off" in out
    assert "1.15.0" in out and "command line" in out and "Vault" in out
    assert "skills none yet" in out and "pa obsidian connect" in out


def test_the_status_of_a_connected_vault_says_what_the_assistant_keeps_where(machine):
    (machine.root / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
    assert (
        invoke(
            "obsidian", "connect", "--vault", "Vault", "--read-only", "Archive", "--yes"
        ).exit_code
        == 0
    )
    out = flat(invoke("obsidian").output)
    assert "connector on" in out and "ok vault: Vault" in out and "ok app: Obsidian is open" in out
    assert "obsidian-cli" in out and "official" in out
    assert "keeps its own notes in 栖序/ inside the vault" in out
    assert "AGENTS.md" in out and "read-only Archive" in out and "write ask" in out


# ---- connecting ---------------------------------------------------------------------------------
# ---- 连接 ----
def test_connecting_writes_the_settings_installs_the_skills_and_asks_obsidian_one_question(machine):
    result = invoke("obsidian", "connect", "--vault", "Vault", "--read-only", "Archive", "--yes")
    out = flat(result.output)
    assert result.exit_code == 0, out
    assert "Saved the settings" in out and "Installed the official skills" in out
    assert "Obsidian answers for the vault Vault" in out and "Restart `pa serve`" in out
    found = settings(machine)
    assert found["obsidian"] == {
        "enabled": True,
        "vault": str(machine.root),
        "read_only": ["Archive"],
    }
    assert found["vault"]["path"] == str(machine.root / "栖序")
    assert sorted(skills.present(machine.paths)) == sorted(skills.CORE)
    assert machine.cli.commands == ["vault"] and machine.cli.last("vault") == ["vault", "info=name"]
    # the settings load, and mean what was asked / 设置能加载，并且意思就是被要求的
    cfg = load_config(machine.paths)
    assert cfg.obsidian.enabled and cfg.obsidian.read_only == ["Archive"]


def test_connecting_changes_no_note_and_creates_nothing_in_the_vault(machine):
    before = sorted(p.relative_to(machine.root).as_posix() for p in machine.root.rglob("*"))
    assert invoke("obsidian", "connect", "--vault", "Vault", "--yes").exit_code == 0
    after = sorted(p.relative_to(machine.root).as_posix() for p in machine.root.rglob("*"))
    assert after == before


def test_the_vault_the_only_one_obsidian_knows_is_chosen_without_being_named(machine):
    assert invoke("obsidian", "connect", "--yes").exit_code == 0
    assert settings(machine)["obsidian"]["vault"] == str(machine.root)


def test_it_does_not_choose_between_several_vaults(machine, tmp_path):
    other = tmp_path / "Other"
    other.mkdir()
    machine.register({"a": str(machine.root), "b": str(other)})
    result = invoke("obsidian", "connect", "--yes")
    assert (
        result.exit_code == 2
        and "several vaults" in flat(result.output)
        and "--vault" in result.output
    )
    assert not load_config(machine.paths).obsidian.enabled
    assert invoke("obsidian", "connect", "--vault", "Other", "--yes").exit_code == 0
    assert settings(machine)["obsidian"]["vault"] == str(other)


def test_a_vault_obsidian_has_never_heard_of_is_not_guessed_at(machine):
    result = invoke("obsidian", "connect", "--vault", "Nope", "--yes")
    assert result.exit_code == 2 and "does not know a vault called 'Nope'" in flat(result.output)


def test_a_folder_obsidian_does_not_list_is_accepted_with_a_note_on_how_to_open_it(
    machine, tmp_path
):
    folder = tmp_path / "Fresh"
    folder.mkdir()
    machine.register({"x": "/elsewhere"})
    result = invoke("obsidian", "connect", "--vault", str(folder), "--yes")
    assert result.exit_code == 0
    assert "does not list this folder as a vault yet" in flat(result.output)
    assert settings(machine)["obsidian"]["vault"] == str(folder)


def test_a_vault_with_no_vaults_at_all_says_to_make_one_in_obsidian(machine):
    machine.register({})
    result = invoke("obsidian", "connect", "--yes")
    assert result.exit_code == 2 and "Obsidian has no vault yet" in flat(result.output)


def test_it_asks_before_writing_and_a_no_changes_nothing(machine):
    config = machine.paths.config_file.read_text(encoding="utf-8")
    result = invoke("obsidian", "connect", "--vault", "Vault", input="n\n")
    assert result.exit_code == 1
    assert machine.paths.config_file.read_text(encoding="utf-8") == config
    assert skills.present(machine.paths) == []
    assert invoke("obsidian", "connect", "--vault", "Vault", input="y\n").exit_code == 0
    assert settings(machine)["obsidian"]["enabled"] is True


def test_it_says_where_the_assistants_own_notes_go_and_that_what_it_reads_goes_to_the_model(
    machine,
):
    out = flat(invoke("obsidian", "connect", "--vault", "Vault", "--yes").output)
    assert f"keeps its own notes in {machine.root / '栖序'}" in out
    assert "goes to your model provider" in out and "wait for your yes" in out


def test_notes_already_in_the_old_place_are_left_there_and_the_owner_is_told(machine):
    old = machine.paths.vault_dir / "wiki"
    old.mkdir(parents=True)
    (old / "a.md").write_text("x", encoding="utf-8")
    out = flat(invoke("obsidian", "connect", "--vault", "Vault", "--yes").output)
    assert "There are notes in" in out and "they stay there" in out
    assert (old / "a.md").is_file()


def test_the_assistants_folder_in_the_vault_has_the_name_the_owner_gives(machine):
    assert (
        invoke("obsidian", "connect", "--vault", "Vault", "--folder", "助手", "--yes").exit_code
        == 0
    )
    assert settings(machine)["vault"]["path"] == str(machine.root / "助手")


@pytest.mark.parametrize("name", ["a/b", "../x", ".hidden", "", "x\\y", ".."])
def test_the_assistants_folder_is_one_plain_folder_name(machine, name):
    result = invoke("obsidian", "connect", "--vault", "Vault", "--folder", name, "--yes")
    assert result.exit_code == 2 and "one folder name" in flat(result.output)


def test_a_knowledge_base_the_owner_already_placed_is_not_moved_unless_asked(machine, tmp_path):
    elsewhere = tmp_path / "kb"
    machine.paths.config_file.write_text(
        machine.paths.config_file.read_text(encoding="utf-8").replace(
            "[vault]", f'[vault]\npath = "{elsewhere}"', 1
        ),
        encoding="utf-8",
    )
    out = flat(invoke("obsidian", "connect", "--vault", "Vault", "--yes").output)
    assert f"stay in {elsewhere}" in out and settings(machine)["vault"]["path"] == str(elsewhere)
    assert (
        invoke("obsidian", "connect", "--vault", "Vault", "--folder", "栖序", "--yes").exit_code
        == 0
    )
    assert settings(machine)["vault"]["path"] == str(machine.root / "栖序")


def test_the_assistants_folder_can_be_left_alone_altogether(machine):
    assert invoke("obsidian", "connect", "--vault", "Vault", "--no-folder", "--yes").exit_code == 0
    assert "path" not in settings(machine)["vault"]


def test_the_owner_can_switch_off_changes_and_let_the_assistant_open_obsidian(machine):
    assert (
        invoke(
            "obsidian", "connect", "--vault", "Vault", "--write", "off", "--launch", "--yes"
        ).exit_code
        == 0
    )
    found = settings(machine)["obsidian"]
    assert found["write"] == "off" and found["launch"] is True
    assert invoke("obsidian", "connect", "--no-launch", "--yes").exit_code == 0
    assert settings(machine)["obsidian"]["launch"] is False
    assert settings(machine)["obsidian"]["write"] == "off"  # what was not asked about stays


def test_read_only_folders_add_up_from_one_run_to_the_next(machine):
    invoke("obsidian", "connect", "--vault", "Vault", "--read-only", "Archive", "--yes")
    invoke("obsidian", "connect", "--read-only", "参考资料/", "--read-only", "Archive", "--yes")
    assert settings(machine)["obsidian"]["read_only"] == ["Archive", "参考资料"]


def test_connecting_again_leaves_the_skills_alone_and_says_so(machine):
    invoke("obsidian", "connect", "--vault", "Vault", "--yes")
    out = flat(invoke("obsidian", "connect", "--yes").output)
    assert "already there" in out and "--update" in out and "Installed" not in out
    assert "Installed the official skills" in flat(
        invoke("obsidian", "connect", "--update", "--yes").output
    )


def test_the_skills_are_chosen_or_left_out(machine):
    assert (
        invoke("obsidian", "connect", "--vault", "Vault", "--skills", "none", "--yes").exit_code
        == 0
    )
    assert skills.present(machine.paths) == []
    assert invoke("obsidian", "connect", "--skills", "all", "--yes").exit_code == 0
    assert set(skills.present(machine.paths)) == set(skills.CORE + skills.MORE)
    assert invoke("obsidian", "connect", "--skills", "some", "--yes").exit_code == 2


def test_a_skills_download_that_fails_does_not_undo_the_connection(machine, monkeypatch):
    def broken(url, ref=None):
        raise skills.InstallError("git could not fetch the repository: offline")

    monkeypatch.setattr(skills, "fetched_repo", broken)
    result = invoke("obsidian", "connect", "--vault", "Vault", "--yes")
    assert result.exit_code == 0 and "The skills were not installed: git could not fetch" in flat(
        result.output
    )
    assert settings(machine)["obsidian"]["enabled"] is True


def test_a_closed_obsidian_is_a_note_not_a_failure(machine):
    machine.cli.say("vault", closed())
    result = invoke("obsidian", "connect", "--vault", "Vault", "--yes")
    assert result.exit_code == 0 and "Obsidian did not answer yet" in flat(result.output)
    assert settings(machine)["obsidian"]["enabled"] is True


def test_bad_options_are_refused_before_anything_is_written(machine):
    config = machine.paths.config_file.read_text(encoding="utf-8")
    assert invoke("obsidian", "connect", "--write", "maybe", "--yes").exit_code == 2
    assert invoke("obsidian", "connect", "--skills", "x", "--yes").exit_code == 2
    assert machine.paths.config_file.read_text(encoding="utf-8") == config


# ---- when it cannot be done ---------------------------------------------------------------------
# ---- 做不了的时候 ----
def test_without_a_command_line_it_says_where_to_switch_it_on_and_writes_nothing(machine):
    machine.program.unlink()
    config = machine.paths.config_file.read_text(encoding="utf-8")
    result = invoke("obsidian", "connect", "--yes")
    assert result.exit_code == 1 and "command line was not found" in flat(result.output)
    assert "Command line interface" in flat(result.output)
    assert machine.paths.config_file.read_text(encoding="utf-8") == config


def test_an_installer_that_is_too_old_is_told_to_update(machine):
    machine.version("1.12.0")
    result = invoke("obsidian", "connect", "--yes")
    assert result.exit_code == 1 and "too old" in flat(result.output) and "1.12.7" in result.output


def test_an_unreadable_config_is_reported_not_overwritten(machine):
    machine.paths.config_file.write_text("[obsidian\nbroken", encoding="utf-8")
    result = invoke("obsidian", "connect", "--vault", "Vault", "--yes")
    assert result.exit_code == 2
    assert machine.paths.config_file.read_text(encoding="utf-8") == "[obsidian\nbroken"


def test_a_home_with_no_config_file_gets_the_documented_default_first(machine):
    machine.paths.config_file.unlink()
    assert invoke("obsidian", "connect", "--vault", "Vault", "--yes").exit_code == 0
    text = machine.paths.config_file.read_text(encoding="utf-8")
    assert (
        text.startswith("# Qixu configuration") and "# [[mcp.servers]]" in text
    )  # the documented examples
    assert machine.paths.config_file.stat().st_mode & 0o777 == 0o600
    assert load_config(machine.paths).obsidian.enabled


# ---- switching off ------------------------------------------------------------------------------
# ---- 关掉 ----
def test_switching_off_keeps_the_choices_and_the_skills(machine):
    invoke("obsidian", "connect", "--vault", "Vault", "--read-only", "Archive", "--yes")
    result = invoke("obsidian", "disconnect")
    assert result.exit_code == 0 and "The connector is off" in flat(result.output)
    found = settings(machine)["obsidian"]
    assert found["enabled"] is False and found["vault"] == str(machine.root)
    assert found["read_only"] == ["Archive"]
    assert len(skills.present(machine.paths)) == len(skills.CORE)
    assert "connector off" in flat(invoke("obsidian").output)


def test_switching_off_can_take_the_official_skills_with_it(machine):
    invoke("obsidian", "connect", "--vault", "Vault", "--yes")
    out = flat(invoke("obsidian", "disconnect", "--remove-skills").output)
    assert "Removed the official skills" in out and "obsidian-cli" in out
    assert skills.present(machine.paths) == []


def test_switching_off_with_nothing_to_switch_off_says_so(machine):
    machine.paths.config_file.unlink()
    assert "Nothing to switch off" in flat(invoke("obsidian", "disconnect").output)
    assert not machine.paths.config_file.exists()


def test_the_locator_is_the_one_the_status_uses(machine):
    assert locate.locate().cli == machine.program
