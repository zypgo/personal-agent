"""The list of unfinished tasks that every run starts from.

Work that takes several wake-ups keeps a progress file in state/tasks/ (what is done, what is next,
where things are). Only this list is put in front of the model; it opens a file when it takes the
task up again. The list is built here, not by the model, so it is always as current as the files
and costs the same few lines however many tasks have ever been finished.

每次运行都从它开始的未完成任务列表。

需要好几次唤醒才能做完的工作，会在 state/tasks/ 里保留一个进度文件（做完了什么、下一步是什么、东西在
哪里）。放在模型面前的只有这份列表；它重新接手任务时才会打开文件。列表是在这里构建的，不是模型建的，
所以它总是和文件一样新，而且不管做完过多少任务，都只占同样的几行。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from personal_agent.security.sanitize import strip_invisible

FINISHED = (
    "done",
    "finished",
    "complete",
    "completed",
    "closed",
    "cancelled",
    "canceled",
    "abandoned",
)
"""A task whose `status:` line starts with one of these words is over; it is not listed any more."""
_FINISHED_RE = re.compile(r"(?i)(?:" + "|".join(FINISHED) + r")\b")
# `^[ \t]*` and not `^\s*`: with the flag for lines, `\s*` runs over every blank line to the end of
# the text from each line start, which is quadratic in a note that is mostly empty lines.
# 用 `^[ \t]*` 而不是 `^\s*`：带着按行匹配的标志时，`\s*` 会从每一行的开头一路跨过所有空行直到文本结
# 尾，对于一篇大部分是空行的笔记，这是平方级的开销。
_STATUS_LINE = re.compile(r"(?im)^[ \t]*(?:[-*>][ \t]*)?\**status\**\s*:\s*\**\s*(.+?)\s*$")
_TITLE_LINE = re.compile(r"(?m)^[ \t]*#+\s*(.+?)\s*$")


@dataclass(frozen=True)
class TaskHead:
    name: str
    text: str
    modified_at: float


def task_index(notes: Iterable[TaskHead], limit: int, virtual_dir: str) -> str:
    """Render unfinished tasks from logical memory snapshots, newest first.

    Only each file's first 4096 characters participate in its title/status. `virtual_dir` is
    where the model finds omitted notes. The caller supplies current contents, including
    committed changes whose files have not yet been projected.

    从逻辑上的记忆快照渲染未完成的任务，最新的在前。

    每个文件只有前 4096 个字符参与它的标题和状态。`virtual_dir` 是模型找到被省略的笔记的地方。调用方
    提供当前的内容，包括那些已提交、但文件还没有投影的改动。
    """
    if limit <= 0:
        return ""
    found: list[tuple[float, str]] = []
    finished = 0
    for note in notes:
        head = note.text[:4096]
        status = _label(_STATUS_LINE.search(head), 100)
        if _FINISHED_RE.match(status):
            finished += 1
            continue
        title = _label(_TITLE_LINE.search(head), 80) or note.name.removesuffix(".md")
        line = f"- tasks/{note.name}: {title}" + (f" [status: {status}]" if status else "")
        found.append((note.modified_at, line))
    if not found:
        return ""
    found.sort(key=lambda item: (-item[0], item[1]))
    lines = [line for _, line in found[:limit]]
    if len(found) > limit:
        lines.append(f"[{len(found) - limit} more unfinished tasks are in {virtual_dir}/]")
    if finished:
        lines.append(f"[{finished} finished tasks are in {virtual_dir}/ and not listed]")
    return "\n".join(lines)


def _label(match: re.Match[str] | None, limit: int) -> str:
    """One short line of plain text out of a file the model wrote (and so is only data).

    从模型写的文件（所以只是数据）里取出一小行纯文本。
    """
    if match is None:
        return ""
    text = " ".join(strip_invisible(match.group(1)).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
