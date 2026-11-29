"""The settings of an MCP server's sign-in, as the owner writes them in config.toml: which belong
together, and which are refused because they would send a secret somewhere it was not meant to go.

主人在 config.toml 里写的、一个 MCP 服务器的登录设置：哪些要搭配着写，哪些会被拒绝，因为它们会把一个
密钥发到不该去的地方。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from personal_agent.config import (
    Config,
    ConfigError,
    McpConfig,
    McpServerConfig,
    load_config,
)
from personal_agent.paths import Paths

URL = "https://mcp.example.com/mcp"
ISSUER = "https://auth.example.com"


def server(**extra) -> dict:
    return {"name": "a", "transport": "http", "url": URL, **extra}


def machine(**extra) -> dict:
    """An agent that signs in as itself with a secret; `extra` overrides or adds settings."""
    return {
        **server(
            auth="client_credentials",
            oauth_client_id="agent-1",
            oauth_issuer=ISSUER,
            oauth_client_secret_env="AGENT_SECRET",
        ),
        **extra,
    }


# ---- what is accepted ---------------------------------------------------------------------------
# ---- 接受什么 ----
@pytest.mark.parametrize(
    "entry",
    [
        server(auth="oauth"),
        server(auth="oauth", oauth_issuer=ISSUER),
        server(auth="oauth", oauth_client_id="mine"),
        server(
            auth="oauth",
            oauth_client_id="mine",
            oauth_client_secret_env="MINE_SECRET",
            oauth_issuer=ISSUER,
        ),
        server(
            auth="oauth",
            oauth_client_id="mine",
            oauth_client_secret_env="MINE_SECRET",
            oauth_issuer=ISSUER,
            oauth_auth_method="client_secret_post",
        ),
        machine(),
        machine(oauth_auth_method="client_secret_post", oauth_scopes=["mcp"]),
        server(
            auth="client_credentials",
            oauth_client_id="agent-1",
            oauth_issuer="http://127.0.0.1:9000",  # plain http is for this machine only
            oauth_private_key_env="AGENT_KEY",
        ),
    ],
)
def test_the_sign_in_settings_that_belong_together_are_accepted(entry):
    assert McpServerConfig.model_validate(entry).name == "a"


def test_the_environment_variables_a_sign_in_reads_are_among_the_ones_the_server_refers_to():
    secret = McpServerConfig.model_validate(machine(headers={"X-Team": "${TEAM}"}))
    key = McpServerConfig.model_validate(
        server(
            auth="client_credentials",
            oauth_client_id="agent-1",
            oauth_issuer=ISSUER,
            oauth_private_key_env="AGENT_KEY",
        )
    )
    # The doctor, the redaction of secrets and the agent's own environment check all use this list.
    # 医生命令、密钥的脱敏、agent 自己的环境检查，都用这份清单。
    assert secret.referenced_env() == ["TEAM", "AGENT_SECRET"]
    assert key.referenced_env() == ["AGENT_KEY"]


# ---- what is refused ------------------------------------------------------------------------------
# ---- 拒绝什么 ----
@pytest.mark.parametrize(
    ("entry", "why"),
    [
        # a secret goes to the server that issued it, and the config says which that is
        (
            server(auth="oauth", oauth_client_id="mine", oauth_client_secret_env="S"),
            "named in `oauth_issuer`|name it in `oauth_issuer`",
        ),
        (
            server(auth="oauth", oauth_client_secret_env="S", oauth_issuer=ISSUER),
            "needs the `oauth_client_id` it belongs to",
        ),
        (
            server(auth="oauth", oauth_private_key_env="K"),
            'is for `auth = "client_credentials"`',
        ),
        (
            server(auth="oauth", oauth_client_id="mine", oauth_auth_method="client_secret_post"),
            "how a secret is presented",
        ),
        # an agent that signs in as itself
        (server(auth="client_credentials"), "needs an `oauth_client_id`"),
        (
            server(auth="client_credentials", oauth_client_id="agent-1"),
            "name that server in `oauth_issuer`",
        ),
        (
            server(auth="client_credentials", oauth_client_id="agent-1", oauth_issuer=ISSUER),
            "needs one of `oauth_client_secret_env` or `oauth_private_key_env`",
        ),
        (
            machine(oauth_private_key_env="AGENT_KEY"),
            "needs one of `oauth_client_secret_env` or `oauth_private_key_env`",
        ),
        (
            machine(headers={"Authorization": "Bearer ${T}"}),
            "fight over the same header",
        ),
        (
            {"name": "a", "command": "x", "auth": "client_credentials"},
            "signing in",
        ),
        # the names of variables, never the secret itself
        (machine(oauth_client_secret_env="not a name"), "not an environment variable name"),
        (
            server(
                auth="client_credentials",
                oauth_client_id="a",
                oauth_issuer=ISSUER,
                oauth_private_key_env="-----BEGIN PRIVATE KEY-----",
            ),
            "not an environment variable name",
        ),
        # the issuer
        (machine(oauth_issuer="http://auth.example.com"), "must be https"),
        (machine(oauth_issuer="ftp://auth.example.com"), "authorization server's address"),
        (machine(oauth_issuer="https://auth.example.com?x=1"), "authorization server's address"),
        (machine(oauth_issuer="https://u:p@auth.example.com"), "authorization server's address"),
        (machine(oauth_issuer="auth.example.com"), "authorization server's address"),
        (machine(oauth_auth_method="private_key_jwt"), "Input should be"),
        # nothing about signing in without a sign-in
        (server(oauth_client_secret_env="S"), "only matter with"),
        (server(oauth_issuer=ISSUER), "only matter with"),
        (server(oauth_private_key_env="K"), "only matter with"),
        (server(oauth_auth_method="client_secret_basic"), "only matter with"),
    ],
)
def test_sign_in_settings_that_would_send_a_secret_astray_or_cannot_work_say_why(entry, why):
    with pytest.raises(ValidationError, match=why):
        McpServerConfig.model_validate(entry)


@pytest.mark.parametrize("setting", ["oauth_client_secret_env", "oauth_private_key_env"])
def test_a_secret_pasted_into_the_wrong_setting_is_not_repeated_by_the_error(home, setting):
    paths = Paths.resolve(home)
    paths.ensure()
    pasted = "sk-live-" + "x7Q2" * 8
    paths.config_file.write_text(
        "[[mcp.servers]]\n"
        'name = "a"\ntransport = "http"\n'
        f'url = "{URL}"\n'
        'auth = "client_credentials"\noauth_client_id = "agent-1"\n'
        f'oauth_issuer = "{ISSUER}"\n'
        f'{setting} = "{pasted}"\n'
    )
    with pytest.raises(ConfigError) as caught:
        load_config(paths)
    said = str(caught.value)
    assert setting in said and "not an environment variable name" in said
    # What was typed is likely the secret itself: it must not reach a terminal or a log.
    # 输入的内容很可能就是密钥本身：它不能出现在终端或日志里。
    assert pasted not in said and pasted[:12] not in said


# ---- the address of the agent's own description of itself ---------------------------------------------
# ---- agent 对自己的那份描述所在的地址 ----
@pytest.mark.parametrize(
    "value",
    [
        "https://agent.example.com/oauth/client-metadata.json",
        "https://agent.example.com:8443/client.json",
        "  https://agent.example.com/a  ",
    ],
)
def test_the_address_of_the_client_id_document_is_an_https_file_on_a_public_host(value):
    assert McpConfig.model_validate({"client_metadata_url": value}).client_metadata_url == (
        value.strip()
    )


@pytest.mark.parametrize("value", [None, "", "   "])
def test_no_client_id_document_is_the_default(value):
    assert McpConfig.model_validate({"client_metadata_url": value}).client_metadata_url is None
    assert Config().mcp.client_metadata_url is None


@pytest.mark.parametrize(
    "value",
    [
        "http://agent.example.com/client.json",  # a provider will not fetch plain http
        "https://agent.example.com",  # the address of a file, not of a site
        "https://agent.example.com/",
        "https://localhost/client.json",  # a provider cannot reach this machine
        "https://127.0.0.1/client.json",
        "https://[::1]/client.json",
        "https://agent.example.com/c.json?x=1",
        "https://agent.example.com/c.json#frag",
        "https://user:pw@agent.example.com/c.json",
        "agent.example.com/c.json",
    ],
)
def test_an_address_a_provider_could_not_or_should_not_fetch_is_refused(value):
    with pytest.raises(ValidationError, match="https address of a file"):
        McpConfig.model_validate({"client_metadata_url": value})
