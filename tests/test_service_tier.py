"""Fast mode: asked for only where somebody is waiting, paid for at twice the price, and written down.

Fast mode answers sooner and costs two times as much on every token, so the harness asks for it only
for the runs the owner waits on, and only from OpenAI's own endpoint. These tests follow the setting
from the configuration to the request, to the ledger and to `pa cache report`.

Fast 模式回答得更快，每个 token 的价钱是两倍，所以运行框架只对主人在等的运行要它，而且只向 OpenAI 自己
的端点要。这些测试跟着这个设置，从配置走到请求、走到账本、走到 `pa cache report`。
"""

from __future__ import annotations

import json

import pytest
from agents.testing import ModelStep, ScriptedModel, assistant_message

from helpers import invoke, owner_message, timer, usage, webhook
from personal_agent.config import Config, ModelConfig
from personal_agent.core.cachereport import build_report
from personal_agent.harness.models import model_settings, wire_service_tier
from personal_agent.harness.pricing import cost_usd, tier_multiplier, uncached_cost_usd
from tooling import drain


class OpenAILike(ScriptedModel):
    """What the real Responses model says about itself when it talks to OpenAI."""

    def _supports_default_prompt_cache_key(self) -> bool:
        return True


def sent(model: ScriptedModel, call: int = 0) -> dict:
    return model.calls[call].model_settings.extra_args or {}


def ledger(app) -> list[dict]:
    return [dict(r) for r in app.db.query("SELECT * FROM usage_events ORDER BY id")]


# ---- the setting ----------------------------------------------------------------------------
# ---- 设置 ----
def test_the_default_is_fast_mode_on_the_main_model():
    cfg = ModelConfig()
    assert cfg.main == "gpt-6.2-sol" and cfg.reasoning_effort == "high"
    assert cfg.service_tier == "fast"
    # the side jobs are not the owner's wait: they stay on the small model
    assert cfg.fast == "gpt-6-luna"


@pytest.mark.parametrize(
    ("configured", "wire"),
    [
        ("fast", "priority"),
        ("priority", "priority"),
        ("default", None),
        (None, None),
    ],
)
def test_fast_and_priority_are_sent_as_the_name_every_gateway_knows(configured, wire):
    assert wire_service_tier(configured) == wire


def test_a_tier_that_does_not_exist_is_refused_when_the_config_is_read():
    with pytest.raises(ValueError, match="service_tier"):
        ModelConfig(service_tier="turbo")


def test_the_tier_is_added_to_the_request_beside_the_cache_key():
    settings = model_settings(
        ModelConfig(), cache_key="personal-agent:full", service_tier="priority"
    )
    assert settings.extra_args == {
        "prompt_cache_key": "personal-agent:full",
        "service_tier": "priority",
    }
    # without one nothing is added, so the project's own setting applies
    assert model_settings(ModelConfig(), cache_key="k").extra_args == {"prompt_cache_key": "k"}


# ---- the price ------------------------------------------------------------------------------
# ---- 价钱 ----
@pytest.mark.parametrize(
    ("tier", "times"),
    [("fast", 2.0), ("priority", 2.0), ("default", 1.0), ("", 1.0), (None, 1.0)],
)
def test_fast_costs_two_times_and_everything_else_one(tier, times):
    assert tier_multiplier(tier) == times


def test_every_kind_of_token_is_charged_twice_in_fast_mode():
    kinds = {
        "input_tokens": 10_000,
        "output_tokens": 500,
        "cached_tokens": 6_000,
        "cache_write_tokens": 2_000,
        "cache_write_12h_tokens": 1_000,
    }
    standard = cost_usd("gpt-6.2-sol", **kinds)
    assert cost_usd("gpt-6.2-sol", **kinds, service_tier="priority") == pytest.approx(standard * 2)
    assert cost_usd("gpt-6.2-sol", **kinds, service_tier="default") == pytest.approx(standard)


def test_the_cost_without_a_cache_is_at_the_same_tier_as_the_real_one():
    """So the saving is a real saving: both sides of the subtraction are in the same currency.

    这样“省下的”才是真省下的：减法的两边是同一种货币。
    """
    plain = uncached_cost_usd("gpt-6.2-sol", input_tokens=10_000, output_tokens=500)
    fast = uncached_cost_usd(
        "gpt-6.2-sol", input_tokens=10_000, output_tokens=500, service_tier="priority"
    )
    assert fast == pytest.approx(plain * 2)


# ---- who gets it ----------------------------------------------------------------------------
# ---- 谁会得到它 ----
async def test_a_conversation_the_owner_waits_on_asks_for_fast_mode(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    app = make_app(model)
    app.inbox.add(owner_message("hello"))
    await drain(app)
    assert sent(model)["service_tier"] == "priority"


def test_the_tier_follows_the_kind_of_run_and_not_who_happens_to_be_waiting(make_app):
    """One kind of run stays on one tier, because a prefix cached on one is invisible to the other.
    An answer to an approval card is not an owner message, yet it belongs to the same conversation.

    同一类运行固定在一档，因为在一档上缓存的前缀，另一档看不见。对批准卡片的回答不是主人的消息，
    但它属于同一段对话。
    """
    from types import SimpleNamespace

    from personal_agent.harness.runner import Harness

    harness = Harness(make_app(OpenAILike([])))
    for profile, wanted in (
        ("full", "priority"),
        ("scheduled", None),
        ("untrusted", None),
        ("dream", None),
    ):
        for interactive in (True, False):
            ctx = SimpleNamespace(profile=profile, origin=SimpleNamespace(interactive=interactive))
            assert harness._service_tier(ctx, OpenAILike([])) == wanted, (profile, interactive)
    other = SimpleNamespace(profile="full", origin=SimpleNamespace(interactive=True))
    assert harness._service_tier(other, ScriptedModel([])) is None


async def test_a_timer_and_an_outside_event_run_at_the_standard_price(make_app):
    model = OpenAILike([[assistant_message("a")], [assistant_message("b")]])
    app = make_app(model)
    app.inbox.add(timer("tea", "make tea"))
    app.inbox.add(webhook("github", {"action": "opened"}))
    await drain(app)
    assert "service_tier" not in sent(model, 0) and "service_tier" not in sent(model, 1)
    # they keep their own cache keys, which is how the two were told apart above
    assert sent(model, 0)["prompt_cache_key"] != sent(model, 1)["prompt_cache_key"]


async def test_the_owner_can_turn_it_off(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    app = make_app(model, config=Config(model=ModelConfig(service_tier="default")))
    app.inbox.add(owner_message("hello"))
    await drain(app)
    assert "service_tier" not in sent(model)


async def test_another_providers_endpoint_never_sees_the_parameter(make_app):
    model = ScriptedModel([[assistant_message("hi")]])
    app = make_app(model)
    app.inbox.add(owner_message("hello"))
    await drain(app)
    assert model.calls[0].model_settings.extra_args is None


# ---- the ledger -----------------------------------------------------------------------------
# ---- 账本 ----
async def test_the_ledger_records_the_tier_and_charges_for_it(make_app):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(10_000, 100, cached=0)),
            ModelStep(output=[assistant_message("two")], usage=usage(10_000, 100, cached=0)),
        ]
    )
    app = make_app(model)
    app.inbox.add(owner_message("hello"))
    app.inbox.add(timer("tea", "make tea"))
    await drain(app)

    rows = ledger(app)
    assert sorted(row["tier"] for row in rows) == ["", "priority"]
    fast = next(row for row in rows if row["tier"] == "priority")
    standard = next(row for row in rows if row["tier"] == "")
    assert fast["cost_usd"] == pytest.approx(standard["cost_usd"] * 2)
    assert standard["cost_usd"] == pytest.approx(
        cost_usd(app.config.model.main, input_tokens=10_000, output_tokens=100)
    )


async def test_a_run_that_is_not_fast_is_recorded_with_an_empty_tier(make_app):
    model = OpenAILike([ModelStep(output=[assistant_message("hi")], usage=usage(1000, 10))])
    app = make_app(model, config=Config(model=ModelConfig(service_tier="default")))
    app.inbox.add(owner_message("hello"))
    await drain(app)
    [row] = ledger(app)
    assert row["tier"] == ""


# ---- the report -----------------------------------------------------------------------------
# ---- 报表 ----
async def test_the_report_counts_the_fast_requests_and_what_they_cost_extra(wired):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(20_000, 40)),
            ModelStep(output=[assistant_message("two")], usage=usage(20_300, 40, cached=20_000)),
        ]
    )
    app = wired(model)
    for text in ("first", "second"):
        app.inbox.add(owner_message(text))
        await drain(app)

    report = build_report(app.db, since=0.0, until=app.clock.now() + 1)
    assert report.fast_requests == 2
    total = sum(row["cost_usd"] for row in ledger(app))
    assert report.fast_premium_usd == pytest.approx(total / 2)
    data = json.loads(invoke("cache", "report", "--json").output)
    assert data["fast_requests"] == 2 and data["fast_premium_usd"] > 0
    assert "Fast mode" in invoke("cache", "report").output


async def test_a_report_without_fast_requests_has_no_premium_line(wired):
    model = OpenAILike([ModelStep(output=[assistant_message("one")], usage=usage(2000, 40))])
    app = wired(model, config=Config(model=ModelConfig(service_tier="default")))
    app.inbox.add(owner_message("first"))
    await drain(app)
    assert "Fast mode" not in invoke("cache", "report").output
    assert json.loads(invoke("cache", "report", "--json").output)["fast_requests"] == 0
