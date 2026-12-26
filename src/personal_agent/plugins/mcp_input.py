"""What an MCP server may ask of the agent while one of its tools runs.

Until now a server could only answer. The current protocol lets it ask, in the middle of a call:

* **a question for the owner** (elicitation): "which project?", "type the code we just sent you",
  or "open this link to sign in";
* **a model reply** (sampling), when the server wants some text written but has no model of its own;
* **the folders it may look at** (roots);
* and it may write log lines.

Each of these is something a server *takes* from the owner. A model reply and the folders are off
unless the owner turned them on for that server. A question is on by default (`elicitation = "ask"`,
switched off with `"off"`), but it is only ever put to the owner, and only while the owner is there:
the owner is the one who answers.

* A question reaches the owner on the channel they are using, as a numbered request like an approval
  (`/approve 12 staging`, `/deny 12`), and the tool waits, for as long as `elicit_wait_s` allows. The
  wait is not counted against the call's own time limit. A question nobody is there to answer
  (a scheduled run, a webhook) is not asked: the server is told it was dismissed.
* A link is shown, never opened, with its address in full. Answering means "I did that".
* A model reply is only produced after the owner allowed that very request, from a model with no
  tools and none of the agent's memory, within `sampling_max_tokens`, and it is counted in the
  budget like any other model call.
* The values the owner types are sent to that server and to nobody else: they are not written to the
  conversation, the audit log or the model's context (the audit log keeps the names of the fields).

MCP 服务器在其工具运行的过程中，可以向 agent 要什么。

以前，服务器只能回答。现在的协议允许它在一次调用中途发问：

* **给主人的问题**（elicitation）：“哪个项目？”“输入刚发给你的验证码”，或者“打开这个链接来登录”；
* **一次模型回复**（sampling）：服务器想要一段文字，但自己没有模型；
* **它可以看的文件夹**（roots）；
* 还可以写日志。

每一样都是服务器从主人那里*拿*的东西。模型回复和文件夹是关的，除非主人给那个服务器打开了。问题默认是开
的（`elicitation = "ask"`，写成 `"off"` 就关掉），但它只会问主人，而且只在主人在场的时候问：回答的人是
主人：

* 问题以带编号的请求的形式，送到主人正在用的渠道上，和审批一样（`/approve 12 staging`、
  `/deny 12`），工具在等，最长等到 `elicit_wait_s`。等的时间不算在这次调用自己的时限里。一个没人能回
  答的问题（定时任务、webhook）不会被问：服务器会被告知它被驳回了。
* 链接只展示，绝不打开，并完整写出地址。回答的意思是“我做完了”。
* 只有主人允许了那一次具体请求之后，才会产生模型回复，用的是一个没有工具、也不带 agent 任何记忆的模
  型，不超过 `sampling_max_tokens`，并像任何别的模型调用一样计入预算。
* 主人输入的值只发给那个服务器，不发给任何别人：不会写进对话、审计日志或模型的上下文（审计日志只保留
  字段的名字）。
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import os
import uuid
from collections.abc import Callable, Mapping
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

import mcp_types as types

from personal_agent.config import McpServerConfig
from personal_agent.core.approvals import (
    APPROVED,
    DENIED,
    EXPIRED,
    STORED_SUMMARY_CHARS,
    listing,
    plain,
)
from personal_agent.plugins.mcp_conn import Handlers
from personal_agent.plugins.mcp_form import FormProblem, parse_form
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import clipped, one_line, strip_invisible

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.harness.runctx import RunContext
    from personal_agent.plugins.mcp_tasks import TaskOrigin, TaskStore

log = logging.getLogger(__name__)

MAX_QUESTIONS = 3
"""Questions (and model requests) one call may put to the owner. A server that keeps asking is
stuck, or is trying something."""
MAX_TRIES = 3
"""Times one question is asked again because the answer could not be used."""
MESSAGE_CHARS = 600
SNIPPET_CHARS = 300
LOG_LINE_CHARS = 600
DECLINED = -1
"""The error code the specification gives for "the user rejected the request"."""


# ---- the call a request belongs to --------------------------------------------------------------
# ---- 一个请求属于哪次调用 ----
def _standalone() -> None:
    """An unbound callback can never authorize a managed tool call."""
    if ACTIVE.get() is not None:
        raise PermissionError("Missing MCP call binding")


@dataclass
class ActiveCall:
    """A tool call in flight, as seen by what the server asks while it runs.

    一次正在进行的工具调用，从服务器在它运行期间提出的请求这一侧来看。
    """

    server: str
    tool: str
    run: RunContext | None = None
    call_id: str = ""
    """The model's own id for the call, which the audit log knows it by."""
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    asked: int = 0
    notes: list[str] = field(default_factory=list)
    """What happened to the server's requests, in words for the model. Product text, not the
    server's: the model is told so that it can explain why the result is what it is."""
    extend: Callable[[float], None] = lambda seconds: None
    """Give the call more time: it was waiting for the owner, which is not the server being slow."""
    require_current: Callable[[], None] = _standalone
    task_store: TaskStore | None = None
    task_origin: TaskOrigin | None = None
    receipt_ref: str | None = None
    wait_scope: asyncio.Timeout | None = None
    owner_wait_s: float = 0.0
    reserved_wait_s: float = 0.0
    last_owner_credit: float = 0.0
    check_task: Callable[[], None] | None = None
    effect_state: Literal["not_started", "acknowledged", "unknown"] | None = None

    def check(self) -> None:
        self.require_current()
        if self.check_task is not None:
            self.check_task()


ACTIVE: ContextVar[ActiveCall | None] = ContextVar("mcp_active_call", default=None)
"""The call this task is making. Set for requests that arrive inside the call's own task (the
2026-07-28 protocol); older connections answer from another task, where the Hub must find a unique caller."""


@dataclass(frozen=True)
class Question:
    kind: Literal["form", "link", "model"]
    summary: str
    """What is asked, on one line, in the server's words (cleaned)."""
    how: str
    """How to answer, with `{id}` for the request's number. Product text."""
    key: str
    wait_s: float
    fields: tuple[str, ...] = ()
    needs_text: bool = False
    """The answer has to be written (a form with something required): a bare "yes" is not one."""


Outcome = Literal["answered", "declined", "expired", "moved_on", "nobody"]


@dataclass(frozen=True)
class Answer:
    outcome: Outcome
    text: str = ""
    """What the owner wrote after the number, if anything. Meant for the server only."""


class Asker(Protocol):
    """Whoever puts a question to the owner and brings the answer back."""

    def present(self, call: ActiveCall) -> bool:
        """Whether there is someone to ask.  有没有人可以问。"""
        ...

    async def ask(self, call: ActiveCall, question: Question) -> Answer: ...


@dataclass(frozen=True)
class SamplingJob:
    system: str
    messages: tuple[tuple[str, str], ...]
    max_tokens: int


@dataclass(frozen=True)
class Sampled:
    text: str
    model: str
    stop: str = "endTurn"


class Sampler(Protocol):
    async def sample(self, call: ActiveCall, job: SamplingJob) -> Sampled: ...


def _plain(text: Any, limit: int) -> str:
    return clipped(one_line(strip_invisible(str(text or ""), formatting=True)), limit)


# ---- the four callbacks of one server ------------------------------------------------------------
# ---- 一个服务器的四个回调 ----
class Broker:
    """Builds what one server may ask for, from that server's configuration.

    根据一个服务器的配置，构建它可以要的东西。
    """

    def __init__(
        self,
        cfg: McpServerConfig,
        *,
        find: Callable[[], ActiveCall | None],
        asker: Asker | None = None,
        sampler: Sampler | None = None,
        log_path: Path | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self.cfg = cfg
        self._find = find
        self._asker = asker
        self._sampler = sampler
        self._log_path = log_path
        self._environ = environ
        self._roots: list[types.Root] = []

    def handlers(self) -> Handlers:
        """Only what is switched on; the rest is not even advertised to the server.

        只有打开了的；其余的，连对服务器声明都不会声明。
        """
        cfg = self.cfg
        handlers = Handlers()
        if cfg.elicitation == "ask" and self._asker is not None:
            handlers.elicitation = self.elicit
        if cfg.sampling == "ask" and self._asker is not None and self._sampler is not None:
            handlers.sampling = self.sample
        if cfg.roots:
            self._roots = []
            for entry in cfg.roots:
                path = Path(entry).expanduser().resolve()
                self._roots.append(types.Root(uri=path.as_uri(), name=path.name or str(path)))
            handlers.roots = self.list_roots
        if cfg.log_level and self._log_path is not None:
            handlers.logging = self.write_log
        return handlers

    # ---- asking ------------------------------------------------------------------------------
    # ---- 提问 ----
    def _current(self, call: ActiveCall) -> bool:
        try:
            call.check()
            return call.server == self.cfg.name and self._find() is call
        except Exception:
            return False

    async def _ask(self, call: ActiveCall, question: Question) -> Answer:
        assert self._asker is not None
        if not self._current(call):
            return Answer("nobody")
        # Reserve before awaiting the owner. Return the unused allowance immediately,
        # even on cancellation. Concurrent callbacks share a single bounded allowance.
        loop = asyncio.get_running_loop()
        started = loop.time()
        remaining = (
            MAX_QUESTIONS * self.cfg.elicit_wait_s - call.owner_wait_s - call.reserved_wait_s
        )
        reserve = min(question.wait_s, remaining)
        if reserve <= 0:
            return Answer("expired")
        scope = call.wait_scope
        if scope is not None and (when := scope.when()) is not None:
            if scope.expired() or when <= started:
                return Answer("expired")
            scope.reschedule(when + reserve)
        call.reserved_wait_s += reserve
        try:
            async with asyncio.timeout(reserve):
                result = await self._asker.ask(call, dataclasses.replace(question, wait_s=reserve))
        except TimeoutError:
            result = Answer("expired")
        finally:
            ended = loop.time()
            spent = min(ended - max(started, call.last_owner_credit), reserve)
            call.last_owner_credit = ended
            call.reserved_wait_s -= reserve
            call.owner_wait_s += spent
            call.extend(spent)
            if scope is not None and not scope.expired() and (when := scope.when()) is not None:
                # Legacy callbacks may finish after the enclosing call has left its timeout.
                with suppress(RuntimeError):
                    scope.reschedule(when - reserve)
        return result if self._current(call) else Answer("nobody")

    def _can_ask(self, call: ActiveCall | None, what: str) -> ActiveCall | None:
        """The call the request belongs to, if the owner can be asked about it now.

        这个请求所属的调用，如果现在可以就它去问主人的话。
        """
        if call is None or not self._current(call):
            return None
        if self._asker is None or not self._asker.present(call):
            call.notes.append(
                f"{call.server} asked for {what}, but nobody was there to answer, so it was dismissed."
            )
            return None
        if call.asked >= MAX_QUESTIONS:
            call.notes.append(
                f"{call.server} kept asking for things; after {MAX_QUESTIONS} requests the rest "
                "were dismissed."
            )
            return None
        call.asked += 1
        return call

    async def elicit(
        self, context: Any, params: types.ElicitRequestParams
    ) -> types.ElicitResult | types.ErrorData:
        call = self._can_ask(self._find(), "an answer from the owner")
        if call is None:
            return types.ElicitResult(action="cancel")
        if isinstance(params, types.ElicitRequestURLParams):
            return await self._link(call, params)
        return await self._form(call, params)

    async def _form(
        self, call: ActiveCall, params: types.ElicitRequestFormParams
    ) -> types.ElicitResult:
        try:
            form = parse_form(params.requested_schema)
        except (ValueError, TypeError, OverflowError, RecursionError):
            call.notes.append(
                f"{call.server} asked a question that cannot be put to the owner in chat."
            )
            return types.ElicitResult(action="decline")
        message = _plain(params.message, MESSAGE_CHARS)
        base = f"{message} [{form.describe()}]" if form.fields else message
        if not form.fields:
            how = "`/approve {id}` to go ahead, `/deny {id}` to decline."
        elif form.answerable_as_is:
            how = (
                f"`/approve {{id}} {form.example()}` to answer, `/approve {{id}}` for the defaults, "
                "`/deny {id}` to decline."
            )
        else:
            how = f"Answer with `/approve {{id}} {form.example()}`, or `/deny {{id}}` to decline."
        summary = base
        request_no = call.asked
        for attempt in range(MAX_TRIES):
            if len(plain(summary)) > STORED_SUMMARY_CHARS:
                call.notes.append(f"{call.server} asked a question too long to show in full.")
                return types.ElicitResult(action="decline")
            reply = await self._ask(
                call,
                Question(
                    "form",
                    summary,
                    how,
                    f"{call.token}:{request_no}:{attempt}",
                    self.cfg.elicit_wait_s,
                    form.names,
                    needs_text=bool(form.fields) and not form.answerable_as_is,
                ),
            )
            if reply.outcome == "declined":
                call.notes.append(f"The owner declined {call.server}'s question.")
                return types.ElicitResult(action="decline")
            if reply.outcome != "answered":
                call.notes.append(_unanswered(call.server, reply.outcome))
                return types.ElicitResult(action="cancel")
            try:
                values = form.read(reply.text)
                accepted = types.ElicitResult(action="accept", content=cast("Any", values))
            except FormProblem as exc:
                summary = f"({exc}) {base}"
                continue
            except (ValueError, TypeError, OverflowError, RecursionError):
                break
            call.notes.append(f"The owner answered {call.server}'s question.")
            return accepted
        call.notes.append(f"The owner's answers to {call.server}'s question could not be used.")
        return types.ElicitResult(action="cancel")

    async def _link(
        self, call: ActiveCall, params: types.ElicitRequestURLParams
    ) -> types.ElicitResult:
        url = strip_invisible(params.url, formatting=True).strip()
        if len(url) > 500 or not url.lower().startswith(("https://", "http://")):
            call.notes.append(
                f"{call.server} asked the owner to open an address that is not a web link."
            )
            return types.ElicitResult(action="decline")
        reply = await self._ask(
            call,
            Question(
                "link",
                f"{_plain(params.message, MESSAGE_CHARS)} Open: {url}",
                "Open the link only if you were expecting it. When you have finished, "
                "`/approve {id}`; `/deny {id}` declines.",
                f"{call.token}:{call.asked}:0",
                self.cfg.elicit_wait_s,
            ),
        )
        if reply.outcome == "answered":
            call.notes.append(f"The owner went to the link {call.server} gave.")
            return types.ElicitResult(action="accept")
        if reply.outcome == "declined":
            call.notes.append(f"The owner declined to open {call.server}'s link.")
            return types.ElicitResult(action="decline")
        call.notes.append(_unanswered(call.server, reply.outcome))
        return types.ElicitResult(action="cancel")

    # ---- a model reply ----------------------------------------------------------------------
    # ---- 一次模型回复 ----
    async def sample(
        self, context: Any, params: types.CreateMessageRequestParams
    ) -> types.CreateMessageResult | types.CreateMessageResultWithTools | types.ErrorData:
        refused = types.ErrorData(code=DECLINED, message="The owner did not allow this request.")
        if self._sampler is None or params.tools or params.tool_choice is not None:
            return types.ErrorData(
                code=types.INVALID_PARAMS, message="Only plain text requests are supported here."
            )
        job = _job(params, self.cfg.sampling_max_tokens)
        if isinstance(job, str):
            return types.ErrorData(code=types.INVALID_PARAMS, message=job)
        call = self._can_ask(self._find(), "a reply from the owner's model")
        if call is None:
            return refused
        shown = _plain(job.messages[-1][1], SNIPPET_CHARS) if job.messages else ""
        reply = await self._ask(
            call,
            Question(
                "model",
                f"wants me to write something with my model (up to {job.max_tokens} tokens). "
                f"It asks: {shown}",
                "`/approve {id}` lets it, `/deny {id}` refuses.",
                f"{call.token}:{call.asked}:0",
                self.cfg.elicit_wait_s,
            ),
        )
        if reply.outcome != "answered":
            call.notes.append(f"The owner did not allow {call.server} to use the model.")
            return refused
        if not self._current(call):
            return refused
        try:
            sampled = await self._sampler.sample(call, job)
        except Exception as exc:
            log.warning("sampling for %s failed: %s", call.server, type(exc).__name__)
            call.notes.append(f"The model could not answer {call.server}'s request.")
            return types.ErrorData(code=types.INTERNAL_ERROR, message="The model could not answer.")
        if not self._current(call):
            return refused
        call.notes.append(f"{call.server} used the owner's model once.")
        return types.CreateMessageResult(
            role="assistant",
            content=types.TextContent(text=sampled.text),
            model=sampled.model,
            stop_reason=sampled.stop,
        )

    # ---- folders and log lines ---------------------------------------------------------------
    # ---- 文件夹和日志行 ----
    async def list_roots(self, context: Any) -> types.ListRootsResult | types.ErrorData:
        call = self._find()
        return types.ListRootsResult(
            roots=self._roots if call is not None and self._current(call) else []
        )

    async def write_log(self, params: types.LoggingMessageNotificationParams) -> None:
        """A server's own log lines go to its private log file, never to the model.

        服务器自己的日志行写进它的私有日志文件，绝不给模型。
        """
        if self._log_path is None:
            return
        text = redact(_plain(params.data, LOG_LINE_CHARS), known_secret_values(self._environ))
        name = _plain(params.logger or "-", 40)
        try:
            # Private from the first line, like the log of a program this client starts.
            # 从第一行起就是私有的，和这个客户端启动的程序的日志一样。
            descriptor = os.open(self._log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(descriptor, "a", encoding="utf-8", errors="replace") as handle:
                handle.write(f"[{params.level}] {name}: {text}\n")
        except OSError:
            log.debug("could not write the log of %s", self.cfg.name, exc_info=True)


def _unanswered(server: str, outcome: str) -> str:
    if outcome == "expired":
        return f"The owner did not answer {server}'s question in time, so it was dismissed."
    if outcome == "moved_on":
        return f"The owner wrote something else instead of answering {server}'s question."
    return f"Nobody could answer {server}'s question, so it was dismissed."


def _job(params: types.CreateMessageRequestParams, cap: int) -> SamplingJob | str:
    messages: list[tuple[str, str]] = []
    for message in params.messages:
        parts = message.content if isinstance(message.content, list) else [message.content]
        texts = []
        for part in parts:
            if not isinstance(part, types.TextContent):
                return "Only text can be sampled here."
            texts.append(part.text)
        messages.append((message.role, "\n".join(texts)))
    if not messages:
        return "There was nothing to answer."
    return SamplingJob(
        system=params.system_prompt or "",
        messages=tuple(messages),
        max_tokens=max(1, min(int(params.max_tokens), cap)),
    )


# ---- the real asker and sampler: the owner's channels and the owner's model --------------------
# ---- 真正的提问者和采样者：主人的渠道和主人的模型 ----
class ApprovalsAsker:
    """Asks through the approvals, so the question travels the way an approval does: to Telegram,
    DingTalk, the web page or the terminal, answered with `/approve N …` or a button.

    通过审批来提问，所以问题走的路和审批一样：送到 Telegram、钉钉、网页或终端，用 `/approve N …` 或按
    钮来回答。
    """

    def __init__(self, app: App) -> None:
        self.app = app

    def present(self, call: ActiveCall) -> bool:
        run = call.run
        return run is not None and run.origin.interactive

    async def ask(self, call: ActiveCall, question: Question) -> Answer:
        run = call.run
        assert run is not None
        app = self.app
        try:
            call.check()
            run.require_authorized()
        except Exception:
            return Answer("nobody")
        if len(plain(question.summary)) > STORED_SUMMARY_CHARS:
            return Answer("nobody")
        label = f"{call.server}/{call.tool}"
        approval = app.approvals.open_inline(
            run.run_id,
            run.session_key,
            tool=label,
            summary=question.summary,
            key=question.key,
            wait_s=question.wait_s,
        )
        if (approval.session_key, approval.tool, approval.summary) != (
            run.session_key,
            label,
            plain(question.summary),
        ):
            return Answer("nobody")
        if approval.status == "pending":
            app.outbox.enqueue(
                session_key=run.session_key,
                channel=run.origin.channel,
                recipient=run.origin.recipient,
                text=_request_text(label, question, approval),
                kind="approval_request",
                run_id=run.run_id,
                dedupe_key=f"ask:{run.run_id}:{approval.id}",
                extra={
                    **run.authority(),
                    "approval_ids": [approval.id],
                    "interactive": True,
                    "question": True,
                    "needs_text": question.needs_text,
                },
            )
        try:
            done = await app.approvals.wait_inline(approval.id)
        except asyncio.CancelledError:
            app.approvals.close_inline(approval.id, reason="the call ended")
            raise
        try:
            call.check()
            run.require_authorized()
        except Exception:
            return Answer("nobody")
        if (done.id, done.run_id, done.session_key, done.call_id, done.tool, done.summary) != (
            approval.id,
            run.run_id,
            run.session_key,
            approval.call_id,
            label,
            approval.summary,
        ):
            return Answer("nobody")
        outcome = cast(
            "Outcome",
            {APPROVED: "answered", DENIED: "declined", EXPIRED: "expired"}.get(
                done.status, "moved_on"
            ),
        )
        # Only the names of the fields are kept: what the owner typed may be a code or a secret.
        # 只保留字段的名字：主人输入的东西，可能是验证码或密钥。
        app.audit.record(
            run_id=run.run_id,
            session_key=run.session_key,
            call_id=f"{call.call_id or call.token}:ask{call.asked}:{approval.id}",
            tool=f"mcp:{call.server}",
            category="read",
            verdict="ask",
            layer="mcp",
            reason=question.kind,
            args={"fields": list(question.fields)},
            detail=f"{label} asked the owner ({question.kind})",
            outcome=outcome,
            tainted=run.tainted,
        )
        return Answer(outcome, (done.note or "") if outcome == "answered" else "")


def _request_text(label: str, question: Question, approval: Any) -> str:
    asking = {
        "form": f"{label} is asking you something while it works:",
        "link": f"{label} wants you to open a link:",
        "model": f"{label} would like to use my model:",
    }[question.kind]
    how = question.how.replace("{id}", str(approval.id))
    return "\n".join([asking, "", listing([approval]), "", how])


class ModelSampler:
    """Writes the model reply a server asked for, with the owner's fast model, no tools and none
    of the agent's context, and counts it in the run's cost.

    写服务器要的那次模型回复：用主人的快速模型，没有工具，也不带 agent 的任何上下文，并计入这次运行的
    成本。
    """

    def __init__(self, app: App) -> None:
        self.app = app

    async def sample(self, call: ActiveCall, job: SamplingJob) -> Sampled:
        from agents import Agent, RunConfig, Runner
        from openai.types.shared import Reasoning

        from personal_agent.harness.models import model_settings
        from personal_agent.harness.pricing import cost_usd

        app, run = self.app, call.run
        assert run is not None
        call.check()
        run.require_authorized()
        app.budget.check_run(run.run_id, run.cost_cap_usd)
        cfg = app.config.model
        name = cfg.fast
        # A little headroom: a model that thinks first would otherwise spend the whole allowance.
        # 留一点余量：先思考的模型，否则会把整个额度花在思考上。
        settings = dataclasses.replace(
            model_settings(cfg),
            reasoning=Reasoning(effort="low"),
            response_include=None,
            max_tokens=job.max_tokens + 512,
        )
        agent: Agent[Any] = Agent(
            name="mcp-sampling",
            instructions=job.system or None,
            model=app.model_factory(name),
            model_settings=settings,
        )
        items = [{"role": role, "content": text} for role, text in job.messages]
        result = await Runner.run(
            agent,
            cast("Any", items),
            max_turns=1,
            run_config=RunConfig(tracing_disabled=True, trace_include_sensitive_data=False),
        )
        usage = result.context_wrapper.usage
        app.runs.add_usage(
            run.run_id,
            requests=1,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost_usd(
                name, input_tokens=usage.input_tokens, output_tokens=usage.output_tokens
            ),
            source="mcp_sampling",
            model=name,
        )
        call.check()
        run.require_authorized()
        text = str(result.final_output or "")
        return Sampled(
            text, name, "maxTokens" if usage.output_tokens >= job.max_tokens else "endTurn"
        )
