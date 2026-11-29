"""The config.toml that `pa init` writes is documentation: its examples must be valid.

`pa init` 写下的 config.toml 就是文档：它里面的示例必须有效。
"""

from __future__ import annotations

import re
import tomllib

from personal_agent.config import DEFAULT_CONFIG_TOML, Config

EXAMPLE = re.compile(r"^# ?((?:\[{1,2}[A-Za-z_.]+\]{1,2})|(?:[a-z_]+ = .*))$")


def uncommented(toml: str) -> str:
    """Turn every commented-out table header or assignment into a live one.

    把每一个被注释掉的表头或赋值，都变成生效的。
    """
    return "\n".join(
        m.group(1) if (m := EXAMPLE.match(line)) else line for line in toml.splitlines()
    )


def test_the_default_file_is_valid_as_it_is():
    assert Config.model_validate(tomllib.loads(DEFAULT_CONFIG_TOML)) == Config()


def test_every_commented_example_is_valid_when_switched_on():
    live = uncommented(DEFAULT_CONFIG_TOML)
    # 这些示例真的被打开了
    assert live != DEFAULT_CONFIG_TOML  # the examples were really switched on
    config = Config.model_validate(tomllib.loads(live))
    assert config.policy.allow_when_tainted and config.net.allow_private and config.secrets
    assert [s.name for s in config.mcp.servers] == ["filesystem", "docs", "tracker", "service"]
    tracker = config.mcp.servers[2]
    assert tracker.auth == "oauth" and tracker.elicitation == "ask" and tracker.sampling == "off"
    service = config.mcp.servers[3]
    assert service.auth == "client_credentials" and service.oauth_client_secret_env
    assert service.oauth_issuer and service.oauth_client_id
    assert config.mcp.client_metadata_url and config.mcp.client_metadata_url.startswith("https://")
    assert config.obsidian.enabled and config.obsidian.read_only == ["Archive"]
    assert config.obsidian.vault and config.obsidian.write == "ask" and not config.obsidian.launch
