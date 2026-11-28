"""Terminal channel: prints the agent's messages.  终端渠道：把 agent 的消息打印出来。"""

from __future__ import annotations

from rich.console import Console
from rich.markup import escape

from personal_agent.core.outbox import OutMessage
from personal_agent.security.sanitize import strip_invisible
from personal_agent.terminal import SafeConsole


class CliChannel:
    name = "cli"

    def __init__(self, console: Console | None = None) -> None:
        self.console = console or SafeConsole()

    async def send(self, message: OutMessage) -> None:
        console = self.console
        # Cleaned here as well as by the console: a console someone passes in need not be a safe one.
        # 这里也要清理一遍，不能只靠控制台：别人传进来的控制台，不一定安全。
        text = strip_invisible(message.text)
        if message.kind == "notice":
            console.print(f"[dim]{escape(text)}[/dim]")
        else:
            # Imported when something is printed: the Markdown renderer and its parser are
            # about 5 MB that a server nobody types into never needs.
            # 要打印东西时才导入：Markdown 渲染器和它的解析器大约 5 MB，没人在上面打字的服务器永远用不上。
            from rich.markdown import Markdown

            prefix = "[bold red]urgent[/bold red] " if message.urgency == "urgent" else ""
            if prefix:
                console.print(prefix, end="")
            console.print(Markdown(text))
        console.print()
