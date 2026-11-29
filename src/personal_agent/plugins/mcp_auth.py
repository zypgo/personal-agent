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
import json
import logging
import os
import re
import select
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, TextIO
from urllib.parse import parse_qs, urlsplit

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
from mcp.client.auth.utils import issuers_match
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
CLIENT_METADATA_PATH = "/oauth/client-metadata.json"
"""Where the web channel serves the client ID metadata document (see `client_metadata_document`)."""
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
        self._client_id = client_id
        self._client_secret = client_secret
        self._auth_method = auth_method
        self._issuer = issuer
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
    ) -> None:
        """Remember where the authorization server is (what the sign-in just found out), so that a
        token can be refreshed at its token endpoint after a restart.

        记住授权服务器在哪（刚才这次登录查明的），这样重启之后，令牌才能在它的令牌端点上刷新。
        """
        data = self._read()
        data["discovery"] = {
            "auth_server_url": auth_server_url,
            "metadata": metadata.model_dump(mode="json", exclude_none=True) if metadata else None,
            "resource": resource.model_dump(mode="json", exclude_none=True) if resource else None,
        }
        self._write(data)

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


class CallbackSource(Protocol):
    """Where the answer of the browser comes from: a loopback port, or a person pasting it back."""

    async def wait(self) -> AuthorizationCodeResult: ...


def parse_callback_text(text: str) -> AuthorizationCodeResult:
    """The answer of a browser, as far as it was pasted: the whole address it ended on, or only the
    query part of it (`code=...&state=...`).

    浏览器的回答，按贴回来的那部分来读：它最后停在的整个地址，或者只是其中的查询部分
    （`code=...&state=...`）。
    """
    text = text.strip()
    if not text:
        raise OAuthFlowError("nothing was pasted")
    query = urlsplit(text).query if "://" in text or text.startswith("/") else text.lstrip("?")
    found = {k: v[0] for k, v in parse_qs(query).items()}
    if "error" in found:
        reason = found.get("error_description") or found["error"]
        raise OAuthFlowError(f"the provider refused: {reason[:200]}")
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
            return stream.readline() if not stop.is_set() else None
        if ready:
            return stream.readline()
    return None


# ---- the provider ----------------------------------------------------------------------------------
# ---- 提供者 ----
@dataclass
class Interactive:
    """What an interactive sign-in does with the authorization address and the answer.

    一次交互式登录，拿授权地址和回答做什么。
    """

    show: Callable[[str], None]
    callback: CallbackSource
    open_browser: bool = True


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
        raise OAuthFlowError(
            f"no authorization server metadata was found for {issuer}; nothing was sent"
        )
    raise OAuthFlowError(
        f"the authorization server says it is {found.issuer}, not {issuer}; nothing was sent"
    )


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

    async def _initialize(self) -> None:
        await super()._initialize()
        storage = self.context.storage
        if not isinstance(storage, FileTokenStorage):
            return
        if self.context.current_tokens is not None:
            expires_at = storage.expires_at()
            if expires_at is not None:
                self.context.token_expiry_time = expires_at - EXPIRY_MARGIN_S
            self._restore(storage)

    def _restore(self, storage: FileTokenStorage) -> None:
        kept = storage.discovery()
        metadata = kept[1] if kept else None
        if self._issuer is not None and (
            metadata is None or not issuers_match(str(metadata.issuer), self._issuer)
        ):
            # Tokens that no record says came from the pinned server are not refreshed against
            # whatever server is found: they are dropped, and the next sign-in starts from the pin.
            # 没有任何记录说明来自指定服务器的令牌，不会对着随便找到的服务器去刷新：丢掉它们，下一次登录
            # 从指定的服务器开始。
            self.context.clear_tokens()
            return
        if kept is not None:
            self.context.auth_server_url, self.context.oauth_metadata, resource = kept
            self.context.protected_resource_metadata = resource

    async def _handle_token_response(self, response: httpx2.Response) -> None:
        await super()._handle_token_response(response)
        storage = self.context.storage
        if isinstance(storage, FileTokenStorage):
            storage.set_discovery(
                self.context.auth_server_url,
                self.context.oauth_metadata,
                self.context.protected_resource_metadata,
            )


class _Provider(_Durable):
    """The provider of a sign-in a person does, with a flag the hub reads (the sign-in it needed has
    not happened) and, when the configuration names an issuer, the pin that keeps the client's secret
    away from any other server.

    一个由人来做的登录的提供者，带一个中枢会读的标志（它需要的登录还没有做）；配置里写明了签发者的
    话，还带一个把客户端密钥挡在任何别的服务器之外的固定。
    """

    login_needed: bool = False

    def _select_authorization_server(self, advertised: list[str]) -> str:
        if self._issuer is None:
            return super()._select_authorization_server(advertised)
        for server in advertised:
            if issuers_match(server, self._issuer):
                return server
        raise OAuthFlowError(
            f"the server does not list {self._issuer} as its authorization server "
            f"(it lists {', '.join(advertised)}); nothing was sent"
        )

    async def _perform_authorization(self) -> httpx2.Request:
        _require_pinned(self.context, self._issuer)
        return await super()._perform_authorization()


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
        return provider

    async def show(address: str) -> None:
        interactive.show(address)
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
    return provider
