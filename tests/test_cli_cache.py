"""`pa cache report`: what the prompt cache saved, and why some requests did not read from it.

`pa cache report`：提示词缓存省了多少，以及为什么有些请求没有从它那里读到东西。
"""

from __future__ import annotations

import json

from agents.testing import ModelStep, ScriptedModel, assistant_message

from helpers import invoke, owner_message, usage
from personal_agent.config import Config, ModelConfig
from tooling import drain


class OpenAILike(ScriptedModel):
    def _supports_default_prompt_cache_key(self) -> bool:
        return True


def test_an_agent_that_has_done_nothing_has_nothing_to_report(wired):
    wired()
    result = invoke("cache", "report")
    assert result.exit_code == 0
    assert "Nothing to report" in result.output


async def test_the_report_describes_the_requests_that_were_made(wired):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(20_000, 40)),
            ModelStep(output=[assistant_message("two")], usage=usage(20_300, 40, cached=20_000)),
            ModelStep(output=[assistant_message("three")], usage=usage(20_600, 40, cached=0)),
        ]
    )
    app = wired(model, config=Config(model=ModelConfig(cache_layout="layered")))
    for text in ("first", "second", "third"):
        app.inbox.add(owner_message(text))
        await drain(app)

    result = invoke("cache", "report")
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Prompt cache, last 7 days" in out
    assert "layered" in out
    # one cold start, one read, one that read nothing for no reason of ours
    assert "Reads that came up short (2 of 3 judged requests)" in out
    assert "cold" in out and "provider" in out
    assert (
        "Reasons other than cold, idle, summary and window are changes nobody meant: provider"
        in out
    )


async def test_the_report_can_be_asked_for_as_data(wired):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(20_000, 40)),
            ModelStep(output=[assistant_message("two")], usage=usage(20_300, 40, cached=20_000)),
        ]
    )
    app = wired(model, config=Config(model=ModelConfig(cache_layout="layered")))
    for text in ("first", "second"):
        app.inbox.add(owner_message(text))
        await drain(app)

    result = invoke("cache", "report", "--json", "--days", "1")
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["total"]["requests"] == 2
    assert data["total"]["cached_tokens"] == 20_000
    assert data["by_layout"]["layered"]["requests"] == 2
    assert [m["reason"] for m in data["misses"]] == ["cold"]
    assert data["ok_requests"] == 1


async def test_a_period_with_no_calls_says_so_even_when_there_are_older_ones(wired, clock):
    model = OpenAILike([ModelStep(output=[assistant_message("one")], usage=usage(2000, 40))])
    app = wired(model)
    app.inbox.add(owner_message("first"))
    await drain(app)
    clock.advance(30 * 86400)

    assert "Nothing to report" in invoke("cache", "report", "--days", "7").output
    assert "Prompt cache, last 60 days" in invoke("cache", "report", "--days", "60").output


def test_the_number_of_days_has_to_be_positive(wired):
    wired()
    assert invoke("cache", "report", "--days", "0").exit_code == 2
    assert invoke("cache", "report", "--days", "-3").exit_code == 2


def test_the_cache_group_says_what_it_does(wired):
    wired()
    out = invoke("cache", "--help").output
    assert "report" in out


async def test_the_other_kinds_of_call_and_the_models_get_their_own_tables(wired):
    model = OpenAILike([ModelStep(output=[assistant_message("one")], usage=usage(20_000, 40))])
    app = wired(model, config=Config(model=ModelConfig(cache_layout="layered")))
    app.inbox.add(owner_message("first"))
    [result] = await drain(app)
    app.runs.add_usage(
        result.outcome.run_id,
        input_tokens=900,
        cost_usd=0.0002,
        source="guardian",
        model="gpt-6-luna",
    )

    out = invoke("cache", "report").output
    assert "By kind of call" in out and "guardian" in out and "agent" in out
    assert "By model" in out and "gpt-6-luna" in out and app.config.model.main in out
