"""See the web page without an API key: the real server and the real page, a scripted model.

    uv run python scripts/demo_web.py --home /tmp/pa-demo     # then open the link it prints
    uv run python scripts/demo_web.py --home /tmp/pa-demo --ask "git push origin main"

The second form (run while the first is serving) puts a new action in front of the owner, which is
how to try the Allow / Decline card. The demo's home is a temporary folder unless `--home` is given,
and it never touches your agent's data: its "model" only replays canned answers, whatever you ask.
To try the page on a phone, use `--host 0.0.0.0` and a name from `--allow-host`.

不用 API 密钥就能看到网页：真实的服务器、真实的页面，配一个照剧本说话的模型。

    uv run python scripts/demo_web.py --home /tmp/pa-demo # 然后打开它打印出来的链接
    uv run python scripts/demo_web.py --home /tmp/pa-demo --ask "git push origin main"

第二种写法（在第一个还在运行时执行）会把一个新的操作放到主人面前，这是试用“允许 / 拒绝”卡片的办法。
除非给了 `--home`，演示用的家目录是个临时文件夹，它从不碰你的 agent 的数据：它的“模型”只会重放预先备
好的回答，不管你问什么。想在手机上试这个页面，用 `--host 0.0.0.0` 加上 `--allow-host` 里的一个名字。
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import signal
import tempfile
import time
from pathlib import Path
from typing import Any

from agents.testing import ScriptedModel, assistant_message, function_call

from personal_agent.app import App, build_app
from personal_agent.channels.web.channel import WebChannel
from personal_agent.config import AgentConfig, Config, RuntimeConfig, WebConfig
from personal_agent.core.approvals import PendingCall
from personal_agent.daemon import Daemon
from personal_agent.security.sandbox import SandboxProvider

ANSWERS = [
    """早安，今天是这样的。

## 今天
- **09:30** 和平台组站会
- **13:00** 和 Mira 吃午饭（她想改到 *13:30*）
- **16:00** 看牙，`Rua Augusta 112`

> 收件箱里没有急事，只有一件要你拿主意：场地周五前要付订金。

要我把付订金设成日历提醒吗？""",
    """脚本在这里，运行后会打印出最新的那份笔记。

```python
from pathlib import Path

def newest(folder: str, pattern: str = "*.md") -> Path | None:
    files = sorted(Path(folder).expanduser().glob(pattern), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None

print(newest("~/notes"))
```

它会找最近改动过的 `.md` 文件，没有的话返回 `None`。""",
    """三种去的方式比较：

| 方式 | 用时 | 花费 | 备注 |
|:--|--:|--:|:--|
| 火车 | 3 小时 10 分 | €48 | 直达，安静车厢 |
| 飞机 | 1 小时 05 分 | €96 | 另加机场 2 小时 |
| 自驾 | 3 小时 40 分 | €31 | 油费和过路费，自己开 |

想在路上工作的话，火车最合适。时刻表在[这里](https://www.example.com/timetable)。""",
    """好了，摘要写到了 `/notes/2026-11-15.md`：

1. 看了三个未处理的 pull request
2. 回复了 Mira 午饭的事
3. 订好了 16:00 的牙医

- [x] 摘要写好了
- [ ] 发给团队（等你确认）

需要缩短的话告诉我。""",
    "好的，明天 9:00 我提醒你。\n\n还有别的吗？",
]

EARLIER = [
    (-26 * 3600, "in", "telegram", "提醒我续办护照"),
    (-26 * 3600 + 20, "out", "telegram", "记下了，我会在**周一早上**提醒你。"),
    (-5 * 3600, "in", "web", "场地的事，我当时是怎么定的？"),
    (
        -5 * 3600 + 15,
        "out",
        "web",
        "你说选**里斯本**，前提是订金不超过 €500。场地要的是 €450。",
    ),
]


class Thoughtful(ScriptedModel):
    """The scripted model, but it takes a moment, so the page has a "working" state to show."""

    think_s = 2.0

    async def get_response(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(self.think_s)
        return await super().get_response(*args, **kwargs)


class Voice:
    """Stands in for transcription: whatever was said, it heard this.

    代替语音转写：不管说了什么，它听到的都是这句。
    """

    async def transcribe(self, data: bytes, *, mime: str, name: str = "") -> str:
        return "这是录音里说的话"


def scripted(think_s: float, first: int = 0) -> Thoughtful:
    """Each answer is preceded by a look at the agent's memory (so a tool shows in the status).

    每个回答之前，先看一眼 agent 的记忆（这样状态里就能看到有工具在运行）。
    """
    steps: list[Any] = []
    answers = ANSWERS[first % len(ANSWERS) :] + ANSWERS[: first % len(ANSWERS)]
    for index, text in enumerate(itertools.islice(itertools.cycle(answers), 200)):
        looking = function_call(
            "memory", {"command": "view", "path": "/memories"}, call_id=f"look{index}"
        )
        steps += [[looking], [assistant_message(text)]]
    model = Thoughtful(steps)
    model.think_s = think_s
    return model


def open_app(home: Path, args: argparse.Namespace) -> App:
    config = Config(
        agent=AgentConfig(owner_name="Alex"),
        web=WebConfig(
            enabled=True, host=args.host, port=args.port, allowed_hosts=list(args.allow_host)
        ),
        runtime=RuntimeConfig(poll_s=0.1, concurrency=2),
    )
    # 一份剧本：每个问题得到下一个回答
    model = scripted(args.think, args.first)  # one script: each question gets the next answer
    return build_app(
        home=home,
        config=config,
        model_factory=lambda name: model,
        sandbox=SandboxProvider.fixed(None, "演示里不会真的运行命令"),
        read_env=False,
        transcriber=Voice(),
    )


def seed(app: App, bulk: int = 0) -> None:
    """A little history, including an older day, and one action waiting for a yes (once per home).
    `bulk` adds that many plain older messages, to try scrolling back through a long history.

    一小段历史，包括更早的一天，和一个等着确认的操作（每个家目录只做一次）。`bulk` 会加上这么多条普
    通的旧消息，用来试试在很长的历史里往回滚动。
    """
    if app.db.scalar("SELECT COUNT(*) FROM transcript"):
        return
    now = app.clock.now()
    older = [
        (-30 * 3600 - (bulk - i) * 1800, "in" if i % 2 == 0 else "out", "web", f"较早的消息 {i}")
        for i in range(bulk)
    ]
    for offset, direction, channel, text in [*older, *EARLIER]:
        app.db.execute(
            "INSERT INTO transcript(at, direction, channel, kind, text, outbox_id, meta)"
            " VALUES (?, ?, ?, 'message', ?, NULL, '{}')",
            (now + offset, direction, channel, text),
        )
    ask(app, "git -C ~/notes push origin main", "我想把你的笔记推送上去，可以吗？")


def seed_tasks(app: App) -> None:
    """Tasks in every state the page shows: a plan to confirm, one working, one asking, one handed
    back, one done, and a computer task waiting for a yes (once per home; synthetic text only).

    页面会显示的每种状态的任务：一个待确认的计划、一个在执行的、一个在提问的、一个已交回的、一个完成
    的，还有一个等着确认的电脑任务（每个家目录只做一次；只用合成的文字）。
    """
    store = app.orchestration
    if store is None or store.list_agents("owner"):
        return
    deadline = app.clock.now() + 6 * 3600
    codex = store.create_agent("owner", name="家里的 Codex", kind="codex", availability="online")
    cursor = store.create_agent("owner", name="Cursor", kind="cursor", availability="online")
    muse = store.create_agent("owner", name="资料员", kind="muse", availability="online")

    def step(
        agent: dict[str, Any],
        sid: str,
        prompt: str,
        acceptance: str,
        after: list[str] | None = None,
    ):
        return {
            "id": sid,
            "agent_id": agent["agent"]["id"],
            "prompt": prompt,
            "acceptance": acceptance,
            "depends_on": after or [],
        }

    def start(request_id: str, title: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        task = store.create_task(
            "owner", request_id=request_id, title=title, steps=steps, deadline_at=deadline
        )
        return task

    def take(task: dict[str, Any], agent: dict[str, Any]) -> dict[str, Any]:
        store.approve_task(
            task["id"], "owner", revision=task["revision"], plan_hash=task["plan_hash"]
        )
        attempt = store.claim(agent["agent"]["id"], f"demo-{task['id']}", task_id=task["id"])
        return attempt["attempt"]

    def hand_back(attempt: dict[str, Any], agent: dict[str, Any], text: str) -> None:
        store.report_result(
            attempt["attempt_id"],
            agent["agent"]["id"],
            generation=attempt["generation"],
            lease_token=attempt["lease_token"],
            outcome="succeeded",
            text=text,
            artifacts=[],
        )

    done = start(
        "demo-done",
        "归档 10 月账单",
        [step(muse, "s1", "把 10 月的账单按类别归档，写一句总结。", "每一类有合计，总数对得上")],
    )
    attempt = take(done, muse)
    hand_back(
        attempt,
        muse,
        "10 月共 23 张账单，合计 €1,284.60。\n\n- 房租 €720\n- 交通 €96.40\n- 其余 €468.20",
    )
    fresh = store.get_task(done["id"], "owner")
    store.accept_result(
        done["id"],
        "s1",
        "owner",
        attempt_id=attempt["attempt_id"],
        revision=fresh["revision"],
        plan_hash=fresh["plan_hash"],
    )

    working = start(
        "demo-working",
        "核对场地合同里的订金条款",
        [
            step(
                codex,
                "s1",
                "读 ~/contracts/venue.pdf，找出订金金额、期限和退还条件。",
                "三项都有出处",
            )
        ],
    )
    attempt = take(working, codex)
    store.heartbeat(
        attempt["attempt_id"],
        codex["agent"]["id"],
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
    )
    store.report_event(
        attempt["attempt_id"],
        codex["agent"]["id"],
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
        sequence=1,
        event_type="progress",
        data={"text": "合同共 9 页，已读到第 5 页，订金条款在第 3 页。"},
    )

    asking = start(
        "demo-asking",
        "排一下去波尔图的火车",
        [step(muse, "s1", "查 11 月底里斯本到波尔图的直达火车，给出两个班次。", "有时刻和票价")],
    )
    attempt = take(asking, muse)
    store.ask_question(
        attempt["attempt_id"],
        muse["agent"]["id"],
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
        question_id="q1",
        text="你想周五去，还是周六去？",
        choices=["周五", "周六"],
    )

    handed = start(
        "demo-handed",
        "给 Rua Augusta 附近的牙医排个序",
        [
            step(
                cursor,
                "s1",
                "按评价和步行距离，列出 Rua Augusta 112 附近的三家牙医。",
                "三家，各一句理由",
            )
        ],
    )
    attempt = take(handed, cursor)
    hand_back(
        attempt,
        cursor,
        "按步行距离排：\n\n1. **Clínica Baixa**，步行 4 分钟，评价 4.8\n2. **Dr. Sousa**，步行 7 分钟，评价 4.6\n3. **Sorriso Chiado**，步行 11 分钟，评价 4.7\n\n如果只看评价，第三家并不差，但要多走一段路。",
    )

    start(
        "demo-plan",
        "整理本周的会议纪要",
        [
            step(
                codex,
                "s1",
                "读 ~/notes/meetings 下本周的 Markdown，写一页摘要。",
                "一页以内，列出决定和待办",
            ),
            step(cursor, "s2", "检查摘要里的错别字和日期。", "改动用列表写出", after=["s1"]),
        ],
    )

    if app.jobs is not None:
        app.jobs.create_task(
            title="备份笔记目录",
            command="rsync -a ~/notes /Volumes/backup/notes",
            actor_id="owner",
            request_id="demo-backup",
        )


def ask(app: App, command: str, text: str = "要运行这个吗？") -> None:
    """Put an action in front of the owner, the way a paused run does.

    把一个操作放到主人面前，就像一次暂停的运行那样。
    """
    [approval] = app.approvals.create(
        f"demo-{time.time_ns()}", "main", [PendingCall("c1", "shell", command)]
    )
    app.outbox.enqueue(
        session_key="main",
        channel="web",
        text=text,
        kind="approval_request",
        extra={"approval_ids": [approval.id]},
    )


async def serve(app: App, bulk: int = 0) -> None:
    seed(app, bulk)
    seed_tasks(app)
    web = WebChannel(app)
    daemon = Daemon(app, {"web": web}, services=[web])
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, daemon.stop)
    running = asyncio.create_task(daemon.run())
    await daemon.wait_ready()
    while web.listener is None or not web.listener.started:  # noqa: ASYNC110 - nothing to await
        await asyncio.sleep(0.05)
    invite = app.web_auth.invite("demo browser")
    print(f"Open this in a browser (it works once, for {app.config.web.invite_minutes} minutes):")
    print(f"\n    {app.config.web.address.replace('127.0.0.1', 'localhost')}/#pair={invite.code}\n")
    print("Ctrl-C to stop.")
    await running


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--home", default=None)
    parser.add_argument("--allow-host", action="append", default=[], metavar="NAME")
    parser.add_argument("--think", type=float, default=2.0, help="seconds the model 'thinks'")
    parser.add_argument("--ask", metavar="COMMAND", help="ask the owner to allow this command")
    parser.add_argument("--bulk", type=int, default=0, help="seed this many older messages")
    parser.add_argument("--first", type=int, default=0, help="start from this canned answer (0-4)")
    args = parser.parse_args()
    home = Path(args.home or tempfile.mkdtemp(prefix="pa-demo-"))
    app = open_app(home, args)
    try:
        if args.ask:
            ask(app, args.ask)
            print("Asked. It shows on the page within a few seconds.")
        else:
            print(f"Demo home: {home}")
            asyncio.run(serve(app, args.bulk))
    finally:
        app.close()


if __name__ == "__main__":
    main()
