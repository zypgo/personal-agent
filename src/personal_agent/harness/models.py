"""Model endpoints: build SDK `Model` objects and `ModelSettings` from our config.

The harness only knows the `ModelFactory` type (model name -> SDK `Model`), so tests plug in a
scripted model and users can point `base_url` at any OpenAI-compatible server.

模型端点：用我们的配置构建 SDK 的 `Model` 对象和 `ModelSettings`。

harness 只认识 `ModelFactory` 这个类型（模型名 -> SDK `Model`），所以测试可以接入一个脚本化的模型，
用户也可以把 `base_url` 指向任何兼容 OpenAI 的服务器。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from agents import ModelSettings, OpenAIChatCompletionsModel, OpenAIResponsesModel
from agents.models.interface import Model
from agents.retry import ModelRetrySettings, retry_policies
from openai import AsyncOpenAI, DefaultAsyncHttpxClient
from openai.types.shared import Reasoning

from personal_agent.config import ModelConfig
from personal_agent.harness.endpoints import Endpoint, model_endpoint
from personal_agent.harness.errors import ModelUnavailable

ModelFactory = Callable[[str], Model]


def make_client(
    cfg: ModelConfig, *, endpoint: Endpoint | None = None, **options: Any
) -> AsyncOpenAI:
    """An OpenAI client for the configured endpoint (`options` are passed on: timeout, retries).

    为配置好的端点创建一个 OpenAI 客户端（`options` 会传下去：超时、重试）。
    """
    resolved = endpoint or model_endpoint(cfg)
    if resolved.missing_key:
        raise ModelUnavailable(
            f"{resolved.api_key_env} is not set. Put it in the agent's .env (see `pa doctor`)."
        )
    # Many local OpenAI-compatible servers ignore the key. Passing one explicitly also stops the
    # SDK from falling back to OPENAI_API_KEY when a different credential was selected.
    # 很多本地的、兼容 OpenAI 的服务器会忽略密钥。明确传一个，还能防止 SDK 在选了另一个凭据时，退回
    # 去用 OPENAI_API_KEY。
    return AsyncOpenAI(api_key=resolved.key or "not-needed", base_url=resolved.base_url, **options)


class OpenAIModels:
    """Creates models that share one lazily-created `AsyncOpenAI` client.

    创建共用同一个延迟创建的 `AsyncOpenAI` 客户端的模型。
    """

    def __init__(self, cfg: ModelConfig) -> None:
        self.cfg = cfg
        self._client: AsyncOpenAI | None = None

    @property
    def client(self) -> AsyncOpenAI:
        if self._client is None:
            # Retries are managed by the SDK runner (ModelSettings.retry); it turns off the
            # client's own retries automatically so the two layers do not multiply.
            # 重试由 SDK 的 runner 管理（ModelSettings.retry）；它会自动关掉客户端自己的重试，这样两
            # 层不会相乘。
            self._client = make_client(self.cfg, timeout=self.cfg.timeout_s)
        return self._client

    async def aclose(self) -> None:
        """Close the shared client's connections. They belong to the event loop that is ending;
        asking for a model afterwards opens a new client.

        关闭共用客户端的连接。它们属于正在结束的那个事件循环；之后再要一个模型，会开一个新客户端。
        """
        client, self._client = self._client, None
        if client is not None:
            await client.close()

    def __call__(self, name: str) -> Model:
        return self._model(name, self.client)

    def _model(self, name: str, client: AsyncOpenAI) -> Model:
        if self.cfg.api == "chat_completions":
            return OpenAIChatCompletionsModel(model=name, openai_client=client)
        return OpenAIResponsesModel(model=name, openai_client=client)


@asynccontextmanager
async def recall_model(factory: ModelFactory, name: str) -> AsyncIterator[Model | None]:
    """One private transport for the run. A 307/308 can resend a POST even with zero retries."""
    if type(factory) is not OpenAIModels:
        yield None
        return
    cfg = factory.cfg
    async with DefaultAsyncHttpxClient(timeout=cfg.timeout_s, follow_redirects=False) as http:
        client = make_client(cfg, timeout=cfg.timeout_s, max_retries=0, http_client=http)
        yield factory._model(name, client)


def shares_prompt_cache(model: object) -> bool:
    """Whether `model` talks to OpenAI itself, the only endpoint that is known to understand
    `prompt_cache_key` (the Agents SDK makes the same call before adding a key of its own).

    `model` 是不是直接和 OpenAI 本身通信，那是唯一已知能理解 `prompt_cache_key` 的端点（Agents SDK
    在加上它自己的 key 之前，也做同样的判断）。
    """
    check = getattr(model, "_supports_default_prompt_cache_key", None)
    return bool(check()) if callable(check) else False


def cache_key_for(profile: str) -> str:
    """One routing key for every run of the same kind.

    OpenAI only reuses a cached prompt start for requests with the same `prompt_cache_key`. The
    SDK's own key is made per conversation, so a timer, a webhook and each chat would all pay in
    full for the same instructions and tools. Runs of one profile share those, so they share a key.

    同一类运行共用的一个路由键。

    OpenAI 只会对 `prompt_cache_key` 相同的请求，复用缓存的提示词开头。SDK 自己的 key 是按对话生成的，
    所以一个定时器、一个 webhook 和每一场聊天，都要为同样的指令和工具全额付费。同一个 profile 的运行
    共用这些，所以共用一个 key。
    """
    return f"personal-agent:{profile}"


def wire_service_tier(configured: str | None) -> str | None:
    """What goes into the request's `service_tier` for a configured tier. `fast` and `priority` are
    the same thing (Fast mode was called Priority processing until 2026-07-30) and are sent as
    `priority`, the name every model and gateway that has the tier understands. `default` and
    nothing at all send nothing: standard processing, or whatever the project is set to.

    配置的档，写进请求 `service_tier` 的是什么。`fast` 和 `priority` 是同一回事（Fast 模式在
    2026-07-30 之前叫 Priority processing），都发成 `priority`，这是每个有这一档的模型和网关都认识的
    名字。`default` 和什么都不配，都不发：标准处理，或者项目自己的设置。
    """
    return "priority" if configured in ("fast", "priority") else None


def model_settings(
    cfg: ModelConfig,
    *,
    hosted_search: bool = False,
    cache_key: str | None = None,
    layered: bool = False,
    service_tier: str | None = None,
    recall: bool = False,
) -> ModelSettings:
    """`hosted_search`: also return the sources of OpenAI's web searches, so the addresses the
    model was shown can be told apart from ones it made up (see `tools/urls.py`).
    `cache_key`: see `cache_key_for`; `None` leaves the SDK's own per-conversation key in place.
    `layered`: the request carries its own cache breakpoints (see `layers.py`). Those say how long
    each part is kept, so the older `prompt_cache_retention` setting is not sent next to them.
    `service_tier`: the tier to ask for, already in the form of `wire_service_tier`. Only the main
    model's runs pass one: the side jobs are small, and not every model has a Fast tier.

    `hosted_search`：同时返回 OpenAI 网页搜索的来源，这样展示给模型的地址，就能和它自己编出来的地址
    区分开（见 `tools/urls.py`）。`cache_key`：见 `cache_key_for`；`None` 表示保留 SDK 自己按对话生
    成的 key。`layered`：请求自带缓存断点（见 `layers.py`）。断点已经说明了每一部分保留多久，所以旧的
    `prompt_cache_retention` 设置不会再跟着发。`service_tier`：要的档，已经是 `wire_service_tier` 的
    形式。只有主模型的运行会传：辅助的小任务很小，而且不是每个模型都有 Fast 档。
    """
    reasoning = Reasoning(effort=cfg.reasoning_effort)
    if cfg.reasoning_context is not None:
        reasoning = Reasoning(effort=cfg.reasoning_effort, context=cfg.reasoning_context)
    stateless_responses = cfg.api == "responses" and not cfg.store
    include = ["reasoning.encrypted_content"] if stateless_responses else []
    if hosted_search:
        include.append("web_search_call.action.sources")
    extra: dict[str, Any] = {}
    if cache_key:
        extra["prompt_cache_key"] = cache_key
    if service_tier:
        extra["service_tier"] = service_tier
    return ModelSettings(
        reasoning=reasoning,
        verbosity=cfg.verbosity,
        store=cfg.store if cfg.api == "responses" else None,
        # Stateless mode: ask for encrypted reasoning so it can be replayed from our own log.
        # 无状态模式：要求返回加密的推理内容，这样就能从我们自己的日志重放它。
        response_include=include or None,
        extra_args=extra or None,
        prompt_cache_retention=cfg.prompt_cache_retention if cache_key and not layered else None,
        # Keep the provider's own usage record: it says how much of what was written is kept for
        # 12 hours and how much for 30 minutes, which the SDK's normalised usage leaves out.
        # 保留服务商自己的用量记录：它说明写进去的东西里，多少保留 12 小时、多少保留 30 分钟，而 SDK
        # 规范化之后的用量里没有这一项。
        preserve_raw_usage=True,
        timeout=cfg.timeout_s,
        retry=ModelRetrySettings(
            max_retries=0 if recall else cfg.max_retries,
            backoff={"initial_delay": 1.0, "max_delay": 30.0, "multiplier": 2.0, "jitter": True},
            policy=retry_policies.any(
                retry_policies.provider_suggested(),
                retry_policies.network_error(),
                retry_policies.http_status([408, 429, 500, 502, 503, 504]),
            ),
        ),
    )
