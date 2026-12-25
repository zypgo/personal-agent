"""Exercise the existing proposal, approval, claim, report and acceptance boundaries offline."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from personal_agent.orchestration.models import OrchestrationConflict
from personal_agent.tools.agents import (
    agent_task_status_tool,
    delegate_agents_tool,
    list_agents_tool,
)
from personal_agent.tools.base import Category
from test_routing_agents import approve, assignment, connect, denied, preview, proposal
from test_v4_agent_tools import context, invoke


def chain(*roles):
    return [
        assignment(step=role, previous=roles[i - 1] if i else None) for i, role in enumerate(roles)
    ]


def report(app, attempt, text, artifacts):
    return app.orchestration.report_result(
        attempt["id"],
        attempt["agent_id"],
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
        text=text,
        artifacts=artifacts,
    )


def decision(task, attempt):
    return {
        "attempt_id": attempt["id"],
        "revision": task["revision"],
        "plan_hash": task["plan_hash"],
    }


@pytest.fixture
def documented_calls():
    manual = (Path(__file__).resolve().parents[1] / "docs/MULTI_AGENT.md").read_text("utf-8")
    guide = manual.split("## 在对话里选择助手", 1)[1].split("## 状态与恢复", 1)[0]
    return [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", guide, re.S)]


async def test_documented_tool_calls_use_real_arguments_and_the_same_receipt(
    make_app, documented_calls
):
    options, plan, summary, evidence = documented_calls
    app = make_app()
    rc = context(app)
    store = app.orchestration
    recipients = [
        connect(app, "grok", "research", "cost:low"),
        connect(app, "muse", "synthesis", "cost:included"),
        connect(app, "codex", "verify", "cost:low"),
    ]
    previewed = json.loads(await invoke(list_agents_tool, rc, **options))
    proposed = json.loads(await invoke(delegate_agents_tool, rc, **plan))
    assert previewed["routing"] == proposed["routing"]
    assert [item["agent_id"] for item in proposed["routing"]["steps"]] == recipients
    assert proposed["state"] == "planned" and proposed["approval_required"]
    assert store.claim(recipients[0], "before-approval")["attempt"] is None
    task_id = proposed["task_id"]
    task = approve(app, task_id)
    for role, agent in zip(("research", "synthesis"), recipients[:2], strict=True):
        attempt = store.claim(agent, role)["attempt"]
        report(app, attempt, f"Example {role}", [])
        task = store.accept_result(task_id, role, "owner", **decision(task, attempt))
    assert summary["task_id"] == evidence["task_id"] == "TASK_ID"
    assert evidence["attempt_id"] == "ATTEMPT_ID"
    summary["task_id"] = evidence["task_id"] = task_id
    progress = json.loads(await invoke(agent_task_status_tool, rc, **summary))["task"]
    evidence["attempt_id"] = next(
        item["attempt_id"]
        for item in progress["delivery"]["evidence"]
        if item["step_id"] == evidence["step_id"]
    )
    page = json.loads(await invoke(agent_task_status_tool, rc, **evidence))["evidence"]
    assert page["text"] == "Example synthesis"
    assert store.claim(recipients[2], "verify")["attempt"]["step_id"] == "verify"


@pytest.mark.parametrize("final", ["verify", "review"])
async def test_three_stage_workflow_forwards_only_the_direct_accepted_result(make_app, final):
    app = make_app()
    store = app.orchestration
    recipients = [
        connect(app, "grok", "research", "cost:low", recent=True),
        connect(app, "muse", "synthesis", "cost:low", recent=True, wake_mode="native_schedule"),
        connect(app, "codex" if final == "verify" else "cursor", final, "cost:low", recent=True),
    ]
    rc = context(app)
    options = {
        "task_kind": f"research_synthesis_{final}",
        "max_cost": "low",
        "require_recent": True,
    }
    steps = chain("research", "synthesis", final)
    recommendation = (await preview(rc, **options))["routing"]
    assert [s["agent_id"] for s in recommendation["steps"]] == recipients
    proposal_text = await proposal(rc, steps=steps, **options)
    assert "lease_token" not in proposal_text and "worker_token" not in proposal_text
    saved = json.loads(proposal_text)
    assert saved["routing"] == recommendation and saved["approval_required"]
    task_id = saved["task_id"]
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes") == 0
    for agent in recipients:
        assert store.claim(agent, "before-approval", task_id=task_id)["attempt"] is None
    task = approve(app, task_id)
    assert [step["agent_id"] for step in task["steps"]] == recipients
    assert all(step["required"] for step in task["steps"])
    assert all(step["acceptance"] == "" for step in task["steps"])
    upstream = []
    for i, (step, recipient) in enumerate(zip(steps, recipients, strict=True)):
        for later in recipients[i + 1 :]:
            assert store.claim(later, "before-input", task_id=task_id)["attempt"] is None
        attempt = store.claim(recipient, "one-admission", task_id=task_id)["attempt"]
        payload = attempt["payload"]
        assert payload["plan_hash"] == task["plan_hash"]
        assert payload["prompt"] == step["prompt"]
        assert payload["dependencies"] == upstream
        assert (
            store.claim(recipient, "one-admission", task_id=task_id)["attempt"]["id"]
            == attempt["id"]
        )
        text = f"Evidence for {step['id']}"
        artifacts = [{"id": f"file-{i}", "name": f"evidence-{i}.txt", "size": 8}]
        result = report(app, attempt, text, artifacts)
        assert result["state"] == "result_reported"
        for later in recipients[i + 1 :]:
            assert store.claim(later, "before-review", task_id=task_id)["attempt"] is None
        with pytest.raises(OrchestrationConflict):
            store.accept_result(
                task_id, step["id"], "owner", **{**decision(task, attempt), "revision": 0}
            )
        task = store.accept_result(task_id, step["id"], "owner", **decision(task, attempt))
        upstream = [{"step_id": step["id"], "text": text, "artifacts": artifacts}]
    assert task["state"] == "succeeded"
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 3
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes") == 0
    detail = await invoke(agent_task_status_tool, rc, task_id=task_id)
    assert "lease_token" not in detail and "worker_token" not in detail
    assert [step["state"] for step in json.loads(detail)["task"]["steps"]] == ["accepted"] * 3


async def test_an_independent_review_needs_another_identity_and_honors_rejection(make_app):
    app = make_app()
    rc = context(app)
    reviewer = connect(app, "codex", "review", "cost:included", recent=True)
    options = {"task_kind": "independent_review"}
    steps = chain("draft", "review")
    assert (await preview(rc, **options))["routing"]["reasons"] == ["distinct_agents_required"]
    denied(await proposal(rc, steps=steps, **options), "distinct_agents_required")
    writer = connect(app, "muse", "synthesis")
    # The reviewer ranks first for draft but is also the only possible independent reviewer.
    saved = json.loads(await proposal(rc, steps=steps, **options))
    assert [s["agent_id"] for s in saved["routing"]["steps"]] == [writer, reviewer]
    task = approve(app, saved["task_id"])
    attempt = app.orchestration.claim(writer, "draft-turn")["attempt"]
    report(app, attempt, "unaccepted draft", [])
    app.orchestration.reject_result(
        task["id"], "draft", "owner", **decision(task, attempt), reason="Insufficient sources"
    )
    assert app.orchestration.claim(reviewer, "cannot-review")["attempt"] is None
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 1


async def test_preferred_researcher_can_be_needed_for_another_role(make_app):
    app = make_app()
    reviewer = connect(app, "grok", "research", "review", "cost:low", recent=True)
    other = connect(app, "codex", "research", "cost:low", recent=True)
    writer = connect(app, "muse", "synthesis", "cost:low", recent=True)
    options = await preview(context(app), task_kind="research_synthesis_review")
    steps = options["routing"]["steps"]
    assert [s["agent_id"] for s in steps] == [other, writer, reviewer]
    assert steps[0]["fallback_reasons"] == ["distinct_agents_required"]


async def test_never_change_an_explicit_target_or_grant_an_extra_dependency(make_app):
    app = make_app()
    rc = context(app)
    first = connect(app, "grok", "research", "verify")
    connect(app, "muse", "synthesis")
    connect(app, "codex", "verify")
    steps = chain("research", "synthesis", "verify")
    options = {"task_kind": "research_synthesis_verify"}
    steps[0]["agent_id"] = first
    steps[2]["agent_id"] = first
    denied(await proposal(rc, steps=steps, **options), "distinct_agents_required")
    steps[2]["agent_id"] = "auto"
    for deps in ([], ["research"], ["research", "synthesis"]):
        steps[2]["depends_on"] = deps
        denied(await proposal(rc, steps=steps, **options), "dependencies")
    denied(await proposal(rc, steps=steps[:2], **options), "dependencies")
    assert not app.orchestration.list_tasks("owner")


async def test_no_silent_downgrade_from_verification_to_review(make_app):
    app = make_app()
    rc = context(app)
    connect(app, "grok", "research")
    connect(app, "muse", "synthesis")
    connect(app, "codex", "review")
    options = {"task_kind": "research_synthesis_verify"}
    steps = chain("research", "synthesis", "verify")
    blocked = (await preview(rc, **options))["routing"]
    assert not blocked["steps"]
    assert blocked["blocked_steps"] == {"verify": ["specialty_not_declared"]}
    denied(await proposal(rc, steps=steps, **options), "specialty_not_declared")
    assert not app.orchestration.list_tasks("owner")
    result = await preview(rc, task_kind="research_synthesis_review")
    assert result["routing"]["steps"][-1]["role"] == "review"


async def test_retry_is_the_original_proposal_even_if_another_agent_now_ranks_higher(
    make_app, clock
):
    app = make_app()
    rc = context(app)
    original = connect(app, "muse", "research", "cost:low", recent=True)
    options = {"task_kind": "research", "require_recent": True, "max_cost": "low"}
    first = json.loads(await proposal(rc, **options))
    task = approve(app, first["task_id"])
    app.orchestration.claim(original, "already-running")
    clock.advance(121)
    other = connect(app, "grok", "research", "cost:included", recent=True)
    assert (await preview(rc, **options))["routing"]["steps"][0]["agent_id"] == other
    retried = json.loads(await proposal(context(app, work=rc.work_id), **options))
    assert retried["task_id"] == task["id"] and retried["routing"] == first["routing"]
    assert not retried["approval_required"] and "nothing has started" not in retried["notice"]
    for change in (
        {"require_recent": False},
        {"max_cost": "any"},
        {"task_kind": "general"},
        {"required_capabilities": ["web_research"]},
    ):
        denied(await proposal(rc, **{**options, **change}), "different plan")
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 1


@pytest.mark.parametrize("approved", [False, True])
async def test_owner_changes_fence_the_actual_approval_and_execution(make_app, approved):
    app = make_app()
    agent = connect(app, "grok", "research", "cost:included", recent=True)
    rc = context(app)
    options = {"task_kind": "research", "max_cost": "included", "require_recent": True}
    saved = json.loads(await proposal(rc, **options))
    if approved:
        approve(app, saved["task_id"])
    app.orchestration.update_agent(agent, "owner", capabilities=["synthesis", "cost:high"])
    if not approved:
        with pytest.raises(OrchestrationConflict):
            approve(app, saved["task_id"])
    assert app.orchestration.claim(agent, "changed-role")["attempt"] is None
    assert not app.orchestration.wake_candidates()
    task = app.orchestration.get_task(saved["task_id"], "owner")
    assert task["state"] == "revoked"
    assert (await preview(rc))["agents"][0]["contact"] == "unknown"
    assert (await preview(rc))["agents"][0]["observed_capabilities"] == []


def test_delegate_review_includes_constraints_without_new_approval_tools(make_app):
    app = make_app()
    args = {
        "task_kind": "independent_review",
        "max_cost": "low",
        "require_recent": True,
        "required_capabilities": ["public_sources"],
        "visibility": "space",
        "steps": chain("draft", "review"),
    }
    tool = app.tools.get(delegate_agents_tool.name)
    assert tool.category_of(None, args) == Category.WRITE
    review = json.loads(tool.review_of(args))
    assert all(review[key] == value for key, value in args.items())
    assert not {"approve_agent_task", "accept_agent_result", "agent_token"} & set(app.tools.names())
