"""Exercise the browser proposal and native worker protocols against one in-process app."""

from __future__ import annotations

import pytest

from test_agent_orchestration_http import accept, approve, claim, report
from test_agent_orchestration_http import agents as agents
from test_agent_orchestration_http import site as site
from test_v3_collaboration_http import group as group
from test_v3_collaboration_http import post

PREVIEW = "/api/v4/routing/preview"
TASKS = "/api/v4/tasks"
POLICY = {
    "task_kind": "research_synthesis_verify",
    "visibility": "private",
    "max_cost": "low",
    "require_recent": True,
}
ROLES = (
    ("grok", "research", "manual"),
    ("muse", "synthesis", "native_schedule"),
    ("codex", "verify", "manual"),
)


@pytest.fixture
def crew(agents):
    team = []
    for kind, role, mode in ROLES:
        created, worker, path = agents(kind, capabilities=[role, "cost:low"], wake_mode=mode)
        assert worker.post(path + "/hello", json={}).status_code == 200
        team.append((created["agent"]["id"], worker, path))
    return team


def totals(app):
    return (
        app.db.scalar("SELECT count(*) FROM orchestration_tasks"),
        app.db.scalar("SELECT count(*) FROM orchestration_attempts"),
        app.db.scalar("SELECT count(*) FROM orchestration_wakes"),
    )


def preview(web, space=None, *, visibility="private"):
    response = post(web, PREVIEW, {**POLICY, "visibility": visibility}, space)
    assert response.status_code == 200
    for forbidden in ("worker_token", "lease_token", "allowed_actor_ids", "secret_env"):
        assert forbidden not in response.text
    return response.json()["routing"]


def proposal(routing):
    assert routing["requires_human_approval"] and routing["preview_id"]
    return {
        "client_request_id": "one-request",
        "title": "Review a synthetic example",
        "visibility": routing["visibility"],
        "timeout_s": 60,
        "routing": {key: routing[key] for key in (*POLICY, "preview_id")},
        "steps": [
            {
                "id": item["id"],
                "agent_id": item["agent_id"],
                "depends_on": item["depends_on"],
                "prompt": f"Check the {item['role']} example.",
                "acceptance": "Return a finding.",
                "required": True,
            }
            for item in routing["steps"]
        ],
    }


def test_browser_proposal_reaches_each_worker_only_after_explicit_review(
    site, crew, clock, monkeypatch
):
    app = site.app
    notifications = []
    monkeypatch.setattr(app.collaboration, "wake", notifications.append)
    _, client, _ = crew[0]
    assert site.client.post(PREVIEW, json=POLICY).status_code == 403
    assert client.post(PREVIEW, headers=site.write, json=POLICY).status_code == 401
    route = preview(site)
    assert [(s["agent_id"], s["role"], s["wake_mode"]) for s in route["steps"]] == [
        (agent, role, mode) for (agent, _, _), (_, role, mode) in zip(crew, ROLES, strict=True)
    ]
    assert [s["depends_on"] for s in route["steps"]] == [[], ["research"], ["synthesis"]]
    assert all(s["cost"] == "low" and s["contact"] == "recent" for s in route["steps"])
    assert totals(app) == (0, 0, 0) and not notifications
    data = proposal(route)
    response = post(site, TASKS, data)
    assert response.status_code == 201
    assert notifications == [app.space_id]
    task = response.json()["task"]
    assert task["state"] == "planned"
    assert [s["agent_id"] for s in task["steps"]] == [agent for agent, _, _ in crew]
    for _, worker, path in crew:
        assert claim(worker, path, "before-approval") is None
    assert totals(app) == (1, 0, 0)
    approve(site, task)
    previous = []
    for index, (_, worker, path) in enumerate(crew):
        planned = data["steps"][index]
        attempt = claim(worker, path)
        assert claim(worker, path) == attempt
        assert attempt["step_id"] == planned["id"]
        assert attempt["payload"]["prompt"] == planned["prompt"]
        assert [d["text"] for d in attempt["payload"]["dependencies"]] == previous
        text = f"Checked {planned['id']}"
        for _ in range(2):
            assert report(worker, path, attempt, text=text).status_code == 200
        notifications.clear()
        retry = post(site, TASKS, data).json()["task"]
        assert not notifications
        assert retry["id"] == task["id"] and retry["state"] == "awaiting_acceptance"
        for _, later, endpoint in crew[index + 1 :]:
            assert claim(later, endpoint, "before-review") is None
        task = accept(site, task, planned["id"], attempt)
        previous = [text]
    assert task["state"] == "succeeded"
    clock.advance(120)
    assert post(site, TASKS, data).json()["task"]["state"] == "succeeded"
    assert totals(app) == (1, 3, 0)


@pytest.mark.parametrize("change", ["rotation", "lost-contact", "dependency", "price"])
def test_stale_or_changed_preview_cannot_create_a_plan(site, crew, clock, change):
    data = proposal(preview(site))
    agent, _, _ = crew[-1]
    store = site.app.orchestration
    if change == "rotation":
        store.rotate_agent_token(agent, "owner")
        store.hello(agent)
        fresh = preview(site)
        assert fresh["steps"][-1]["agent_id"] == agent
        assert fresh["preview_id"] != data["routing"]["preview_id"]
    elif change == "price":
        store.update_agent(agent, "owner", capabilities=["verify", "cost:high"])
        store.hello(agent)
        fresh = preview(site)
        assert not fresh["steps"] and "cost_over_limit" in fresh["reasons"]
    elif change == "lost-contact":
        clock.advance(120)
        fresh = preview(site)
        assert not fresh["steps"] and fresh["preview_id"] is None
    else:
        data["steps"][-1]["depends_on"].append("research")
    assert post(site, TASKS, data).status_code == 409
    assert totals(site.app) == (0, 0, 0)


def test_retry_after_deadline_cannot_drop_or_replace_the_original_constraints(site, crew, clock):
    data = proposal(preview(site))
    task = post(site, TASKS, data).json()["task"]
    clock.set(task["deadline_at"])
    again = post(site, TASKS, data).json()["task"]
    assert again["id"] == task["id"] and again["state"] == "expired"
    changed = {**data, "routing": {**data["routing"], "max_cost": "any"}}
    manual = {key: value for key, value in data.items() if key != "routing"}
    for request in (changed, manual):
        assert post(site, TASKS, request).status_code == 409
    assert totals(site.app) == (1, 0, 0)


def test_matching_connections_do_not_transfer_a_preview_between_people_or_spaces(group):
    root, project, private, member, owner, user = group
    actor = member.principal.id
    for app in (root, project):
        for kind, role, mode in ROLES:
            agent = app.orchestration.create_agent(
                "owner",
                kind=kind,
                name=role,
                capabilities=[role, "cost:low"],
                wake_mode=mode,
                allowed_actor_ids=[actor] if app is project else [],
            )
            app.orchestration.hello(agent["agent"]["id"])
    sid = project.space_id
    # Permission to use another person's shared Grok connection excludes private requests.
    blocked = preview(user, sid)
    assert not blocked["steps"] and "private_shared_environment" in blocked["reasons"]
    mine = proposal(preview(owner, sid, visibility="space"))
    theirs = proposal(preview(user, sid, visibility="space"))
    assert mine["steps"] == theirs["steps"]
    assert mine["routing"] != theirs["routing"]
    for web, space in ((owner, private.space_id), (user, root.space_id)):
        assert post(web, PREVIEW, POLICY, space).status_code == 403
    for web, space in ((user, sid), (owner, root.space_id)):
        assert post(web, TASKS, mine, space).status_code in (403, 404, 409)
    root.identities.set_role("owner", sid, actor, "viewer")
    assert post(user, PREVIEW, POLICY, sid).status_code == 403
    assert post(user, TASKS, theirs, sid).status_code == 403
    assert totals(root) == totals(project) == totals(private) == (0, 0, 0)
