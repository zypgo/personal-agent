"""Signing in to an MCP server that asks for OAuth (`auth = "oauth"`).

Remote MCP servers that act for a person (a tracker, a mailbox, a calendar) no longer hand out a key
to paste into a header: the person signs in, once, in a browser, and the client holds a token that
it refreshes by itself. The MCP specification builds this on the standard OAuth 2.1 pieces
(protected-resource metadata, authorization-server metadata, PKCE, a client that registers itself or
is pre-registered); the SDK carries them out. This module is what the SDK leaves to the application:

* **Where the tokens live.** One private file per server (`mcp-auth/NAME.json`, mode 0600), outside
  the database, so a backup of the database never carries a sign-in and `pa mcp logout` is a delete.
* **Never asking by surprise.** A connection made while the agent runs is not allowed to open a
  browser or wait for anyone: with no usable token it stops and says `pa mcp login NAME`. Only that
  command signs in.
* **The browser round trip.** `pa mcp login` prints the address (and opens it, when it can), then
  waits on a loopback port for the browser to be sent back with the code.

The client is public (no secret): the token is protected by PKCE and by who holds the file. A server
whose provider needs a pre-registered client names it in `oauth_client_id`, and the redirect address
`http://127.0.0.1:PORT/callback` has to be registered with the provider.

登录一个要求 OAuth 的 MCP 服务器（`auth = "oauth"`）。

替人办事的远程 MCP 服务器（工单系统、邮箱、日历）不再发一个密钥让人贴进请求头：人在浏览器里登录一次，
客户端拿着一个令牌，并自己刷新它。MCP 规范建立在标准的 OAuth 2.1 组件上（受保护资源元数据、授权服务器
元数据、PKCE，以及一个自己注册或预先注册的客户端）；SDK 负责执行它们。这个模块是 SDK 留给应用的部分：

* **令牌放在哪。** 每个服务器一个私有文件（`mcp-auth/NAME.json`，权限 0600），不在数据库里，所以备份数
  据库永远不会带上一份登录，而 `pa mcp logout` 就是删文件。
* **绝不意外地询问。** agent 运行期间建立的连接，不允许打开浏览器，也不允许等任何人：没有可用的令牌，
  它就停下来，说 `pa mcp login NAME`。只有那条命令才会登录。
* **浏览器的往返。** `pa mcp login` 打印地址（能的话还会打开它），然后在一个本机回环端口上，等浏览器带着
  授权码被送回来。

客户端是公开的（没有密钥）：令牌靠 PKCE 和谁持有这个文件来保护。如果某个服务器的提供方需要预先注册的客
户端，就写在 `oauth_client_id` 里，并且重定向地址 `http://127.0.0.1:PORT/callback` 必须在提供方那里注册过。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from mcp.client.auth import OAuthClientProvider, OAuthFlowError
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)
from pydantic import AnyUrl

from personal_agent.config import McpServerConfig
from personal_agent.plugins.mcp_conn import NeedsLogin, unwrap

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
        return not isinstance(unwrap(exc), NeedsLogin)


logging.getLogger("mcp.client.auth.oauth2").addFilter(_SignInIsNotAnError())

LOGIN_WAIT_S = 300.0
EXPIRY_MARGIN_S = 60.0
"""An access token is treated as run out this long before it does, so it is refreshed in good time
rather than turned down halfway through a request."""
CALLBACK_PATH = "/callback"
MAX_REQUEST_BYTES = 16_384
CLIENT_NAME = "Qixu 栖序 (personal-agent)"
_NAME_SAFE = re.compile(r"[^A-Za-z0-9._-]")

_PAGE = (
    "<!doctype html><meta charset=utf-8><title>Qixu</title>"
    "<body style='font:16px system-ui;margin:3em auto;max-width:28em'>"
    "<h3>{title}</h3><p>{body}</p>"
)


def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{port}{CALLBACK_PATH}"


def token_file(directory: Path, server: str) -> Path:
    """Where one server's sign-in is kept. The name is the server's configured name, made safe.

    一个服务器的登录放在哪。名字是服务器配置的名字，处理成了安全的形式。
    """
    return directory / f"{_NAME_SAFE.sub('_', server)}.json"


# ---- where the tokens live -----------------------------------------------------------------------
# ---- 令牌放在哪 ----
class FileTokenStorage:
    """The SDK's token storage, in one private file.

    SDK 的令牌存储，放在一个私有文件里。
    """

    def __init__(self, path: Path, *, client_id: str | None = None, port: int = 33418) -> None:
        self.path = path
        self._client_id = client_id
        self._port = port

    # ---- the file ---------------------------------------------------------------------------
    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor, temp = tempfile.mkstemp(dir=self.path.parent, prefix=".auth-", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            os.chmod(temp, 0o600)
            os.replace(temp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp)
            raise

    def signed_in(self) -> bool:
        tokens = self._read().get("tokens")
        return isinstance(tokens, dict) and bool(tokens.get("access_token"))

    def clear(self) -> bool:
        """Forget the sign-in. True if there was one.

        忘掉这次登录。原来有登录就返回 True。
        """
        existed = self.path.exists()
        with contextlib.suppress(OSError):
            self.path.unlink()
        return existed

    # ---- what the SDK asks for ----------------------------------------------------------------
    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        try:
            return OAuthToken.model_validate(raw) if raw else None
        except ValueError:
            return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        data = self._read()
        data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        # The SDK keeps "when does it run out" only in memory; the file keeps it, so that a token
        # read back after a restart is known to be stale and gets refreshed, not sent and turned down.
        # SDK 只在内存里记着“什么时候到期”；文件里也记一份，这样重启之后读回来的令牌，会被当作已过期而去
        # 刷新，而不是被发出去再被拒绝。
        if tokens.expires_in is not None:
            data["expires_at"] = time.time() + tokens.expires_in
        else:
            data.pop("expires_at", None)
        self._write(data)

    def expires_at(self) -> float | None:
        """When the stored access token runs out (seconds since the epoch), if the provider said.

        已存的访问令牌什么时候到期（自纪元起的秒数），提供方说过的话。
        """
        value = self._read().get("expires_at")
        return (
            float(value)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else None
        )

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read().get("client")
        if raw:
            try:
                return OAuthClientInformationFull.model_validate(raw)
            except ValueError:
                pass
        if self._client_id:
            # Pre-registered with the provider: no registration to make.
            # 已经在提供方那里预先注册过：没有要做的注册。
            return OAuthClientInformationFull(
                client_id=self._client_id,
                redirect_uris=[AnyUrl(redirect_uri(self._port))],
                token_endpoint_auth_method="none",  # noqa: S106 - the method is called "none"
                grant_types=["authorization_code", "refresh_token"],
                response_types=["code"],
            )
        return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        data = self._read()
        data["client"] = client_info.model_dump(mode="json", exclude_none=True)
        self._write(data)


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
            self._server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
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
        line = head[:MAX_REQUEST_BYTES].split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        parts = line.split(" ")
        target = urlsplit(parts[1]) if len(parts) >= 2 and parts[0] == "GET" else None
        if target is None or target.path != CALLBACK_PATH:
            await self._reply(writer, 404, "Not found", "This address is only for signing in.")
            return
        query = {k: v[0] for k, v in parse_qs(target.query).items()}
        assert self._result is not None
        if "error" in query:
            reason = query.get("error_description") or query["error"]
            if not self._result.done():
                self._result.set_exception(OAuthFlowError(f"the provider refused: {reason[:200]}"))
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
            writer, 200, "Signed in", "You can close this tab and go back to the terminal."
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


# ---- the provider ----------------------------------------------------------------------------------
# ---- 提供者 ----
@dataclass
class Interactive:
    """What an interactive sign-in does with the authorization address and the answer.

    一次交互式登录，拿授权地址和回答做什么。
    """

    show: Callable[[str], None]
    callback: LoopbackCallback
    open_browser: bool = True


class _Provider(OAuthClientProvider):
    """The SDK's provider, with a flag the hub reads (the sign-in it needed has not happened), and
    with the expiry of a stored token known again after a restart. The SDK tracks the expiry only
    in memory: without this, a token loaded from the file is sent until the server turns it down,
    and a rejected token starts a whole new sign-in instead of a refresh.

    SDK 的提供者，加了一个中枢会读的标志（它需要的登录还没有做），并且让已存令牌的到期时间在重启之后
    重新为人所知。SDK 只在内存里跟踪到期时间：没有这一步，从文件读来的令牌会一直被发送到服务器拒绝为
    止，而被拒绝的令牌会引发一整次新登录，而不是一次刷新。
    """

    login_needed: bool = False

    async def _initialize(self) -> None:
        await super()._initialize()
        storage = self.context.storage
        if self.context.current_tokens is not None and isinstance(storage, FileTokenStorage):
            expires_at = storage.expires_at()
            if expires_at is not None:
                self.context.token_expiry_time = expires_at - EXPIRY_MARGIN_S


def build_provider(
    cfg: McpServerConfig,
    *,
    url: str,
    storage: FileTokenStorage,
    port: int,
    interactive: Interactive | None = None,
) -> _Provider:
    """The `httpx2.Auth` that signs a server's requests. Without `interactive` it only ever uses and
    refreshes what is stored; needing more than that raises `NeedsLogin`.

    给一个服务器的请求签名的 `httpx2.Auth`。没有 `interactive` 的话，它只会使用和刷新已存的东西；需要
    更多就抛出 `NeedsLogin`。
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
            url, metadata, storage, redirect_handler=refuse, callback_handler=unreachable
        )
        return provider

    async def show(address: str) -> None:
        interactive.show(address)
        if interactive.open_browser:
            with contextlib.suppress(Exception):
                webbrowser.open(address)

    return _Provider(
        url, metadata, storage, redirect_handler=show, callback_handler=interactive.callback.wait
    )
