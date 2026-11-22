"""Token prices, used for per-run cost accounting and budget enforcement.

Prices are USD per 1M tokens (OpenAI pricing page, GPT-6 family). They are an estimate used to
stop runaway spend, not an invoice: keep them in sync with the pricing page when it changes.

token 的价格，用于每次运行的成本核算和预算执行。

价格是每百万 token 多少美元（OpenAI 价格页面，GPT-6 系列）。它们只是一个估算，用来阻止失控的花费，不
是账单：价格页面变了，就要跟着同步。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    cached_input: float
    output: float


PRICES: dict[str, Price] = {
    "gpt-6-astra": Price(10.00, 1.00, 50.00),
    "gpt-6.1-sol": Price(2.00, 0.10, 10.00),
    "gpt-6-sol": Price(2.00, 0.20, 10.00),
    "gpt-6.1-terra": Price(1.00, 0.05, 5.00),
    "gpt-6-luna": Price(0.10, 0.01, 0.50),
}

# Requests above this many input tokens are billed at 2x input/cache and 1.5x output.
# 输入 token 超过这个数的请求，按输入和缓存的 2 倍、输出的 1.5 倍计费。
LONG_CONTEXT_THRESHOLD = 272_000
CACHE_WRITE_MULTIPLIER = 1.25

_CONSERVATIVE = PRICES["gpt-6-astra"]


def price_for(model: str) -> Price | None:
    """Exact id, or a dated snapshot of a known id (`gpt-6.1-sol-2026-10-28`).

    精确的 id，或者一个已知 id 的带日期快照（`gpt-6.1-sol-2026-10-28`）。
    """
    for known in sorted(PRICES, key=len, reverse=True):
        if model == known or model.startswith(known + "-"):
            return PRICES[known]
    return None


def is_known(model: str) -> bool:
    return price_for(model) is not None


def cost_usd(
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> float:
    """Estimated cost of one request. Unknown models are priced like the most expensive known
    one, so a typo or a new model can only make budgets stricter, never looser.

    一次请求的估算成本。未知的模型，按已知最贵的那个计价，所以一个拼写错误或一个新模型，只会让预算更
    严，绝不会更松。
    """
    price = price_for(model) or _CONSERVATIVE
    long_context = input_tokens > LONG_CONTEXT_THRESHOLD
    in_rate = price.input * (2.0 if long_context else 1.0)
    cache_rate = price.cached_input * (2.0 if long_context else 1.0)
    out_rate = price.output * (1.5 if long_context else 1.0)
    fresh = max(input_tokens - cached_tokens - cache_write_tokens, 0)
    total = (
        fresh * in_rate
        + cached_tokens * cache_rate
        + cache_write_tokens * in_rate * CACHE_WRITE_MULTIPLIER
        + output_tokens * out_rate
    )
    return total / 1_000_000


# Speech-to-text is billed by the minute of audio (USD, OpenAI pricing page, 2026-11).
# 语音转文字按音频的分钟数计费（美元，OpenAI 价格页面，2026-11）。
TRANSCRIBE_PER_MINUTE: dict[str, float] = {
    "gpt-transcribe": 0.0045,
    "gpt-4o-mini-transcribe": 0.003,
    "gpt-4o-transcribe": 0.006,
    "whisper-1": 0.006,
}
_TRANSCRIBE_UNKNOWN = 0.006


def transcription_cost_usd(model: str, seconds: float) -> float:
    """Estimated cost of transcribing `seconds` of audio. Unknown models count at the highest
    known rate, so a typo or a new model never makes the budget look better than it is.

    转写 `seconds` 秒音频的估算成本。未知的模型，按已知最高的费率算，所以一个拼写错误或一个新模型，
    绝不会让预算看起来比实际更宽裕。
    """
    rate = TRANSCRIBE_PER_MINUTE.get(model, _TRANSCRIBE_UNKNOWN)
    return max(0.0, seconds) / 60.0 * rate
