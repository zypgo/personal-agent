"""Signing in to an MCP server that asks for OAuth (`auth = "oauth"` or `"client_credentials"`).

Remote MCP servers that act for a person (a tracker, a mailbox, a calendar) no longer hand out a key
to paste into a header: the person signs in, once, in a browser, and the client holds a token that
it refreshes by itself. The MCP specification builds this on the standard OAuth 2.1 pieces
(protected-resource metadata, authorization-server metadata, PKCE, a client that registers itself,
is pre-registered or is named by a metadata document it hosts); the SDK carries them out. This module
is what the SDK leaves to the application:

* **Where the tokens live.** One private file per server (`mcp-auth/NAME.json`, mode 0600), outside
  the database, so a backup of the database never carries a sign-in and `pa mcp logout` is a delete.
* **Never asking by surprise.** A connection made while the agent runs is not allowed to open a
  browser or wait for anyone: with no usable token it stops and says `pa mcp login NAME`. Only that
  command signs in.
* **The browser round trip.** `pa mcp login` prints the address (and opens it, when it can), then
  waits on a loopback port for the browser to be sent back with the code. Where there is no browser
  to open (the container the agent runs in on a host), `--paste` takes the address the browser ended
  on instead: the owner signs in on any machine and hands the address back.
* **What survives a restart.** The SDK keeps two things only in memory that a restart must not lose:
  when the token runs out, and where the authorization server's token endpoint is. Without the first
  a stale token is sent until the server turns it down; without the second a refresh is sent to the
  MCP server's own address, which only works when the two happen to be the same server.
* **Whom a secret is sent to.** A pre-registered client may hold a secret, and an agent that acts on
  its own holds a secret or a signing key. Those go to the authorization server named in
  `oauth_issuer` and nowhere else: a server that leads somewhere else stops the sign-in before
  anything is sent. The secret is read from the environment each time and never written to the file.

By default the client is public (no secret): the token is protected by PKCE and by who holds the file.
A server whose provider needs a pre-registered client names it in `oauth_client_id` (with
`oauth_client_secret_env` when it has a secret), and the redirect address
`http://127.0.0.1:PORT/callback` has to be registered with the provider. A provider that supports
client ID metadata documents can instead be given `[mcp] client_metadata_url`, the address of the
document the web channel serves, and nothing needs registering.

登录一个要求 OAuth 的 MCP 服务器（`auth = "oauth"` 或 `"client_credentials"`）。

替人办事的远程 MCP 服务器（工单系统、邮箱、日历）不再发一个密钥让人贴进请求头：人在浏览器里登录一次，
客户端拿着一个令牌，并自己刷新它。MCP 规范建立在标准的 OAuth 2.1 组件上（受保护资源元数据、授权服务器
元数据、PKCE，以及一个自己注册、预先注册、或由自己托管的一份元数据文档来指明的客户端）；SDK 负责执行
它们。这个模块是 SDK 留给应用的部分：

* **令牌放在哪。** 每个服务器一个私有文件（`mcp-auth/NAME.json`，权限 0600），不在数据库里，所以备份数
  据库永远不会带上一份登录，而 `pa mcp logout` 就是删文件。
* **绝不意外地询问。** agent 运行期间建立的连接，不允许打开浏览器，也不允许等任何人：没有可用的令牌，
  它就停下来，说 `pa mcp login NAME`。只有那条命令才会登录。
* **浏览器的往返。** `pa mcp login` 打印地址（能的话还会打开它），然后在一个本机回环端口上，等浏览器带着
  授权码被送回来。没有浏览器可开的地方（部署在主机上时 agent 所在的容器），`--paste` 改为接收浏览器最后
  停在的那个地址：主人在任何一台机器上登录，再把地址交回来。
* **重启后还留着什么。** SDK 有两样东西只放在内存里，而重启不该丢：令牌什么时候到期，以及授权服务器的令牌
  端点在哪。没有前一样，过期的令牌会被一直发送到服务器拒绝为止；没有后一样，刷新会被发往 MCP 服务器
  自己的地址，而这只有在两者恰好是同一个服务器时才行得通。
* **密钥发给谁。** 预先注册的客户端可能有一个密钥，自己行动的 agent 则持有一个密钥或一把签名私钥。它们只
  会发给 `oauth_issuer` 里写明的授权服务器，不会发给别处：服务器把人引向别处，登录会在任何东西发出前停下。
  密钥每次都从环境变量里读，绝不写进文件。

客户端默认是公开的（没有密钥）：令牌靠 PKCE 和谁持有这个文件来保护。如果某个服务器的提供方需要预先注册的
客户端，就写在 `oauth_client_id` 里（有密钥的话再加 `oauth_client_secret_env`），并且重定向地址
`http://127.0.0.1:PORT/callback` 必须在提供方那里注册过。支持“客户端 ID 元数据文档”的提供方，则可以改为配
置 `[mcp] client_metadata_url`，也就是 web 渠道所托管的那份文档的地址，什么都不用注册。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import os
import re
import select
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TextIO
from urllib.parse import parse_qs, urlsplit
from weakref import WeakValueDictionary

import httpx2
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from mcp.client.auth import OAuthClientProvider, OAuthFlowError
from mcp.client.auth.extensions.client_credentials import (
    ClientCredentialsOAuthProvider,
    PrivateKeyJWTOAuthProvider,
    SignedJWTParameters,
)
from mcp.client.auth.oauth2 import OAuthContext
from mcp.client.auth.utils import extract_field_from_www_auth, issuers_match
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthMetadata,
    OAuthToken,
    ProtectedResourceMetadata,
)
from pydantic import AnyUrl

from personal_agent.config import McpServerConfig
from personal_agent.plugins.mcp_conn import McpStartError, NeedsLogin, unwrap
from personal_agent.plugins.mcp_wire import (
    HANDSHAKE,
    McpOperationError,
    SentPost,
    first_sse_open,
    read_bounded,
    sent_post,
)

log = logging.getLogger(__name__)


class _SignInIsNotAnError(logging.Filter):
    """The SDK logs, with a traceback, the `NeedsLogin` that a connection made while the agent runs
    raises to say "sign in first". That is the product doing what it is meant to, and the owner is
    told in a sentence, so the traceback is dropped.

    SDK 会把 agent 运行期间建立的连接为了说“先登录”而抛出的 `NeedsLogin`，连同堆栈一起记成日志。那
    是产品在做它该做的事，而且主人会听到一句话，所以丢掉这份堆栈。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if isinstance(unwrap(exc), NeedsLogin):
            return False
        # SDK errors can contain callback state, provider bodies and redirect URLs.
        record.msg = "MCP OAuth failure" if exc else "MCP OAuth event"
        record.args = ()
        record.exc_info = record.exc_text = None
        return True


logging.getLogger("mcp.client.auth.oauth2").addFilter(_SignInIsNotAnError())

LOGIN_WAIT_S = 300.0
EXPIRY_MARGIN_S = 60.0
"""An access token is treated as run out this long before it does, so it is refreshed in good time
rather than turned down halfway through a request."""
CALLBACK_PATH = "/callback"
CLIENT_METADATA_PATH = "/oauth/client-metadata.json"
"""Where the web channel serves the client ID metadata document (see `client_metadata_document`)."""
MAX_REQUEST_BYTES = 16_384
MAX_METADATA_BYTES = 64 * 1024
MAX_TOKEN_BYTES = 16 * 1024
MAX_AUTH_FILE_BYTES = 256 * 1024
MAX_SCOPES = 64
MAX_SCOPE_BYTES = 256
MAX_SCOPE_LIST_BYTES = 4096
CLIENT_NAME = "Qixu 栖序 (personal-agent)"
_NAME_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def _bounded_input(text: str) -> str:
    try:
        if len(text) <= MAX_REQUEST_BYTES and len(text.encode()) <= MAX_REQUEST_BYTES:
            return text
    except UnicodeError:
        pass
    raise OAuthFlowError("invalid authorization response")


def _callback_fields(query: str) -> dict[str, str]:
    if not query.isprintable() and query:
        raise OAuthFlowError("invalid authorization response")
    fields = parse_qs(_bounded_input(query), keep_blank_values=True)
    if any(len(fields.get(key, ())) > 1 for key in ("code", "state", "iss", "error")):
        raise OAuthFlowError("ambiguous authorization response")
    return {key: values[0] for key, values in fields.items()}


_PAGE = (
    "<!doctype html><meta charset=utf-8><title>Qixu</title>"
    "<body style='font:16px system-ui;margin:3em auto;max-width:28em'>"
    "<h3>{title}</h3><p>{body}</p>"
)


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}{CALLBACK_PATH}"


def client_metadata_document(client_metadata_url: str, port: int) -> dict[str, Any]:
    """The client ID metadata document: what a provider that supports them fetches from the client's
    own address to learn who it is, instead of the client registering with it. The address is the
    client's id. It names nothing but the product and the loopback redirect, so it is safe to serve
    to anyone.

    客户端 ID 元数据文档：支持这种文档的提供方会去客户端自己的地址取一份，以此了解客户端是谁，而不用
    客户端去它那里注册。这个地址就是客户端的 id。里面除了产品名和回环重定向地址，什么都没有，所以可
    以放心提供给任何人。
    """
    return {
        "client_id": client_metadata_url,
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect_uri(port)],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }


def token_file(directory: Path, server: str) -> Path:
    """Where one server's sign-in is kept. The name is the server's configured name, made safe.

    一个服务器的登录放在哪。名字是服务器配置的名字，处理成了安全的形式。
    """
    return directory / f"{_NAME_SAFE.sub('_', server)}.json"


@dataclass
class _TokenEpoch:
    """Invalidate live users of a file even if unlink fails or no file exists yet."""

    number: int = 0


_epochs: WeakValueDictionary[Path, _TokenEpoch] = WeakValueDictionary()
_storing: ContextVar[_Durable | None] = ContextVar("oauth_store", default=None)
_signing: ContextVar[_Provider | None] = ContextVar("oauth_login", default=None)


# ---- where the tokens live -----------------------------------------------------------------------
# ---- 令牌放在哪 ----
class FileTokenStorage:
    """The SDK's token storage, in one private file.

    SDK 的令牌存储，放在一个私有文件里。
    """

    def __init__(
        self,
        path: Path,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        auth_method: str | None = None,
        issuer: str | None = None,
        port: int = 33418,
    ) -> None:
        """`client_id` (and, if it has one, `client_secret`) is a client the provider issued in
        advance. The secret comes from the caller, who read it from the environment: it is held here
        in memory only and never written to the file.

        `client_id`（有的话再加 `client_secret`）是提供方事先发好的客户端。密钥由调用方从环境变量里读来传
        入：它只放在这里的内存中，绝不写进文件。
        """
        self.path = path
        self.epoch = _epochs.setdefault(path.absolute(), _TokenEpoch())
        self._client_id = client_id
        self._client_secret = client_secret
        self._auth_method = auth_method
        self._issuer = issuer
        self._port = port

    # ---- the file ---------------------------------------------------------------------------
    def _bytes(self) -> bytes:
        with self.path.open("rb") as handle:
            raw = handle.read(MAX_AUTH_FILE_BYTES + 1)
        if len(raw) > MAX_AUTH_FILE_BYTES:
            raise McpOperationError("too_large")
        return raw

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self._bytes().decode(), object_pairs_hook=_unique_object)
        except (OSError, ValueError, RecursionError, McpOperationError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, Any]) -> None:
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if len(payload) > MAX_AUTH_FILE_BYTES:
            raise McpOperationError("too_large")
        with contextlib.suppress(FileNotFoundError):
            if self.path.stat().st_size > MAX_AUTH_FILE_BYTES:
                raise McpOperationError("too_large")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".auth-", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
            os.chmod(temp, 0o600)
            source = _storing.get()
            if source is not None and source.context.storage is self:
                source.check_credentials()
            os.replace(temp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp)
            raise

    def signed_in(self) -> bool:
        tokens = self._read().get("tokens")
        return isinstance(tokens, dict) and bool(tokens.get("access_token"))

    def login_epoch(self) -> str:
        """The Hub compares this publication marker to the generation in its database."""
        data = self._read()
        if "login_epoch" not in data:
            return ""
        marker = data["login_epoch"]
        if isinstance(marker, str) and re.fullmatch(r"published\.[a-f0-9]{32}", marker):
            return marker
        return "invalid"

    def clear(self) -> bool:
        """Forget the sign-in. True if there was one.

        忘掉这次登录。原来有登录就返回 True。
        """
        self.epoch.number += 1
        try:
            self.path.unlink()
        except FileNotFoundError:
            return False
        return True

    # ---- what the SDK asks for ----------------------------------------------------------------
    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        try:
            return OAuthToken.model_validate(raw) if raw else None
        except ValueError:
            return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        data = self._read()
        # An interrupted replacement must never inherit the previous grant.
        data.pop("binding", None)
        data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        # The SDK keeps "when does it run out" only in memory; the file keeps it, so that a token
        # read back after a restart is known to be stale and gets refreshed, not sent and turned down.
        # SDK 只在内存里记着“什么时候到期”；文件里也记一份，这样重启之后读回来的令牌，会被当作已过期而去
        # 刷新，而不是被发出去再被拒绝。
        if tokens.expires_in is not None:
            data["expires_at"] = time.time() + tokens.expires_in
        else:
            data.pop("expires_at", None)
        provider = _storing.get()
        if provider is not None and provider.context.storage is self:
            # Bind discovery, registration and token in the very same atomic replacement.
            provider.check_credentials()
            ctx = provider.context
            if _signing.get() is provider and ctx.client_info is not None and not self._client_id:
                data["client"] = ctx.client_info.model_dump(mode="json", exclude_none=True)
            data["requested_scope"] = ctx.client_metadata.scope or ""
            data["binding"] = provider._binding(tokens)
            data["discovery"] = self._discovery_record(
                ctx.auth_server_url, ctx.oauth_metadata, ctx.protected_resource_metadata
            )
            if provider.pending_login is not None:
                provider.pending_login.candidate = data
                provider.pending_login.verified = False
                return
        self._write(data)

    def expires_at(self) -> float | None:
        """When the stored access token runs out (seconds since the epoch), if the provider said.

        已存的访问令牌什么时候到期（自纪元起的秒数），提供方说过的话。
        """
        value = self._read().get("expires_at")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            with contextlib.suppress(OverflowError):
                if math.isfinite(value):
                    return float(value)
        return None

    def _preregistered(self) -> OAuthClientInformationFull | None:
        if not self._client_id:
            return None
        method = (self._auth_method or "client_secret_basic") if self._client_secret else "none"
        return OAuthClientInformationFull(
            client_id=self._client_id,
            client_secret=self._client_secret or None,
            redirect_uris=[AnyUrl(redirect_uri(self._port))],
            token_endpoint_auth_method=method,
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            # The issuer a registration is bound to (SEP-2352): the SDK then refuses to present it
            # to any other authorization server.
            # 注册所绑定的签发者（SEP-2352）：SDK 因此会拒绝把它出示给任何别的授权服务器。
            issuer=self._issuer,
        )

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        # A client named in the configuration is the one to use, whatever an earlier run stored.
        # 配置里写明的客户端就是要用的那个，不管之前某次运行存过什么。
        configured = self._preregistered()
        if configured is not None:
            return configured
        raw = self._read().get("client")
        if raw:
            try:
                stored = OAuthClientInformationFull.model_validate(raw)
            except ValueError:
                return None
            # A registration made for another port cannot receive this port's redirect: forget it,
            # and the next sign-in registers again.
            # 为另一个端口做的注册，收不到这个端口的重定向：忘掉它，下一次登录会重新注册。
            wanted = redirect_uri(self._port)
            if stored.redirect_uris and wanted not in {str(uri) for uri in stored.redirect_uris}:
                return None
            return stored
        return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        login = _signing.get()
        if login is not None and login.context.storage is self:
            # The SDK holds this registration in memory until the grant is complete.
            login.check_credentials()
            return
        data = self._read()
        data["client"] = client_info.model_dump(mode="json", exclude_none=True)
        self._write(data)

    # ---- what the SDK does not ask for, and a restart must not lose ---------------------------------
    # ---- SDK 不会要、而重启不该丢的东西 ----
    def set_discovery(
        self,
        auth_server_url: str | None,
        metadata: OAuthMetadata | None,
        resource: ProtectedResourceMetadata | None,
        *,
        binding: str | None = None,
    ) -> None:
        """Remember where the authorization server is (what the sign-in just found out), so that a
        token can be refreshed at its token endpoint after a restart.

        记住授权服务器在哪（刚才这次登录查明的），这样重启之后，令牌才能在它的令牌端点上刷新。
        """
        data = self._read()
        data["binding"] = binding
        data["discovery"] = self._discovery_record(auth_server_url, metadata, resource)
        self._write(data)

    @staticmethod
    def _discovery_record(
        auth_server_url: str | None,
        metadata: OAuthMetadata | None,
        resource: ProtectedResourceMetadata | None,
    ) -> dict[str, Any]:
        return {
            "auth_server_url": auth_server_url,
            "metadata": metadata.model_dump(mode="json", exclude_none=True) if metadata else None,
            "resource": resource.model_dump(mode="json", exclude_none=True) if resource else None,
        }

    def matches_grant(self, binding: str, tokens: OAuthToken) -> bool:
        data = self._read()
        return data.get("binding") == binding and data.get("tokens") == tokens.model_dump(
            mode="json", exclude_none=True
        )

    def requested_scope(self) -> str | None:
        value = self._read().get("requested_scope")
        return value if isinstance(value, str) else None

    def revision(self) -> bytes | None:
        """A live provider must observe logout or replacement by a different process."""
        try:
            return hashlib.sha256(self._bytes()).digest()
        except FileNotFoundError:
            return None

    def discovery(
        self,
    ) -> tuple[str | None, OAuthMetadata | None, ProtectedResourceMetadata | None] | None:
        """What `set_discovery` kept, or None if nothing usable was kept."""
        raw = self._read().get("discovery")
        if not isinstance(raw, dict):
            return None
        try:
            metadata = (
                OAuthMetadata.model_validate(raw["metadata"]) if raw.get("metadata") else None
            )
            resource = (
                ProtectedResourceMetadata.model_validate(raw["resource"])
                if raw.get("resource")
                else None
            )
        except ValueError:
            return None
        server = raw.get("auth_server_url")
        return (server if isinstance(server, str) else None), metadata, resource


# ---- the browser round trip ------------------------------------------------------------------------
# ---- 浏览器的往返 ----
class LoopbackCallback:
    """A one-shot web server on 127.0.0.1 that the browser is sent back to with the code.

    一个一次性的、监听 127.0.0.1 的 web 服务器，浏览器带着授权码被送回到这里。
    """

    def __init__(self, port: int, *, wait_s: float = LOGIN_WAIT_S) -> None:
        self.port = port
        self.wait_s = wait_s
        self._server: asyncio.Server | None = None
        self._result: asyncio.Future[AuthorizationCodeResult] | None = None

    async def __aenter__(self) -> LoopbackCallback:
        self._result = asyncio.get_running_loop().create_future()
        try:
            self._server = await asyncio.start_server(
                self._serve, "127.0.0.1", self.port, limit=MAX_REQUEST_BYTES
            )
        except OSError as exc:
            raise OAuthFlowError(
                f"port {self.port} is not free ({exc.strerror}); choose another with "
                "`[mcp] oauth_port` in config.toml"
            ) from exc
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()

    async def wait(self) -> AuthorizationCodeResult:
        assert self._result is not None
        try:
            return await asyncio.wait_for(asyncio.shield(self._result), self.wait_s)
        except TimeoutError:
            raise OAuthFlowError(f"no sign-in came back within {self.wait_s:.0f} seconds") from None

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
            writer.close()
            return
        try:
            if len(head) > MAX_REQUEST_BYTES:
                raise ValueError
            line = head.partition(b"\r\n")[0].decode("ascii")
            method, address, version = line.split(" ")
            if not line.isprintable() or version not in {"HTTP/1.0", "HTTP/1.1"} or "#" in address:
                raise ValueError
            target = urlsplit(address)
        except ValueError:
            await self._reply(writer, 400, "Not signed in", "Invalid authorization response.")
            return
        if method != "GET" or target.scheme or target.netloc or target.path != CALLBACK_PATH:
            await self._reply(writer, 404, "Not found", "This address is only for signing in.")
            return
        try:
            query = _callback_fields(target.query)
        except OAuthFlowError:
            await self._reply(writer, 400, "Not signed in", "Invalid authorization response.")
            return
        assert self._result is not None
        if "error" in query:
            if not self._result.done():
                self._result.set_exception(OAuthFlowError("the provider refused authorization"))
            await self._reply(
                writer, 400, "Not signed in", "The provider refused. Go back to the terminal."
            )
            return
        if not query.get("code"):
            await self._reply(writer, 400, "Not signed in", "No code came with it.")
            return
        if not self._result.done():
            self._result.set_result(
                AuthorizationCodeResult(
                    code=query["code"], state=query.get("state"), iss=query.get("iss")
                )
            )
        await self._reply(
            writer, 200, "Response received", "You can close this tab and check the terminal."
        )

    @staticmethod
    async def _reply(writer: asyncio.StreamWriter, status: int, title: str, body: str) -> None:
        page = _PAGE.format(title=title, body=body).encode()
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found"}.get(status, "OK")
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/html; charset=utf-8\r\n"
            f"Content-Length: {len(page)}\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n".encode()
            + page
        )
        with contextlib.suppress(OSError):
            await writer.drain()
        writer.close()


class CallbackSource(Protocol):
    """Where the answer of the browser comes from: a loopback port, or a person pasting it back."""

    async def wait(self) -> AuthorizationCodeResult: ...


def parse_callback_text(text: str) -> AuthorizationCodeResult:
    """The answer of a browser, as far as it was pasted: the whole address it ended on, or only the
    query part of it (`code=...&state=...`).

    浏览器的回答，按贴回来的那部分来读：它最后停在的整个地址，或者只是其中的查询部分
    （`code=...&state=...`）。
    """
    text = _bounded_input(text).strip()
    if not text:
        raise OAuthFlowError("nothing was pasted")
    if not text.isprintable():
        raise OAuthFlowError("invalid authorization response")
    try:
        address = text.startswith("/") or re.match(r"^https?://", text, re.I)
        query = urlsplit(text).query if address else text.lstrip("?")
    except ValueError:
        raise OAuthFlowError("invalid authorization response") from None
    found = _callback_fields(query)
    if "error" in found:
        raise OAuthFlowError("the provider refused authorization")
    if not found.get("code"):
        raise OAuthFlowError(
            "there is no `code=` in what was pasted; paste the whole address the browser ended on"
        )
    return AuthorizationCodeResult(
        code=found["code"], state=found.get("state"), iss=found.get("iss")
    )


class PastedCallback:
    """The answer of the browser, typed back in. For a machine with no browser of its own (the
    container the agent runs in on a host): the owner opens the address anywhere, signs in, and the
    browser is sent to `http://127.0.0.1:PORT/callback?code=...`, where nothing listens and the page
    fails, but the address bar holds the answer. Pasting that address here is the whole exchange.

    `ask(stop)` reads one line and returns it, or returns None once `stop` is set. It runs on a
    thread; `stop` is how a timeout or a Ctrl-C lets that thread end instead of blocking the exit.

    浏览器的回答，由人敲回来。给没有自带浏览器的机器用（部署在主机上时 agent 所在的容器）：主人在任何地方
    打开那个地址、登录，浏览器会被送往 `http://127.0.0.1:PORT/callback?code=...`，那里没有人监听，页面会
    打不开，但地址栏里就是回答。把那个地址贴到这里，就是全部的交换。

    `ask(stop)` 读一行并返回它，一旦 `stop` 被设置就返回 None。它跑在一个线程上；`stop` 是超时或 Ctrl-C
    让这个线程结束、而不是堵住退出的办法。
    """

    def __init__(
        self, ask: Callable[[threading.Event], str | None], *, wait_s: float = LOGIN_WAIT_S
    ) -> None:
        self._ask = ask
        self.wait_s = wait_s

    async def wait(self) -> AuthorizationCodeResult:
        stop = threading.Event()
        try:
            text = await asyncio.wait_for(asyncio.to_thread(self._ask, stop), self.wait_s)
        except TimeoutError:
            raise OAuthFlowError(f"nothing was pasted within {self.wait_s:.0f} seconds") from None
        finally:
            stop.set()
        if text is None:
            raise OAuthFlowError("nothing was pasted")
        return parse_callback_text(text)


def read_line(stop: threading.Event, stream: TextIO | None = None) -> str | None:
    """One line from the terminal, waiting in short turns so that `stop` can end the wait.

    终端里的一行，分成很短的几轮来等，这样 `stop` 能结束这次等待。
    """
    stream = stream or sys.stdin
    while not stop.is_set():
        try:
            ready, _, _ = select.select([stream], [], [], 0.25)
        except (OSError, ValueError):  # no file descriptor to wait on (a replaced stdin)
            ready = [stream]
        if ready and not stop.is_set():
            return _bounded_input(stream.readline(MAX_REQUEST_BYTES + 1))
    return None


# ---- the provider ----------------------------------------------------------------------------------
# ---- 提供者 ----
@dataclass(frozen=True, repr=False)
class AuthReview:
    """Only for the initiating owner. Approval includes one continuation of this operation."""

    server: str
    method: str
    tool: str | None
    reason: str
    previous_issuer: str | None
    issuer: str
    previous_scopes: tuple[str, ...]
    scopes: tuple[str, ...]


@dataclass
class Interactive:
    """What an interactive sign-in does with the authorization address and the answer.

    一次交互式登录，拿授权地址和回答做什么。
    """

    show: Callable[[str], None]
    callback: CallbackSource
    open_browser: bool = True
    review: Callable[[AuthReview], Awaitable[bool]] | None = None
    require_current: Callable[[], None] | None = None


@dataclass(repr=False)
class _Challenge:
    post: SentPost
    storage: FileTokenStorage
    current: Callable[[], None]
    review: Callable[[AuthReview], Awaitable[bool]]
    previous_issuer: str | None
    previous_client: str | None
    step_up: bool
    approved: AuthReview | None = None
    issued: bool = False

    def verify(self) -> None:
        self.post.check()
        self.verify_owner()

    def verify_owner(self) -> None:
        try:
            self.current()
        except Exception:
            raise McpOperationError("stale") from None


_challenge: ContextVar[_Challenge | None] = ContextVar("oauth_challenge", default=None)
_AUTH_FIELD = re.compile(
    r'[ \t]*([A-Za-z][A-Za-z0-9_-]*)=(?:"([\x20-\x21\x23-\x5b\x5d-\x7e]*)"|([A-Za-z0-9._~:/+-]+))[ \t]*'
)


def _one_bearer(response: httpx2.Response) -> bool:
    """Require a single challenge and the same interpretation as the SDK's field extractor."""
    headers = response.headers.get_list("www-authenticate")
    if len(headers) != 1 or len(headers[0]) > MAX_REQUEST_BYTES:
        return False
    header = headers[0]
    if not header.lower().startswith("bearer "):
        return False
    fields: dict[str, str] = {}
    pos = len("bearer ")
    while pos < len(header):
        match = _AUTH_FIELD.match(header, pos)
        if not match or match[1].lower() in fields:
            return False
        fields[match[1].lower()] = match[2] if match[2] is not None else match[3]
        pos = match.end()
        if pos == len(header):
            break
        if header[pos] != "," or pos + 1 == len(header):
            return False
        pos += 1
    return bool(fields) and all(
        fields.get(name) == extract_field_from_www_auth(response, name)
        for name in ("error", "scope", "resource_metadata")
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    item = dict(pairs)
    if len(item) != len(pairs):
        raise ValueError("duplicate OAuth field")
    return item


def _initial_challenge(response: httpx2.Response, raw: bytes) -> None:
    # First login supports older servers with no parameters. Conflicting instructions,
    # even before the first grant, cannot choose a browser destination or scope.
    headers = response.headers.get_list("www-authenticate")
    if headers and not (
        len(headers) == 1 and (headers[0].strip().lower() == "bearer" or _one_bearer(response))
    ):
        raise McpOperationError("invalid")
    if raw.lstrip().startswith(b"{"):
        try:
            data = json.loads(raw, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            raise McpOperationError("invalid") from None
        error = extract_field_from_www_auth(response, "error")
        if "result" in data or (error is not None and data.get("error", error) != error):
            raise McpOperationError("invalid")


def _scope_limits(scopes: list[str]) -> None:
    if len(scopes) > MAX_SCOPES:
        raise McpOperationError("too_large")
    for scope in scopes:
        if not isinstance(scope, str) or not re.fullmatch(r"[\x21\x23-\x5b\x5d-\x7e]+", scope):
            raise McpOperationError("invalid")
        if len(scope) > MAX_SCOPE_BYTES:
            raise McpOperationError("too_large")
    if len(" ".join(scopes)) > MAX_SCOPE_LIST_BYTES:
        raise McpOperationError("too_large")


def _check_metadata(raw: bytes) -> None:
    """Reject ambiguous JSON and oversized scope sets before the SDK can compose a login URL."""
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise McpOperationError("integrity") from None
    if not isinstance(data, dict):
        raise McpOperationError("integrity")
    offered = data.get("scopes_supported")
    if isinstance(offered, list):
        _scope_limits(offered)
    if isinstance(scope := data.get("scope"), str):
        _scope_limits(scope.split())
    for name in ("issuer", "authorization_endpoint", "registration_endpoint", "token_endpoint"):
        address = data.get(name)
        if isinstance(address, str) and len(address.encode()) > MAX_REQUEST_BYTES:
            raise McpOperationError("too_large")


async def _explicit_refusal(response: httpx2.Response, post: SentPost) -> bool:
    """Only a clear Bearer challenge can precede review. Ambiguous tool outcomes stop."""
    if not _one_bearer(response):
        return False
    status = response.status_code
    error = extract_field_from_www_auth(response, "error")
    if status == 403:
        if error != "insufficient_scope" or not extract_field_from_www_auth(response, "scope"):
            return False
    elif status != 401 or error not in (None, "invalid_token"):
        return False
    read_only = post.method in HANDSHAKE or post.method == "tools/list"
    if not read_only and (not post.tool or len(post.tool) > 128 or not post.tool.isprintable()):
        return False
    # A sensitive operation additionally requires an unambiguous, bounded OAuth error body.
    try:
        length = response.headers.get("content-length")
        size = int(length) if length is not None else None
        if (
            size is not None and not 0 <= size <= MAX_REQUEST_BYTES
        ) or "content-encoding" in response.headers:
            return False
        raw = await read_bounded(response, MAX_REQUEST_BYTES, post.check)
        if size is not None and len(raw) != size:
            return False
        if not raw and read_only:
            return True
        body = json.loads(raw, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError, httpx2.StreamError):
        return False
    expected = "invalid_token" if status == 401 else "insufficient_scope"
    return (
        isinstance(body, dict)
        and body.get("error") == expected
        and set(body) <= {"error", "error_description", "error_uri"}
        and all(isinstance(v, str) for v in body.values())
    )


def _require_pinned(context: OAuthContext, issuer: str | None) -> None:
    """With an issuer named in the configuration, a secret is only sent to the token endpoint of
    metadata found for that issuer. Anything else held is dropped along with the tokens, so the next
    request starts discovery afresh instead of refreshing against it.

    配置里写明了签发者时，密钥只会发往为这个签发者查到的元数据里的令牌端点。手里别的东西会连同令牌一起
    丢掉，这样下一个请求会重新开始发现，而不是对着它去刷新。
    """
    if issuer is None:
        return
    found = context.oauth_metadata
    if found is not None and issuers_match(str(found.issuer), issuer):
        return
    context.oauth_metadata = None
    context.clear_tokens()
    if found is None:
        raise OAuthFlowError("no authorization server metadata was found")
    raise OAuthFlowError("authorization server issuer mismatch")


@dataclass(repr=False)
class _PendingLogin:
    storage: FileTokenStorage
    current: Callable[[], None]
    revision: bytes | None
    epoch: int
    candidate: dict[str, Any] | None = None
    verified: bool = False

    def check(self) -> None:
        try:
            self.current()
        except Exception:
            raise McpOperationError("stale") from None
        if self.epoch != self.storage.epoch.number or self.revision != self.storage.revision():
            raise McpOperationError("stale")


class _Durable(OAuthClientProvider):
    """What every provider here keeps across a restart (see the module docstring): the expiry of a
    stored token, which the SDK tracks only in memory (without it a token read from the file is sent
    until the server turns it down, and a rejected token starts a whole new sign-in instead of a
    refresh), and where the authorization server is (without it a refresh goes to the MCP server's
    own `/token`).

    这里每个提供者在重启之后保留的东西（见模块文档）：已存令牌的到期时间，SDK 只在内存里跟踪它（没有它，
    从文件读来的令牌会被一直发送到服务器拒绝为止，而被拒绝的令牌会引发一整次新登录，而不是一次刷新）；
    以及授权服务器在哪（没有它，刷新会发往 MCP 服务器自己的 `/token`）。
    """

    _issuer: str | None = None
    _requested: tuple[str, ...] = ()
    _granted: frozenset[str] | None = None
    _record: bytes | None = None
    _epoch: int | None = None
    pending_login: _PendingLogin | None = None
    _login_finished = False
    _authority: Callable[[], None] | None = None

    def bind_authority(self, current: Callable[[], None]) -> None:
        """Bind even unsolicited background traffic to the account that opened the connection."""
        if (
            self._authority is not None
            or self.pending_login
            or self._initialized
            or self._login_finished
        ):
            raise McpOperationError("disabled")
        self._authority = current
        self.check_credentials()

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        """Guard every SDK discovery, registration, redirect and token exchange, including refresh."""
        flow = super().async_auth_flow(request)
        try:
            outgoing = await anext(flow)
            while True:
                self.check_credentials()
                auxiliary = outgoing is not request
                if auxiliary:
                    if len(str(outgoing.url).encode()) > MAX_REQUEST_BYTES:
                        raise McpOperationError("too_large")
                    outgoing.headers["accept-encoding"] = "gzip, deflate, identity"
                response = yield outgoing
                self.check_credentials()
                if auxiliary:
                    form = outgoing.headers.get("content-type", "").startswith(
                        "application/x-www-form-urlencoded"
                    )
                    limit = MAX_TOKEN_BYTES if form else MAX_METADATA_BYTES
                    raw = await read_bounded(response, limit, self.check_credentials)
                    if response.is_success:
                        _check_metadata(raw)
                elif response.status_code in (401, 403):
                    raw = await read_bounded(response, MAX_REQUEST_BYTES, self.check_credentials)
                    if self._granted is None:
                        _initial_challenge(response, raw)
                outgoing = await flow.asend(response)
        except StopAsyncIteration:
            return
        finally:
            await flow.aclose()

    def begin_login(self, current: Callable[[], None]) -> None:
        """Hold a new account or machine grant in memory for this explicit login only."""
        storage = self.context.storage
        if (
            not isinstance(storage, FileTokenStorage)
            or self.pending_login is not None
            or self._initialized
            or self._login_finished
        ):
            raise McpOperationError("disabled")
        self.check_credentials()
        self._authority = None
        self.pending_login = _PendingLogin(
            storage, current, storage.revision(), storage.epoch.number
        )
        self.check_credentials()

    def commit_login(self, *, epoch: str | None = None) -> bool:
        """Called once by the Hub after the authenticated handshake and its final owner check."""
        login = self.pending_login
        if login is None or not login.verified:
            raise McpOperationError("disabled")
        try:
            self.check_credentials()
            if login.candidate is None:
                if epoch is not None:
                    raise McpOperationError("stale")
                return False
            if epoch is not None:
                if not re.fullmatch(r"published\.[a-f0-9]{32}", epoch):
                    raise McpOperationError("invalid")
                login.candidate["login_epoch"] = epoch
            token = _storing.set(self)
            try:
                login.storage._write(login.candidate)
            finally:
                _storing.reset(token)
            return True
        finally:
            self.pending_login = None
            self._login_finished = True
            self.context.clear_tokens()

    def _select_authorization_server(self, advertised: list[str]) -> str:
        if self._issuer is None:
            return super()._select_authorization_server(advertised)
        for server in advertised:
            if issuers_match(server, self._issuer):
                return server
        raise OAuthFlowError("configured authorization server not advertised")

    def configure_scopes(self, scopes: list[str]) -> None:
        _scope_limits(scopes)
        self._requested = tuple(sorted(set(scopes)))
        self._select_scopes_callback = self._select_scopes

    async def _select_scopes(self, offered: list[str]) -> list[str]:
        # Empty configuration follows discovery on the initial grant. A challenge cannot
        # extend an existing grant, even when the client runs without a browser.
        _scope_limits(offered)
        if self._granted is not None:
            return sorted(self._granted)
        return list(self._requested or offered)

    def _binding(self, tokens: OAuthToken, *, requested: str | None = None) -> str:
        """Associate the SDK's issuer/client pair with this exact service and consent."""
        ctx = self.context
        evidence = [
            ctx.server_url,
            ctx.client_metadata_url,
            ctx.client_metadata.grant_types,
            self._issuer,
            self._requested,
            (ctx.client_metadata.scope or "") if requested is None else requested,
            tokens.bound_client_id,
            tokens.bound_issuer,
            sorted((tokens.scope or "").split()),
            ctx.auth_server_url,
            ctx.oauth_metadata.model_dump(mode="json", exclude_none=True)
            if ctx.oauth_metadata
            else None,
            ctx.protected_resource_metadata.model_dump(mode="json", exclude_none=True)
            if ctx.protected_resource_metadata
            else None,
        ]
        return hashlib.sha256(json.dumps(evidence, sort_keys=True).encode()).hexdigest()

    async def _initialize(self) -> None:
        self.check_credentials()
        storage = self.context.storage
        previous = storage.revision() if isinstance(storage, FileTokenStorage) else None
        epoch = storage.epoch.number if isinstance(storage, FileTokenStorage) else None
        await super()._initialize()
        if not isinstance(storage, FileTokenStorage):
            return
        self._record, self._epoch, self._granted = previous, epoch, None
        if self.context.current_tokens is not None:
            expires_at = storage.expires_at()
            if expires_at is None and self.context.current_tokens.expires_in is not None:
                self.context.clear_tokens()
                return
            if expires_at is not None:
                self.context.token_expiry_time = expires_at - EXPIRY_MARGIN_S
            self._restore(storage)
            if self.context.current_tokens is not None:
                self._require_record()

    def _require_record(self) -> None:
        storage = self.context.storage
        if not isinstance(storage, FileTokenStorage) or self._epoch is None:
            return
        if (
            self._epoch == storage.epoch.number
            and (
                self._record is not None or self._granted is None or self.pending_login is not None
            )
            and self._record == storage.revision()
        ):
            return
        self.context.clear_tokens()
        if isinstance(self, _Provider):
            self.login_needed = True
            if self.interactive:
                raise McpOperationError("stale")
            raise NeedsLogin("MCP sign-in changed. Sign in again.")
        raise OAuthFlowError("MCP credentials changed")

    def check_credentials(self) -> None:
        if self._login_finished:
            raise McpOperationError("stale")
        if self._authority is not None:
            try:
                self._authority()
            except Exception:
                self.context.clear_tokens()
                self._login_finished = True
                raise McpOperationError("stale") from None
        if self.pending_login is not None:
            self.pending_login.check()
        self._require_record()

    def authorizes(self, request: httpx2.Request) -> bool:
        """A configured header or cached session is not evidence of this OAuth exchange."""
        self.check_credentials()
        tokens = self.context.current_tokens
        verified = (
            tokens is not None
            and self.context.is_token_valid()
            and request.headers.get_list("authorization") == [f"Bearer {tokens.access_token}"]
        )
        if self.pending_login is not None:
            self.pending_login.verified = verified
        return verified

    def _add_auth_header(self, request: httpx2.Request) -> None:
        self.check_credentials()
        super()._add_auth_header(request)

    async def _refresh_token(self) -> httpx2.Request:
        self.check_credentials()
        return await super()._refresh_token()

    def _restore(self, storage: FileTokenStorage) -> None:
        kept = storage.discovery()
        ctx = self.context
        tokens, client = ctx.current_tokens, ctx.client_info
        if kept is None or tokens is None or client is None:
            ctx.clear_tokens()
            return
        ctx.auth_server_url, ctx.oauth_metadata, ctx.protected_resource_metadata = kept
        granted = frozenset((tokens.scope or "").split())
        requested = storage.requested_scope()
        if (
            not client.client_id
            or requested is None
            or not granted.issubset(requested.split())
            or (self._requested and not set(requested.split()).issubset(self._requested))
            or tokens.bound_client_id != client.client_id
            or not tokens.bound_issuer
            or not issuers_match(tokens.bound_issuer, self._token_issuer())
            or (
                self._issuer is not None
                and (
                    ctx.oauth_metadata is None
                    or not issuers_match(str(ctx.oauth_metadata.issuer), self._issuer)
                )
            )
            or not storage.matches_grant(self._binding(tokens, requested=requested), tokens)
        ):
            ctx.clear_tokens()
            ctx.auth_server_url = ctx.oauth_metadata = ctx.protected_resource_metadata = None
            return
        _scope_limits(requested.split())
        self._granted = granted
        # Only a separately reviewed step-up may reuse previously requested scopes.
        # Refresh and bearer use remain limited to the actually granted set.
        ctx.client_metadata.scope = requested or None

    async def _handle_token_response(self, response: httpx2.Response) -> None:
        if response.status_code not in (200, 201):
            raise OAuthFlowError(f"Token exchange failed (HTTP {response.status_code})")
        try:
            await super()._handle_token_response(response)
        except ValueError:
            raise OAuthFlowError("invalid token response") from None

    async def _store_tokens(self, tokens: OAuthToken) -> None:
        _scope_limits((tokens.scope or "").split())
        self._require_record()
        _require_pinned(self.context, self._issuer)
        challenge = _challenge.get()
        ceiling = self._granted
        if challenge is not None:
            challenge.verify()
            approved = challenge.approved
            if (
                challenge.storage is not self.context.storage
                or approved is None
                or approved.issuer != self._token_issuer()
            ):
                raise McpOperationError("disabled")
            ceiling = frozenset(approved.scopes)
        granted = frozenset((tokens.scope or "").split())
        if (
            not granted.issubset((self.context.client_metadata.scope or "").split())
            or (self._requested and not granted.issubset(self._requested))
            or (ceiling is not None and not granted.issubset(ceiling))
            or (challenge and ceiling and not (ceiling - {"offline_access"}).issubset(granted))
        ):
            if challenge is not None:
                raise McpOperationError("disabled")
            raise OAuthFlowError("OAuth scope requires separate authorization")
        self.check_credentials()
        commit = _storing.set(self)
        try:
            await super()._store_tokens(tokens)
        except BaseException:
            self.context.clear_tokens()
            raise
        finally:
            _storing.reset(commit)
        self._granted = granted
        storage = self.context.storage
        if self.pending_login is not None:
            self.pending_login.check()
        elif isinstance(storage, FileTokenStorage):
            self._record = storage.revision()
            if self._record is None or not storage.matches_grant(self._binding(tokens), tokens):
                self.context.clear_tokens()
                raise McpOperationError("stale")
        if challenge is not None:
            challenge.issued = True


class _Provider(_Durable):
    """The provider of a sign-in a person does, with a flag the hub reads (the sign-in it needed has
    not happened) and, when the configuration names an issuer, the pin that keeps the client's secret
    away from any other server.

    一个由人来做的登录的提供者，带一个中枢会读的标志（它需要的登录还没有做）；配置里写明了签发者的
    话，还带一个把客户端密钥挡在任何别的服务器之外的固定。
    """

    login_needed: bool = False
    interactive: Interactive | None = None
    server: str = ""

    async def _auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        """Keep SDK discovery and PKCE. A new grant alone never permits a second POST."""
        flow = super()._auth_flow(request)
        challenge: _Challenge | None = None
        initial: SentPost | None = None
        try:
            outgoing = await anext(flow)
            while True:
                self.check_credentials()
                if challenge is not None:
                    challenge.verify()
                    if outgoing is request:
                        if not challenge.issued:
                            raise McpOperationError("unavailable")
                        self._require_record()
                        challenge.post.resume = challenge.verify
                elif initial is not None and outgoing is request:
                    # Explicit login already approves the first, anonymous handshake.
                    # An existing grant, a scope challenge or a tool always needs review.
                    if not self.context.is_token_valid():
                        raise McpOperationError("unavailable")
                    self._require_record()
                    initial.resume = self._check_initiator
                response = yield outgoing
                self.check_credentials()
                if outgoing is request:
                    post = sent_post(request)
                    if response.status_code in (401, 403):
                        if self.interactive is None:
                            self.login_needed = True
                            raise NeedsLogin("MCP sign-in required")
                        if post is None and not (
                            first_sse_open(request)
                            and response.status_code == 401
                            and self._granted is None
                            and "authorization" not in request.headers
                        ):
                            # Reconnects, session teardown, background requests and
                            # notifications cannot borrow the owner's sign-in consent.
                            raise McpOperationError("disabled")
                    if post and self.interactive:
                        if post.used:
                            post.dispatch.verify()
                            self._check_initiator()
                            self._require_record()
                            if response.status_code in (401, 403):
                                raise McpOperationError("unavailable")
                        elif response.status_code in (401, 403):
                            if (
                                post.method in HANDSHAKE
                                and response.status_code == 401
                                and self._granted is None
                                and "authorization" not in request.headers
                            ):
                                self._check_initiator()
                                initial = post
                            else:
                                challenge = await self._reviewable(post, response)
                token = _challenge.set(challenge)
                login = _signing.set(self if self.interactive is not None else None)
                try:
                    outgoing = await flow.asend(response)
                finally:
                    _signing.reset(login)
                    _challenge.reset(token)
        except StopAsyncIteration:
            return
        finally:
            await flow.aclose()

    def _check_initiator(self) -> None:
        if self.interactive and self.interactive.require_current:
            try:
                self.interactive.require_current()
            except Exception:
                raise McpOperationError("stale") from None

    def check_credentials(self) -> None:
        super().check_credentials()
        self._check_initiator()

    async def _reviewable(self, post: SentPost, response: httpx2.Response) -> _Challenge:
        user = self.interactive
        storage = self.context.storage
        if (
            user is None
            or user.review is None
            or user.require_current is None
            or not isinstance(storage, FileTokenStorage)
            or not await _explicit_refusal(response, post)
        ):
            raise McpOperationError("unavailable")
        prior = self.context.current_tokens
        challenge = _Challenge(
            post,
            storage,
            user.require_current,
            user.review,
            prior.bound_issuer if prior else None,
            prior.bound_client_id if prior else None,
            response.status_code == 403,
        )
        challenge.verify()
        return challenge

    def _may_refresh(self) -> bool:
        # A rejected operation must reach review before a second request can be considered.
        return _challenge.get() is None and super()._may_refresh()

    async def _select_scopes(self, offered: list[str]) -> list[str]:
        challenge = _challenge.get()
        if challenge is None:
            return await super()._select_scopes(offered)
        self._require_record()
        challenge.verify()
        if (
            challenge.storage is not self.context.storage
            or challenge.approved
            or self.context.oauth_metadata is None
        ):
            raise McpOperationError("disabled")
        issuer = self._token_issuer()
        old = challenge.previous_issuer
        changed = old is not None and not issuers_match(old, issuer)
        _scope_limits(offered)
        scopes = tuple(dict.fromkeys(offered))
        previous = tuple(sorted(self._granted or ()))
        if (
            (self._requested and not set(scopes).issubset(self._requested))
            or (challenge.step_up and (changed or not set(previous) < set(scopes)))
            or (changed and (self._issuer or challenge.storage._client_id))
        ):
            raise McpOperationError("disabled")
        # For a 403, the SDK offers the union of prior and newly challenged scopes.
        review = AuthReview(
            self.server,
            challenge.post.method,
            challenge.post.tool,
            "issuer" if changed else "scope" if challenge.step_up else "login",
            old,
            issuer,
            previous,
            scopes,
        )
        try:
            consent = await challenge.review(review)
        except Exception:
            raise McpOperationError("disabled") from None
        challenge.verify()
        self._require_record()
        if consent is not True:
            raise McpOperationError("disabled")
        if changed:
            self.context.clear_tokens()
            self.context.client_info = None
        challenge.approved = review
        return list(scopes)

    async def _perform_authorization(self) -> httpx2.Request:
        _require_pinned(self.context, self._issuer)
        self._require_record()
        self._check_initiator()
        if challenge := _challenge.get():
            challenge.verify()
            client = self.context.client_info
            if (
                challenge.storage is not self.context.storage
                or not challenge.approved
                or (
                    challenge.approved.reason == "issuer"
                    and (
                        not client
                        or not client.issuer
                        or not issuers_match(client.issuer, challenge.approved.issuer)
                        or client.client_id == challenge.previous_client
                    )
                )
            ):
                raise McpOperationError("disabled")
        return await super()._perform_authorization()

    async def _perform_authorization_code_grant(self) -> tuple[str, str]:
        try:
            result = await super()._perform_authorization_code_grant()
            self.check_credentials()
            return result
        except OAuthFlowError as exc:
            # The SDK validated state and RFC 9207 iss. It includes both values in its error.
            if str(exc).startswith("State parameter mismatch"):
                raise OAuthFlowError("State parameter mismatch") from None
            if str(exc).startswith("Authorization response "):
                raise OAuthFlowError("authorization response issuer mismatch") from None
            raise


class _WithSecret(_Durable, ClientCredentialsOAuthProvider):
    """An agent that signs in as itself with a client secret (`client_credentials`).

    一个以自己的身份、用客户端密钥登录的 agent（`client_credentials`）。
    """


class _WithKey(_Durable, PrivateKeyJWTOAuthProvider):
    """An agent that signs in as itself with a signed assertion (`client_credentials`, `private_key_jwt`).

    一个以自己的身份、用签名断言登录的 agent（`client_credentials`，`private_key_jwt`）。
    """


def build_provider(
    cfg: McpServerConfig,
    *,
    url: str,
    storage: FileTokenStorage,
    port: int,
    interactive: Interactive | None = None,
    client_metadata_url: str | None = None,
) -> _Provider:
    """The `httpx2.Auth` that signs a server's requests for a person who signs in (`auth = "oauth"`).
    Without `interactive` it only ever uses and refreshes what is stored; needing more than that
    raises `NeedsLogin`.

    为一个自己登录的人，给一个服务器的请求签名的 `httpx2.Auth`（`auth = "oauth"`）。没有 `interactive`
    的话，它只会使用和刷新已存的东西；需要更多就抛出 `NeedsLogin`。
    """
    metadata = OAuthClientMetadata(
        client_name=CLIENT_NAME,
        redirect_uris=[AnyUrl(redirect_uri(port))],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",  # noqa: S106 - the method is called "none"
        scope=" ".join(cfg.oauth_scopes) or None,
    )

    if interactive is None:

        async def refuse(_address: str) -> None:
            provider.login_needed = True
            raise NeedsLogin(f"it needs you to sign in: run `pa mcp login {cfg.name}`")

        async def unreachable() -> AuthorizationCodeResult:
            provider.login_needed = True
            raise NeedsLogin(f"it needs you to sign in: run `pa mcp login {cfg.name}`")

        provider = _Provider(
            url,
            metadata,
            storage,
            redirect_handler=refuse,
            callback_handler=unreachable,
            client_metadata_url=client_metadata_url,
        )
        provider._issuer = cfg.oauth_issuer
        provider.configure_scopes(cfg.oauth_scopes)
        return provider

    async def show(address: str) -> None:
        provider.check_credentials()
        if len(address.encode()) > MAX_REQUEST_BYTES:
            raise McpOperationError("too_large")
        interactive.show(address)
        provider.check_credentials()
        if interactive.open_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(address)

    provider = _Provider(
        url,
        metadata,
        storage,
        redirect_handler=show,
        callback_handler=interactive.callback.wait,
        client_metadata_url=client_metadata_url,
    )
    provider._issuer = cfg.oauth_issuer
    provider.interactive = interactive
    provider.server = cfg.name
    provider.configure_scopes(cfg.oauth_scopes)
    return provider


def pem_text(value: str) -> str:
    """A private key as it is kept in `.env`, which cannot hold a line break: `\\n` stands for one.

    放在 `.env` 里的私钥：`.env` 放不下换行，所以用 `\\n` 代表一个换行。
    """
    return value.replace("\\n", "\n").strip()


def signing_algorithm(pem: str) -> str:
    """The JWS algorithm a private key signs with (RFC 7518): RS256 for an RSA key, ES256/384/512 for
    a P-256/384/521 key. The message never contains the key.

    一把私钥所用的 JWS 算法（RFC 7518）：RSA 密钥用 RS256，P-256/384/521 密钥用 ES256/384/512。消息里
    绝不会出现密钥。
    """
    try:
        key = load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise McpStartError(
            "the private key is not a PEM private key without a passphrase"
        ) from None
    if isinstance(key, rsa.RSAPrivateKey):
        return "RS256"
    if isinstance(key, ec.EllipticCurvePrivateKey):
        named = {"secp256r1": "ES256", "secp384r1": "ES384", "secp521r1": "ES512"}.get(
            key.curve.name
        )
        if named:
            return named
    raise McpStartError("only an RSA key or an EC key on P-256, P-384 or P-521 can sign")


def build_machine_provider(
    cfg: McpServerConfig,
    *,
    url: str,
    storage: FileTokenStorage,
    secret: str | None = None,
    key: str | None = None,
) -> OAuthClientProvider:
    """The `httpx2.Auth` for an agent that signs in as itself (`auth = "client_credentials"`): no
    person, no browser. `secret` is the client secret, or `key` the PEM private key whose signed
    assertion proves who it is; the hub read them from the environment.

    给一个以自己的身份登录的 agent 用的 `httpx2.Auth`（`auth = "client_credentials"`）：没有人，没有
    浏览器。`secret` 是客户端密钥，`key` 是 PEM 私钥，用它签出的断言来证明身份；都是中枢从环境变量里读
    来的。
    """
    client_id = cfg.oauth_client_id
    issuer = cfg.oauth_issuer
    scope = " ".join(cfg.oauth_scopes) or None
    if client_id is None or issuer is None:  # config validation makes this unreachable
        raise McpStartError(
            "a client_credentials server needs `oauth_client_id` and `oauth_issuer`"
        )
    provider: _WithSecret | _WithKey
    if key is not None:
        pem = pem_text(key)
        assertions = SignedJWTParameters(
            issuer=client_id,
            subject=client_id,
            signing_key=pem,
            signing_algorithm=signing_algorithm(pem),
        ).create_assertion_provider()
        provider = _WithKey(
            url,
            storage,
            client_id=client_id,
            assertion_provider=assertions,
            scope=scope,
            issuer=issuer,
        )
    else:
        if not secret:
            raise McpStartError("the client secret is empty")
        method = cfg.oauth_auth_method or "client_secret_basic"
        provider = _WithSecret(
            url,
            storage,
            client_id=client_id,
            client_secret=secret,
            token_endpoint_auth_method=method,
            scope=scope,
            issuer=issuer,
        )
    provider.configure_scopes(cfg.oauth_scopes)
    return provider
