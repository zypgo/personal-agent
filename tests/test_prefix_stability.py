"""What the model is sent, request after request, and what stays the same between them.

A provider's prompt cache reads a stored start only while the new request begins with exactly the
same tokens, so the whole saving rests on one property: a request is the one before it, plus
something at the end. These tests state that property for the requests the harness really builds,
for each way a conversation can go (a note taken, a new conversation, a summary, a tool that
appears), and fail on the first byte that moves.

提供方的提示词缓存，只有在新请求的开头和存下来的开头完全一致时才会读，所以全部的节省都靠一条性质：一个
请求，就是它前一个请求，再在末尾加点东西。这些测试对运行框架真正构建出来的请求，把这条性质写成断言，
覆盖一段对话可能走的每一种路（记了一条笔记、一段新对话、一次总结、一个新出现的工具），并在第一个字节动了
的时候失败。
"""

from __future__ import annotations

from itertools import pairwise

import httpx
import openai
import pytest
from agents import RunContextWrapper, function_tool
from agents.testing import ModelStep, ScriptedModel, assistant_message, function_call

from helpers import owner_message, text_of, timer, usage
from personal_agent.config import Config, MemoryConfig, ModelConfig
from personal_agent.harness.layers import CLASSIC, LAYERED
from personal_agent.harness.runctx import RunContext
from personal_agent.harness.runner import Harness
from personal_agent.memory.store import Actor
from personal_agent.tools.base import Category, ToolDef
from tooling import Spy, drain, install

# Standard price, so these tests are about the prefix and nothing else (Fast mode has its own file).
# 标准价，这样这些测试只关心前缀（Fast 模式有自己的测试文件）。
LAYERED_CONFIG = Config(model=ModelConfig(cache_layout="layered", service_tier="default"))


class OpenAILike(ScriptedModel):
    """What the real Responses model says about itself when it talks to OpenAI."""

    def _supports_default_prompt_cache_key(self) -> bool:
        return True


def developer_layers(call) -> list[dict]:
    """The developer messages at the start of a request's input."""
    layers = []
    for item in call.input:
        if item.get("role") != "developer":
            break
        layers.append(item)
    return layers


def breakpoint_of(layer: dict) -> dict:
    [part] = layer["content"]
    return part["prompt_cache_breakpoint"]


def write_note(app, text: str) -> None:
    app.memory.write_text("/memories/state/MEMORY.md", text, actor=Actor.AGENT)


# ---- the layout ----------------------------------------------------------------------------
# ---- 布局 ----
async def test_a_layered_request_sends_the_rules_and_the_notes_as_two_layers(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    app = make_app(model, config=LAYERED_CONFIG)
    write_note(app, "# Index\n- flights: see flights.md")
    app.inbox.add(owner_message("hello"))
    await drain(app)

    call = model.calls[0]
    assert call.system_instructions is None
    rules, notes = developer_layers(call)
    assert "You are 栖序" in text_of(rules)
    assert "flights: see flights.md" in text_of(notes)
    assert "flights: see flights.md" not in text_of(rules)
    # the rules are kept for 12 hours, the notes only as long as a conversation stays warm
    assert breakpoint_of(rules) == {"mode": "explicit", "ttl": "12h"}
    assert breakpoint_of(notes) == {"mode": "explicit", "ttl": "30m"}
    # and the conversation follows them
    assert call.input[2]["role"] == "user" and text_of(call.input[2]).endswith("hello")


async def test_the_classic_layout_sends_one_block_of_instructions(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    app = make_app(model, config=Config(model=ModelConfig(cache_layout="classic")))
    app.inbox.add(owner_message("hello"))
    await drain(app)

    call = model.calls[0]
    assert "You are 栖序" in call.system_instructions
    assert "<memory_index>" in call.system_instructions
    assert call.input[0]["role"] == "user"
    assert not developer_layers(call)


async def test_the_layers_are_the_classic_block_cut_in_two(make_app):
    """Nothing is added or lost by splitting: the same words reach the model.

    拆开不会多出或丢失任何东西：到达模型的是同样的话。
    """
    classic = OpenAILike([[assistant_message("hi")]])
    layered = OpenAILike([[assistant_message("hi")]])
    one = make_app(classic, config=Config(model=ModelConfig(cache_layout="classic")))
    two = make_app(layered, config=LAYERED_CONFIG)
    for app in (one, two):
        app.inbox.add(owner_message("hello"))
        await drain(app)

    rules, notes = developer_layers(layered.calls[0])
    assert f"{text_of(rules)}\n\n{text_of(notes)}" == classic.calls[0].system_instructions


async def test_a_model_that_is_not_openai_keeps_one_block_by_default(make_app):
    model = ScriptedModel([[assistant_message("hi")]])
    app = make_app(model)
    app.inbox.add(owner_message("hello"))
    await drain(app)

    assert isinstance(model.calls[0].system_instructions, str)
    assert not developer_layers(model.calls[0])


async def test_a_layered_request_does_not_ask_for_the_older_retention_setting(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    config = Config(
        model=ModelConfig(
            cache_layout="layered", prompt_cache_retention="24h", service_tier="default"
        )
    )
    app = make_app(model, config=config)
    app.inbox.add(owner_message("hello"))
    await drain(app)

    settings = model.calls[0].model_settings
    assert settings.prompt_cache_retention is None
    assert settings.extra_args == {"prompt_cache_key": "personal-agent:full"}


async def test_the_ttl_of_the_rules_is_the_configured_one(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    config = Config(model=ModelConfig(cache_layout="layered", cache_ttl="30m"))
    app = make_app(model, config=config)
    app.inbox.add(owner_message("hello"))
    await drain(app)

    rules, notes = developer_layers(model.calls[0])
    assert breakpoint_of(rules)["ttl"] == "30m" and breakpoint_of(notes)["ttl"] == "30m"


# ---- what stays the same --------------------------------------------------------------------
# ---- 什么保持不变 ----
async def test_a_note_taken_inside_a_conversation_does_not_move_the_start_of_the_prompt(make_app):
    """The invariant itself: the second request is the first one, plus what came after.

    这条性质本身：第二个请求，就是第一个请求，加上之后发生的事。
    """
    model = OpenAILike([[assistant_message("one")], [assistant_message("two")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    write_note(app, "# Index\n- a note that was taken in the meantime")
    app.inbox.add(owner_message("second"))
    await drain(app)

    first, second = model.calls[0].input, model.calls[1].input
    assert second[: len(first)] == first
    assert len(second) > len(first)
    # the new note is not in the layers, but the conversation says so
    assert "a note that was taken" not in text_of(developer_layers(model.calls[1])[1])
    assert "the memory index (/memories/state/MEMORY.md) was edited" in text_of(second[-1])


async def test_a_conversation_that_goes_on_through_tool_calls_only_grows_at_the_end(make_app):
    model = OpenAILike(
        [
            [function_call("memory", {"command": "view", "path": "/memories"}, call_id="c1")],
            [function_call("memory", {"command": "view", "path": "/memories/state"}, call_id="c2")],
            [assistant_message("done")],
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("look around"))
    await drain(app)

    inputs = [call.input for call in model.calls]
    for earlier, later in pairwise(inputs):
        assert later[: len(earlier)] == earlier
        assert len(later) > len(earlier)


async def test_a_new_conversation_keeps_the_rules_layer_and_takes_the_new_notes(make_app):
    """A wake-up starts a conversation of its own: the notes are read again, the rules are not
    touched, so the part of the prompt that is kept for 12 hours still matches.

    一次唤醒开启一段自己的对话：笔记被重新读取，规则不动，所以保留 12 小时的那部分提示词仍然匹配。
    """
    model = OpenAILike([[assistant_message("one")], [assistant_message("two")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(timer("check", "Look around."))
    await drain(app)
    write_note(app, "# Index\n- written between the two wake-ups")
    app.inbox.add(timer("check", "Look around again."))
    await drain(app)

    (rules_1, notes_1), (rules_2, notes_2) = (developer_layers(c) for c in model.calls)
    assert rules_1 == rules_2
    assert notes_1 != notes_2
    assert "written between the two wake-ups" in text_of(notes_2)


async def test_the_tools_are_listed_in_the_same_order_every_time(make_app):
    model = OpenAILike([[assistant_message("one")], [assistant_message("two")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    app.inbox.add(owner_message("second"))
    await drain(app)

    first, second = ([t.name for t in c.tools] for c in model.calls)
    assert first == second and len(first) > 10


def test_the_tools_of_servers_are_ordered_by_where_they_come_from_not_by_when_they_connected():
    """The API renders the tools before everything else, so a list that depended on which server
    answered first would make every request a miss.

    API 把工具渲染在一切之前，所以一个取决于哪个服务器先回答的列表，会让每个请求都落空。
    """

    def tool(name: str, source: str = "builtin") -> ToolDef:
        @function_tool(name_override=name, description_override=name)
        async def run(ctx: RunContextWrapper[RunContext]) -> str:
            return ""

        return ToolDef(name=name, category=Category.READ, tool=run, source=source)

    b2, b1 = tool("b2"), tool("b1")
    x_b, x_a, z_x = tool("x_b", "mcp:one"), tool("x_a", "mcp:one"), tool("z_x", "mcp:one")
    a_y, y_a = tool("a_y", "mcp:two"), tool("y_a", "mcp:two")

    # by server first, then by name: sorting by name alone would put `a_y` before the first server
    # 先按服务器，再按名字：只按名字排，`a_y` 就会排到第一个服务器的前面
    expected = ["b2", "b1", "x_a", "x_b", "z_x", "a_y", "y_a"]
    assert [t.name for t in Harness._tool_order([b2, y_a, b1, x_b, z_x, a_y, x_a])] == expected
    assert [t.name for t in Harness._tool_order([a_y, x_a, x_b, b2, y_a, z_x, b1])] == expected
    assert Harness._tool_order([]) == []


async def test_the_owners_rules_are_in_the_rules_layer_not_the_notes(make_app):
    model = OpenAILike([[assistant_message("hi")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.memory.write_text(
        "/memories/preferences/instructions.md", "Always answer in French.", actor=Actor.USER
    )
    app.inbox.add(owner_message("hello"))
    await drain(app)

    rules, notes = developer_layers(model.calls[0])
    assert "Always answer in French." in text_of(rules)
    assert "Always answer in French." not in text_of(notes)


async def test_changed_rules_are_picked_up_by_the_next_request_of_a_conversation(make_app):
    """The notes may lag behind inside a conversation; the owner's rules never do.

    笔记在一段对话里可以落后；主人的规则从不落后。
    """
    model = OpenAILike([[assistant_message("one")], [assistant_message("two")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.memory.write_text(
        "/memories/preferences/instructions.md", "Always answer in French.", actor=Actor.USER
    )
    app.inbox.add(owner_message("first"))
    await drain(app)
    app.memory.write_text(
        "/memories/preferences/instructions.md", "Always answer in Latin.", actor=Actor.USER
    )
    app.inbox.add(owner_message("second"))
    await drain(app)

    assert "Always answer in Latin." in text_of(developer_layers(model.calls[1])[0])


async def test_a_change_to_the_notes_is_said_once_not_in_every_message_after_it(make_app):
    model = OpenAILike(
        [[assistant_message("one")], [assistant_message("two")], [assistant_message("three")]]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    write_note(app, "# Index\n- a note taken after the first message")
    for text in ("second", "third"):
        app.inbox.add(owner_message(text))
        await drain(app)

    said = "your notes changed"
    assert said in text_of(model.calls[1].input[-1])
    assert said not in text_of(model.calls[2].input[-1])
    # the layers did not move either time
    assert developer_layers(model.calls[2]) == developer_layers(model.calls[0])


async def test_the_notes_are_taken_again_after_the_conversation_went_quiet(make_app, clock):
    """Past the lifetime of a 30 minute entry nothing is cached any more, so taking the notes again
    costs nothing and the model is not left with a stale copy.

    过了 30 分钟条目的寿命，已经没有东西被缓存了，所以重新取笔记不花钱，模型也不会留着一份过期的副本。
    """
    model = OpenAILike([[assistant_message("one")], [assistant_message("two")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    write_note(app, "# Index\n- taken while the owner was away")
    clock.advance(31 * 60)
    app.inbox.add(owner_message("second"))
    await drain(app)

    assert "taken while the owner was away" in text_of(developer_layers(model.calls[1])[1])
    assert "your notes changed" not in text_of(model.calls[1].input[-1])


async def test_the_notes_can_be_left_to_change_every_time(make_app):
    config = Config(
        model=ModelConfig(cache_layout="layered"), memory=MemoryConfig(freeze_view=False)
    )
    model = OpenAILike([[assistant_message("one")], [assistant_message("two")]])
    app = make_app(model, config=config)
    app.inbox.add(owner_message("first"))
    await drain(app)
    write_note(app, "# Index\n- seen at once")
    app.inbox.add(owner_message("second"))
    await drain(app)

    assert "seen at once" in text_of(developer_layers(model.calls[1])[1])
    assert "your notes changed" not in text_of(model.calls[1].input[-1])


# ---- a model that does not take breakpoints --------------------------------------------------
# ---- 不接受断点的模型 ----
def rejection() -> openai.BadRequestError:
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    body = {
        "message": "prompt_cache_breakpoint is not supported on this model",
        "type": "invalid_request_error",
        "param": "prompt_cache_breakpoint",
        "code": "invalid_parameter",
    }
    return openai.BadRequestError(
        body["message"], response=httpx.Response(400, request=request), body=body
    )


async def test_a_model_that_refuses_breakpoints_is_asked_again_without_them(make_app):
    model = OpenAILike([ModelStep.raise_error(rejection()), [assistant_message("hi there")]])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("hello"))
    [result] = await drain(app)

    assert result.outcome.status == "completed"
    assert [m.text for m in app.outbox.recent()] == ["hi there"]
    refused, retried = model.calls
    assert developer_layers(refused)
    assert not developer_layers(retried)
    assert "You are 栖序" in retried.system_instructions
    assert retried.model_settings.prompt_cache_retention is None
    # the answer was a request error, not a failure of the owner's message
    assert app.inbox.counts()["done"] == 1


async def test_a_run_that_resumes_after_an_approval_never_falls_back(make_app):
    """A resumed run already got an answer to a layered request, so a refusal now is not about
    breakpoints: it is an error, and the run is not started over from a half-played state.

    一个被恢复的运行，已经得到过一次分层请求的答案，所以现在的拒绝和断点无关：它是一个错误，运行不会从
    一个玩到一半的状态重新开始。
    """
    model = OpenAILike(
        [
            [function_call("shell", {"command": "git push"}, call_id="c1")],
            ModelStep.raise_error(rejection()),
            [assistant_message("done")],
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    install(app, Spy())
    app.inbox.add(owner_message("push it"))
    [first] = await drain(app)
    assert first.outcome.status == "awaiting_approval"
    [approval] = app.approvals.pending()
    app.approvals.decide(approval.id, True, by="owner")
    [second] = await drain(app)

    assert second.outcome is None and second.failure is not None
    assert len(model.calls) == 2
    assert not app.cache_watch.refused


async def test_a_refusal_is_remembered_for_the_next_run(make_app):
    model = OpenAILike(
        [ModelStep.raise_error(rejection()), [assistant_message("one")], [assistant_message("two")]]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    app.inbox.add(owner_message("second"))
    await drain(app)

    assert len(model.calls) == 3
    assert not developer_layers(model.calls[2])
    assert app.cache_watch.refused


async def test_any_other_request_error_is_still_an_error(make_app):
    request = httpx.Request("POST", "https://api.openai.com/v1/responses")
    other = openai.BadRequestError(
        "invalid image",
        response=httpx.Response(400, request=request),
        body={"message": "invalid image"},
    )
    model = OpenAILike([ModelStep.raise_error(other)])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("hello"))
    [result] = await drain(app)

    assert result.outcome is None and result.failure is not None
    assert len(model.calls) == 1
    assert not app.cache_watch.refused


# ---- what is written down about it -----------------------------------------------------------
# ---- 关于它记下了什么 ----
def ledger(app) -> list[dict]:
    return [dict(r) for r in app.db.query("SELECT * FROM usage_events ORDER BY id")]


async def test_every_request_is_written_down_with_what_it_was_made_of(make_app):
    model = OpenAILike([ModelStep(output=[assistant_message("hi")], usage=usage(5000, 50))])
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("hello"))
    await drain(app)

    [row] = ledger(app)
    assert row["source"] == "agent" and row["model"] == app.config.model.main
    assert row["layout"] == LAYERED
    assert row["miss"] == "cold" and row["lost_tokens"] == 0
    assert (
        len(row["tools_fp"]) == 10 and len(row["static_fp"]) == 10 and len(row["memory_fp"]) == 10
    )
    # only the conversation is counted: the two layers are the same every time
    assert row["items_n"] == 1


async def test_the_layout_is_written_down_for_the_classic_layout_too(make_app):
    model = OpenAILike([ModelStep(output=[assistant_message("hi")], usage=usage(5000, 50))])
    app = make_app(model, config=Config(model=ModelConfig(cache_layout="classic")))
    app.inbox.add(owner_message("hello"))
    await drain(app)

    [row] = ledger(app)
    assert row["layout"] == CLASSIC and row["items_n"] == 1


async def test_a_request_that_read_what_it_should_have_has_no_miss(make_app):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(5000, 50)),
            ModelStep(output=[assistant_message("two")], usage=usage(5200, 50, cached=5000)),
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    app.inbox.add(owner_message("second"))
    await drain(app)

    first, second = ledger(app)
    assert first["miss"] == "cold"
    assert second["miss"] is None and second["lost_tokens"] == 0


async def test_a_request_that_read_nothing_for_no_visible_reason_is_the_providers(make_app):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(5000, 50)),
            ModelStep(output=[assistant_message("two")], usage=usage(5200, 50, cached=0)),
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    app.inbox.add(owner_message("second"))
    await drain(app)

    second = ledger(app)[1]
    assert second["miss"] == "provider" and second["lost_tokens"] == 5000


async def test_the_same_miss_after_a_long_pause_is_only_the_cache_expiring(make_app, clock):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(5000, 50)),
            ModelStep(output=[assistant_message("two")], usage=usage(5200, 50, cached=0)),
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    clock.advance(45 * 60)
    app.inbox.add(owner_message("second"))
    await drain(app)

    assert ledger(app)[1]["miss"] == "idle"


async def test_a_wake_up_that_begins_a_new_conversation_is_cold_not_a_mystery(make_app):
    """Its first request cannot read the conversation that was just put away, and must not be
    held against it: the report would blame a change nobody made.

    它的第一个请求，读不到刚刚被收起来的那段对话，也不该拿那段对话来对照：否则报告会去怪一个没人做过
    的改动。
    """
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(5000, 50)),
            ModelStep(output=[assistant_message("two")], usage=usage(5000, 50, cached=0)),
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(timer("check", "Look around."))
    await drain(app)
    app.inbox.add(timer("check", "Look around again."))
    await drain(app)

    first, second = ledger(app)
    assert first["miss"] == "cold" and second["miss"] == "cold"


async def test_a_change_to_the_tools_is_named_as_the_reason(make_app):
    model = OpenAILike(
        [
            ModelStep(output=[assistant_message("one")], usage=usage(5000, 50)),
            ModelStep(output=[assistant_message("two")], usage=usage(5200, 50, cached=0)),
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("first"))
    await drain(app)
    app.tools.unregister("web_fetch")
    app.inbox.add(owner_message("second"))
    await drain(app)

    assert ledger(app)[1]["miss"] == "tools"


async def test_the_split_of_what_was_written_reaches_the_cost(make_app):
    from personal_agent.harness.pricing import cost_usd

    model = OpenAILike(
        [
            ModelStep(
                output=[assistant_message("hi")],
                usage=usage(10_000, 50, cached=0, cache_write=9000),
                raw_usage={
                    "input_tokens_details": {
                        "cache_write_tokens_details": {
                            "ttl_12h_tokens": 8000,
                            "ttl_30m_tokens": 1000,
                        }
                    }
                },
            )
        ]
    )
    app = make_app(model, config=LAYERED_CONFIG)
    app.inbox.add(owner_message("hello"))
    await drain(app)

    [row] = ledger(app)
    assert row["cache_write_tokens"] == 9000 and row["cache_write_12h_tokens"] == 8000
    expected = cost_usd(
        app.config.model.main,
        input_tokens=10_000,
        output_tokens=50,
        cache_write_tokens=9000,
        cache_write_12h_tokens=8000,
    )
    assert row["cost_usd"] == pytest.approx(expected)
    assert expected > cost_usd(
        app.config.model.main, input_tokens=10_000, output_tokens=50, cache_write_tokens=9000
    )
