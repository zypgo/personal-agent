"""What `pa doctor` says about how requests are laid out for the prompt cache.

`pa doctor` 对请求怎么为提示词缓存排布，说了什么。
"""

from __future__ import annotations

import pytest

from personal_agent.config import Config, ModelConfig
from personal_agent.doctor import _cache_check, static_checks


def detail(**model) -> str:
    check = _cache_check(Config(model=ModelConfig(**model)))
    assert check.name == "prompt cache" and check.status == "ok"
    return check.detail


def test_the_default_is_layered_for_the_default_model_on_openai(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert detail() == "layered: rules kept 12h, notes 30m (gpt-6.1-sol)"


def test_the_lifetime_of_the_rules_is_the_configured_one(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert "rules kept 30m" in detail(cache_ttl="30m")


@pytest.mark.parametrize(
    ("model", "why"),
    [
        ({"main": "gpt-5.5"}, "gpt-5.5 does not take cache breakpoints"),
        ({"cache_layout": "classic"}, "set in config.toml"),
        ({"api": "chat_completions"}, "the chat completions API has no cache breakpoints"),
        ({"base_url": "http://localhost:1234/v1"}, "not OpenAI's own endpoint"),
    ],
)
def test_the_reason_for_one_block_of_instructions_is_given(monkeypatch, model, why):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert detail(**model) == f"one block of instructions ({why})"


def test_a_layout_forced_in_the_config_is_taken_at_the_owners_word(monkeypatch):
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    text = detail(cache_layout="layered", base_url="http://localhost:1234/v1")
    assert text.startswith("layered, as set in config.toml")
    assert "prompt_cache_breakpoint" in text


def test_an_environment_endpoint_that_is_not_openai_counts_too(monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://localhost:1234/v1")
    assert "not OpenAI's own endpoint" in detail()


def test_the_check_is_part_of_the_static_checks(paths):
    names = [c.name for c in static_checks(paths)]
    assert "prompt cache" in names
    assert names.index("prompt cache") > names.index("main model")
