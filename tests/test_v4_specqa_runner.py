"""Offline checks for the isolated client harness. These never spawn the official runner."""

from __future__ import annotations

import json
import socket
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest

from personal_agent.plugins.mcp_auth import AuthReview

with pytest.MonkeyPatch.context() as patch:
    patch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import conformance_supervisor as supervisor
    from conformance_cases import (
        AUTH_COUNTERS,
        EXTRAS,
        JWT_CASE,
        LEGACY,
        MODERN,
        SCORED,
        required_checks,
        valid_ports,
    )
    from conformance_peer import BoundaryError, Gate, SyntheticOwner, check_context

CASE = "tools_call"
PORT = 51001
URL = f"http://localhost:{PORT}/mcp"


def test_each_dated_case_runs_once_and_the_auth_groups_are_separate():
    cases = supervisor.select_cases(None, None, "all")
    assert len(cases) == len(set(cases)) == 50
    assert set(cases) == {(v, n) for v, names in SCORED.items() for n in names}
    plain = supervisor.select_cases(None, None, "plain")
    auth = supervisor.select_cases(None, None, "auth")
    assert cases == plain + auth and len(plain) == 11 and len(auth) == 39
    extended = supervisor.select_cases(None, None, "all", extras=True)
    assert len(extended) == len(set(extended)) == 54
    assert set(extended) - set(cases) == {(v, n) for v in SCORED for n in EXTRAS}
    with pytest.raises(supervisor.StopBatch):
        supervisor.select_cases(MODERN, CASE, "all", extras=True)
    assert supervisor.select_cases(LEGACY, CASE, "all") == [(LEGACY, CASE)]
    assert supervisor.select_cases(MODERN, "auth/client-credentials-basic", "all") == [
        (MODERN, "auth/client-credentials-basic")
    ]
    for name in (
        "initialize",
        "auth/client-credentials-jwt",
        "auth/unknown",
        "--help",
        "tools_call; pwd",
    ):
        with pytest.raises(supervisor.StopBatch):
            supervisor.select_cases(MODERN, name, "all")


def test_only_exact_inherited_ports_and_localhost_are_usable():
    gate = Gate(CASE, MODERN, [PORT], URL)
    assert gate.resolve("localhost", PORT) == [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", PORT))
    ]
    assert not valid_ports([33418], CASE)
    assert not valid_ports([PORT, PORT], "auth/basic-cimd")
    assert not valid_ports([True], CASE)
    for host, port in (
        ("localhost.", PORT),
        ("test.invalid", PORT),
        ("localhost", 33418),
        ("::1", PORT),
    ):
        with pytest.raises(BoundaryError):
            gate.resolve(host, port)
    assert gate.blocked


def test_one_time_signing_is_never_selected_by_a_batch_or_an_implicit_date():
    assert not any(
        name == JWT_CASE for _, name in supervisor.select_cases(None, None, "all", extras=True)
    )
    for version, name in ((None, JWT_CASE), (MODERN, CASE), (LEGACY, None)):
        with pytest.raises(supervisor.StopBatch):
            supervisor.select_cases(version, name, "all", ephemeral=True)
    for version in SCORED:
        assert supervisor.select_cases(version, JWT_CASE, "all", ephemeral=True) == [
            (version, JWT_CASE)
        ]
        gate = Gate(JWT_CASE, version, [51002, PORT], URL)
        assert gate.allowed("POST", ISSUER + "/token")
        assert not gate.allowed("GET", ISSUER + "/authorize")
        assert not gate.allowed("POST", ISSUER + "/register")
        with pytest.raises(BoundaryError):
            check_context(JWT_CASE, None, gate.ports)
        with pytest.raises(BoundaryError):
            check_context(
                JWT_CASE,
                json.dumps(
                    dict(
                        name=JWT_CASE,
                        client_id="fixture",
                        private_key_pem="placeholder",
                        signing_algorithm="ES256",
                    )
                ),
                gate.ports,
            )


def test_http_and_oauth_paths_are_confined_to_their_role():
    gate = Gate(CASE, MODERN, [PORT], URL)
    assert gate.allowed("POST", URL)
    for url in (
        URL + "#fragment",
        URL + "?next=1",
        URL + "/../mcp",
        URL.replace("http:", "https:"),
        URL.replace("localhost", "alt@localhost"),
        URL.replace("localhost", "outside.invalid"),
        URL.replace("mcp", "authorize"),
        URL.replace("mcp", "canary/profile-schema.json"),
        "http://127.0.0.1:33418/callback",
    ):
        assert not gate.allowed("GET", url)
    auth = "http://localhost:51002"
    other = Gate("auth/metadata-var3", MODERN, [51002, PORT], URL)
    assert other.allowed("GET", auth + "/tenant1/authorize?state=test")
    assert other.allowed("GET", URL.removesuffix("mcp") + "custom/metadata/location.json")
    assert not other.allowed("POST", URL.removesuffix("mcp") + "tenant1/token")
    assert other.allowed("POST", auth + "/tenant1/token")
    assert not other.allowed("GET", auth + "/mcp")


def test_foreign_context_and_issuer_are_rejected():
    name = "auth/pre-registration"
    given = dict(
        name=name, client_id="fixture", client_secret="placeholder", issuer="http://localhost:51002"
    )
    check_context(name, json.dumps(given), [51002, PORT])
    for values in (dict(given, name=CASE), dict(given, issuer=URL), dict(given, extra="value")):
        with pytest.raises(BoundaryError):
            check_context(name, json.dumps(values), [51002, PORT])
    with pytest.raises(BoundaryError):
        check_context(name, None, [51002, PORT])


@pytest.fixture
def peer():
    return dict(status="complete", code=0, negotiated=MODERN, requests=3, connections=1)


def test_assessment_keeps_only_non_sensitive_metadata(peer):
    checks = [
        {"id": "tool-add-numbers", "status": "SUCCESS", "details": {"private": "unpublished"}},
        {"id": "wire-schema-valid", "status": "SUCCESS", "details": {"messagesValidated": 3}},
    ]
    report = supervisor.assess(CASE, MODERN, 0, peer, checks)
    assert report["passed"] and report["wire_messages"] == 3
    assert "unpublished" not in json.dumps(report)
    assert supervisor.assess(CASE, MODERN, 0, peer, checks[:1])["missing_success"] == [
        "wire-schema-valid"
    ]
    assert not supervisor.assess(CASE, MODERN, 0, peer, checks[1:])["passed"]
    assert not supervisor.assess(
        CASE, MODERN, 0, peer, [*checks, dict(id="wire-schema-harness-error", status="INFO")]
    )["passed"]
    assert not supervisor.assess(CASE, MODERN, 1, peer, checks)["passed"]
    assert not supervisor.assess(CASE, MODERN, 0, dict(peer, status="failed", code=1), checks)[
        "passed"
    ]
    assert not supervisor.assess(CASE, MODERN, 0, dict(peer, negotiated=None), checks)["passed"]
    for bad in ("WARNING", "FAILURE", "SKIPPED"):
        assert not supervisor.assess(
            CASE, MODERN, 0, peer, [*checks, dict(id="other", status=bad)]
        )["passed"]
    for bad in ([], [*checks, checks[1]], [dict(id="unsafe value", status="SUCCESS")]):
        with pytest.raises(supervisor.StopBatch):
            supervisor.assess(CASE, MODERN, 0, peer, bad)


def test_only_named_negative_checks_can_accept_a_client_refusal(peer):
    rejection = dict(peer, code=1, negotiated=None, status="rejected")
    name = "auth/iss-wrong-issuer"
    checks = [dict(id=key, status="SUCCESS") for key in required_checks(name, MODERN)]
    assert not supervisor.assess(CASE, MODERN, 0, rejection, checks)["passed"]
    peer["auth"] = rejection["auth"] = dict(
        dict.fromkeys(AUTH_COUNTERS, 0), http_401=1, authorize=1
    )
    assert supervisor.assess(name, MODERN, 0, rejection, checks)["passed"]
    assert not supervisor.assess(name, MODERN, 0, peer, checks)["passed"]
    assert not supervisor.assess(name, MODERN, 0, rejection, checks[1:])["passed"]
    with pytest.raises(supervisor.StopBatch):
        supervisor.assess(CASE, MODERN, 0, dict(peer, negotiated=LEGACY), checks)


def test_only_specific_optional_checks_may_be_skipped_and_they_remain_visible(peer):
    name = "http-standard-headers"
    skipped = {
        "id": "sep-2243-client-includes-standard-headers",
        "status": "SKIPPED",
        "name": "ClientMcpMethodHeader_initialize",
    }
    checks = [dict(id=key, status="SUCCESS") for key in required_checks(name, MODERN)] + [skipped]
    row = supervisor.assess(name, MODERN, 0, peer, checks)
    assert row["passed"] and row["optional_skipped"] == [skipped["name"]]
    assert not supervisor.assess(name, MODERN, 0, peer, [*checks, skipped])["passed"]
    skipped["name"] = "ClientMcpMethodHeader_tools_call"
    assert not supervisor.assess(name, MODERN, 0, peer, checks)["passed"]


def test_each_case_requires_named_checks_and_modern_union_is_mandatory():
    for version, cases in SCORED.items():
        for name in (*cases, *EXTRAS):
            assert required_checks(name, version)
    name = "auth/scope-step-up"
    union = "sep-2350-scope-union-on-reauth"
    assert union in required_checks(name, MODERN)
    assert union not in required_checks(name, LEGACY)
    assert all(required_checks(name, v).count("token-request") == 2 for v in SCORED)


def test_prepared_tree_cannot_be_replaced_with_a_launcher(tmp_path):
    root = tmp_path / "fake"
    root.mkdir()
    (root / "index.js").write_text("throw Error()")
    with pytest.raises(supervisor.StopBatch):
        supervisor.verify_tree(root)


ISSUER = "http://localhost:51002"
PROMPT = AuthReview(
    server="conformance",
    method="tools/call",
    tool="test-tool",
    reason="scope",
    previous_issuer=ISSUER,
    issuer=ISSUER,
    previous_scopes=("mcp:basic",),
    scopes=("mcp:basic", "mcp:write"),
)


def challenged(*, status=403, args=None):
    owner = SyntheticOwner(URL, [51002, PORT])
    owner.before(httpx2.Request("GET", ISSUER + "/authorize?scope=mcp:basic"))
    request = httpx2.Request(
        "POST",
        URL,
        json={
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "test-tool",
                "arguments": args or {},
            },
        },
    )
    owner.before(request)
    owner.after(
        request,
        httpx2.Response(
            status,
            headers={"www-authenticate": 'Bearer scope="mcp:write", error="insufficient_scope"'},
        ),
    )
    return owner, request


async def test_scope_consent_requires_one_exact_action_and_one_new_grant():
    owner, request = challenged()
    assert await owner.review(PROMPT)
    owner.before(httpx2.Request("GET", ISSUER + "/authorize?scope=mcp:basic+mcp:write"))
    owner.before(request)
    assert owner.counts["scope_yes"] == owner.counts["call_resumed"] == 1
    assert owner.counts["scope_union"] == 1 and not owner.counts["refused"]
    with pytest.raises(BoundaryError):
        owner.before(request)


@pytest.mark.parametrize(
    "change",
    [
        {"server": "other"},
        {"issuer": "http://localhost:51003"},
        {"previous_issuer": None},
        {"previous_scopes": ()},
        {"method": "tools/list"},
        {"tool": "other"},
        {"reason": "issuer"},
        {"scopes": ("mcp:write",)},
        {"scopes": (*PROMPT.scopes, "mcp:admin")},
    ],
)
async def test_changed_review_is_declined_and_cannot_be_reused(change):
    owner, request = challenged()
    assert not await owner.review(replace(PROMPT, **change))
    assert not await owner.review(PROMPT)
    with pytest.raises(BoundaryError):
        owner.before(request)
    assert owner.counts["refused"] == 2 and not owner.counts["call_resumed"]


async def test_no_clear_denial_or_changed_arguments_cannot_trigger_review():
    for owner, _ in (challenged(status=200), challenged(status=500), challenged(args={"x": 1})):
        assert not await owner.review(PROMPT)
        assert owner.permit is None


async def test_consent_is_invalid_after_actor_or_request_changes():
    owner, request = challenged()
    assert await owner.review(PROMPT)
    owner.before(httpx2.Request("GET", ISSUER + "/authorize?scope=mcp:basic+mcp:write"))
    changed = httpx2.Request("POST", URL, json=dict(json.loads(request.content), id=4))
    with pytest.raises(BoundaryError):
        owner.before(changed)
    owner.actor = object()
    with pytest.raises(RuntimeError, match="session changed"):
        owner.before(request)
    assert not owner.counts["call_resumed"]


def test_official_success_without_consent_or_a_complete_trace_stays_visible_as_failed(peer):
    name = "auth/scope-step-up"
    peer["auth"] = dict(
        dict.fromkeys(AUTH_COUNTERS, 0),
        authorize=2,
        token=2,
        register=1,
        http_401=1,
        http_403=1,
        call_resumed=1,
        scope_union=1,
        scope_yes=1,
        actor_checks=4,
    )
    checks = [dict(id=key, status="SUCCESS") for key in required_checks(name, MODERN)]
    assert supervisor.assess(name, MODERN, 0, peer, checks)["passed"]
    for key in ("scope_yes", "scope_union", "actor_checks", "call_resumed", "http_403"):
        edited = dict(peer, auth=dict(peer["auth"], **{key: 0}))
        row = supervisor.assess(name, MODERN, 0, edited, checks)
        assert row["exit"] == 0 and not row["passed"] and not row["consent_verified"]
    with pytest.raises(supervisor.StopBatch):
        supervisor.assess(
            name, MODERN, 0, dict(peer, auth=dict(peer["auth"], extra="data")), checks
        )
