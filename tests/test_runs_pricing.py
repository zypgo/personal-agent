import pytest

from personal_agent.core.runs import RunStore
from personal_agent.harness.pricing import LONG_CONTEXT_THRESHOLD, cost_usd, is_known, price_for


def test_known_and_dated_models():
    assert price_for("gpt-6.1-sol").input == 2.0
    assert price_for("gpt-6.1-sol-2026-10-28").output == 10.0
    assert price_for("gpt-6-luna").cached_input == 0.01
    # 前缀必须在连字符的边界上结束
    assert price_for("gpt-6.1-solar") is None  # prefix must end at a dash boundary
    assert is_known("gpt-6-astra") and not is_known("mystery-model")


def test_cost_basic_and_cached():
    # 200k fresh input ($2/M) + 200k output ($10/M); below the long-context threshold
    # 20 万新输入（每百万 2 美元）+ 20 万输出（每百万 10 美元）；低于长上下文的阈值
    cost = cost_usd("gpt-6.1-sol", input_tokens=200_000, output_tokens=200_000)
    assert cost == pytest.approx(0.2 * 2.0 + 0.2 * 10.0)
    # 160k of that input was cached ($0.10/M instead of $2/M)
    # 其中 16 万输入是被缓存的（每百万 0.10 美元，而不是 2 美元）
    cost = cost_usd("gpt-6.1-sol", input_tokens=200_000, cached_tokens=160_000, output_tokens=0)
    assert cost == pytest.approx(0.04 * 2.0 + 0.16 * 0.10)


def test_a_million_token_request_is_billed_at_the_long_context_rate():
    # 1M input is above 272k: input and output are surcharged (2x and 1.5x) for the whole request
    # 100 万输入超过了 27.2 万：整次请求的输入和输出都要加价（分别是 2 倍和 1.5 倍）
    cost = cost_usd("gpt-6.1-sol", input_tokens=1_000_000, output_tokens=1_000_000)
    assert cost == pytest.approx(1.0 * 2.0 * 2 + 1.0 * 10.0 * 1.5)


def test_cache_writes_cost_more():
    base = cost_usd("gpt-6.1-sol", input_tokens=100_000, output_tokens=0)
    with_write = cost_usd(
        "gpt-6.1-sol", input_tokens=100_000, cache_write_tokens=100_000, output_tokens=0
    )
    assert with_write == pytest.approx(base * 1.25)


def test_a_write_kept_for_twelve_hours_costs_twice_as_much_as_one_kept_for_thirty_minutes():
    """The price of writing depends on how long the entry is kept: 1.25x the input price for 30
    minutes, 2.5x for 12 hours (measured against the API's `cache_write_tokens_details`).

    写入的价格取决于条目保留多久：30 分钟是输入价的 1.25 倍，12 小时是 2.5 倍（对照 API 的
    `cache_write_tokens_details` 量过）。
    """
    plain = cost_usd("gpt-6.1-sol", input_tokens=100_000, output_tokens=0)
    short = cost_usd(
        "gpt-6.1-sol", input_tokens=100_000, cache_write_tokens=100_000, output_tokens=0
    )
    long = cost_usd(
        "gpt-6.1-sol",
        input_tokens=100_000,
        cache_write_tokens=100_000,
        cache_write_12h_tokens=100_000,
        output_tokens=0,
    )
    assert short == pytest.approx(plain * 1.25)
    assert long == pytest.approx(plain * 2.5)


def test_a_write_is_split_between_the_two_lifetimes():
    mixed = cost_usd(
        "gpt-6.1-sol",
        input_tokens=100_000,
        cached_tokens=20_000,
        cache_write_tokens=30_000,
        cache_write_12h_tokens=20_000,
        output_tokens=0,
    )
    fresh, cached, short, long = 50_000, 20_000, 10_000, 20_000
    assert mixed == pytest.approx(
        (fresh * 2.0 + cached * 0.10 + short * 2.0 * 1.25 + long * 2.0 * 2.5) / 1_000_000
    )


def test_a_12h_figure_larger_than_the_write_is_not_taken_at_face_value():
    """A broken usage record must not make a request cost more than writing all of it for 12 hours.

    一份坏掉的用量记录，不能让一次请求的花费，超过把它全部按 12 小时写入的价钱。
    """
    capped = cost_usd(
        "gpt-6.1-sol",
        input_tokens=10_000,
        cache_write_tokens=1000,
        cache_write_12h_tokens=999_999,
        output_tokens=0,
    )
    assert capped == pytest.approx((9000 * 2.0 + 1000 * 2.0 * 2.5) / 1_000_000)


@pytest.mark.parametrize(
    ("model", "input_price", "cached_price", "output_price"),
    [
        ("gpt-6.2-astra", 8.0, 0.40, 40.0),
        ("gpt-6.2-sol", 2.0, 0.10, 10.0),
        ("gpt-6-astra", 10.0, 1.0, 50.0),
        ("gpt-6.1-terra", 1.0, 0.05, 5.0),
        ("gpt-6-luna", 0.10, 0.01, 0.50),
        ("gpt-6-sol", 2.0, 0.20, 10.0),
        ("gpt-5.6-terra", 2.0, 0.20, 12.0),
        ("gpt-5.6-luna", 0.20, 0.02, 1.20),
    ],
)
def test_the_models_on_the_price_list_cost_what_the_price_page_says(
    model, input_price, cached_price, output_price
):
    price = price_for(model)
    assert price is not None
    assert (price.input, price.cached_input, price.output) == (
        input_price,
        cached_price,
        output_price,
    )


def test_a_model_with_no_published_price_is_priced_like_the_dearest_one():
    """gpt-5.6-sol is only listed at a promotional rate that ends on 2026-11-30."""
    assert not is_known("gpt-5.6-sol")
    assert cost_usd("gpt-5.6-sol", input_tokens=1000, output_tokens=1000) == cost_usd(
        "gpt-6-astra", input_tokens=1000, output_tokens=1000
    )


def test_what_a_request_would_have_cost_without_a_cache():
    from personal_agent.harness.pricing import uncached_cost_usd

    assert uncached_cost_usd("gpt-6.1-sol", input_tokens=200_000, output_tokens=1000) == (
        cost_usd("gpt-6.1-sol", input_tokens=200_000, output_tokens=1000)
    )
    assert uncached_cost_usd("gpt-6.1-sol", input_tokens=200_000, output_tokens=0) > cost_usd(
        "gpt-6.1-sol", input_tokens=200_000, cached_tokens=150_000, output_tokens=0
    )


def test_long_context_surcharge_applies_to_the_whole_request():
    n = LONG_CONTEXT_THRESHOLD + 1
    normal = cost_usd("gpt-6.1-sol", input_tokens=n - 2, output_tokens=1000)
    long = cost_usd("gpt-6.1-sol", input_tokens=n, output_tokens=1000)
    assert long > normal * 1.9


def test_unknown_model_is_priced_conservatively():
    unknown = cost_usd("some-new-model", input_tokens=1000, output_tokens=1000)
    assert unknown == cost_usd("gpt-6-astra", input_tokens=1000, output_tokens=1000)


@pytest.fixture
def runs(db, clock):
    return RunStore(db, clock)


def test_run_lifecycle(runs, clock):
    run_id = runs.start(
        session_key="main", trigger="message", profile="full", model="gpt-6.1-sol", event_ids=[1, 2]
    )
    rec = runs.get(run_id)
    assert rec.status == "running" and rec.event_ids == [1, 2] and rec.finished_at is None

    runs.add_usage(
        run_id,
        input_tokens=100,
        cached_tokens=40,
        output_tokens=10,
        reasoning_tokens=4,
        cost_usd=0.01,
    )
    runs.add_usage(run_id, input_tokens=50, output_tokens=5, cost_usd=0.005)
    runs.add_tool_call(run_id)
    runs.mark_tainted(run_id)
    clock.advance(3)
    runs.finish(run_id, "completed", final_text="all done")

    rec = runs.get(run_id)
    assert (rec.requests, rec.input_tokens, rec.cached_tokens, rec.output_tokens) == (
        2,
        150,
        40,
        15,
    )
    assert rec.reasoning_tokens == 4 and rec.tool_calls == 1 and rec.tainted
    assert rec.cost_usd == pytest.approx(0.015)
    assert (
        rec.status == "completed" and rec.final_text == "all done" and rec.finished_at is not None
    )


def test_cost_since_for_budgets(runs, clock):
    a = runs.start(session_key="main", trigger="message", profile="full", model="m", event_ids=[])
    runs.add_usage(a, cost_usd=1.5)
    clock.advance(86_400)
    b = runs.start(
        session_key="timer:x", trigger="timer", profile="scheduled", model="m", event_ids=[]
    )
    runs.add_usage(b, cost_usd=0.25)
    assert runs.cost_since(clock.now() - 3600) == pytest.approx(0.25)
    assert runs.cost_since(0) == pytest.approx(1.75)
    assert runs.cost_since(0, session_key="main") == pytest.approx(1.5)


def test_orphaned_runs_are_failed_at_startup(runs):
    a = runs.start(session_key="main", trigger="message", profile="full", model="m", event_ids=[])
    b = runs.start(session_key="main", trigger="message", profile="full", model="m", event_ids=[])
    runs.finish(b, "completed")
    assert runs.recover_orphans() == 1
    assert runs.get(a).status == "failed" and "stopped" in runs.get(a).error
    assert runs.get(b).status == "completed"


def test_rejects_unknown_status(runs):
    a = runs.start(session_key="main", trigger="message", profile="full", model="m", event_ids=[])
    with pytest.raises(ValueError):
        runs.finish(a, "exploded")


# ---- speech-to-text ----------------------------------------------------------------------------
# ---- 语音转文字 ----
def test_listening_is_priced_per_minute():
    from personal_agent.harness.pricing import TRANSCRIBE_PER_MINUTE, transcription_cost_usd

    rate = TRANSCRIBE_PER_MINUTE["gpt-transcribe"]
    assert transcription_cost_usd("gpt-transcribe", 60) == pytest.approx(rate)
    assert transcription_cost_usd("gpt-transcribe", 90) == pytest.approx(rate * 1.5)
    assert transcription_cost_usd("gpt-transcribe", 0) == 0.0


def test_an_unknown_speech_model_is_priced_pessimistically_not_at_zero():
    from personal_agent.harness.pricing import TRANSCRIBE_PER_MINUTE, transcription_cost_usd

    assert (
        transcription_cost_usd("some-new-model", 60) > max(TRANSCRIBE_PER_MINUTE.values()) - 1e-12
    )
