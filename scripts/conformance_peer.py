"""Entry point for the one isolated Python child of an official conformance case."""

from __future__ import annotations

import asyncio
import errno
import hashlib
import importlib.metadata
import json
import logging
import os
import re
import socket
import stat
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if __name__ == "__main__":
    # -IBS: add only the reviewed fixture and environment, never a .pth file or user site.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from conformance_cases import (
    AUTH_COUNTERS,
    JWT_CASE,
    LEGACY,
    MODERN,
    NEGATIVE,
    SERVER_NAME,
    valid_case,
    valid_ports,
)


class BoundaryError(RuntimeError):
    pass


def require(value: object) -> None:
    if not value:
        raise BoundaryError


def check_context(name: str, raw: str | None, ports: list[int]) -> dict | None:
    required = {
        "auth/pre-registration": {"client_id", "client_secret", "issuer"},
        "auth/client-credentials-basic": {"client_id", "client_secret"},
        JWT_CASE: {"client_id", "private_key_pem", "signing_algorithm"},
        "http-custom-headers": {"toolCalls"},
    }.get(name, set())
    if raw is None:
        require(not required)
        return None
    require(len(raw) <= 8192)
    source = json.loads(raw)
    require(isinstance(source, dict) and source.get("name") == name)
    require(set(source) == required | {"name"})
    for key in required - {"toolCalls"}:
        require(isinstance(source[key], str) and 0 < len(source[key]) <= 512)
    if "issuer" in required:
        require(source["issuer"] == f"http://localhost:{ports[0]}")
    if name == JWT_CASE:
        require(source["signing_algorithm"] == "ES256")
        require(source["client_id"] == "conformance-test-client")
        parts = source["private_key_pem"].splitlines()
        require(4 <= len(parts) <= 8)
        require(
            parts[0].strip("-") == "BEGIN PRIVATE KEY" and parts[-1].strip("-") == "END PRIVATE KEY"
        )
        require(all(re.fullmatch("[A-Za-z0-9+/=]{1,64}", line) for line in parts[1:-1]))
    if "toolCalls" in required:
        items = source["toolCalls"]
        require(isinstance(items, list) and len(items) == 2)
        for item, tool in zip(
            items, ("test_custom_headers", "test_custom_headers_null"), strict=True
        ):
            require(isinstance(item, dict) and set(item) == {"name", "arguments"})
            require(item["name"] == tool and isinstance(item["arguments"], dict))
    return source


class SyntheticOwner:
    """Consent is local to this invocation and a single explicitly refused operation.

    The synthetic owner sees the original operation and challenge independently of
    the provider. Only counters cross the process boundary.
    """

    def __init__(self, url: str, ports: list[int]) -> None:
        self.server = url
        self.issuers = tuple(f"http://localhost:{port}" for port in ports[:-1])
        self.actor = self.original = object()
        self.counts = dict.fromkeys(AUTH_COUNTERS, 0)
        self.issuer: str | None = None
        self.scopes: frozenset[str] = frozenset()
        self.denied: tuple[int, str, str | None, bytes, frozenset[str]] | None = None
        self.permit: tuple[bytes, str, frozenset[str]] | None = None
        self.sent: set[str] = set()

    def require_current(self) -> None:
        self.counts["actor_checks"] += 1
        if self.actor is not self.original:
            raise RuntimeError("session changed")

    def before(self, request) -> None:
        path = request.url.path
        if path.endswith("/register"):
            self.counts["register"] += 1
        elif path.endswith("/authorize"):
            self.counts["authorize"] += 1
            issuer = str(request.url).split("/authorize", 1)[0]
            values = parse_qs(urlsplit(str(request.url)).query, keep_blank_values=True)
            scopes = values.get("scope", [""])
            require(len(scopes) == 1)
            proposed = frozenset(scopes[0].split())
            if self.permit is not None:
                require(self.permit[1:] == (issuer, proposed))
            if self.issuer is not None:
                require(self.permit is not None)
                self.counts["scope_union"] += int(self.scopes < proposed)
                self.counts["issuer_changed"] += int(self.issuer != issuer)
            self.issuer, self.scopes = issuer, proposed
        elif path.endswith("/token"):
            self.counts["token"] += 1
        elif request.method == "POST" and str(request.url) == self.server:
            method = json.loads(request.content).get("method")
            if method not in ("tools/list", "tools/call"):
                return
            if method in self.sent:
                self.require_current()
                require(
                    self.permit
                    == (hashlib.sha256(request.content).digest(), self.issuer, self.scopes)
                )
                self.permit = None
                self.counts["list_resumed" if method == "tools/list" else "call_resumed"] += 1
            else:
                require(self.permit is None and self.denied is None)
                self.sent.add(method)

    def after(self, request, response) -> None:
        status = response.status_code
        if status not in (401, 403) or str(request.url) != self.server or request.method != "POST":
            return
        self.counts[f"http_{status}"] += 1
        message = json.loads(request.content)
        method = message.get("method")
        if method not in ("tools/list", "tools/call"):
            return
        params = message.get("params") or {}
        tool = params.get("name")
        if (method == "tools/call" and (tool != "test-tool" or params.get("arguments") != {})) or (
            method == "tools/list" and tool is not None
        ):
            return
        headers = response.headers.get_list("www-authenticate")
        if len(headers) != 1 or not headers[0].startswith("Bearer "):
            return
        field = re.findall(r'(?:^|,\s*)scope="([^"]+)"', headers[0][7:])
        if len(field) != 1 or (status == 403 and 'error="insufficient_scope"' not in headers[0]):
            return
        self.denied = (
            status,
            method,
            tool,
            hashlib.sha256(request.content).digest(),
            frozenset(field[0].split()),
        )

    async def review(self, request) -> bool:
        self.require_current()
        denied, self.denied = self.denied, None
        self.counts["refused"] += 1
        # The provider reports the configured name. after() separately checks the full URL.
        if denied is None or self.permit is not None or request.server != SERVER_NAME:
            return False
        status, method, tool, digest, offered = denied
        if (request.method, request.tool) != (method, tool):
            return False
        previous = request.previous_issuer.removesuffix("/") if request.previous_issuer else None
        issuer = request.issuer.removesuffix("/")
        if previous != self.issuer or issuer not in self.issuers:
            return False
        scopes = frozenset(request.scopes)
        if frozenset(request.previous_scopes) != self.scopes or not offered:
            return False
        if request.reason == "login":
            ok = (
                status == 401
                and method == "tools/list"
                and previous is None
                and issuer == self.issuers[0]
                and scopes == offered
                and len(scopes) == 1
                and scopes <= {"mcp:basic", "mcp:admin"}
            )
        elif request.reason == "scope":
            ok = (
                status == 403
                and method == "tools/call"
                and issuer == previous
                and self.scopes == {"mcp:basic"}
                and offered == {"mcp:write"}
                and scopes == self.scopes | offered
            )
        elif request.reason == "issuer":
            ok = (
                status == 401
                and method == "tools/list"
                and previous == self.issuers[0]
                and issuer != previous
                and scopes == self.scopes == offered == {"mcp:basic"}
            )
        else:
            return False
        key = request.reason + "_yes"
        if not ok or self.counts[key]:
            return False
        self.require_current()
        self.counts["refused"] -= 1
        self.counts[key] += 1
        self.permit = (digest, issuer, scopes)
        return True


class Gate:
    """Fail closed at the HTTP and socket boundaries, including OAuth helper requests."""

    def __init__(self, name: str, version: str, ports: list[int], url: str) -> None:
        require(valid_case(name, version) and valid_ports(ports, name))
        require(url in {f"http://localhost:{ports[-1]}{part}" for part in ("", "/mcp")})
        self.name, self.version, self.ports, self.url = name, version, ports, url
        self.blocked = False
        self.requests = 0
        self.handshake = False
        self.owner = SyntheticOwner(url, ports) if name.startswith("auth/") else None
        self.connected = 0
        self.pairs = []

    def check(self, value: object) -> None:
        if not value:
            self.blocked = True
            raise BoundaryError

    def resolve(self, host, port, family=0, type=0, proto=0, flags=0):
        # No resolver, including for the host named localhost.
        self.check(host in ("localhost", b"localhost", "127.0.0.1", b"127.0.0.1"))
        self.check(port in self.ports and family in (socket.AF_UNSPEC, socket.AF_INET))
        self.check(type in (0, socket.SOCK_STREAM) and proto in (0, socket.IPPROTO_TCP))
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    def audit(self, event, args):
        if self.name == JWT_CASE and event == "open":
            self.check(
                not args[2] & (os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC)
            )
        if event == "socket.__new__":
            self.check(
                args[1] in (socket.AF_INET, socket.AF_UNIX) and args[2] == socket.SOCK_STREAM
            )
        elif event == "socket.connect":
            self.check(args[0].family == socket.AF_INET)
            self.check(args[1] in tuple(("127.0.0.1", port) for port in self.ports))
            self.connected += 1
            self.check(self.connected <= 96)
        elif event.startswith("socket.") or event in (
            "os.fork",
            "os.system",
            "os.exec",
            "os.posix_spawn",
            "subprocess.Popen",
        ):
            self.check(False)

    def allowed(self, method: str, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme != "http" or parts.fragment or parts.port not in self.ports:
            return False
        if parts.netloc != f"localhost:{parts.port}":
            return False
        path = parts.path or "/"
        if self.name == JWT_CASE:
            if parts.query:
                return False
            if parts.port == self.ports[0]:
                return (method, path) in {
                    ("GET", "/.well-known/oauth-authorization-server"),
                    ("POST", "/token"),
                }
        if parts.query and not (method == "GET" and path in ("/authorize", "/tenant1/authorize")):
            return False
        auth = self.name.startswith("auth/")
        if parts.port == self.ports[-1]:
            if method in {"POST", "GET", "DELETE"} and path == (urlsplit(self.url).path or "/"):
                return True
            if not auth or method != "GET":
                return False
            return path in (
                "/.well-known/oauth-protected-resource/mcp",
                "/.well-known/oauth-protected-resource",
            ) or (self.name == "auth/metadata-var3" and path == "/custom/metadata/location.json")
        tenant = "/tenant1" if self.name in ("auth/metadata-var2", "auth/metadata-var3") else ""
        if method == "GET":
            return path in {
                "/.well-known/oauth-authorization-server" + tenant,
                "/.well-known/openid-configuration" + tenant,
                tenant + "/.well-known/openid-configuration",
                tenant + "/authorize",
            }
        return method == "POST" and path in (tenant + "/register", tenant + "/token")

    def observe(self, request) -> None:
        self.requests += 1
        self.check(self.requests <= 96 and self.allowed(request.method, str(request.url)))
        if self.name == JWT_CASE:
            self.check(b"PRIVATE" not in request.content)
            self.check(all(b"PRIVATE" not in value for _, value in request.headers.raw))
            if request.url.path == "/token":
                fields = parse_qs(request.content.decode("ascii"), strict_parsing=True)
                self.check(fields.get("grant_type") == ["client_credentials"])
                self.check(len(fields.get("client_assertion", [])) == 1)
                self.check("client_secret" not in fields and "authorization" not in request.headers)
        if self.owner is not None:
            try:
                self.owner.before(request)
            except Exception:
                self.blocked = True
                raise
        if request.method == "POST" and request.url.port == self.ports[-1]:
            msg = json.loads(request.content)
            if not self.handshake:
                if self.version == LEGACY:
                    self.check(msg["method"] == "initialize")
                    self.check(msg["params"]["protocolVersion"] == LEGACY)
                else:
                    self.check(msg["method"] == "server/discover")
                    self.check(request.headers.get("mcp-protocol-version") == MODERN)
                    self.check(
                        msg["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == MODERN
                    )
                self.handshake = True

    def install(self) -> None:
        socket.getaddrinfo = self.resolve
        sys.addaudithook(self.audit)
        connect = socket.socket.connect

        def checked_connect(sock, address):
            try:
                return connect(sock, address)
            finally:
                host, port = sock.getsockname()
                self.check(host == "127.0.0.1" and 0 < port <= 65535)
                self.pairs.append((port, address[1]))

        socket.socket.connect = checked_connect

        import httpx2

        send = httpx2.AsyncHTTPTransport.handle_async_request

        async def guarded(transport, request):
            self.observe(request)
            response = await send(transport, request)
            if self.owner is not None:
                self.owner.after(request, response)
            return response

        httpx2.AsyncHTTPTransport.handle_async_request = guarded

    def expected_refusal(self, exc: BaseException) -> bool:
        if self.name not in NEGATIVE or self.blocked or not self.handshake:
            return False
        from httpx2 import HTTPStatusError
        from mcp.client.auth.exceptions import OAuthFlowError
        from mcp.shared.exceptions import MCPError

        from personal_agent.plugins.mcp_conn import McpOperationError, unwrap

        err = unwrap(exc)
        if self.name == "http-invalid-tool-headers":
            return isinstance(err, MCPError) and "header" in str(err).lower()
        if self.owner is None:
            return False
        counts = self.owner.counts
        if self.name.startswith("auth/iss-"):
            return (
                counts["authorize"] == 1
                and counts["token"] == 0
                and isinstance(err, OAuthFlowError)
                and "issuer" in str(err).lower()
            )
        if self.name == "auth/scope-retry-limit":
            return (
                counts["http_401"] == counts["http_403"] == 1
                and counts["authorize"] == counts["token"] == 1
                and not counts["scope_yes"]
                and isinstance(err, (OAuthFlowError, HTTPStatusError, MCPError, McpOperationError))
            )
        return (
            counts["authorize"] == counts["token"] == 0
            and isinstance(err, OAuthFlowError)
            and ("issuer" if self.name == "auth/metadata-issuer-mismatch" else "resource")
            in str(err).lower()
        )


def no_extra_sockets() -> bool:
    for fd in range(3, 192):
        try:
            if stat.S_ISSOCK(os.fstat(fd).st_mode):
                return False
        except OSError as exc:
            if exc.errno != errno.EBADF:
                raise
    return True


def category(exc: Exception) -> str:
    """Only local categories cross the process boundary. OAuth errors can contain URLs."""
    from httpx2 import HTTPStatusError
    from mcp.client.auth.exceptions import OAuthFlowError
    from mcp.shared.exceptions import MCPError

    from personal_agent.plugins.mcp_conn import McpOperationError, unwrap

    err = unwrap(exc)
    if isinstance(err, McpOperationError):
        return err.code
    for cls, label in (
        (OAuthFlowError, "oauth"),
        (HTTPStatusError, "http"),
        (MCPError, "protocol"),
        (TimeoutError, "timeout"),
        (ValueError, "invalid"),
    ):
        if isinstance(err, cls):
            return label
    return "other"


def run() -> int:
    require(sys.flags.isolated and sys.flags.no_site and sys.flags.dont_write_bytecode)
    require(len(sys.argv) == 2 and no_extra_sockets())
    name = os.environ["MCP_CONFORMANCE_SCENARIO"]
    version = os.environ["MCP_CONFORMANCE_PROTOCOL_VERSION"]
    ports = json.loads(os.environ["CONFORMANCE_PORTS"])
    gate = Gate(name, version, ports, sys.argv[1])
    if name == JWT_CASE:
        require("MCP_CONFORMANCE_CONTEXT" not in os.environ)
        logging.disable(logging.CRITICAL)
    else:
        check_context(name, os.environ.get("MCP_CONFORMANCE_CONTEXT"), ports)
    print("READY", flush=True)
    require(sys.stdin.buffer.readline(4) == b"GO\n")
    sys.path.append(os.environ["CONFORMANCE_SITE"])
    for package in ("mcp", "mcp-types"):
        require(importlib.metadata.version(package) == "2.4.1")
    gate.install()

    import conformance_client as client

    ephemeral = None
    if name == JWT_CASE:
        raw = sys.stdin.buffer.readline(1025)
        require(len(raw) <= 1024 and raw.endswith(b"\n") and not sys.stdin.buffer.read(1))
        ephemeral = check_context(name, raw.decode("ascii"), ports)
        del raw
    handler = client.handler(name)
    require(handler is not None)
    status = "complete"
    failure = None
    try:
        if gate.owner is not None:
            require(handler is client.sign_in_scenario)
            asyncio.run(
                client.sign_in_scenario(
                    gate.url,
                    ephemeral=ephemeral,
                    review=gate.owner.review,
                    require_current=gate.owner.require_current,
                )
            )
        else:
            asyncio.run(handler(gate.url))
    except Exception as exc:
        failure = category(exc)
        status = "rejected" if gate.expected_refusal(exc) else "failed"
    finally:
        if ephemeral is not None:
            ephemeral.clear()
        if gate.owner is not None:
            gate.owner.actor = object()
    require(not gate.blocked and no_extra_sockets() and len(gate.pairs) == gate.connected)
    if client.NEGOTIATED is not None:
        require(version == client.NEGOTIATED)
    if status == "complete" and not client.NEGOTIATED:
        status = "failed"
    print(
        json.dumps(
            {
                "status": status,
                "category": failure,
                "negotiated": client.NEGOTIATED,
                "handshake": gate.handshake,
                "requests": gate.requests,
                "connections": gate.connected,
                "pairs": gate.pairs,
                "auth": gate.owner.counts if gate.owner is not None else None,
            },
            separators=(",", ":"),
        ),
        flush=True,
    )
    return int(status != "complete")


if __name__ == "__main__":
    try:
        sys.exit(run())
    except Exception:
        print("BLOCKED", flush=True)
        sys.exit(78)
