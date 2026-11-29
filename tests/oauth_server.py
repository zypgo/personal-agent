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

It comes in three shapes: the authorization server inside the MCP server (as the SDK's examples have it),
split off onto an origin of its own (as most hosted services are, and where a refresh sent to the MCP
server's own address would miss), and a server that signs an agent in as itself (`client_credentials`,
which the SDK's server does not do), with the client's secret or signed assertion checked for real.

它有三种形状：授权服务器在 MCP 服务器里面（SDK 的示例就是这样）；分到自己的 origin 上（大多数托管服务是
这样，而发往 MCP 服务器自己地址的刷新在这里会落空）；以及一个让 agent 以自己的身份登录的服务器
（`client_credentials`，SDK 的服务器不做这个），客户端的密钥或签名断言会被真正校验。
"""

from __future__ import annotations

import asyncio
import base64
import secrets
import socket
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

import jwt
import uvicorn
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    ProviderTokenVerifier,
    RefreshToken,
    TokenError,
    TokenVerifier,
    construct_redirect_uri,
)
from mcp.server.auth.routes import build_metadata, create_auth_routes
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

SCOPE = "mcp"


def made_up(*parts: str) -> str:
    """A value that stands for a secret in a test, joined from parts so that a scan of the source for
    secrets does not take it for a real one.

    测试里代表密钥的一个值，由几段拼成，这样扫描源码里的密钥时，不会把它当成真的。
    """
    return "-".join(parts)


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
    issuer: str = ""
    """The authorization server's issuer: the MCP server's own origin, unless it was split off."""


def protected_server(
    base: str,
    authority: Authority | None = None,
    *,
    issuer: str | None = None,
    verifier: TokenVerifier | None = None,
) -> MCPServer:
    """The MCP server. With `issuer` the authorization server is somewhere else and this one only
    checks tokens (with `verifier`, or else the `authority`'s own record of them).

    MCP 服务器。给了 `issuer`，授权服务器就在别处，这一个只检查令牌（用 `verifier`，或者用
    `authority` 自己对令牌的记录）。
    """
    if issuer is None:
        assert authority is not None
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
    else:
        if verifier is None:
            assert authority is not None
            verifier = ProviderTokenVerifier(authority)
        server = MCPServer(
            "cloud",
            auth=AuthSettings(
                issuer_url=AnyHttpUrl(issuer),
                resource_server_url=AnyHttpUrl(f"{base}/mcp"),
                required_scopes=[SCOPE],
                validate_token_resource=True,
            ),
            token_verifier=verifier,
        )

    @server.tool(description="Who the server thinks is calling.")
    def whoami() -> str:
        token = get_access_token()
        assert token is not None
        return f"{token.client_id}|{','.join(token.scopes)}"

    return server


@asynccontextmanager
async def _listening(app: Any, port: int) -> AsyncIterator[None]:
    """Serve an ASGI app on a port of this machine until the block ends.

    在这台机器的一个端口上提供一个 ASGI 应用，直到代码块结束。
    """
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
        yield
    finally:
        web.should_exit = True
        await asyncio.wait_for(task, 10)


def _two_ports() -> tuple[int, int]:
    first = free_port()
    second = free_port()
    while second == first:
        second = free_port()
    return first, second


def authorization_app(
    authority: Authority,
    issuer: str,
    metadata_extra: dict[str, Any] | None = None,
) -> Starlette:
    """The authorization server on its own: the SDK's endpoints, and any extra field the test wants
    in its metadata (such as `client_id_metadata_document_supported`).

    单独的授权服务器：SDK 的各个端点，以及测试想放进它元数据里的任何额外字段（比如
    `client_id_metadata_document_supported`）。
    """
    options = ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE])
    routes = create_auth_routes(authority, AnyHttpUrl(issuer), client_registration_options=options)
    if metadata_extra:
        document = build_metadata(
            AnyHttpUrl(issuer), None, options, RevocationOptions()
        ).model_dump(mode="json", exclude_none=True)
        document.update(metadata_extra)

        async def metadata(_request: Request) -> JSONResponse:
            return JSONResponse(document)

        routes.insert(0, Route("/.well-known/oauth-authorization-server", metadata))
    return Starlette(routes=routes)


@asynccontextmanager
async def serving(
    authority: Authority | None = None,
    *,
    split: bool = False,
    metadata_extra: dict[str, Any] | None = None,
) -> AsyncIterator[Served]:
    """Serve the protected MCP server on a free port of this machine until the block ends. With
    `split` its authorization server is served on another port, as a different origin.

    在这台机器的一个空闲端口上提供这个受保护的 MCP 服务器，直到代码块结束。`split` 的话，它的授权服务器
    在另一个端口上提供，是另一个 origin。
    """
    authority = authority or Authority()
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    if not split:
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        server = protected_server(base, authority)
        async with _listening(server.streamable_http_app(transport_security=security), port):
            yield Served(f"{base}/mcp", authority, server, base)
        return
    port, issuer_port = _two_ports()
    base = f"http://127.0.0.1:{port}"
    issuer = f"http://127.0.0.1:{issuer_port}"
    server = protected_server(base, authority, issuer=issuer)
    async with (
        _listening(authorization_app(authority, issuer, metadata_extra), issuer_port),
        _listening(server.streamable_http_app(transport_security=security), port),
    ):
        yield Served(f"{base}/mcp", authority, server, issuer)


# ---- an authorization server that signs an agent in as itself ------------------------------------------
# ---- 一个让 agent 以自己的身份登录的授权服务器 ----
JWT_BEARER = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"


@dataclass
class MachineAuthority:
    """The `client_credentials` grant, with the client's proof checked for real: a secret (sent in
    the `Authorization` header or in the body, whichever the client is allowed to use) or a signed
    assertion (RFC 7523: whose audience must be this server's own issuer).

    `client_credentials` 授权，客户端的证明被真正校验：一个密钥（放在 `Authorization` 头里或放在请求体
    里，客户端被允许用哪种就用哪种），或者一份签名断言（RFC 7523：它的受众必须是这个服务器自己的签
    发者）。
    """

    client_id: str = "agent-1"
    secret: str = "the-clients-own-secret"
    methods: frozenset[str] = frozenset({"client_secret_basic"})
    """How a client may prove who it is: client_secret_basic, client_secret_post, private_key_jwt."""
    public_key: str | None = None
    """The PEM public key that checks a signed assertion."""
    lifetime_s: int = 3600
    issuer: str = ""
    tokens: dict[str, AccessToken] = field(default_factory=dict)
    proofs: list[str] = field(default_factory=list)
    """How each accepted token request proved who it was."""
    rejected: int = 0
    audiences: list[str] = field(default_factory=list)
    """The audience of each accepted assertion."""
    asked: list[dict[str, str]] = field(default_factory=list)
    """The form of each accepted token request, without the proof itself."""

    def _proof(self, request: Request, form: dict[str, str]) -> str | None:
        header = request.headers.get("authorization", "")
        if header.startswith("Basic "):
            try:
                who, _, secret = base64.b64decode(header[6:]).decode().partition(":")
            except ValueError:
                return None
            ok = (unquote(who), unquote(secret)) == (self.client_id, self.secret)
            return "client_secret_basic" if ok else None
        if form.get("client_secret"):
            ok = (form.get("client_id"), form["client_secret"]) == (self.client_id, self.secret)
            return "client_secret_post" if ok else None
        if form.get("client_assertion_type") == JWT_BEARER and self.public_key:
            try:
                claims = jwt.decode(
                    form.get("client_assertion", ""),
                    self.public_key,
                    algorithms=["RS256", "ES256", "ES384", "ES512"],
                    audience=[
                        self.issuer,
                        f"{self.issuer}/",
                    ],  # a root issuer, with or without its slash
                    options={"require": ["exp", "iat", "jti"]},
                )
            except jwt.PyJWTError:
                return None
            if claims.get("iss") != self.client_id or claims.get("sub") != self.client_id:
                return None
            self.audiences.append(claims["aud"])
            return "private_key_jwt"
        return None

    async def token(self, request: Request) -> JSONResponse:
        form = {key: str(value) for key, value in (await request.form()).items()}
        if form.get("grant_type") != "client_credentials":
            self.rejected += 1
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)
        proof = self._proof(request, form)
        if proof is None or proof not in self.methods:
            self.rejected += 1
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        self.proofs.append(proof)
        self.asked.append(
            {k: v for k, v in form.items() if k not in ("client_secret", "client_assertion")}
        )
        scopes = form["scope"].split() if form.get("scope") else [SCOPE]
        access = f"machine_{secrets.token_hex(16)}"
        self.tokens[access] = AccessToken(
            token=access,
            client_id=self.client_id,
            scopes=scopes,
            expires_at=int(time.time()) + self.lifetime_s,
            resource=form.get("resource"),
        )
        return JSONResponse(
            {
                "access_token": access,
                "token_type": "Bearer",
                "expires_in": self.lifetime_s,
                "scope": " ".join(scopes),
            }
        )

    async def metadata(self, _request: Request) -> JSONResponse:
        return JSONResponse(
            {
                # The SDK's resource server lists its authorization server with the slash a root
                # address is rendered with; the issuer is compared as a plain string.
                # SDK 的资源服务器列出授权服务器时，带着根地址被渲染出来的那个斜杠；签发者按普通字符串比较。
                "issuer": f"{self.issuer}/",
                "token_endpoint": f"{self.issuer}/token",
                "authorization_endpoint": f"{self.issuer}/authorize",
                "response_types_supported": ["code"],
                "grant_types_supported": ["client_credentials"],
                "token_endpoint_auth_methods_supported": sorted(self.methods),
                "token_endpoint_auth_signing_alg_values_supported": ["RS256", "ES256"],
                "scopes_supported": [SCOPE],
            }
        )

    def forget_everyone(self) -> None:
        """As if every token had been revoked."""
        self.tokens.clear()

    async def verify_token(self, token: str) -> AccessToken | None:
        found = self.tokens.get(token)
        if found is None or (found.expires_at is not None and found.expires_at < time.time()):
            return None
        return found


@dataclass
class ServedMachine:
    url: str
    machine: MachineAuthority
    server: MCPServer


@asynccontextmanager
async def serving_machine(machine: MachineAuthority) -> AsyncIterator[ServedMachine]:
    """Serve the protected MCP server, and next to it the authorization server of `machine`.

    提供受保护的 MCP 服务器，旁边是 `machine` 的授权服务器。
    """
    port, issuer_port = _two_ports()
    base = f"http://127.0.0.1:{port}"
    machine.issuer = f"http://127.0.0.1:{issuer_port}"
    server = protected_server(base, issuer=machine.issuer, verifier=machine)
    issuer_app = Starlette(
        routes=[
            Route("/.well-known/oauth-authorization-server", machine.metadata),
            Route("/token", machine.token, methods=["POST"]),
        ]
    )
    security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    async with (
        _listening(issuer_app, issuer_port),
        _listening(server.streamable_http_app(transport_security=security), port),
    ):
        yield ServedMachine(f"{base}/mcp", machine, server)
