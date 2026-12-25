"""The actual discovery and proposal tools, using synthetic connections in a temporary space."""

from __future__ import annotations

import json

import pytest

from personal_agent.tools.agents import delegate_agents_tool, list_agents_tool
from personal_agent.tools.base import ToolResult
from test_v4_agent_tools import context, invoke, shared_member


def connect(app, kind, *capabilities, actor="owner", recent=False, **kwargs):
    agent = app.orchestration.create_agent(
        actor, name=f"Test {kind}", kind=kind, capabilities=list(capabilities), **kwargs
    )["agent"]
    if recent:
        # The actual bridge advertises transport methods, not the owner's specialties.
        app.orchestration.hello(agent["id"], capabilities=["claim", "heartbeat", "result"])
    return agent["id"]


def assignment(agent_id="auto", step="work", previous=None):
    return {
        "id": step,
        "agent_id": agent_id,
        "prompt": f"Complete {step} on the public example.",
        "depends_on": [previous] if previous else [],
        "acceptance": "",
    }


async def preview(rc, **kwargs):
    result = await invoke(list_agents_tool, rc, **kwargs)
    assert isinstance(result, ToolResult) and result.untrusted and not result.error, result
    return json.loads(result)


async def proposal(rc, agent_id="auto", *, steps=None, key="example", **kwargs):
    return await invoke(
        delegate_agents_tool,
        rc,
        task_key=key,
        title="Public example",
        steps=[assignment(agent_id)] if steps is None else steps,
        **kwargs,
    )


def denied(result, reason):
    assert isinstance(result, ToolResult) and result.error, result
    assert reason in result


def approve(app, task_id, actor="owner"):
    task = app.orchestration.get_task(task_id, actor)
    return app.orchestration.approve_task(
        task_id, actor, revision=task["revision"], plan_hash=task["plan_hash"]
    )


async def test_cost_limit_and_specialty_are_hard_checks_on_both_paths(make_app):
    app = make_app()
    expensive = connect(app, "grok", "research", "cost:high", recent=True)
    unknown = connect(app, "grok", "research", recent=True)
    conflict = connect(app, "grok", "cost:included", "cost:high", "research", recent=True)
    unsuitable = connect(app, "grok", "synthesis", "cost:included", recent=True)
    other = connect(app, "muse", "web_research", "cost:low", recent=True)
    rc = context(app)
    options = {"max_cost": "low", "task_kind": "research", "require_recent": True}
    result = await preview(rc, **options)
    [chosen] = result["routing"]["steps"]
    assert chosen["agent_id"] == other and chosen["fit"] == "declared"
    assert chosen["cost"] == "low" and "alternate_provider" in chosen["warnings"]
    assert "manual_start" in chosen["warnings"]
    assert set(chosen["fallback_reasons"]) == {
        "cost_over_limit",
        "unknown_cost",
        "specialty_not_declared",
    }
    assert chosen["agent_kind"] == "muse"
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 0
    for agent_id, code in (
        (unknown, "unknown_cost"),
        (conflict, "unknown_cost"),
        (expensive, "cost_over_limit"),
        (unsuitable, "specialty_not_declared"),
    ):
        denied(await proposal(rc, agent_id, **options), code)
    assert app.db.scalar("SELECT COUNT(*) FROM kv WHERE key LIKE 'agent_delegate:%'") == 0
    saved = json.loads(await proposal(rc, steps=[assignment(step="research")], **options))
    assert saved["routing"] == result["routing"]
    assert saved["state"] == "planned" and saved["approval_required"]
    assert app.orchestration.get_task(saved["task_id"], "owner")["steps"][0]["agent_id"] == other


async def test_worker_claims_never_grant_a_specialty_capability_or_cost(make_app):
    app = make_app()
    agent_id = connect(app, "codex")
    app.orchestration.hello(agent_id, capabilities=["verify", "local_files", "cost:included"])
    rc = context(app)
    for options, reason in (
        ({"task_kind": "verify"}, "specialty_not_declared"),
        ({"required_capabilities": ["local_files"]}, "missing_required_capability"),
        ({"max_cost": "included"}, "unknown_cost"),
    ):
        result = await preview(rc, **options)
        assert not result["routing"]["steps"] and reason in result["routing"]["reasons"]
        assert result["agents"][0]["specialties"] == []
        assert result["agents"][0]["cost"] == "unknown"
        denied(await proposal(rc, agent_id, **options), reason)
        denied(await proposal(rc, **options), reason)
    assert app.orchestration.list_tasks("owner") == []


@pytest.mark.parametrize(
    "cost,recent,reason",
    [
        ("cost:included", False, "preferred_no_recent_contact"),
        ("cost:high", True, "lower_cost"),
        (None, True, "unknown_cost"),
    ],
)
async def test_alternate_provider_explains_the_actual_ranking_difference(
    make_app, cost, recent, reason
):
    app = make_app()
    connect(app, "grok", "research", *([cost] if cost else []), recent=recent)
    alternate = connect(app, "muse", "research", "cost:low", recent=True)
    rc = context(app)
    [step] = (await preview(rc, task_kind="research"))["routing"]["steps"]
    assert step["agent_id"] == alternate and step["fallback_reasons"] == [reason]
    named = json.loads(await proposal(rc, alternate, task_kind="research"))
    assert named["routing"]["steps"][0]["fallback_reasons"] == ["explicit_recipient"]


async def test_prefer_an_owners_connection_when_both_have_recent_contact(make_app):
    project, actor = shared_member(make_app())
    connect(project, "grok", "research", "cost:included", allowed_actor_ids=[actor], recent=True)
    own = connect(project, "muse", "research", "cost:low", actor=actor, recent=True)
    [step] = (await preview(context(project, actor), task_kind="research", visibility="space"))[
        "routing"
    ]["steps"]
    assert step["agent_id"] == own and step["fallback_reasons"] == ["prefer_own_connection"]


async def test_recent_contact_expires_even_if_the_saved_flag_still_says_online(make_app, clock):
    app = make_app()
    agent_id = connect(app, "muse", "synthesis", availability="online", wake_mode="native_schedule")
    rc = context(app)
    options = {"task_kind": "synthesis", "require_recent": True}
    first = await preview(rc, **options)
    assert first["agents"][0]["availability"] == "unknown"
    assert first["routing"]["reasons"] == ["no_recent_contact"]
    app.orchestration.hello(agent_id)
    recent = await preview(rc, **options)
    assert recent["routing"]["steps"][0]["contact"] == "recent"
    clock.advance(120)
    stale = await preview(rc, **options)
    assert stale["agents"][0]["availability"] == "unknown"
    assert stale["agents"][0]["contact"] == "stale"
    denied(await proposal(rc, agent_id, **options), "no_recent_contact")
    relaxed = json.loads(await proposal(rc, agent_id, task_kind="synthesis"))
    [step] = relaxed["routing"]["steps"]
    assert {"no_recent_contact", "unknown_cost", "await_native_schedule"} <= set(step["warnings"])
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes") == 0
    # Clock rollback cannot make an old heartbeat positive evidence.
    clock.advance(-121)
    assert not (await preview(rc, **options))["routing"]["steps"]


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"availability": "offline"}, "offline"),
        ({"capabilities": ["synthesis", "cost:low"]}, "specialty_not_declared"),
        ({"capabilities": ["research", "cost:high"]}, "cost_over_limit"),
        ({"wake_mode": "verified_hook"}, "unsupported_wake_mode"),
    ],
)
async def test_recheck_pinned_choice_after_a_connection_changes(make_app, change, reason):
    app = make_app()
    agent_id = connect(app, "grok", "research", "cost:low", recent=True)
    alternative = connect(app, "muse", "research", "cost:low", recent=True)
    rc = context(app)
    options = {"task_kind": "research", "max_cost": "low"}
    assert (await preview(rc, **options))["routing"]["steps"][0]["agent_id"] == agent_id
    app.orchestration.update_agent(agent_id, "owner", **change)
    denied(await proposal(rc, agent_id, **options), reason)
    assert app.orchestration.list_tasks("owner") == []
    [chosen] = json.loads(await proposal(rc, **options))["routing"]["steps"]
    assert chosen["agent_id"] == alternative


async def test_only_granted_current_connections_in_this_space_are_discoverable(make_app):
    root = make_app()
    shared, member = shared_member(root)
    outside = connect(root, "muse", "research")
    hidden = connect(shared, "muse", "research")
    revoked = connect(shared, "muse", "research", actor=member)
    shared.orchestration.revoke_agent(revoked, member)
    other = connect(shared, "grok", "research", allowed_actor_ids=[member])
    rc = context(shared, member)
    found = await preview(rc, task_kind="research")
    assert [a["id"] for a in found["agents"]] == [other]
    assert found["routing"]["reasons"] == ["private_shared_environment"]
    for target in (outside, hidden, revoked):
        denied(await proposal(rc, target), "no_authorized_agent")
    denied(await proposal(rc, other), "private_shared_environment")
    public = await preview(rc, task_kind="research", visibility="space")
    assert public["routing"]["steps"][0]["agent_id"] == other
    shared.orchestration.update_agent(other, "owner", allowed_actor_ids=[])
    denied(await proposal(rc, other, visibility="space"), "no_authorized_agent")
    assert not (await preview(rc))["agents"]
    assert not shared.orchestration.list_tasks(member)


async def test_membership_change_invalidates_the_owners_old_connections(make_app):
    root = make_app()
    shared, member = shared_member(root)
    agent_id = connect(shared, "muse", "synthesis", actor=member, allowed_actor_ids=["owner"])
    original = context(shared, member)
    assert (await preview(original))["agents"][0]["id"] == agent_id
    root.identities.set_role("owner", shared.space_id, member, "viewer")
    denied(await proposal(original, agent_id), "Authorization changed")
    assert not (await preview(context(shared)))["agents"]
    root.identities.set_role("owner", shared.space_id, member, "member")
    refreshed = context(shared, member)
    assert not (await preview(refreshed))["agents"]
    denied(await proposal(refreshed, agent_id), "no_authorized_agent")


async def test_expired_lease_and_rotating_credentials_do_not_release_capacity(make_app, clock):
    app = make_app()
    agent_id = connect(app, "grok", "research", recent=True)
    rc = context(app)
    original = json.loads(await proposal(rc, agent_id))
    task = approve(app, original["task_id"])
    assert (await preview(rc))["routing"]["steps"]
    attempt = app.orchestration.claim(agent_id, "example-turn", lease_seconds=30)["attempt"]
    for stage in ("claimed", "expired", "rotated"):
        if stage == "expired":
            clock.advance(31)
        if stage == "rotated":
            app.orchestration.rotate_agent_token(agent_id, "owner")
        ready = await preview(rc)
        assert ready["routing"]["reasons"] == ["execution_occupied"]
        assert task["id"] not in json.dumps(ready) and attempt["id"] not in json.dumps(ready)
        denied(await proposal(rc, agent_id, key="second"), "execution_occupied")
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 1


@pytest.mark.parametrize("state", ["reserved", "sent", "uncertain"])
async def test_an_unclaimed_wake_is_never_a_signal_to_resend(make_app, state):
    app = make_app()
    agent_id = connect(app, "grok", "research", wake_mode="grok_routine")
    rc = context(app)
    task = approve(app, json.loads(await proposal(rc, agent_id))["task_id"])
    wake = app.orchestration.reserve_wake(agent_id, task["id"])
    if state != "reserved":
        app.orchestration.finish_wake(wake["id"], outcome=state)
    app.orchestration.cancel_task(task["id"], "owner")
    assert (await preview(rc))["routing"]["reasons"] == ["unclaimed_wake"]
    denied(await proposal(rc, agent_id, key="next"), "unclaimed_wake")
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes") == 1
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 0
    if state != "reserved":
        app.orchestration.confirm_wake_stopped(
            task["id"], wake["id"], "owner", note="Example trigger verified idle."
        )
        assert (await preview(rc))["routing"]["steps"]


@pytest.mark.parametrize("scope", ["run", "day"])
async def test_exhausted_local_budget_also_blocks_new_proposals(make_app, scope):
    app = make_app()
    agent_id = connect(app, "grok", "cost:included")
    rc = context(app)
    assert (await preview(rc))["routing"]["steps"]
    if scope == "run":
        rc.cost_cap_usd = 0.1
        app.runs.add_usage(rc.run_id, cost_usd=0.1)
    else:
        app.budget.record_spend("example", app.config.budget.daily_usd)
    denied(await invoke(list_agents_tool, rc), "budget")
    denied(await proposal(rc, agent_id), "budget")
    assert not app.orchestration.list_tasks("owner")


async def test_explicit_specialist_and_transport_both_need_owner_declarations(make_app):
    app = make_app()
    agent_id = connect(app, "grok", "research", "cost:low")
    rc = context(app)
    options = {"task_kind": "research", "required_capabilities": ["public_sources"]}
    app.orchestration.hello(agent_id, capabilities=["public_sources"])
    denied(await proposal(rc, agent_id, **options), "missing_required_capability")
    app.orchestration.update_agent(
        agent_id, "owner", capabilities=["research", "cost:low", "public_sources"]
    )
    assert (await preview(rc, **options))["routing"]["steps"][0]["agent_id"] == agent_id
    denied(await proposal(rc, agent_id, required_capabilities=["cost:low"]), "max_cost")
    denied(await proposal(rc, agent_id, required_capabilities=["item"] * 33), "required capability")
    assert json.loads(await proposal(rc, agent_id, **options))["approval_required"]
