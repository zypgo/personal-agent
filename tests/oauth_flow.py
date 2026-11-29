"""The pieces the sign-in tests have in common: a server entry for the test provider, the owner's
browser, and the file the sign-in is kept in, as the tests need to see and change it.

登录测试共用的部分：测试提供方的服务器配置项、主人的浏览器，以及保存登录的那个文件（测试需要查看和改动
它）。
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import httpx2

from oauth_server import serving
from personal_agent.config import Config


def cloud(url: str, **extra) -> dict:
    return {
        "name": "cloud",
        "transport": "http",
        "url": url,
        "auth": "oauth",
        "pin": "auto",
        "read_only": ["whoami"],
        "oauth_scopes": ["mcp"],
        **extra,
    }


def config(*servers: dict, port: int, **mcp) -> Config:
    return Config.model_validate({"mcp": {"oauth_port": port, "servers": list(servers), **mcp}})


async def the_owners_browser(addresses: list[str], *, then: str = "follow") -> None:
    """What the owner does with the address `pa mcp login` printed: opens it, signs in (the test
    provider asks nobody), and lets the browser be sent back.

    主人拿到 `pa mcp login` 打印的地址之后做的事：打开它、登录（测试用的提供方不问任何人），让浏览器被送回来。
    """
    for _ in range(1000):
        if addresses:
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("no address was shown to the owner")
    async with httpx2.AsyncClient() as http:
        if then == "follow":
            response = await http.get(addresses[0], follow_redirects=False)
            assert response.status_code == 302
            await http.get(response.headers["location"])
        else:
            port = then
            await http.get(f"http://127.0.0.1:{port}/callback?error=access_denied")


async def sign_in(app, *, name: str = "cloud") -> list[str]:
    """Run the sign-in the way `pa mcp login` does, and return the addresses it showed.

    像 `pa mcp login` 那样跑一遍登录，返回它显示过的地址。
    """
    addresses: list[str] = []
    await asyncio.wait_for(
        asyncio.gather(
            app.mcp.login(name, show=addresses.append, open_browser=False),
            the_owners_browser(addresses),
        ),
        30,
    )
    return addresses


def stored(app) -> dict:
    return json.loads(app.mcp.auth_file("cloud").read_text())


def say_it_ran_out(app, *, left: float = -10.0) -> None:
    """Make the file say the access token has `left` seconds to live (the way time would).

    让文件说访问令牌还剩 `left` 秒（就像时间会做的那样）。
    """
    path = app.mcp.auth_file("cloud")
    data = json.loads(path.read_text())
    data["expires_at"] = time.time() + left
    path.write_text(json.dumps(data))


async def restart(app) -> None:
    """As if the process had been stopped and started again.  就像进程被停掉，又重新启动。"""
    await app.stop_services()
    app.clock.advance(10_000)


# ---- for the commands, which run their own event loop ----------------------------------------------
# ---- 给命令用，它们自己跑事件循环 ----
@contextmanager
def server_on_a_thread(factory: Callable[[], Any] = serving) -> Iterator[Any]:
    """Serve what `factory()` serves (the usual protected server, unless a test brings another)
    on a thread of its own.

    把 `factory()` 提供的东西放在自己的线程上提供（通常的受保护服务器，除非某个测试带来别的）。
    """
    started = threading.Event()
    box: dict[str, Any] = {}

    def run() -> None:
        async def main() -> None:
            async with factory() as served:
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
