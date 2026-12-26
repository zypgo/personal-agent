"""Failure taxonomy for runs.

The inbox needs to know whether a failure is the *event's* fault (a bug triggered by this
input: counts toward the poison-pill limit) or the *environment's* (network down, rate limit,
bad or missing API key: retry later, never kill the event).

运行失败的分类。

收件箱需要知道，一次失败是*事件*的错（这个输入触发的 bug：计入毒丸上限），还是*环境*的错（断网、限流、
API 密钥不对或缺失：稍后重试，绝不杀掉事件）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace

import openai

from personal_agent.core.budget import BudgetExceeded
from personal_agent.security.redact import known_secret_values, redact

__all__ = [
    "BudgetExceeded",
    "Failure",
    "ModelUnavailable",
    "PreferencesProblem",
    "RunFailure",
    "RunTimedOut",
    "ToolVerificationRequired",
    "VerificationPending",
    "classify",
]


class ModelUnavailable(Exception):
    """The model endpoint cannot be used at all (for example, no API key configured).

    模型端点完全用不了（比如没有配置 API 密钥）。
    """


class PreferencesProblem(Exception):
    """The owner's preferences could not be read; the run was stopped on purpose.

    主人的偏好读不出来；这次运行是有意停掉的。
    """


class ToolVerificationRequired(Exception):
    """An effect cannot be established. Stop before sending another model request."""


class RunTimedOut(Exception):
    """A run took longer than `runtime.run_timeout_s` and was stopped.

    一次运行超过了 `runtime.run_timeout_s`，被停掉了。
    """


@dataclass(frozen=True)
class Failure:
    environmental: bool
    retry_in: float
    summary: str
    user_hint: str | None = None
    """What the owner can do about it, if anything."""
    notice_key: str | None = None
    """Tell the owner once per key, even when no conversation is waiting (a paused budget)."""


class RunFailure(Exception):
    """Carry the retry policy and the affected part of a mixed claim to the worker."""

    def __init__(self, failure: Failure, event_ids: tuple[int, ...] = ()) -> None:
        self.failure = failure
        self.event_ids = event_ids
        super().__init__(failure.summary)

    @classmethod
    def private(cls, cause: Exception) -> RunFailure:
        # Never persist an endpoint's copy of the private prompt.
        return cls(replace(classify(cause), summary="Model request with private context failed"))


class VerificationPending(RunFailure):
    """The audit decision committed, but the notice and event acknowledgement did not."""

    def __init__(self, event_ids: tuple[int, ...]) -> None:
        super().__init__(
            Failure(False, 0.0, "tool verification pending", "操作结果未能确认，请先核实。"),
            event_ids,
        )


def classify(exc: BaseException) -> Failure:
    if isinstance(exc, RunFailure):
        return exc.failure
    text = redact(f"{type(exc).__name__}: {exc}"[:600], known_secret_values(os.environ))
    if isinstance(exc, ModelUnavailable):
        return Failure(
            True,
            300.0,
            text,
            "还没有配置模型的 API 密钥。运行 `pa doctor`，看看该设置哪个变量。",
        )
    if isinstance(exc, BudgetExceeded) and exc.scope == "daily":
        return Failure(
            True,
            exc.resets_in_s or 3600.0,
            text,
            f"今天的预算（${exc.limit:.2f}）用完了，过了零点会接着做。"
            "想今天多给 $2，运行 `pa budget extend 2`。",
            notice_key="budget:daily",
        )
    if isinstance(exc, BudgetExceeded):
        return Failure(
            False,
            0.0,
            text,
            f"这件事花到了费用上限（${exc.limit:.2f}），已经停下。",
        )
    if isinstance(exc, RunTimedOut):
        return Failure(False, 0.0, text, "这次花的时间太长，我先停下了。已经做完的部分都保留着。")
    if isinstance(exc, PreferencesProblem):
        return Failure(
            True,
            120.0,
            text,
            "没能读懂你的偏好文件，我先停下来，不乱猜。",
        )
    if isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        return Failure(
            True,
            300.0,
            text,
            "模型服务拒绝了这个 API 密钥。运行 `pa doctor` 检查一下配置的密钥。",
        )
    if isinstance(exc, openai.RateLimitError):
        quota = "insufficient_quota" in str(exc)
        return Failure(
            True,
            900.0 if quota else 60.0,
            text,
            "模型服务的账户额度用完了。" if quota else None,
        )
    if isinstance(
        exc, openai.APITimeoutError | openai.APIConnectionError | openai.InternalServerError
    ):
        return Failure(True, 30.0, text)
    if isinstance(exc, openai.APIStatusError) and getattr(exc, "status_code", 0) in (
        408,
        409,
        429,
        500,
        502,
        503,
        504,
    ):
        return Failure(True, 30.0, text)
    # Everything else (including MaxTurnsExceeded, ModelBehaviorError, UserError and 4xx request
    # errors) is attributable to this event or to our own code: it counts toward the attempt limit.
    # 其他一切（包括 MaxTurnsExceeded、ModelBehaviorError、UserError 和 4xx 请求错误），都可归因于这
    # 个事件，或者我们自己的代码：它计入尝试次数的上限。
    return Failure(False, 0.0, text)
