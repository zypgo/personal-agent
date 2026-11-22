"""Outbound HTTP that cannot be pointed at your own computer or network.

An agent that fetches addresses it was handed (by you, by a web page, by a prompt injection) can
be made to knock on doors it should never reach: `http://localhost:11434`, your router, a cloud
metadata service that hands out credentials. Checking the URL text is not enough, because a
harmless-looking name can resolve to a private address, and can resolve to a different one a
moment after it was checked (DNS rebinding). So the check happens where it cannot be bypassed:

- a network backend underneath httpx resolves the name itself, judges *every* address it got, and
  connects to one of the vetted addresses (the original name is still used for TLS and `Host`);
- every redirect is a fresh request that goes through the same gate;
- anything wrapped around an IPv4 address (`::ffff:127.0.0.1`, NAT64, 6to4) is judged as that
  IPv4 address;
- link-local and cloud-metadata addresses are refused even if you allow your private network.

Designs borrowed from hermes-agent's `url_safety.py` (connect-time validation and pinning, in the
`references/` clone); written from scratch against httpcore's public backend interface.

不能被指向你自己的电脑或网络的出站 HTTP。

一个会去访问别人交给它的地址（你、网页、提示词注入给的）的 agent，可能被弄去敲它永远不该碰的门：
`http://localhost:11434`、你的路由器、会发放凭据的云元数据服务。只检查 URL 文本是不够的，因为一个看
起来无害的名字，可以解析到私有地址，而且在检查之后的一瞬间，可能解析到另一个地址（DNS 重绑定）。所以
检查发生在绕不过去的地方：

- httpx 下面的一个网络后端自己解析名字，判断拿到的*每一个*地址，并连接到其中一个通过审查的地址（TLS
  和 `Host` 仍然用原来的名字）；
- 每次重定向都是一个新的请求，要经过同一道关；
- 包在 IPv4 地址外面的任何形式（`::ffff:127.0.0.1`、NAT64、6to4），都按那个 IPv4 地址来判断；
- 链路本地地址和云元数据地址会被拒绝，即使你允许了你的私有网络。

设计借鉴自 hermes-agent 的 `url_safety.py`（连接时校验和固定地址，在 `references/` 的克隆里）；针对
httpcore 公开的后端接口从头写成。
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import socket
import ssl
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import httpcore
import httpx

from personal_agent.config import NetConfig

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network

MAX_ADDRESSES = 4
"""Addresses tried per name; every answer is still judged."""
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
KEPT_ACROSS_SITES = frozenset(
    {"accept", "accept-language", "accept-charset", "cache-control", "pragma"}
)
"""The only headers a request keeps when a redirect leads to another site. What is listed is what
is known to be harmless, not what is known to be secret: `private-token` and `x-auth-token` are
credentials too, and so is any name nobody has thought of yet."""


class Blocked(Exception):
    """The request was refused by network policy. The message says why, for the model.

    这个请求被网络策略拒绝了。消息里说明原因，是写给模型看的。
    """


# ---- what is never reachable ------------------------------------------------------------------------
# ---- 永远不可达的地址 ----
_NEVER_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",  # "this network", includes 0.0.0.0 / “这个网络”，包括 0.0.0.0
        "169.254.0.0/16",  # link-local: cloud metadata lives here / 链路本地：云元数据就在这里
        "224.0.0.0/4",  # multicast / 组播
        "240.0.0.0/4",  # reserved, includes the broadcast address / 保留地址，包括广播地址
        "::/128",
        "fe80::/10",  # IPv6 link-local / IPv6 链路本地
        "ff00::/8",  # IPv6 multicast / IPv6 组播
        "fd00:ec2::/32",  # AWS metadata over IPv6 / IPv6 上的 AWS 元数据
    )
)
FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
"""The benchmarking range. VPN and proxy tools (Clash, Surge, Shadowrocket, ...) answer DNS queries
with addresses from here in "fake-IP" mode and sort out the real destination themselves."""
_METADATA_HOSTS = frozenset({"metadata.google.internal", "metadata.goog", "metadata"})
_WRAPPERS = (
    # IPv4 映射（::ffff:a.b.c.d）
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped (::ffff:a.b.c.d)
    # IPv4 转换（::ffff:0:a.b.c.d）
    ipaddress.ip_network("::ffff:0:0:0/96"),  # IPv4-translated (::ffff:0:a.b.c.d)
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64
)


def _embedded_v4(ip: IPAddress) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 address stands for, if it is one of the wrapper forms.

    一个 IPv6 地址所代表的 IPv4 地址，如果它是那几种包装形式之一。
    """
    if not isinstance(ip, ipaddress.IPv6Address):
        return None
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if any(ip in net for net in _WRAPPERS):
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    # 6to4：IPv4 地址是第 16 到 47 位
    if ip in ipaddress.ip_network("2002::/16"):  # 6to4: the IPv4 address is bits 16-47
        return ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return None


def _views(ip: IPAddress) -> list[IPAddress]:
    inner = _embedded_v4(ip)
    return [ip, inner] if inner is not None else [ip]


def _never(ip: IPAddress) -> bool:
    return any(ip in net for net in _NEVER_NETWORKS)


def _parse_ip(text: str) -> IPAddress | None:
    try:
        # 去掉 IPv6 的作用域 id（fe80::1%en0）
        return ipaddress.ip_address(text.split("%", 1)[0])  # drop an IPv6 scope id (fe80::1%en0)
    except ValueError:
        return None


@dataclass(frozen=True)
class NetPolicy:
    """Which private addresses the owner has allowed (everything else private is refused).

    主人允许了哪些私有地址（其余的私有地址一律拒绝）。
    """

    allow_hosts: frozenset[str] = frozenset()
    allow_nets: tuple[Network, ...] = ()

    @classmethod
    def from_config(cls, cfg: NetConfig) -> NetPolicy:
        hosts: set[str] = set()
        nets: list[Network] = []
        for entry in cfg.allow_private:
            text = entry.strip().lower().rstrip(".")
            if "/" in text:
                nets.append(ipaddress.ip_network(text, strict=False))
            elif (ip := _parse_ip(text)) is not None:
                nets.append(ipaddress.ip_network(ip))
            else:
                hosts.add(text)
        return cls(frozenset(hosts), tuple(nets))

    def is_listed(self, host: str) -> bool:
        """Is this host (a name or an IP literal) one the owner put under allow_private?

        这个主机（一个名字或 IP 字面量）是不是主人放进 allow_private 的？
        """
        name = host.lower().rstrip(".").strip("[]")
        if name in self.allow_hosts:
            return True
        ip = _parse_ip(name)
        return ip is not None and any(ip in net for net in self.allow_nets)

    def _allowed(self, host: str, ip: IPAddress) -> bool:
        return host in self.allow_hosts or any(ip in net for net in self.allow_nets)

    def check(self, host: str, ip: IPAddress) -> str | None:
        """Why this address may not be connected to for `host`, or None.

        为什么不能连接到 `host` 的这个地址；可以连就返回 None。
        """
        for view in _views(ip):
            if _never(view):
                return (
                    f"{host} resolves to {ip}, a link-local, cloud-metadata or otherwise "
                    "unreachable address"
                )
            if not view.is_global and not self._allowed(host, view):
                if view in FAKE_IP_NETWORK:
                    return (
                        f"{host} resolves to {ip}, an address VPN and proxy tools (Clash, Surge, "
                        "Shadowrocket...) hand out in their fake-IP mode. If you use one, list "
                        f"{FAKE_IP_NETWORK} under [net] allow_private: the proxy then decides where "
                        "connections really go, and this agent can no longer check the destination "
                        "itself"
                    )
                return (
                    f"{host} resolves to {ip}, an address on this computer or your own network. "
                    "If you want the agent to reach it, list it under [net] allow_private"
                )
        return None


def resolve_checked(host: str, port: int, policy: NetPolicy) -> list[str]:
    """Resolve `host` and return the addresses it may be reached at; Blocked if any answer is not
    allowed (a name that points partly at a private address is not trusted at all).

    解析 `host`，返回可以连接的地址；只要有一个答案不被允许，就抛出 Blocked（一个部分指向私有地址的
    名字，完全不可信）。
    """
    name = host.lower().rstrip(".")
    if not name:
        raise Blocked("the URL has no host")
    if name in _METADATA_HOSTS:
        raise Blocked(f"{host} is a cloud metadata service")
    try:
        answers = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise Blocked(f"cannot resolve {host}: {exc.strerror or exc}") from exc
    safe: list[str] = []
    for *_, sockaddr in answers:
        raw = str(sockaddr[0])
        ip = _parse_ip(raw)
        if ip is None:
            raise Blocked(f"{host} resolved to something that is not an IP address ({raw!r})")
        if reason := policy.check(name, ip):
            raise Blocked(reason)
        if raw not in safe:
            safe.append(raw)
    if not safe:
        raise Blocked(f"{host} did not resolve to any address")
    # IPv4 first: a broken IPv6 route makes a connection attempt hang for the whole timeout, while
    # an IPv4-only failure is fast. IPv6-only hosts are still reached (they are tried last).
    # IPv4 优先：一条坏掉的 IPv6 路由，会让一次连接尝试一直挂到超时，而仅 IPv4 的失败很快。只有 IPv6
    # 的主机仍然能连上（它们最后才试）。
    safe.sort(key=lambda address: ":" in address)
    return safe[:MAX_ADDRESSES]


# ---- the gate: a network backend that only dials vetted addresses -------------------------------------
# ---- 关卡：一个只拨打经过审查的地址的网络后端 ----
class GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, policy: NetPolicy) -> None:
        self._policy = policy
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 (the signature is httpcore's)
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = await asyncio.to_thread(resolve_checked, host, port, self._policy)
        failure: Exception | None = None
        for address in addresses:
            try:
                return await self._inner.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                failure = exc
        raise failure or httpcore.ConnectError(f"could not connect to {host}")

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,  # noqa: ASYNC109 (the signature is httpcore's)
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise Blocked("unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


@functools.cache
def _ssl_context() -> ssl.SSLContext:
    return httpx.create_ssl_context(verify=True, trust_env=False)


class GuardedTransport(httpx.AsyncHTTPTransport):
    """httpx's transport with its connection pool rebuilt on the guarded backend.

    httpx 的传输层，连接池重建在带防护的后端上。
    """

    def __init__(self, policy: NetPolicy) -> None:
        super().__init__(verify=_ssl_context(), trust_env=False, http2=False)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=_ssl_context(),
            max_connections=10,
            max_keepalive_connections=5,
            keepalive_expiry=15.0,
            http1=True,
            http2=False,
            network_backend=GuardedBackend(policy),
        )


# ---- URLs ---------------------------------------------------------------------------------------------------
# ---- URL 的处理 ----
def check_url(raw: str) -> httpx.URL:
    """A normalized http(s) URL, or Blocked. Refuses forms that different parsers read differently
    (backslashes, userinfo, percent-encoded or control characters in the authority).

    一个规范化的 http(s) URL，或者 Blocked。拒绝不同解析器会读出不同含义的形式（反斜杠、用户信息、
    authority 里的百分号编码或控制字符）。
    """
    text = (raw or "").strip()
    if not text:
        raise Blocked("the URL is empty")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in text):
        raise Blocked("the URL contains control characters")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise Blocked(f"the URL is not valid: {exc}") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise Blocked("only http:// and https:// URLs can be fetched")
    if not parts.netloc or not parts.hostname:
        raise Blocked("the URL has no host (write it as https://host/path)")
    if "\\" in parts.netloc:
        raise Blocked("the URL contains a backslash in its address")
    if "@" in parts.netloc:
        raise Blocked("URLs with a user name or password are not allowed")
    if "%" in parts.hostname or any(c.isspace() for c in parts.hostname):
        raise Blocked("the URL's host is written in an ambiguous way")
    if port is not None and not 0 < port < 65536:
        raise Blocked("the URL's port is out of range")
    try:
        return httpx.URL(text)
    except httpx.InvalidURL as exc:
        raise Blocked(f"the URL is not valid: {exc}") from exc


def host_of(url: httpx.URL) -> str:
    return url.host.lower().rstrip(".")


def origin_of(url: httpx.URL) -> tuple[str, str, int]:
    port = url.port or (443 if url.scheme == "https" else 80)
    return (url.scheme, host_of(url), port)


# ---- fetching -----------------------------------------------------------------------------------------------
@dataclass
class Fetched:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes
    truncated: bool = False
    redirects: list[str] = field(default_factory=list)

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";", 1)[0].strip().lower()

    @property
    def charset(self) -> str | None:
        for part in self.headers.get("content-type", "").split(";")[1:]:
            key, _, value = part.strip().partition("=")
            if key.lower() == "charset" and value:
                return value.strip("\"' ").lower()
        return None


Hop = Callable[[httpx.URL, httpx.URL | None], None]
"""Called before every request of a fetch with (url, previous url). Raise Blocked to stop."""


async def fetch(
    cfg: NetConfig,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    max_bytes: int | None = None,
    on_hop: Hop | None = None,
    policy: NetPolicy | None = None,
) -> Fetched:
    """One request plus its redirects, all through the gate. Raises Blocked, or httpx errors for
    network failures. The body is read only up to `max_bytes`, and the whole thing must be over
    within `cfg.deadline_s`.

    一个请求加上它的各次重定向，全都经过这道关。抛出 Blocked，网络故障则抛出 httpx 的错误。请求体最
    多只读到 `max_bytes`，整个过程必须在 `cfg.deadline_s` 之内结束。
    """
    try:
        async with asyncio.timeout(cfg.deadline_s) as scope:
            return await _follow(
                cfg,
                method,
                url,
                headers,
                content,
                max_bytes,
                on_hop,
                policy or NetPolicy.from_config(cfg),
            )
    except TimeoutError as exc:
        if not scope.expired():
            raise
        raise httpx.ReadTimeout(
            f"the answer was not complete within {cfg.deadline_s:g} seconds"
        ) from exc


@dataclass(frozen=True)
class _Request:
    """One request of a fetch. A redirect replaces it with the one the redirect asks for.

    一次抓取里的一个请求。重定向会用重定向要求的那个请求来替换它。
    """

    url: httpx.URL
    verb: str
    content: bytes | None
    headers: dict[str, str]

    def after(self, status: int, location: str) -> _Request:
        """The request that follows a redirect, or Blocked when making it would send something
        where it was not meant to go.

        重定向之后的那个请求；如果发出它会把东西送到不该去的地方，则抛出 Blocked。
        """
        target = check_url(str(self.url.join(location)))
        verb, content, headers = self.verb, self.content, self.headers
        if origin_of(target) != origin_of(self.url):
            if content is not None and status in (307, 308):
                raise Blocked(
                    "the site redirected a request that carries data to another address, "
                    "which was not followed"
                )
            # What was written for one site is not for wherever it sends us: a header may be a
            # credential whatever it is called.
            # 为一个网站写的东西，不是给它把我们送去的任何地方的：一个头可能就是凭据，不管它叫什么名
            # 字。
            headers = {k: v for k, v in headers.items() if k.lower() in KEPT_ACROSS_SITES}
        if status in (301, 302, 303) and verb not in ("GET", "HEAD"):
            # 浏览器就是这么做的；请求体不会重发
            verb, content = "GET", None  # what browsers do; the body is not re-sent
            headers = {
                k: v
                for k, v in headers.items()
                if k.lower() not in ("content-type", "content-length")
            }
        return _Request(target, verb, content, headers)


def _headers_of(cfg: NetConfig, written: dict[str, str]) -> httpx.Headers:
    """The headers a request is sent with: what every request says about itself, each replaced by
    the one the caller wrote under the same name. Names are the same in any capitalization, and a
    server joins two lines of one header into one list: `Accept: application/json` after our own
    `accept: text/html,...` would ask for both.

    一个请求发出时带的头：每个请求关于它自己的说明，每一项都被调用方写下的同名的那一项所替换。名字在
    任何大小写下都一样，而服务器会把同一个头的两行合并成一个列表：我们自己的 `accept: text/html,...`
    后面再来一个 `Accept: application/json`，就会两个都要。
    """
    headers = httpx.Headers(
        {
            "user-agent": cfg.user_agent,
            "accept": "text/html,application/xhtml+xml,application/json;q=0.9,text/plain;q=0.8,*/*;q=0.5",
            # A compressed body is refused before reading it, even if the server ignores this.
            # 带压缩的响应体，在读取之前就被拒绝，即使服务器忽略了这一点。
            "accept-encoding": "identity",
        }
    )
    headers.update(written)
    return headers


async def _read_capped(response: httpx.Response, limit: int) -> tuple[bytes, bool]:
    """Read a bounded identity body without ever invoking an automatic decompressor.

    Checking the returned size after `aiter_bytes()` would be too late: one small gzip chunk can
    allocate an enormous decoded chunk. Servers which ignore our identity request are refused
    before consuming their stream. A future compressed-body implementation must bound decoding,
    not merely the bytes it keeps afterwards.

    读取一个有界的、未压缩的响应体，绝不调用任何自动解压器。

    在 `aiter_bytes()` 之后再检查返回的大小就太晚了：一个很小的 gzip 块，就能分配出一个巨大的解码块。
    忽略我们“不要压缩”请求的服务器，在消费它们的流之前就被拒绝。将来如果实现压缩响应体，必须限制解码，
    而不只是限制之后保留的字节数。
    """
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in ("", "identity"):
        raise Blocked(
            "the server returned a compressed response; only uncompressed responses are accepted"
        )
    body = bytearray()
    async for chunk in response.aiter_raw():
        room = limit - len(body)
        body += chunk[:room]
        if len(chunk) > room:
            return bytes(body), True
    return bytes(body), False


async def _follow(
    cfg: NetConfig,
    method: str,
    url: str,
    headers: dict[str, str] | None,
    content: bytes | None,
    max_bytes: int | None,
    on_hop: Hop | None,
    policy: NetPolicy,
) -> Fetched:
    limit = max_bytes or cfg.max_response_bytes
    request = _Request(check_url(url), method.upper(), content, dict(headers or {}))
    previous: httpx.URL | None = None
    visited: list[str] = []
    timeout = httpx.Timeout(cfg.timeout_s, connect=min(10.0, cfg.timeout_s))
    async with httpx.AsyncClient(
        transport=GuardedTransport(policy), timeout=timeout, follow_redirects=False, trust_env=False
    ) as client:
        for _ in range(cfg.max_redirects + 1):
            if on_hop is not None:
                on_hop(request.url, previous)
            async with client.stream(
                request.verb,
                request.url,
                headers=_headers_of(cfg, request.headers),
                content=request.content,
            ) as response:
                if response.status_code in REDIRECT_STATUSES and "location" in response.headers:
                    following = request.after(response.status_code, response.headers["location"])
                    visited.append(str(following.url))
                    previous, request = request.url, following
                    continue
                if request.verb == "HEAD" or response.status_code in (204, 304):
                    # These responses have no body; Content-Encoding describes a representation
                    # a later GET might return, and cannot allocate anything here.
                    # 这些响应没有响应体；Content-Encoding 描述的是以后某个 GET 可能返回的表示形式，
                    # 在这里分配不了任何东西。
                    body, truncated = b"", False
                else:
                    body, truncated = await _read_capped(response, limit)
                return Fetched(
                    url=str(request.url),
                    status=response.status_code,
                    headers={k.lower(): v for k, v in response.headers.items()},
                    body=body,
                    truncated=truncated,
                    redirects=visited,
                )
    raise Blocked(f"more than {cfg.max_redirects} redirects")
