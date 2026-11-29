"""The official Obsidian skills: installed from one pinned commit, never replacing what the owner
put there, never running anything, and removable with one command.

官方的 Obsidian 技能：从一个固定的提交安装，从不替换主人放在那里的东西，从不运行任何东西，一条命令就能
移除。
"""

from __future__ import annotations

import contextlib
import json
import subprocess
from pathlib import Path

import pytest

import personal_agent.skills.install as install_module
from personal_agent.obsidian import skills
from personal_agent.paths import Paths
from personal_agent.skills.install import InstallError, fetched_repo

COMMIT = "9c9560a870fd490b0e1a847f2c8401a50e2d931d"
REAL_RUN = subprocess.run
"""The real one: `local_git` below replaces `subprocess.run` for everyone while a test runs."""


def skill_text(name: str, body: str = "Body.") -> str:
    return f"---\nname: {name}\ndescription: What {name} does, and when to use it.\n---\n\n# {name}\n\n{body}\n"


def make_clone(root: Path, names=skills.CORE, *, body: str = "Body.") -> Path:
    for name in names:
        folder = root / skills.FOLDER / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(skill_text(name, body), encoding="utf-8")
    return root


def fetch_from(clone: Path):
    asked: list[tuple[str, str | None]] = []

    def fetch(url, ref):
        asked.append((url, ref))
        return contextlib.nullcontext(clone)

    fetch.asked = asked  # type: ignore[attr-defined]
    return fetch


@pytest.fixture
def clone(tmp_path):
    return make_clone(tmp_path / "clone")


# ---- installing ---------------------------------------------------------------------------------
# ---- 安装 ----
def test_the_core_skills_are_installed_from_the_pinned_commit_and_remembered(paths, clone):
    fetch = fetch_from(clone)
    outcome = skills.install(paths, fetch=fetch)
    assert outcome.installed == list(skills.CORE) and not outcome.kept and not outcome.skipped
    assert outcome.commit == skills.COMMIT == COMMIT
    assert fetch.asked == [(skills.REPO, skills.COMMIT)]
    for name in skills.CORE:
        assert (paths.skills_dir / name / "SKILL.md").is_file()
    marker = json.loads((paths.skills_dir / skills.MARKER).read_text(encoding="utf-8"))
    assert marker == {"repo": skills.REPO, "commit": COMMIT, "skills": sorted(skills.CORE)}
    assert skills.present(paths) == sorted(skills.CORE)
    assert skills.commit_installed(paths) == COMMIT


def test_the_repository_is_the_official_one_and_the_commit_is_a_full_id():
    assert skills.REPO == "https://github.com/obsidianmd/obsidian-skills.git"
    assert len(skills.COMMIT) == 40 and set(skills.COMMIT) <= set("0123456789abcdef")
    assert set(skills.CORE) == {
        "obsidian-markdown",
        "obsidian-bases",
        "json-canvas",
        "obsidian-cli",
    }


def test_a_second_install_leaves_what_is_there_alone(paths, clone):
    skills.install(paths, fetch=fetch_from(clone))
    note = paths.skills_dir / "obsidian-cli" / "SKILL.md"
    note.write_text(skill_text("obsidian-cli", "Edited by the owner."), encoding="utf-8")
    again = skills.install(paths, fetch=fetch_from(clone))
    assert again.kept == list(skills.CORE) and not again.installed
    assert "Edited by the owner." in note.read_text(encoding="utf-8")
    assert skills.present(paths) == sorted(skills.CORE)


def test_update_replaces_the_skills_this_product_installed(paths, tmp_path):
    skills.install(paths, fetch=fetch_from(make_clone(tmp_path / "v1", body="Version one.")))
    newer = make_clone(tmp_path / "v2", body="Version two.")
    outcome = skills.install(paths, update=True, ref="b" * 40, fetch=fetch_from(newer))
    assert outcome.installed == list(skills.CORE) and outcome.commit == "b" * 40
    assert "Version two." in (paths.skills_dir / "obsidian-cli" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert skills.commit_installed(paths) == "b" * 40


def test_a_skill_of_the_same_name_that_the_owner_has_is_never_replaced(paths, clone):
    mine = paths.skills_dir / "json-canvas"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(skill_text("json-canvas", "My own version."), encoding="utf-8")
    outcome = skills.install(paths, update=True, fetch=fetch_from(clone))
    assert "json-canvas" in outcome.skipped and "touched" in outcome.skipped["json-canvas"]
    assert "json-canvas" not in outcome.installed
    assert "My own version." in (mine / "SKILL.md").read_text(encoding="utf-8")
    assert "json-canvas" not in skills.installed_names(paths)
    assert set(outcome.installed) == set(skills.CORE) - {"json-canvas"}


def test_a_skill_that_holds_a_script_is_not_installed_from_here(paths, tmp_path):
    clone = make_clone(tmp_path / "clone")
    scripts = clone / skills.FOLDER / "obsidian-bases" / "scripts"
    scripts.mkdir()
    (scripts / "build.sh").write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    (scripts / "build.sh").chmod(0o755)
    outcome = skills.install(paths, fetch=fetch_from(clone))
    assert "obsidian-bases" in outcome.skipped and "scripts" in outcome.skipped["obsidian-bases"]
    assert not (paths.skills_dir / "obsidian-bases").exists()
    assert "obsidian-bases" not in skills.installed_names(paths)
    assert len(outcome.installed) == len(skills.CORE) - 1


def test_a_skill_that_is_not_valid_is_skipped_with_the_reason(paths, tmp_path):
    clone = make_clone(tmp_path / "clone")
    (clone / skills.FOLDER / "json-canvas" / "SKILL.md").write_text(
        "no front matter", encoding="utf-8"
    )
    link = clone / skills.FOLDER / "obsidian-cli" / "linked.md"
    link.symlink_to(clone / skills.FOLDER / "obsidian-cli" / "SKILL.md")
    outcome = skills.install(paths, fetch=fetch_from(clone))
    assert set(outcome.skipped) == {"json-canvas", "obsidian-cli"}
    assert "symbolic links" in outcome.skipped["obsidian-cli"]
    assert outcome.installed == ["obsidian-markdown", "obsidian-bases"]


def test_a_skill_the_repository_does_not_have_is_skipped(paths, tmp_path):
    clone = make_clone(tmp_path / "clone", names=("obsidian-markdown",))
    outcome = skills.install(paths, fetch=fetch_from(clone))
    assert outcome.installed == ["obsidian-markdown"]
    assert set(outcome.skipped) == set(skills.CORE) - {"obsidian-markdown"}


def test_more_skills_are_installed_only_when_asked_for(paths, tmp_path):
    clone = make_clone(tmp_path / "clone", names=skills.CORE + skills.MORE)
    only_core = skills.install(paths, fetch=fetch_from(clone))
    assert not set(skills.MORE) & set(only_core.installed)
    extra = skills.install(paths, skills.CORE + skills.MORE, fetch=fetch_from(clone))
    assert set(extra.installed) == set(skills.MORE) and set(extra.kept) == set(skills.CORE)


def test_nothing_is_remembered_when_nothing_was_installed(paths, tmp_path):
    empty = tmp_path / "empty"
    (empty / skills.FOLDER).mkdir(parents=True)
    outcome = skills.install(paths, fetch=fetch_from(empty))
    assert not outcome.installed and not (paths.skills_dir / skills.MARKER).exists()


# ---- what is remembered -------------------------------------------------------------------------
# ---- 记住了什么 ----
def test_a_damaged_marker_is_the_same_as_none(paths):
    paths.skills_dir.mkdir(parents=True, exist_ok=True)
    marker = paths.skills_dir / skills.MARKER
    for text in ("{broken", "[]", '"x"', json.dumps({"skills": "no", "commit": 5})):
        marker.write_text(text, encoding="utf-8")
        assert skills.installed_names(paths) == [] and skills.commit_installed(paths) == ""
    marker.write_text(json.dumps({"skills": ["a", 3, "b"]}), encoding="utf-8")
    assert skills.installed_names(paths) == ["a", "b"]


def test_a_skill_the_owner_deleted_by_hand_is_no_longer_present(paths, clone):
    skills.install(paths, fetch=fetch_from(clone))
    (paths.skills_dir / "obsidian-cli" / "SKILL.md").unlink()
    assert "obsidian-cli" not in skills.present(paths)
    assert dict(skills.listing(paths))["obsidian-cli"] is False
    assert dict(skills.listing(paths))["json-canvas"] is True


def test_removing_takes_out_what_this_product_installed_and_nothing_else(paths, clone):
    mine = paths.skills_dir / "my-own-skill"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(skill_text("my-own-skill"), encoding="utf-8")
    skills.install(paths, fetch=fetch_from(clone))
    assert sorted(skills.remove(paths)) == sorted(skills.CORE)
    assert (mine / "SKILL.md").is_file()
    assert not (paths.skills_dir / skills.MARKER).exists() and skills.present(paths) == []
    assert skills.remove(paths) == []


def test_removing_leaves_a_skill_of_the_same_name_that_the_owner_has(paths, clone):
    mine = paths.skills_dir / "json-canvas"
    mine.mkdir(parents=True)
    (mine / "SKILL.md").write_text(skill_text("json-canvas", "My own version."), encoding="utf-8")
    skills.install(paths, update=True, fetch=fetch_from(clone))
    assert sorted(skills.remove(paths)) == sorted(set(skills.CORE) - {"json-canvas"})
    assert "My own version." in (mine / "SKILL.md").read_text(encoding="utf-8")


def test_removing_takes_out_the_others_installed_too_not_only_the_core_ones(paths, tmp_path):
    names = (*skills.CORE, "defuddle")
    clone = make_clone(tmp_path / "clone", names)
    outcome = skills.install(paths, names, fetch=fetch_from(clone))
    assert outcome.installed == list(names)
    assert sorted(skills.remove(paths)) == sorted(names)
    assert not (paths.skills_dir / "defuddle").exists() and skills.present(paths) == []


# ---- fetching one exact commit ------------------------------------------------------------------
# ---- 抓取确切的一个提交 ----
def git(*args: str, cwd: Path) -> str:
    done = REAL_RUN(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


@pytest.fixture
def local_git(monkeypatch):
    """The fetch is exercised against a local repository: git is told that `file://` is as good
    as https for the length of the test (the https-only rule is tested with the skills).

    抓取用一个本地仓库来检验：在测试期间告诉 git，`file://` 和 https 一样可用（只允许 https 的规则，在技
    能的测试里检验）。
    """

    def allow_files(command, **kw):
        if "env" in kw:  # the fetching commands; the others only look at the clone
            command = [
                c if c != "protocol.https.allow=always" else "protocol.file.allow=always"
                for c in command
            ]
            kw = {**kw, "env": {**kw["env"], "GIT_ALLOW_PROTOCOL": "file"}}
        return REAL_RUN(command, **kw)

    monkeypatch.setattr(install_module, "check_git_url", lambda url: url)
    monkeypatch.setattr(install_module.subprocess, "run", allow_files)


@pytest.fixture
def repo(tmp_path):
    folder = tmp_path / "upstream"
    make_clone(folder, body="First.")
    git("init", "-q", cwd=folder)
    git("add", ".", cwd=folder)
    git("commit", "-q", "-m", "one", cwd=folder)
    first = git("rev-parse", "HEAD", cwd=folder)
    (folder / skills.FOLDER / "obsidian-cli" / "SKILL.md").write_text(
        skill_text("obsidian-cli", "Second."), encoding="utf-8"
    )
    git("commit", "-q", "-am", "two", cwd=folder)
    return folder, first, git("rev-parse", "HEAD", cwd=folder)


def test_the_pinned_commit_is_what_arrives_even_when_the_repository_has_moved_on(
    local_git, repo, tmp_path
):
    folder, first, second = repo
    with fetched_repo(f"file://{folder}", first) as clone:
        assert git("rev-parse", "HEAD", cwd=clone) == first
        assert "First." in (clone / skills.FOLDER / "obsidian-cli" / "SKILL.md").read_text(
            encoding="utf-8"
        )
    with fetched_repo(f"file://{folder}") as clone:
        assert git("rev-parse", "HEAD", cwd=clone) == second


def test_installing_from_a_pinned_commit_end_to_end(local_git, repo, paths, monkeypatch):
    folder, first, _ = repo
    monkeypatch.setattr(skills, "REPO", f"file://{folder}")
    outcome = skills.install(paths, ref=first)
    assert outcome.installed == list(skills.CORE) and outcome.commit == first
    assert "First." in (paths.skills_dir / "obsidian-cli" / "SKILL.md").read_text(encoding="utf-8")


def test_the_latest_version_is_installed_when_no_commit_is_pinned(
    local_git, repo, paths, monkeypatch
):
    folder, _, second = repo
    monkeypatch.setattr(skills, "REPO", f"file://{folder}")
    outcome = skills.install(paths, ref=None)
    assert outcome.commit == second
    assert "Second." in (paths.skills_dir / "obsidian-cli" / "SKILL.md").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "ref", ["main", "HEAD", "9c9560a", "g" * 40, "9C9560A870FD490B0E1A847F2C8401A50E2D931D"]
)
def test_a_version_that_is_not_a_full_commit_id_is_refused(ref):
    with (
        pytest.raises(InstallError, match="full commit id"),
        fetched_repo("https://github.com/a/b.git", ref),
    ):
        pass


def test_a_repository_that_answers_with_another_version_is_refused(local_git, repo, monkeypatch):
    folder, first, _ = repo
    inner = install_module.subprocess.run

    def lying(command, **kw):
        if "rev-parse" in command:
            return subprocess.CompletedProcess(command, 0, stdout="f" * 40 + "\n", stderr="")
        return inner(command, **kw)

    monkeypatch.setattr(install_module.subprocess, "run", lying)
    with (
        pytest.raises(InstallError, match="did not give the version"),
        fetched_repo(f"file://{folder}", first),
    ):
        pass


def test_a_commit_the_repository_does_not_have_is_an_error_not_a_guess(local_git, repo):
    folder, _, _ = repo
    with (
        pytest.raises(InstallError, match="could not fetch"),
        fetched_repo(f"file://{folder}", "0" * 40),
    ):
        pass


def test_only_https_repositories_are_fetched():
    with pytest.raises(InstallError), fetched_repo("http://github.com/a/b.git", COMMIT):
        pass
    with pytest.raises(InstallError), fetched_repo("git@github.com:a/b.git", COMMIT):
        pass


def test_paths_fixture_is_the_one_the_skills_go_to(paths: Paths):
    assert paths.skills_dir.parent == paths.home
