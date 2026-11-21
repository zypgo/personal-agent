"""Cursor ACP provider using the official agent-client-protocol Python SDK."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
from collections.abc import Sequence
from typing import Any, cast

from acp import PROTOCOL_VERSION, RequestError, connect_to_agent
from acp.interfaces import Client
from acp.schema import (
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    Implementation,
    PermissionOption,
    RequestPermissionResponse,
    TextContentBlock,
    ToolCallUpdate,
)

from personal_agent.agent_adapters.bridge import BridgeError
from personal_agent.agent_adapters.host_protocol import NativeCallbacks, NativeRequest, NativeResult
from personal_agent.agent_adapters.native_process import NativeProcess

MAX_TEXT = 240_000
# ACP's own code for "sign in first" (RequestError.auth_required).
AUTH_REQUIRED = -32000


# The answers offered for one tool call. Rejecting skips that step and Cursor carries on;
# the last one ends the turn.
ALLOW, REJECT, STOP = "允许", "拒绝", "拒绝并停止"

_FILE_VERBS = {
    "edit": "Cursor 想修改文件",
    "delete": "Cursor 想删除文件",
    "move": "Cursor 想移动或重命名文件",
}


# What Cursor says when it asks about a command it has no standing permission for.
NOT_ALLOWED = "Not in allowlist: "


def command_in_title(title: str | None) -> str | None:
    """The command in a title like "`git status`". Cursor 2026.11 sends it only that way."""
    # One backtick off each end and no more: a command that itself starts or ends with one keeps it.
    if title and title[0] == "`" and title[-1] == "`" and title[1:-1].strip():
        return title[1:-1]
    return None


def web_address(call: ToolCallUpdate, raw: dict[str, Any]) -> str | None:
    url = raw.get("url")
    address = (url if isinstance(url, str) else (call.title or "").removeprefix("Fetch ")).strip()
    return address if re.fullmatch(r"https?://\S+", address) else None


def said(call: ToolCallUpdate) -> tuple[list[str], list[dict[str, Any]]]:
    """The sentences that came with a request, and whatever else did."""
    sentences: list[str] = []
    others: list[dict[str, Any]] = []
    for item in call.content or []:
        block = getattr(item, "content", None)
        if item.type == "content" and isinstance(block, TextContentBlock):
            if block.text.strip():
                sentences.append(block.text.strip())
        else:
            others.append(item.model_dump(by_alias=True, exclude_none=True))
    return sentences, others


def reason_in_words(sentence: str) -> str:
    if sentence.startswith(NOT_ALLOWED):
        return "不在 Cursor 的允许清单里：" + sentence.removeprefix(NOT_ALLOWED)
    return sentence


def approval_text(call: ToolCallUpdate) -> str:
    """What Cursor wants to do, in words. Anything not recognised is shown as it arrived."""
    raw = call.raw_input if isinstance(call.raw_input, dict) else {}
    if call.kind == "execute":
        command = raw.get("command")
        if not (isinstance(command, str) and command.strip()):
            command = command_in_title(call.title)
        if command:
            lines = ["Cursor 想运行这条命令：", command]
            sentences, others = said(call)
            if sentences:
                lines += ["", "原因：" + "；".join(reason_in_words(s) for s in sentences)]
            # Whatever else comes with the command (a directory, a permission it wants) is shown too.
            extras = {key: value for key, value in raw.items() if key != "command"}
            if others:
                extras["content"] = others
            if extras:
                lines += ["", "其他信息：" + json.dumps(extras, ensure_ascii=False, default=str)]
            return "\n".join(lines)
    if call.kind == "fetch":
        address = web_address(call, raw)
        if address:
            return "Cursor 想访问这个网址：\n" + address
    verb = _FILE_VERBS.get(call.kind or "")
    if verb is not None:
        # The changes themselves come back as a patch to review; the question is about where.
        detail = "\n".join(location.path for location in call.locations or []) or (call.title or "")
        if detail:
            return f"{verb}：\n{detail}"
    # Not recognised: Cursor's own one-line title first, then everything it sent, unchanged.
    title = (call.title or "").strip()
    lead = title + "\n\n" if title else ""
    return "Cursor 请求批准：\n" + lead + call.model_dump_json(by_alias=True, exclude_none=True)


# How an agent says "sign in first". The list is the one acpx (the OpenClaw team's ACP client)
# settled on, and it reads the same two things: the code, and the words or the marker in `data`.
SIGN_IN_PHRASES = (
    "auth required",
    "authentication required",
    "authorization required",
    "credential required",
    "credentials required",
    "token required",
    "login required",
)


def needs_sign_in(error: BaseException) -> bool:
    """Whether Cursor refused because nobody is signed in."""
    # -32000 is a general "server error" code, so the refusal has to say so as well.
    if not isinstance(error, RequestError) or error.code != AUTH_REQUIRED:
        return False
    if any(phrase in str(error).lower() for phrase in SIGN_IN_PHRASES):
        return True
    data = error.data if isinstance(error.data, dict) else {}
    return (
        data.get("authRequired") is True or bool(data.get("methodId")) or bool(data.get("methods"))
    )


def not_started(error: BaseException) -> str:
    """Why Cursor never got the task. Only for errors raised before the prompt was sent."""
    if needs_sign_in(error):
        return (
            "Cursor 没有登录（或登录已过期），任务还没开始。"
            "在这台电脑的终端里运行一次 `agent login`，登录后再重试。"
        )
    if isinstance(error, TimeoutError):
        return "Cursor 超过 30 秒没有回应，任务还没开始。"
    if isinstance(error, ConnectionError):
        return "Cursor 一启动就退出了，任务还没开始。"
    detail = str(error).strip()[:200]
    if detail:
        return f"Cursor 没能开始这个任务：{detail}。任务还没开始。"
    return "Cursor 没能开始这个任务，任务还没开始。"


class CursorReader(asyncio.StreamReader):
    """Normalize Cursor's documented unprefixed extensions for the SDK extension router.

    The SDK still owns framing, validation, request IDs, response routing and lifecycle.
    Its extension convention uses _cursor/...; Cursor documents cursor/... on the wire.
    """

    def __init__(self, reader: asyncio.StreamReader) -> None:
        super().__init__(limit=1_048_576)
        self.source = reader

    async def readuntil(self, separator: Any = b"\n") -> bytes:
        try:
            raw = await self.source.readuntil(separator)
        except asyncio.LimitOverrunError:
            raise BridgeError("Cursor protocol response exceeds its limit.") from None
        if len(raw) > 1_048_576:
            raise BridgeError("Cursor protocol response exceeds its limit.")
        try:
            message = json.loads(raw)
        except ValueError:
            return raw
        if isinstance(message, dict) and str(message.get("method", "")).startswith("cursor/"):
            message["method"] = "_" + message["method"]
            return json.dumps(message).encode() + b"\n"
        return raw


class CursorClient:
    def __init__(
        self, request: NativeRequest, callbacks: NativeCallbacks, cancel: asyncio.Event
    ) -> None:
        self.request, self.callbacks, self.cancel = request, callbacks, cancel
        self.chunks: list[str] = []
        self.text_size = 0

    def question_id(self, identity: str) -> str:
        return (
            "cursor_" + hashlib.sha256((self.request.run_id + identity).encode()).hexdigest()[:24]
        )

    async def request_permission(
        self,
        session_id: str,
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        # Only one-time answers are offered: there is no "always allow" from this page.
        offered: dict[str, PermissionOption | None] = {
            ALLOW: next((option for option in options if option.kind == "allow_once"), None),
            REJECT: next((option for option in options if option.kind == "reject_once"), None),
        }
        details = tool_call.model_dump_json(by_alias=True)
        if not self.cancel.is_set() and len(details) <= 40_000 and any(offered.values()):
            choices = [word for word, option in offered.items() if option is not None] + [STOP]
            answer = await self.callbacks.question(
                self.question_id(tool_call.tool_call_id), approval_text(tool_call), choices
            )
            chosen = offered.get(answer or "")
            if chosen is not None and not self.cancel.is_set():
                return RequestPermissionResponse(
                    outcome=AllowedOutcome(outcome="selected", option_id=chosen.option_id)
                )
        # Stopped, not answered, or nothing the person could be asked. Answering "cancelled" only
        # skips this one step: the real Cursor takes it as "find another way" and asks again, a
        # little differently. So the whole turn is ended, with the cancel the owner's Stop uses.
        self.cancel.set()
        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        value = update.model_dump(by_alias=True, exclude_none=True)
        kind = value.get("sessionUpdate")
        if kind == "agent_message_chunk" and value.get("content", {}).get("type") == "text":
            text = value["content"]["text"]
            self.text_size += len(text)
            if self.text_size > MAX_TEXT:
                self.cancel.set()
                return
            self.chunks.append(text)
        elif kind == "tool_call_update" and value.get("status") == "completed":
            await self.callbacks.progress("Cursor completed a native tool call.")
        elif kind == "usage_update":
            await self.callbacks.state({"usage": value, "cost_status": "unknown"})

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.cancel.is_set():
            return {"outcome": {"outcome": "cancelled"}}
        question_id = self.question_id(str(params.get("toolCallId", method)))
        if method == "cursor/create_plan":
            text = json.dumps(params, ensure_ascii=False)
            if len(text) > 40_000:
                return {
                    "outcome": {
                        "outcome": "rejected",
                        "reason": "Plan exceeds the host review limit.",
                    }
                }
            answer = await self.callbacks.question(
                question_id, "Cursor plan approval:\n" + text, ["accept", "reject"]
            )
            outcome = "accepted" if answer == "accept" and not self.cancel.is_set() else "rejected"
            return {"outcome": {"outcome": outcome}}
        if method == "cursor/ask_question":
            answers = []
            for index, question in enumerate(params.get("questions", [])):
                options = {
                    str(option["id"]): str(option["label"])
                    for option in question.get("options", [])
                }
                text = (
                    str(question.get("prompt", ""))
                    + "\n"
                    + "\n".join(f"{key}: {label}" for key, label in options.items())
                )
                answer = await self.callbacks.question(
                    f"{question_id}_{index}", text, list(options)
                )
                if answer not in options or self.cancel.is_set():
                    return {"outcome": {"outcome": "cancelled"}}
                answers.append({"questionId": str(question["id"]), "selectedOptionIds": [answer]})
            return {"outcome": {"outcome": "answered", "answers": answers}}
        raise BridgeError("Unsupported Cursor extension request.")

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        if method in {"cursor/update_todos", "cursor/task", "cursor/generate_image"}:
            await self.callbacks.progress(f"Cursor update: {method}.")


class CursorProvider:
    def __init__(self, command: Sequence[str] = ("agent", "acp")) -> None:
        self.command = tuple(command)

    async def run(
        self, request: NativeRequest, callbacks: NativeCallbacks, cancel: asyncio.Event
    ) -> NativeResult:
        native = await NativeProcess.start(self.command, request, callbacks)
        process = native.process
        if process.stdin is None or process.stdout is None:
            await native.close()
            return NativeResult("unknown", "Cursor did not provide a protocol channel.")
        client = CursorClient(request, callbacks, cancel)
        # Omitted optional Client methods are deliberately unadvertised and return method-not-found.
        connection = connect_to_agent(
            cast(Client, client), process.stdin, CursorReader(process.stdout)
        )
        prompt: asyncio.Task[Any] | None = None
        cancel_wait = asyncio.create_task(cancel.wait())
        session_id = ""
        result = NativeResult("unknown", "Cursor turn outcome is unconfirmed; do not restart it.")
        # Set when something went wrong before the task was sent: nothing ran, so it can be retried.
        refused: str | None = None
        try:
            initialized = await asyncio.wait_for(
                connection.initialize(
                    protocol_version=PROTOCOL_VERSION,
                    client_capabilities=ClientCapabilities(),
                    client_info=Implementation(name="personal-agent-host", version="1"),
                ),
                timeout=30,
            )
            if initialized.protocol_version != PROTOCOL_VERSION:
                raise BridgeError("Cursor negotiated an unsupported protocol version.")
            # Existing CLI auth must be configured by the owner. Do not initiate login here.
            session = await asyncio.wait_for(
                connection.new_session(cwd=str(request.cwd), mcp_servers=[]), timeout=30
            )
            session_id = session.session_id
            await callbacks.state({"session_id": session_id})
            if cancel.is_set():
                result = NativeResult("cancelled", "任务还没发给 Cursor 就被取消了。")
            else:
                await callbacks.state(
                    {"turn_id": request.run_id, "turn_id_kind": "local_correlation"}
                )
                prompt = asyncio.create_task(
                    connection.prompt(
                        session_id=session_id,
                        prompt=[TextContentBlock(type="text", text=request.prompt)],
                    )
                )
                done, _ = await asyncio.wait(
                    {prompt, cancel_wait}, return_when=asyncio.FIRST_COMPLETED
                )
                if cancel_wait in done and not prompt.done():
                    await asyncio.wait_for(connection.cancel(session_id=session_id), timeout=5)
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(asyncio.shield(prompt), timeout=5)
                if prompt.done() and not prompt.cancelled():
                    response = prompt.result()
                    await callbacks.state({"native_terminal": response.stop_reason})
                    if response.stop_reason == "end_turn":
                        result = NativeResult(
                            "succeeded",
                            "".join(client.chunks) or "Cursor 做完了，但没有留下文字说明。",
                        )
                    elif response.stop_reason == "cancelled":
                        result = NativeResult("cancelled", "Cursor 已经停下，这次任务没有继续。")
                    else:
                        result = NativeResult(
                            "failed", f"Cursor 没有做完就停了（原因：{response.stop_reason}）。"
                        )
        except asyncio.CancelledError:
            cancel.set()
            raise
        except Exception as error:
            cancel.set()
            if prompt is None:
                refused = not_started(error)
        finally:
            if prompt is not None and not prompt.done():
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(connection.cancel(session_id=session_id), timeout=2)
                prompt.cancel()
                await asyncio.gather(prompt, return_exceptions=True)
            cancel_wait.cancel()
            await asyncio.gather(cancel_wait, return_exceptions=True)
            await connection.close()
            stopped = await native.close()
        if not stopped:
            return NativeResult("unknown", "Cursor process group termination is unconfirmed.")
        if refused is not None:
            return NativeResult("failed", refused)
        return result
