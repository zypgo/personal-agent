"""The real chat inbox must respect the current viewer, step and execution."""

from __future__ import annotations

import json

import pytest

from personal_agent.assistant import action_cards, inspect_workspace
from test_routing_agents import approve, assignment, connect
from test_routing_plans import report
from test_v4_agent_tools import shared_member


def plan(app, agent, key, *, visibility="private"):
    return app.orchestration.create_task(
        "owner", request_id=key, title=key, steps=[assignment(agent)], visibility=visibility
    )["id"]


def start_step(app, agent, key, *, visibility="private", lease=300):
    task_id = plan(app, agent, key, visibility=visibility)
    approve(app, task_id)
    return app.orchestration.claim(agent, key, task_id=task_id, lease_seconds=lease)["attempt"]


def ask(app, attempt):
    app.orchestration.ask_question(
        attempt["id"],
        attempt["agent_id"],
        generation=attempt["generation"],
        lease_token=attempt["lease_token"],
        question_id="question",
        text="Which sample?",
    )


def cards(app, actor="owner"):
    return [
        card
        for card in action_cards(app, actor)["cards"]
        if card["kind"].startswith("agent_") or card["data"].get("execution_kind") == "agent"
    ]


def test_archive_and_recency_cannot_bury_pending_decisions_or_risk(make_app, clock):
    app = make_app()
    agent = connect(app, "muse")
    plan(app, agent, "plan")
    review = start_step(app, agent, "review")
    report(app, review, "Synthetic report", [])
    question = start_step(app, agent, "question")
    ask(app, question)
    risk = start_step(app, connect(app, "codex"), "check", lease=5)
    for i in range(22):
        clock.advance(1)
        approve(app, plan(app, agent, f"queued-{i}"))
    for i in range(21):
        clock.advance(1)
        task_id = plan(app, agent, f"closed-{i}")
        app.orchestration.cancel_task(task_id, "owner")
        assert app.threads.archive(task_id)

    inbox = cards(app)
    by_name = {card["title"]: card for card in inbox if card["actions"]}
    assert {name: card["kind"] for name, card in by_name.items()} == {
        "plan": "agent_plan",
        "review": "agent_result",
        "question": "agent_question",
    }
    by_task = {card["title"]: card["data"]["task"] for card in inbox}
    assert len(by_task) == 20
    assert set(list(by_task)[:4]) == {"plan", "review", "question", "check"}
    assert by_task["check"]["delivery"]["next_action"] == "verify_execution"
    assert by_task["check"]["steps"][0]["attempt"]["id"] == risk["id"]
    assert "queued-21" in by_task and "queued-0" not in by_task
    assert not any(title.startswith("closed-") for title in by_task)
    assert question["lease_token"] not in json.dumps(inbox)


@pytest.mark.parametrize("role", ["member", "viewer"])
def test_space_readers_get_status_without_other_peoples_decisions(make_app, role):
    root = make_app()
    app, actor = shared_member(root)
    if role == "viewer":
        root.identities.set_role("owner", app.space_id, actor, role)
    agent = connect(app, "grok")
    plan(app, agent, "private")
    plan(app, agent, "plan", visibility="space")
    review = start_step(app, agent, "review", visibility="space")
    report(app, review, "Visible example", [])
    ask(app, start_step(app, agent, "question", visibility="space"))
    inbox = cards(app, actor)
    assert {card["title"] for card in inbox} == {"plan", "review", "question"}
    assert all(card["kind"] == "task_status" and not card["actions"] for card in inbox)
    assert not any(card["data"]["task"]["delivery"]["needs_you"] for card in inbox)
    assert {card["kind"] for card in cards(app) if card["actions"]} == {
        "agent_plan",
        "agent_question",
        "agent_result",
    }


def test_no_answer_after_lease_loss_and_no_accept_for_a_failed_step(make_app, clock):
    app = make_app()
    failed = start_step(app, connect(app, "muse"), "failed")
    app.orchestration.report_result(
        failed["id"],
        failed["agent_id"],
        generation=failed["generation"],
        lease_token=failed["lease_token"],
        outcome="failed",
        text="Insufficient evidence",
        artifacts=[],
    )
    question = start_step(app, connect(app, "grok"), "question", lease=5)
    ask(app, question)
    assert any(card["kind"] == "agent_question" for card in cards(app))
    clock.advance(5)
    inbox = cards(app)
    assert not any(card["kind"] == "agent_question" for card in inbox)
    [result] = [card for card in inbox if card["kind"] == "agent_result"]
    assert [action["id"] for action in result["actions"]] == ["reject"]
    assert result["data"]["step"]["can_reject"] and not result["data"]["step"]["can_accept"]


def test_inspection_limits_the_store_query_before_loading_bodies(make_app, clock, monkeypatch):
    app = make_app()
    agent = connect(app, "muse")
    for i in range(4):
        plan(app, agent, f"task-{i}")
        clock.advance(1)
    original = app.orchestration.list_tasks
    limits = []

    def tracked(actor_id, *, limit=None, summary=False):
        limits.append((limit, summary))
        return original(actor_id, limit=limit, summary=summary)

    monkeypatch.setattr(app.orchestration, "list_tasks", tracked)
    result = inspect_workspace(app, "owner", topic="agent_tasks", limit=2)
    assert [task["title"] for task in result["data"]] == ["task-3", "task-2"]
    assert limits == [(2, True)]
