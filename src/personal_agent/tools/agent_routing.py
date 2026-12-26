"""Choose recipients for a proposal from the current space's authorized connections.

Owner declarations describe the intended use and cost class. Worker reports are evidence
of contact only. A provider preference never adds a capability or an execution grant.

只在当前空间已授权的连接中选择收件人。能力、费用档由连接所有者声明，执行端上报不能扩大授权。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, replace
from functools import partial
from heapq import nsmallest
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from personal_agent.channels.pairing import clean_label
from personal_agent.orchestration.models import (
    OrchestrationError,
    digest,
    identifier,
    steps_plan,
    string_list,
)
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import strip_invisible

TaskKind = Literal[
    "general",
    "research",
    "synthesis",
    "verify",
    "review",
    "coding",
    "research_synthesis_verify",
    "research_synthesis_review",
    "independent_review",
    "single",
    "swarm",
]
CostLimit = Literal["any", "included", "low", "standard", "high"]
COSTS = ("included", "low", "standard", "high")
RECENT_SECONDS = 120

# These are hints for breaking ties between suitable agents, never capability defaults.
# 同样合适的助手之间才比较提供方偏好，不能用品牌推定能力。
PREFERRED = {"research": "grok", "synthesis": "muse", "verify": "codex", "coding": "codex"}
SKILLS = {
    "research": {"research", "web_research", "web_search", "x_search"},
    "synthesis": {"synthesis", "summarize", "summarization"},
    "verify": {"verify", "verification", "run_tests", "testing"},
    "review": {"review", "independent_review", "code_review"},
    "coding": {"coding", "code"},
}
WORKFLOWS = {
    "research_synthesis_verify": ("research", "synthesis", "verify"),
    "research_synthesis_review": ("research", "synthesis", "review"),
    "independent_review": ("draft", "review"),
}


class RoutingSeat(BaseModel):
    """A role and a hard recipient constraint. Only 'auto' leaves the choice open."""

    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, hide_input_in_errors=True)
    id: str = Field(min_length=1, max_length=128)
    role: Literal["general", "research", "synthesis", "verify", "review", "coding", "draft"]
    agent_id: str = Field(min_length=1, max_length=128)

    @property
    def pinned(self) -> bool:
        return self.agent_id != "auto"


def _validated_seats(kind: TaskKind, seats: tuple[RoutingSeat, ...]) -> tuple[RoutingSeat, ...]:
    if not seats:
        if kind == "swarm":
            return (
                RoutingSeat(id="member_1", role="general", agent_id="auto"),
                RoutingSeat(id="member_2", role="general", agent_id="auto"),
                RoutingSeat(id="synthesis", role="synthesis", agent_id="auto"),
            )
        if kind == "single":
            raise OrchestrationError("Choose a specific connection for the single seat.")
        return ()
    if len(seats) > 6:
        raise OrchestrationError("Provide between one and six seats.")
    for seat in seats:
        identifier(seat.agent_id, "seat agent ID")
    if kind == "swarm":
        # Only an explicitly supplied roster can omit the synthesizer. Never shorten a team
        # because no eligible connection was found for its last step.
        # 只有显式给出成员且省略汇总席，才由本人汇总。匹配失败不能自行缩减阵容。
        members = seats
        if seats[-1].id == "synthesis":
            if seats[-1].role != "synthesis":
                raise OrchestrationError("The synthesis seat requires the synthesis role.")
            members = seats[:-1]
        if not 2 <= len(members) <= 5 or any(
            seat.id != f"member_{i}" or seat.role == "draft"
            for i, seat in enumerate(members, start=1)
        ):
            raise OrchestrationError(
                "Use member_1 through member_N (2-5), then optional synthesis."
            )
    elif kind == "single":
        if (
            len(seats) != 1
            or seats[0].id != "single"
            or seats[0].role == "draft"
            or not seats[0].pinned
        ):
            raise OrchestrationError("A single seat needs id=single and a specific connection.")
    elif (
        kind not in WORKFLOWS
        or tuple(s.id for s in seats) != WORKFLOWS[kind]
        or any(s.role != s.id for s in seats)
    ):
        raise OrchestrationError("Use this workflow's exact seat IDs, roles and order.")
    return seats


@dataclass(frozen=True)
class RoutingPolicy:
    task_kind: TaskKind = "general"
    max_cost: CostLimit = "any"
    require_recent: bool = False
    required_capabilities: tuple[str, ...] = ()
    seats: tuple[RoutingSeat, ...] = ()

    def __post_init__(self) -> None:
        # Direct Python callers and the two request adapters must build the same plan.
        object.__setattr__(self, "seats", _validated_seats(self.task_kind, self.seats))

    @classmethod
    def from_args(
        cls,
        task_kind: TaskKind,
        max_cost: CostLimit,
        require_recent: bool,
        required_capabilities: list[str] | None,
        seats: list[RoutingSeat] | None = None,
    ) -> RoutingPolicy:
        required = string_list(required_capabilities or [], "required capability", limit=32)
        if any(item.startswith("cost:") for item in required):
            raise OrchestrationError("Use max_cost for cost limits.")
        if seats == []:
            raise OrchestrationError("Provide between one and six seats.")
        return cls(task_kind, max_cost, require_recent, tuple(required), tuple(seats or ()))

    def fields(self) -> dict[str, Any]:
        return {
            "task_kind": self.task_kind,
            "max_cost": self.max_cost,
            "require_recent": self.require_recent,
            "required_capabilities": list(self.required_capabilities),
            **({"seats": [seat.model_dump() for seat in self.seats]} if self.seats else {}),
        }

    def conditions(self, visibility: str) -> dict[str, Any]:
        # Preserve the original Web preview and retry hashes when no seats are supplied.
        fields = self.fields()
        if not self.required_capabilities:
            fields.pop("required_capabilities")
        return {**fields, "visibility": visibility}

    def pin_steps(self, steps: list[dict[str, Any]]) -> RoutingPolicy:
        """A concrete ID in a direct tool call also binds the seat. Conflicting IDs fail."""
        if not self.seats or len(self.seats) != len(steps):
            return self
        pinned = []
        for seat, step in zip(self.seats, steps, strict=True):
            agent_id = step["agent_id"]
            if not seat.pinned and agent_id != "auto":
                seat = seat.model_copy(update={"agent_id": identifier(agent_id, "agent ID")})
            pinned.append(seat)
        return replace(self, seats=tuple(pinned))

    def swarm(self) -> dict[str, Any] | None:
        if self.task_kind != "swarm":
            return None
        seats = [{"id": s.id, "role": s.role, "pinned": s.pinned} for s in self.seats]
        synthesis = seats.pop() if seats[-1]["id"] == "synthesis" else None
        return {"members": seats, "synthesis": synthesis}


def agent_label(name: str, agent_id: str, secrets: list[str]) -> str:
    """A display label is never an identifier. Redact before truncating the name."""
    text = redact(strip_invisible(name, formatting=True), secrets)
    return unicodedata.normalize("NFC", clean_label(text)) or agent_id


def bind_preview(
    selection: dict[str, Any],
    agents: list[dict[str, Any]],
    *,
    actor: str,
    space_id: str,
    authority: dict[str, int],
    conditions: dict[str, Any],
) -> None:
    """Bind the visible assignment to its authorization and generation, without reserving it."""
    selection["preview_id"] = None
    if not selection["steps"]:
        return
    by_id = {agent["id"]: agent for agent in agents}
    secrets = known_secret_values()
    for step in selection["steps"]:
        agent = by_id[step["agent_id"]]
        name = (
            agent_label(agent["name"], agent["id"], secrets)
            if "seats" in conditions
            else redact(strip_invisible(agent["name"]), secrets)
        )
        step.update(
            agent_name=name if name.strip() else agent["id"],
            agent_generation=agent["generation"],
            shared_environment=agent["shared_environment"],
            fallback_reasons=step.get("fallback_reasons", []),
        )
    selection["preview_id"] = digest([space_id, actor, authority, conditions, selection["steps"]])


def _contact(agent: dict[str, Any], now: float) -> str:
    if agent["availability"] == "offline":
        return "offline"
    seen = agent["last_seen_at"]
    if seen is None or not 0 <= seen <= now:
        return "unknown"
    if now - seen >= RECENT_SECONDS:
        return "stale"
    return "recent" if agent["availability"] == "online" else "unknown"


def _cost(capabilities: list[str]) -> str:
    tiers = [item.removeprefix("cost:") for item in capabilities if item.startswith("cost:")]
    return tiers[0] if len(tiers) == 1 and tiers[0] in COSTS else "unknown"


def _candidate(
    agent: dict[str, Any], actor: str, visibility: str, policy: RoutingPolicy, now: float
) -> dict[str, Any]:
    # Allowlist the model-facing view. In particular no grants, environment references,
    # other users' task identities or worker receipts cross this boundary.
    view = {
        key: agent[key]
        for key in (
            "id",
            "name",
            "kind",
            "owner_id",
            "shared_environment",
            "capabilities",
            "observed_capabilities",
            "wake_mode",
            "state",
            "last_seen_at",
        )
    }
    declared = agent["capabilities"]
    contact = _contact(agent, now)
    cost = _cost(declared)
    specialties = [role for role, tags in SKILLS.items() if tags.intersection(declared)]
    blocked = []
    if visibility == "private" and agent["shared_environment"] and agent["owner_id"] != actor:
        blocked.append("private_shared_environment")
    if agent["occupied"]:
        blocked.append("execution_occupied")
    if agent["wake_pending"]:
        blocked.append("unclaimed_wake")
    if contact == "offline":
        blocked.append("offline")
    elif policy.require_recent and contact != "recent":
        blocked.append("no_recent_contact")
    if agent["wake_mode"] not in ("manual", "native_schedule") and not (
        agent["kind"] == "grok" and agent["wake_mode"] == "grok_routine"
    ):
        blocked.append("unsupported_wake_mode")
    if policy.max_cost != "any":
        if cost == "unknown":
            blocked.append("unknown_cost")
        elif COSTS.index(cost) > COSTS.index(policy.max_cost):
            blocked.append("cost_over_limit")
    if not set(policy.required_capabilities).issubset(declared):
        blocked.append("missing_required_capability")
    if policy.task_kind in SKILLS and policy.task_kind not in specialties:
        blocked.append("specialty_not_declared")
    return {
        **view,
        "availability": {"recent": "online", "offline": "offline"}.get(contact, "unknown"),
        "contact": contact,
        "cost": cost,
        "specialties": specialties,
        "blocked": blocked,
    }


def _rank(agent: dict[str, Any], role: str, actor: str) -> tuple[Any, ...]:
    return (
        agent["contact"] != "recent",
        agent["owner_id"] != actor,
        COSTS.index(agent["cost"]) if agent["cost"] in COSTS else len(COSTS),
        agent["kind"] != PREFERRED.get(role),
        agent["wake_mode"] == "manual",
        agent["id"],
    )


def _decision(
    step: dict[str, Any],
    role: str,
    agent: dict[str, Any],
    catalog: list[dict[str, Any]],
    actor: str,
) -> dict[str, Any]:
    warnings = []
    fallback: set[str] = set()
    if (role in SKILLS and role not in agent["specialties"]) or (
        "pinned" in step and role == "general" and not agent["specialties"]
    ):
        warnings.append("specialty_unconfirmed")
    if role in PREFERRED and agent["kind"] != PREFERRED[role]:
        warnings.append("alternate_provider")
        if step["agent_id"] != "auto":
            fallback.add("explicit_recipient")
        else:
            preferred = [a for a in catalog if a["kind"] == PREFERRED[role]]
            for option in preferred:
                if option["blocked"]:
                    fallback.update(option["blocked"])
                elif role not in option["specialties"]:
                    fallback.add("specialty_not_declared")
                elif _rank(option, role, actor) < _rank(agent, role, actor):
                    # A better-ranked recipient can be reserved for another role in this plan.
                    fallback.add("distinct_agents_required")
                elif agent["contact"] == "recent" and option["contact"] != "recent":
                    fallback.add("preferred_no_recent_contact")
                elif agent["owner_id"] == actor and option["owner_id"] != actor:
                    fallback.add("prefer_own_connection")
                elif option["cost"] == "unknown":
                    fallback.add("unknown_cost")
                else:
                    fallback.add("lower_cost")
            if not preferred:
                fallback.add("no_authorized_preferred_provider")
    if agent["contact"] != "recent":
        warnings.append("no_recent_contact")
    if agent["cost"] == "unknown":
        warnings.append("unknown_cost")
    if agent["wake_mode"] == "manual":
        warnings.append("manual_start")
    elif agent["wake_mode"] == "native_schedule":
        warnings.append("await_native_schedule")
    else:
        warnings.append("routine_unconfirmed")
    return {
        "id": step["id"],
        "agent_id": agent["id"],
        "agent_kind": agent["kind"],
        "depends_on": step["depends_on"],
        "role": role,
        **({"pinned": step["pinned"]} if "pinned" in step else {}),
        "fit": "declared" if role in agent["specialties"] else "unspecified",
        "cost": agent["cost"],
        "contact": agent["contact"],
        "wake_mode": agent["wake_mode"],
        "warnings": warnings,
        **({"fallback_reasons": sorted(fallback)} if fallback else {}),
    }


def _layout(policy: RoutingPolicy, steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    kind = policy.task_kind
    workflow = WORKFLOWS.get(kind)
    if policy.seats:
        expected = []
        for i, seat in enumerate(policy.seats):
            if kind == "swarm":
                deps = [s.id for s in policy.seats[:i]] if seat.id == "synthesis" else []
            else:
                deps = [policy.seats[i - 1].id] if i else []
            expected.append({**seat.model_dump(), "pinned": seat.pinned, "depends_on": deps})
    else:
        names = workflow or (kind,)
        expected = [
            {"id": name, "depends_on": [names[i - 1]] if i else [], "agent_id": "auto"}
            for i, name in enumerate(names)
        ]
    if steps is None:
        return expected
    clean = steps_plan(steps)
    if workflow or policy.seats:
        # Dependencies grant access to accepted results. Never silently add an edge.
        # 依赖代表可读上游已验收成果，不能悄悄增加一条边。
        if [(s["id"], s["depends_on"]) for s in clean] != [
            (s["id"], s["depends_on"]) for s in expected
        ]:
            raise OrchestrationError(
                "Use the exact step ids and dependencies from list_agents for this workflow."
            )
        if policy.seats:
            for seat, step in zip(policy.seats, clean, strict=True):
                if not step["required"]:
                    raise OrchestrationError("Every seat must be required.")
                if seat.pinned and step["agent_id"] not in ("auto", seat.agent_id):
                    raise OrchestrationError("A step conflicts with the pinned seat.")
            return expected
    elif len(clean) > 1 and (kind != "general" or any(s["agent_id"] == "auto" for s in clean)):
        raise OrchestrationError(
            "Use a named workflow or explicit ids for a custom multi-step plan."
        )
    return clean


def _assign(
    choices: list[list[dict[str, Any]]], used: frozenset[str] = frozenset()
) -> list[dict[str, Any]] | None:
    """First ranked complete assignment. A tentative pick never steals a later explicit seat."""
    if len(used) == len(choices):
        return []
    for agent in choices[len(used)]:
        if agent["id"] in used:
            continue
        remaining = _assign(choices, used | {agent["id"]})
        if remaining is not None:
            return [agent, *remaining]
    return None


def route(
    agents: list[dict[str, Any]],
    *,
    actor: str,
    visibility: str,
    now: float,
    policy: RoutingPolicy,
    steps: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Preview and proposal use identical eligibility checks. Only a proposal pins recipients."""
    layout = _layout(policy, steps)
    distinct = bool(policy.seats) or policy.task_kind in WORKFLOWS
    catalog = [
        _candidate(a, actor, visibility, policy, now) for a in agents if a["state"] == "active"
    ]
    choices: list[list[dict[str, Any]]] = []
    roles = []
    reasons: set[str] = set()
    missing: dict[str, list[str]] = {}
    for step in layout:
        role = policy.task_kind
        if policy.seats:
            role = step["role"]
        elif policy.task_kind in WORKFLOWS:
            role = step["id"]
        elif role == "general":
            role = step["id"] if step["id"] in SKILLS else "general"
        roles.append(role)
        target = step["agent_id"]
        candidates = []
        blocked: set[str] = set()
        for agent in catalog:
            if target != "auto" and target != agent["id"]:
                continue
            if agent["blocked"]:
                blocked.update(agent["blocked"])
                continue
            # Old explicit plans may have no declared specialties at all. Keep their
            # unverified fit visible. Automatic and role-specific plans need positive evidence.
            legacy = policy.task_kind == "general" and target != "auto" and not agent["specialties"]
            if role in SKILLS and role not in agent["specialties"] and not legacy:
                blocked.add("specialty_not_declared")
                continue
            candidates.append(agent)
        if not candidates:
            unavailable = (
                "pinned_agent_unavailable" if step.get("pinned") else "no_authorized_agent"
            )
            missing[step["id"]] = sorted(blocked or {unavailable})
            reasons.update(missing[step["id"]])
        # With k seats at most k - 1 better choices can be consumed elsewhere. Keeping
        # the best k per role bounds the search even for a large catalog (k <= 6).
        # 各席只保留前 k 名，其他席至多占去其中 k-1 个连接。自定义老计划仍允许复用。
        count = len(layout) if distinct else 1
        choices.append(nsmallest(count, candidates, key=partial(_rank, role=role, actor=actor)))
    selected = None
    if not reasons:
        selected = _assign(choices) if distinct else [row[0] for row in choices]
        if selected is None:
            reasons.add("distinct_agents_required")
            if policy.seats:
                missing = {s["id"]: ["distinct_agents_required"] for s in layout}
    if steps is not None and reasons:
        raise OrchestrationError("Cannot propose this assignment: " + ", ".join(sorted(reasons)))
    decisions = (
        [
            _decision(step, role, agent, catalog, actor)
            for step, role, agent in zip(layout, roles, selected, strict=True)
        ]
        if selected
        else []
    )
    fields = policy.fields()
    if not selected:
        # Unknown pins and other people's private connections are indistinguishable.
        fields.pop("seats", None)
    return catalog, {
        **fields,
        "visibility": visibility,
        "as_of": now,
        "steps": decisions,
        "reasons": sorted(reasons),
        **({"blocked_steps": missing} if missing else {}),
        "requires_human_approval": True,
    }
