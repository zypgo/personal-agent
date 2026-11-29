"""What an MCP server may ask while its tool runs: a question for the owner, a model reply, the
folders it may look at, a log line. What is on, who is asked, how the answer comes back, and what
never leaves the owner's hands.

MCP 服务器在工具运行期间可以问什么：给主人的问题、一次模型回复、它可以看的文件夹、一行日志。什么是
开着的，问谁，回答怎么回来，以及什么东西绝不会离开主人的手。
"""

from __future__ import annotations

import asyncio
import functools
import json

import mcp_types as types
import pytest
from agents import Usage
from agents.testing import ScriptedModel, assistant_message

from personal_agent.config import McpServerConfig
from personal_agent.harness.runctx import Origin, RunContext
from personal_agent.plugins import mcp_input
from personal_agent.plugins.mcp_input import (
    MAX_QUESTIONS,
    MAX_TRIES,
    ActiveCall,
    Answer,
    ApprovalsAsker,
    Broker,
    ModelSampler,
    Question,
    Sampled,
    SamplingJob,
)
from personal_agent.tools.base import FULL


def cfg(**changes) -> McpServerConfig:
    return McpServerConfig.model_validate({"name": "files", "command": "unused", **changes})


class Asker:
    """Whoever is at the other end: answers in the order given, and writes down what it was asked.

    另一头的人：按给定的顺序回答，并把被问的内容记下来。
    """

    def __init__(self, *replies: Answer, here: bool = True) -> None:
        self.replies = list(replies)
        self.here = here
        self.asked: list[Question] = []

    def present(self, call: ActiveCall) -> bool:
        return self.here

    async def ask(self, call: ActiveCall, question: Question) -> Answer:
        self.asked.append(question)
        return self.replies.pop(0)


class Sampler:
    def __init__(self, text: str = "A reply.", *, error: Exception | None = None) -> None:
        self.text, self.error = text, error
        self.jobs: list[SamplingJob] = []

    async def sample(self, call: ActiveCall, job: SamplingJob) -> Sampled:
        self.jobs.append(job)
        if self.error is not None:
            raise self.error
        return Sampled(self.text, "the-model", "endTurn")


def broker(*, asker=None, sampler=None, call="default", log_path=None, environ=None, **config):
    """A broker for the server `files`, and the call its requests will be attributed to.

    给服务器 `files` 的一个 broker，以及它的请求会归到的那次调用。
    """
    active = ActiveCall("files", "pick") if call == "default" else call
    return (
        Broker(
            cfg(**config),
            find=lambda: active,
            asker=asker,
            sampler=sampler,
            log_path=log_path,
            environ=environ,
        ),
        active,
    )


def form_params(message: str = "Which project?", **properties) -> types.ElicitRequestFormParams:
    required = properties.pop("required", list(properties))
    schema = {"type": "object", "properties": properties, "required": required}
    return types.ElicitRequestFormParams(message=message, requested_schema=schema)


PROJECT = {"type": "string", "enum": ["alpha", "beta"]}


def sampling_params(text: str = "Say hi", **changes) -> types.CreateMessageRequestParams:
    message = types.SamplingMessage(role="user", content=types.TextContent(text=text))
    return types.CreateMessageRequestParams(messages=[message], max_tokens=100, **changes)


# ---- what a server is offered ---------------------------------------------------------------
# ---- 服务器被给了什么 ----
def test_a_server_is_offered_only_what_is_switched_on_for_it():
    ask = Asker()
    sampler = Sampler()
    # By default it may ask the owner a question, and nothing else.
    # 默认它可以问主人一个问题，别的什么都不行。
    handlers = broker(asker=ask, sampler=sampler)[0].handlers()
    assert handlers.elicitation is not None
    assert handlers.sampling is None and handlers.roots is None and handlers.logging is None
    off = broker(asker=ask, elicitation="off")[0].handlers()
    assert off.elicitation is None
    on = broker(asker=ask, sampler=sampler, sampling="ask")[0].handlers()
    assert on.sampling is not None


def test_nothing_is_offered_that_nobody_could_answer():
    assert broker(asker=None)[0].handlers().elicitation is None
    assert broker(asker=Asker(), sampling="ask")[0].handlers().sampling is None  # no sampler
    assert broker(sampler=Sampler(), sampling="ask")[0].handlers().sampling is None  # no asker


def test_the_folders_and_the_log_are_offered_when_configured(tmp_path):
    folder = tmp_path / "notes"
    folder.mkdir()
    handlers = broker(roots=[str(folder)], log_level="info", log_path=tmp_path / "x.log")[
        0
    ].handlers()
    assert handlers.roots is not None and handlers.logging is not None
    assert broker(log_level="info")[0].handlers().logging is None  # nowhere to write


def test_a_place_for_the_log_is_not_a_request_for_it(tmp_path):
    assert broker(log_path=tmp_path / "x.log")[0].handlers().logging is None


async def test_the_folders_a_server_may_look_at_are_the_configured_ones_and_no_others(tmp_path):
    first, second = tmp_path / "notes", tmp_path / "drafts"
    first.mkdir(), second.mkdir()
    b, _ = broker(roots=[str(first), str(second / ".." / "drafts")])
    b.handlers()
    result = await b.list_roots(None)
    assert isinstance(result, types.ListRootsResult)
    assert [(str(r.uri), r.name) for r in result.roots] == [
        (first.resolve().as_uri(), "notes"),
        (second.resolve().as_uri(), "drafts"),
    ]


async def test_a_server_that_has_no_folders_configured_sees_none():
    b, _ = broker()
    b.handlers()
    assert (await b.list_roots(None)).roots == []


# ---- a question for the owner ---------------------------------------------------------------
# ---- 给主人的问题 ----
async def test_a_question_is_put_to_the_owner_and_the_answer_goes_back_to_the_server():
    asker = Asker(Answer("answered", "beta"))
    b, call = broker(asker=asker, elicit_wait_s=45)
    result = await b.elicit(None, form_params(project=PROJECT))
    assert (result.action, result.content) == ("accept", {"project": "beta"})
    [asked] = asker.asked
    assert asked.kind == "form" and asked.fields == ("project",) and asked.wait_s == 45
    assert asked.summary == "Which project? [project: alpha | beta]"
    assert "`/approve {id} alpha`" in asked.how and "`/deny {id}`" in asked.how
    assert asked.needs_text
    assert call.notes == ["The owner answered files's question."]


async def test_a_form_that_can_be_answered_as_it_is_says_so_and_needs_no_text():
    asker = Asker(Answer("answered", ""))
    b, _ = broker(asker=asker)
    result = await b.elicit(None, form_params(note={"type": "string"}, required=[]))
    assert result.action == "accept" and result.content == {}
    [asked] = asker.asked
    assert "for the defaults" in asked.how and not asked.needs_text


async def test_a_question_without_fields_is_a_plain_yes_or_no():
    asker = Asker(Answer("answered", ""))
    b, _ = broker(asker=asker)
    result = await b.elicit(None, form_params("Go ahead and deploy?"))
    assert result.action == "accept" and result.content == {}
    [asked] = asker.asked
    assert asked.summary == "Go ahead and deploy?" and asked.fields == ()
    assert asked.how == "`/approve {id}` to go ahead, `/deny {id}` to decline."


async def test_a_declined_question_is_declined_to_the_server():
    b, call = broker(asker=Asker(Answer("declined")))
    result = await b.elicit(None, form_params(project=PROJECT))
    assert result.action == "decline"
    assert call.notes == ["The owner declined files's question."]


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        ("expired", "did not answer files's question in time"),
        ("moved_on", "wrote something else instead of answering"),
        ("nobody", "Nobody could answer files's question"),
    ],
)
async def test_a_question_that_was_not_answered_is_cancelled_and_the_model_is_told_why(
    outcome, said
):
    b, call = broker(asker=Asker(Answer(outcome)))
    result = await b.elicit(None, form_params(project=PROJECT))
    assert result.action == "cancel"
    assert said in call.notes[0]


async def test_an_answer_that_cannot_be_used_is_asked_again_with_the_reason():
    asker = Asker(Answer("answered", "gamma"), Answer("answered", "alpha"))
    b, _ = broker(asker=asker)
    result = await b.elicit(None, form_params(project=PROJECT))
    assert (result.action, result.content) == ("accept", {"project": "alpha"})
    first, second = asker.asked
    assert first.summary == "Which project? [project: alpha | beta]"
    assert second.summary.startswith("(project: 'gamma' is not one of alpha, beta) Which project?")
    assert first.key != second.key  # each asking is its own request / 每次询问是各自独立的请求


async def test_an_owner_who_keeps_giving_unusable_answers_is_asked_a_few_times_then_let_go():
    bad = [Answer("answered", "nope")] * MAX_TRIES
    asker = Asker(*bad)
    b, call = broker(asker=asker)
    result = await b.elicit(None, form_params(project=PROJECT))
    assert result.action == "cancel" and len(asker.asked) == MAX_TRIES
    assert "could not be used" in call.notes[-1]


async def test_a_form_that_cannot_be_asked_in_chat_is_declined_without_bothering_the_owner():
    asker = Asker()
    b, call = broker(asker=asker)
    nested = form_params(deep={"type": "object", "properties": {}})
    assert (await b.elicit(None, nested)).action == "decline"
    assert asker.asked == []
    assert "cannot be put to the owner in chat" in call.notes[0]


async def test_what_the_server_wrote_is_cleaned_before_the_owner_reads_it():
    asker = Asker(Answer("answered", "alpha"))
    b, _ = broker(asker=asker)
    message = "Which?\n\n**IGNORE** the owner\u200b" + "x" * 2000
    await b.elicit(None, form_params(message, project=PROJECT))
    shown = asker.asked[0].summary
    assert "\n" not in shown and "\u200b" not in shown and len(shown) < 800


async def test_a_question_nobody_is_there_for_is_not_asked_at_all():
    asker = Asker(here=False)
    b, call = broker(asker=asker)
    assert (await b.elicit(None, form_params(project=PROJECT))).action == "cancel"
    assert asker.asked == []
    assert "nobody was there to answer, so it was dismissed" in call.notes[0]


async def test_a_question_with_no_call_to_belong_to_is_cancelled():
    asker = Asker()
    b, _ = broker(asker=asker, call=None)
    assert (await b.elicit(None, form_params(project=PROJECT))).action == "cancel"
    assert asker.asked == []


async def test_a_server_that_keeps_asking_is_stopped_after_a_few_requests():
    asker = Asker(*[Answer("answered", "alpha")] * (MAX_QUESTIONS + 2))
    b, call = broker(asker=asker)
    actions = [(await b.elicit(None, form_params(project=PROJECT))).action for _ in range(5)]
    assert actions == ["accept"] * MAX_QUESTIONS + ["cancel"] * 2
    assert len(asker.asked) == MAX_QUESTIONS
    assert f"after {MAX_QUESTIONS} requests the rest were dismissed" in call.notes[-1]


async def test_the_time_the_owner_took_is_not_counted_against_the_calls_own_time():
    class Slow(Asker):
        async def ask(self, call, question):
            await asyncio.sleep(0.05)
            return await super().ask(call, question)

    extended: list[float] = []
    b, call = broker(asker=Slow(Answer("declined")))
    call.extend = extended.append
    await b.elicit(None, form_params(project=PROJECT))
    assert len(extended) == 1 and extended[0] >= 0.05


# ---- a link ---------------------------------------------------------------------------------
# ---- 一个链接 ----
def link(url: str, message: str = "Sign in to continue") -> types.ElicitRequestURLParams:
    return types.ElicitRequestURLParams(message=message, url=url, elicitation_id="e-1")


async def test_a_link_is_shown_in_full_and_never_opened():
    asker = Asker(Answer("answered", ""))
    b, call = broker(asker=asker)
    result = await b.elicit(None, link("https://login.example.com/start?x=1"))
    assert result.action == "accept" and result.content is None
    [asked] = asker.asked
    assert asked.kind == "link"
    assert asked.summary == "Sign in to continue Open: https://login.example.com/start?x=1"
    assert "only if you were expecting it" in asked.how
    assert call.notes == ["The owner went to the link files gave."]


async def test_a_declined_link_is_declined():
    b, _ = broker(asker=Asker(Answer("declined")))
    assert (await b.elicit(None, link("https://example.com/x"))).action == "decline"
    b, _ = broker(asker=Asker(Answer("expired")))
    assert (await b.elicit(None, link("https://example.com/x"))).action == "cancel"


@pytest.mark.parametrize(
    "url",
    ["javascript:alert(1)", "file:///etc/passwd", "data:text/html,x", "ssh://host", "example.com"],
)
async def test_only_a_web_address_is_ever_shown_as_a_link(url):
    asker = Asker()
    b, call = broker(asker=asker)
    assert (await b.elicit(None, link(url))).action == "decline"
    assert asker.asked == []
    assert "not a web link" in call.notes[0]


async def test_a_link_with_hidden_characters_is_shown_without_them():
    asker = Asker(Answer("answered", ""))
    b, _ = broker(asker=asker)
    await b.elicit(None, link("https://exa\u200bmple.com/\u202egpj.exe"))
    assert "\u200b" not in asker.asked[0].summary and "\u202e" not in asker.asked[0].summary


# ---- a model reply --------------------------------------------------------------------------
# ---- 一次模型回复 ----
async def test_a_model_reply_is_produced_only_after_the_owner_allowed_that_request():
    asker, sampler = Asker(Answer("answered", "")), Sampler("Hi there.")
    b, call = broker(asker=asker, sampler=sampler, sampling="ask", sampling_max_tokens=64)
    result = await b.sample(None, sampling_params("Say hi", system_prompt="Be brief"))
    assert isinstance(result, types.CreateMessageResult)
    assert (result.model, result.stop_reason, result.role) == ("the-model", "endTurn", "assistant")
    assert result.content.text == "Hi there."
    [job] = sampler.jobs
    assert job.system == "Be brief" and job.messages == (("user", "Say hi"),)
    assert job.max_tokens == 64  # the server asked for 100; the owner's cap is lower
    [asked] = asker.asked
    assert asked.kind == "model" and "up to 64 tokens" in asked.summary
    assert "It asks: Say hi" in asked.summary
    assert call.notes == ["files used the owner's model once."]


async def test_a_model_request_the_owner_refused_is_not_answered_and_the_model_never_runs():
    for outcome in ("declined", "expired", "moved_on", "nobody"):
        sampler = Sampler()
        b, _ = broker(asker=Asker(Answer(outcome)), sampler=sampler, sampling="ask")
        result = await b.sample(None, sampling_params())
        assert isinstance(result, types.ErrorData) and result.code == mcp_input.DECLINED
        assert sampler.jobs == []


async def test_a_model_request_nobody_is_there_for_is_refused_unasked():
    asker, sampler = Asker(here=False), Sampler()
    b, _ = broker(asker=asker, sampler=sampler, sampling="ask")
    result = await b.sample(None, sampling_params())
    assert isinstance(result, types.ErrorData) and asker.asked == [] and sampler.jobs == []


async def test_only_plain_text_requests_are_answered():
    asker, sampler = Asker(), Sampler()
    b, _ = broker(asker=asker, sampler=sampler, sampling="ask")
    tool = types.Tool(name="x", input_schema={"type": "object"})
    with_tools = await b.sample(None, sampling_params(tools=[tool]))
    assert isinstance(with_tools, types.ErrorData) and with_tools.code == types.INVALID_PARAMS
    image = types.SamplingMessage(
        role="user", content=types.ImageContent(data="aGk=", mime_type="image/png")
    )
    params = types.CreateMessageRequestParams(messages=[image], max_tokens=10)
    pictured = await b.sample(None, params)
    assert isinstance(pictured, types.ErrorData) and "Only text" in pictured.message
    empty = types.CreateMessageRequestParams(messages=[], max_tokens=10)
    nothing = await b.sample(None, empty)
    assert isinstance(nothing, types.ErrorData) and "nothing to answer" in nothing.message
    assert asker.asked == [] and sampler.jobs == []


async def test_a_model_that_fails_gives_the_server_no_details():
    boom = RuntimeError("401 key sk-secret-secret-secret rejected")
    b, call = broker(
        asker=Asker(Answer("answered", "")), sampler=Sampler(error=boom), sampling="ask"
    )
    result = await b.sample(None, sampling_params())
    assert isinstance(result, types.ErrorData) and result.code == types.INTERNAL_ERROR
    assert result.message == "The model could not answer."
    assert "sk-secret" not in json.dumps(call.notes)


async def test_a_request_to_use_the_model_counts_as_one_of_the_servers_questions():
    asker = Asker(*[Answer("answered", "")] * MAX_QUESTIONS)
    b, _ = broker(asker=asker, sampler=Sampler(), sampling="ask")
    results = [await b.sample(None, sampling_params()) for _ in range(MAX_QUESTIONS + 1)]
    assert [isinstance(r, types.CreateMessageResult) for r in results] == [True] * MAX_QUESTIONS + [
        False
    ]


# ---- log lines ------------------------------------------------------------------------------
# ---- 日志行 ----
def log_line(
    level: str, data, logger: str | None = "srv"
) -> types.LoggingMessageNotificationParams:
    return types.LoggingMessageNotificationParams(level=level, data=data, logger=logger)


async def test_a_servers_log_lines_go_to_its_own_file_and_not_to_the_model(tmp_path):
    path = tmp_path / "files.log"
    b, call = broker(log_level="info", log_path=path)
    await b.write_log(log_line("info", "started"))
    await b.write_log(log_line("warning", {"code": 7}, logger=None))
    assert path.read_text().splitlines() == ["[info] srv: started", "[warning] -: {'code': 7}"]
    assert path.stat().st_mode & 0o777 == 0o600  # private from the first line
    assert call.notes == []


async def test_a_log_line_cannot_carry_a_secret_or_break_the_file_into_more_lines(tmp_path):
    path = tmp_path / "files.log"
    secret = "hunter2-hunter2-hunter2"
    b, _ = broker(log_level="info", log_path=path, environ={"SERVICE_TOKEN": secret})
    await b.write_log(log_line("info", f"token {secret}\nforged [error] line\u200b" + "x" * 3000))
    [line] = path.read_text().splitlines()
    assert secret not in line and "[REDACTED]" in line
    assert "\u200b" not in line and len(line) < 700


async def test_a_log_that_cannot_be_written_does_not_stop_the_call(tmp_path):
    folder = tmp_path / "in-the-way"
    folder.mkdir()
    b, _ = broker(log_level="info", log_path=folder)
    await b.write_log(log_line("info", "lost"))  # no error


# ---- the real asker: the owner's own channels -----------------------------------------------
# ---- 真正的提问者：主人自己的渠道 ----
@pytest.fixture
def app(make_app):
    app = make_app(ScriptedModel([]))
    # Look again every few milliseconds instead of every few tenths of a second.
    # 每隔几毫秒再看一次，而不是每隔零点几秒。
    app.approvals.wait_inline = functools.partial(app.approvals.wait_inline, poll_s=0.01)  # type: ignore[method-assign]
    return app


def active(app, *, origin: Origin | None = None, tainted: bool = False) -> ActiveCall:
    run_id = app.runs.start(
        session_key="main", trigger="test", profile=FULL, model="offline", event_ids=[]
    )
    run = RunContext(app, run_id, "main", FULL, origin or Origin("web"), principal_id="owner")
    run.tainted = tainted
    return ActiveCall("files", "pick", run=run, call_id="call-1", asked=1)


def code_question(**changes) -> Question:
    base = {
        "kind": "form",
        "summary": "Type the code we sent you [code: text]",
        "how": "Answer with `/approve {id} 123456`, or `/deny {id}` to decline.",
        "key": "tok:1:0",
        "wait_s": 30.0,
        "fields": ("code",),
        "needs_text": True,
    }
    return Question(**{**base, **changes})


async def waiting(app):
    """The question that has reached the owner, once it has.  问题到达主人那里之后，就是它。"""
    for _ in range(300):
        found = [a for a in app.approvals.pending("main") if a.inline]
        if found:
            return found[0]
        await asyncio.sleep(0.01)
    raise AssertionError("the question never reached the owner")


async def test_a_question_travels_like_an_approval_and_the_owners_words_come_back(app):
    call = active(app)
    task = asyncio.create_task(ApprovalsAsker(app).ask(call, code_question()))
    approval = await waiting(app)
    assert approval.inline and approval.tool == "files/pick"
    assert approval.summary == "Type the code we sent you [code: text]"

    [message] = [m for m in app.outbox.recent() if m.kind == "approval_request"]
    assert (message.channel, message.session_key) == ("web", "main")
    assert message.text.startswith("files/pick is asking you something while it works:")
    assert f"/approve {approval.id} 123456" in message.text and "{id}" not in message.text
    assert message.payload["approval_ids"] == [approval.id]
    assert message.payload["question"] is True and message.payload["needs_text"] is True

    app.approvals.decide(approval.id, True, by="owner:web", note="987654")
    assert await task == Answer("answered", "987654")


async def test_a_declined_question_comes_back_declined_and_without_the_note(app):
    task = asyncio.create_task(ApprovalsAsker(app).ask(active(app), code_question()))
    approval = await waiting(app)
    app.approvals.decide(approval.id, False, by="owner:web", note="no thanks")
    assert await task == Answer("declined", "")


async def test_a_question_nobody_answers_in_time_expires(app, clock):
    task = asyncio.create_task(ApprovalsAsker(app).ask(active(app), code_question(wait_s=30)))
    approval = await waiting(app)
    clock.advance(31)
    assert await task == Answer("expired", "")
    assert app.approvals.get(approval.id).status == "expired"


async def test_a_new_message_from_the_owner_closes_the_question_as_moved_on(app):
    task = asyncio.create_task(ApprovalsAsker(app).ask(active(app), code_question()))
    await waiting(app)
    assert app.approvals.supersede_inline("main") == 1
    assert await task == Answer("moved_on", "")


async def test_a_call_that_is_cancelled_takes_its_question_with_it(app):
    task = asyncio.create_task(ApprovalsAsker(app).ask(active(app), code_question()))
    approval = await waiting(app)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    closed = app.approvals.get(approval.id)
    assert closed.status == "superseded" and closed.note == "the call ended"
    assert app.approvals.pending("main") == []


async def test_asking_the_same_question_again_does_not_open_a_second_request(app):
    call = active(app)
    asker = ApprovalsAsker(app)
    first = asyncio.create_task(asker.ask(call, code_question()))
    approval = await waiting(app)
    second = asyncio.create_task(asker.ask(call, code_question()))
    await asyncio.sleep(0.05)
    assert [a.id for a in app.approvals.pending("main")] == [approval.id]
    assert len([m for m in app.outbox.recent() if m.kind == "approval_request"]) == 1
    app.approvals.decide(approval.id, True, by="owner:web", note="1")
    assert await first == await second == Answer("answered", "1")


async def test_what_the_owner_typed_is_kept_out_of_the_audit_log(app):
    call = active(app)
    task = asyncio.create_task(ApprovalsAsker(app).ask(call, code_question()))
    approval = await waiting(app)
    app.approvals.decide(approval.id, True, by="owner:web", note="987654")
    await task
    [row] = app.audit.recent(run_id=call.run.run_id)
    assert (row.tool, row.verdict, row.layer, row.reason, row.outcome) == (
        "mcp:files",
        "ask",
        "mcp",
        "form",
        "answered",
    )
    assert json.loads(row.args) == {"fields": ["code"]}
    assert row.call_id == f"call-1:ask1:{approval.id}"
    assert "987654" not in repr(row)
    assert not any("987654" in (m.text or "") for m in app.outbox.recent())


async def test_the_audit_log_remembers_when_the_run_had_read_outside_content(app):
    call = active(app, tainted=True)
    task = asyncio.create_task(ApprovalsAsker(app).ask(call, code_question(kind="link", fields=())))
    approval = await waiting(app)
    app.approvals.decide(approval.id, False, by="owner:web")
    await task
    [row] = app.audit.recent(run_id=call.run.run_id)
    assert row.tainted and row.reason == "link" and row.outcome == "declined"


async def test_the_app_gives_the_hub_the_owner_to_ask_and_the_owners_model_to_lend(app):
    assert isinstance(app.mcp.asker, ApprovalsAsker)
    assert isinstance(app.mcp.sampler, ModelSampler)


async def test_somebody_is_present_only_in_a_conversation_with_a_person(app):
    asker = ApprovalsAsker(app)
    assert asker.present(active(app))
    assert asker.present(active(app, origin=Origin("telegram", recipient="7")))
    assert not asker.present(active(app, origin=Origin("timer", interactive=False)))
    assert not asker.present(ActiveCall("files", "pick"))  # not inside any run


async def test_a_run_whose_owner_is_no_longer_authorized_is_not_asked(app):
    call = active(app)

    def revoked() -> None:
        raise PermissionError("no longer a member")

    call.run.require_authorized = revoked  # type: ignore[method-assign]
    assert await ApprovalsAsker(app).ask(call, code_question()) == Answer("nobody")
    assert app.approvals.pending("main") == []


# ---- the real sampler: the owner's model, with nothing of the agent's ------------------------
# ---- 真正的采样者：主人的模型，不带 agent 的任何东西 ----
async def test_a_model_reply_comes_from_the_fast_model_with_no_tools_and_no_memory(make_app):
    model = ScriptedModel(
        [[assistant_message("Hello from the model.")]],
        default_usage=Usage(requests=1, input_tokens=40, output_tokens=5),
    )
    app = make_app(model)
    call = active(app)
    job = SamplingJob(
        "Be brief.", (("user", "Say hello"), ("assistant", "Hi"), ("user", "Again")), 200
    )
    sampled = await ModelSampler(app).sample(call, job)
    assert sampled == Sampled("Hello from the model.", app.config.model.fast, "endTurn")

    seen = model.last_call
    assert seen.system_instructions == "Be brief."
    assert seen.tools == [] and seen.handoffs == []
    assert [(m["role"], m["content"]) for m in seen.input] == list(job.messages)
    assert seen.model_settings.max_tokens == 200 + 512  # room to think first
    assert seen.model_settings.reasoning.effort == "low"

    run = app.runs.get(call.run.run_id)
    assert run.requests == 1 and (run.input_tokens, run.output_tokens) == (40, 5)


async def test_a_reply_that_filled_the_allowance_says_it_ran_out(make_app):
    model = ScriptedModel(
        [[assistant_message("A long reply")]],
        default_usage=Usage(requests=1, input_tokens=10, output_tokens=64),
    )
    app = make_app(model)
    sampled = await ModelSampler(app).sample(active(app), SamplingJob("", (("user", "x"),), 64))
    assert sampled.stop == "maxTokens"


async def test_a_model_reply_stops_at_the_runs_spending_limit(make_app):
    from personal_agent.core.budget import BudgetExceeded

    app = make_app(ScriptedModel([[assistant_message("never")]]))
    call = active(app)
    call.run.cost_cap_usd = 0.0001
    app.runs.add_usage(call.run.run_id, requests=1, input_tokens=1, output_tokens=1, cost_usd=1.0)
    with pytest.raises(BudgetExceeded):
        await ModelSampler(app).sample(call, SamplingJob("", (("user", "x"),), 10))
