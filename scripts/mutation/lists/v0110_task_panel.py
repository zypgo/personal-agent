"""Mutations for 0.11.0: what the chat's task panel shows about a task, taken from the server.

Run: uv run python scripts/mutation/run.py scripts/mutation/lists/v0110_task_panel.py
Format and meaning: scripts/mutation/run.py.

The panel and the decision cards are drawn in the browser (their tests are in tests/js, which this
runner does not mutate). What the server hands them is checked here; every entry breaks one line of
one of two things, and the listed tests must then fail:

- `progress:` the last thing a running step said about itself, which the row of a running task
  shows: it is the newest line, flattened onto one line, cut short, asked for only while the
  attempt is still going, and put on the status card of the task and nowhere else;
- `labels:` the names the server gives the buttons of a card are the ones the page shows on them, so
  the assistant, which reads these cards, tells a person the button that is really there.

Names start with the area.

0.11.0 里聊天任务面板向服务器要的东西：一个正在运行的步骤最后说的那句话（取最新的一句、压成一行、
截短、只在这次尝试还在进行时才要、只放在任务自己的状态卡上），以及卡片按钮的名字和页面上显示的一致
（助手读这些卡片，所以告诉人的按钮名要是真的有的那个）。浏览器里画面的部分，测试在 tests/js，这个
工具不对它们做变异。每一条改坏一行，列出的测试必须因此失败。
"""

# ruff: noqa

STORE = "src/personal_agent/orchestration/store.py"
ASSISTANT = "src/personal_agent/assistant.py"

T_PANEL = ["tests/test_threads.py"]

M = [
    # ---- what a running step last said --------------------------------------------------------------
    # ---- 一个正在运行的步骤最后说了什么 ----
    (
        "progress: the newest line is the one that is kept",
        STORE,
        "WHERE attempt_id=? AND event_type='worker.progress' ORDER BY id DESC LIMIT 1",
        "WHERE attempt_id=? AND event_type='worker.progress' ORDER BY id ASC LIMIT 1",
        T_PANEL,
    ),
    (
        "progress: the line is flattened onto one line",
        STORE,
        'said[attempt_id] = " ".join(text.split())[:200]',
        "said[attempt_id] = text[:200]",
        T_PANEL,
    ),
    (
        "progress: the line is cut short",
        STORE,
        'said[attempt_id] = " ".join(text.split())[:200]',
        'said[attempt_id] = " ".join(text.split())[:2000]',
        T_PANEL,
    ),
    (
        "progress: a step that has handed in has said its piece",
        ASSISTANT,
        'if step.get("attempt") and step["attempt"]["state"] in {"claimed", "running"}',
        'if step.get("attempt")',
        T_PANEL,
    ),
    (
        "progress: the status card of the task carries it",
        ASSISTANT,
        '"task": _with_progress(standing.get(task["id"], task), said),',
        '"task": standing.get(task["id"], task),',
        T_PANEL,
    ),
    # ---- the names of the buttons --------------------------------------------------------------------
    # ---- 按钮的名字 ----
    (
        "labels: the plan is approved with the words the page shows",
        ASSISTANT,
        '[("approve", "批准并派发"), ("cancel", "取消计划")]',
        '[("approve", "确认并派发"), ("cancel", "取消计划")]',
        T_PANEL,
    ),
    (
        "labels: the plan is cancelled with the words the page shows",
        ASSISTANT,
        '[("approve", "批准并派发"), ("cancel", "取消计划")]',
        '[("approve", "批准并派发"), ("cancel", "取消这项计划")]',
        T_PANEL,
    ),
    (
        "labels: a result is turned down with the words the page shows",
        ASSISTANT,
        'actions.append(("reject", "不通过"))',
        'actions.append(("reject", "未通过"))',
        T_PANEL,
    ),
]
