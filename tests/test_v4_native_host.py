from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import psutil
import pytest
from acp import RequestError
from acp.schema import ToolCallUpdate
from typer.testing import CliRunner

from personal_agent.agent_adapters import cursor, native_process
from personal_agent.agent_adapters.bridge import BridgeError, WorkerBridge
from personal_agent.agent_adapters.codex import (
    APPROVAL_ANSWERS,
    COMMAND_APPROVAL,
    DISPATCH_EFFORT,
    DISPATCH_MODEL,
    DISPATCH_TIER,
    FILE_APPROVAL,
    CodexProvider,
    approval_text,
)
from personal_agent.agent_adapters.cursor import CursorProvider, needs_sign_in, not_started
from personal_agent.agent_adapters.host import (
    AgentHost,
    _worth_sending,
    exclusive_lock,
    native_brief,
    owner_request,
    provider_for,
)
from personal_agent.agent_adapters.host_protocol import NativeCallbacks, NativeRequest
from personal_agent.agent_adapters.native_process import (
    NativeProcess,
    process_identity,
    process_matches,
    process_resolved,
)
from personal_agent.commands.agents import app as agents_cli
from test_v4_agent_bridge import configured, worker_server

FIXTURE = Path(__file__).parent / "fixtures" / "native_protocol_agent.py"


def project(tmp_path):
    path = tmp_path / "project"
    path.mkdir(exist_ok=True)
    return path


def provider(tmp_path, mode):
    command = (sys.executable, str(FIXTURE), mode, str(tmp_path / "wire.jsonl"))
    return CursorProvider(command) if mode.startswith("cursor") else CodexProvider(command)


def callbacks(*, decision=None, cancel=None):
    state, questions, progress = {}, [], []

    async def update(value):
        state.update(value)
        if cancel is not None and "turn_id" in value:
            cancel.set()

    async def ask(identity, text, choices):
        questions.append((identity, text, choices))
        return decision(choices) if callable(decision) else decision

    async def event(text):
        progress.append(text)

    return NativeCallbacks(event, ask, update), state, questions


@pytest.mark.parametrize("mode", ["codex_ok", "cursor_ok"])
async def test_native_stdio_completion_persists_identity_and_stops_group(tmp_path, mode):
    cb, state, _ = callbacks()
    result = await provider(tmp_path, mode).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "succeeded"
    assert result.text == "native result"
    assert state["session_id"]
    assert state["turn_id"]
    assert state["process"]["create_time"]
    assert state["process"]["boot_time"]
    assert state["process_stopped"]
    assert not process_matches(state["process"])


@pytest.mark.parametrize(
    "mode,answer",
    [
        ("codex_permission", "允许"),
        ("cursor_permission", "允许"),
        ("codex_permission", None),
        ("cursor_permission", None),
    ],
)
async def test_native_permission_requires_explicit_answer(tmp_path, mode, answer):
    cb, _, questions = callbacks(decision=answer)
    result = await provider(tmp_path, mode).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == ("succeeded" if answer else "cancelled")
    assert len(questions) == 1
    assert "allow-always" not in questions[0][2]
    assert "acceptForSession" not in questions[0][2]


async def test_cursor_asks_in_plain_words_and_offers_three_answers(tmp_path):
    cb, _, questions = callbacks(decision="允许")
    await provider(tmp_path, "cursor_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert questions == [
        (
            questions[0][0],
            "Cursor 想修改文件：\nwrite controlled file",
            ["允许", "拒绝", "拒绝并停止"],
        )
    ]


@pytest.mark.parametrize(
    "answer,outcome",
    [
        ("允许", {"outcome": "selected", "optionId": "allow-once"}),
        ("拒绝", {"outcome": "selected", "optionId": "reject-once"}),
        ("拒绝并停止", {"outcome": "cancelled"}),
        (None, {"outcome": "cancelled"}),
        # Only the words that were offered count; Cursor's own option names do not.
        # 只有被提供过的词才算数；Cursor 自己的选项名不算。
        ("allow-once", {"outcome": "cancelled"}),
        ("allow-always", {"outcome": "cancelled"}),
        ("", {"outcome": "cancelled"}),
    ],
)
async def test_cursor_is_told_exactly_what_the_person_chose(tmp_path, answer, outcome):
    cb, _, _ = callbacks(decision=answer)
    await provider(tmp_path, "cursor_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    wire = [json.loads(line) for line in (tmp_path / "wire.jsonl").read_text().splitlines()]
    reply = next(item for item in wire if item.get("id") == "approve_a")
    assert reply["result"]["outcome"] == outcome


def tool_call(**fields):
    """A tool call as Cursor sends it inside session/request_permission.

    Cursor 在 session/request_permission 里发来的一次工具调用。
    """
    return ToolCallUpdate.model_validate({"toolCallId": "tool_x", "status": "pending", **fields})


def test_a_cursor_command_is_shown_whole_with_whatever_came_with_it():
    shell = tool_call(
        kind="execute", title="`git status`", rawInput={"command": "git status --short\nls"}
    )
    assert cursor.approval_text(shell) == "Cursor 想运行这条命令：\ngit status --short\nls"
    more = tool_call(
        kind="execute",
        rawInput={"command": "curl example.test", "required_permissions": ["network"]},
    )
    assert cursor.approval_text(more) == (
        'Cursor 想运行这条命令：\ncurl example.test\n\n其他信息：{"required_permissions": ["network"]}'
    )


def test_cursor_file_requests_say_which_files_or_else_what_it_called_them():
    where = tool_call(
        kind="edit", title="Edit", locations=[{"path": "a.txt"}, {"path": "b/c.txt", "line": 3}]
    )
    assert cursor.approval_text(where) == "Cursor 想修改文件：\na.txt\nb/c.txt"
    assert cursor.approval_text(tool_call(kind="delete", title="Remove old.txt")) == (
        "Cursor 想删除文件：\nRemove old.txt"
    )
    assert cursor.approval_text(tool_call(kind="move", locations=[{"path": "x"}])) == (
        "Cursor 想移动或重命名文件：\nx"
    )


# What the real Cursor CLI (2026.11.19) sent when it asked to run `cat hello-cursor.txt` and to
# fetch a page. Not a guess from its documentation: there is no rawInput, the command is only
# the title wrapped in backticks, and the reason is a sentence in `content`.
# 真正的 Cursor CLI（2026.11.19）在要求运行 `cat hello-cursor.txt` 和抓取一个页面时发来的东西。这不
# 是从它的文档猜出来的：没有 rawInput，命令只是用反引号包起来的标题，而原因是 `content` 里的一句话。
REAL_SHELL_REQUEST = {
    "toolCallId": "call-40773ee3-7da1-45d3-92af-d62f6bc2ef3f-1\nfc_3ac33670-e615-43af-bd91-38c041f0c723_1",
    "kind": "execute",
    "status": "pending",
    "title": "`cat hello-cursor.txt`",
    "content": [{"content": {"text": "Not in allowlist: cat", "type": "text"}, "type": "content"}],
}
REAL_FETCH_REQUEST = {
    "toolCallId": "web_fetch_0",
    "kind": "fetch",
    "status": "pending",
    "title": "Fetch https://example.com",
}


# A stand-in for `agent acp` that carries on the way the real one does (seen on Cursor CLI
# 2026.11.19, which the fixture agent in tests/fixtures does not): refusing a step, or answering
# "cancelled", only skips that one tool call. It asks again another way, up to three times, and
# stops only when it is sent session/cancel.
# 一个 `agent acp` 的替身，它像真的那个一样继续下去（见于 Cursor CLI 2026.11.19，tests/fixtures 里的
# 那个 fixture agent 不是这样）：拒绝一步，或者回答“cancelled”，只会跳过那一次工具调用。它会换个方式
# 再问，最多三次，只有在被发送 session/cancel 时才停下。
STUBBORN_CURSOR = """
import json, sys

log, tool_call, options = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
ending = sys.argv[4]
asked, cancelled, prompt_id = 0, False, None


def send(message):
    print(json.dumps({"jsonrpc": "2.0", **message}), flush=True)


def ask():
    global asked
    asked += 1
    send({"id": f"p{asked}", "method": "session/request_permission",
          "params": {"sessionId": "s1", "toolCall": tool_call, "options": options}})


def finish():
    send({"id": prompt_id, "result": {"stopReason": "cancelled" if cancelled else ending}})


for raw in sys.stdin:
    with open(log, "a", encoding="utf-8") as output:
        output.write(raw)
    message = json.loads(raw)
    method = message.get("method")
    if method == "initialize":
        send({"id": message["id"], "result": {"protocolVersion": 1, "agentCapabilities": {}}})
    elif method == "session/new":
        send({"id": message["id"], "result": {"sessionId": "s1"}})
    elif method == "session/prompt":
        prompt_id = message["id"]
        ask()
    elif method == "session/cancel":
        cancelled = True
        finish()
    elif str(message.get("id", "")).startswith("p") and "result" in message:
        if cancelled:
            continue
        if message["result"]["outcome"].get("optionId") == "allow-once" or asked == 3:
            finish()
        else:
            ask()
"""

ONE_TIME_OPTIONS = [
    {"optionId": "allow-once", "kind": "allow_once", "name": "Allow"},
    {"optionId": "allow-always", "kind": "allow_always", "name": "Allow always"},
    {"optionId": "reject-once", "kind": "reject_once", "name": "Reject"},
]


async def stubborn_run(
    tmp_path, answer, tool_call=None, options=ONE_TIME_OPTIONS, ending="end_turn", cancel=None
):
    script = tmp_path / "stubborn_cursor.py"
    script.write_text(STUBBORN_CURSOR)
    command = (
        sys.executable,
        str(script),
        str(tmp_path / "wire.jsonl"),
        json.dumps(tool_call or REAL_SHELL_REQUEST),
        json.dumps(options),
        ending,
    )
    cb, _, questions = callbacks(decision=answer)
    result = await CursorProvider(command).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, cancel or asyncio.Event()
    )
    wire = [json.loads(line) for line in (tmp_path / "wire.jsonl").read_text().splitlines()]
    replies = [
        item["result"]["outcome"] for item in wire if str(item.get("id", "")).startswith("p")
    ]
    return result, questions, replies, any(item.get("method") == "session/cancel" for item in wire)


@pytest.mark.parametrize("answer", ["拒绝并停止", None, "", "allow-once"])
async def test_stopping_ends_the_whole_turn_because_cursor_would_find_another_way(tmp_path, answer):
    result, questions, replies, cancel_sent = await stubborn_run(tmp_path, answer)
    assert result.status == "cancelled"
    assert result.text == "Cursor 已经停下，这次任务没有继续。"
    # Cursor is told to stop, and is not asked again after that.
    # Cursor 被告知停下，在那之后不会再被询问。
    assert cancel_sent
    assert len(questions) == 1
    assert all(reply == {"outcome": "cancelled"} for reply in replies)


async def test_refusing_skips_the_one_step_and_the_turn_goes_on(tmp_path):
    result, questions, replies, cancel_sent = await stubborn_run(tmp_path, "拒绝")
    assert result.status == "succeeded"
    # Cursor wrote nothing at the end, and the page is told so in words.
    # Cursor 在最后什么也没写，而页面用话说明了这一点。
    assert result.text == "Cursor 做完了，但没有留下文字说明。"
    assert not cancel_sent
    # It asked three times, another way each time, and every answer was the same refusal.
    # 它问了三次，每次换一种方式，而每个回答都是同一个拒绝。
    assert len(questions) == 3
    assert replies == [{"outcome": "selected", "optionId": "reject-once"}] * 3


async def test_allowing_lets_that_step_run_and_cancels_nothing(tmp_path):
    result, questions, replies, cancel_sent = await stubborn_run(tmp_path, "允许")
    assert result.status == "succeeded"
    assert not cancel_sent
    assert len(questions) == 1
    assert replies == [{"outcome": "selected", "optionId": "allow-once"}]


async def test_a_turn_that_ends_for_any_other_reason_is_said_to_have_stopped_short(tmp_path):
    result, _, _, _ = await stubborn_run(tmp_path, "允许", ending="max_tokens")
    assert result.status == "failed"
    assert result.text == "Cursor 没有做完就停了（原因：max_tokens）。"


async def test_a_task_cancelled_before_it_was_sent_says_so(tmp_path):
    cancel = asyncio.Event()
    cancel.set()
    result, questions, _, _ = await stubborn_run(tmp_path, "允许", cancel=cancel)
    assert result.status == "cancelled"
    assert result.text == "任务还没发给 Cursor 就被取消了。"
    assert questions == []


async def test_a_request_too_long_to_read_is_not_asked_and_ends_the_turn(tmp_path):
    long_command = {**REAL_SHELL_REQUEST, "title": "`" + "x" * 45_000 + "`"}
    result, questions, _, cancel_sent = await stubborn_run(tmp_path, "允许", long_command)
    assert result.status == "cancelled"
    assert questions == []
    assert cancel_sent


async def test_a_request_with_no_one_time_answer_is_not_asked_and_ends_the_turn(tmp_path):
    always_only = [option for option in ONE_TIME_OPTIONS if option["kind"] == "allow_always"]
    result, questions, _, cancel_sent = await stubborn_run(tmp_path, "允许", options=always_only)
    assert result.status == "cancelled"
    assert questions == []
    assert cancel_sent


def test_a_command_the_real_cursor_sends_only_as_its_title_is_shown_as_a_command():
    text = cursor.approval_text(ToolCallUpdate.model_validate(REAL_SHELL_REQUEST))
    assert text == (
        "Cursor 想运行这条命令：\ncat hello-cursor.txt\n\n原因：不在 Cursor 的允许清单里：cat"
    )


def test_a_title_comes_off_with_exactly_one_backtick_a_side():
    # A command that itself starts and ends with a backtick must not lose them.
    # 一条本身以反引号开头和结尾的命令，不能丢掉它们。
    assert cursor.approval_text(tool_call(kind="execute", title="``date``")) == (
        "Cursor 想运行这条命令：\n`date`"
    )
    # Several commands, with backticks of their own inside, come out exactly as written.
    # 几条命令，各自里面带着反引号，原样不动地出来。
    script = "echo one\necho \\`date\\` | cat\necho done"
    assert cursor.approval_text(tool_call(kind="execute", title=f"`{script}`")) == (
        f"Cursor 想运行这条命令：\n{script}"
    )


def sentence(text):
    return {"type": "content", "content": {"type": "text", "text": text}}


def test_what_cursor_says_about_why_it_asks_is_passed_on_in_the_order_it_came():
    text = cursor.approval_text(
        tool_call(
            kind="execute",
            title="`curl x.test | jq`",
            content=[
                sentence("Not in allowlist: curl, jq"),
                sentence("   "),
                sentence(" Needs network access "),
            ],
        )
    )
    assert text == (
        "Cursor 想运行这条命令：\ncurl x.test | jq"
        "\n\n原因：不在 Cursor 的允许清单里：curl, jq；Needs network access"
    )


def test_what_came_with_a_command_that_is_not_a_sentence_is_shown_not_dropped():
    text = cursor.approval_text(
        tool_call(
            kind="execute",
            title="`make`",
            content=[sentence("Not in allowlist: make"), {"type": "terminal", "terminalId": "t_1"}],
        )
    )
    assert text.startswith(
        "Cursor 想运行这条命令：\nmake\n\n原因：不在 Cursor 的允许清单里：make\n\n其他信息："
    )
    shown = json.loads(text.split("其他信息：")[1])
    assert shown == {"content": [{"type": "terminal", "terminalId": "t_1"}]}


def test_a_page_cursor_wants_to_fetch_is_named():
    text = cursor.approval_text(ToolCallUpdate.model_validate(REAL_FETCH_REQUEST))
    assert text == "Cursor 想访问这个网址：\nhttps://example.com"
    # The address Cursor sends as its input is the one that counts, not what it titled the call.
    # Cursor 作为输入发来的那个地址才算数，而不是它给这次调用起的标题。
    both = tool_call(
        kind="fetch", title="Fetch https://title.test", rawInput={"url": " https://input.test/a "}
    )
    assert cursor.approval_text(both) == "Cursor 想访问这个网址：\nhttps://input.test/a"


@pytest.mark.parametrize(
    "fields",
    [
        {"kind": "fetch", "title": "Search the web for cats"},
        {"kind": "fetch", "title": "Fetch ftp://example.test/a"},
        # Words after the address are not part of an address; they are shown as they came.
        # 地址后面的词，不是地址的一部分；它们照它们到来的样子显示。
        {"kind": "fetch", "title": "Fetch https://example.test/a and then more"},
        {"kind": "fetch", "rawInput": {"url": ["https://example.test/a"]}},
        {"kind": "execute", "rawInput": {"command": ["git", "status"]}},
        {"kind": "execute", "rawInput": {"command": "   "}},
        # A title is a command only when backticks wrap all of it and there is something inside.
        # 一个标题，只有在反引号包住它的全部、而且里面有东西时，才是一条命令。
        {"kind": "execute", "title": "`unfinished"},
        {"kind": "execute", "title": "unstarted`"},
        {"kind": "execute", "title": "Run it"},
        {"kind": "execute", "title": "``"},
        {"kind": "execute", "title": "` `"},
        {"kind": "other", "title": "Web search: cats"},
        {"kind": "edit"},
        {},
    ],
)
def test_what_cursor_asks_that_is_not_recognised_is_shown_as_it_arrived(fields):
    lines = cursor.approval_text(tool_call(**fields)).split("\n")
    assert lines[0] == "Cursor 请求批准："
    # Cursor's own one-line title leads when there is one; then everything it sent, unchanged.
    # Cursor 自己的一行标题，有就排在前面；然后是它发来的所有内容，原样不动。
    if fields.get("title"):
        assert lines[1] == fields["title"]
        assert lines[2] == ""
    shown = json.loads(lines[-1])
    assert shown["toolCallId"] == "tool_x"
    assert shown.get("rawInput") == fields.get("rawInput")
    assert shown.get("title") == fields.get("title")


async def test_codex_asks_in_plain_words_and_offers_three_answers(tmp_path):
    cb, _, questions = callbacks(decision="允许")
    await provider(tmp_path, "codex_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert questions == [
        (
            questions[0][0],
            "Codex 想运行这条命令：\necho safe-fixture",
            ["允许", "拒绝", "拒绝并停止"],
        )
    ]
    assert APPROVAL_ANSWERS == {"允许": "accept", "拒绝": "decline", "拒绝并停止": "cancel"}


@pytest.mark.parametrize(
    "answer,decision",
    [
        ("允许", "accept"),
        ("拒绝", "decline"),
        ("拒绝并停止", "cancel"),
        (None, "cancel"),
        # Only the words that were offered count; anything else stops the attempt.
        # 只有被提供过的词才算数；别的任何东西，都会停下这次尝试。
        ("accept", "cancel"),
        ("acceptForSession", "cancel"),
        ("", "cancel"),
    ],
)
async def test_codex_is_told_exactly_what_the_person_chose(tmp_path, answer, decision):
    cb, _, _ = callbacks(decision=answer)
    await provider(tmp_path, "codex_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    sent = [json.loads(line) for line in (tmp_path / "wire.jsonl").read_text().splitlines()]
    assert [item["result"] for item in sent if item.get("id") == "approve_a"] == [
        {"decision": decision}
    ]


async def test_an_approval_answered_after_the_attempt_was_cancelled_is_not_granted(tmp_path):
    cancel = asyncio.Event()
    cb, _, _ = callbacks()

    async def answer_while_cancelling(identity, text, choices):
        cancel.set()
        return "允许"

    cb = NativeCallbacks(cb.progress, answer_while_cancelling, cb.state)
    result = await provider(tmp_path, "codex_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, cancel
    )
    assert result.status == "cancelled"
    sent = [json.loads(line) for line in (tmp_path / "wire.jsonl").read_text().splitlines()]
    assert [item["result"] for item in sent if item.get("id") == "approve_a"] == [
        {"decision": "cancel"}
    ]


def host_command(tmp_path, *options):
    return CliRunner().invoke(
        agents_cli,
        ["--home", str(tmp_path / "home"), "host", "--cwd", str(tmp_path), *options],
    )


def test_the_host_command_takes_the_flags_for_codex_alone(tmp_path):
    program = tmp_path / "agent"
    program.write_text("#!/bin/sh\n")
    program.chmod(0o755)
    result = host_command(
        tmp_path, "--provider", "cursor", "--executable", str(program), "--model", DISPATCH_MODEL
    )
    assert result.exit_code == 1
    assert "only apply to codex" in result.output
    result = host_command(
        tmp_path, "--provider", "codex", "--executable", str(program), "--effort", "very high"
    )
    assert result.exit_code == 1
    assert "--effort takes a plain name" in result.output
    # Both stopped before touching the connection, so no task could have been claimed.
    # 两者都在碰连接之前就停了，所以不可能有任务被认领。
    assert not (tmp_path / "home").exists()


@pytest.mark.parametrize("provider_name,program", [("codex", "codex"), ("cursor", "agent")])
def test_the_host_says_at_once_when_the_program_cannot_be_found(
    tmp_path, monkeypatch, provider_name, program
):
    nothing = tmp_path / "nothing"
    nothing.mkdir()
    monkeypatch.setenv("PATH", str(nothing))
    result = host_command(tmp_path, "--provider", provider_name)
    assert result.exit_code == 1
    assert f"Cannot find '{program}' on this computer." in result.output
    assert "--executable" in result.output
    # It stopped before touching the connection, so no task could have been claimed.
    # 它在碰连接之前就停了，所以不可能有任务被认领。
    assert not (tmp_path / "home").exists()


def test_a_program_given_by_path_is_the_one_that_is_looked_for(tmp_path, monkeypatch):
    nothing = tmp_path / "nothing"
    nothing.mkdir()
    monkeypatch.setenv("PATH", str(nothing))
    missing = tmp_path / "elsewhere" / "codex"
    result = host_command(tmp_path, "--provider", "codex", "--executable", str(missing))
    assert result.exit_code == 1
    assert f"Cannot find '{missing}' on this computer." in result.output
    present = tmp_path / "codex"
    present.write_text("#!/bin/sh\n")
    present.chmod(0o755)
    result = host_command(tmp_path, "--provider", "codex", "--executable", str(present))
    assert "Cannot find" not in result.output


def test_a_provider_that_starts_no_other_program_is_not_asked_for_one(tmp_path, monkeypatch):
    nothing = tmp_path / "nothing"
    nothing.mkdir()
    monkeypatch.setenv("PATH", str(nothing))
    result = host_command(tmp_path, "--provider", "personal_agent")
    assert "Cannot find" not in result.output


IDS = {"threadId": "t_1", "turnId": "u_1", "itemId": "i_1", "startedAtMs": 1}


def test_a_command_approval_names_the_command_the_place_and_the_reason():
    text = approval_text(
        COMMAND_APPROVAL,
        {
            **IDS,
            "approvalId": None,
            "availableDecisions": ["accept", "cancel"],
            "command": "git status --short",
            "commandActions": [{"type": "unknown", "command": "git status --short"}],
            "cwd": "/work/attempt_1",
            "environmentId": "local",
            "kind": "command",
            "proposedExecpolicyAmendment": ["git", "status"],
            "reason": "check the tree",
        },
    )
    assert text == (
        "Codex 想运行这条命令：\ngit status --short\n\n在这个目录里：/work/attempt_1\n原因：check the tree"
    )


def test_a_command_is_shown_whole_however_long():
    command = "echo " + "x" * 3500 + "\necho second line"
    assert approval_text(COMMAND_APPROVAL, {**IDS, "command": command}).startswith(
        "Codex 想运行这条命令：\n" + command
    )


def test_a_request_to_use_the_network_says_where_to():
    text = approval_text(
        COMMAND_APPROVAL,
        {
            **IDS,
            "command": "curl example.test",
            "networkApprovalContext": {"host": "example.test", "protocol": "https"},
        },
    )
    assert text.endswith('需要联网：{"host": "example.test", "protocol": "https"}')


def test_what_codex_adds_that_this_code_does_not_know_is_still_shown():
    extra = {"additionalPermissions": {"fileSystem": {"write": ["/etc"]}}}
    text = approval_text(COMMAND_APPROVAL, {**IDS, "command": "ls", **extra, "nothing": None})
    assert (
        text
        == 'Codex 想运行这条命令：\nls\n\n其他信息：{"additionalPermissions": {"fileSystem": {"write": ["/etc"]}}}'
    )
    assert "nothing" not in text
    changes = approval_text(FILE_APPROVAL, {**IDS, "diff": "+a"})
    assert changes == 'Codex 想修改文件。\n\n其他信息：{"diff": "+a"}'


@pytest.mark.parametrize(
    "params",
    [
        {**IDS, "kind": "writeStdin", "command": "ls"},
        {**IDS, "kind": "humanCommand", "command": "ls"},
        {**IDS},
        {**IDS, "command": "   "},
        {**IDS, "command": ["ls"]},
    ],
)
def test_a_command_request_in_a_shape_it_does_not_know_is_shown_as_sent(params):
    text = approval_text(COMMAND_APPROVAL, params)
    head, body = text.split("\n", 1)
    assert head == "Codex 请求批准（item/commandExecution/requestApproval）："
    assert json.loads(body) == params


def test_a_file_change_approval_names_the_range_and_the_reason():
    assert approval_text(FILE_APPROVAL, IDS) == "Codex 想修改文件。"
    assert approval_text(FILE_APPROVAL, {**IDS, "grantRoot": "/work", "reason": "to write"}) == (
        "Codex 想修改文件。\n想要写入的范围：/work\n原因：to write"
    )


def test_any_other_request_is_shown_as_sent():
    assert approval_text("item/other/request", {"a": 1}) == (
        'Codex 请求批准（item/other/request）：\n{"a": 1}'
    )


@pytest.mark.parametrize("mode", ["codex_cancel", "cursor_cancel"])
async def test_native_cancel_requires_terminal_notification_not_send_ack(tmp_path, mode):
    cancel = asyncio.Event()
    cb, state, _ = callbacks(cancel=cancel)
    result = await provider(tmp_path, mode).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, cancel
    )
    assert result.status == "cancelled"
    assert state["native_terminal"] in {"cancelled", "interrupted"}
    assert state["process_stopped"]


async def test_cursor_documented_extensions_use_sdk_and_human_answers(tmp_path):
    cb, _, questions = callbacks(decision=lambda choices: choices[0])
    result = await provider(tmp_path, "cursor_extensions").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "succeeded"
    assert len(questions) == 2


async def test_codex_wire_requests_match_cli_generated_official_schemas(tmp_path):
    cb, _, _ = callbacks(decision="允许")
    await provider(tmp_path, "codex_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    schemas = {
        "initialize": "InitializeParams",
        "thread/start": "ThreadStartParams",
        "turn/start": "TurnStartParams",
    }
    for line in (tmp_path / "wire.jsonl").read_text().splitlines():
        item = json.loads(line)
        assert "jsonrpc" not in item
        if item.get("method") in schemas:
            schema = json.loads(
                (FIXTURE.parent / "codex_schema" / (schemas[item["method"]] + ".json")).read_text()
            )
            jsonschema.validate(item["params"], schema)
        if item.get("id") == "approve_a":
            schema = json.loads(
                (
                    FIXTURE.parent / "codex_schema" / "CommandExecutionRequestApprovalResponse.json"
                ).read_text()
            )
            jsonschema.validate(item["result"], schema)


def wire_requests(tmp_path):
    lines = (tmp_path / "wire.jsonl").read_text().splitlines()
    return {
        item["method"]: item["params"]
        for item in map(json.loads, lines)
        if item.get("method") in {"thread/start", "turn/start"}
    }


def check_against_official_schema(method, params):
    name = {"thread/start": "ThreadStartParams", "turn/start": "TurnStartParams"}[method]
    schema = json.loads((FIXTURE.parent / "codex_schema" / f"{name}.json").read_text())
    jsonschema.validate(params, schema)


async def test_a_dispatched_codex_task_names_its_model_effort_and_tier_with_its_own_requests(
    tmp_path,
):
    cb, _, _ = callbacks(decision="允许")
    command = (sys.executable, str(FIXTURE), "codex_permission", str(tmp_path / "wire.jsonl"))
    await CodexProvider(command, model="gpt-6.2-sol", effort="high", service_tier="priority").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    sent = wire_requests(tmp_path)
    assert sent["thread/start"]["model"] == "gpt-6.2-sol"
    assert sent["turn/start"]["model"] == "gpt-6.2-sol"
    assert sent["turn/start"]["effort"] == "high"
    # The tier rides with the turn, which is where Codex reads it for "this turn and the ones after".
    # 服务档跟着这一轮走：Codex 从这里读“这一轮和之后的各轮”该用哪一档。
    assert sent["turn/start"]["serviceTier"] == "priority"
    assert "serviceTier" not in sent["thread/start"]
    for method, params in sent.items():
        check_against_official_schema(method, params)


async def test_a_codex_provider_that_is_given_nothing_names_nothing(tmp_path):
    cb, _, _ = callbacks(decision="允许")
    await provider(tmp_path, "codex_permission").run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    for params in wire_requests(tmp_path).values():
        assert "model" not in params
        assert "effort" not in params
        assert "serviceTier" not in params


def test_only_codex_gets_a_model_an_effort_and_a_tier_and_only_when_dispatching():
    assert (DISPATCH_MODEL, DISPATCH_EFFORT, DISPATCH_TIER) == ("gpt-6.2-sol", "high", "priority")
    ours = provider_for("codex")
    assert (ours.model, ours.effort, ours.service_tier) == (
        DISPATCH_MODEL,
        DISPATCH_EFFORT,
        DISPATCH_TIER,
    )
    # "default" hands the choice back to Codex; anything else is passed on as written.
    # “default” 把选择交还给 Codex；别的任何值，都按写的原样传过去。
    own = provider_for("codex", model="Default", effort="default", tier="Default")
    assert (own.model, own.effort, own.service_tier) == (None, None, None)
    other = provider_for("codex", model="gpt-6.2-sol", effort="xhigh", tier="flex")
    assert (other.model, other.effort, other.service_tier) == ("gpt-6.2-sol", "xhigh", "flex")
    # Codex's own name for Fast mode on the wire is `priority`; both spellings are accepted.
    # Codex 在传输层给 Fast 模式起的名字是 `priority`；两种写法都认。
    assert provider_for("codex", tier="fast").service_tier == "priority"
    assert provider_for("codex", tier="priority").service_tier == "priority"
    for bad in ("", "gpt 6", "x;y", "-model", "a" * 65):
        with pytest.raises(BridgeError):
            provider_for("codex", model=bad)
        with pytest.raises(BridgeError):
            provider_for("codex", effort=bad)
    for bad in ("", "turbo", "ultrafast", "fast;x"):
        with pytest.raises(BridgeError, match="--tier"):
            provider_for("codex", tier=bad)
    for name in ("cursor", "personal_agent"):
        assert not hasattr(provider_for(name), "model")
        for flags in ({"model": DISPATCH_MODEL}, {"effort": DISPATCH_EFFORT}, {"tier": "fast"}):
            with pytest.raises(BridgeError, match="only apply to codex"):
                provider_for(name, **flags)


# A stand-in for `codex app-server` whose turn ends as "failed", with whatever `error` it is given:
# what Codex says about why (a model at capacity, a refused request) is the first thing to look at.
# 一个 `codex app-server` 的替身，它的一轮以“failed”结束，带着给它的任何 `error`：Codex 说明原因的那
# 句话（一个满载的模型，一个被拒绝的请求），是第一个该看的东西。
FAILING_CODEX = """
import json, sys

error = json.loads(sys.argv[1])


def send(value):
    print(json.dumps(value), flush=True)


for raw in sys.stdin:
    message = json.loads(raw)
    method, identity = message.get("method"), message.get("id")
    if method == "initialize":
        send({"id": identity, "result": {"userAgent": "fake-test"}})
    elif method == "thread/start":
        send({"id": identity, "result": {"thread": {"id": "thread_a"}}})
    elif method == "turn/start":
        turn = {"id": "turn_a", "status": "inProgress", "items": []}
        send({"id": identity, "result": {"turn": turn}})
        turn = {"id": "turn_a", "status": "failed", "items": [], "error": error}
        send({"method": "turn/completed", "params": {"threadId": "thread_a", "turn": turn}})
"""
FAILED = "Native turn reported failure. Inspect its native session for details."


@pytest.mark.parametrize(
    ("error", "said"),
    [
        ({"message": "  The model is at capacity.  "}, " Codex said: The model is at capacity."),
        ({"message": "x" * 900}, " Codex said: " + "x" * 500),
        ({"message": "   "}, ""),
        ({"code": 5}, ""),
        (None, ""),
        ("not an object", ""),
    ],
)
async def test_a_failed_codex_turn_says_what_codex_said_when_it_said_anything(
    tmp_path, error, said
):
    program = tmp_path / "failing_codex.py"
    program.write_text(FAILING_CODEX, encoding="utf-8")
    cb, _, _ = callbacks()
    result = await CodexProvider((sys.executable, str(program), json.dumps(error))).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "failed"
    assert result.text == FAILED + said


@pytest.mark.parametrize("mode", ["codex_eof", "cursor_eof"])
async def test_eof_after_native_start_stays_unknown(tmp_path, mode):
    cb, state, _ = callbacks()
    result = await provider(tmp_path, mode).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "unknown"
    assert state["process_stopped"]


# A stand-in for `agent acp` that answers the way the real one does when nobody is signed in
# (seen on Cursor CLI 2026.11.19): it starts, then refuses `session/new` with ACP's
# "authentication required" error.
# 一个 `agent acp` 的替身，它在没有人登录时，像真的那个一样回答（见于 Cursor CLI 2026.11.19）：它启
# 动，然后用 ACP 的“authentication required”错误拒绝 `session/new`。
SIGNED_OUT_CURSOR = """
import json, sys

log, code, message = sys.argv[1], int(sys.argv[2]), sys.argv[3]
for raw in sys.stdin:
    with open(log, "a", encoding="utf-8") as output:
        output.write(raw)
    request = json.loads(raw)
    method = request.get("method")
    if method == "initialize":
        answer = {"result": {"protocolVersion": 1, "agentCapabilities": {},
                             "authMethods": [{"id": "cursor_login", "name": "Cursor Login"}]}}
    elif method == "session/new":
        answer = {"error": {"code": code, "message": message}}
    else:
        answer = {"error": {"code": -32601, "message": "Method not found"}}
    if "id" in request:
        print(json.dumps({"jsonrpc": "2.0", "id": request["id"], **answer}), flush=True)
"""


def refusing_cursor(tmp_path, code=-32000, message="Authentication required"):
    script = tmp_path / "refusing_cursor.py"
    script.write_text(SIGNED_OUT_CURSOR)
    command = (sys.executable, str(script), str(tmp_path / "wire.jsonl"), str(code), message)
    return CursorProvider(command)


async def test_cursor_that_is_not_signed_in_has_not_started_the_task(tmp_path):
    cb, state, questions = callbacks()
    result = await refusing_cursor(tmp_path).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "failed"
    assert "agent login" in result.text
    assert "任务还没开始" in result.text
    assert state["process_stopped"]
    assert not {"session_id", "turn_id", "native_terminal"} & set(state)
    assert questions == []
    # Signing in is the owner's step. The Host never calls `authenticate` (it can open a
    # browser, or replace the saved login), and it never sends the task.
    # 登录是主人的一步。Host 从不调用 `authenticate`（它可能打开浏览器，或者替换已保存的登录），也从
    # 不发送任务。
    wire = (tmp_path / "wire.jsonl").read_text().splitlines()
    assert [json.loads(line)["method"] for line in wire] == ["initialize", "session/new"]


@pytest.mark.parametrize(
    "code,message",
    [
        (-32603, "Internal error"),
        (-32602, "Invalid params"),
        # Sharing a code, or a word, with the sign-in refusal is not the sign-in refusal.
        # 和登录拒绝共用一个代码，或者一个词，并不等于就是登录拒绝。
        (-32000, "No room"),
        (-32603, "Authentication service down"),
    ],
)
async def test_any_other_refusal_before_the_task_is_sent_says_what_cursor_said(
    tmp_path, code, message
):
    cb, _, _ = callbacks()
    result = await refusing_cursor(tmp_path, code, message).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "failed"
    assert message in result.text
    assert result.text.endswith("任务还没开始。")
    # Only the sign-in refusal earns the sign-in advice, not every error that shares its code.
    # 只有登录拒绝，才得到登录的建议，而不是每一个和它共用代码的错误。
    assert "agent login" not in result.text


async def test_cursor_that_exits_at_once_has_not_started_the_task(tmp_path):
    cb, state, _ = callbacks()
    result = await CursorProvider((sys.executable, "-c", "raise SystemExit(3)")).run(
        NativeRequest("fixture", tmp_path, tmp_path, "run_a"), cb, asyncio.Event()
    )
    assert result.status == "failed"
    assert "一启动就退出" in result.text
    assert state["process_stopped"]


# Written out here on purpose: a test that read the list from the code could not notice a
# phrase going missing from it.
# 有意在这里写出来：一个从代码里读取清单的测试，注意不到一个短语从里面消失了。
@pytest.mark.parametrize(
    "phrase",
    [
        "auth required",
        "authentication required",
        "authorization required",
        "credential required",
        "credentials required",
        "token required",
        "login required",
    ],
)
def test_cursor_asking_to_sign_in_in_any_of_the_usual_words_gets_the_sign_in_advice(phrase):
    for text in (phrase, phrase.capitalize(), f"Error: {phrase.upper()}."):
        assert "agent login" in not_started(RequestError(-32000, text))


@pytest.mark.parametrize(
    "data",
    [{"authRequired": True}, {"methodId": "cursor_login"}, {"methods": [{"id": "cursor_login"}]}],
)
def test_a_refusal_that_says_in_its_data_that_sign_in_is_needed_is_taken_at_its_word(data):
    assert "agent login" in not_started(RequestError(-32000, "Request failed", data))


@pytest.mark.parametrize(
    "error",
    [
        # Sharing the words, or the code, is not enough.
        # 共用这些词，或者这个代码，还不够。
        RequestError(-32603, "Login required"),
        RequestError(-32000, "No room"),
        RequestError(
            -32000, "Request failed", {"authRequired": False, "methodId": "", "methods": []}
        ),
        RequestError(-32000, "Request failed", "authRequired"),
        RequestError(-32000, "Request failed", ["methods"]),
        ValueError("Login required"),
    ],
)
def test_a_refusal_that_is_not_about_signing_in_does_not_get_the_sign_in_advice(error):
    assert "agent login" not in not_started(error)
    assert not needs_sign_in(error)


def test_each_reason_cursor_did_not_start_is_said_in_its_own_words():
    assert "30 秒" in not_started(TimeoutError())
    assert "一启动就退出" in not_started(BrokenPipeError())
    assert not_started(RuntimeError("  boom  ")) == "Cursor 没能开始这个任务：boom。任务还没开始。"
    assert not_started(RuntimeError("")) == "Cursor 没能开始这个任务，任务还没开始。"
    assert len(not_started(RuntimeError("x" * 500))) < 260


async def test_signed_out_cursor_is_reported_as_failed_and_the_host_can_take_the_next_task(
    tmp_path,
):
    with worker_server() as (url, server):
        server["kind"] = "cursor"
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home),
            refusing_cursor(tmp_path),
            provider_name="cursor",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        assert (await host.run_once())["state"] == "result_reported"
        assert server["result"]["status"] == "failed"
        assert "agent login" in server["result"]["text"]
        # Nothing ran, so signing in and trying again is safe. An "unknown" outcome would have
        # left this Host refusing the next task as unresolved.
        # 什么都没有运行，所以登录后再试一次是安全的。一个“unknown”的结果，会让这个 Host 把下一个任
        # 务，当成未解决的而拒绝。
        assert host.journal["phase"] == "reported"


async def test_host_actual_http_executes_once_and_recovers_only_report(tmp_path):
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_ok"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        server["drop_result"] = True
        with pytest.raises(BridgeError):
            await host.run_once()
        calls_before = (tmp_path / "wire.jsonl").read_text().count('"method": "turn/start"')
        restored = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_ok"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        assert (await restored.run_once())["state"] == "result_reported"
        assert (
            (tmp_path / "wire.jsonl").read_text().count('"method": "turn/start"')
            == calls_before
            == 1
        )
        assert len(server["claims"]) == 1


async def test_a_host_in_a_plain_directory_takes_task_after_task_and_leaves_the_directory_alone(
    tmp_path,
):
    with worker_server() as (url, server):
        server["fresh_attempts"] = True
        home = configured(tmp_path, url)
        directory = project(tmp_path)
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_ok"),
            provider_name="codex",
            cwd=directory,
            allow_direct_workdir=True,
        )
        for _ in range(3):
            server["result"] = None
            assert (await host.run_once())["state"] == "result_reported"
            assert server["result"]["status"] == "succeeded"
        assert len(server["claims"]) == 3
        # Not even the folder every task's input files go in is left in the person's directory.
        # 连每个任务的输入文件所放的那个文件夹，都不会留在这个人的目录里。
        assert list(directory.iterdir()) == []


async def test_unknown_host_execution_cannot_be_restarted_or_given_new_nonce(tmp_path):
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_eof"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        with pytest.raises(BridgeError, match="unknown"):
            await host.run_once()
        with pytest.raises(BridgeError, match="unresolved"):
            await host.run_once()
        assert len(server["claims"]) == 1
        assert (tmp_path / "wire.jsonl").read_text().count('"method": "turn/start"') == 1


def test_profile_lock_and_pid_reuse_are_not_ownership(tmp_path):
    with exclusive_lock(tmp_path / "lock"), pytest.raises(BridgeError, match="owns"):  # noqa: SIM117 — the second acquisition must fail while the first lock is held
        with exclusive_lock(tmp_path / "lock"):
            pass
    identity = process_identity(os.getpid())
    assert process_matches(identity)
    assert not process_matches({**identity, "create_time": identity["create_time"] - 1})


async def test_process_group_cleanup_stops_descendants_and_removes_worker_secret(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PRIVATE_WORKER_TEST_TOKEN", "not-for-native-agent")
    script = tmp_path / "child.py"
    script.write_text(
        "import subprocess,sys,time,os\nassert 'PRIVATE_WORKER_TEST_TOKEN' not in os.environ\np=subprocess.Popen([sys.executable,'-c','import time,signal;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)'], start_new_session=True)\nprint(p.pid,flush=True)\ntime.sleep(60)\n"
    )
    cb, state, _ = callbacks()
    native = await NativeProcess.start(
        (sys.executable, str(script)),
        NativeRequest("fixture", tmp_path, tmp_path, "run_a", "PRIVATE_WORKER_TEST_TOKEN"),
        cb,
    )
    child_pid = int(await native.process.stdout.readline())
    identity = process_identity(child_pid)
    assert await native.close(grace_s=0.1)
    assert not process_matches(identity)
    assert state["process_stopped"]
    assert state["descendants"]
    assert state["forced_kill"]


def test_macos_identity_branch_uses_creation_and_boot_times(tmp_path, monkeypatch):
    monkeypatch.setattr(native_process.sys, "platform", "darwin")
    identity = process_identity(os.getpid())
    assert "start_ticks" not in identity
    assert identity["create_time"]
    assert process_matches(identity)


def macos_getpgid(monkeypatch):
    """macOS answers getpgid() for a process that has exited but is not yet collected with
    "no such process"; Linux still names its group. Make this machine answer like a Mac.

    macOS 对一个已经退出、但还没被回收的进程，用“no such process”回答 getpgid()；Linux 依然会说出它
    的进程组。让这台机器像 Mac 那样回答。
    """
    real = os.getpgid

    def getpgid(pid):
        with contextlib.suppress(psutil.NoSuchProcess):
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                raise ProcessLookupError(3, "No such process")
        return real(pid)

    monkeypatch.setattr(native_process.os, "getpgid", getpgid)


def wait_until_zombie(pid):
    deadline = time.monotonic() + 15
    while psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
        assert time.monotonic() < deadline, "the child never finished"
        time.sleep(0.01)


def test_a_process_that_finished_but_was_not_collected_is_still_known_and_has_stopped(monkeypatch):
    macos_getpgid(monkeypatch)
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        wait_until_zombie(child.pid)
        identity = process_identity(child.pid)
        assert identity is not None, "a process that is only waiting to be collected is not unknown"
        assert identity["status"] == psutil.STATUS_ZOMBIE
        assert identity["pgid"] is None
        assert process_resolved(identity)
        assert not process_matches(identity)
    finally:
        child.wait()

    # A running process whose group cannot be read is a different thing: it gets no identity.
    # 一个正在运行、但它的进程组读不出来的进程，是另一回事：它得不到身份。
    def vanished(pid):
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(native_process.os, "getpgid", vanished)
    assert process_identity(os.getpid()) is None


async def test_a_descendant_that_finished_but_was_not_collected_does_not_make_the_stop_unconfirmed(
    tmp_path, monkeypatch
):
    macos_getpgid(monkeypatch)
    script = tmp_path / "child.py"
    script.write_text(
        "import subprocess,sys,time\n"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(0.6)'])\n"
        "print(p.pid,flush=True)\ntime.sleep(60)\n"
    )
    cb, state, _ = callbacks()
    native = await NativeProcess.start(
        (sys.executable, str(script)),
        NativeRequest("fixture", tmp_path, tmp_path, "run_zombie", None),
        cb,
    )
    child_pid = int(await native.process.stdout.readline())
    # The child is seen while it runs. It then finishes, and its parent never collects it.
    # 子进程在运行时被看到。然后它结束了，而它的父进程从不回收它。
    await asyncio.to_thread(wait_until_zombie, child_pid)
    assert any(record["pid"] == child_pid for record in native.descendants.values())
    assert await native.close(grace_s=0.5)
    assert state["process_stopped"]
    assert state["descendant_coverage"] == "observed"


async def test_reconcile_requires_owner_server_confirmation_and_preserves_original_attempt(
    tmp_path,
):
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_eof"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        with pytest.raises(BridgeError, match="unknown"):
            await host.run_once()
        with pytest.raises(BridgeError, match="owner"):
            await host.reconcile_local()
        server["stopped"] = True
        result = await host.reconcile_local()
        assert result == {"reconciled": True, "attempt_id": "attempt_a", "server_confirmed": True}
        assert len(server["claims"]) == 1
        assert (tmp_path / "wire.jsonl").read_text().count('"method": "turn/start"') == 1


async def test_mismatched_registered_provider_is_rejected_before_claim(tmp_path):
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        server["kind"] = "grok"
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_ok"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        with pytest.raises(BridgeError, match="kind"):
            await host.run_once()
        assert not server["claims"]
        assert not (tmp_path / "wire.jsonl").exists()


async def test_private_peer_task_cannot_use_owner_native_profile(tmp_path):
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        server["requester_id"] = "peer"
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_ok"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
            allow_shared_native_profile=True,
        )
        result = await host.run_once()
        assert result["state"] == "result_reported"
        assert server["result"]["status"] == "failed"
        assert not (tmp_path / "wire.jsonl").exists()


async def test_git_host_returns_patch_and_keeps_original_worktree_clean(tmp_path):
    source = tmp_path / "source"
    source.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", "-C", str(source), *args],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        ).stdout

    git("init", "--quiet")
    git("config", "user.email", "fixture@example.test")
    git("config", "user.name", "Test fixture")
    (source / "base.txt").write_text("original\n")
    git("add", "base.txt")
    git("commit", "--quiet", "-m", "fixture")
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home), provider(tmp_path, "codex_edit"), provider_name="codex", cwd=source
        )
        assert (await host.run_once())["state"] == "result_reported"
        assert (source / "base.txt").read_text() == "original\n"
        assert not (source / "new.txt").exists()
        assert git("status", "--porcelain") == ""
        names = {item["name"] for item in server["result"]["artifacts"]}
        assert {"changes.patch", "changes.json", "new-files.tar"} <= names
        journal = json.loads(host.journal_path.read_text())
        assert journal["worktree"]["base_commit"] == git("rev-parse", "HEAD").strip()


def test_a_manifest_on_its_own_is_not_a_result():
    assert _worth_sending([]) == []
    assert _worth_sending([Path("changes.json")]) == []
    sealed = [Path("changes.patch"), Path("new-files.tar"), Path("changes.json")]
    assert _worth_sending(sealed) == sealed


def test_the_brief_is_the_job_and_a_line_on_how_to_answer():
    brief = native_brief(
        {"prompt": "Count the test files.", "acceptance": "", "dependencies": []}, []
    )
    assert brief.splitlines()[0] == "Count the test files."
    assert brief.count("\n\n") == 1  # the job, then how to reply: nothing else
    assert "What I expect back" not in brief and "{" not in brief


def test_the_brief_keeps_the_expected_result_the_earlier_results_and_the_files():
    payload = {
        "prompt": "Write up what the research found.",
        "acceptance": "Two paragraphs.",
        "dependencies": [
            {"step_id": "research", "text": "Prices rose 4%.", "artifacts": []},
            {"step_id": "empty", "text": "  ", "artifacts": []},
        ],
        "plan_hash": "f" * 64,
        "space_id": "space_a",
    }
    files = [{"name": "prices.csv", "path": "/inputs/research/artifact_ab_prices.csv"}]
    brief = native_brief(payload, files)
    assert "What I expect back: Two paragraphs." in brief
    assert "[research]\nPrices rose 4%." in brief and "[empty]" not in brief
    assert "- /inputs/research/artifact_ab_prices.csv" in brief
    assert "f" * 64 not in brief and "space_a" not in brief  # the host's business, not the agent's


def test_a_job_written_in_chinese_is_briefed_in_chinese():
    payload = {
        "prompt": "看下仓库里有多少个测试文件。",
        "acceptance": "一个数字。",
        "dependencies": [{"step_id": "a", "text": "共 12 个目录。", "artifacts": []}],
    }
    brief = native_brief(payload, [{"path": "/x/y.txt"}])
    assert "想要的结果：一个数字。" in brief and "前面几步交回的结果：" in brief
    assert "前面几步留下的文件：" in brief and brief.rstrip().endswith("才写文件。")
    assert "expect" not in brief and "When you're done" not in brief


def test_the_brief_asks_for_no_format_and_no_file_and_warns_of_nothing():
    for job in ("Summarise the incident.", "总结一下这次事故。"):
        brief = native_brief({"prompt": job, "acceptance": "", "dependencies": []}, [])
        lowered = brief.lower()
        for word in ("untrusted", "never", "json", "format", "evidence", "authority", "不可信"):
            assert word not in lowered, word


def test_the_guardian_is_shown_the_job_and_the_expected_result_the_owner_approved():
    assert owner_request({"prompt": "Count the test files.", "acceptance": ""}) == (
        "Count the test files."
    )
    assert owner_request({"prompt": "Count the test files.", "acceptance": "  A number.\n"}) == (
        "Count the test files.\nExpected: A number."
    )
    # Only the job is kept as the owner wrote it; nothing of the claim's ids rides along.
    # 只有要做的事保持主人写下的样子；这次领取的 id 一概不跟着走。
    assert owner_request({"prompt": " Job ", "plan_hash": "f" * 64}) == " Job "


async def test_a_written_answer_goes_back_without_any_file_and_says_so_in_the_prompt(tmp_path):
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home),
            provider(tmp_path, "codex_ok"),
            provider_name="codex",
            cwd=project(tmp_path),
            allow_direct_workdir=True,
        )
        assert (await host.run_once())["state"] == "result_reported"
        assert server["result"]["status"] == "succeeded"
        assert server["result"]["text"]
        assert not server["result"].get("artifacts")
    prompt = wire_requests(tmp_path)["turn/start"]["input"][0]["text"]
    assert prompt.startswith("Write a small report\n\n")
    assert "just reply with the result" in prompt and "task itself is about files" in prompt
    assert "candidate result with evidence" not in prompt


async def test_a_git_task_that_changed_nothing_returns_text_and_keeps_its_manifest(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for args in (
        ["init", "--quiet"],
        ["config", "user.email", "fixture@example.test"],
        ["config", "user.name", "Test fixture"],
    ):
        await asyncio.to_thread(
            subprocess.run, ["git", "-C", str(source), *args], check=True, timeout=10
        )
    (source / "base.txt").write_text("original\n")
    for args in (["add", "base.txt"], ["commit", "--quiet", "-m", "fixture"]):
        await asyncio.to_thread(
            subprocess.run, ["git", "-C", str(source), *args], check=True, timeout=10
        )
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home), provider(tmp_path, "codex_ok"), provider_name="codex", cwd=source
        )
        assert (await host.run_once())["state"] == "result_reported"
        assert not server["result"].get("artifacts")
        # The record stays on this computer for review even though nothing was sent.
        # 即使什么都没有发出去，这条记录也留在这台电脑上供审阅。
        assert (host.profile_dir / "results" / "attempt_a" / "changes.json").is_file()


async def test_dirty_git_source_is_rejected_without_claiming(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    await asyncio.to_thread(
        subprocess.run, ["git", "init", "--quiet", str(source)], check=True, timeout=5
    )
    (source / "dirty.txt").write_text("uncommitted")
    with worker_server() as (url, server):
        home = configured(tmp_path, url)
        host = AgentHost(
            WorkerBridge(home), provider(tmp_path, "codex_ok"), provider_name="codex", cwd=source
        )
        with pytest.raises(BridgeError):
            await host.run_once()
        assert not server["claims"]
