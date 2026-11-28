"""A process that answers for weeks must not be bigger after every answer.

On a small host the memory of a service that never restarts is what is billed, and what gets it
killed. Python objects the program keeps without meaning to (a list nobody trims, a cache with no
limit) show up here as growth that continues; the sizes the program legitimately settles at do not.

回答几个星期的进程，不能每回答一次就大一点。

在小主机上，一个从不重启的服务的内存，就是被计费的东西，也是让它被杀掉的东西。程序无意中留着的 Python
对象（一个没人裁剪的列表、一个没有上限的缓存），在这里表现为持续的增长；程序合理地稳定下来的大小则不会。
"""

from __future__ import annotations

import gc
import tracemalloc

from agents.testing import ScriptedModel, assistant_message

from helpers import owner_message
from tooling import drain

WARM_UP = 30
ROUNDS = 60
"""Messages in each of the two stretches that are compared."""
ALLOWED_GROWTH = 600_000
"""Bytes the second stretch may add over the first. What a leak of a few KB per answer comes to
(60 answers); settled caches add nothing once they are warm.

第二段比第一段最多可以多出多少字节。每次回答漏几 KB 的泄漏，就是这个量级（60 次回答）；已经暖好的
缓存不会再增加。"""


async def test_answering_many_messages_does_not_keep_growing_the_process(make_app):
    total = WARM_UP + 2 * ROUNDS
    model = ScriptedModel([[assistant_message(f"answer {n}")] for n in range(total)])
    app = make_app(model)

    async def answer(n: int) -> None:
        # Twenty conversations, so that anything kept per conversation has to be bounded too.
        # 二十段对话，这样按对话留着的东西，也得有上限。
        app.inbox.add(owner_message(f"message {n}", session=f"chat-{n % 20}"))
        await drain(app)
        # The stand-in model keeps every request it was sent (the rules and the notes included);
        # the real one does not, so what is measured here must not either.
        # 替身模型会留着收到的每个请求（包括规则和笔记）；真的模型不会，所以这里量的东西也不该留着。
        model._calls.clear()

    for n in range(WARM_UP):
        await answer(n)
    gc.collect()
    tracemalloc.start()
    try:
        for n in range(WARM_UP, WARM_UP + ROUNDS):
            await answer(n)
        gc.collect()
        middle = tracemalloc.get_traced_memory()[0]
        for n in range(WARM_UP + ROUNDS, total):
            await answer(n)
        gc.collect()
        end = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    assert end - middle < ALLOWED_GROWTH, (
        f"{(end - middle) / 1000:.0f} KB more after another {ROUNDS} answers "
        f"({(end - middle) / ROUNDS / 1000:.1f} KB each)"
    )
