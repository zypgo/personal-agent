"""`pa mcp login` and `pa mcp logout` against a real protected server.

The command runs its own event loop and waits for the owner's browser, so the server it signs in to
lives on a thread of its own here, and the browser is a thread that follows the address the command
printed (or tried to open).

`pa mcp login` 和 `pa mcp logout`，对着一个真实的受保护服务器。

这个命令自己跑一个事件循环，并等主人的浏览器，所以它登录的那个服务器在这里放在自己的线程上，浏览器是
一个线程，去访问命令打印出来（或试着打开）的地址。
"""

from __future__ import annotations

import asyncio
import socket
import stat
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx2
import pytest

from helpers import invoke, within
from oauth_server import Served, free_port, serving
from personal_agent.commands import mcp as mcp_commands
from personal_agent.config import Config
from personal_agent.plugins import mcp_auth


@contextmanager
def server_on_a_thread() -> Iterator[Served]:
    started = threading.Event()
    box: dict[str, Any] = {}

    def run() -> None:
        async def main() -> None:
            async with serving() as served:
                box["served"] = served
                box["loop"] = asyncio.get_running_loop()
                box["stop"] = asyncio.Event()
                started.set()
                await box["stop"].wait()

        try:
            asyncio.run(main())
        except BaseException as exc:
            box["error"] = exc
            started.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(20), "the test server did not start"
    if "error" in box:
        raise AssertionError(f"the test server failed: {box['error']!r}")
    try:
        yield box["served"]
    finally:
        box["loop"].call_soon_threadsafe(box["stop"].set)
        thread.join(15)


def the_owner_follows(address: str, *, refuse: int | None = None) -> threading.Thread:
    """The owner's browser: sign in at the address and be sent back, or refuse.

    主人的浏览器：在这个地址登录并被送回来，或者拒绝。
    """

    def go() -> None:
        with httpx2.Client() as http:
            if refuse is not None:
                http.get(
                    f"http://127.0.0.1:{refuse}/callback?error=access_denied&error_description=No"
                )
                return
            response = http.get(address, follow_redirects=False)
            http.get(response.headers["location"])

    thread = threading.Thread(target=go, daemon=True)
    thread.start()
    return thread


@pytest.fixture
def wire(make_app, use_app):
    def go(url: str, port: int, **extra):
        entry = {
            "name": "cloud",
            "transport": "http",
            "url": url,
            "auth": "oauth",
            "pin": "auto",
            "read_only": ["whoami"],
            **extra,
        }
        cfg = Config.model_validate({"mcp": {"oauth_port": port, "servers": [entry]}})
        return use_app(make_app(config=cfg))

    return go


def flat(output: str) -> str:
    return " ".join(output.split())


@pytest.fixture
def browser(monkeypatch) -> Callable[[], list[str]]:
    """The owner's browser, opened by the command: records what it was sent to.

    由命令打开的、主人的浏览器：记录它被送到了哪里。
    """
    opened: list[str] = []
    threads: list[threading.Thread] = []

    def open_it(address: str, *args, **kwargs) -> bool:
        opened.append(address)
        threads.append(the_owner_follows(address))
        return True

    monkeypatch.setattr("webbrowser.open", open_it)
    return lambda: opened


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_login_opens_the_browser_signs_in_and_keeps_the_token_to_the_owner_alone(wire, browser):
    with server_on_a_thread() as served:
        app = wire(served.url, free_port())
        with within(60):
            result = invoke("mcp", "login", "cloud")
        out = flat(result.output)

        assert result.exit_code == 0, result.output
        assert "Open this address to sign in" in out and "Waiting for you to finish" in out
        assert "Signed in to cloud" in out and "readable only by you" in out
        [address] = browser()
        assert address.startswith(served.url.removesuffix("/mcp") + "/authorize?")
        assert address in result.output.replace("\n", "")  # the owner could have opened it by hand
        file = app.mcp.auth_file("cloud")
        assert mode(file) == 0o600 and mode(file.parent) == 0o700
        assert "signed in" in flat(invoke("mcp", "list").output)


def test_login_with_no_browser_only_prints_the_address(wire, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda *a, **k: opened.append("opened") or True)
    printed: list[str] = []
    real_say = mcp_commands.say

    def spy(text="", *args, **kwargs):
        printed.append(str(text))
        if str(text).strip().startswith("http://127.0.0.1"):
            the_owner_follows(str(text).strip())  # the owner types it into a browser by hand
        return real_say(text, *args, **kwargs)

    monkeypatch.setattr(mcp_commands, "say", spy)
    with server_on_a_thread() as served:
        wire(served.url, free_port())
        with within(60):
            result = invoke("mcp", "login", "cloud", "--no-browser")

        assert result.exit_code == 0, result.output
        assert opened == []
        assert any("/authorize?" in line for line in printed)
        assert "Signed in to cloud" in flat(result.output)


def test_logging_in_again_while_signed_in_just_checks_and_says_how_to_change_account(wire, browser):
    with server_on_a_thread() as served:
        wire(served.url, free_port())
        with within(60):
            assert invoke("mcp", "login", "cloud").exit_code == 0
            again = invoke("mcp", "login", "cloud")
        out = flat(again.output)

        assert again.exit_code == 0, again.output
        assert "Already signed in to cloud; checking that it still works" in out
        assert "The sign-in you had still works" in out and "pa mcp logout cloud" in out
        assert len(browser()) == 1  # the owner was not sent to the browser a second time


def test_logout_then_login_is_a_whole_new_sign_in(wire, browser):
    with server_on_a_thread() as served:
        app = wire(served.url, free_port())
        with within(60):
            assert invoke("mcp", "login", "cloud").exit_code == 0
            out = flat(invoke("mcp", "logout", "cloud").output)
            assert "Forgot the sign-in to cloud." in out and not app.mcp.auth_file("cloud").exists()
            assert invoke("mcp", "login", "cloud").exit_code == 0
        assert len(browser()) == 2


def test_a_server_the_owner_has_not_signed_in_to_is_explained_not_a_crash(wire):
    with server_on_a_thread() as served:
        wire(served.url, free_port())
        with within(60):
            result = invoke("mcp", "tools", "cloud")
        out = flat(result.output)
        assert result.exit_code == 1
        assert "Could not use cloud" in out and "Sign in first: `pa mcp login cloud`." in out


def test_after_login_the_server_works_without_the_owner_being_there(wire, browser):
    with server_on_a_thread() as served:
        wire(served.url, free_port())
        with within(60):
            assert invoke("mcp", "login", "cloud").exit_code == 0
            result = invoke("mcp", "tools", "cloud")
            info = invoke("mcp", "info", "cloud")

        assert result.exit_code == 0, result.output
        assert "mcp__cloud__whoami" in flat(result.output)
        assert "sign-in signed in" in flat(info.output)
        assert len(browser()) == 1


def test_a_provider_that_refuses_is_reported_and_nothing_is_kept(wire, monkeypatch):
    port = free_port()
    monkeypatch.setattr(
        "webbrowser.open", lambda address, *a, **k: the_owner_follows(address, refuse=port) and True
    )
    with server_on_a_thread() as served:
        app = wire(served.url, port)
        with within(60):
            result = invoke("mcp", "login", "cloud")
        out = flat(result.output)
        assert result.exit_code == 1
        assert "Could not sign in:" in out and "the provider refused: No" in out
        # What was registered stays (so the next try need not register again); no token does.
        # 注册过的留着（这样下次不必再注册）；令牌一个也没有留。
        assert not app.mcp.signed_in("cloud")


def test_a_busy_port_is_reported_with_the_way_out(wire):
    taken = socket.socket()
    taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    port = taken.getsockname()[1]
    try:
        with server_on_a_thread() as served:
            wire(served.url, port)
            with within(60):
                result = invoke("mcp", "login", "cloud")
        out = flat(result.output)
        assert result.exit_code == 1
        assert f"port {port} is not free" in out and "oauth_port" in out
    finally:
        taken.close()


def test_the_port_default_is_one_a_provider_can_remember():
    # A provider keeps the address it registered, so it must not change between sign-ins.
    # 提供方记着它注册过的地址，所以它不能在两次登录之间变。
    assert Config().mcp.oauth_port == 33418
    assert mcp_auth.redirect_uri(Config().mcp.oauth_port).endswith(":33418/callback")
