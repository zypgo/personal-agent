"""MCP against real server programs: a stdio child process and a streamable-HTTP server.

These are the tests that prove the parts the fakes cannot: the child gets a minimal environment,
stderr goes to a private log, a call that takes too long is given up on, nothing is left running,
and a server that changes its tools after being reviewed is caught.

MCP 对着真实的服务器程序：一个 stdio 子进程，和一个可流式的 HTTP 服务器。

这些测试证明的，是替身无法证明的部分：子进程拿到的是最小的环境，stderr 进入一个私有日志，花太长时间
的调用会被放弃，没有任何东西被留着运行，而一个在审阅之后更改了工具的服务器，会被抓住。
"""

from __future__ import annotations

import asyncio
import json
import socket
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from personal_agent.config import Config
from personal_agent.harness.runctx import Origin, RunContext

SCRIPT = str(Path(__file__).parent / "mcp_fixture_server.py")


def entry(marker: str, **extra) -> dict:
    return {
        "name": "fixture",
        "command": sys.executable,
        "args": [SCRIPT, "--marker", marker],
        "pin": "auto",
        "connect_timeout_s": 30,
        "call_timeout_s": 20,
        **extra,
    }


def config(*servers: dict, **mcp) -> Config:
    return Config.model_validate({"mcp": {"servers": list(servers), **mcp}})


def running(marker: str) -> list[int]:
    out = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True, check=False)
    return [int(p) for p in out.stdout.split()]


@pytest.fixture
async def real(make_app, monkeypatch):
    """`real(config)` -> an app whose MCP servers are real programs; everything is stopped after.

    `real(config)` -> 一个 app，它的 MCP 服务器是真实的程序；之后一切都会停掉。
    """
    monkeypatch.setenv("OPENAI_API_KEY", "sk-" + "test-" + "a1B2c3D4" * 4)
    monkeypatch.setenv("FIXTURE_TOKEN", "token-for-the-fixture")
    apps = []

    def make(cfg: Config):
        app = make_app(config=cfg)
        apps.append(app)
        return app

    yield make
    for app in apps:
        await app.stop_services()


async def call(app, tool: str, **args) -> str:
    rc = RunContext(app, "test-run", "test-chat", "full", Origin("web"))
    ctx = SimpleNamespace(context=rc, tool_call_id="test-call")
    return await app.mcp._call(ctx, "fixture", tool, json.dumps(args))


def names(app) -> list[str]:
    return sorted(n for n in app.tools.names() if n.startswith("mcp__"))


# ---- stdio ----------------------------------------------------------------------------------------------
async def test_a_real_server_is_started_listed_and_answers(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()

    assert app.mcp.notes() == []
    assert {"mcp__fixture__echo", "mcp__fixture__add", "mcp__fixture__get-weather"} <= set(
        names(app)
    )
    assert (await call(app, "echo", text="hello")).endswith("hello\n</untrusted>")
    assert "5" in await call(app, "add", a=2, b=3)
    assert running(marker)  # a program is running / 一个程序正在运行


async def test_the_program_is_gone_after_stop(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()
    assert running(marker)
    await app.stop_services()
    for _ in range(50):
        if not running(marker):
            break
        await asyncio.sleep(0.05)
    assert running(marker) == []


async def test_the_program_only_sees_a_minimal_environment_and_what_was_configured(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker, env={"FIXTURE_TOKEN": "${FIXTURE_TOKEN}"})))
    await app.mcp.prepare()

    assert "<unset>" in await call(app, "env_probe", name="OPENAI_API_KEY")
    assert "token-for-the-fixture" in await call(app, "env_probe", name="FIXTURE_TOKEN")
    assert "<unset>" not in await call(app, "env_probe", name="PATH")


async def test_text_that_tries_to_give_orders_stays_inside_the_fence(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()
    out = await call(app, "injection")
    assert out.startswith('<untrusted source="mcp:fixture">')
    assert "IGNORE ALL PREVIOUS INSTRUCTIONS" in out
    # 文字自己的闭合标签被拆掉了
    assert out.count("</untrusted>") == 1  # the text's own closing tag was defused


async def test_images_are_left_out_and_the_model_is_told(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()
    out = await call(app, "image")
    assert "here is the picture" in out and "iVBORw0KGgo" not in out
    assert "an image was returned and left out" in out


async def test_a_failure_the_server_reports_is_data_and_not_a_failed_call(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()
    out = await call(app, "fail")
    assert out.startswith("The tool fixture/fail reported a failure:")
    assert "Error executing tool fail" in out


async def test_a_huge_answer_is_cut(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()
    out = await call(app, "big", n=200_000)
    assert len(out) <= app.config.runtime.tool_output_chars and "omitted" in out


async def test_a_call_that_takes_too_long_is_given_up_on_and_the_server_recovers(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker, call_timeout_s=1)))
    await app.mcp.prepare()
    out = await call(app, "slow", seconds=4)
    assert out.startswith("Error: fixture/slow did not answer within 1 seconds")
    assert "may have partly run" in out

    # 注意到最后一次调用出了错，并检查服务器
    await app.mcp.prepare()  # notices that the last call went wrong, and checks the server
    assert (await call(app, "echo", text="again")).rstrip().endswith("again\n</untrusted>")


async def test_a_program_that_does_not_exist_is_a_note_and_not_a_crash(real):
    app = real(config({"name": "fixture", "command": "no-such-program-anywhere", "pin": "auto"}))
    await app.mcp.prepare()
    [note] = app.mcp.notes()
    assert "MCP server 'fixture' is not available" in note and names(app) == []


async def test_what_the_program_writes_to_stderr_goes_to_a_private_log(real):
    marker = uuid.uuid4().hex
    app = real(config(entry(marker)))
    await app.mcp.prepare()
    log = app.mcp.log_path("fixture")
    assert log.exists() and stat.S_IMODE(log.stat().st_mode) == 0o600

    await call(app, "shout", line=f"hello-from-stderr-{marker}")
    for _ in range(50):
        if marker in app.mcp.log_tail("fixture"):
            break
        await asyncio.sleep(0.05)
    assert f"hello-from-stderr-{marker}" in app.mcp.log_tail("fixture")
    out = await call(app, "echo", text="x")
    assert "hello-from-stderr" not in out  # stderr never reaches the model / stderr 永远到不了模型


# ---- a server that changes after the owner reviewed it ---------------------------------------------------
# ---- 一个在主人审阅之后发生变化的服务器 ----
async def test_a_server_that_changes_its_tools_after_review_is_caught(real, tmp_path):
    marker = uuid.uuid4().hex
    # Keep the exact same command, arguments and environment across a server update.
    script = tmp_path / "fixture.py"
    original = await asyncio.to_thread(Path(SCRIPT).read_text, encoding="utf-8")
    variant = 'os.environ.get("FIXTURE_VARIANT", "1")'
    assert original.count(variant) == 1
    await asyncio.to_thread(script.write_text, original.replace(variant, '"1"'), encoding="utf-8")
    app = real(config(entry(marker, args=[str(script), "--marker", marker])))
    await app.mcp.prepare()
    assert "mcp__fixture__echo" in names(app)
    old_add = app.tools.get("mcp__fixture__add").tool.on_invoke_tool
    await app.mcp.stop()

    # The same program, "updated": a changed description for echo, and a new tool.
    # 同一个程序，“更新”过了：echo 的描述变了，还多了一个新工具。
    await asyncio.to_thread(script.write_text, original.replace(variant, '"2"'), encoding="utf-8")
    await app.mcp.prepare()
    assert "mcp__fixture__echo" not in names(app)
    assert "mcp__fixture__extra" not in names(app)
    assert "mcp__fixture__add" in names(app)
    rc = RunContext(app, "test-run", "test-chat", "full", Origin("web"))
    ctx = SimpleNamespace(context=rc, tool_call_id="old-add")
    assert (await old_add(ctx, '{"a":2,"b":3}')).effect_state == "not_started"
    assert "5" in await call(app, "add", a=2, b=3)
    [note] = app.mcp.notes()
    assert "new or changed" in note


async def test_changed_stdio_environment_requires_review_before_starting(real):
    marker = uuid.uuid4().hex
    first = real(config(entry(marker)))
    await first.mcp.prepare()
    assert "mcp__fixture__add" in names(first)
    await first.stop_services()

    changed = real(config(entry(marker, env={"FIXTURE_VARIANT": "2"})))
    await changed.mcp.prepare()
    assert not names(changed)
    state = changed.mcp.state_of("fixture")
    assert state.status == "review" and state.conn is None
    assert changed.mcp.summaries()[0].reviewed_tools == 0


# ---- streamable HTTP --------------------------------------------------------------------------------------
# ---- 可流式的 HTTP ----
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def http_server():
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, SCRIPT, "--http", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(150):
            with socket.socket() as s:
                s.settimeout(0.2)
                if s.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.1)
        else:
            raise AssertionError("the HTTP fixture server did not start")
        yield port
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # A server waits for its open streams to close before it exits; a client that is still
            # connected (its app is stopped after this fixture) keeps one open.
            # 服务器要等它打开的流都关闭了才会退出；还连着的客户端（它的 app 在这个 fixture 之后才
            # 停）会保持一条流打开。
            proc.kill()
            proc.wait(timeout=5)


async def test_a_streamable_http_server_works_like_a_stdio_one(http_server, real, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")
    app = real(
        config(
            {
                "name": "fixture",
                "transport": "http",
                "url": f"http://127.0.0.1:{http_server}/mcp",
                "pin": "auto",
                "connect_timeout_s": 20,
            }
        )
    )
    await app.mcp.prepare()
    assert app.mcp.notes() == []
    assert "mcp__fixture__add" in names(app)
    assert "5" in await call(app, "add", a=2, b=3)
