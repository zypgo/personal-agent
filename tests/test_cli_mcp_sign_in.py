"""The command line for the ways a server can let the agent in beyond the browser: pasting the
address back (a machine with no browser), an agent that signs in as itself, and the client details
a provider hands out.

The sign-in itself is covered against a real provider elsewhere; here is what `pa mcp login`,
`pa mcp add`, `pa mcp list` and `pa mcp info` say and write for these ways.

超出浏览器之外、服务器让 agent 进来的几种方式的命令行：把地址贴回来（没有浏览器的机器）、以自己的身份登录
的 agent，以及提供方发下来的客户端信息。

登录本身对着真实的提供方在别处测过；这里是 `pa mcp login`、`pa mcp add`、`pa mcp list` 和 `pa mcp info`
对这几种方式说什么、写什么。
"""

from __future__ import annotations

import httpx2
import pytest

from helpers import invoke, within
from oauth_flow import server_on_a_thread
from oauth_server import MachineAuthority, free_port, serving_machine
from personal_agent.commands import mcp as mcp_commands
from personal_agent.config import Config, load_config
from personal_agent.plugins import mcp_auth


def flat(output: str) -> str:
    return " ".join(output.split())


@pytest.fixture
def wire(make_app, use_app):
    def go(entry: dict, port: int = 33418, **mcp):
        cfg = Config.model_validate({"mcp": {"oauth_port": port, "servers": [entry], **mcp}})
        return use_app(make_app(config=cfg))

    return go


def cloud(url: str, **extra) -> dict:
    return {
        "name": "cloud",
        "transport": "http",
        "url": url,
        "auth": "oauth",
        "pin": "auto",
        "read_only": ["whoami"],
        **extra,
    }


def by_itself(served, **extra) -> dict:
    entry = cloud(
        served.url,
        auth="client_credentials",
        oauth_client_id=served.machine.client_id,
        oauth_issuer=served.machine.issuer,
        oauth_client_secret_env="AGENT_SECRET",
    )
    entry.update(extra)
    return entry


@pytest.fixture
def printed(monkeypatch) -> list[str]:
    """Everything the command says, one entry per line.

    命令说的每一句，一句一条。
    """
    lines: list[str] = []
    real_say = mcp_commands.say

    def spy(text="", *args, **kwargs):
        lines.append(str(text))
        return real_say(text, *args, **kwargs)

    monkeypatch.setattr(mcp_commands, "say", spy)
    return lines


# ---- a machine with no browser: the address is pasted back -------------------------------------------
# ---- 没有浏览器的机器：把地址贴回来 ----
def test_pasting_the_address_back_signs_in_on_a_machine_with_no_browser(wire, printed, monkeypatch):
    from oauth_server import serving

    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", lambda *a, **k: opened.append("opened") or True)

    def the_owner_pastes(stop) -> str:
        # The owner opens the printed address wherever they are, and copies where the browser ended.
        # 主人在自己所在的任何地方打开打印出来的地址，把浏览器最后到的地方复制下来。
        address = next(
            line.strip()
            for line in printed
            if line.strip().startswith("http://127.0.0.1") and "/authorize?" in line
        )
        with httpx2.Client() as http:
            return http.get(address, follow_redirects=False).headers["location"]

    monkeypatch.setattr(mcp_auth, "read_line", the_owner_pastes)
    with server_on_a_thread(serving) as served:
        app = wire(cloud(served.url), free_port())
        with within(60):
            result = invoke("mcp", "login", "cloud", "--paste")
        out = flat(result.output)

        assert result.exit_code == 0, result.output
        assert opened == []  # the machine has no browser to open
        assert "Open this address in a browser, on any machine" in out
        assert "paste it here, then Enter" in out
        assert "Waiting for you to finish in the browser" not in out  # nothing is listening
        assert "Signed in to cloud" in out and app.mcp.signed_in("cloud")


def test_a_pasted_address_that_is_not_the_answer_is_explained_not_a_crash(wire, monkeypatch):
    from oauth_server import serving

    monkeypatch.setattr(mcp_auth, "read_line", lambda stop: "this is not an address")
    with server_on_a_thread(serving) as served:
        app = wire(cloud(served.url), free_port())
        with within(60):
            result = invoke("mcp", "login", "cloud", "--paste")
        out = flat(result.output)

        assert result.exit_code == 1
        assert "Could not sign in:" in out
        assert not app.mcp.signed_in("cloud")


# ---- an agent that signs in as itself ----------------------------------------------------------------
# ---- 以自己的身份登录的 agent ----
def test_login_of_an_agent_that_signs_in_as_itself_only_checks_its_credentials(wire, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    with server_on_a_thread(lambda: serving_machine(machine)) as served:
        wire(by_itself(served), free_port())
        with within(60):
            result = invoke("mcp", "login", "cloud")
        out = flat(result.output)

        assert result.exit_code == 0, result.output
        assert "Checking the credentials cloud signs in with" in out
        assert "Connected to cloud" in out and "with its own credentials" in out
        assert "Open this address" not in out  # no one is asked to do anything
        assert machine.proofs == ["client_secret_basic"]


def test_credentials_the_provider_does_not_know_are_reported_with_the_cause(wire, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", "not-the-clients-secret")
    with server_on_a_thread(lambda: serving_machine(machine)) as served:
        wire(by_itself(served), free_port())
        with within(60):
            result = invoke("mcp", "login", "cloud")
        out = flat(result.output)

        assert result.exit_code == 1
        assert "Could not sign in:" in out
        assert "not-the-clients-secret" not in out  # a secret is never written back


@pytest.mark.parametrize("flag", ["--paste", "--no-browser"])
def test_an_agent_that_signs_in_as_itself_has_no_browser_to_use_or_address_to_paste(wire, flag):
    machine = MachineAuthority()
    machine.issuer = "https://auth.example.com"
    wire(
        cloud(
            "https://cloud.example.com/mcp",
            auth="client_credentials",
            oauth_client_id="agent-1",
            oauth_issuer="https://auth.example.com",
            oauth_client_secret_env="AGENT_SECRET",
        )
    )
    result = invoke("mcp", "login", "cloud", flag)
    assert result.exit_code == 1
    assert "signs in as itself: there is no browser and nothing to paste" in flat(result.output)


def test_the_list_says_that_the_agent_signs_in_as_itself_and_asks_nothing_of_the_owner(wire):
    wire(
        cloud(
            "https://cloud.example.com/mcp",
            auth="client_credentials",
            oauth_client_id="agent-1",
            oauth_issuer="https://auth.example.com",
            oauth_client_secret_env="AGENT_SECRET",
        )
    )
    listing = flat(invoke("mcp", "list").output)
    assert "as itself" in listing and "pa mcp login" not in listing  # nothing to sign in to


def test_the_info_of_a_connected_agent_says_it_signs_in_as_itself(wire, monkeypatch):
    machine = MachineAuthority()
    monkeypatch.setenv("AGENT_SECRET", machine.secret)
    with server_on_a_thread(lambda: serving_machine(machine)) as served:
        wire(by_itself(served), free_port())
        with within(60):
            info = flat(invoke("mcp", "info", "cloud").output)
    assert "as itself, with its own credentials" in info


def test_the_info_of_an_agent_whose_secret_is_missing_says_where_to_put_it(wire, monkeypatch):
    monkeypatch.delenv("AGENT_SECRET", raising=False)
    wire(
        cloud(
            "https://cloud.example.com/mcp",
            auth="client_credentials",
            oauth_client_id="agent-1",
            oauth_issuer="https://auth.example.com",
            oauth_client_secret_env="AGENT_SECRET",
        )
    )
    result = invoke("mcp", "info", "cloud")
    out = flat(result.output)
    assert result.exit_code == 1 and "AGENT_SECRET is not set (put it in" in out


# ---- adding ------------------------------------------------------------------------------------------
# ---- 添加 ----
def test_adding_an_agent_that_signs_in_as_itself_writes_it_and_names_the_variable_to_fill(wire):
    app = wire(cloud("https://x.example.com/mcp"))  # any wiring; add edits the file
    result = invoke(
        "mcp",
        "add",
        "robot",
        "--url",
        "https://robot.example.com/mcp",
        "--client-credentials",
        "--oauth-client-id",
        "agent-1",
        "--oauth-issuer",
        "https://auth.example.com",
        "--oauth-secret-env",
        "ROBOT_SECRET",
        "--oauth-auth-method",
        "client_secret_post",
        "--scope",
        "mcp",
    )
    out = flat(result.output)
    assert result.exit_code == 0, result.output

    saved = {s.name: s for s in load_config(app.paths).mcp.servers}["robot"]
    assert saved.auth == "client_credentials"
    assert (saved.oauth_client_id, saved.oauth_issuer) == ("agent-1", "https://auth.example.com")
    assert (saved.oauth_client_secret_env, saved.oauth_auth_method) == (
        "ROBOT_SECRET",
        "client_secret_post",
    )
    assert saved.oauth_scopes == ["mcp"]
    assert "It reads ROBOT_SECRET from" in out and "put the value(s) there" in out
    assert "Next: `pa mcp login robot` checks that its credentials are accepted." in out
    # The value itself is never asked for, so it cannot be written to the file.
    # 值本身从不被问到，所以不可能被写进文件。
    assert "ROBOT_SECRET" in app.paths.config_file.read_text(encoding="utf-8")


def test_adding_a_service_with_a_client_secret_from_the_provider(wire):
    app = wire(cloud("https://x.example.com/mcp"))
    result = invoke(
        "mcp",
        "add",
        "crm",
        "--url",
        "https://crm.example.com/mcp",
        "--oauth",
        "--oauth-client-id",
        "owner-app",
        "--oauth-secret-env",
        "CRM_SECRET",
        "--oauth-issuer",
        "https://login.example.com",
    )
    assert result.exit_code == 0, result.output
    saved = {s.name: s for s in load_config(app.paths).mcp.servers}["crm"]
    assert saved.auth == "oauth" and saved.oauth_client_secret_env == "CRM_SECRET"
    assert "Next: `pa mcp login crm` signs you in." in flat(result.output)


def test_a_service_cannot_be_both_a_person_s_and_an_agent_s_sign_in(wire):
    app = wire(cloud("https://x.example.com/mcp"))
    result = invoke(
        "mcp", "add", "x", "--url", "https://y.example.com/mcp", "--oauth", "--client-credentials"
    )
    assert result.exit_code == 2 and "not both" in flat(result.output)
    assert [s.name for s in load_config(app.paths).mcp.servers] == []


@pytest.mark.parametrize(
    "option",
    [
        ("--oauth-secret-env", "X_SECRET"),
        ("--oauth-key-env", "X_KEY"),
        ("--oauth-issuer", "https://auth.example.com"),
        ("--oauth-auth-method", "client_secret_post"),
    ],
)
def test_client_details_without_a_sign_in_are_a_usage_error_and_change_nothing(wire, option):
    app = wire(cloud("https://x.example.com/mcp"))
    result = invoke("mcp", "add", "x", "--url", "https://y.example.com/mcp", *option)
    assert result.exit_code == 2 and "need --oauth or --client-credentials" in flat(result.output)
    assert not [s for s in load_config(app.paths).mcp.servers if s.name == "x"]


def test_an_agent_that_signs_in_as_itself_must_say_whom_it_is_and_where_it_proves_it(wire):
    app = wire(cloud("https://x.example.com/mcp"))
    result = invoke(
        "mcp",
        "add",
        "robot",
        "--url",
        "https://robot.example.com/mcp",
        "--client-credentials",
        "--oauth-client-id",
        "agent-1",
        "--oauth-secret-env",
        "ROBOT_SECRET",
    )
    out = flat(result.output)
    assert result.exit_code == 1 and "Not added:" in out
    assert "oauth_issuer" in out  # the secret would go to a guess, so the way out is named
    assert not [s for s in load_config(app.paths).mcp.servers if s.name == "robot"]


def test_a_secret_typed_where_a_variable_name_belongs_is_refused_and_never_echoed(wire):
    wire(cloud("https://x.example.com/mcp"))
    typed = "sk-live-" + "9f8e7d6c5b4a39281706f5e4d3c2b1a0"  # built in two parts, as in the tests
    result = invoke(
        "mcp",
        "add",
        "robot",
        "--url",
        "https://robot.example.com/mcp",
        "--client-credentials",
        "--oauth-client-id",
        "agent-1",
        "--oauth-issuer",
        "https://auth.example.com",
        "--oauth-secret-env",
        typed,
    )
    assert result.exit_code == 1 and "Not added:" in flat(result.output)
    assert typed not in result.output and typed[:12] not in result.output
