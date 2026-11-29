"""No tracked file says anything the owner keeps private.

What is private is listed outside the repository (`~/.config/pa-export/config.toml`), and
`scripts/github_export.py` holds every commit against that list before anything goes to GitHub. By
then a slip is already in `origin`'s history, where it cannot be taken back. So the same list is also
held against the files of the working tree every time the tests run on the owner's machine: a slip
is found before it is committed, not after.

Nothing here touches the network. Without the list (CI, somebody else's checkout) there is nothing to
hold the files against, so that one test is skipped; the checking itself is tested on a made-up list.
A finding names the file and the entry number, never what matched.

没有任何被跟踪的文件，说了主人要保密的东西。

保密的东西列在仓库之外（`~/.config/pa-export/config.toml`），`scripts/github_export.py` 在任何东西送去
GitHub 之前，拿每个提交去对照那份清单。那时一处疏忽已经在 `origin` 的历史里，收不回来了。所以每次测试
在主人的机器上运行时，也拿同一份清单去对照工作区里的文件：疏忽在提交之前被发现，而不是之后。

这里没有任何东西碰网络。没有那份清单的地方（CI、别人的检出），就没有可对照的东西，那一个测试被跳过；
检查本身，用一份编出来的清单测试。发现的东西，只报文件和条目的编号，从不报匹配到了什么。
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Looked up now, while HOME is still the real one. / 现在就查好，这时 HOME 还是真的那个。
PRIVATE_LIST = Path(
    os.environ.get("PA_EXPORT_CONFIG") or Path.home() / ".config" / "pa-export" / "config.toml"
)


def _load():
    spec = importlib.util.spec_from_file_location(
        "github_export_for_names", ROOT / "scripts" / "github_export.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ge = _load()


def findings(root: Path, config_path: Path) -> list[str]:
    """What the tracked files of the repository at `root` say that the list at `config_path` keeps
    private, as lines that give the place and the entry, not the words.

    `root` 里被跟踪的文件，说了 `config_path` 的清单要保密的什么，每条给出位置和条目，不给出那些词。
    """
    config = ge.load_config(config_path)
    needles: dict[str, list[bytes]] = {}
    for path in [root / ".env", *config.env_files]:
        if path.is_file():
            for name, values in ge.env_needles(path).items():
                needles.setdefault(name, []).extend(values)
    rules = ge.Rules(config.denylist, needles)
    listing = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True
    ).stdout
    found = []
    for raw in filter(None, listing.split(b"\0")):
        path = root / raw.decode("utf-8", "surrogateescape")
        if not path.is_file():  # tracked, and gone from the working tree
            continue
        labels = {*rules.matching(raw), *rules.matching(path.read_bytes())}
        if labels:
            name = raw.decode("utf-8", "replace")
            found.append(f"{rules.shown(name)}: {', '.join(sorted(labels))}")
    return found


@pytest.mark.skipif(not PRIVATE_LIST.is_file(), reason="no private list on this machine")
def test_no_tracked_file_says_anything_private():
    assert findings(ROOT, PRIVATE_LIST) == []


# ---- the checking itself, on a made-up list ---------------------------------------------------
# ---- 检查本身，用一份编出来的清单 ----
SECRET = "quokka-private-7"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    for args in (["init", "-q"], ["config", "user.email", "t@example.invalid"]):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    return root


def track(root: Path, name: str, content: str | bytes) -> None:
    target = root / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content if isinstance(content, bytes) else content.encode())
    subprocess.run(["git", "add", "--", name], cwd=root, check=True, capture_output=True)


def listing(tmp_path: Path, *patterns: str, env_files: tuple[Path, ...] = ()) -> Path:
    path = tmp_path / "private.toml"
    quoted = ", ".join(f'"{p}"' for p in patterns)
    files = ", ".join(f'"{f}"' for f in env_files)
    path.write_text(f"denylist = [{quoted}]\nenv_files = [{files}]\n", encoding="utf-8")
    return path


def test_a_clean_tree_has_no_finding(repo, tmp_path):
    track(repo, "docs/a.md", "nothing to see here\n")
    assert findings(repo, listing(tmp_path, SECRET)) == []


def test_a_private_word_in_a_file_is_found_by_place_and_entry(repo, tmp_path):
    track(repo, "docs/a.md", f"notes about {SECRET.upper()} again\n")
    track(repo, "docs/b.md", "fine\n")
    found = findings(repo, listing(tmp_path, "unrelated-word", SECRET))
    assert found == ["docs/a.md: denylist entry 2"]
    assert SECRET not in "\n".join(found).lower()


def test_a_private_word_in_a_file_name_is_found_and_the_name_is_not_repeated(repo, tmp_path):
    track(repo, f"docs/{SECRET}.md", "fine\n")
    found = findings(repo, listing(tmp_path, SECRET))
    assert found == ["(a name that is private itself): denylist entry 1"]


def test_a_binary_file_is_looked_into_too(repo, tmp_path):
    track(repo, "static/blob.bin", b"\x00\x01" + SECRET.encode() + b"\xff")
    assert findings(repo, listing(tmp_path, SECRET)) == ["static/blob.bin: denylist entry 1"]


def test_the_value_of_an_env_file_is_found_by_the_name_of_its_variable(repo, tmp_path):
    env = tmp_path / "private.env"
    env.write_text("SOME_TOKEN=the-value-that-must-stay-home\n", encoding="utf-8")
    track(repo, "docs/a.md", "see the-value-that-must-stay-home for details\n")
    found = findings(repo, listing(tmp_path, "unrelated-word", env_files=(env,)))
    assert found == ["docs/a.md: the value of SOME_TOKEN"]


def test_a_file_that_is_tracked_but_gone_is_skipped(repo, tmp_path):
    track(repo, "docs/a.md", f"{SECRET}\n")
    (repo / "docs" / "a.md").unlink()
    assert findings(repo, listing(tmp_path, SECRET)) == []
