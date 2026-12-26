"""Signing in where the provider is someone else's server and there may be nobody at a browser: an
authorization server on an origin of its own, a client that holds a secret, an agent that signs in as
itself, a sign-in finished by pasting an address, and a document that says who the agent is.

All of it runs against real servers (see `oauth_server.py`), the way `test_mcp_oauth.py` does.

登录的提供方是别人的服务器、而且浏览器前可能没有人的情形：在自己的 origin 上的授权服务器、持有密钥的客
户端、以自己的身份登录的 agent、靠贴回一个地址来完成的登录，以及一份说明 agent 是谁的文档。

全部都对着真实的服务器跑（见 `oauth_server.py`），和 `test_mcp_oauth.py` 一样。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from urllib.parse import urlsplit

import httpx2
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from mcp.client.auth import OAuthFlowError
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken
from pydantic import AnyHttpUrl, AnyUrl

from oauth_flow import cloud, config, restart, say_it_ran_out, sign_in, stored
from oauth_server import MachineAuthority, free_port, made_up, serving, serving_machine
from personal_agent.plugins import mcp_auth
from personal_agent.plugins.mcp_conn import McpOperationError, McpStartError, describe_error
from test_v4_remote_auth import reviewed_whoami

UNIQUE_SECRET = made_up("unique", "secret", "5d2c")
BOUND_SECRET = made_up("unique", "secret", "9b7e")
WRONG_SECRET = made_up("wrong", "secret", "0b9c")


@pytest.fixture
async def apps(make_app):
    made = []

    def build(cfg, model=None):
        app = make_app(model, config=cfg)
        made.append(app)
        return app

    yield build
    for app in made:
        await app.stop_services()


def registered(client_id: str, port: int, **extra) -> OAuthClientInformationFull:
    """A client the owner registered with the provider by hand, as a provider holds it."""
    fields = {
        "client_id": client_id,
        "redirect_uris": [AnyUrl(mcp_auth.redirect_uri(port))],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": "mcp",
        **extra,
    }
    return OAuthClientInformationFull.model_validate(fields)


def wanted_to_sign_in(app) -> bool:
    state = app.mcp.state_of("cloud")
    return state.status == "failed" and state.needs_login


# ---- the authorization server is not the MCP server ---------------------------------------------------
# ---- 授权服务器不是 MCP 服务器 ----
async def test_the_two_servers_of_these_tests_really_are_two_origins():
    async with serving(split=True) as served:
        assert not served.url.startswith(served.issuer)
        async with httpx2.AsyncClient() as http:
            found = await http.get(f"{served.issuer}/.well-known/oauth-authorization-server")
            wrong = await http.post(f"{served.url.removesuffix('/mcp')}/token", data={})
        assert found.status_code == 200 and found.json()["issuer"].rstrip("/") == served.issuer
        assert wrong.status_code == 404  # the MCP server has no /token of its own


async def test_a_token_is_refreshed_at_the_authorization_server_even_when_that_is_not_the_mcp_server(
    apps,
):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        found = stored(app)["discovery"]
        assert found["metadata"]["token_endpoint"] == f"{served.issuer}/token"
        assert found["auth_server_url"].rstrip("/") == served.issuer

        # A restart forgets everything the SDK holds in memory; the refresh must still know where
        # to go, and it is not the MCP server's own /token.
        # 重启会忘掉 SDK 放在内存里的一切；刷新依然得知道往哪里去，而那不是 MCP 服务器自己的 /token。
        await restart(app)
        say_it_ran_out(app)
        served.authority.expire_access_tokens()
        await app.mcp.prepare()

        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.refreshes == 1 and served.authority.exchanges == 1


async def test_the_place_of_the_authorization_server_stays_known_through_every_refresh(apps):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        for turn in (1, 2, 3):
            await restart(app)
            say_it_ran_out(app)
            served.authority.expire_access_tokens()
            await app.mcp.prepare()
            assert app.mcp.state_of("cloud").status == "connected"
            assert served.authority.refreshes == turn


async def test_what_the_sign_in_found_out_is_kept_in_the_private_file_and_goes_with_a_sign_out(
    apps,
):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await sign_in(app)
        file = app.mcp.auth_file("cloud")
        assert "discovery" in json.loads(file.read_text())
        assert app.paths.exposed_files() == []
        app.mcp.logout("cloud")
        assert not file.exists()
        again = mcp_auth.FileTokenStorage(file)
        assert again.discovery() is None and not again.signed_in()


def test_what_was_found_out_about_the_authorization_server_comes_back_as_it_was(tmp_path):
    storage = mcp_auth.FileTokenStorage(tmp_path / "cloud.json")
    metadata = OAuthMetadata(
        issuer=AnyHttpUrl("https://auth.example.com"),
        authorization_endpoint=AnyHttpUrl("https://auth.example.com/authorize"),
        token_endpoint=AnyHttpUrl("https://auth.example.com/oauth/token"),
    )
    storage.set_discovery("https://auth.example.com", metadata, None)

    kept = mcp_auth.FileTokenStorage(tmp_path / "cloud.json").discovery()

    assert kept is not None
    server, found, resource = kept
    assert server == "https://auth.example.com"
    assert found is not None and str(found.token_endpoint) == "https://auth.example.com/oauth/token"
    assert resource is None


@pytest.mark.parametrize(
    "content",
    [
        "{}",
        '{"discovery": "text"}',
        '{"discovery": []}',
        '{"discovery": {"metadata": {"issuer": 5}}}',
        '{"discovery": {"metadata": {"issuer": "not a url"}}}',
        '{"discovery": {"resource": {"resource": 7}}}',
    ],
)
def test_a_record_of_the_authorization_server_that_cannot_be_read_is_no_record(tmp_path, content):
    path = tmp_path / "cloud.json"
    path.write_text(content)
    assert mcp_auth.FileTokenStorage(path).discovery() is None


# ---- naming the authorization server a secret may go to ------------------------------------------------
# ---- 指明密钥可以发给哪个授权服务器 ----
async def test_naming_the_right_authorization_server_changes_nothing_for_the_owner(apps):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url, oauth_issuer=served.issuer), port=free_port()))
        await sign_in(app)
        app.clock.advance(10_000)
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.registrations == 1


async def test_a_server_that_leads_elsewhere_than_the_named_authorization_server_is_not_followed(
    apps,
):
    async with serving(split=True) as served:
        elsewhere = "https://auth.elsewhere.example"
        app = apps(config(cloud(served.url, oauth_issuer=elsewhere), port=free_port()))
        shown: list[str] = []

        with pytest.raises(BaseException) as caught:
            await asyncio.wait_for(
                app.mcp.login("cloud", show=shown.append, open_browser=False), 30
            )

        said = describe_error(caught.value, 30)
        assert said == "configured authorization server not advertised"
        assert elsewhere not in said and served.issuer not in said
        # Not even a registration reached the server the MCP server pointed to.
        # 连一次注册都没有发到 MCP 服务器所指的那个服务器。
        assert shown == [] and served.authority.registrations == 0
        assert not served.authority.asked and not app.mcp.signed_in("cloud")


async def test_a_sign_in_that_names_its_server_stops_where_there_is_nothing_to_check_it_against(
    tmp_path,
):
    from personal_agent.config import McpServerConfig

    mcp = "https://mcp.example.com/mcp"

    class TheOwnerIsAsked(Exception):
        pass

    class Browser:
        async def wait(self):
            raise TheOwnerIsAsked

    def provider(**extra):
        shown: list[str] = []
        entry = McpServerConfig.model_validate(
            {"name": "cloud", "transport": "http", "url": mcp, "auth": "oauth", **extra}
        )
        made = mcp_auth.build_provider(
            entry,
            url=mcp,
            storage=mcp_auth.FileTokenStorage(tmp_path / "cloud.json"),
            port=33418,
            interactive=mcp_auth.Interactive(
                show=shown.append, callback=Browser(), open_browser=False
            ),
        )
        # A client already registered, and no metadata found for the authorization server: the
        # place the SDK falls back to is the MCP server's own origin.
        # 已经注册过的客户端，而且没有为授权服务器查到元数据：SDK 退回的地方是 MCP 服务器自己的 origin。
        made.context.client_info = registered("owner-app", 33418)
        made.context.oauth_metadata = None
        return made, shown

    # Without a name the sign-in goes ahead, and the owner is sent to the MCP server's own origin:
    # that is what naming the server is there to stop.
    # 没有指名，登录照常往下走，主人被送去 MCP 服务器自己的 origin：指名就是要拦住这个。
    unnamed, shown = provider()
    with pytest.raises(TheOwnerIsAsked):
        await unnamed._perform_authorization()
    assert shown and shown[0].startswith("https://mcp.example.com/authorize?")

    named, shown = provider(oauth_issuer="https://auth.example.com")
    with pytest.raises(OAuthFlowError, match="no authorization server metadata was found"):
        await named._perform_authorization()
    assert shown == []  # the owner was never shown an address to sign in at


@pytest.mark.parametrize("what", ["no record", "another server"])
async def test_tokens_nothing_ties_to_the_named_server_are_dropped_not_refreshed(apps, what):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url, oauth_issuer=served.issuer), port=free_port()))
        await sign_in(app)
        await restart(app)
        say_it_ran_out(app)
        served.authority.expire_access_tokens()

        # What an older version left (no record of who issued the tokens), or a record that says
        # some other server did.
        # 旧版本留下的东西（没有谁签发了这些令牌的记录），或者一份说是别的服务器签发的记录。
        file = app.mcp.auth_file("cloud")
        data = json.loads(file.read_text())
        if what == "no record":
            del data["discovery"]
        else:
            data["discovery"]["metadata"]["issuer"] = "https://auth.elsewhere.example"
        file.write_text(json.dumps(data))

        await app.mcp.prepare()

        assert wanted_to_sign_in(app)
        assert served.authority.refreshes == 0  # no token was sent anywhere to be refreshed


def test_a_secret_is_only_ever_sent_to_metadata_that_belongs_to_the_named_server():
    from mcp.client.auth.oauth2 import OAuthContext
    from mcp.shared.auth import OAuthClientMetadata

    def context(found: OAuthMetadata | None) -> OAuthContext:
        return OAuthContext(
            server_url="https://mcp.example.com/mcp",
            client_metadata=OAuthClientMetadata(redirect_uris=[AnyUrl("http://127.0.0.1:1/c")]),
            storage=None,  # type: ignore[arg-type]
            redirect_handler=None,
            callback_handler=None,
            oauth_metadata=found,
        )

    def metadata(issuer: str) -> OAuthMetadata:
        return OAuthMetadata(
            issuer=AnyHttpUrl(issuer),
            authorization_endpoint=AnyHttpUrl(f"{issuer}/authorize"),
            token_endpoint=AnyHttpUrl(f"{issuer}/token"),
        )

    pinned = "https://auth.example.com"
    ok = context(metadata(pinned))
    mcp_auth._require_pinned(ok, pinned)  # the right server: nothing to say
    mcp_auth._require_pinned(ok, f"{pinned}/")  # a root issuer, with or without its slash
    mcp_auth._require_pinned(context(metadata("https://other.example.com")), None)  # no name

    other = context(metadata("https://auth.attacker.example"))
    with pytest.raises(OAuthFlowError, match=r"^authorization server issuer mismatch$"):
        mcp_auth._require_pinned(other, pinned)
    assert other.oauth_metadata is None  # what the wrong server said is not kept

    none = context(None)
    with pytest.raises(OAuthFlowError, match="no authorization server metadata was found"):
        mcp_auth._require_pinned(none, pinned)  # the origin's own /token is never the fallback


# ---- a client that holds a secret --------------------------------------------------------------------
# ---- 持有密钥的客户端 ----
async def test_a_client_with_a_secret_presents_it_to_the_authorization_server_and_never_writes_it_down(
    apps, monkeypatch
):
    monkeypatch.setenv("CLOUD_SECRET", "the-owners-own-secret-8f3a")
    async with serving(split=True) as served:
        port = free_port()
        served.authority.clients["owner-app"] = registered(
            "owner-app",
            port,
            client_secret="the-owners-own-secret-8f3a",
            token_endpoint_auth_method="client_secret_basic",
        )
        app = apps(
            config(
                cloud(
                    served.url,
                    oauth_client_id="owner-app",
                    oauth_client_secret_env="CLOUD_SECRET",
                    oauth_issuer=served.issuer,
                ),
                port=port,
            )
        )
        await sign_in(app)

        assert served.authority.registrations == 0 and served.authority.exchanges == 1
        assert "the-owners-own-secret-8f3a" not in app.mcp.auth_file("cloud").read_text()

        # A restart, and a token that ran out: the refresh is made with the secret too, at the
        # authorization server's own token endpoint.
        # 重启一次，令牌过期：刷新同样带着密钥，发往授权服务器自己的令牌端点。
        await restart(app)
        say_it_ran_out(app)
        served.authority.expire_access_tokens()
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.refreshes == 1
        assert "the-owners-own-secret-8f3a" not in app.mcp.auth_file("cloud").read_text()


async def test_the_file_never_gets_the_secret_even_when_a_client_is_kept_in_it(tmp_path):
    secret = "the-owners-own-secret-8f3a"
    path = tmp_path / "cloud.json"
    storage = mcp_auth.FileTokenStorage(
        path, client_id="owner-app", client_secret=secret, issuer="https://auth.example.com"
    )
    await storage.set_client_info(registered("owner-app", 33418))
    await storage.set_tokens(
        OAuthToken(access_token="a-token", token_type="Bearer", refresh_token="r", expires_in=60)
    )
    storage.set_discovery("https://auth.example.com", None, None)

    assert secret not in path.read_text()
    assert json.loads(path.read_text())["client"]["client_id"] == "owner-app"


async def test_the_other_way_of_presenting_a_secret_works_when_the_owner_names_it(
    apps, monkeypatch
):
    monkeypatch.setenv("CLOUD_SECRET", "post-secret-77c1")
    async with serving(split=True) as served:
        port = free_port()
        served.authority.clients["owner-app"] = registered(
            "owner-app",
            port,
            client_secret="post-secret-77c1",
            token_endpoint_auth_method="client_secret_post",
        )
        app = apps(
            config(
                cloud(
                    served.url,
                    oauth_client_id="owner-app",
                    oauth_client_secret_env="CLOUD_SECRET",
                    oauth_issuer=served.issuer,
                    oauth_auth_method="client_secret_post",
                ),
                port=port,
            )
        )
        await sign_in(app)
        assert served.authority.exchanges == 1


async def test_a_wrong_secret_fails_in_the_providers_words_and_is_not_repeated(apps, monkeypatch):
    monkeypatch.setenv("CLOUD_SECRET", "not-the-secret-91ab")
    async with serving(split=True) as served:
        port = free_port()
        served.authority.clients["owner-app"] = registered(
            "owner-app",
            port,
            client_secret="the-real-secret-22de",
            token_endpoint_auth_method="client_secret_basic",
        )
        app = apps(
            config(
                cloud(
                    served.url,
                    oauth_client_id="owner-app",
                    oauth_client_secret_env="CLOUD_SECRET",
                    oauth_issuer=served.issuer,
                ),
                port=port,
            )
        )
        addresses: list[str] = []
        with pytest.raises(BaseException) as caught:
            await sign_in_with(app, addresses)

        said = describe_error(caught.value, 30)
        assert "401" in said or "invalid_client" in said
        assert "not-the-secret-91ab" not in said and "the-real-secret-22de" not in said
        assert not app.mcp.signed_in("cloud") and served.authority.exchanges == 0


async def sign_in_with(app, addresses: list[str]) -> None:
    """The sign-in of `sign_in`, without keeping its result, for the tests that expect it to fail."""
    from oauth_flow import the_owners_browser

    await asyncio.wait_for(
        asyncio.gather(
            app.mcp.login("cloud", show=addresses.append, open_browser=False),
            the_owners_browser(addresses),
        ),
        30,
    )


async def test_a_secret_that_is_not_in_the_environment_stops_before_anything_is_sent(
    apps, monkeypatch
):
    monkeypatch.delenv("CLOUD_SECRET", raising=False)
    async with serving(split=True) as served:
        app = apps(
            config(
                cloud(
                    served.url,
                    oauth_client_id="owner-app",
                    oauth_client_secret_env="CLOUD_SECRET",
                    oauth_issuer=served.issuer,
                ),
                port=free_port(),
            )
        )
        with pytest.raises(McpStartError, match="CLOUD_SECRET is not set"):
            await app.mcp.login("cloud", show=lambda _a: None, open_browser=False)

        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert state.status == "failed" and "CLOUD_SECRET is not set" in state.error
        assert not state.needs_login  # signing in again would not help: the variable is missing
        assert served.authority.registrations == 0


async def test_the_clients_secret_is_what_the_configuration_says_whatever_an_earlier_run_stored(
    tmp_path,
):
    path = tmp_path / "cloud.json"
    stale = mcp_auth.FileTokenStorage(path, port=40123)
    await stale.set_client_info(
        registered(
            "old-registration",
            40123,
            client_secret="old-secret",
            token_endpoint_auth_method="client_secret_post",
        )
    )
    chosen = mcp_auth.FileTokenStorage(
        path,
        client_id="mine",
        client_secret=UNIQUE_SECRET,
        auth_method="client_secret_post",
        issuer="https://auth.example.com",
        port=40123,
    )
    info = await chosen.get_client_info()
    assert info is not None
    assert (info.client_id, info.client_secret) == ("mine", UNIQUE_SECRET)
    assert info.token_endpoint_auth_method == "client_secret_post"
    assert info.issuer == "https://auth.example.com"  # bound to the server that issued it

    plain = await mcp_auth.FileTokenStorage(path, client_id="mine", port=40123).get_client_info()
    assert plain is not None and plain.client_secret is None
    assert plain.token_endpoint_auth_method == "none"  # no secret: a public client, as before

    await chosen.set_tokens(
        OAuthToken(access_token="a", token_type="Bearer", refresh_token="r", expires_in=60)
    )
    assert UNIQUE_SECRET not in path.read_text()


async def test_the_client_the_owner_named_is_bound_to_the_authorization_server_the_owner_named(
    apps, monkeypatch
):
    monkeypatch.setenv("CLOUD_SECRET", BOUND_SECRET)
    app = apps(
        config(
            cloud(
                "https://mcp.example.com/mcp",
                oauth_client_id="owner-app",
                oauth_client_secret_env="CLOUD_SECRET",
                oauth_issuer="https://auth.example.com",
            ),
            port=free_port(),
        )
    )

    # What the hub hands the SDK for this server: the client with its secret, and the server it
    # was issued by, so that the SDK will not present it to any other.
    # 中枢为这个服务器交给 SDK 的东西：带着密钥的客户端，和签发它的服务器，这样 SDK 不会把它出示给别的服务器。
    settings = app.mcp._resolve(app.mcp._state("cloud").config)
    held = await settings.auth.context.storage.get_client_info()

    assert held is not None and held.client_id == "owner-app"
    assert held.client_secret == BOUND_SECRET
    assert held.issuer == "https://auth.example.com"


async def test_a_registration_made_for_another_port_is_forgotten_and_the_next_sign_in_registers_again(
    tmp_path,
):
    path = tmp_path / "cloud.json"
    first = mcp_auth.FileTokenStorage(path, port=40001)
    await first.set_client_info(registered("made-for-40001", 40001))

    same = await mcp_auth.FileTokenStorage(path, port=40001).get_client_info()
    other = await mcp_auth.FileTokenStorage(path, port=40002).get_client_info()

    assert same is not None and same.client_id == "made-for-40001"
    assert other is None  # the provider would send the browser to a port nobody listens on


# ---- finishing a sign-in by pasting an address -------------------------------------------------------
# ---- 靠贴回一个地址来完成登录 ----
def the_browser_pasted_back(shown: list[str], *, edit=None, listening: list[bool] | None = None):
    """What the owner does on a machine with a browser while the agent is on one without: opens the
    address, signs in, and pastes back the address the browser ended on (it could not open that
    address, because nothing listens there).

    主人在有浏览器的机器上做的事，而 agent 在没有浏览器的机器上：打开那个地址、登录，再把浏览器最后
    停在的地址贴回来（那个地址它打不开，因为那里没有人监听）。
    """

    def ask(stop: threading.Event) -> str | None:
        with httpx2.Client() as http:
            response = http.get(shown[0], follow_redirects=False)
        assert response.status_code == 302
        answer = response.headers["location"]
        if listening is not None:
            with socket.socket() as probe:
                listening.append(probe.connect_ex(("127.0.0.1", urlsplit(answer).port or 0)) == 0)
        return edit(answer) if edit else answer

    return ask


async def test_a_sign_in_is_finished_by_pasting_back_the_address_the_browser_ended_on(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown: list[str] = []
        listening: list[bool] = []

        facts = await asyncio.wait_for(
            app.mcp.login(
                "cloud", show=shown.append, ask=the_browser_pasted_back(shown, listening=listening)
            ),
            30,
        )

        assert facts.name == "cloud" and app.mcp.signed_in("cloud")
        assert len(shown) == 1 and served.authority.exchanges == 1
        # Nothing listened on the loopback port: the pasted address was the whole exchange.
        # 回环端口上没有任何东西在监听：贴回来的地址就是全部的交换。
        assert listening == [False]
        app.clock.advance(10_000)
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"


async def test_a_pasted_sign_in_opens_no_browser_on_this_machine(apps, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(mcp_auth.webbrowser, "open", opened.append)
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown: list[str] = []
        await asyncio.wait_for(
            app.mcp.login(
                "cloud", show=shown.append, open_browser=True, ask=the_browser_pasted_back(shown)
            ),
            30,
        )
    assert opened == []


async def test_a_pasted_sign_in_of_a_split_server_is_refreshed_after_a_restart(apps):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown: list[str] = []
        await asyncio.wait_for(
            app.mcp.login("cloud", show=shown.append, ask=the_browser_pasted_back(shown)), 30
        )
        await restart(app)
        say_it_ran_out(app)
        served.authority.expire_access_tokens()
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert served.authority.refreshes == 1


async def test_a_person_pasting_back_may_take_much_longer_than_a_connection_is_given_to_open(
    apps,
):
    async with serving() as served:
        app = apps(config(cloud(served.url, connect_timeout_s=0.5), port=free_port()))
        shown: list[str] = []
        browser = the_browser_pasted_back(shown)

        def slowly(stop: threading.Event) -> str | None:
            # The owner opens the address somewhere else and signs in: far longer than a connection
            # to a server that answers is given.
            # 主人在别处打开那个地址、登录：比一次连到会应答的服务器所给的时间长得多。
            stop.wait(1.5)
            return browser(stop)

        await asyncio.wait_for(app.mcp.login("cloud", show=shown.append, ask=slowly), 30)

        assert app.mcp.signed_in("cloud") and served.authority.exchanges == 1


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        (lambda a: a.replace("state=", "state=x"), "State parameter mismatch"),
        (
            lambda a: a.split("?")[0] + "?error=access_denied&error_description=No",
            "the provider refused authorization",
        ),
        (lambda a: a.split("?")[0], "no `code=`"),
        (lambda a: "", "nothing was pasted"),
        (lambda a: "   \n", "nothing was pasted"),
    ],
    ids=["another state", "the provider said no", "no code", "nothing", "blank"],
)
async def test_an_answer_that_is_not_the_one_asked_for_ends_the_sign_in_and_keeps_nothing(
    apps, edit, why
):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown: list[str] = []
        with pytest.raises(BaseException) as caught:
            await asyncio.wait_for(
                app.mcp.login(
                    "cloud", show=shown.append, ask=the_browser_pasted_back(shown, edit=edit)
                ),
                30,
            )
        assert why in describe_error(caught.value, 30)
        assert not app.mcp.signed_in("cloud") and served.authority.exchanges == 0


async def test_a_pasted_answer_may_be_only_the_query_of_the_address(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        shown: list[str] = []
        only_query = the_browser_pasted_back(shown, edit=lambda a: urlsplit(a).query)
        await asyncio.wait_for(app.mcp.login("cloud", show=shown.append, ask=only_query), 30)
        assert app.mcp.signed_in("cloud")


@pytest.mark.parametrize(
    ("text", "code", "state", "iss"),
    [
        ("http://127.0.0.1:33418/callback?code=abc&state=xyz", "abc", "xyz", None),
        ("  http://127.0.0.1:33418/callback?code=abc&state=xyz\n", "abc", "xyz", None),
        (
            "http://127.0.0.1:1/callback?code=a%2Bb&state=s&iss=https%3A%2F%2Fidp",
            "a+b",
            "s",
            "https://idp",
        ),
        ("/callback?code=abc&state=xyz", "abc", "xyz", None),
        ("code=abc&state=xyz", "abc", "xyz", None),
        ("?code=abc&state=xyz", "abc", "xyz", None),
        ("http://127.0.0.1:33418/callback?code=abc", "abc", None, None),
    ],
)
def test_the_answer_of_a_browser_is_read_from_the_address_or_from_its_query(text, code, state, iss):
    got = mcp_auth.parse_callback_text(text)
    assert (got.code, got.state, got.iss) == (code, state, iss)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", "nothing was pasted"),
        ("  \n ", "nothing was pasted"),
        ("http://127.0.0.1:33418/callback", "no `code=`"),
        ("http://127.0.0.1:33418/callback?state=xyz", "no `code=`"),
        ("http://127.0.0.1:33418/callback?code=&state=xyz", "no `code=`"),
        (
            "https://auth.example.com/authorize?client_id=c&state=s",
            "no `code=`",
        ),  # the wrong address
        (
            "http://127.0.0.1:33418/callback?error=access_denied",
            "^the provider refused authorization$",
        ),
        ("error=server_error&error_description=Try+later", "^the provider refused authorization$"),
    ],
)
def test_a_paste_that_is_not_an_answer_says_what_is_missing(text, why):
    with pytest.raises(OAuthFlowError, match=why):
        mcp_auth.parse_callback_text(text)


def test_a_pasted_refusal_hides_the_remote_description():
    with pytest.raises(OAuthFlowError) as caught:
        mcp_auth.parse_callback_text(f"?error=x&error_description={'z' * 2000}")
    assert str(caught.value) == "the provider refused authorization"


async def test_a_paste_nobody_makes_gives_up_and_lets_the_thread_end():
    ended = threading.Event()

    def ask(stop: threading.Event) -> str | None:
        stop.wait(10)  # a person at a terminal, who never answers
        ended.set()
        return None

    callback = mcp_auth.PastedCallback(ask, wait_s=0.2)
    with pytest.raises(OAuthFlowError, match="nothing was pasted within 0 seconds"):
        await callback.wait()
    # The waiting thread was told to stop, so that it does not hold the exit of the program.
    # 等待的线程被告知停下，这样它不会拖住程序的退出。
    assert await asyncio.to_thread(ended.wait, 5)


async def test_a_paste_that_comes_gives_the_answer_and_lets_the_thread_end():
    stops: list[threading.Event] = []

    def ask(stop: threading.Event) -> str | None:
        stops.append(stop)
        return "code=abc&state=xyz"

    got = await mcp_auth.PastedCallback(ask).wait()
    assert (got.code, got.state) == ("abc", "xyz") and stops[0].is_set()


async def test_the_end_of_the_input_is_no_answer():
    callback = mcp_auth.PastedCallback(lambda stop: None)
    with pytest.raises(OAuthFlowError, match="nothing was pasted"):
        await callback.wait()


def test_a_line_typed_at_the_terminal_is_read_whole():
    reader, writer = os.pipe()
    with os.fdopen(reader, "r") as stream, os.fdopen(writer, "w") as feed:
        feed.write("http://127.0.0.1:33418/callback?code=abc&state=xyz\nnext line\n")
        feed.flush()
        assert mcp_auth.read_line(threading.Event(), stream) == (
            "http://127.0.0.1:33418/callback?code=abc&state=xyz\n"
        )


def test_waiting_for_a_line_ends_when_told_to_stop_and_does_not_block():
    reader, writer = os.pipe()
    with os.fdopen(reader, "r") as stream, os.fdopen(writer, "w"):
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        started = time.monotonic()
        assert mcp_auth.read_line(stop, stream) is None
        assert 0.2 < time.monotonic() - started < 3


def test_a_stream_that_has_ended_gives_an_empty_line():
    reader, writer = os.pipe()
    os.close(writer)
    with os.fdopen(reader, "r") as stream:
        assert mcp_auth.read_line(threading.Event(), stream) == ""


def test_a_stream_with_nothing_to_wait_on_is_read_as_it_is():
    import io

    assert mcp_auth.read_line(threading.Event(), io.StringIO("pasted\n")) == "pasted\n"


# ---- a sign-in made by another process --------------------------------------------------------------
# ---- 另一个进程做的登录 ----
async def test_a_sign_in_made_by_another_process_is_noticed_without_waiting_for_the_back_off(apps):
    async with serving() as served:
        app = apps(config(cloud(served.url), port=free_port()))
        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert wanted_to_sign_in(app) and state.failures == 1

        await app.mcp.prepare()  # nothing changed, so the back-off still holds
        assert state.failures == 1 and state.status == "failed"

        # `pa mcp login cloud`, run in a shell into the container the agent is running in.
        # `pa mcp login cloud`，在进入 agent 所在容器的一个 shell 里运行。
        await sign_in(app)
        await app.mcp.prepare()  # the clock has not moved

        assert state.status == "connected" and not state.needs_login
        assert [t.name for t in state.tools] == ["whoami"]


async def test_a_failure_that_has_nothing_to_do_with_signing_in_still_waits_for_the_back_off(apps):
    async with serving() as served:
        # The server is there but its address is wrong for this machine: not a sign-in matter.
        # 服务器在，但它的地址在这台机器上不对：不是登录的事。
        app = apps(config(cloud(served.url.replace("/mcp", "/nowhere")), port=free_port()))
        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert state.status == "failed"
        before = state.failures
        await app.mcp.prepare()
        assert state.failures == before


# ---- an agent that signs in as itself -----------------------------------------------------------------
# ---- 以自己的身份登录的 agent ----
def agent(served, **extra) -> dict:
    """The entry of a server that lets an agent in with credentials of its own."""
    entry = cloud(
        served.url,
        auth="client_credentials",
        oauth_client_id=served.machine.client_id,
        oauth_issuer=served.machine.issuer,
        oauth_client_secret_env="AGENT_SECRET",
    )
    entry.update(extra)
    return entry


def pair(kind: str) -> tuple[str, str]:
    """A private key and its public key, in PEM."""
    if kind == "rsa":
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    else:
        key = ec.generate_private_key({"p256": ec.SECP256R1, "p384": ec.SECP384R1}[kind]())
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private, public


async def test_an_agent_that_signs_in_as_itself_connects_with_no_one_there(apps, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))

        await app.mcp.prepare()  # a run: no browser, nobody to wait for

        state = app.mcp.state_of("cloud")
        assert state.status == "connected" and not state.needs_login
        assert machine.proofs == ["client_secret_basic"]
        conn = state.conn
        assert conn is not None
        result = await reviewed_whoami(app)
        assert result.content[0].text == "agent-1|mcp"  # type: ignore[union-attr]


async def test_the_token_request_of_an_agent_names_what_it_asks_for_and_who_it_is_for(
    apps, monkeypatch
):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        await app.mcp.prepare()

        [asked] = machine.asked
        assert asked["grant_type"] == "client_credentials"
        assert asked["scope"] == "mcp"
        assert asked["resource"] == served.url  # the token is for this server and no other
        assert "client_secret" not in asked  # the proof was the header's, not the body's


async def test_the_other_way_of_presenting_the_secret_is_used_when_the_owner_names_it(
    apps, monkeypatch
):
    machine = MachineAuthority(methods=frozenset({"client_secret_post"}))
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served, oauth_auth_method="client_secret_post"), port=free_port()))
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"
        assert machine.proofs == ["client_secret_post"]


async def test_a_secret_the_server_does_not_accept_fails_without_a_sign_in_to_ask_for(
    apps, monkeypatch
):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", "a-secret-the-server-has-never-seen")
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        await app.mcp.prepare()

        state = app.mcp.state_of("cloud")
        assert state.status == "failed" and machine.rejected == 1
        assert "a-secret-the-server-has-never-seen" not in state.error
        # A person cannot fix this by signing in: the notes do not send them to `pa mcp login`.
        # 人靠登录解决不了这个：提示里不会把他们派去 `pa mcp login`。
        assert not state.needs_login


async def test_an_agent_that_is_asked_to_log_in_only_proves_its_credentials(apps, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        shown: list[str] = []
        facts = await asyncio.wait_for(
            app.mcp.login("cloud", show=shown.append, open_browser=False), 30
        )
        assert facts.name == "cloud" and shown == []  # no address, no browser, no waiting
        assert machine.proofs == ["client_secret_basic"]


async def test_a_login_with_credentials_the_server_refuses_says_so(apps, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", WRONG_SECRET)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        with pytest.raises(BaseException) as caught:
            await asyncio.wait_for(app.mcp.login("cloud", show=lambda _a: None), 30)
        said = describe_error(caught.value, 30)
        assert "invalid_client" in said or "401" in said
        assert WRONG_SECRET not in said


async def test_an_agent_keeps_its_token_across_a_restart_and_asks_for_a_new_one_when_it_runs_out(
    apps, monkeypatch
):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        await app.mcp.prepare()
        assert len(machine.proofs) == 1

        await restart(app)  # the token is still good: no request is made for another
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected" and len(machine.proofs) == 1

        await restart(app)
        say_it_ran_out(app)
        machine.forget_everyone()  # the server would turn the old one down
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected" and len(machine.proofs) == 2
        assert stored(app)["tokens"]["access_token"] in machine.tokens


async def test_replacing_a_revoked_token_still_requires_a_new_tool_call(apps, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        await app.mcp.prepare()
        machine.forget_everyone()

        conn = app.mcp.state_of("cloud").conn
        assert conn is not None
        with pytest.raises(McpOperationError, match=r"^unavailable$"):
            await reviewed_whoami(app)
        assert len(machine.proofs) == 2
        result = await reviewed_whoami(app)

        assert result.content[0].text == "agent-1|mcp"  # type: ignore[union-attr]
        assert len(machine.proofs) == 2  # a second token, with no one asked


async def test_an_agent_is_not_sent_to_another_authorization_server_than_the_one_it_names(
    apps, monkeypatch
):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(
            config(agent(served, oauth_issuer="https://auth.elsewhere.example"), port=free_port())
        )

        await app.mcp.prepare()

        state = app.mcp.state_of("cloud")
        assert state.status == "failed"
        assert machine.proofs == [] and machine.rejected == 0  # the secret never left
        assert state.error == "configured authorization server not advertised"


@pytest.mark.parametrize(
    ("kind", "algorithm"), [("rsa", "RS256"), ("p256", "ES256"), ("p384", "ES384")]
)
async def test_an_agent_can_prove_who_it_is_with_a_signed_assertion(
    apps, monkeypatch, kind, algorithm
):
    private, public = pair(kind)
    machine = MachineAuthority(methods=frozenset({"private_key_jwt"}), public_key=public)
    # A .env line holds no line break: the key's own are written as \n.
    # .env 的一行里放不下换行：密钥自己的换行写成 \n。
    monkeypatch.setenv("AGENT_KEY", private.replace("\n", "\\n"))
    async with serving_machine(machine) as served:
        app = apps(
            config(
                agent(served, oauth_client_secret_env=None, oauth_private_key_env="AGENT_KEY"),
                port=free_port(),
            )
        )

        await app.mcp.prepare()

        assert app.mcp.state_of("cloud").status == "connected"
        assert machine.proofs == ["private_key_jwt"]
        # The assertion is meant for the authorization server and for no one else (RFC 7523).
        # 这份断言是给授权服务器的，不是给别人的（RFC 7523）。
        assert [a.rstrip("/") for a in machine.audiences] == [machine.issuer]
        assert mcp_auth.signing_algorithm(private) == algorithm
        assert private.splitlines()[1] not in app.mcp.auth_file("cloud").read_text()


async def test_a_key_with_real_line_breaks_works_as_well(apps, monkeypatch):
    private, public = pair("rsa")
    machine = MachineAuthority(methods=frozenset({"private_key_jwt"}), public_key=public)
    monkeypatch.setenv("AGENT_KEY", private)
    async with serving_machine(machine) as served:
        app = apps(
            config(
                agent(served, oauth_client_secret_env=None, oauth_private_key_env="AGENT_KEY"),
                port=free_port(),
            )
        )
        await app.mcp.prepare()
        assert app.mcp.state_of("cloud").status == "connected"


async def test_a_signature_the_server_cannot_check_is_refused_and_the_key_is_not_repeated(
    apps, monkeypatch
):
    private, _ = pair("rsa")
    _, someone_elses_public = pair("rsa")
    machine = MachineAuthority(
        methods=frozenset({"private_key_jwt"}), public_key=someone_elses_public
    )
    monkeypatch.setenv("AGENT_KEY", private.replace("\n", "\\n"))
    async with serving_machine(machine) as served:
        app = apps(
            config(
                agent(served, oauth_client_secret_env=None, oauth_private_key_env="AGENT_KEY"),
                port=free_port(),
            )
        )
        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert state.status == "failed" and machine.rejected == 1
        assert private.splitlines()[1] not in state.error


@pytest.mark.parametrize(
    "value",
    ["not a key at all", "-----BEGIN PRIVATE KEY-----\\nAAAA\\n-----END PRIVATE KEY-----", ""],
)
async def test_a_key_that_is_not_a_key_is_said_so_without_repeating_it(apps, monkeypatch, value):
    machine = MachineAuthority(methods=frozenset({"private_key_jwt"}))
    monkeypatch.setenv("AGENT_KEY", value or " ")
    async with serving_machine(machine) as served:
        app = apps(
            config(
                agent(served, oauth_client_secret_env=None, oauth_private_key_env="AGENT_KEY"),
                port=free_port(),
            )
        )
        await app.mcp.prepare()
        state = app.mcp.state_of("cloud")
        assert state.status == "failed" and machine.proofs == [] and machine.rejected == 0
        assert "PEM private key" in state.error
        assert "AAAA" not in state.error and "not a key at all" not in state.error


def test_a_key_that_cannot_sign_a_token_request_is_named_for_what_is_wrong_with_it():
    from cryptography.hazmat.primitives.asymmetric import ed25519

    ed = (
        ed25519.Ed25519PrivateKey.generate()
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with pytest.raises(McpStartError, match="only an RSA key or an EC key"):
        mcp_auth.signing_algorithm(ed)

    locked = (
        rsa.generate_private_key(public_exponent=65537, key_size=2048)
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"passphrase"),
        )
        .decode()
    )
    with pytest.raises(McpStartError, match="without a passphrase"):
        mcp_auth.signing_algorithm(locked)

    p521 = (
        ec.generate_private_key(ec.SECP521R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    assert mcp_auth.signing_algorithm(p521) == "ES512"
    odd = (
        ec.generate_private_key(ec.SECP256K1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )
    with pytest.raises(McpStartError, match="only an RSA key or an EC key"):
        mcp_auth.signing_algorithm(odd)


def test_the_way_a_key_is_kept_in_env_is_undone_before_it_is_used():
    assert mcp_auth.pem_text("-----BEGIN X-----\\nabc\\n-----END X-----") == (
        "-----BEGIN X-----\nabc\n-----END X-----"
    )
    assert mcp_auth.pem_text("  line\nbreaks stay\n ") == "line\nbreaks stay"


async def test_nothing_an_agent_signs_in_with_ends_up_in_what_the_owner_is_shown(apps, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    async with serving_machine(machine) as served:
        app = apps(config(agent(served), port=free_port()))
        await app.mcp.prepare()

        shown = repr(app.mcp.report("cloud")) + repr(app.mcp.summaries()) + repr(app.mcp.notes())
        kept = app.mcp.auth_file("cloud").read_text()
        assert machine.secret not in shown and machine.secret not in kept
        assert app.mcp.summaries()[0].auth == "client_credentials"
        assert app.mcp.signed_in("cloud") is False  # "signed in" is about a person's sign-in
        assert app.paths.exposed_files() == []


# ---- a document that says who the agent is --------------------------------------------------------------
# ---- 一份说明 agent 是谁的文档 ----
DOCUMENT = "https://agent.example.com/oauth/client-metadata.json"


def test_the_document_names_the_product_and_the_loopback_redirect_and_nothing_else():
    document = mcp_auth.client_metadata_document(DOCUMENT, 40123)

    assert document["client_id"] == DOCUMENT  # the address is the id
    assert document["redirect_uris"] == ["http://127.0.0.1:40123/callback"]
    assert document["client_name"] == mcp_auth.CLIENT_NAME
    assert document["token_endpoint_auth_method"] == "none"  # a public client
    assert set(document) == {
        "client_id",
        "client_name",
        "redirect_uris",
        "grant_types",
        "response_types",
        "token_endpoint_auth_method",
    }
    # It is a complete client record as the provider reads it.
    # 它是提供方读到的一份完整的客户端记录。
    assert OAuthClientInformationFull.model_validate(document).client_id == DOCUMENT


async def test_a_provider_that_reads_client_documents_is_not_asked_to_register_the_agent(apps):
    async with serving(
        split=True, metadata_extra={"client_id_metadata_document_supported": True}
    ) as served:
        port = free_port()
        # What the provider does when it is handed the address as a client id: it fetches the
        # document there. Here the document is the one the agent itself would serve.
        # 提供方拿到一个地址当作客户端 id 时做的事：去那里取文档。这里的文档就是 agent 自己会提供的那份。
        # (The scope is the provider's own policy for the client, not part of the document.)
        # （scope 是提供方对这个客户端自己的策略，不在文档里。）
        served.authority.clients[DOCUMENT] = OAuthClientInformationFull.model_validate(
            {**mcp_auth.client_metadata_document(DOCUMENT, port), "scope": "mcp"}
        )
        app = apps(config(cloud(served.url), port=port, client_metadata_url=DOCUMENT))

        await sign_in(app)

        assert served.authority.registrations == 0
        app.clock.advance(10_000)
        await app.mcp.prepare()
        conn = app.mcp.state_of("cloud").conn
        assert conn is not None
        result = await reviewed_whoami(app)
        assert result.content[0].text == f"{DOCUMENT}|mcp"  # type: ignore[union-attr]


async def test_a_provider_that_does_not_read_client_documents_gets_the_usual_registration(apps):
    async with serving(split=True) as served:
        app = apps(config(cloud(served.url), port=free_port(), client_metadata_url=DOCUMENT))
        await sign_in(app)
        assert served.authority.registrations == 1


async def test_a_client_the_owner_named_is_used_even_when_a_document_is_configured(apps):
    async with serving(
        split=True, metadata_extra={"client_id_metadata_document_supported": True}
    ) as served:
        port = free_port()
        served.authority.clients["owner-app"] = registered("owner-app", port)
        app = apps(
            config(
                cloud(served.url, oauth_client_id="owner-app"),
                port=port,
                client_metadata_url=DOCUMENT,
            )
        )
        await sign_in(app)
        app.clock.advance(10_000)
        await app.mcp.prepare()

        assert served.authority.registrations == 0
        conn = app.mcp.state_of("cloud").conn
        assert conn is not None
        result = await reviewed_whoami(app)
        assert result.content[0].text == "owner-app|mcp"  # type: ignore[union-attr]
