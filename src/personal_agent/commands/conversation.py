"""Talking to the agent from the terminal: one question, or a chat, and answering what it asks.

This is the part of the command line that runs the agent, so it imports the runtime. The command
modules import it only inside the command that needs it (see `common.py`).

Who runs the agent is decided by `Engine`: this process, if nothing else does, or the background
service, in which case this process hands the message over and waits for the answer.

在终端里和 agent 说话：问一个问题，或者聊一段，并回答它提的问题。

这是命令行里运行 agent 的那部分，所以它要导入运行时。命令模块只在需要它的命令内部才导入它（见
`common.py`）。

谁来运行 agent，由 `Engine` 决定：如果没有别人在运行，就是这个进程；否则是后台服务，这时这个进程把消
息交过去，等待回答。
"""

from __future__ import annotations

import asyncio
import atexit
from collections.abc import Callable, Coroutine
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any

from rich.markup import escape
from rich.panel import Panel

from personal_agent.channels.cli import CliChannel
from personal_agent.commands import views
from personal_agent.commands.common import console, echo, say, warn
from personal_agent.core.approvals import (
    APPROVED,
    DENIED,
    NOTHING_WAITING,
    choose_approvals,
    elsewhere,
    split_targets,
)
from personal_agent.core.dispatcher import Dispatcher
from personal_agent.core.events import Kind, NewEvent
from personal_agent.daemon import Engine

if TYPE_CHECKING:
    from personal_agent.app import App

RunTurn = Callable[[Coroutine[Any, Any, bool]], bool]
"""Runs one turn to its end: `asyncio.run`, or the chat loop's own event loop."""

HELP_TEXT = """\
/new              start a fresh conversation (the old one stays in the log)
/status           what is queued, what ran, what it cost
/approvals        actions waiting for your yes or no
/approve [N|all]  allow a waiting action
/deny [N|all]     refuse it; add a few words after the number to tell the agent why
/memory           show the agent's memory directory
/runs             recent runs
/help             this list
/exit             leave (Ctrl-D works too)"""


# ---- one turn ----------------------------------------------------------------------------
# ---- 一轮 ----
def submit(app: App, text: str, session_key: str) -> int:
    """Put the owner's message in the inbox (and the transcript), and say which event it is.

    把主人的消息放进收件箱（和对话记录），并说明它是哪个事件。
    """
    with app.db.tx():
        added = app.inbox.add(
            NewEvent(
                source="cli", kind=Kind.MESSAGE, session_key=session_key, payload={"text": text}
            )
        )
        app.transcript.add_in("cli", text)
    return added.id


async def turn(engine: Engine, session_key: str, event_id: int | None = None) -> bool:
    """Get everything ready in a session processed, then show what the agent said.

    Returns False if the message could not be handled (the reason has been printed). With a
    background service running, "processed" means the service did it and we waited.

    把一个会话里准备好的一切处理完，再显示 agent 说了什么。

    如果消息没法处理，返回 False（原因已经打印出来了）。后台服务在运行时，“处理完”指的是服务做了，我
    们在等。
    """
    app = engine.app
    dispatcher = Dispatcher(app, {"cli": CliChannel(console)})

    async def show() -> None:
        await dispatcher.deliver_once()

    with console.status("[dim]thinking...[/dim]"):
        results = await engine.settle(session_key, tick=show)
    ok = True
    for result in results:
        if result.failure is not None:
            ok = False
            say(f"[red]Error:[/red] {escape(result.failure.user_hint or result.failure.summary)}")
    await dispatcher.deliver_once()
    if event_id is not None and not engine.inline:
        ok = _service_handled(app, event_id)
    return ok


def _service_handled(app: App, event_id: int) -> bool:
    event = app.inbox.get(event_id)
    if event is None or event["status"] == "done":
        return True
    if event["status"] == "dead":
        say(f"[red]Error:[/red] {escape(str(event['last_error'] or 'it failed'))}")
    else:
        warn("The agent could not finish this yet; the background service will retry.")
    return False


def ask_once(app: App, text: str, session_key: str) -> bool:
    """`pa ask`: one message, one answer. False if it could not be answered.

    `pa ask`：一条消息，一个回答。回答不了就返回 False。
    """
    with Engine.acquire(app) as engine:
        event_id = submit(app, text, session_key)
        return asyncio.run(turn(engine, session_key, event_id))


# ---- approvals ---------------------------------------------------------------------------
# ---- 审批 ----
def answer_approvals(
    engine: Engine,
    approve: bool,
    targets: list[str],
    note: str | None,
    run: RunTurn,
    *,
    session_key: str | None = None,
) -> bool:
    """Record the owner's answer, then let the paused runs continue (here, or in the service).

    `session_key` is the conversation `all` refers to (none: everything waiting). False if
    something that was asked for did not happen: no such request, one that was already answered
    or has expired, or an unclear request. That nothing was waiting is not a failure.

    记下主人的回答，然后让暂停的运行继续（在这里，或者在服务里）。

    `session_key` 是 `all` 所指的那个对话（不填：所有在等的）。如果要求的某件事没有发生，就返回
    False：没有这个请求、请求已经被回答过或已过期，或者请求不清楚。没有任何东西在等，不算失败。
    """
    app = engine.app
    ids, problem = choose_approvals(app.approvals.pending(), targets, session_key=session_key)
    if problem:
        colour = "dim" if problem == NOTHING_WAITING else "yellow"
        say(f"[{colour}]{escape(problem)}[/{colour}]")
    if ids is None:
        return problem == NOTHING_WAITING
    resume: list[str] = []
    done = True
    wanted = APPROVED if approve else DENIED
    for approval_id in ids:
        result = app.approvals.decide(approval_id, approve, by="owner:cli", note=note)
        colour = "green" if result.changed else "yellow"
        say(f"[{colour}]{escape(result.message)}[/{colour}]")
        # Said twice is still said; an unknown, expired or contradicted request is not done.
        # 说两遍也算说过了；一个未知的、已过期的或前后矛盾的请求，则没有执行。
        done = done and (result.approval is not None and result.approval.status == wanted)
        if result.resume_queued and result.approval is not None:
            resume.append(result.approval.session_key)
    if "all" in targets and (left := app.approvals.pending()):
        say(f"[yellow]Still waiting elsewhere: {escape(elsewhere(left))}.[/yellow]")
    for resumed_session in dict.fromkeys(resume):
        run(turn(engine, resumed_session))
    return done


def decide(app: App, approve: bool, words: list[str], note: str | None) -> bool:
    """`pa approve` and `pa deny`: `words` are request numbers, `all`, and maybe a reason. False
    if something that was asked for did not happen (the exit status says so).

    `pa approve` 和 `pa deny`：`words` 是请求编号、`all`，也可能还有一个理由。如果要求的某件事没有发
    生，就返回 False（退出状态会说明这一点）。
    """
    targets, trailing = split_targets(words)
    with Engine.acquire(app) as engine:
        return answer_approvals(engine, approve, targets, note or trailing, asyncio.run)


def _remind_of_approvals(app: App) -> None:
    waiting = app.approvals.pending()
    if waiting:
        warn(
            f"{len(waiting)} action(s) are waiting for your answer: "
            "/approvals to see them, /approve or /deny to answer."
        )


# ---- the chat ----------------------------------------------------------------------------
# ---- 聊天 ----
def enable_history(app: App) -> None:
    """Arrow-up recalls what was typed in earlier chats (kept in the agent's home, private).

    按向上箭头，可以调出之前聊天里输入过的内容（保存在 agent 的家目录里，是私有的）。
    """
    try:
        import readline
    except ImportError:  # pragma: no cover - Windows
        return
    history = app.paths.home / ".chat_history"
    try:
        readline.read_history_file(history)
    except OSError:
        pass
    readline.set_history_length(1000)
    atexit.register(lambda: _save_history(readline, history))


def _save_history(readline: ModuleType, history: Path) -> None:
    try:
        readline.write_history_file(history)
        history.chmod(0o600)
    except OSError:
        pass


def chat_loop(app: App, session_key: str, read_line: Callable[[str], str] = input) -> None:
    """The interactive loop. One event loop for the whole conversation, so the HTTP connection
    pool is reused, and Ctrl-C cancels only the running turn.

    交互循环。整段对话共用一个事件循环，所以 HTTP 连接池可以复用，Ctrl-C 只取消正在运行的那一轮。
    """
    with Engine.acquire(app) as engine:
        # MCP 服务器在两条消息之间保持开着；_chat 会把它们关掉
        engine.keep_services = True  # MCP servers stay up between messages; _chat closes them
        _chat(engine, session_key, read_line)


def _chat(engine: Engine, session_key: str, read_line: Callable[[str], str]) -> None:
    app = engine.app
    where = "" if engine.inline else " · background service"
    console.print(
        Panel(
            f"[bold]{escape(app.config.agent.name)}[/bold] · model {escape(app.config.model.main)}"
            f" · session '{escape(session_key)}'{where}\n"
            "[dim]/help for commands, Ctrl-D to leave[/dim]",
            expand=False,
        )
    )
    with asyncio.Runner() as runner:
        try:
            # Anything the agent wanted to say while you were away.
            # 你不在的时候，agent 想说的任何话。
            runner.run(Dispatcher(app, {"cli": CliChannel(console)}).deliver_once())
            _remind_of_approvals(app)
            while True:
                try:
                    line = read_line("you> ").strip()
                except (EOFError, KeyboardInterrupt):
                    console.print()
                    break
                if not line:
                    continue
                try:
                    if line.startswith("/"):
                        if not _slash(engine, line, session_key, runner.run):
                            break
                        continue
                    event_id = submit(app, line, session_key)
                    runner.run(turn(engine, session_key, event_id))
                except KeyboardInterrupt:
                    _interrupted(engine, session_key)
        finally:
            runner.run(app.stop_services())


def _interrupted(engine: Engine, session_key: str) -> None:
    if engine.inline:
        dropped = engine.app.inbox.drop_pending(session_key, "interrupted by the owner")
        say(f"[dim]interrupted ({dropped} message(s) dropped)[/dim]")
    else:
        say(
            "[dim]Stopped waiting. The background service is still working on it; "
            "the answer will be shown when you next open the chat.[/dim]"
        )


def _slash(engine: Engine, line: str, session_key: str, run: RunTurn) -> bool:
    """Handle a /command. Returns False to leave the chat.

    处理一条 /命令。返回 False 表示离开聊天。
    """
    app = engine.app
    words = line.split()
    command = words[0].lower()
    if command in ("/exit", "/quit"):
        return False
    if command == "/help":
        say(HELP_TEXT)
    elif command == "/new":
        app.sessions.clear(session_key)
        say("[dim]Started a fresh conversation.[/dim]")
    elif command == "/status":
        views.show_status(app)
    elif command == "/memory":
        echo(app.memory.view("/memories"))
    elif command == "/runs":
        views.show_runs(app, 8)
    elif command == "/approvals":
        views.show_approvals(app, include_decided=False)
    elif command in ("/approve", "/deny"):
        targets, note = split_targets(words[1:])
        answer_approvals(engine, command == "/approve", targets, note, run, session_key=session_key)
    else:
        say(f"[yellow]Unknown command {escape(command)}.[/yellow] Try /help.")
    return True
