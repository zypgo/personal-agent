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
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, Literal, cast

from agents import OpenAIResponsesModel
from agents.items import TResponseInputItem
from agents.run_config import CallModelData, ModelInputData

from personal_agent.core.runs import CacheNote
from personal_agent.harness.cachewatch import CacheWatch, Pending, shape_of
from personal_agent.harness.endpoints import breakpoints_supported
from personal_agent.harness.instructions import Prompt
from personal_agent.harness.models import shares_prompt_cache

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


def rejected_breakpoints(error: BaseException) -> bool:
    """Whether the API refused the request because the model does not take cache breakpoints.

    API 是不是因为模型不接受缓存断点而拒绝了这次请求。
    """
    return getattr(error, "status_code", None) == 400 and "prompt_cache_breakpoint" in str(error)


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

    @property
    def layered(self) -> bool:
        return self.mode == LAYERED

    def __call__(self, data: CallModelData[Any]) -> ModelInputData:
        items = data.model_data.input
        self._observe(data, items)
        if not self.layered:
            return ModelInputData(input=items, instructions=data.model_data.instructions)
        return ModelInputData(
            input=[*layered_items(self.prompt, self.ttl), *items], instructions=None
        )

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
            log.debug("could not fingerprint a request", exc_info=True)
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
