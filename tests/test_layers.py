"""The two layers at the start of a request, and when they are used.

请求开头的两层，以及什么时候用它们。
"""

from __future__ import annotations

import httpx
import openai
import pytest
from agents import Agent, OpenAIResponsesModel
from agents.run_config import CallModelData, ModelInputData
from agents.testing import ScriptedModel
from openai import AsyncOpenAI

from personal_agent.clock import ManualClock
from personal_agent.harness.cachewatch import CacheWatch
from personal_agent.harness.instructions import Prompt
from personal_agent.harness.layers import (
    CLASSIC,
    LAYERED,
    RunLayout,
    breakpoints_supported,
    choose_layout,
    layer_message,
    layered_items,
    rejected_breakpoints,
)

TEST_KEY = "sk-" + "test-" + "x" * 20


def responses_model(base_url: str) -> OpenAIResponsesModel:
    return OpenAIResponsesModel(
        model="m", openai_client=AsyncOpenAI(api_key=TEST_KEY, base_url=base_url)
    )


# ---- which models --------------------------------------------------------------------------
# ---- 哪些模型 ----
@pytest.mark.parametrize(
    "name",
    [
        "gpt-6.1-sol",
        "gpt-6.2-sol",
        "gpt-6-luna",
        "gpt-6-astra",
        "gpt-6.1-terra",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
        "gpt-5.6-sol",
        "gpt-6.1-sol-2026-10-28",
        "gpt-7",
        "gpt-5.10-nova",
    ],
)
def test_the_models_that_were_checked_to_take_breakpoints(name):
    assert breakpoints_supported(name)


@pytest.mark.parametrize(
    "name",
    [
        "gpt-5.5",
        "gpt-5.4",
        "gpt-5",
        "gpt-4o",
        "gpt-4.1",
        "o3",
        "claude-fable",
        "my-gpt-6",
        "",
        "gpt-",
    ],
)
def test_the_models_that_refused_them_or_were_never_checked_are_not_assumed_to(name):
    assert not breakpoints_supported(name)


# ---- which layout --------------------------------------------------------------------------
# ---- 哪种布局 ----
def test_auto_is_layered_for_openai_and_a_model_that_takes_breakpoints():
    official = responses_model("https://api.openai.com/v1")
    assert choose_layout("auto", official, "gpt-6.1-sol") == LAYERED


def test_auto_is_classic_for_an_older_model_even_on_openai():
    official = responses_model("https://api.openai.com/v1")
    assert choose_layout("auto", official, "gpt-5.5") == CLASSIC


def test_auto_is_classic_for_any_other_endpoint():
    other = responses_model("http://localhost:1234/v1")
    assert choose_layout("auto", other, "gpt-6.1-sol") == CLASSIC


def test_auto_is_classic_for_a_model_that_is_not_the_responses_one():
    assert choose_layout("auto", ScriptedModel([]), "gpt-6.1-sol") == CLASSIC
    assert choose_layout("auto", object(), "gpt-6.1-sol") == CLASSIC


def test_classic_and_layered_are_taken_at_the_owners_word():
    other = responses_model("http://localhost:1234/v1")
    assert choose_layout("layered", other, "anything") == LAYERED
    assert (
        choose_layout("classic", responses_model("https://api.openai.com/v1"), "gpt-6.1-sol")
        == CLASSIC
    )


def test_a_model_that_has_refused_is_not_asked_again_even_when_layered_is_forced():
    official = responses_model("https://api.openai.com/v1")
    assert choose_layout("auto", official, "gpt-6.1-sol", refused={"gpt-6.1-sol"}) == CLASSIC
    assert choose_layout("layered", official, "gpt-6.1-sol", refused={"gpt-6.1-sol"}) == CLASSIC
    assert choose_layout("auto", official, "gpt-6.2-sol", refused={"gpt-6.1-sol"}) == LAYERED


# ---- what a layer is -----------------------------------------------------------------------
# ---- 一层是什么 ----
def test_a_layer_is_a_developer_message_that_ends_in_a_breakpoint():
    assert layer_message("rules", "12h") == {
        "type": "message",
        "role": "developer",
        "content": [
            {
                "type": "input_text",
                "text": "rules",
                "prompt_cache_breakpoint": {"mode": "explicit", "ttl": "12h"},
            }
        ],
    }


def test_the_memory_layer_is_always_kept_thirty_minutes_and_left_out_when_empty():
    [rules] = layered_items(Prompt("rules"), "12h")
    assert rules["content"][0]["text"] == "rules"
    rules, notes = layered_items(Prompt("rules", "notes"), "12h")
    assert rules["content"][0]["prompt_cache_breakpoint"]["ttl"] == "12h"
    assert notes["content"][0]["prompt_cache_breakpoint"]["ttl"] == "30m"
    assert notes["content"][0]["text"] == "notes"


def test_the_two_layers_read_as_the_one_block_they_were_cut_from():
    prompt = Prompt("rules", "notes")
    assert prompt.joined() == "rules\n\nnotes"
    assert Prompt("rules").joined() == "rules"


# ---- refusals ------------------------------------------------------------------------------
# ---- 拒绝 ----
def api_error(status: int, message: str) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    response = httpx.Response(status, request=request)
    cls = openai.BadRequestError if status == 400 else openai.InternalServerError
    return cls(message, response=response, body={"message": message})


def test_only_a_bad_request_about_breakpoints_is_a_refusal_of_breakpoints():
    assert rejected_breakpoints(
        api_error(400, "prompt_cache_breakpoint is not supported on this model")
    )
    assert not rejected_breakpoints(api_error(400, "invalid image"))
    assert not rejected_breakpoints(api_error(500, "prompt_cache_breakpoint is not supported"))
    assert not rejected_breakpoints(RuntimeError("prompt_cache_breakpoint"))


# ---- the filter ----------------------------------------------------------------------------
# ---- 过滤器 ----
def data(items: list, instructions: str | None = "the one block") -> CallModelData:
    return CallModelData(
        model_data=ModelInputData(input=items, instructions=instructions),
        agent=Agent(name="a"),
        context=None,
    )


def layout(mode: str, *, watch: CacheWatch | None = None) -> RunLayout:
    return RunLayout(
        prompt=Prompt("rules", "notes"),
        mode=mode,
        ttl="12h",
        watch=watch or CacheWatch(),
        clock=ManualClock(),
        session="s",
        profile="full",
        model="m",
    )


USER = {"role": "user", "content": "hello"}


def test_the_classic_filter_leaves_the_request_as_it_was():
    out = layout(CLASSIC)(data([USER]))
    assert out.input == [USER] and out.instructions == "the one block"


def test_the_layered_filter_moves_the_instructions_into_two_layers_in_front_of_the_items():
    out = layout(LAYERED)(data([USER]))
    assert out.instructions is None
    assert len(out.input) == 3 and out.input[2] == USER
    assert out.input[0]["role"] == "developer" and out.input[1]["role"] == "developer"


def test_the_filter_does_not_change_the_items_it_was_given():
    items = [USER]
    layout(LAYERED)(data(items))
    assert items == [USER]


def test_the_filter_keeps_working_when_the_watch_breaks():
    class Broken(CacheWatch):
        def before(self, **kwargs):
            raise RuntimeError("the watch is broken")

    broken = layout(LAYERED, watch=Broken())
    out = broken(data([USER]))
    assert len(out.input) == 3
    assert broken.note(input_tokens=5000, cached_tokens=0, written=0, written_12h=0) is None


def test_a_note_is_given_once_per_request():
    watch = CacheWatch()
    run = layout(LAYERED, watch=watch)
    assert run.note(input_tokens=5000, cached_tokens=0, written=0, written_12h=0) is None
    run(data([USER]))
    note = run.note(input_tokens=5000, cached_tokens=0, written=4000, written_12h=3000)
    assert note is not None and note.layout == LAYERED and note.written_12h == 3000
    assert run.note(input_tokens=5000, cached_tokens=0, written=0, written_12h=0) is None


def test_the_layout_can_be_switched_for_the_rest_of_a_run():
    """What happens when a model turns out to refuse breakpoints half way into a run.

    一个模型在运行进行到一半时被发现拒绝断点，就会发生的事。
    """
    run = layout(LAYERED)
    assert run.layered
    run.mode = CLASSIC
    assert not run.layered
    assert run(data([USER])).instructions == "the one block"
