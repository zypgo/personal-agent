"""Signing in to an MCP server with OAuth: where the sign-in is kept, the browser round trip, and the
whole of it against a real protected server (discovery, registration, PKCE, code exchange, refresh).

登录一个用 OAuth 的 MCP 服务器：登录凭据放在哪、浏览器的往返，以及整个流程对着一个真实的受保护服务器
（发现、注册、PKCE、换取授权码、刷新）跑一遍。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import stat
import time

import httpx2
import pytest
from agents.testing import ScriptedModel, assistant_message, function_call
from mcp.client.auth import OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyUrl

from helpers import owner_message
from oauth_server import free_port, serving
from personal_agent.config import Config, McpServerConfig
from personal_agent.plugins import mcp_auth
from personal_agent.plugins.mcp_conn import McpStartError, NeedsLogin, describe_error
from tooling import drain, outputs


def mode(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def tokens(access: str = "a1", refresh: str | None = "r1") -> OAuthToken:
    return OAuthToken(
        access_token=access,
        token_type="Bearer",
        refresh_token=refresh,
        expires_in=60,
    )


# ---- where the sign-in is kept ---------------------------------------------------------------------
# ---- 登录凭据放在哪 ----
async def test_a_sign_in_is_kept_in_a_private_file_of_its_own(tmp_path):
    path = tmp_path / "mcp-auth" / "cloud.json"
    storage = mcp_auth.FileTokenStorage(path)
    assert not storage.signed_in() and await storage.get_tokens() is None

    await storage.set_tokens(tokens("secret-access", "secret-refresh"))

    assert storage.signed_in()
    assert (mode(path), mode(path.parent)) == (0o600, 0o700)
    assert [p.name for p in path.parent.iterdir()] == ["cloud.json"]  # no temporary file is left
    again = await mcp_auth.FileTokenStorage(path).get_tokens()
    assert again is not None and (again.access_token, again.refresh_token) == (
        "secret-access",
        "secret-refresh",
    )


async def test_a_file_that_was_readable_by_others_is_replaced_by_a_private_one(tmp_path):
    path = tmp_path / "cloud.json"
    path.write_text("{}")
    path.chmod(0o644)
    await mcp_auth.FileTokenStorage(path).set_tokens(tokens())
    assert mode(path) == 0o600


async def test_the_registration_and_the_tokens_are_kept_together_and_do_not_overwrite_each_other(
    tmp_path,
):
    storage = mcp_auth.FileTokenStorage(tmp_path / "cloud.json")
    info = OAuthClientInformationFull(
        client_id="registered",
        redirect_uris=[AnyUrl("http://127.0.0.1:33418/callback")],
        token_endpoint_auth_method="none",
    )
    await storage.set_client_info(info)
    await storage.set_tokens(tokens())
    await storage.set_tokens(tokens("a2"))

    client = await storage.get_client_info()
    got = await storage.get_tokens()
    assert client is not None and client.client_id == "registered"
    assert got is not None and got.access_token == "a2"


@pytest.mark.parametrize("content", ["not json", "[1, 2]", '"text"', '{"tokens": "nope"}', ""])
async def test_a_file_that_is_not_a_sign_in_counts_as_no_sign_in(tmp_path, content):
    path = tmp_path / "cloud.json"
    path.write_text(content)
    storage = mcp_auth.FileTokenStorage(path)
    assert await storage.get_tokens() is None and not storage.signed_in()
    assert await storage.get_client_info() is None


@pytest.mark.parametrize(
    "content",
    ['{"tokens": {}}', '{"tokens": {"access_token": ""}}', '{"tokens": {"refresh_token": "r1"}}'],
)
def test_a_sign_in_without_an_access_token_is_not_a_sign_in(tmp_path, content):
    path = tmp_path / "cloud.json"
    path.write_text(content)
    assert not mcp_auth.FileTokenStorage(path).signed_in()


async def test_a_file_with_tokens_of_the_wrong_shape_is_no_sign_in(tmp_path):
    path = tmp_path / "cloud.json"
    path.write_text(json.dumps({"tokens": {"access_token": 5, "token_type": []}}))
    storage = mcp_auth.FileTokenStorage(path)
    assert await storage.get_tokens() is None


async def test_signing_out_deletes_the_file_and_says_whether_there_was_one(tmp_path):
    storage = mcp_auth.FileTokenStorage(tmp_path / "cloud.json")
    assert storage.clear() is False
    await storage.set_tokens(tokens())
    assert storage.clear() is True and not storage.path.exists()
    assert storage.clear() is False


async def test_a_client_the_owner_registered_with_the_provider_is_used_as_it_is(tmp_path):
    storage = mcp_auth.FileTokenStorage(tmp_path / "cloud.json", client_id="mine", port=40123)
    info = await storage.get_client_info()

    assert info is not None and info.client_id == "mine"
    assert [str(u) for u in info.redirect_uris or []] == ["http://127.0.0.1:40123/callback"]
    assert info.token_endpoint_auth_method == "none"  # a public client: no secret to keep

    # What the provider issued later takes the place of the first guess.
    # 提供方后来发的，取代最初的猜测。
    later = info.model_copy(update={"client_id": "issued"})
    await storage.set_client_info(later)
    again = await storage.get_client_info()
    assert again is not None and again.client_id == "issued"


async def test_no_client_at_all_is_left_for_the_sdk_to_register(tmp_path):
    assert await mcp_auth.FileTokenStorage(tmp_path / "cloud.json").get_client_info() is None


@pytest.mark.parametrize("name", ["cloud", "a/b", "../../etc/passwd", "x y", "ünï"])
def test_a_sign_in_file_never_leaves_its_directory(tmp_path, name):
    path = mcp_auth.token_file(tmp_path, name)
    assert path.parent == tmp_path and path.name.endswith(".json") and "/" not in path.name


# ---- the browser round trip -----------------------------------------------------------------------
# ---- 浏览器的往返 ----
async def browse(port: int, target: str, method: str = "GET") -> tuple[int, str]:
    """What a browser sent back to the loopback address sees: the status and the page.

    被送回环回地址的浏览器看到的：状态码和页面。
    """
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"{method} {target} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    return int(head.split(b" ", 2)[1]), body.decode()


async def test_the_browser_comes_back_with_a_code_and_the_waiting_login_gets_it():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=5) as callback:
        status, page = await browse(port, "/callback?code=abc&state=xyz&iss=https%3A%2F%2Fidp")
        got = await callback.wait()

    assert status == 200 and "You can close this tab" in page
    assert (got.code, got.state, got.iss) == ("abc", "xyz", "https://idp")


async def test_the_address_is_one_only_the_owners_own_machine_can_reach():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=5) as callback:
        assert callback._server is not None
        hosts = {sock.getsockname()[0] for sock in callback._server.sockets}
    assert hosts == {"127.0.0.1"}


@pytest.mark.parametrize(
    ("target", "method", "status"),
    [
        ("/elsewhere?code=abc", "GET", 404),
        ("/", "GET", 404),
        ("/callback?code=abc", "POST", 404),
        ("/callback", "GET", 400),
        ("/callback?state=xyz", "GET", 400),
        ("/callback?code=", "GET", 400),
    ],
)
async def test_only_a_real_answer_to_the_sign_in_is_taken_for_one(target, method, status):
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=0.3) as callback:
        got, _ = await browse(port, target, method)
        with pytest.raises(OAuthFlowError, match="no sign-in came back"):
            await callback.wait()  # the sign-in is still waiting for a real answer
    assert got == status


async def test_a_provider_that_refuses_is_reported_in_its_own_words():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=5) as callback:
        status, page = await browse(
            port, "/callback?error=access_denied&error_description=Not%20today"
        )
        with pytest.raises(OAuthFlowError, match="the provider refused: Not today"):
            await callback.wait()
    assert status == 400 and "The provider refused" in page


async def test_what_the_provider_wrote_is_cut_down_before_it_is_shown():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=5) as callback:
        await browse(port, f"/callback?error=x&error_description={'z' * 2000}")
        with pytest.raises(OAuthFlowError) as caught:
            await callback.wait()
    assert len(str(caught.value)) < 300


async def test_the_first_answer_wins_and_a_later_one_changes_nothing():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=5) as callback:
        await browse(port, "/callback?code=first&state=s")
        await browse(port, "/callback?code=second&state=s")
        await browse(port, "/callback?error=late")
        got = await callback.wait()
    assert got.code == "first"


async def test_a_connection_that_sends_nonsense_is_dropped_and_the_sign_in_goes_on():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=5) as callback:
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /callback?code=evil HTTP/1.1\r\n")  # never finished
        await writer.drain()
        writer.close()
        reader2, writer2 = await asyncio.open_connection("127.0.0.1", port)
        # Hung up on with part of this still unread, the kernel may say so with a reset instead of
        # an orderly end: either way the connection is gone and nothing came back.
        # 对方在这些数据还没读完时挂断，内核可能用重置来告知，而不是正常结束：无论哪种，连接都没了，也没有
        # 任何东西传回来。
        got = b""
        with contextlib.suppress(ConnectionError):
            writer2.write(b"x" * 100_000)  # no end of headers within any reasonable size
            await writer2.drain()
            got = await asyncio.wait_for(reader2.read(), 5)
        assert got == b""
        writer2.close()
        await browse(port, "/callback?code=real&state=s")
        got = await callback.wait()
    assert got.code == "real"


def test_a_sign_in_the_product_declines_to_start_is_not_logged_as_an_error_with_a_traceback(caplog):
    sdk = logging.getLogger("mcp.client.auth.oauth2")
    with caplog.at_level(logging.DEBUG):
        for error in (NeedsLogin("sign in"), ExceptionGroup("ended", [NeedsLogin("sign in")])):
            try:
                raise error
            except BaseException:
                sdk.exception("OAuth flow error")
        try:
            raise RuntimeError("something else went wrong")
        except RuntimeError:
            sdk.exception("OAuth flow error")
        sdk.warning("no exception at all")
    kept = [
        (r.getMessage(), type(r.exc_info[1]).__name__ if r.exc_info else None)
        for r in caplog.records
        if r.name == sdk.name
    ]
    assert kept == [("OAuth flow error", "RuntimeError"), ("no exception at all", None)]


async def test_a_port_that_is_taken_is_said_in_words_with_the_way_out():
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    port = taken.getsockname()[1]
    try:
        with pytest.raises(OAuthFlowError, match=rf"port {port} is not free.*oauth_port"):
            async with mcp_auth.LoopbackCallback(port):
                pass
    finally:
        taken.close()


async def test_the_port_is_free_again_when_the_sign_in_is_over():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=1):
        pass
    async with mcp_auth.LoopbackCallback(port, wait_s=1):
        pass


async def test_a_sign_in_nobody_completes_gives_up_and_says_how_long_it_waited():
    port = free_port()
    async with mcp_auth.LoopbackCallback(port, wait_s=0.2) as callback:
        with pytest.raises(OAuthFlowError, match="no sign-in came back within 0 seconds"):
            await callback.wait()


def test_the_address_the_provider_sends_the_browser_back_to_is_on_this_machine():
    assert mcp_auth.redirect_uri(33418) == "http://127.0.0.1:33418/callback"


# ---- the whole sign-in, against a real protected server ------------------------------------------------
# ---- 整个登录流程，对着一个真实的受保护服务器 ----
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


def config(*servers: dict, port: int) -> Config:
    return Config.model_validate({"mcp": {"oauth_port": port, "servers": list(servers)}})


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


@pytest.fixture
async def apps(make_app):
    made = []

    def build(cfg: Config, model: ScriptedModel | None = None):
        app = make_app(model, config=cfg)
        made.append(app)
        return app

    yield build
    for app in made:
        await app.stop_services()


async def test_a_server_that_wants_a_sign_in_is_not_connected_and_the_model_is_told_to_ask(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await app.mcp.prepare()  # nobody signs in during a run: no browser, no waiting

        state = app.mcp.state_of("cloud")
        assert (state.status, state.needs_login) == ("failed", True)
        assert "pa mcp login cloud" in state.error
        assert any("needs the owner to sign in" in n for n in app.mcp.notes())
        assert not app.mcp.any_beyond_tools() and app.mcp.signed_in("cloud") is False


async def test_signing_in_keeps_the_token_privately_and_the_server_then_connects_by_itself(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)

        file = app.mcp.auth_file("cloud")
        assert app.mcp.signed_in("cloud") and mode(file) == 0o600 and mode(file.parent) == 0o700
        assert app.paths.exposed_files() == []  # nothing the owner keeps is open to other users

        app.clock.advance(10_000)  # past the back-off of the failed attempt
        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert state.status == "connected" and [t.name for t in state.tools] == ["whoami"]
        assert served.authority.exchanges == 1  # one sign-in, however many connections after it


async def test_the_address_the_owner_is_sent_to_asks_for_what_the_config_names(apps):
    async with serving() as served:
        port = free_port()
        app = apps(config(cloud(served.url), port=port))
        addresses = await sign_in(app)

        [asked] = served.authority.asked
        assert asked.scopes == ["mcp"]
        assert str(asked.redirect_uri) == f"http://127.0.0.1:{port}/callback"
        assert len(asked.code_challenge) == 43  # PKCE (S256): a hash, never the secret itself
        assert asked.resource == served.url  # the token is for this server and no other
        assert "code_challenge_method=S256" in addresses[0]


async def test_what_the_registration_made_up_for_us_is_a_public_client(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)

        [client] = served.authority.clients.values()
        assert client.token_endpoint_auth_method == "none"
        assert client.client_name == mcp_auth.CLIENT_NAME
        assert "refresh_token" in (client.grant_types or [])
        assert served.authority.registrations == 1


async def test_signing_in_again_while_signed_in_just_connects_and_shows_nothing(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        shown: list[str] = []
        facts = await asyncio.wait_for(
            app.mcp.login("cloud", show=shown.append, open_browser=False), 30
        )
        # To sign in as someone else, sign out first.
        # 要换一个人登录，先登出。
        assert facts.name == "cloud" and shown == []
        assert (served.authority.registrations, served.authority.exchanges) == (1, 1)


async def test_signing_out_first_makes_the_next_sign_in_a_whole_new_one(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        app.mcp.logout("cloud")
        shown = await sign_in(app)
        assert len(shown) == 1
        assert (served.authority.registrations, served.authority.exchanges) == (2, 2)


async def test_a_client_the_owner_registered_is_used_and_nothing_is_registered(apps):
    async with serving() as served:
        port = free_port()
        served.authority.clients["owner-app"] = OAuthClientInformationFull(
            client_id="owner-app",
            redirect_uris=[AnyUrl(mcp_auth.redirect_uri(port))],
            token_endpoint_auth_method="none",
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            scope="mcp",
        )
        app = apps(config(cloud(served.url, oauth_client_id="owner-app"), port=port))
        await sign_in(app)
        app.clock.advance(10_000)
        await app.mcp.prepare()

        assert served.authority.registrations == 0
        conn = app.mcp.state_of("cloud").conn
        assert conn is not None
        result = await conn.call_tool("whoami", {}, limit_s=10)
        assert result.content[0].text == "owner-app|mcp"  # type: ignore[union-attr]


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


async def test_the_expiry_is_kept_with_the_token_so_that_a_restart_still_knows_it(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        before = time.time()
        await sign_in(app)
        assert (
            before + 3000 < stored(app)["expires_at"] < time.time() + 3700
        )  # an hour, give or take


async def test_a_token_that_ran_out_while_the_agent_was_off_is_refreshed_not_sent(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown = await sign_in(app)
        old = stored(app)["tokens"]["access_token"]
        await restart(app)
        say_it_ran_out(app)
        served.authority.expire_access_tokens()  # the server would turn the old one down

        await app.mcp.prepare()

        state = app.mcp.state_of("cloud")
        assert state.status == "connected" and served.authority.refreshes == 1
        assert len(shown) == 1  # the owner was not asked again
        new = stored(app)
        assert new["tokens"]["access_token"] != old and new["tokens"]["access_token"] in (
            served.authority.access
        )
        assert new["expires_at"] > time.time() + 3000  # the new expiry is kept too


async def test_a_token_that_is_still_good_after_a_restart_is_used_as_it_is(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        await restart(app)
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.refreshes == 0


async def test_a_token_about_to_run_out_is_refreshed_in_good_time(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        await restart(app)
        say_it_ran_out(app, left=mcp_auth.EXPIRY_MARGIN_S / 2)  # not yet, but not worth sending
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.refreshes == 1


async def test_a_refresh_the_provider_refuses_needs_a_new_sign_in_and_never_opens_a_browser(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown = await sign_in(app)
        await restart(app)
        say_it_ran_out(app)
        served.authority.forget_everyone()  # signed out on the provider's side

        await app.mcp.prepare()

        state = app.mcp.state_of("cloud")
        assert (state.status, state.needs_login) == ("failed", True)
        assert len(shown) == 1 and served.authority.refreshes == 0


async def test_a_refresh_that_failed_for_now_is_tried_again_and_the_sign_in_is_not_lost(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        await restart(app)
        say_it_ran_out(app)

        served.authority.refusing = True  # the provider is having a bad moment
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "failed"
        assert app.mcp.signed_in("cloud")  # what was kept is not thrown away for one failure

        served.authority.refusing = False
        app.clock.advance(10_000)
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.refreshes == 1


async def test_a_sign_in_the_provider_ended_in_the_middle_of_a_run_is_told_to_the_model(apps):
    async with serving() as served:
        model = ScriptedModel(
            [
                [function_call("mcp__cloud__whoami", {}, call_id="c1")],
                [assistant_message("You need to sign in again.")],
            ]
        )
        app = apps(config(cloud(served.url), port=free_port()), model)
        shown = await sign_in(app)
        app.clock.advance(10_000)
        await app.mcp.prepare()

        served.authority.forget_everyone()  # signed out on the provider's side
        app.inbox.add(owner_message("who am I"))
        [result] = await asyncio.wait_for(drain(app), 30)

        assert result.outcome.status == "completed" and len(shown) == 1  # no browser, no waiting
        out = outputs(app)["c1"]
        assert out.startswith(
            "Error: cloud needs the owner to sign in again (`pa mcp login cloud`)."
        )
        assert "<untrusted" not in out  # the provider ended it: the server wrote none of this
        assert app.mcp.state_of("cloud").needs_login
        assert not app.runs.get(result.outcome.run_id).tainted


async def test_signing_out_forgets_the_sign_in_and_the_next_connection_asks_for_a_new_one(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        assert app.mcp.logout("cloud") is True
        assert not app.mcp.signed_in("cloud") and not app.mcp.auth_file("cloud").exists()
        assert app.mcp.logout("cloud") is False

        app.clock.advance(10_000)
        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert (state.status, state.needs_login) == ("failed", True)


async def test_an_owner_who_is_refused_by_the_provider_is_told_why_and_nothing_is_kept(apps):
    async with serving() as served:
        port = free_port()
        app = apps(config(cloud(served.url), port=port))
        addresses: list[str] = []
        with pytest.raises(BaseException) as caught:
            await asyncio.wait_for(
                asyncio.gather(
                    app.mcp.login("cloud", show=addresses.append, open_browser=False),
                    the_owners_browser(addresses, then=str(port)),
                ),
                30,
            )
        assert "the provider refused" in describe_error(caught.value, 30)
        assert not app.mcp.signed_in("cloud")


async def test_a_busy_callback_port_stops_the_sign_in_before_anything_is_shown(apps):
    async with serving() as served:
        taken = socket.socket()
        taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        try:
            app = apps(config(cloud(served.url), port=taken.getsockname()[1]))
            shown: list[str] = []
            with pytest.raises(OAuthFlowError, match="is not free"):
                await app.mcp.login("cloud", show=shown.append, open_browser=False)
            assert shown == []
        finally:
            taken.close()


async def test_a_server_that_does_not_use_oauth_has_nothing_to_sign_in_to(apps):
    async with serving() as served:
        plain = {"name": "plain", "command": "unused"}
        app = apps(config(cloud(served.url), plain, port=free_port()))
        with pytest.raises(McpStartError, match="does not sign in with OAuth"):
            await app.mcp.login("plain", show=lambda _a: None, open_browser=False)
        assert app.mcp.signed_in("plain") is False and app.mcp.logout("plain") is False


async def test_nothing_the_provider_issued_ends_up_in_what_the_owner_is_shown(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown = await sign_in(app)
        app.clock.advance(10_000)
        await app.mcp.prepare()

        secrets = [t.token for t in served.authority.access.values()] + list(
            served.authority.refresh
        )
        report = repr(app.mcp.report("cloud")) + repr(app.mcp.summaries()) + repr(app.mcp.notes())
        assert not any(secret in report for secret in secrets)
        assert not any(secret in address for secret in secrets for address in shown)


async def test_the_sign_in_file_is_among_the_private_files_the_owner_is_warned_about(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        file = app.mcp.auth_file("cloud")
        assert file in app.paths.private_files

        file.chmod(0o644)
        assert file in app.paths.exposed_files()
        assert app.paths.tighten() == [file] and mode(file) == 0o600


def test_a_server_entry_can_ask_for_oauth_only_over_http():
    entry = {"name": "a", "command": "x", "auth": "oauth"}
    with pytest.raises(ValueError, match="oauth"):
        McpServerConfig.model_validate(entry)


def test_the_files_of_other_users_are_not_the_owners_problem_but_a_loose_umask_is_handled(
    tmp_path,
):
    # A sign-in written under a permissive umask is still private.
    # 在宽松的 umask 下写出的登录凭据，也依然是私有的。
    old = os.umask(0)
    try:
        asyncio.run(mcp_auth.FileTokenStorage(tmp_path / "d" / "cloud.json").set_tokens(tokens()))
    finally:
        os.umask(old)
    assert mode(tmp_path / "d" / "cloud.json") == 0o600
