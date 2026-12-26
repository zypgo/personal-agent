"""What `pa doctor` says about the new ways of signing in: an agent that signs in as itself, and the
address where the agent describes itself to a provider.

`pa doctor` 对新的登录方式怎么说：以自己身份登录的 agent，以及 agent 向提供方介绍自己的那个地址。
"""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from personal_agent.doctor import capability_checks
from personal_agent.plugins.mcp_auth import CLIENT_METADATA_PATH

AGENT = """
[[mcp.servers]]
name = "cloud"
transport = "http"
url = "https://cloud.example.com/mcp"
pin = "auto"
auth = "client_credentials"
oauth_client_id = "agent-1"
oauth_issuer = "https://auth.example.com"
{credential}
"""

SECRET = 'oauth_client_secret_env = "AGENT_SECRET"'
KEY = 'oauth_private_key_env = "AGENT_KEY"'


@pytest.fixture
def checks(make_app, use_app):
    app = use_app(make_app())

    def go(toml: str):
        app.paths.config_file.write_text(toml, encoding="utf-8")
        return {c.name: c for c in capability_checks(app.paths)}

    return go


def a_private_key() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


# ---- an agent that signs in as itself ----------------------------------------------------------------
# ---- 以自己的身份登录的 agent ----
def test_an_agent_with_its_secret_in_place_is_well_and_needs_no_one_to_sign_in(checks, monkeypatch):
    monkeypatch.setenv("AGENT_SECRET", "something")
    found = checks(AGENT.format(credential=SECRET))["mcp cloud"]
    assert (
        found.status == "ok"
        and found.detail
        == "http; automatic tool review configured; client credentials configured; connection not probed"
    )


def test_an_agent_whose_secret_is_missing_is_told_which_variable_to_fill(checks, monkeypatch):
    monkeypatch.delenv("AGENT_SECRET", raising=False)
    found = checks(AGENT.format(credential=SECRET))["mcp cloud"]
    assert found.status == "warn" and "AGENT_SECRET is not set" in found.detail
    assert "AGENT_SECRET=" in found.fix


def test_a_private_key_cut_short_is_found_out_by_the_doctor(checks, monkeypatch):
    # What an env file with real line breaks leaves of a key: its first line.
    # 一个带着真实换行的 env 文件，留给密钥的东西：它的第一行。
    monkeypatch.setenv("AGENT_KEY", a_private_key().splitlines()[0])
    found = checks(AGENT.format(credential=KEY))["mcp cloud"]
    assert found.status == "warn" and "AGENT_KEY" in found.detail
    assert "\\n" in found.fix


def test_a_private_key_written_with_escaped_line_breaks_is_accepted(checks, monkeypatch):
    monkeypatch.setenv("AGENT_KEY", a_private_key().replace("\n", "\\n"))
    found = checks(AGENT.format(credential=KEY))["mcp cloud"]
    assert found.status == "ok" and found.detail.endswith(
        "client credentials configured; connection not probed"
    )


def test_a_key_is_never_written_into_what_the_doctor_says(checks, monkeypatch):
    key = a_private_key()
    monkeypatch.setenv("AGENT_KEY", "\n".join(key.splitlines()[:3]))  # a damaged key
    found = checks(AGENT.format(credential=KEY))["mcp cloud"]
    assert found.status == "warn"
    body = key.splitlines()[1]
    assert body not in found.detail and body not in found.fix


# ---- the agent's description of itself ----------------------------------------------------------------
# ---- agent 对自己的介绍 ----
SERVER = """
[[mcp.servers]]
name = "cloud"
transport = "http"
url = "https://cloud.example.com/mcp"
pin = "auto"
"""
WHERE = "https://agent.example.com"


def test_nothing_is_said_about_a_client_id_nobody_asked_for(checks):
    assert "mcp client id" not in checks(SERVER)


def test_a_client_id_with_no_public_address_to_serve_it_from_is_a_warning(checks):
    toml = SERVER + f'\n[mcp]\nclient_metadata_url = "{WHERE}{CLIENT_METADATA_PATH}"\n'
    found = checks(toml)["mcp client id"]
    assert found.status == "warn" and "public_url" in found.detail
    assert "public_url" in found.fix


def test_a_client_id_that_the_web_page_serves_is_well(checks):
    toml = (
        SERVER
        + f'\n[mcp]\nclient_metadata_url = "{WHERE}{CLIENT_METADATA_PATH}"\n'
        + f'\n[web]\npublic_url = "{WHERE}"\n'
    )
    found = checks(toml)["mcp client id"]
    assert found.status == "ok" and f"{WHERE}{CLIENT_METADATA_PATH}" in found.detail


def test_a_client_id_at_another_address_than_the_one_served_says_which_is_right(checks):
    toml = (
        SERVER
        + '\n[mcp]\nclient_metadata_url = "https://elsewhere.example.com/agent.json"\n'
        + f'\n[web]\npublic_url = "{WHERE}"\n'
    )
    found = checks(toml)["mcp client id"]
    assert found.status == "warn"
    assert f"{WHERE}{CLIENT_METADATA_PATH}" in found.detail
    assert f"{WHERE}{CLIENT_METADATA_PATH}" in found.fix
