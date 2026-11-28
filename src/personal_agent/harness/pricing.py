"""Token prices, used for per-run cost accounting and budget enforcement.

Prices are USD per 1M tokens (OpenAI pricing page, Standard tier, GPT-6 and GPT-5.6 families). They
are an estimate used to stop runaway spend, not an invoice: keep them in sync with the pricing page
when it changes.

token 的价格，用于每次运行的成本核算和预算执行。

价格是每百万 token 多少美元（OpenAI 价格页面，Standard 档，GPT-6 和 GPT-5.6 系列）。它们只是一个估算，
用来阻止失控的花费，不是账单：价格页面变了，就要跟着同步。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input: float
    cached_input: float
    output: float


PRICES: dict[str, Price] = {
    "gpt-6.2-astra": Price(8.00, 0.40, 40.00),
    "gpt-6.2-sol": Price(2.00, 0.10, 10.00),
    "gpt-6-astra": Price(10.00, 1.00, 50.00),
    "gpt-6.1-sol": Price(2.00, 0.10, 10.00),
    "gpt-6-sol": Price(2.00, 0.20, 10.00),
    "gpt-6.1-terra": Price(1.00, 0.05, 5.00),
    "gpt-6-luna": Price(0.10, 0.01, 0.50),
    "gpt-5.6-terra": Price(2.00, 0.20, 12.00),
    "gpt-5.6-luna": Price(0.20, 0.02, 1.20),
    # gpt-5.6-sol is left out on purpose: the pricing page lists it at a promotional rate that ends
    # on 2026-11-30 and publishes no rate for afterwards. Until someone confirms one it is priced
    # like the most expensive model, which can only make a budget stricter.
    # 故意不列 gpt-5.6-sol：价格页面给它的是一个到 2026-11-30 结束的促销价，之后的价格没有公布。在有人
    # 确认之前，它按最贵的模型计价，这只会让预算更严。
}

# Requests above this many input tokens are billed at 2x input/cache and 1.5x output.
# 输入 token 超过这个数的请求，按输入和缓存的 2 倍、输出的 1.5 倍计费。
LONG_CONTEXT_THRESHOLD = 272_000

# Writing a prompt prefix into the cache costs more than reading the input fresh, and the premium
# depends on how long the entry is kept: 1.25x the input price for 30 minutes, 2.5x for 12 hours.
# 把提示词开头写进缓存，比直接读新输入贵，贵多少取决于条目保留多久：30 分钟是输入价的 1.25 倍，12 小时
# 是 2.5 倍。
WRITE_30M_MULTIPLIER = 1.25
WRITE_12H_MULTIPLIER = 2.5
CACHE_WRITE_MULTIPLIER = (
    WRITE_30M_MULTIPLIER  # the name older code and tests use / 旧代码和测试用的名字
)

# Fast mode (what the API called Priority processing until 2026-07-30) bills every token at twice
# the standard rate: input, cached input, cache writes and output alike. OpenAI's pricing page
# lists it that way for gpt-6.2-astra, gpt-6.2-sol, gpt-6-astra and gpt-6.1-sol.
# Fast 模式（API 在 2026-07-30 之前叫 Priority processing）把每个 token 都按标准费率的两倍计费：输入、
# 缓存读取、缓存写入和输出都一样。OpenAI 的价格页面对 gpt-6.2-astra、gpt-6.2-sol、gpt-6-astra 和
# gpt-6.1-sol 都是这样列的。
FAST_MULTIPLIER = 2.0


def tier_multiplier(service_tier: str | None) -> float:
    """What a request costs, as a multiple of the standard tier: twice for Fast (or its old name
    Priority), once for everything else. The configuration only allows those tiers.

    请求的花费，是标准档的多少倍：Fast（或者它的旧名字 Priority）是两倍，其余都是一倍。配置里只允许这几档。
    """
    return FAST_MULTIPLIER if service_tier in ("fast", "priority") else 1.0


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
    cache_write_12h_tokens: int = 0,
    service_tier: str | None = None,
) -> float:
    """Estimated cost of one request. Unknown models are priced like the most expensive known
    one, so a typo or a new model can only make budgets stricter, never looser.

    `cache_write_tokens` is every input token that was written into the cache, as the API reports
    it; `cache_write_12h_tokens` is the part of those that were kept for 12 hours (the rest for
    30 minutes). The API reports both, and the two are priced differently. `service_tier` is the
    tier the request was sent with (see `tier_multiplier`); `None` is the standard tier.

    一次请求的估算成本。未知的模型，按已知最贵的那个计价，所以一个拼写错误或一个新模型，只会让预算更
    严，绝不会更松。

    `cache_write_tokens` 是 API 报告的、被写进缓存的全部输入 token；`cache_write_12h_tokens` 是其中保留
    12 小时的那部分（其余保留 30 分钟）。API 两个数都会报告，而且两者的价格不同。`service_tier` 是请求发
    出时用的档（见 `tier_multiplier`）；`None` 就是标准档。
    """
    price = price_for(model) or _CONSERVATIVE
    long_context = input_tokens > LONG_CONTEXT_THRESHOLD
    in_rate = price.input * (2.0 if long_context else 1.0)
    cache_rate = price.cached_input * (2.0 if long_context else 1.0)
    out_rate = price.output * (1.5 if long_context else 1.0)
    written = max(cache_write_tokens, 0)
    long_lived = min(max(cache_write_12h_tokens, 0), written)
    short_lived = written - long_lived
    fresh = max(input_tokens - cached_tokens - written, 0)
    total = (
        fresh * in_rate
        + cached_tokens * cache_rate
        + short_lived * in_rate * WRITE_30M_MULTIPLIER
        + long_lived * in_rate * WRITE_12H_MULTIPLIER
        + output_tokens * out_rate
    )
    return total * tier_multiplier(service_tier) / 1_000_000


def uncached_cost_usd(
    model: str, *, input_tokens: int, output_tokens: int, service_tier: str | None = None
) -> float:
    """What the same request would have cost with no prompt cache at all: every input token at the
    plain input price. The yardstick for "how much did the cache save".

    同一次请求，在完全没有提示词缓存时的成本：每个输入 token 都按普通输入价。用来衡量“缓存省了多少”。
    """
    return cost_usd(
        model, input_tokens=input_tokens, output_tokens=output_tokens, service_tier=service_tier
    )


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
