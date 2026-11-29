"""A real MCP server behind a real OAuth authorization server, served over HTTP on this machine.

The sign-in code (`mcp_auth.py`, `McpHub.login`) is thin glue around the SDK's OAuth client, so the
only test worth having runs it against a server that really answers the discovery, registration,
authorization, code-exchange and refresh requests. The SDK carries one for its own examples
(`examples/stories/_shared/auth.py` in modelcontextprotocol/python-sdk, MIT); this is a small one in
the same shape, with refresh tokens and a few switches for a test to turn.

一个真实的 MCP 服务器，躲在一个真实的 OAuth 授权服务器后面，在这台机器上通过 HTTP 提供服务。

登录相关的代码（`mcp_auth.py`、`McpHub.login`）是围着 SDK 的 OAuth 客户端的一层薄胶水，所以唯一值得有的
测试，是对着一个真的会回答发现、注册、授权、换取授权码、刷新这些请求的服务器去跑。SDK 自己的示例里带了
一个（modelcontextprotocol/python-sdk 的 `examples/stories/_shared/auth.py`，MIT）；这里是一个形状相同的
小版本，带刷新令牌，以及几个供测试拨动的开关。
"""

from __future__ import annotations

import asyncio
import secrets
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl

SCOPE = "mcp"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Authority(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """The sign-in side. It asks nobody: whoever follows the authorization address is the owner.

    登录这一侧。它不问任何人：谁去访问授权地址，谁就是主人。
    """

    def __init__(self) -> None:
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, AccessToken] = {}
        self.refresh: dict[str, RefreshToken] = {}
        self.registrations = 0
        self.asked: list[AuthorizationParams] = []
        """What each authorization request asked for."""
        self.exchanges = 0
        self.refreshes = 0
        self.lifetime_s = 3600
        self.refusing = False
        """While set, refreshing fails (as if the provider were having a bad moment)."""

    # ---- switches for a test ---------------------------------------------------------------
    def expire_access_tokens(self) -> None:
        """As if every access token had run out (the refresh tokens still work)."""
        self.access.clear()

    def forget_everyone(self) -> None:
        """As if the owner had been signed out on the provider's side."""
        self.access.clear()
        self.refresh.clear()

    # ---- the provider interface ------------------------------------------------------------
    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        assert client_info.client_id is not None
        self.registrations += 1
        self.clients[client_info.client_id] = client_info

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        assert client.client_id is not None
        self.asked.append(params)
        code = AuthorizationCode(
            code=f"code_{secrets.token_hex(16)}",
            client_id=client.client_id,
            scopes=params.scopes or [SCOPE],
            expires_at=time.time() + 300,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        self.codes[code.code] = code
        return construct_redirect_uri(str(params.redirect_uri), code=code.code, state=params.state)

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        self.exchanges += 1
        del self.codes[authorization_code.code]
        return self._issue(
            authorization_code.client_id, authorization_code.scopes, authorization_code.resource
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        found = self.access.get(token)
        if found is None or (found.expires_at is not None and found.expires_at < time.time()):
            return None
        return found

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        found = self.refresh.get(refresh_token)
        return found if found is not None and found.client_id == client.client_id else None

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        if self.refusing or refresh_token.token not in self.refresh:
            raise TokenError("invalid_grant", "that refresh token is not valid any more")
        self.refreshes += 1
        del self.refresh[refresh_token.token]  # rotated, as providers are told to
        return self._issue(
            refresh_token.client_id, scopes or refresh_token.scopes, refresh_token.resource
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self.access.pop(token.token, None)
        self.refresh.pop(token.token, None)

    # ---- helpers ---------------------------------------------------------------------------
    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        access = f"access_{secrets.token_hex(16)}"
        refresh = f"refresh_{secrets.token_hex(16)}"
        self.access[access] = AccessToken(
            token=access,
            client_id=client_id,
            scopes=scopes,
            expires_at=int(time.time()) + self.lifetime_s,
            resource=resource,
        )
        self.refresh[refresh] = RefreshToken(
            token=refresh, client_id=client_id, scopes=scopes, resource=resource
        )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=self.lifetime_s,
            scope=" ".join(scopes),
            refresh_token=refresh,
        )


@dataclass
class Served:
    url: str
    """The address of the MCP endpoint."""
    authority: Authority
    server: MCPServer


def protected_server(base: str, authority: Authority) -> MCPServer:
    server = MCPServer(
        "cloud",
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(base),
            resource_server_url=AnyHttpUrl(f"{base}/mcp"),
            required_scopes=[SCOPE],
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
            ),
            validate_token_resource=True,
        ),
        auth_server_provider=authority,
    )

    @server.tool(description="Who the server thinks is calling.")
    def whoami() -> str:
        token = get_access_token()
        assert token is not None
        return f"{token.client_id}|{','.join(token.scopes)}"

    return server


@asynccontextmanager
async def serving(authority: Authority | None = None) -> AsyncIterator[Served]:
    """Serve the protected MCP server on a free port of this machine until the block ends.

    在这台机器的一个空闲端口上提供这个受保护的 MCP 服务器，直到代码块结束。
    """
    authority = authority or Authority()
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    server = protected_server(base, authority)
    app = server.streamable_http_app(
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    # A client may still hold a stream open when the test ends: do not wait for it for long.
    # 测试结束时客户端可能还握着一条流：不要为它等太久。
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        access_log=False,
        lifespan="on",
        timeout_graceful_shutdown=1,
    )
    web = uvicorn.Server(config)
    task = asyncio.create_task(web.serve())
    try:
        for _ in range(500):
            if web.started:
                break
            if task.done():
                task.result()
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("the test server did not start")
        yield Served(f"{base}/mcp", authority, server)
    finally:
        web.should_exit = True
        await asyncio.wait_for(task, 10)
