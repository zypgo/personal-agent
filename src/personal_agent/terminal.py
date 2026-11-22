"""The terminal, made safe to show text the agent did not write.

What the terminal prints can come from outside: a message the agent was told to pass on, a note it
kept after reading a web page, a command it was asked to run, a file's name. A terminal acts on
what it is given: an escape sequence can clear the screen, move the cursor up over the line that
asked for approval and print another in its place, or change the title. Text that hides or
reorders itself (a right-to-left override) shows a command's end before its start.

So every segment of text that passes through this console has those characters removed on its way
out, after Rich has made its own styling (which it writes as escape sequences too, and which is
left alone). Nothing has to remember to clean what it prints.

终端，让它可以安全地显示不是 agent 写的文字。

终端打印的东西可能来自外部：agent 被告知要转达的一条消息、读过网页之后留下的一条笔记、被要求运行的一
条命令、一个文件的名字。终端会按拿到的东西行事：一个转义序列，可以清屏、把光标移到上面请求批准的那一
行之上，在原处打印另一行，或者改标题。把自己藏起来或重排自己的文字（一个从右到左的覆盖字符），会让一
条命令的结尾显示在开头之前。

所以经过这个控制台的每一段文字，在输出的路上都会去掉这些字符，是在 Rich 做完它自己的样式之后（它也用
转义序列来写，这些保持不动）。不用任何地方记着去清理它打印的东西。
"""

from __future__ import annotations

from collections.abc import Iterable

from rich.console import Console, ConsoleOptions, RenderableType
from rich.segment import Segment

from personal_agent.security.sanitize import strip_invisible


class SafeConsole(Console):
    """A `rich` console that shows text and nothing else: whatever in it would hide, reorder or
    drive the terminal is dropped (see `strip_invisible`), in every way of printing.

    一个只显示文字、别的什么都不显示的 `rich` 控制台：文字里任何会隐藏、重排或驱动终端的东西都会被丢
    掉（见 `strip_invisible`），每一种打印方式都一样。
    """

    def render(
        self, renderable: RenderableType, options: ConsoleOptions | None = None
    ) -> Iterable[Segment]:
        for segment in super().render(renderable, options):
            if segment.control or not segment.text:
                yield segment  # Rich's own cursor and style codes / Rich 自己的光标和样式代码
                continue
            clean = strip_invisible(segment.text)
            yield segment if clean == segment.text else Segment(clean, segment.style, None)
