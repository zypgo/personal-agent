"""The prompt cache against the real API: does what the offline tests assume about it still hold?

Offline tests prove that the requests we build are prefix-stable and carry their breakpoints. These
prove the other half: OpenAI accepts the layered request, reads the part that stayed the same, and
reports what it did in the usage the ledger is built from. The numbers they check were measured on
the real API (see docs/research/prompt-cache-calibration.md); they are loose on purpose, because
what is cached "a moment ago" depends on what ran before.

对着真实 API 的提示词缓存：离线测试对它的那些假设，现在还成立吗？

离线测试证明，我们构建的请求前缀稳定，并带着它们的断点。这些测试证明另一半：OpenAI 接受分层的请求，读取保
持不变的那一部分，并在账本所依据的用量里如实报告它做了什么。它们检查的数字是在真实 API 上量出来的（见
docs/research/prompt-cache-calibration.md）；故意放得很宽，因为“刚才”缓存了什么，取决于之前运行了什么。
"""

from __future__ import annotations

import secrets

import pytest

from personal_agent.memory.store import Actor


def ledger(chat) -> list[dict]:
    return [dict(r) for r in chat.app.db.query("SELECT * FROM usage_events ORDER BY id")]


def rules_nonce(chat) -> str:
    """Put a line nobody has sent before into the owner's standing instructions, so the first
    request of a test is certain to be a write: whatever ran earlier cannot have cached it.

    在主人的长期指令里放一行以前没人发过的话，这样一个测试的第一个请求一定是写入：之前运行过什么，都不
    可能已经缓存了它。
    """
    nonce = secrets.token_hex(6)
    chat.app.memory.write_text(
        "/memories/preferences/instructions.md",
        f"Reply briefly. (cache probe {nonce})",
        actor=Actor.USER,
    )
    return nonce


async def test_the_api_accepts_the_layered_request_and_reports_what_it_wrote(live):
    chat = live()
    rules_nonce(chat)
    reply = await chat.say("Reply with the single word: pong", session="probe-a")
    assert "pong" in reply.text.lower()

    [row] = ledger(chat)
    assert row["layout"] == "layered" and row["model"] == chat.app.config.model.main
    # the whole prefix was new, so it was written, and the rules for 12 hours
    assert row["cache_write_tokens"] > 5000
    assert row["cache_write_12h_tokens"] > 2000
    assert row["cache_write_tokens"] >= row["cache_write_12h_tokens"]
    # and the cost is the one worked out from the split, which is dearer than a flat 30 minutes
    from personal_agent.harness.pricing import cost_usd

    flat = cost_usd(
        row["model"],
        input_tokens=row["input_tokens"],
        output_tokens=reply.run.output_tokens,
        cached_tokens=row["cached_tokens"],
        cache_write_tokens=row["cache_write_tokens"],
    )
    assert row["cost_usd"] > flat


async def test_a_second_conversation_reads_the_rules_and_the_tools(live):
    chat = live()
    rules_nonce(chat)
    await chat.say("Reply with the single word: one", session="chat-a")
    second = await chat.say("Reply with the single word: two", session="chat-b")

    from personal_agent.harness.pricing import uncached_cost_usd

    first_row, second_row = ledger(chat)
    assert second_row["layout"] == "layered"
    assert second_row["cached_tokens"] > 0.8 * second_row["input_tokens"], (first_row, second_row)
    without = uncached_cost_usd(
        second_row["model"],
        input_tokens=second_row["input_tokens"],
        output_tokens=second.run.output_tokens,
    )
    assert second.run.cost_usd < 0.5 * without


async def test_a_note_taken_inside_a_conversation_does_not_make_the_next_message_pay_again(live):
    chat = live()
    rules_nonce(chat)
    await chat.say("Reply with the single word: one", session="chat-a")
    chat.app.memory.write_text(
        "/memories/state/MEMORY.md",
        "# Index\n- tea: the owner likes Tieguanyin (taken between two messages)\n",
        actor=Actor.AGENT,
    )
    second = await chat.say("Reply with the single word: two", session="chat-a")

    first_row, second_row = ledger(chat)
    # the second request read everything the first one had written, the notes included
    assert second_row["cached_tokens"] >= 0.9 * first_row["input_tokens"], (first_row, second_row)
    assert second_row["miss"] is None, second_row
    # and the model was still told that the notes it was shown are out of date
    assert "your notes changed" in " ".join(
        str(item.get("content")) for item in chat.app.sessions.items("chat-a")
    )
    assert second.run.status == "completed"


async def test_a_new_conversation_after_a_note_still_reads_the_rules(live):
    chat = live()
    rules_nonce(chat)
    await chat.say("Reply with the single word: one", session="chat-a")
    chat.app.memory.write_text(
        "/memories/state/MEMORY.md",
        "# Index\n- trips: Kyoto in spring (taken between two conversations)\n",
        actor=Actor.AGENT,
    )
    await chat.say("Reply with the single word: two", session="chat-b")

    first_row, second_row = ledger(chat)
    # tools and rules were read (about 11K of 12K); only the notes layer had to be written again
    assert second_row["cached_tokens"] > 0.6 * second_row["input_tokens"], (first_row, second_row)
    assert second_row["cache_write_tokens"] < 0.4 * second_row["input_tokens"]


async def test_the_ledger_and_the_run_totals_agree(live):
    chat = live()
    reply = await chat.say("Reply with the single word: pong")
    rows = ledger(chat)
    assert sum(r["cost_usd"] for r in rows) == pytest.approx(reply.run.cost_usd)
    assert sum(r["input_tokens"] for r in rows) == reply.run.input_tokens
    assert sum(r["cached_tokens"] for r in rows) == reply.run.cached_tokens
    assert all(r["source"] in {"agent", "compaction", "guardian", "search"} for r in rows)
