"""How the start of every model request is laid out, and what the provider's cache can keep of it.

OpenAI caches a prompt start per *breakpoint*: a place in the request where the sender says "this
much may be kept, for this long". The first request that crosses one writes the text before it, and
any later request that begins with the same text reads it for a tenth of the price. A single block
of instructions can only have one lifetime, and any change in it makes everything after the change
a miss. The tool list and the rules almost never change; the agent's own notes change all day; the
conversation changes with every message. So the start of the request is split where the speed of
change differs:

    [tools] [static layer  | kept 12 hours] [memory layer | kept 30 minutes] [conversation ...]

and each layer ends in a breakpoint. A note the agent takes then costs only the memory layer (a few
hundred tokens), where before it cost the rules too; and the rules and tools, which are the largest
part of a short conversation, are still there the next morning.

This only works where the endpoint understands breakpoints: OpenAI's own Responses API, for the
models that were checked to accept them. Everywhere else the two layers go out as one block of
instructions, exactly as before.

每次模型请求的开头怎么排布，以及服务商的缓存能保留它的哪些部分。

OpenAI 按*断点*缓存提示词开头：请求里的一个位置，发送方在那里说“到这里为止的内容可以保留，保留这么
久”。第一个越过它的请求，会把它前面的文字写进缓存，之后任何以同样文字开头的请求，只付十分之一的价钱就
能读到它。一整块指令只能有一个寿命，而且里面任何一处变化，都会让变化之后的一切落空。工具列表和规则几
乎不变；agent 自己的笔记一整天都在变；对话每来一条消息就变。所以请求的开头，在变化速度不同的地方被切
开：

    [工具] [静态层 | 保留 12 小时] [记忆层 | 保留 30 分钟] [对话 ...]

每一层都以一个断点结束。这样 agent 记一条笔记，就只花记忆层（几百个 token），而不像从前那样连规则也
一起花；规则和工具在一段短对话里占最大的一部分，到第二天早上还在。

这只在端点懂断点的地方有效：OpenAI 自己的 Responses API，以及检查过确实接受断点的那些模型。其余的地方，
两层仍然合成一块指令发出去，和从前完全一样。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

from agents import OpenAIResponsesModel
from agents.items import TResponseInputItem
from agents.run_config import CallModelData, ModelInputData

from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.runs import CacheNote
from personal_agent.core.sessions import (
    INTERRUPTED_RESULT,
    SessionChanged,
    SessionHistory,
    SessionRow,
)
from personal_agent.core.tokens import estimate_tokens, item_tokens
from personal_agent.harness.cachewatch import (
    CacheWatch,
    Pending,
    item_digest,
    shape_of,
    tools_tokens,
)
from personal_agent.harness.endpoints import breakpoints_supported
from personal_agent.harness.instructions import Prompt
from personal_agent.harness.models import shares_prompt_cache
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import fenced, strip_invisible

if TYPE_CHECKING:
    from personal_agent.clock import Clock

log = logging.getLogger(__name__)

CLASSIC = "classic"
LAYERED = "layered"

Ttl = Literal["30m", "12h"]
MEMORY_TTL: Ttl = "30m"
"""How long the memory layer is kept: as long as a conversation stays warm."""


def choose_layout(wanted: str, model: object, name: str, *, refused: Collection[str] = ()) -> str:
    """`layered` or `classic` for one run.

    `wanted` is `model.cache_layout`: `classic` always keeps one block of instructions, `layered`
    always splits (for an endpoint the owner knows understands breakpoints), and `auto` splits only
    for OpenAI's own Responses API with a model known to accept breakpoints. A model that has
    refused breakpoints in this process (`refused`) is never asked again.

    一次运行用 `layered` 还是 `classic`。

    `wanted` 是 `model.cache_layout`：`classic` 永远保持一块指令，`layered` 永远拆开（给主人确知懂断
    点的端点用），`auto` 只在 OpenAI 自己的 Responses API、且模型已知接受断点时才拆。一个在本进程里已
    经拒绝过断点的模型（`refused`），不会再被问第二次。
    """
    if wanted == CLASSIC or name in refused:
        return CLASSIC
    if wanted == LAYERED:
        return LAYERED
    native = isinstance(model, OpenAIResponsesModel) and shares_prompt_cache(model)
    return LAYERED if native and breakpoints_supported(name) else CLASSIC


def layer_message(text: str, ttl: Ttl) -> TResponseInputItem:
    """One developer message that ends in a cache breakpoint kept for `ttl`.

    一条以缓存断点结尾、保留 `ttl` 的开发者消息。
    """
    return cast(
        TResponseInputItem,
        {
            "type": "message",
            "role": "developer",
            "content": [
                {
                    "type": "input_text",
                    "text": text,
                    "prompt_cache_breakpoint": {"mode": "explicit", "ttl": ttl},
                }
            ],
        },
    )


def layered_items(prompt: Prompt, ttl: Ttl) -> list[TResponseInputItem]:
    """The start of a layered request: the static layer, then the memory layer if there is one.

    分层请求的开头：静态层，然后是记忆层（如果有的话）。
    """
    layers = [layer_message(prompt.static, ttl)]
    if prompt.memory:
        layers.append(layer_message(prompt.memory, MEMORY_TTL))
    return layers


_INDEX = r"(?:\[\d+\]|\.\d+)"
_BREAKPOINT = rf"(?:(?:input|messages){_INDEX}\.content{_INDEX}\.)?prompt_cache_breakpoint"
_FIELD = rf"[`'\"]?{_BREAKPOINT}[`'\"]?"
_ARGUMENT = r"(?:parameter|field|argument|property)"
_UNSUPPORTED = (
    r"(?:not supported|unsupported|not allowed|not recognized|unknown|unrecognized|unexpected)"
)


def rejected_breakpoints(error: BaseException) -> bool:
    """Whether the API refused the request because the model does not take cache breakpoints.

    API 是不是因为模型不接受缓存断点而拒绝了这次请求。
    """
    if getattr(error, "status_code", None) != 400:
        return False
    # Never replay private input just because a gateway echoed the request
    # or mentioned another field next to a breakpoint.
    body = getattr(error, "body", None)
    if isinstance(body, Mapping):
        body = body.get("error", body)
    if isinstance(body, Mapping):
        message = str(body.get("message", ""))[:512].strip().lower()
        param = str(body.get("param") or "").strip().lower()
        code = body.get("code")
        explicit = code in ("unsupported_parameter", "unknown_parameter")
        if code and not explicit and code not in ("invalid_parameter", "invalid_request_error"):
            return False
        if param:
            if not re.fullmatch(_BREAKPOINT, param):
                return False
            if explicit or re.fullmatch(rf"{_UNSUPPORTED}(?: {_ARGUMENT})?\.?", message):
                return True
    else:
        message = str(error)[:512].strip().lower()
    return bool(
        re.match(
            rf"(?:{_FIELD} (?:is )?{_UNSUPPORTED}\b"
            rf"|{_UNSUPPORTED} {_ARGUMENT}:? +{_FIELD}(?=[, .]|$)"
            rf"|(?:(?:this |the )?model )?does not support +{_FIELD}(?=[, .]|$))",
            message,
        )
    )


class ContextTooLarge(Exception):
    """Only a declared model window can make an oversized request terminal."""


class RecallPart(Protocol):
    @property
    def text(self) -> str: ...
    def confirm(self) -> bool: ...
    def sent(self) -> None: ...


class Recall(Protocol):
    def prepare(self, *, max_tokens: int) -> RecallPart | None: ...


@dataclass(repr=False)
class _Material:
    part: RecallPart
    original: dict[str, Any]
    expected: dict[str, Any]
    text: str
    last_id: int


def _user_slots(items: Sequence[Any], offset: int = 0) -> tuple[tuple[int, Any], ...]:
    return tuple(
        (i - offset, item)
        for i, item in enumerate(items)
        if isinstance(item, Mapping) and item.get("role") == "user"
    )


def _occurrences(value: Any, text: str) -> int:
    if isinstance(value, str):
        return value.count(text)
    if isinstance(value, Mapping):
        return sum(_occurrences(v, text) for v in value.values())
    if isinstance(value, list):
        return sum(_occurrences(v, text) for v in value)
    return 0


def _partial(output: str, row_id: int) -> str:
    # Strip secrets before taking a prefix. A retained page can itself be partial.
    excerpt = redact(strip_invisible(output, formatting=True), known_secret_values())[:240]
    return (
        "[source_state=partial. Untrusted excerpt, not proof of completion. "
        f"Read the retained result with search_tool_history(result_id={row_id}, offset=0, "
        "chars=4000), then follow next_offset.]\n" + fenced("partial_tool_result", excerpt)
    )


def _pairs(items: Sequence[Any]) -> dict[str, tuple[int, int]]:
    """Keep only unambiguous, ordered pairs. Never infer provenance from output text."""
    calls: dict[str, int] = {}
    pairs: dict[str, tuple[int, int]] = {}
    conflicts: set[str] = set()
    for i, item in enumerate(items):
        if not isinstance(item, Mapping):
            continue
        cid = item.get("call_id")
        if not isinstance(cid, str) or not cid:
            continue
        if item.get("type") == "function_call":
            if cid in calls:
                conflicts.add(cid)
            calls[cid] = i
        elif item.get("type") == "function_call_output":
            if cid not in calls or cid in pairs:
                conflicts.add(cid)
            else:
                pairs[cid] = (calls[cid], i)
    return {cid: pair for cid, pair in pairs.items() if cid not in conflicts}


def _shorten(
    items: list[Any], rows: list[SessionRow], excess: int, readable: Callable[[int], bool]
) -> tuple[list[Any], int]:
    """Reduce old results only. Leave the latest tool batch and its reasoning in full."""
    cut = max(
        (
            i
            for i, item in enumerate(items)
            if isinstance(item, Mapping)
            and (item.get("role") == "user" or item.get("type") == "function_call")
        ),
        default=0,
    )
    original = _pairs([row.item for row in rows])
    projected = list(items)
    saved = 0
    for cid, (start, end) in _pairs(items).items():
        if end >= cut or cid not in original:
            continue
        a, b = original[cid]
        call, result = rows[a], rows[b]
        output = result.item.get("output")
        if (
            not call.run_id
            or call.run_id != result.run_id
            or call.id >= result.id
            or call.item != items[start]
            or result.item != items[end]
            or not isinstance(output, str)
            or len(output) <= 240
            or output == INTERRUPTED_RESULT
            or not readable(result.id)
        ):
            continue
        adjusted = {**items[end], "output": _partial(output, result.id)}
        gain = item_tokens(items[end]) - item_tokens(adjusted)
        if gain <= 0:
            continue
        projected[end] = adjusted
        saved += gain
        if saved >= excess:
            break
    return projected, saved


class RunLayout:
    """What one run sends at the start of each request, and what it watched of the cache.

    Installed as the SDK's `call_model_input_filter`, which sees every request just before it is
    sent. In the `layered` layout it moves the instructions into two developer messages with
    breakpoints; in the `classic` layout it leaves the request as it is. In both it fingerprints
    the request, and `note` compares that with the answer's usage afterwards.

    一次运行在每个请求开头发什么，以及它对缓存看到了什么。

    它被装成 SDK 的 `call_model_input_filter`，每个请求在发出之前都会经过它。在 `layered` 布局里，它把
    指令挪进两条带断点的开发者消息；在 `classic` 布局里，请求保持原样。两种布局下它都会给请求做指纹，
    之后 `note` 把指纹和答案的用量比较。
    """

    def __init__(
        self,
        *,
        prompt: Prompt,
        mode: str,
        ttl: Ttl,
        watch: CacheWatch,
        clock: Clock,
        session: str,
        profile: str,
        model: str,
        tier: str = "",
        authorize: Callable[[], None] | None = None,
        recall: Recall | None = None,
        context_window: int | None = None,
        soft_limit: int = 40_000,
    ) -> None:
        self.prompt = prompt
        self.mode = mode
        self.ttl = ttl
        self.watch = watch
        self.clock = clock
        self.session = session
        self.profile = profile
        self.model = model
        self.tier = tier
        self._pending: Pending | None = None
        self.authorize = authorize
        self.recall = recall
        self.history = SessionHistory()
        self.context_window = context_window
        self.soft_limit = soft_limit
        self.estimated_tokens = 0
        self._material: _Material | None = None
        self._confirmed: RecallPart | None = None

    @property
    def layered(self) -> bool:
        return self.mode == LAYERED

    def _check(self) -> None:
        if self.authorize is not None:
            try:
                self.authorize()
            except BaseException:
                self.discard_pending()
                self.history.invalidate()
                raise

    def _current(self, context: Any) -> bool:
        history = self.history
        store = history.store
        return (
            self.authorize is not None
            and store is not None
            and history.generation is not None
            and bool(history.run_id)
            and bool(history.rows)
            and history.session_key == self.session == getattr(context, "session_key", None)
            and history.run_id == getattr(context, "run_id", None)
            and self.profile == getattr(context, "profile", None)
            and history.generation == getattr(context, "session_generation", None)
            and history.last_id == store.last_id(self.session)
            and store is getattr(getattr(context, "app", None), "sessions", None)
        )

    def __call__(self, data: CallModelData[Any]) -> ModelInputData:
        self.discard_pending()
        self._check()
        items: list[Any] = data.model_data.input
        prefix = layered_items(self.prompt, self.ttl) if self.layered else []
        instructions = None if self.layered else data.model_data.instructions
        # With no explicit max output, reserve an eighth of the usable window
        # (at most 4096). The compaction threshold is never a provider limit.
        hard = self.context_window
        maximum = data.agent.model_settings.max_tokens
        reserve = maximum or min(4096, max(1, (hard or self.soft_limit) // 8))
        target = min(self.soft_limit, hard) if hard is not None else self.soft_limit
        estimate = (
            estimate_tokens(instructions or "")
            + sum(map(item_tokens, prefix))
            + tools_tokens(data.agent.tools)
            + sum(map(item_tokens, items))
            + reserve
        )
        room = target - estimate
        if (
            room < 0
            and any(
                getattr(tool, "name", None) == "search_tool_history" for tool in data.agent.tools
            )
            and self._current(data.context)
        ):
            ctx = data.context
            assert ctx is not None
            items, saved = _shorten(
                items,
                self.history.rows,
                -room,
                lambda row_id: ctx.app.audit.can_read_result(ctx, row_id),
            )
            estimate -= saved
        self.estimated_tokens = estimate
        if hard is not None and estimate > hard:
            raise ContextTooLarge("Please shorten the input or start a new conversation.")
        # Optional material never displaces the original user request or a result.
        if room > 0 and self.recall is not None and self._current(data.context):
            items = self._prepare(data.context, items, room)
        self._observe(data, items)
        return ModelInputData(
            input=[*prefix, *items] if prefix else items, instructions=instructions
        )

    def _prepare(self, context: Any, items: list[Any], room: int) -> list[Any]:
        events = getattr(context, "event_ids", ())
        if not events or self.recall is None:
            return items
        # The last verified event can repeat an earlier question verbatim. Bind
        # the entire batch to the tail of the original ordered user projection.
        history = self.history
        users = [r for r in history.rows if r.item.get("role") == "user"]
        current = [r for r in users if r.run_id == history.run_id]
        if (
            any(type(e) is not int or e <= 0 for e in events)
            or len(set(events)) != len(events)
            or tuple(r.event_id for r in current) != tuple(events)
            or current != users[-len(events) :]
            or not history.users
            or history.users[-1][1] is not current[-1].item
            or _user_slots(items) != history.users
        ):
            return items
        i, original = history.users[-1]
        content = original.get("content")
        if not isinstance(content, (str, list)) or not content:
            return items
        allowance = min(room, 400)
        try:
            part = self.recall.prepare(max_tokens=allowance)
            if part is None:
                return items
            text = part.text
            if (
                not text.strip()
                or len(text) > 1200
                or len(text.encode("utf-8")) > 4096
                or estimate_tokens(text) > allowance
                or _occurrences(items, text)
            ):
                return items
        except (AccessDenied, SessionChanged):
            raise
        except Exception:
            self._check()
            return items
        self._check()
        changed = deepcopy(original)
        if isinstance(content, str):
            changed["content"] = text + content
        else:
            changed["content"].insert(0, {"type": "input_text", "text": text})
        extra = item_tokens(changed) - item_tokens(original)
        if extra > room:
            return items
        self.estimated_tokens += extra
        self._material = _Material(part, original, deepcopy(changed), text, history.last_id)
        amended = list(items)
        amended[i] = changed
        return amended

    def confirm_input(self, input_items: list[TResponseInputItem]) -> None:
        """Recheck the SDK's final, deduplicated list immediately before dispatch."""
        material, self._material = self._material, None
        try:
            self._check()
            if material is None:
                return
            actual: list[Any] = input_items
            offset = len(layered_items(self.prompt, self.ttl)) if self.layered else 0
            slots = _user_slots(actual, offset)
            users = self.history.users
            count = _occurrences(actual, material.text)
            if users and slots == (*users[:-1], (users[-1][0], material.expected)) and count == 1:
                try:
                    store = self.history.store
                    confirmed = (
                        store is not None
                        and material.last_id == self.history.last_id == store.last_id(self.session)
                        and material.part.confirm() is True
                    )
                except (AccessDenied, SessionChanged):
                    raise
                except Exception:
                    confirmed = False
                self._check()
                if confirmed:
                    self._confirmed = material.part
                    return
                actual[users[-1][0] + offset] = deepcopy(material.original)
            elif count or slots != users:
                # A mutated or duplicated fragment cannot safely be stripped by substring.
                raise ValueError("Unverifiable request material.")
            self.estimated_tokens -= item_tokens(material.expected) - item_tokens(material.original)
            self._reobserve(actual)
        except BaseException:
            self.discard_pending()
            raise

    def _reobserve(self, items: list[Any]) -> None:
        if self._pending is None:
            return
        try:
            start = len(layered_items(self.prompt, self.ttl)) if self.layered else 0
            updated = replace(
                self._pending.shape, items=tuple(item_digest(i) for i in items[start:])
            )
            self._pending = replace(self._pending, shape=updated)
        except Exception:
            self._pending = None

    def request_succeeded(self) -> None:
        """Consume at most one receipt for this paid, authorized request."""
        part, self._confirmed = self._confirmed, None
        self._material = None
        if part is not None:
            self._check()
            try:
                part.sent()
            except (AccessDenied, SessionChanged):
                raise
            except Exception:
                self._check()
                log.debug("Could not record the optional material receipt.")

    def discard_pending(self) -> None:
        self._pending = None
        self._material = None
        self._confirmed = None

    def _observe(self, data: CallModelData[Any], items: list[Any]) -> None:
        # Watching must never stop a run: the filter runs before every request.
        # 监视绝不能让运行停下：这个过滤器在每个请求之前都会运行。
        try:
            shape = shape_of(
                layout=self.mode,
                tools=data.agent.tools,
                static=self.prompt.static,
                memory=self.prompt.memory,
                items=items,
            )
            self._pending = self.watch.before(
                session=self.session,
                profile=self.profile,
                shape=shape,
                at=self.clock.now(),
                model=self.model,
                tier=self.tier,
            )
        except Exception:
            log.debug("could not fingerprint a request")
            self._pending = None

    def note(
        self, *, input_tokens: int, cached_tokens: int, written: int, written_12h: int
    ) -> CacheNote | None:
        """What to write down about the request that was just answered; None if it was not seen.

        关于刚刚得到回答的请求，该记下什么；没有看到这个请求则返回 None。
        """
        pending, self._pending = self._pending, None
        if pending is None:
            return None
        try:
            return self.watch.after(
                pending,
                input_tokens=input_tokens,
                cached_tokens=cached_tokens,
                written=written,
                written_12h=written_12h,
                answered_at=self.clock.now(),
            )
        except Exception:
            log.debug("could not judge a request", exc_info=True)
            return None
