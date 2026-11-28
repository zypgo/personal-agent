"""Fast mode against the real API, with the settings the product ships with.

The offline tests prove that the request carries `service_tier` and that the ledger charges for it.
These prove the other half: OpenAI accepts it together with the layered request, the conversation
reads its own cache on that tier, and what the ledger says it cost is what the tier costs.

对着真实 API 的 Fast 模式，用产品出厂的设置。

离线测试证明请求带着 `service_tier`、账本按它计费。这些测试证明另一半：OpenAI 接受它和分层请求一起发，
这段对话在这一档上读得到自己的缓存，而账本记的费用，就是这一档该花的钱。
"""

from __future__ import annotations

import secrets

from livehelp import live_config

from personal_agent.harness.pricing import cost_usd
from personal_agent.memory.store import Actor


def ledger(chat) -> list[dict]:
    return [dict(r) for r in chat.app.db.query("SELECT * FROM usage_events ORDER BY id")]


def shipped_settings():
    """What a fresh install runs: gpt-6.2-sol, high reasoning, Fast mode. Only the budget is ours."""
    return live_config(
        model={
            "main": "gpt-6.2-sol",
            "fast": "gpt-6-luna",
            "reasoning_effort": "high",
            "service_tier": "fast",
        }
    )


async def test_the_shipped_settings_are_accepted_and_the_conversation_reads_its_own_cache(live):
    chat = live(shipped_settings())
    chat.app.memory.write_text(
        "/memories/preferences/instructions.md",
        f"Reply briefly. (cache probe {secrets.token_hex(6)})",
        actor=Actor.USER,
    )
    first = await chat.say("Reply with the single word: pong", session="fast-a")
    second = await chat.say("Reply with the single word: pang", session="fast-b")
    assert "pong" in first.text.lower() and "pang" in second.text.lower()

    one, two = ledger(chat)
    assert one["model"] == "gpt-6.2-sol" and one["layout"] == "layered"
    assert one["tier"] == two["tier"] == "priority"
    # the first request wrote the prefix (the rules for 12 hours) and the second read it back
    assert one["cache_write_tokens"] > 5000 and one["cache_write_12h_tokens"] > 2000
    assert two["cached_tokens"] > 0.8 * two["input_tokens"], (one, two)
    # what the ledger charged is the Fast price of exactly those tokens
    expected = cost_usd(
        two["model"],
        input_tokens=two["input_tokens"],
        output_tokens=two["output_tokens"],
        cached_tokens=two["cached_tokens"],
        cache_write_tokens=two["cache_write_tokens"],
        cache_write_12h_tokens=two["cache_write_12h_tokens"],
        service_tier="priority",
    )
    assert abs(two["cost_usd"] - expected) < 1e-6, (two, expected)
