"""Running Obsidian's command line: no shell, a small environment, a time limit, a size limit, and
the failure shapes the real program has (found out by running it, not guessed).

运行 Obsidian 的命令行：没有 shell，环境变量很少，有时间限制和大小限制，还有这个真实程序的各种失败形
态（是运行它之后发现的，不是猜的）。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

import pytest

from personal_agent.obsidian import runner
from personal_agent.obsidian.runner import Output, RunnerError, TimedOut

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the fake command line is a script")

SCRIPT = """import json, os, subprocess, sys, time

args = sys.argv[1:]
what = args[0] if args else ""
if what == "echo":
    print(json.dumps({
        "argv": args,
        "cwd": os.path.realpath(os.getcwd()),
        "env": dict(os.environ),
        "stdin": sys.stdin.read(),
    }))
elif what == "error":
    print("Error: Note not found.")
elif what == "exit3":
    print("something broke")
    sys.exit(3)
elif what == "closed":
    print("Unable to find Obsidian. Please make sure Obsidian is running and try again.", file=sys.stderr)
    sys.exit(1)
elif what == "novault":
    print("Vault not found.")
elif what == "slow":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(args[1], "w") as handle:
        handle.write(str(child.pid))
    time.sleep(60)
elif what == "big":
    sys.stdout.write("x" * 8_000_000)
    sys.stdout.flush()
    time.sleep(60)
elif what == "colour":
    sys.stdout.write("\\x1b[1mbold\\x1b[0m\\r\\nline two\\rline three \\x1b]0;title\\x07end\\n")
elif what == "bytes":
    sys.stdout.buffer.write(b"ok \\xff\\xfe done")
"""


@pytest.fixture
def real_tmp(tmp_path):
    """The folder as the program sees it (on macOS /var is a link to /private/var).

    程序看到的文件夹（在 macOS 上 /var 是指向 /private/var 的链接）。
    """
    return os.path.realpath(tmp_path)


@pytest.fixture
def program(tmp_path):
    body = tmp_path / "fake_obsidian.py"
    body.write_text(SCRIPT, encoding="utf-8")
    # A shell wrapper, because a `#!` line cannot hold a path with a space in it
    # 用 shell 包一层，因为 `#!` 行里放不了带空格的路径
    path = tmp_path / "obsidian-cli"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{body}" "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


async def go(program, tmp_path, *arguments, wait=10.0, limit=100_000, source=None):
    return await runner.run(
        program,
        list(arguments),
        cwd=tmp_path,
        timeout_s=wait,
        max_bytes=limit,
        source=source if source is not None else {"PATH": os.environ.get("PATH", "")},
    )


async def test_the_command_is_given_as_separate_arguments_and_nothing_becomes_shell_syntax(
    program, tmp_path
):
    out = await go(program, tmp_path, "echo", "vault=x", "content=a; rm -rf / $(id) `id` | cat")
    seen = json.loads(out.text)
    assert seen["argv"] == ["echo", "vault=x", "content=a; rm -rf / $(id) `id` | cat"]
    assert out.code == 0 and not out.failed and not out.cut


async def test_it_runs_in_the_vault_folder_with_nothing_to_read_on_its_input(
    program, tmp_path, real_tmp
):
    seen = json.loads((await go(program, tmp_path, "echo")).text)
    assert seen["cwd"] == real_tmp
    assert seen["stdin"] == ""


async def test_the_owners_keys_and_tokens_are_not_passed_on(program, tmp_path):
    source = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": "/home/someone",
        "LANG": "en_US.UTF-8",
        "OPENAI_API_KEY": "sk-secret",
        "GITHUB_TOKEN": "ghp_secret",
        "TELEGRAM_BOT_TOKEN": "123:abc",
        "PA_HOME": "/somewhere",
    }
    seen = json.loads((await go(program, tmp_path, "echo", source=source)).text)["env"]
    assert seen["HOME"] == "/home/someone" and seen["LANG"] == "en_US.UTF-8"
    assert seen["TERM"] == "dumb" and seen["NO_COLOR"] == "1"
    assert not {"OPENAI_API_KEY", "GITHUB_TOKEN", "TELEGRAM_BOT_TOKEN", "PA_HOME"} & set(seen)


def test_the_environment_it_is_given_is_a_short_fixed_list():
    given = runner.environment({"PATH": "/bin", "SECRET": "x", "HOME": "/h", "APPDATA": "a"})
    assert given == {"PATH": "/bin", "HOME": "/h", "APPDATA": "a", "TERM": "dumb", "NO_COLOR": "1"}


# ---- the failure shapes -------------------------------------------------------------------------
# ---- 失败的各种形态 ----
async def test_a_command_that_failed_still_exits_zero_and_says_so_in_its_first_words(
    program, tmp_path
):
    out = await go(program, tmp_path, "error")
    assert out.code == 0 and out.failed and not out.not_running
    assert out.problem == "Note not found."


async def test_a_nonzero_exit_is_a_failure_and_the_first_line_is_the_reason(program, tmp_path):
    out = await go(program, tmp_path, "exit3")
    assert out.code == 3 and out.failed and out.problem == "something broke"


async def test_a_closed_obsidian_is_told_apart_from_other_failures(program, tmp_path):
    out = await go(program, tmp_path, "closed")
    assert out.failed and out.not_running and out.code == 1
    assert "Unable to find Obsidian" in out.problem


async def test_a_vault_obsidian_does_not_know_is_a_failure_too(program, tmp_path):
    out = await go(program, tmp_path, "novault")
    assert out.code == 0 and out.failed and out.problem == "Vault not found."


def test_the_reason_is_one_line_and_there_is_always_one():
    assert Output("\n\n  Error: first\nsecond", 1).problem == "first"
    assert Output("", 1).problem == "it gave no answer"
    assert Output("x" * 900, 1).problem == "x" * 300
    assert not Output("Errors are fine in the middle of a note\nError: not at the start", 0).failed
    assert Output("  Error: padded", 0).failed
    # a note that quotes the message is a note, not a closed Obsidian
    quoted = "# Notes\nIt said: Unable to find Obsidian. Please make sure Obsidian is running."
    assert not Output(quoted, 0).not_running
    assert Output(quoted, 1).not_running
    assert Output("Error: Unable to find Obsidian", 0).not_running


# ---- the text that comes back -------------------------------------------------------------------
# ---- 带回来的文字 ----
async def test_colour_codes_and_carriage_returns_are_gone(program, tmp_path):
    out = await go(program, tmp_path, "colour")
    assert out.text == "bold\nline two\nline three end\n"


async def test_bytes_that_are_not_text_are_replaced_not_fatal(program, tmp_path):
    out = await go(program, tmp_path, "bytes")
    assert out.text.startswith("ok ") and out.text.endswith(" done") and "\ufffd" in out.text


# ---- limits -------------------------------------------------------------------------------------
# ---- 限制 ----
async def test_an_answer_that_does_not_come_in_time_is_stopped_with_everything_it_started(
    program, tmp_path
):
    pidfile = tmp_path / "child.pid"
    started = time.monotonic()
    # The program is a Python script that starts another Python: on a busy machine that takes well
    # over half a second, and the child's pid is written only after that. The time given has to be
    # longer than the program needs to get that far, or the test fails for a reason that has
    # nothing to do with the code.
    # 这个程序是一个会再启动一个 Python 的 Python 脚本：机器忙的时候，这要花远不止半秒，而子进程的 pid
    # 是在那之后才写下的。给的时间必须比程序走到那一步所需要的长，不然这个测试会因为和代码无关的原因失败。
    with pytest.raises(TimedOut, match=r"did not answer within 3(\.0)? seconds"):
        await go(program, tmp_path, "slow", str(pidfile), wait=3.0)
    assert time.monotonic() - started < 15
    child = int(pidfile.read_text())
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        await asyncio.sleep(0.05)
    else:
        os.kill(child, 9)
        pytest.fail("the program's child was left running")


async def test_an_answer_longer_than_the_limit_is_cut_and_the_program_stopped(program, tmp_path):
    started = time.monotonic()
    out = await go(program, tmp_path, "big", limit=10_000, wait=20.0)
    assert time.monotonic() - started < 15
    assert out.cut and out.code is None and len(out.text) == 10_000


async def test_a_program_that_cannot_be_started_is_an_error_not_a_crash(tmp_path):
    with pytest.raises(RunnerError, match="could not start"):
        await go(tmp_path / "nothing-here", tmp_path, "echo")
