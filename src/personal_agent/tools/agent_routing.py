"""Choose recipients for a proposal from the current space's authorized connections.

Owner declarations describe the intended use and cost class. Worker reports are evidence
of contact only. A provider preference never adds a capability or an execution grant.

只在当前空间已授权的连接中选择收件人。能力、费用档由连接所有者声明，执行端上报不能扩大授权。
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import partial
from itertools import product
from typing import Any, Literal

from personal_agent.orchestration.models import OrchestrationError, steps_plan, string_list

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


@dataclass(frozen=True)
class RoutingPolicy:
    task_kind: TaskKind = "general"
    max_cost: CostLimit = "any"
    require_recent: bool = False
    required_capabilities: tuple[str, ...] = ()

    @classmethod
    def from_args(
        cls,
        task_kind: TaskKind,
        max_cost: CostLimit,
        require_recent: bool,
        required_capabilities: list[str] | None,
    ) -> RoutingPolicy:
        required = string_list(required_capabilities or [], "required capability", limit=32)
        if any(item.startswith("cost:") for item in required):
            raise OrchestrationError("Use max_cost for cost limits.")
        return cls(task_kind, max_cost, require_recent, tuple(required))

    def fields(self) -> dict[str, Any]:
        return {
            "task_kind": self.task_kind,
            "max_cost": self.max_cost,
            "require_recent": self.require_recent,
            "required_capabilities": list(self.required_capabilities),
        }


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
    if role in SKILLS and role not in agent["specialties"]:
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
        "fit": "declared" if role in agent["specialties"] else "unspecified",
        "cost": agent["cost"],
        "contact": agent["contact"],
        "wake_mode": agent["wake_mode"],
        "warnings": warnings,
        **({"fallback_reasons": sorted(fallback)} if fallback else {}),
    }


def _layout(kind: TaskKind, steps: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    workflow = WORKFLOWS.get(kind)
    names = workflow or (kind,)
    expected = [
        {"id": name, "depends_on": [names[i - 1]] if i else [], "agent_id": "auto"}
        for i, name in enumerate(names)
    ]
    if steps is None:
        return expected
    clean = steps_plan(steps)
    if workflow:
        # Dependencies grant access to accepted results. Never silently add an edge.
        # 依赖代表可读上游已验收成果，不能悄悄增加一条边。
        if [(s["id"], s["depends_on"]) for s in clean] != [
            (s["id"], s["depends_on"]) for s in expected
        ]:
            raise OrchestrationError(
                "Use the exact step ids and dependencies from list_agents for this workflow."
            )
    elif len(clean) > 1 and (kind != "general" or any(s["agent_id"] == "auto" for s in clean)):
        raise OrchestrationError(
            "Use a named workflow or explicit ids for a custom multi-step plan."
        )
    return clean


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
    layout = _layout(policy.task_kind, steps)
    workflow = policy.task_kind in WORKFLOWS
    catalog = [
        _candidate(a, actor, visibility, policy, now) for a in agents if a["state"] == "active"
    ]
    choices: list[list[dict[str, Any]]] = []
    roles = []
    reasons: set[str] = set()
    missing: dict[str, list[str]] = {}
    for step in layout:
        role = policy.task_kind
        if workflow:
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
        candidates.sort(key=partial(_rank, role=role, actor=actor))
        if not candidates:
            missing[step["id"]] = sorted(blocked or {"no_authorized_agent"})
            reasons.update(missing[step["id"]])
        # A workflow has at most three distinct roles. For each role, at most k - 1
        # better matches could be needed elsewhere. Bound the search to 3**3, even
        # with thousands of connections. Custom plans have one pinned choice per step.
        choices.append(candidates[: len(layout)] if workflow else candidates[:1])
    selected = next(
        (
            group
            for group in product(*choices)
            if not workflow or len({agent["id"] for agent in group}) == len(layout)
        ),
        None,
    )
    if selected is None and not reasons:
        reasons.add("distinct_agents_required")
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
    return catalog, {
        **policy.fields(),
        "visibility": visibility,
        "as_of": now,
        "steps": decisions,
        "reasons": sorted(reasons),
        **({"blocked_steps": missing} if missing else {}),
        "requires_human_approval": True,
    }
