"""Strict V4 browser/worker contracts. Authenticate before reading any body.

严格的 V4 浏览器和 worker 契约。先认证，再读任何请求体。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import ConfigDict, Field

from personal_agent.channels.web.contracts import RequestModel
from personal_agent.tools.agent_routing import CostLimit, RoutingPolicy, RoutingSeat, TaskKind

Identifier = Annotated[str, Field(min_length=1, max_length=128)]
AgentKind = Literal["grok", "muse", "personal_agent", "codex", "cursor"]
WakeMode = Literal["manual", "grok_routine", "native_schedule", "verified_hook"]


class AgentInput(RequestModel):
    name: Annotated[str, Field(min_length=1, max_length=100)]
    kind: AgentKind
    allowed_actor_ids: Annotated[list[str], Field(max_length=32)] = Field(default_factory=list)
    shared_environment: bool = False
    capabilities: Annotated[list[str], Field(max_length=32)] = Field(default_factory=list)
    secret_env: dict[str, str] = Field(default_factory=dict)
    wake_mode: WakeMode = "manual"


class StepInput(RequestModel):
    id: Identifier
    agent_id: Identifier
    prompt: Annotated[str, Field(min_length=1, max_length=16000)]
    depends_on: Annotated[list[str], Field(max_length=16)] = Field(default_factory=list)
    acceptance: Annotated[str, Field(max_length=4000)] = ""
    required: bool = True


class RoutingPreviewInput(RequestModel):
    # New routing options are strict. Ignoring a misspelled ceiling can select a costlier agent.
    # 不忽略写错的费用上限或其它约束，防止无意放宽选人条件。
    model_config = ConfigDict(extra="forbid")

    task_kind: TaskKind
    max_cost: CostLimit = "any"
    require_recent: bool = False
    visibility: Literal["private", "space"] = "private"
    seats: Annotated[list[RoutingSeat], Field(min_length=1, max_length=6)] | None = None

    def policy(self) -> RoutingPolicy:
        return RoutingPolicy.from_args(
            self.task_kind, self.max_cost, self.require_recent, None, self.seats
        )


class RoutingInput(RoutingPreviewInput):
    preview_id: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class TaskInput(RequestModel):
    client_request_id: Identifier
    title: Annotated[str, Field(min_length=1, max_length=200)]
    steps: Annotated[list[StepInput], Field(min_length=1, max_length=16)]
    timeout_s: Annotated[float, Field(ge=60, le=604800, allow_inf_nan=False)] = 86400
    visibility: Literal["private", "space"] = "private"
    routing: RoutingInput | None = None


class RoutedTaskInput(TaskInput):
    """A client using the routed endpoint cannot accidentally submit a plain task."""

    model_config = ConfigDict(extra="forbid")
    routing: RoutingInput


class PlanDecision(RequestModel):
    revision: Annotated[int, Field(ge=1)]
    plan_hash: Annotated[str, Field(min_length=64, max_length=64)]


class ResultDecision(PlanDecision):
    step_id: Identifier
    attempt_id: Identifier
    reason: Annotated[str, Field(max_length=4000)] = ""


class AnswerInput(RequestModel):
    answer: Annotated[str, Field(min_length=1, max_length=8000)]


class SnoozeInput(RequestModel):
    hours: Annotated[float, Field(gt=0, le=720, allow_inf_nan=False)] = 24


class StoppedInput(RequestModel):
    step_id: Identifier
    attempt_id: Identifier
    note: Annotated[str, Field(min_length=1, max_length=1000)]


class WakeStoppedInput(RequestModel):
    note: Annotated[str, Field(min_length=1, max_length=1000)]


class HelloInput(RequestModel):
    capabilities: Annotated[list[str], Field(max_length=32)] = Field(default_factory=list)
    runtime_version: Annotated[str | None, Field(min_length=1, max_length=100)] = None


class ClaimInput(RequestModel):
    worker_id: Identifier
    task_id: Identifier | None = None
    lease_seconds: Annotated[int, Field(ge=30, le=900)] = 300


class AttemptInput(RequestModel):
    generation: Annotated[int, Field(ge=1)]
    lease_token: Annotated[str, Field(min_length=1, max_length=200)] = Field(repr=False)


class HeartbeatInput(AttemptInput):
    lease_seconds: Annotated[int, Field(ge=30, le=900)] = 300
    state: Literal["running", "waiting_input"] = "running"


class UncertainInput(AttemptInput):
    reason: Annotated[str, Field(min_length=1, max_length=1000)]


class EventInput(AttemptInput):
    sequence: Annotated[int, Field(ge=1, le=2**53 - 1)]
    kind: Literal["progress", "started", "checkpoint"] = "progress"
    text: Annotated[str, Field(max_length=8000)] = ""


class FileInput(RequestModel):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    mime: Annotated[str, Field(max_length=100)] = "application/octet-stream"
    content_base64: Annotated[str, Field(max_length=2796204)] = Field(repr=False)
    sha256: Annotated[str, Field(min_length=64, max_length=64)]


class ResultInput(AttemptInput):
    status: Literal["succeeded", "failed", "cancelled"] = "succeeded"
    text: Annotated[str, Field(max_length=64000)] = ""
    artifacts: Annotated[list[FileInput], Field(max_length=8)] = Field(default_factory=list)


class QuestionInput(AttemptInput):
    request_id: Identifier
    text: Annotated[str, Field(min_length=1, max_length=4000)]
    choices: Annotated[list[str], Field(max_length=8)] = Field(default_factory=list)
