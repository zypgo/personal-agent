"""Owner-initiated sign-in with synthetic terminal input and in-memory OAuth exchanges.

模拟主人在终端主动登录。授权交互限进程内存，不启动监听或浏览器。
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from helpers import invoke
from personal_agent.commands import mcp as command
from personal_agent.config import Config
from personal_agent.plugins import mcp_auth
from personal_agent.plugins.mcp_conn import ServerFacts

ISSUER = "https://issuer.invalid"
SCOPE = mcp_auth.AuthReview(
    server="demo",
    method="server/discover",
    tool=None,
    reason="scope",
    previous_issuer=ISSUER,
    issuer=ISSUER,
    previous_scopes=("mcp:read",),
    scopes=("mcp:read", "mcp:write"),
)


@pytest.fixture
def sign_in(make_app, use_app, monkeypatch):
    def run(
        request=SCOPE, *, tty=(True, True), answer="y\n", change=None, real_hub=False, **options
    ):
        config = Config.model_validate(
            {
                "mcp": {
                    "servers": [
                        {
                            "name": "demo",
                            "transport": "http",
                            "url": "https://service.invalid/private-resource",
                            "auth": "oauth",
                            **options,
                        }
                    ]
                }
            }
        )
        agent = use_app(make_app(config=config))
        calls, answers = [], []
        streams = SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: tty[0]),
            stdout=SimpleNamespace(isatty=lambda: tty[1]),
        )
        monkeypatch.setattr(command, "sys", streams, raising=False)

        def read_line(stop):
            answers.append(stop)
            if change == "owner":
                agent.db.execute(
                    "UPDATE principals SET authz_version = authz_version + 1 WHERE id = 'owner'"
                )
            elif change == "output":
                streams.stdout.isatty = lambda: False
            return answer

        monkeypatch.setattr(mcp_auth, "read_line", read_line)

        async def challenge(review, require_current):
            calls.append((review, require_current))
            if review is None or require_current is None:
                raise PermissionError
            require_current()
            if await review(request) is not True:
                raise PermissionError
            require_current()
            return ServerFacts(name="fake", protocol="2026-07-28")

        if real_hub:

            async def prove(cfg, settings, wait):
                interactive = settings.auth.interactive
                assert not interactive.open_browser
                return await challenge(interactive.review, interactive.require_current)

            monkeypatch.setattr(agent.mcp, "_prove", prove)
        else:

            async def login(name, **kwargs):
                assert name == "demo"
                return await challenge(kwargs.get("review"), kwargs.get("require_current"))

            monkeypatch.setattr(agent.mcp, "login", login)
        args = () if options.get("auth") == "client_credentials" else ("--paste",)
        version = agent.identities.principal("owner").authz_version
        result = invoke("mcp", "login", "demo", *args)
        assert len(calls) == 1
        assert all(stop.is_set() for stop in answers)
        if change == "owner":
            assert agent.identities.principal("owner").authz_version == version + 1
        assert not agent.mcp.auth_file("demo").exists()
        assert "private-" not in result.output and "\x1b" not in result.output
        return result, calls[0], answers

    return run


@pytest.mark.parametrize("method", ["server/discover", "initialize"])
def test_read_only_challenge_identifies_the_change_and_needs_one_decision(sign_in, method):
    result, _, answers = sign_in(replace(SCOPE, method=method))
    assert result.exit_code == 0, result.output
    assert method in result.output and "demo" in result.output and ISSUER in result.output
    assert "mcp:read" in result.output and "mcp:write" in result.output
    assert "once" in result.output and "[y/N]" in result.output
    assert len(answers) == 1


@pytest.mark.parametrize("tty", [(False, False), (True, False), (False, True)])
def test_sign_in_never_installs_review_on_pipes(sign_in, tty):
    result, (review, check), answers = sign_in(tty=tty)
    assert result.exit_code == 1 and review is None and callable(check) and not answers
    assert "mcp:write" not in result.output


@pytest.mark.parametrize(
    "answer",
    [
        None,
        "",
        "\n",
        "n\n",
        "retry\n",
        "y\nn\n",
        "\ny\n",
        "y\r\n\r\n",
        "yes\x0b",
        pytest.param(" " * mcp_auth.MAX_REQUEST_BYTES + "yes\n", id="oversized-confirmation"),
    ],
)
def test_explicit_yes_is_required(sign_in, answer):
    result, _, answers = sign_in(answer=answer)
    assert result.exit_code == 1 and len(answers) == 1


def test_explicit_confirmation_accepts_one_windows_line(sign_in):
    result, _, answers = sign_in(answer=" YES\t\r\n")
    assert result.exit_code == 0 and len(answers) == 1


@pytest.mark.parametrize("change", ["owner", "output"])
def test_sign_in_rechecks_owner_and_terminal_after_confirmation(sign_in, change):
    result, _, answers = sign_in(change=change)
    assert result.exit_code == 1 and len(answers) == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"server": "different"},
        {"tool": "private-action"},
        {"method": "tools/call"},
        {"method": "tools/list"},
        {"reason": "private-text"},
        {"previous_issuer": "https://other.invalid"},
        {"issuer": "https://issuer.invalid?code=private-auth"},
        {"issuer": "https://private-info@issuer.invalid"},
        {"issuer": "https://issuer.invalid/\x1b[2J"},
        {"scopes": ("mcp:read", "private-scope\nConfirm")},
        {"scopes": ("mcp:read", "private-scope\u202e")},
        {"scopes": ("mcp:read", "[red]private-scope[/red]")},
        {"scopes": ("mcp:read",)},
        {"scopes": ("mcp:write",)},
        {"scopes": ("mcp:read", "mcp:read", "mcp:write")},
    ],
)
def test_ambiguous_or_unrelated_challenge_never_displays_remote_text(sign_in, invalid):
    result, _, answers = sign_in(replace(SCOPE, **invalid))
    assert result.exit_code == 1 and not answers
    assert "mcp:write" not in result.output


def test_explicit_permissions_and_pinned_issuer_are_upper_bounds(sign_in):
    result, _, answers = sign_in(oauth_scopes=["mcp:read"])
    assert result.exit_code == 1 and not answers and "mcp:write" not in result.output
    migration = replace(SCOPE, reason="issuer", issuer="https://change.invalid")
    result, _, answers = sign_in(migration, oauth_issuer=ISSUER)
    assert result.exit_code == 1 and not answers and "change.invalid" not in result.output


def test_only_visible_issuer_change_may_be_confirmed(sign_in):
    migration = replace(
        SCOPE, reason="issuer", issuer="https://change.invalid", scopes=("mcp:read",)
    )
    result, _, answers = sign_in(migration)
    assert result.exit_code == 0 and len(answers) == 1
    assert ISSUER in result.output and "https://change.invalid" in result.output


def test_confirmed_owner_review_without_an_authenticated_exchange_is_not_a_login(sign_in):
    result, _, answers = sign_in(real_hub=True)
    assert len(answers) == 1 and "Additional scopes" in result.output
    assert result.exit_code == 1 and "Signed in" not in result.output


def test_prior_or_pinned_issuer_paths_must_match_without_exposing_them(sign_in):
    original = ISSUER + "/customers/private-tenant"
    same = replace(SCOPE, previous_issuer=original, issuer=original)
    accepted, _, answers = sign_in(same)
    assert accepted.exit_code == 0 and ISSUER in accepted.output and len(answers) == 1
    pinned, _, answers = sign_in(same, oauth_issuer=original)
    assert pinned.exit_code == 0 and len(answers) == 1
    for bad in (
        replace(same, issuer=original + "/"),
        replace(same, issuer=ISSUER + "/other", reason="issuer"),
    ):
        denied, _, answers = sign_in(bad)
        assert denied.exit_code == 1 and not answers
        assert ISSUER not in denied.output


def test_an_expired_login_cannot_use_its_previous_callback(sign_in):
    _, (_, check), answers = sign_in()
    assert len(answers) == 1
    with pytest.raises(PermissionError):
        check()


def test_never_offer_credentials_as_a_scope(sign_in, monkeypatch):
    monkeypatch.setenv("SYNTHETIC_SECRET", "private-sign-in-scope")
    bad = replace(SCOPE, scopes=("mcp:read", "private-sign-in-scope"))
    result, _, answers = sign_in(bad)
    assert result.exit_code == 1 and not answers


def test_machine_credentials_never_get_an_interactive_review(sign_in):
    result, (review, check), answers = sign_in(
        auth="client_credentials",
        oauth_client_id="application",
        oauth_client_secret_env="SYNTHETIC_SECRET",
        oauth_issuer=ISSUER,
    )
    assert result.exit_code == 1 and review is None and callable(check) and not answers


@pytest.mark.parametrize("protocol,method", [("auto", "server/discover"), ("legacy", "initialize")])
@pytest.mark.parametrize(
    "consent,callback",
    [
        (False, None),
        (True, None),
        (None, None),
        (True, "owner"),
        (None, "owner"),
        (True, "exact"),
        (True, "oversized"),
        (None, "multibyte"),
        (True, "fragment"),
    ],
)
def test_pasted_login_only_resumes_the_same_handshake(
    make_app, use_app, monkeypatch, protocol, method, consent, callback
):
    """Run the CLI and SDK over a memory HTTP transport. No callback listener.

    真实 CLI 和 SDK 只接内存 HTTP 对端，粘贴回调不监听端口。
    """
    import json
    from urllib.parse import urlencode

    from personal_agent.plugins import mcp_conn
    from test_v4_remote_http import Peer
    from test_v4_remote_review import ENDPOINT, Protected

    class Handshake(Protected):
        async def response(self, request):
            if str(request.url) == ENDPOINT and request.method == "POST":
                raw = json.loads(request.content)
                packets.append(raw)
                if raw["method"] not in {method, "notifications/initialized"}:
                    pytest.fail("unexpected OAuth operation")
                if raw["method"] == method:
                    bearer = request.headers.get("authorization")
                    attempts.append((bearer, stored_grant()))
                    if not bearer:
                        return self.challenge(401)
                    if step_up and bearer == "Bearer issued-1":
                        return self.challenge(403)
                if protocol == "legacy":
                    return await Peer.response(self, request)
            return await super().response(request)

    config = Config.model_validate(
        {
            "mcp": {
                "servers": [
                    {
                        "name": "demo",
                        "transport": "http",
                        "url": ENDPOINT,
                        "auth": "oauth",
                        "protocol": protocol,
                        "connect_timeout_s": 3,
                    }
                ]
            }
        }
    )
    agent = use_app(make_app(config=config))
    peer = Handshake("scope")
    packets, pending, decisions, attempts = [], [], [], []
    step_up = False

    def stored_grant():
        path = agent.mcp.auth_file("demo")
        return json.loads(path.read_text())["tokens"]["access_token"] if path.exists() else None

    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    terminal = SimpleNamespace(isatty=lambda: consent is not None)
    monkeypatch.setattr(command, "sys", SimpleNamespace(stdin=terminal, stdout=terminal))
    original = command.say

    def observe(text=""):
        if text.strip().startswith(peer.issuer + "authorize?"):
            peer.show(text.strip())
            state = peer.authorizations[-1]["state"][0]
            pending.append(
                "http://127.0.0.1:33418/callback?"
                + urlencode({"code": "synthetic", "state": state, "iss": peer.issuer})
            )
        else:
            original(text)

    def respond(stop):
        if pending:
            address = pending.pop()
            if callback == "owner":
                agent.db.execute(
                    "UPDATE principals SET authz_version = authz_version + 1 WHERE id = 'owner'"
                )
            if callback == "fragment":
                return address + "#private-fragment-" + "a" * mcp_auth.MAX_REQUEST_BYTES
            if callback in {"exact", "oversized", "multibyte"}:
                # Leave the query itself below the limit. Count the entire line, including CRLF.
                # 查询部分本身未超限。上限按整行字节计算，包含行尾。
                address += "&padding=private-" + ("字" if callback == "multibyte" else "")
                size = mcp_auth.MAX_REQUEST_BYTES + (callback != "exact")
                address += "a" * (size - len(address.encode()) - 2)
                assert len(address.encode()) + 2 == size
            return address + "\r\n"
        decisions.append(True)
        return "y\n" if not step_up or consent else "\n"

    monkeypatch.setattr(command, "say", observe)
    monkeypatch.setattr(mcp_auth, "read_line", respond)
    version = agent.identities.principal("owner").authz_version
    first = invoke("mcp", "login", "demo", "--paste")
    assert "private-" not in first.output
    if callback not in {None, "exact"}:
        assert agent.identities.principal("owner").authz_version == version + (callback == "owner")
        assert "Signed in" not in first.output
        if callback != "owner":
            assert "16 KiB" in first.output
        assert first.exit_code == 1 and not decisions and not peer.exchanges
        assert attempts == [(None, None)]
        assert not agent.mcp.signed_in("demo") and not agent.mcp.auth_file("demo").exists()
        return
    assert first.exit_code == 0 and agent.mcp.signed_in("demo"), first.output
    assert attempts == [(None, None), ("Bearer issued-1", None)]
    assert stored_grant() == "issued-1"
    storage = mcp_auth.FileTokenStorage(agent.mcp.auth_file("demo"))
    first_epoch = storage.login_epoch()
    assert first_epoch.startswith("published.") and first_epoch == agent.mcp.pins.login_epoch(
        "demo"
    )
    assert not agent.mcp.logout_pending("demo")
    assert len(peer.exchanges) == 1 and not decisions
    assert len([packet for packet in packets if packet["method"] == method]) == 2
    packets.clear()
    attempts.clear()
    decisions.clear()
    step_up = True
    result = invoke("mcp", "login", "demo", "--paste")
    if consent is None:
        assert not decisions and "Additional scopes" not in result.output
    else:
        assert len(decisions) == 1, result.output
        assert method in result.output and "Additional scopes  write" in result.output
    assert "issued-" not in result.output and not pending and not peer.applied
    assert result.exit_code == (0 if consent else 1)
    assert attempts == [("Bearer issued-1", "issued-1")] + (
        [("Bearer issued-2", "issued-1")] if consent else []
    )
    assert stored_grant() == ("issued-2" if consent else "issued-1")
    assert storage.login_epoch() == agent.mcp.pins.login_epoch("demo")
    assert (storage.login_epoch() != first_epoch) == bool(consent)
    assert not agent.mcp.logout_pending("demo")
    assert len(peer.exchanges) == (2 if consent else 1)
    sent = [p for p in packets if p["method"] == method]
    assert len(sent) == (2 if consent else 1)
    assert sent[0] == sent[-1] and agent.mcp.pins.count("demo") == 0
    assert agent.mcp.catalog_revision("demo") is None


@pytest.fixture
def configured(make_app, use_app):
    def open_agent(protocol="auto", **options):
        config = Config.model_validate(
            {
                "mcp": {
                    "servers": [
                        {
                            "name": "demo",
                            "transport": "http",
                            "url": "https://service.invalid/mcp",
                            "auth": "oauth",
                            "protocol": protocol,
                            **options,
                        }
                    ]
                }
            }
        )
        return use_app(make_app(config=config))

    return open_agent


def stored(agent):
    path = agent.mcp.auth_file("demo")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"tokens": {"access_token":"private-test-token", "token_type":"Bearer"}}')
    return path


@pytest.mark.parametrize("cached", [False, True])
def test_fixed_date_without_an_authorized_exchange_is_unverified(monkeypatch, configured, cached):
    from personal_agent.plugins import mcp_conn
    from test_v4_remote_http import Peer

    peer = Peer(False, 200)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    agent = configured("2026-07-28")
    if cached:
        stored(agent)
    result = invoke("mcp", "login", "demo", "--paste")
    assert result.exit_code == 1, result.output
    assert "not verified" in result.output and "private-" not in result.output
    assert not peer.requests and "signed in" not in result.output.lower()


@pytest.mark.parametrize("protocol", ["auto", "legacy"])
def test_public_handshake_is_not_an_authenticated_sign_in(monkeypatch, configured, protocol):
    import json

    import httpx2

    from personal_agent.plugins import mcp_conn
    from test_v4_remote_http import Peer

    class PublicPeer(Peer):
        async def response(self, request):
            if request.method == "POST":
                assert not request.headers.get("authorization")
                data = json.loads(request.content)
                if data["method"] == "server/discover":
                    self.requests.append(data["method"])
                    return httpx2.Response(
                        200,
                        json={
                            "id": data["id"],
                            "jsonrpc": "2.0",
                            "result": {
                                "resultType": "complete",
                                "ttlMs": 0,
                                "cacheScope": "private",
                                "supportedVersions": ["2026-07-28"],
                                "capabilities": {"tools": {}},
                            },
                        },
                    )
            return await super().response(request)

    peer = PublicPeer(False, 200)
    monkeypatch.setattr(mcp_conn, "create_mcp_http_client", peer.factory)
    agent = configured(protocol)
    result = invoke("mcp", "login", "demo", "--paste")
    assert result.exit_code == 1 and "not verified" in result.output
    assert peer.requests == (
        ["server/discover"] if protocol == "auto" else ["initialize", "notifications/initialized"]
    )
    assert not agent.mcp.signed_in("demo") and "Signed in" not in result.output


def test_logout_failure_remains_visible_after_reopening_until_real_cleanup(monkeypatch, configured):
    from pathlib import Path

    agent = configured()
    assert (
        invoke("mcp", "add", "demo", "--url", "https://service.invalid/mcp", "--oauth").exit_code
        == 0
    )
    before = agent.paths.config_file.read_bytes()
    path = stored(agent)
    remove = Path.unlink

    def blocked(self, *args, **kwargs):
        if self == path:
            raise PermissionError("private-filesystem-details")
        return remove(self, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", blocked)
        failed = invoke("mcp", "logout", "demo")
        assert failed.exit_code == 1 and path.exists()
        assert "not cleared" in failed.output and "pa mcp logout demo" in failed.output
        assert "private-" not in failed.output and "Forgot" not in failed.output
        reopened = configured()
        result = invoke("mcp", "list")
        summary = " ".join(result.output.split())
        assert "stored locally" in summary and "cleanup pending" in summary
        assert "private-" not in summary and reopened.mcp.signed_in("demo")

        async def should_not_connect(*args, **kwargs):
            pytest.fail("a failed logout must be retried first")

        patch.setattr(reopened.mcp, "_prove", should_not_connect)
        patch.setattr(reopened.mcp, "inspect", should_not_connect)
        for args in (("info", "demo"), ("login", "demo", "--paste"), ("remove", "demo", "--yes")):
            attempt = invoke("mcp", *args)
            assert attempt.exit_code == 1 and "pa mcp logout demo" in attempt.output
        assert path.exists() and agent.paths.config_file.read_bytes() == before

    assert invoke("mcp", "logout", "demo").exit_code == 0 and not path.exists()
    empty = invoke("mcp", "logout", "demo")
    assert empty.exit_code == 0 and "There was no sign-in" in empty.output
    assert invoke("mcp", "remove", "demo", "--yes").exit_code == 0


@pytest.mark.parametrize("missing", ["file", "database", "file_epoch", "different", "malformed"])
def test_an_interrupted_login_requires_cleanup_before_use_or_removal(
    monkeypatch, configured, missing
):
    import json

    agent = configured()
    added = invoke("mcp", "add", "demo", "--url", "https://service.invalid/mcp", "--oauth")
    assert added.exit_code == 0
    before = agent.paths.config_file.read_bytes()
    path = agent.mcp.auth_file("demo")
    if missing != "database":
        agent.mcp.pins.changed_login("demo", publish=True)
    if missing != "file":
        stored(agent)
        if missing != "file_epoch":
            data = json.loads(path.read_text())
            data["login_epoch"] = (
                "private-marker" if missing == "malformed" else "published." + "b" * 32
            )
            path.write_text(json.dumps(data))
    assert agent.mcp.logout_pending("demo")
    assert not agent.mcp.pins.login_epoch("demo").startswith("pending.")

    async def should_not_connect(*args, **kwargs):
        pytest.fail("a mismatched credential must be cleared first")

    monkeypatch.setattr(agent.mcp, "inspect", should_not_connect)
    monkeypatch.setattr(agent.mcp, "_prove", should_not_connect)
    listed = invoke("mcp", "list")
    assert listed.exit_code == 0 and "cleanup pending" in " ".join(listed.output.split())
    assert "private-" not in listed.output and "published." not in listed.output
    for args in (("info", "demo"), ("login", "demo", "--paste"), ("remove", "demo", "--yes")):
        result = invoke("mcp", *args)
        assert result.exit_code == 1 and "pa mcp logout demo" in result.output
        assert "private-" not in result.output and "published." not in result.output
    assert path.exists() == (missing != "file") and agent.paths.config_file.read_bytes() == before
    assert invoke("mcp", "logout", "demo").exit_code == 0
    assert not path.exists() and not agent.mcp.logout_pending("demo")
    assert invoke("mcp", "remove", "demo", "--yes").exit_code == 0
