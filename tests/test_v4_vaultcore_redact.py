"""The note precheck must agree with the full detector, including future rules."""

import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from personal_agent.security import redact as rules

# Generated strings only. Never log environment values, bindings, or real credentials.
_CASES = (
    ("private key", "-----" + "BEGIN EXAMPLE PRIVATE KEY" + "-----"),
    ("anthropic key", "sk-ant-" + "X" * 25),
    ("openai key", "sk-" + "z" * 20),
    ("github token", "ghp_" + "Z" * 30),
    ("slack token", "xoxb-" + "B" * 12),
    ("aws access key", "AKIA" + "N" * 16),
    ("google api key", "AIza" + "Y" * 35),
    ("stripe key", "rk_live_" + "l" * 20),
    ("telegram bot token", "\uff11" * 8 + ":" + "P" * 30),
    ("jwt", ".".join(("eyJ" + "a" * 10, "eyJ" + "b" * 10, "c" * 10))),
    ("bearer token", "BeArEr\u3000" + "Y" * 24),
    ("credential assignment", "API-KEY = " + "M" * 12),
)


@pytest.mark.parametrize(("kind", "token"), _CASES, ids=[item[0] for item in _CASES])
def test_required_literals_and_boundaries(kind, token):
    assert rules.find_secrets(token)[0].kind == kind
    for value in (
        token,
        token[:-1],
        token.swapcase(),
        "x" + token,
        "甲" + token,
        "!" + token + "？",
        token[:2] + "\u200b" + token[2:],
        token + "\n" + token,
    ):
        assert rules.contains_secret(value) is bool(rules.find_secrets(value))


def test_all_current_rules_and_overlaps():
    assert {kind for kind, _ in rules._SECRET_PATTERNS} == {kind for kind, _ in _CASES}
    for value in (
        "secret: " + _CASES[1][1],
        "\u017fecret\t=\n" + "z" * 13,
        "ASIA" + "8" * 16,
        "github_pat_" + "_" * 40,
        "9" * 11 + ":" + "y" * 30,
        "access_token:\t'" + "p" * 24,
        "a" * 65512 + " weekly reports",
        "简体与繁體，無第三方服務。",
    ):
        assert rules.contains_secret(value) is bool(rules.find_secrets(value))


def test_same_name_different_flags_new_pattern_all_fall_back(monkeypatch):
    _, reviewed = next(item for item in rules._SECRET_PATTERNS if item[0] == "aws access key")
    for name, pattern, text in (
        ("new rule", re.compile("fictional"), "fictional"),
        ("private key", re.compile("simulated"), "simulated"),
        ("aws access key", re.compile(reviewed.pattern, re.IGNORECASE), "akia" + "n" * 16),
    ):
        monkeypatch.setattr(rules, "_SECRET_PATTERNS", [(name, pattern)])
        assert rules.contains_secret(text) is bool(rules.find_secrets(text)) is True


@given(st.text(max_size=50), st.sampled_from(_CASES), st.text(max_size=50))
def test_arbitrary_unicode_and_adjacent_characters(left, case, right):
    for text in (left + case[1] + right, left + right):
        assert rules.contains_secret(text) is bool(rules.find_secrets(text))
