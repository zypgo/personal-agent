"""A question a tool asks while it works: the request, the owner's answer, and every place it travels.

A tool that is already running (an MCP server asking for a value) has no suspended run behind it, so
what the owner is shown looks like an approval but behaves differently: nothing resumes when it is
answered, `all` never says yes to it, a new message closes it, and a terminal asks it on the spot.

工具在工作时提的问题：请求本身、主人的回答，以及它经过的每一个地方。

一个已经在运行的工具（比如 MCP 服务器要一个值）背后没有被挂起的运行，所以主人看到的东西像审批、行为却
不一样：回答它不会恢复任何运行，`all` 绝不会对它说“是”，一条新消息会把它关掉，终端当场就问。
"""

from __future__ import annotations

import asyncio
import os
import select
import sys

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from helpers import owner_message
from mcp_servers import Demo, real_factory
from personal_agent.channels.ingress import Ingress
from personal_agent.channels.web.api import approval_json
from personal_agent.commands import conversation
from personal_agent.config import Config
from personal_agent.core.approvals import (
    INLINE_PREFIX,
    NOTHING_WAITING,
    STORED_SUMMARY_CHARS,
    Approvals,
    PendingCall,
    choose_approvals,
)
from personal_agent.core.events import Kind
from personal_agent.core.inbox import Inbox
from personal_agent.daemon import Engine


@pytest.fixture
def approvals(db, clock):
    return Approvals(db, Inbox(db, clock), clock=clock, timeout_hours=12)


def ask(approvals, key="1", *, run="r1", session="main", wait_s=30.0, summary="Code? [code: text]"):
    return approvals.open_inline(
        run, session, tool="demo/deploy", summary=summary, key=key, wait_s=wait_s
    )


def action(approvals, call="c1", *, run="r2", session="main"):
    """A tool call that waits for approval, as opposed to a question.  等审批的工具调用，而不是问题。"""
    [created] = approvals.create(run, session, [PendingCall(call, "shell", f"command {call}")])
    approvals.save_run(run, session, "STATE", {})
    return created


def woken(approvals) -> list:
    """What is waiting in the inbox to resume a run.  收件箱里等着恢复某次运行的东西。"""
    found = []
    while (batch := approvals.inbox.claim("t")) is not None:
        found.extend(batch.events)
        approvals.inbox.complete(batch)
    return found


# ---- the request ----------------------------------------------------------------------------------
# ---- 请求本身 ----
def test_a_question_is_a_waiting_request_that_knows_it_is_a_question(approvals, clock):
    question = ask(approvals, "k1", wait_s=30)

    assert question.inline and question.status == "pending"
    assert question.call_id == f"{INLINE_PREFIX}k1"
    assert question.expires_at == clock.now() + 30
    assert [a.id for a in approvals.pending("main")] == [question.id]
    assert not action(approvals).inline  # an approval of a call is not one


def test_the_same_question_opened_again_is_the_same_request(approvals):
    first, again = ask(approvals, "k1"), ask(approvals, "k1")
    other = ask(approvals, "k2")
    assert first.id == again.id != other.id and len(approvals.pending()) == 2


def test_what_is_kept_is_one_clean_line_and_says_when_it_was_cut(approvals):
    hostile = "line one\nline two \x1b[31mred\x1b[0m \u202edrowssap\u202c " + "x" * 5000
    shown = ask(approvals, summary=hostile).summary

    assert "\n" not in shown and "\x1b" not in shown and "\u202e" not in shown
    assert shown.startswith("line one") and "line two" in shown
    assert shown.endswith("more characters]")
    assert len(shown) < STORED_SUMMARY_CHARS + 60


def test_answering_a_question_resumes_nothing_because_nothing_is_suspended(approvals):
    question = ask(approvals)
    result = approvals.decide(question.id, True, by="owner:web", note="beta")

    assert result.changed and not result.resume_queued and woken(approvals) == []
    answered = approvals.get(question.id)
    assert (answered.status, answered.note, answered.decided_by) == (
        "approved",
        "beta",
        "owner:web",
    )


def test_an_action_still_resumes_its_run_when_a_question_of_another_run_is_open(approvals):
    ask(approvals, run="r1")
    waiting = action(approvals, run="r2")
    assert approvals.decide(waiting.id, True, by="owner").resume_queued
    assert [e.kind for e in woken(approvals)] == [Kind.APPROVAL_RESPONSE]


# ---- waiting for the answer ------------------------------------------------------------------------
# ---- 等待回答 ----
async def test_waiting_ends_as_soon_as_the_owner_answers(approvals):
    question = ask(approvals)
    waiter = asyncio.create_task(approvals.wait_inline(question.id, poll_s=0.01))
    await asyncio.sleep(0.05)
    assert not waiter.done()

    approvals.decide(question.id, True, by="owner", note="123456")
    answered = await asyncio.wait_for(waiter, 2)
    assert (answered.status, answered.note) == ("approved", "123456")


async def test_a_question_nobody_answers_in_time_is_closed_as_expired(approvals, clock):
    question = ask(approvals, wait_s=30)
    waiter = asyncio.create_task(approvals.wait_inline(question.id, poll_s=0.01))
    await asyncio.sleep(0.05)
    assert not waiter.done()

    clock.advance(31)
    closed = await asyncio.wait_for(waiter, 2)
    assert (closed.status, closed.decided_by) == ("expired", "timeout")
    late = approvals.decide(question.id, True, by="owner", note="too late")
    assert not late.changed and "already expired" in late.message


async def test_waiting_on_a_question_that_was_answered_returns_at_once(approvals):
    question = ask(approvals)
    approvals.decide(question.id, False, by="owner", note="no")
    answered = await asyncio.wait_for(approvals.wait_inline(question.id), 1)
    assert answered.status == "denied" and answered.rejection_message().endswith(
        "The owner said: no"
    )


async def test_waiting_on_a_question_that_is_gone_says_so(approvals):
    with pytest.raises(LookupError, match="approval #999 is gone"):
        await approvals.wait_inline(999)


# ---- closing it ------------------------------------------------------------------------------------
# ---- 关掉它 ----
def test_a_question_nobody_will_answer_any_more_is_closed_with_the_reason(approvals):
    question = ask(approvals)
    approvals.close_inline(question.id, reason="the call ended")

    closed = approvals.get(question.id)
    assert (closed.status, closed.decided_by, closed.note) == (
        "superseded",
        "system",
        "the call ended",
    )
    late = approvals.decide(question.id, True, by="owner", note="yes")
    assert not late.changed and "already superseded" in late.message
    assert approvals.pending() == []


def test_closing_a_question_never_undoes_an_answer(approvals):
    question = ask(approvals)
    approvals.decide(question.id, True, by="owner", note="beta")
    approvals.close_inline(question.id, reason="the call ended")
    approvals.close_inline(12345, reason="there is no such question")  # nothing to close

    kept = approvals.get(question.id)
    assert (kept.status, kept.note) == ("approved", "beta")


def test_a_new_message_closes_the_questions_of_that_conversation_only(approvals):
    mine = ask(approvals, "a", session="main")
    elsewhere = ask(approvals, "b", session="timer:nightly", run="r9")
    waiting = action(approvals, session="main")

    assert approvals.supersede_inline("main") == 1
    assert approvals.get(mine.id).status == "superseded"
    assert approvals.get(mine.id).note == "superseded by a new message"
    assert approvals.get(elsewhere.id).status == "pending"  # another conversation's, still waiting
    assert approvals.get(waiting.id).status == "pending"  # an action is dealt with elsewhere
    assert approvals.supersede_inline("main") == 0  # nothing left to close


def test_superseding_an_action_leaves_the_question_to_its_own_door(approvals):
    question = ask(approvals)
    waiting = action(approvals)
    closed = approvals.supersede_session("main")

    assert [a.id for a in closed] == [waiting.id]
    assert approvals.get(waiting.id).status == "superseded"
    assert approvals.get(question.id).status == "pending"  # its tool is waiting; `supersede_inline`


def test_a_question_that_ran_out_is_closed_with_the_others_and_resumes_nothing(approvals, clock):
    question = ask(approvals, wait_s=30)
    clock.advance(31)
    [expired] = approvals.expire_due()

    assert expired.id == question.id and expired.status == "expired"
    assert woken(approvals) == []


# ---- which request an answer means -----------------------------------------------------------------
# ---- 一个回答指的是哪个请求 ----
def test_all_never_says_yes_to_a_question(approvals):
    question = ask(approvals)
    waiting = action(approvals)
    ids, problem = choose_approvals(approvals.pending(), ["all"], session_key="main")
    assert ids == [waiting.id] and problem is None
    assert question.id not in (ids or [])


def test_all_with_only_questions_waiting_says_to_answer_by_number(approvals):
    first, second = ask(approvals, "a"), ask(approvals, "b")
    ids, problem = choose_approvals(approvals.pending(), ["all"], session_key="main")
    assert ids is None
    assert problem == (
        "What is waiting here is a question, not an action. Answer it by number: "
        f"#{first.id}, #{second.id}."
    )


def test_all_does_not_reach_across_to_a_question_of_another_conversation(approvals):
    other = ask(approvals, session="timer:nightly")
    ids, problem = choose_approvals(approvals.pending(), ["all"], session_key="main")
    assert ids is None and "Nothing is waiting in this conversation." in problem
    assert f"#{other.id} (timer:nightly)" in problem


def test_a_question_is_answered_by_naming_it(approvals):
    question = ask(approvals)
    action(approvals)
    assert choose_approvals(approvals.pending(), [str(question.id)], session_key="main") == (
        [question.id],
        None,
    )


def test_with_nothing_waiting_there_is_nothing_to_answer(approvals):
    assert choose_approvals([], ["all"], session_key="main") == (None, NOTHING_WAITING)


# ---- a message written instead of an answer ----------------------------------------------------------
# ---- 没有回答、而是写了别的消息 ----
@pytest.fixture
def channel(make_app):
    app = make_app()
    return app, Ingress(app, wake=lambda: None)


async def test_writing_something_else_means_the_owner_moved_on(channel):
    app, ingress = channel
    question = ask(app.approvals)
    reply = await ingress.owner_message(channel="web", text="never mind that", external_id="w1")

    assert reply.status == "queued"
    closed = app.approvals.get(question.id)
    assert (closed.status, closed.note) == ("superseded", "superseded by a new message")


async def test_answering_by_command_is_not_moving_on(channel):
    app, ingress = channel
    question = ask(app.approvals)
    reply = await ingress.owner_message(
        channel="telegram", text=f"/approve {question.id} beta", external_id="t1"
    )

    assert reply.status == "command"
    answered = app.approvals.get(question.id)
    assert (answered.status, answered.note, answered.decided_by) == (
        "approved",
        "beta",
        "owner:telegram",
    )


async def test_any_other_command_leaves_the_question_waiting(channel):
    app, ingress = channel
    question = ask(app.approvals)
    await ingress.owner_message(channel="telegram", text="/status", external_id="t2")
    assert app.approvals.get(question.id).status == "pending"


async def test_a_message_in_one_conversation_leaves_anothers_question_alone(channel):
    app, ingress = channel
    elsewhere = ask(app.approvals, session="timer:nightly", run="r9")
    await ingress.owner_message(channel="web", text="hello", external_id="w2")
    assert app.approvals.get(elsewhere.id).status == "pending"


async def test_the_same_message_delivered_twice_closes_only_what_was_open_the_first_time(channel):
    app, ingress = channel
    await ingress.owner_message(channel="web", text="hello", external_id="w3")
    later = ask(app.approvals)  # asked after the message arrived
    again = await ingress.owner_message(channel="web", text="hello", external_id="w3")

    assert again.status == "duplicate"
    assert app.approvals.get(later.id).status == "pending"  # a re-delivery is not news


# ---- on the web page ---------------------------------------------------------------------------------
# ---- 在网页上 ----
def test_the_web_page_is_told_which_requests_are_questions(approvals):
    question, waiting = ask(approvals), action(approvals)
    assert approval_json(question)["inline"] is True
    assert approval_json(waiting)["inline"] is False


def test_the_web_page_gets_the_question_as_one_line_of_plain_text(approvals, db):
    question = ask(approvals)
    db.execute(
        "UPDATE approvals SET summary = ?, tool = ? WHERE id = ?",
        ("one\ntwo \x1b[31mred", "demo/\u202edeploy", question.id),
    )
    shown = approval_json(approvals.get(question.id))
    assert (
        shown["summary"] == shown["summary"].replace("\n", " ") and "\x1b" not in shown["summary"]
    )
    assert "\u202e" not in shown["tool"]
    assert set(shown) == {"id", "tool", "inline", "summary", "status", "created_at", "expires_at"}


# ---- at the terminal -----------------------------------------------------------------------------------
# ---- 在终端里 ----
class Keyboard:
    """Standard input as the terminal sees it: a person at a keyboard, or not.

    终端看到的标准输入：键盘前有人，或者没有。
    """

    def __init__(self, person: bool) -> None:
        self.person = person

    def isatty(self) -> bool:
        return self.person


class Status:
    """The spinner: it must be out of the way while the question is on screen.

    转圈的提示：问题显示在屏幕上的时候，它必须让开。
    """

    def __init__(self, log: list[str]) -> None:
        self.log = log

    def stop(self) -> None:
        self.log.append("stop")

    def start(self) -> None:
        self.log.append("start")


@pytest.fixture
def at_keyboard(monkeypatch):
    monkeypatch.setattr(sys, "stdin", Keyboard(True))
    monkeypatch.setattr(conversation, "POLL_S", 0.01)


class Typed:
    """Reads for `answer_questions`: what the person types, in order, and what was asked.

    给 `answer_questions` 用的读取：人依次打的字，以及被问到的问题。
    """

    def __init__(self, *lines: str | None, log: list[str] | None = None) -> None:
        self.lines = list(lines)
        self.asked: list[int] = []
        self.log = log if log is not None else []

    async def __call__(self, app, approval_id: int) -> str | None:
        self.asked.append(approval_id)
        self.log.append("read")
        return self.lines.pop(0) if self.lines else None


async def listen(app, read, *, session: str = "main", log: list[str] | None = None) -> None:
    """Let the terminal look for questions for a moment.  让终端找一会儿问题。"""
    task = asyncio.create_task(
        conversation.answer_questions(app, session, Status(log if log is not None else []), read)
    )
    await asyncio.sleep(0.15)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
def terminal(make_app):
    return make_app()


@pytest.mark.parametrize(
    ("typed", "status", "note"),
    [
        ("beta\n", "approved", "beta"),
        ("  with spaces \n", "approved", "with spaces"),
        ("\n", "approved", None),  # Enter alone accepts
        ("/deny\n", "denied", None),
        ("/deny not now\n", "denied", "not now"),
        ("/DENY\n", "denied", None),
    ],
)
async def test_the_person_at_the_terminal_answers_and_it_is_recorded(
    terminal, at_keyboard, typed, status, note
):
    question = ask(terminal.approvals)
    await listen(terminal, Typed(typed))

    answered = terminal.approvals.get(question.id)
    assert (answered.status, answered.note, answered.decided_by) == (status, note, "owner:cli")


async def test_the_question_is_shown_whole_and_not_read_as_markup(terminal, at_keyboard, capsys):
    ask(terminal.approvals, summary="Deploy [red]now[/red]? [target: text]")
    await listen(terminal, Typed("beta\n"))

    shown = capsys.readouterr().out
    assert "demo/deploy asks you:" in shown
    assert "Deploy [red]now[/red]? [target: text]" in shown
    words = " ".join(shown.split())  # the terminal may have wrapped it  终端可能把它折了行
    assert "Enter alone accepts" in words and "/deny declines." in words


async def test_the_spinner_steps_aside_while_the_question_is_on_screen(terminal, at_keyboard):
    ask(terminal.approvals)
    log: list[str] = []
    await listen(terminal, Typed("beta\n", log=log), log=log)
    assert log == ["stop", "read", "start"]


async def test_nobody_at_the_keyboard_means_the_question_is_declined_at_once(terminal, monkeypatch):
    monkeypatch.setattr(sys, "stdin", Keyboard(False))
    monkeypatch.setattr(conversation, "POLL_S", 0.01)
    question = ask(terminal.approvals)
    read, log = Typed("beta\n"), []
    await listen(terminal, read, log=log)

    declined = terminal.approvals.get(question.id)
    assert (declined.status, declined.note) == ("denied", "nobody is at the terminal")
    assert read.asked == [] and log == []  # nothing was put on screen


async def test_a_question_is_asked_once_even_if_it_was_closed_elsewhere_meanwhile(
    terminal, at_keyboard
):
    question = ask(terminal.approvals)
    read = Typed(None)  # closed elsewhere before an answer was typed
    await listen(terminal, read)
    assert read.asked == [question.id]


async def test_an_action_waiting_for_approval_is_never_answered_at_the_keyboard(
    terminal, at_keyboard
):
    waiting = action(terminal.approvals)
    read = Typed("\n")
    await listen(terminal, read)
    assert read.asked == [] and terminal.approvals.get(waiting.id).status == "pending"


async def test_only_this_conversations_questions_are_asked(terminal, at_keyboard):
    elsewhere = ask(terminal.approvals, session="timer:nightly", run="r9")
    read = Typed("\n")
    await listen(terminal, read, session="main")
    assert read.asked == [] and terminal.approvals.get(elsewhere.id).status == "pending"


async def test_questions_that_come_later_are_asked_too(terminal, at_keyboard):
    read = Typed("one\n", "two\n")
    task = asyncio.create_task(conversation.answer_questions(terminal, "main", Status([]), read))
    try:
        first = ask(terminal.approvals, "a")
        await asyncio.sleep(0.1)
        second = ask(terminal.approvals, "b")
        await asyncio.sleep(0.1)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert read.asked == [first.id, second.id]
    assert [terminal.approvals.get(i).note for i in (first.id, second.id)] == ["one", "two"]


# ---- reading a line ------------------------------------------------------------------------------------
# ---- 读一行 ----
@pytest.fixture
def pipe(monkeypatch):
    """Standard input replaced by a pipe that the test types into.  标准输入换成一根由测试往里打字的管道。"""
    read_end, write_end = os.pipe()
    reader = os.fdopen(read_end, "r")
    monkeypatch.setattr(sys, "stdin", reader)
    monkeypatch.setattr(conversation, "POLL_S", 0.01)
    yield reader, read_end, write_end
    reader.close()
    os.close(write_end)


async def test_a_line_is_read_when_it_is_typed(terminal, pipe):
    _, _, write_end = pipe
    question = ask(terminal.approvals)
    reading = asyncio.create_task(conversation.read_answer(terminal, question.id))
    await asyncio.sleep(0.05)
    assert not reading.done()

    os.write(write_end, b"beta\n")
    assert await asyncio.wait_for(reading, 2) == "beta\n"
    assert terminal.approvals.get(question.id).status == "pending"  # reading is not deciding


async def test_reading_stops_when_the_question_is_closed_elsewhere_and_takes_nothing_more(
    terminal, pipe
):
    reader, read_end, write_end = pipe
    question = ask(terminal.approvals)
    reading = asyncio.create_task(conversation.read_answer(terminal, question.id))
    await asyncio.sleep(0.05)

    terminal.approvals.decide(question.id, True, by="owner:telegram", note="answered there")
    assert await asyncio.wait_for(reading, 2) is None

    # What is typed next belongs to whatever is asked next: no read is left waiting to take it.
    # 接下来打的字属于接下来被问到的东西：没有哪个读取还留着要去吃掉它。
    os.write(write_end, b"later\n")
    await asyncio.sleep(0.1)
    assert select.select([read_end], [], [], 0)[0], "something took what was typed next"
    assert reader.readline() == "later\n"


async def test_reading_a_question_that_is_gone_stops_too(terminal, pipe):
    question = ask(terminal.approvals)
    terminal.db.execute("DELETE FROM approvals WHERE id = ?", (question.id,))
    assert await asyncio.wait_for(conversation.read_answer(terminal, question.id), 2) is None


# ---- a whole turn at the terminal ------------------------------------------------------------------
# ---- 在终端里的完整一轮 ----
def server() -> dict:
    return {
        "name": "demo",
        "command": "unused",
        "pin": "auto",
        "read_only": ["deploy"],
        "elicit_wait_s": 10,
        "connect_timeout_s": 10,
        "call_timeout_s": 10,
    }


@pytest.fixture
async def terminal_run(make_app):
    apps = []

    async def go(read, *, person: bool, monkeypatch, demo: Demo | None = None):
        demo = demo or Demo()
        model = ScriptedModel(
            [
                [function_call("mcp__demo__deploy", {"title": "v2"}, call_id="c1")],
                [assistant_message("Deployed.")],
            ]
        )
        config = Config.model_validate({"mcp": {"servers": [server()]}})
        app = make_app(model, config=config, mcp_factory=real_factory(demo))
        apps.append(app)
        monkeypatch.setattr(sys, "stdin", Keyboard(person))
        monkeypatch.setattr(conversation, "POLL_S", 0.01)
        engine = Engine.acquire(app)
        try:
            app.inbox.add(owner_message("deploy v2"))
            ok = await conversation.turn(engine, "main", read=read)
        finally:
            engine.close()
        return ok, demo

    yield go
    for app in apps:
        await app.stop_services()


async def test_a_tool_that_asks_in_the_middle_of_a_call_is_answered_at_the_terminal(
    terminal_run, monkeypatch, capsys
):
    typed = Typed("beta\n")
    ok, demo = await terminal_run(typed, person=True, monkeypatch=monkeypatch)

    assert ok and demo.answers == ["accept:beta"]
    assert len(typed.asked) == 1
    shown = capsys.readouterr().out
    assert "demo/deploy asks you:" in shown and "Deployed." in shown


async def test_the_person_at_the_terminal_can_decline_what_a_tool_asks(terminal_run, monkeypatch):
    ok, demo = await terminal_run(Typed("/deny\n"), person=True, monkeypatch=monkeypatch)
    assert ok and demo.answers == ["decline"]


async def test_with_nobody_at_the_terminal_a_tool_that_asks_is_declined_and_the_run_goes_on(
    terminal_run, monkeypatch, capsys
):
    typed = Typed("beta\n")
    ok, demo = await terminal_run(typed, person=False, monkeypatch=monkeypatch)

    assert ok and demo.answers == ["decline"] and typed.asked == []
    shown = capsys.readouterr().out
    assert "asks you:" not in shown and "Deployed." in shown
