"""In-process browser routing with synthetic connections. No network listener or bridge."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from personal_agent.channels.web.agents import AgentApi
from personal_agent.collaboration.models import AccessDenied
from test_agent_orchestration_http import site as site
from test_routing_agents import approve, connect
from test_routing_inbox import start_step
from test_v3_authorization_boundaries import request
from test_v3_collaboration_http import group as group
from test_v3_collaboration_http import post

PREVIEW = "/api/v4/routing/preview"
TASKS = "/api/v4/tasks"
OPTIONS = {
    "task_kind": "research_synthesis_verify",
    "max_cost": "low",
    "require_recent": True,
    "visibility": "private",
}


def team(app, **kwargs):
    return [
        connect(app, "grok", "research", "cost:low", recent=True, **kwargs),
        connect(
            app,
            "muse",
            "synthesis",
            "cost:included",
            recent=True,
            wake_mode="native_schedule",
            **kwargs,
        ),
        connect(app, "codex", "verify", "review", "cost:low", recent=True, **kwargs),
    ]


def preview(web, *, space=None, **changes):
    response = post(web, PREVIEW, {**OPTIONS, **changes}, space)
    assert response.status_code == 200, response.text
    return response.json()["routing"]


def form(routing, *, key="browser-plan"):
    return {
        "client_request_id": key,
        "title": "Synthetic review",
        "visibility": routing["visibility"],
        "timeout_s": 600,
        "routing": {field: routing[field] for field in (*OPTIONS, "preview_id")},
        "steps": [
            {
                "id": step["id"],
                "agent_id": step["agent_id"],
                "depends_on": step["depends_on"],
                "prompt": f"Edited instructions for {step['role']}",
                "acceptance": "  Cite sources.  ",
                "required": True,
            }
            for step in routing["steps"]
        ],
    }


def submit(web, data, *, space=None):
    response = post(web, TASKS, data, space)
    assert response.status_code == 201, response.text
    return response.json()["task"]


@pytest.mark.parametrize(
    "kind,roles",
    [
        ("research_synthesis_verify", ["research", "synthesis", "verify"]),
        ("research_synthesis_review", ["research", "synthesis", "review"]),
        ("independent_review", ["draft", "review"]),
    ],
)
def test_preview_only_shows_selected_metadata_and_creates_nothing(site, kind, roles, clock):
    app = site.app
    agents = team(app)
    app.orchestration.hello(agents[0], capabilities=["worker_only"], runtime_version="test-build")
    connect(app, "cursor", "private_capability", "cost:high")
    before = (site.woken, app.db.scalar("SELECT COUNT(*) FROM kv"))
    selection = preview(site, task_kind=kind)
    assert [s["id"] for s in selection["steps"]] == roles
    assert [s["role"] for s in selection["steps"]] == roles
    assert len({s["agent_id"] for s in selection["steps"]}) == len(roles)
    assert selection["requires_human_approval"] and len(selection["preview_id"]) == 64
    assert selection["reasons"] == [] and selection["blocked_steps"] == {}
    for i, step in enumerate(selection["steps"]):
        assert set(step) == {
            "id",
            "agent_id",
            "agent_name",
            "agent_kind",
            "agent_generation",
            "shared_environment",
            "role",
            "depends_on",
            "wake_mode",
            "contact",
            "cost",
            "fit",
            "warnings",
            "fallback_reasons",
        }
        assert step["agent_id"] in agents and step["agent_generation"] == 1
        assert step["depends_on"] == (roles[i - 1 : i] if i else [])
        assert step["contact"] == "recent"
        assert step["cost"] in {"included", "low"}
        assert step["agent_name"] == "Test " + step["agent_kind"]
    assert all(
        text not in json.dumps(selection)
        for text in (
            "worker_only",
            "test-build",
            "private_capability",
            "owner_id",
            "secret_env",
            "token",
        )
    )
    clock.advance(3)
    assert preview(site, task_kind=kind)["preview_id"] == selection["preview_id"]
    assert before == (site.woken, app.db.scalar("SELECT COUNT(*) FROM kv"))
    for table in ("tasks", "wakes", "attempts", "events"):
        assert app.db.scalar(f"SELECT COUNT(*) FROM orchestration_{table}") == 0


def test_routing_requires_csrf_a_browser_session_and_strict_conditions(site):
    assert site.client.post(PREVIEW, json=OPTIONS).status_code == 403
    assert (
        site.client.post(PREVIEW, headers={"Origin": site.origin}, json=OPTIONS).status_code == 403
    )
    for change in (
        {"max_cost": "free"},
        {"require_recent": 1},
        {"max_cost_usd": 1},
        {"actor_id": "owner"},
        {"visibility": "public"},
        {"steps": []},
    ):
        assert post(site, PREVIEW, {**OPTIONS, **change}).status_code == 400
    site.client.cookies.clear()
    assert site.client.post(PREVIEW, headers=site.write, content="{").status_code == 401


def test_preview_is_bound_to_space_actor_and_active_membership(group):
    root, app, private, member, owner, user = group
    actor = member.principal.id
    team(app, allowed_actor_ids=[actor])
    opts = {"visibility": "space", "space": app.space_id}
    own = preview(owner, **opts)
    other = preview(user, **opts)
    assert own["steps"] == other["steps"] and other["preview_id"] != own["preview_id"]
    assert post(user, TASKS, form(own), app.space_id).status_code == 409
    assert post(user, TASKS, form(other), private.space_id).status_code == 409
    assert post(owner, PREVIEW, OPTIONS, private.space_id).status_code == 403
    assert not preview(user, space=app.space_id)[
        "steps"
    ]  # Cannot use another's shared environment privately.
    root.identities.set_role("owner", app.space_id, actor, "viewer")
    assert (
        user.client.post(
            f"{PREVIEW}?space={app.space_id}", headers=user.write, content="{"
        ).status_code
        == 403
    )
    assert post(user, TASKS, form(other), app.space_id).status_code == 403
    root.identities.set_role("owner", app.space_id, actor, "member")
    assert post(user, TASKS, form(other), app.space_id).status_code == 409
    assert not app.orchestration.list_tasks("owner")
    saved = submit(user, form(preview(user, **opts)), space=app.space_id)
    assert saved["state"] == "planned" and saved["actor_id"] == actor


@pytest.mark.parametrize("creating", [False, True])
async def test_revocation_while_reading_the_body_fences_preview_and_submission(group, creating):
    root, app, _, member, _, user = group
    team(app, allowed_actor_ids=[member.principal.id])
    data = {**OPTIONS, "visibility": "space"}
    api = AgentApi(root, secure=False)
    if creating:
        data = form(preview(user, space=app.space_id, visibility="space"))
    req = request(
        TASKS if creating else PREVIEW,
        user.token(),
        data=data,
        query=f"space={app.space_id}",
        after_read=lambda: root.identities.revoke_member(
            "owner", app.space_id, member.principal.id
        ),
    )
    with pytest.raises(AccessDenied):
        await (api.tasks(req) if creating else api.routing_preview(req))
    assert not app.orchestration.list_tasks("owner")


def test_new_submission_cannot_replace_a_recipient_weaken_constraints_or_share_more(site):
    app = site.app
    team(app)
    other = connect(app, "cursor", "research", "cost:low", recent=True)
    data = form(preview(site))
    for field, value in (
        ("max_cost", "high"),
        ("require_recent", False),
        ("visibility", "space"),
        ("task_kind", "research_synthesis_review"),
        ("preview_id", "0" * 64),
    ):
        changed = {**data, "routing": {**data["routing"], field: value}}
        assert post(site, TASKS, changed).status_code == 409
    for index, field, value in (
        (0, "agent_id", other),
        (0, "agent_id", "auto"),
        (1, "required", False),
        (1, "depends_on", []),
        (2, "depends_on", ["research", "synthesis"]),
        (2, "id", "review"),
    ):
        changed = deepcopy(data)
        changed["steps"][index][field] = value
        rejected = post(site, TASKS, changed)
        assert rejected.status_code == 409 and "Preview" in rejected.json()["error"]
    assert post(site, TASKS, {**data, "visibility": "space"}).status_code == 409
    assert post(site, TASKS, {**data, "steps": data["steps"][:2]}).status_code == 409
    assert not app.orchestration.list_tasks("owner")
    task = submit(site, data)
    assert task["state"] == "planned" and task["can_approve"]
    assert task["delivery"]["next_action"] == "approve"
    for step, provided in zip(task["steps"], data["steps"], strict=True):
        assert step["agent_id"] == provided["agent_id"] and step["required"]
        assert step["prompt"] == provided["prompt"] and step["acceptance"] == "Cite sources."
        assert step["depends_on"] == provided["depends_on"]
        assert app.orchestration.claim(step["agent_id"], "not-approved")["attempt"] is None
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes")


@pytest.mark.parametrize("change", ["occupied", "rotated", "revoked", "cost", "stale", "budget"])
def test_preview_is_rechecked_at_insert_and_never_silently_replaced(site, clock, change):
    app = site.app
    store = app.orchestration
    first, *_ = team(app)
    alternate = connect(app, "cursor", "research", "cost:low", recent=True)
    data = form(preview(site))
    if change == "occupied":
        start_step(app, first, "occupied")
    elif change == "rotated":
        store.rotate_agent_token(first, "owner")
        store.hello(first)
    elif change == "revoked":
        store.revoke_agent(first, "owner")
    elif change == "cost":
        store.update_agent(first, "owner", capabilities=["research", "cost:high"])
        store.hello(first)
    elif change == "stale":
        clock.advance(120)
    else:
        app.budget.record_spend("synthetic", app.config.budget.daily_usd)
    before = app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks")
    response = post(site, TASKS, data)
    assert response.status_code == 409 and "Preview" in response.json()["error"]
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == before
    current = preview(site)
    if change in ("occupied", "cost", "revoked"):
        assert current["steps"][0]["agent_id"] == alternate
    elif change == "rotated":
        assert current["steps"][0]["agent_id"] == first
        assert current["steps"][0]["agent_generation"] == 2
        assert current["preview_id"] != data["routing"]["preview_id"]
    else:
        reason = "budget_exhausted" if change == "budget" else "no_recent_contact"
        assert reason in current["reasons"] and current["steps"] == []
        assert current["preview_id"] is None
        if change == "stale":
            assert "no_recent_contact" in current["blocked_steps"]["research"]
        return
    task = submit(site, form(current))
    assert task["steps"][0]["agent_id"] == current["steps"][0]["agent_id"]


def test_same_request_is_not_reevaluated_or_resubmitted_after_pickup(site, clock, monkeypatch):
    app = site.app
    first, *_ = team(app)
    data = form(preview(site))
    task = submit(site, data)
    approve(app, task["id"])
    attempt = app.orchestration.claim(first, "one-turn")["attempt"]
    clock.advance(2)

    def unexpected(*_):
        raise AssertionError("Retry must use its durable receipt")

    monkeypatch.setattr(app.orchestration, "routing_agents", unexpected)
    repeated = submit(site, data)
    assert repeated["id"] == task["id"] and repeated["deadline_at"] == task["deadline_at"]
    assert repeated["steps"][0]["current_attempt"] == attempt["id"]
    manual = {k: v for k, v in data.items() if k != "routing"}
    for conflict in (
        manual,
        {**data, "routing": None},
        {**data, "routing": {**data["routing"], "max_cost": "any"}},
        {**data, "timeout_s": 900},
        {**data, "title": "Different title"},
    ):
        assert post(site, TASKS, conflict).status_code == 409
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 1


def test_expired_request_keeps_its_original_deadline_and_receipt(site, clock):
    team(site.app)
    data = form(preview(site))
    task = submit(site, data)
    clock.set(task["deadline_at"])
    expired = submit(site, data)
    assert expired["id"] == task["id"] and expired["deadline_at"] == task["deadline_at"]
    assert expired["state"] == "expired" and not expired["can_approve"]
    assert expired["delivery"]["stage"] == "approval_timeout"
    assert site.app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert site.app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 0


def test_manual_tasks_remain_compatible_but_cannot_be_relabeled_as_routed(site):
    team(site.app)
    data = form(preview(site))
    manual = {k: v for k, v in data.items() if k != "routing"}
    original = submit(site, manual)
    assert submit(site, manual)["id"] == original["id"]
    assert post(site, TASKS, data).status_code == 409
    assert site.app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
