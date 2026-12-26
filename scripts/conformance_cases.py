"""Client cases from the pinned @modelcontextprotocol/conformance 0.2.0 release."""

from __future__ import annotations

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
CALLBACK_PORT = 33418
SERVER_NAME = "conformance"
# Numeric observations only. No identifiers, scope strings, URLs or response data.
AUTH_COUNTERS = (
    "http_401",
    "http_403",
    "register",
    "authorize",
    "token",
    "login_yes",
    "scope_yes",
    "issuer_yes",
    "refused",
    "actor_checks",
    "list_resumed",
    "call_resumed",
    "scope_union",
    "issuer_changed",
)
SHARED_AUTH = (
    "auth/metadata-default",
    "auth/metadata-var1",
    "auth/metadata-var2",
    "auth/metadata-var3",
    "auth/basic-cimd",
    "auth/scope-from-www-authenticate",
    "auth/scope-from-scopes-supported",
    "auth/scope-omitted-when-undefined",
    "auth/scope-step-up",
    "auth/scope-retry-limit",
    "auth/token-endpoint-auth-basic",
    "auth/token-endpoint-auth-post",
    "auth/token-endpoint-auth-none",
    "auth/pre-registration",
)
SCORED = {
    MODERN: (
        "tools_call",
        "request-metadata",
        *SHARED_AUTH,
        "auth/resource-mismatch",
        "auth/offline-access-scope",
        "auth/offline-access-not-supported",
        "auth/authorization-server-migration",
        "auth/iss-supported",
        "auth/iss-not-advertised",
        "auth/iss-supported-missing",
        "auth/iss-wrong-issuer",
        "auth/iss-unexpected",
        "auth/iss-normalized",
        "auth/metadata-issuer-mismatch",
        "sep-2322-client-request-state",
        "http-standard-headers",
        "http-custom-headers",
        "http-invalid-tool-headers",
        "json-schema-ref-no-deref",
    ),
    LEGACY: (
        "initialize",
        "tools_call",
        "elicitation-sep1034-client-defaults",
        "sse-retry",
        *SHARED_AUTH,
    ),
}
# These two can be exercised with the same local endpoints and no private keys.
EXTRAS = ("auth/client-credentials-basic", "json-schema-2020-12-preservation")
JWT_CASE = "auth/client-credentials-jwt"
UNSUPPORTED = (
    "auth/enterprise-managed-authorization",
    "auth/dpop",
    "auth/dpop-nonce",
    "auth/wif-jwt-bearer",
)
EXTRA_TOTAL = len(EXTRAS) + 1 + len(UNSUPPORTED)
# A refusal needs both a matching local error and the official negative checks.
NEGATIVE = {
    "auth/scope-retry-limit",
    "auth/resource-mismatch",
    "auth/iss-supported-missing",
    "auth/iss-wrong-issuer",
    "auth/iss-unexpected",
    "auth/iss-normalized",
    "auth/metadata-issuer-mismatch",
    "http-invalid-tool-headers",
}

# Required observations in the released CLI. A valid JSON array with only
# informational traffic, generic PKCE checks or a wire check is inconclusive.
PLAIN_CHECKS = {
    "initialize": ("mcp-client-initialization",),
    "tools_call": ("tool-add-numbers", "wire-schema-valid"),
    "request-metadata": (
        "sep-2575-client-populates-meta",
        "sep-2575-client-retry-supported-version",
        "sep-2575-client-sends-client-info",
        "sep-2575-http-client-sends-version-header",
        "sep-2575-http-version-header-matches-meta",
    ),
    "sep-2322-client-request-state": (
        "sep-2322-client-jsonrpc-id-different",
        "sep-2322-client-no-state-omitted",
        "sep-2322-client-parallel-isolation",
        "sep-2322-client-request-state-echoed",
        "sep-2322-default-result-type-complete",
    ),
    "http-standard-headers": ("sep-2243-client-includes-standard-headers",) * 9,
    "http-custom-headers": (
        *("sep-2243-client-base64-unsafe",) * 7,
        *("sep-2243-client-encode-values",) * 3,
        *("sep-2243-client-mirrors-designated-params",) * 6,
        "sep-2243-client-omit-null",
        "sep-2243-client-supports-custom-headers",
    ),
    "http-invalid-tool-headers": (
        "sep-2243-client-reject-invalid-tool",
        *("sep-2243-x-mcp-header-charset",) * 4,
        "sep-2243-x-mcp-header-not-empty",
        *("sep-2243-x-mcp-header-primitive-only",) * 4,
        *("sep-2243-x-mcp-header-unique",) * 2,
    ),
    "json-schema-ref-no-deref": ("sep-2106-no-network-ref-deref",),
    "json-schema-2020-12-preservation": (
        "json-schema-2020-12-client-tool-found",
        "json-schema-2020-12-client-echo-completed",
        "json-schema-2020-12-client-$schema-preserved",
        "json-schema-2020-12-client-$defs-preserved",
        "json-schema-2020-12-client-additionalProperties-preserved",
        "sep-2106-client-composition-keywords-preserved",
        "sep-2106-client-conditional-keywords-preserved",
        "sep-2106-client-anchor-keyword-preserved",
        "wire-schema-valid",
    ),
    "elicitation-sep1034-client-defaults": tuple(
        f"client-elicitation-sep1034-{kind}-default"
        for kind in ("boolean", "enum", "integer", "number", "string")
    ),
    "sse-retry": (
        "client-sse-graceful-reconnect",
        "client-sse-last-event-id",
        "client-sse-retry-timing",
    ),
}
RESOURCE_CHECKS = (
    "resource-parameter-consistency",
    "resource-parameter-in-authorization",
    "resource-parameter-in-token",
    "resource-parameter-matches-prm",
    "resource-parameter-valid-uri",
)
AUTH_CHECKS = {
    **{f"metadata-{v}": RESOURCE_CHECKS for v in ("default", "var1", "var2", "var3")},
    **{
        f"token-endpoint-auth-{v}": ("token-endpoint-auth-method", *RESOURCE_CHECKS)
        for v in ("basic", "post", "none")
    },
    "basic-cimd": ("cimd-client-id-used",),
    "scope-from-www-authenticate": ("scope-from-www-authenticate",),
    "scope-from-scopes-supported": ("scope-from-scopes-supported",),
    "scope-omitted-when-undefined": ("scope-omitted-when-undefined",),
    "scope-step-up": ("scope-step-up-initial", "scope-step-up-escalation"),
    "scope-retry-limit": ("scope-retry-limit",),
    "pre-registration": ("pre-registration-auth",),
    "resource-mismatch": ("resource-mismatch-rejected",),
    "offline-access-scope": (
        "sep-2207-client-metadata-grant-types",
        "sep-2207-offline-access-requested",
    ),
    "offline-access-not-supported": ("sep-2207-offline-access-not-requested",),
    "authorization-server-migration": (
        "sep-2352-no-cross-as-credential-reuse",
        "sep-2352-no-reuse-on-as-change",
        "sep-2352-reregister-on-as-change",
    ),
    "iss-supported": ("sep-2468-client-compare-iss-supported",),
    "iss-not-advertised": ("sep-2468-client-proceed-no-iss",),
    "iss-supported-missing": ("sep-2468-client-reject-missing-iss",),
    "iss-wrong-issuer": ("sep-2468-client-compare-iss-supported",),
    "iss-unexpected": ("sep-2468-client-compare-iss-unadvertised",),
    "iss-normalized": ("sep-2468-client-no-normalization",),
    "metadata-issuer-mismatch": ("sep-2468-client-validate-metadata-issuer",),
    "client-credentials-basic": (
        "client-credentials-basic-auth",
        "authorization-server-metadata",
        "prm-pathbased-requested",
        "token-request",
        "valid-bearer-token",
    ),
    "client-credentials-jwt": (
        "client-credentials-jwt-verified",
        "authorization-server-metadata",
        "prm-pathbased-requested",
        "token-request",
        "valid-bearer-token",
    ),
}


def required_checks(name: str, version: str) -> tuple[str, ...]:
    if not name.startswith("auth/"):
        return PLAIN_CHECKS[name]
    case = name.removeprefix("auth/")
    checks = AUTH_CHECKS[case]
    if case in ("client-credentials-basic", "client-credentials-jwt"):
        return checks
    checks += ("prm-pathbased-requested",)
    if case == "resource-mismatch":
        return checks
    checks += ("authorization-server-metadata",)
    if case == "metadata-issuer-mismatch":
        return checks
    if case not in ("basic-cimd", "pre-registration"):
        checks += ("client-registration",)
        if version == MODERN:
            checks += ("sep-837-application-type-present",)
    rounds = 2 if case in ("scope-step-up", "authorization-server-migration") else 1
    checks += (
        "authorization-request",
        "pkce-code-challenge-sent",
        "pkce-s256-method-used",
    ) * rounds
    if case.startswith("iss-") and name in NEGATIVE:
        return checks
    checks += (
        "pkce-code-verifier-sent",
        "pkce-verifier-matches-challenge",
        "token-request",
    ) * rounds
    if case != "scope-retry-limit":
        checks += ("valid-bearer-token",)
    if case == "scope-step-up" and version == MODERN:
        checks += ("sep-2350-scope-union-on-reauth",)
    if case == "authorization-server-migration":
        checks += (
            "client-registration",
            "authorization-server-metadata",
            "prm-pathbased-requested",
        )
    return checks


def slots(name: str) -> int:
    if name == "auth/authorization-server-migration":
        return 3
    return 2 if name.startswith("auth/") else 1


def valid_case(name: str, version: str) -> bool:
    return version in SCORED and (name in SCORED[version] or name in EXTRAS or name == JWT_CASE)


def valid_ports(ports: list[int], name: str) -> bool:
    return (
        isinstance(ports, list)
        and len(ports) == slots(name)
        and all(type(p) is int and 1024 <= p <= 65535 and p != CALLBACK_PORT for p in ports)
        and len(set(ports)) == len(ports)
    )
