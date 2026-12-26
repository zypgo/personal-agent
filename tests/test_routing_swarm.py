"""Seat selection uses the actual browser and tool boundaries, entirely in memory."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from agents.tool_context import ToolContext

from personal_agent.config import Config, RuntimeConfig
from personal_agent.orchestration.models import OrchestrationError
from personal_agent.tools.agent_routing import RoutingPolicy
from personal_agent.tools.agents import agent_task_status_tool
from personal_agent.tools.guard import ToolGuard
from test_agent_orchestration_http import site as site
from test_routing_agents import approve, assignment, connect, denied, proposal
from test_routing_agents import preview as discover
from test_routing_inbox import start_step
from test_routing_plans import decision, report
from test_routing_web import PREVIEW, TASKS, form, preview, submit, team
from test_v3_collaboration_http import group as group
from test_v3_collaboration_http import post
from test_v4_agent_tools import context, invoke

ROUTED = "/api/v4/routing/tasks"


def seat(step_id, role="general", recipient="auto"):
    return {"id": step_id, "role": role, "agent_id": recipient}


def roster(count=2, *, synthesis=True):
    seats = [seat(f"member_{number}") for number in range(1, count + 1)]
    if synthesis:
        seats.append(seat("synthesis", "synthesis"))
    return seats


def submission(selection, *, key="swarm"):
    data = form(selection, key=key)
    if selection.get("seats"):
        data["routing"]["seats"] = selection["seats"]
    for step in data["steps"]:
        step["prompt"] = f"Handle sample {step['id']} independently."
    return data


def tool_steps(selection):
    return [
        {k: v for k, v in step.items() if k != "required"}
        for step in submission(selection)["steps"]
    ]


def test_policy_defaults_match_the_http_and_tool_roster():
    assert RoutingPolicy(task_kind="swarm").fields()["seats"] == roster()
    with pytest.raises(OrchestrationError, match="specific connection"):
        RoutingPolicy(task_kind="single")


def test_routed_creation_requires_a_browser_session_csrf_and_a_valid_preview(site):
    first, *_ = team(site.app)
    options = {"task_kind": "single", "seats": [seat("single", "research", first)]}
    data = submission(preview(site, **options))
    assert site.client.post(ROUTED, json=data).status_code == 403
    assert site.client.post(ROUTED, headers={"Origin": site.origin}, json=data).status_code == 403
    assert site.client.get(ROUTED).status_code == 405
    raw = {k: v for k, v in data.items() if k != "routing"}
    for incomplete in (
        raw,
        {**raw, "routing": None},
        {**raw, "routing": options},
        {**data, "seats": options["seats"]},
    ):
        assert post(site, ROUTED, incomplete).status_code == 400
    stale = deepcopy(data)
    stale["routing"]["preview_id"] = "0" * 64
    assert post(site, ROUTED, stale).status_code == 409
    assert not site.app.orchestration.list_tasks("owner")
    created = post(site, ROUTED, data)
    assert created.status_code == 201
    task = created.json()["task"]
    assert task["state"] == "planned" and task["steps"][0]["agent_id"] == first
    assert "swarm" not in task and not site.app.orchestration.claim(first, "early")["attempt"]
    site.client.cookies.clear()
    assert site.client.post(ROUTED, headers=site.write, content="{").status_code == 401


def test_routed_creation_accepts_six_chinese_briefs_only_up_to_the_task_body_limit(site):
    app = site.app
    team(app)
    for _ in range(3):
        connect(app, "cursor", "review", "cost:low", recent=True)
    selection = preview(site, task_kind="swarm", seats=roster(5))
    data = submission(selection)
    for step in data["steps"]:
        step["prompt"] = step["id"] + "根据公开样例检查依据。" * 400
    content = json.dumps(data, ensure_ascii=False).encode()
    assert 64 * 1024 < len(content) < 1024 * 1024
    headers = {**site.write, "Content-Type": "application/json"}
    assert site.client.post(PREVIEW, headers=headers, content=content).status_code == 413
    oversized = content.ljust(1024 * 1024 + 1)
    for path in (ROUTED, TASKS):
        assert site.client.post(path, headers=headers, content=oversized).status_code == 413
    assert not app.orchestration.list_tasks("owner")
    response = site.client.post(ROUTED, headers=headers, content=content)
    assert response.status_code == 201, response.text
    task = response.json()["task"]
    assert task["state"] == "planned" and len(task["swarm"]["members"]) == 5
    assert [s["prompt"] for s in task["steps"]] == [s["prompt"] for s in data["steps"]]
    assert post(site, ROUTED, data).json()["task"]["id"] == task["id"]
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts")
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes")


def test_default_never_drops_the_synthesizer_or_manufactures_an_extra_member(site):
    app = site.app
    connect(app, "grok", "research", "cost:low", recent=True)
    connect(app, "codex", "review", "cost:low", recent=True)
    rejected = preview(site, task_kind="swarm")
    assert not rejected["steps"] and not rejected["preview_id"]
    assert rejected["blocked_steps"]["synthesis"] == ["specialty_not_declared"]
    manual = preview(site, task_kind="swarm", seats=roster(synthesis=False))
    assert len(manual["steps"]) == 2
    editor = connect(app, "muse", "synthesis", "cost:included", recent=True)
    assigned = preview(site, task_kind="swarm")
    assert assigned["seats"] == roster()
    assert [s["depends_on"] for s in assigned["steps"]] == [[], [], ["member_1", "member_2"]]
    assert not any(s["pinned"] for s in assigned["steps"])
    assert assigned["steps"][-1]["agent_id"] == editor
    data = submission(assigned)
    # Omitted seats and the returned normalized default describe the very same request.
    canonical = deepcopy(data)
    del data["routing"]["seats"]
    pending = submit(site, data)
    assert submit(site, canonical)["id"] == pending["id"]
    assert pending["state"] == "planned"
    assert pending["swarm"]["synthesis"]["agent_id"] == editor
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts")
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes")


def test_five_plus_one_leaves_the_only_specialists_and_a_later_pin_available(site):
    app = site.app
    protected = [
        connect(app, kind, "research", specialty, "cost:included", recent=True)
        for kind, specialty in (
            ("muse", "review"),
            ("codex", "verify"),
            ("cursor", "coding"),
            ("grok", "custom"),
            ("muse", "synthesis"),
        )
    ]
    seats = roster(5)
    for index, role in enumerate(("research", "review", "verify", "coding")):
        seats[index]["role"] = role
    seats[4]["agent_id"] = protected[3]
    opts = {"task_kind": "swarm", "seats": seats}
    assert preview(site, **opts)["reasons"] == ["distinct_agents_required"]
    pool = {connect(app, "grok", "research", "cost:low", recent=True) for _ in range(80)}
    assert preview(site, **opts, max_cost="included")["steps"] == []
    assigned = preview(site, **opts)
    first, *rest = assigned["steps"]
    assert first["agent_id"] in pool
    assert [s["agent_id"] for s in rest] == protected
    assert [s["pinned"] for s in rest] == [False, False, False, True, False]
    assert rest[-1]["depends_on"] == [s["id"] for s in seats[:-1]]
    duplicate = deepcopy(seats)
    duplicate[0]["agent_id"] = protected[3]
    blocked = preview(site, task_kind="swarm", seats=duplicate)
    assert not blocked["steps"] and blocked["reasons"] == ["distinct_agents_required"]
    task = submit(site, submission(assigned))
    assert len(task["swarm"]["members"]) == 5
    assert task["swarm"]["members"][-1]["pinned"] is True


@pytest.mark.parametrize(
    "kind,roles",
    [
        ("research_synthesis_verify", ("research", "synthesis", "verify")),
        ("research_synthesis_review", ("research", "synthesis", "review")),
        ("independent_review", ("draft", "review")),
    ],
)
async def test_previous_workflows_accept_pins_and_keep_their_original_dependency_graph(
    site, kind, roles
):
    team(site.app)
    chosen = connect(site.app, "cursor", "verify", "review", "cost:low", recent=True)
    seats = [seat(role, role) for role in roles]
    seats[-1]["agent_id"] = chosen
    options = {"task_kind": kind, "seats": seats, "max_cost": "low", "require_recent": True}
    selected = preview(site, **options)
    assert selected["steps"][-1]["agent_id"] == chosen
    assert selected["steps"][-1]["pinned"] and not selected["steps"][0]["pinned"]
    body = submission(selected)
    response = post(site, ROUTED, body)
    assert response.status_code == 201, response.text
    task = response.json()["task"]
    assert submit(site, body)["id"] == task["id"]
    assert site.app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert "swarm" not in task
    assert [s["depends_on"] for s in task["steps"]] == [
        [roles[i - 1]] if i else [] for i in range(len(roles))
    ]
    assert task["steps"][-1]["agent_id"] == chosen
    rc = context(site.app)
    via_chat = (await discover(rc, **options))["routing"]
    assert via_chat["preview_id"] == selected["preview_id"]
    proposed = json.loads(
        await proposal(rc, steps=tool_steps(selected), preview_id=selected["preview_id"], **options)
    )
    assert proposed["routing"]["steps"] == selected["steps"]
    assert proposed["approval_required"] and proposed["state"] == "planned"
    assert not site.app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts")


def test_retry_cannot_change_the_seat_intent_or_strip_routing_from_the_receipt(site):
    app = site.app
    team(app)
    selected = preview(site, task_kind="swarm")
    original = submission(selected)
    response = post(site, ROUTED, original)
    assert response.status_code == 201, response.text
    task = response.json()["task"]
    seats = roster()
    seats[0]["agent_id"] = selected["steps"][0]["agent_id"]
    changed = submission(preview(site, task_kind="swarm", seats=seats))
    assert original["steps"] == changed["steps"]
    assert post(site, ROUTED, changed).status_code == 409
    assert (
        post(site, TASKS, {k: v for k, v in original.items() if k != "routing"}).status_code == 409
    )
    app.orchestration.rotate_agent_token(seats[0]["agent_id"], "owner")
    replay = post(site, ROUTED, original).json()["task"]
    assert replay["id"] == task["id"] and replay["plan_hash"] == task["plan_hash"]
    assert not replay["swarm"]["members"][0]["pinned"]
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts")


@pytest.mark.parametrize(
    "kind,seats",
    [
        ("swarm", []),
        ("swarm", roster(1)),
        ("swarm", roster(6)),
        ("swarm", [seat("member_1"), seat("member_1")]),
        ("swarm", [seat("member_1"), seat("member_3")]),
        ("swarm", [seat("member_1"), seat("member_2"), seat("synthesis", "general")]),
        ("swarm", [seat("member_1", "draft"), seat("member_2")]),
        ("swarm", [seat("member_1"), {**seat("member_2"), "depends_on": ["member_1"]}]),
        ("single", [seat("single")]),
        ("single", None),
        ("general", [seat("general")]),
        ("independent_review", [seat("draft", "draft"), seat("review", "verify")]),
    ],
)
def test_invalid_or_ambiguous_seats_fail_before_selection(site, kind, seats):
    response = post(site, PREVIEW, {"task_kind": kind, "seats": seats})
    assert response.status_code == 400
    assert not site.app.orchestration.list_tasks("owner")


async def test_single_named_connection_survives_normalized_name_collision_and_cannot_be_replaced(
    site,
):
    app = site.app
    store = app.orchestration
    names = ("  ÉDI\u200bTOR  ", "e\u0301ditor")
    ids = [
        store.create_agent("owner", name=name, kind="muse", capabilities=["cost:low"])["agent"][
            "id"
        ]
        for name in names
    ]
    rc = context(app)
    selections = []
    for agent_id in ids:
        options = {"task_kind": "single", "seats": [seat("single", recipient=agent_id)]}
        found = await discover(rc, **options)
        via_web = preview(site, **options, require_recent=False, max_cost="any")
        assert via_web["preview_id"] == found["routing"]["preview_id"]
        [step] = via_web["steps"]
        assert step["pinned"] and step["agent_id"] == agent_id
        assert step["agent_name"].casefold() == "éditor"
        assert "specialty_unconfirmed" in step["warnings"]
        assert {a["id"] for a in found["agents"]} == set(ids)
        assert {a["name"].casefold() for a in found["agents"]} == {"éditor"}
        selections.append(via_web)
    assert selections[0]["preview_id"] != selections[1]["preview_id"]
    assert [store.get_agent(i, "owner")["name"] for i in ids] == list(names)
    data = submission(selections[1])
    data["steps"][0]["agent_id"] = ids[0]
    assert post(site, TASKS, data).status_code == 409
    steps = tool_steps(selections[0])
    denied(await proposal(rc, steps=steps, **options), "conflicts")
    blocked = await discover(rc, task_kind="single", seats=[seat("single", "verify", ids[1])])
    assert blocked["routing"]["reasons"] == ["specialty_not_declared"]
    saved = json.loads(
        await proposal(
            rc, steps=tool_steps(selections[1]), **options, preview_id=selections[1]["preview_id"]
        )
    )
    task = store.get_task(saved["task_id"], "owner")
    assert "swarm" not in task and task["steps"][0]["agent_id"] == ids[1]


def test_unknown_and_private_pins_produce_the_same_blocked_preview(group):
    root, project, _, member, owner, _ = group
    hidden = connect(project, "codex", "review", actor=member.principal.id)
    connect(project, "codex", "review", recent=True)
    foreign = connect(root, "codex", "review")
    for agent_id in (hidden, foreign, "ag_missing"):
        response = post(
            owner,
            PREVIEW,
            {"task_kind": "single", "seats": [seat("single", "review", agent_id)]},
            project.space_id,
        )
        assert response.status_code == 200 and agent_id not in response.text
        selection = response.json()["routing"]
        assert selection["reasons"] == ["pinned_agent_unavailable"]
        assert selection["steps"] == [] and not selection["preview_id"]


async def test_mixed_tool_plan_and_status_share_the_web_synthesis_gate(site):
    app = site.app
    store = app.orchestration
    first, editor, second = team(app)
    rc = context(app)
    opts = {
        "task_kind": "swarm",
        "max_cost": "low",
        "require_recent": True,
        "seats": [
            seat("member_1", "research", first),
            seat("member_2", "verify"),
            seat("synthesis", "synthesis", editor),
        ],
    }
    store.hello(first, capabilities=["worker_private_flag"])
    catalog = await discover(rc, **opts)
    assert "worker_private_flag" not in json.dumps(catalog)
    assert all(
        "owner_id" not in entry and "observed_capabilities" not in entry
        for entry in catalog["agents"]
    )
    selected = catalog["routing"]
    assert selected["preview_id"] == preview(site, **opts)["preview_id"]
    steps = tool_steps(selected)
    steps[0]["agent_id"] = "auto"  # An explicit seat still binds this member.
    opts["preview_id"] = selected["preview_id"]
    forged = deepcopy(steps)
    forged[1]["depends_on"] = ["member_1"]
    denied(await proposal(rc, steps=forged, **opts), "exact step ids and dependencies")
    saved = json.loads(await proposal(rc, steps=steps, **opts))
    assert saved["approval_required"] and saved["routing"] == selected
    task_id = saved["task_id"]

    async def status(**fields):
        result = await invoke(agent_task_status_tool, rc, task_id=task_id, **fields)
        assert result.untrusted and not result.error
        return json.loads(result)["task"]

    for agent in (first, second, editor):
        assert store.claim(agent, "early")["attempt"] is None
    task = approve(app, task_id)
    runs = [store.claim(agent, "worker")["attempt"] for agent in (first, second)]
    assert all(run["payload"]["dependencies"] == [] for run in runs)
    members = ["member_1", "member_2"]
    full = await status()
    assert full["swarm"]["running_step_ids"] == members
    assert [s["pinned"] for s in full["swarm"]["members"]] == [True, False]
    assert full["swarm"]["synthesis"]["agent_id"] == editor
    assert full["swarm"]["synthesis"]["agent_name"] == "Test muse"
    expected = [
        {"step_id": member, "text": f"Unreviewed sample {member}", "artifacts": []}
        for member in members
    ]
    for run, evidence in zip(runs, expected, strict=True):
        report(app, run, evidence["text"], [])
    summary = await status(view="summary")
    assert "Unreviewed sample" not in json.dumps(summary)
    assert summary["swarm"]["received_step_ids"] == members
    assert summary["swarm"]["blocking_step_ids"] == members
    for index in (1, 0):
        assert store.claim(editor, "too-early")["attempt"] is None
        task = store.accept_result(task_id, members[index], "owner", **decision(task, runs[index]))
        web = site.client.get(f"{TASKS}/{task_id}").json()["task"]
        state = (await status(view="summary"))["swarm"]
        assert state["accepted_step_ids"] == web["swarm"]["accepted_step_ids"]
        assert state["synthesis_ready"] == web["swarm"]["synthesis_ready"] == (index == 0)
    last = store.claim(editor, "ready")["attempt"]
    assert last["payload"]["dependencies"] == expected
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes")


async def test_direct_chat_choices_bind_each_member_and_replay_only_the_original_plan(make_app):
    app = make_app()
    rc = context(app)
    first, _, second = team(app)
    opts = {"task_kind": "swarm", "seats": roster(synthesis=False)}
    steps = [assignment(first, "member_1"), assignment(second, "member_2")]
    saved = json.loads(await proposal(rc, steps=steps, **opts))
    assert all(s["pinned"] for s in saved["routing"]["steps"])
    task = app.orchestration.get_task(saved["task_id"], "owner")
    assert task["swarm"]["synthesis"] is None
    assert [s["agent_id"] for s in task["swarm"]["members"]] == [first, second]
    connect(app, "cursor", "research", "cost:included", recent=True)
    assert saved == json.loads(await proposal(rc, steps=steps, **opts))
    changed = deepcopy(opts)
    changed["seats"][0]["agent_id"] = first
    denied(await proposal(rc, steps=steps, **changed), "different plan")
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts")


@pytest.mark.parametrize(
    "change,reason",
    [
        ("occupied", "execution_occupied"),
        ("rotation", "Routing changed"),
        ("revoked", "pinned_agent_unavailable"),
        ("cost", "cost_over_limit"),
        ("skill", "specialty_not_declared"),
        ("contact", "no_recent_contact"),
    ],
)
async def test_stale_pin_blocks_web_and_chat_even_with_an_eligible_replacement(
    site, clock, change, reason
):
    app = site.app
    store = app.orchestration
    first, *_ = team(app)
    connect(app, "cursor", "research", "cost:included", recent=True)
    rc = context(app)
    seats = roster()
    seats[0] = seat("member_1", "research", first)
    opts = {"task_kind": "swarm", "seats": seats, "max_cost": "low", "require_recent": True}
    selected = preview(site, **opts)
    assert selected["steps"][0]["agent_id"] == first
    if change == "occupied":
        start_step(app, first, "busy")
    elif change == "rotation":
        store.rotate_agent_token(first, "owner")
        store.hello(first)
    elif change == "revoked":
        store.revoke_agent(first, "owner")
    elif change == "contact":
        clock.advance(120)
    else:
        capabilities = ["research", "cost:high"] if change == "cost" else ["verify", "cost:low"]
        store.update_agent(first, "owner", capabilities=capabilities)
        store.hello(first, capabilities=["research", "cost:included"])
    before = app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks")
    assert post(site, ROUTED, submission(selected)).status_code == 409
    denied(
        await proposal(rc, steps=tool_steps(selected), preview_id=selected["preview_id"], **opts),
        reason,
    )
    updated = (await discover(rc, **opts))["routing"]
    if change == "rotation":
        assert updated["preview_id"] != selected["preview_id"]
        assert updated["steps"][0]["agent_id"] == first
        assert updated["steps"][0]["agent_generation"] == 2
    else:
        assert not updated["steps"]
        assert reason in updated["blocked_steps"]["member_1"]
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == before


async def test_guard_keeps_six_ids_dependencies_and_the_receipt_under_the_minimum_budget(make_app):
    app = make_app(config=Config(runtime=RuntimeConfig(tool_output_chars=1000)))
    store = app.orchestration
    rc = context(app)
    editor = connect(app, "muse", "synthesis", "cost:low")
    for index in range(100):
        store.create_agent(
            "owner",
            name=f"{index} " + "名" * 96,
            kind="grok",
            capabilities=["research", "cost:low"],
        )
    seats = roster(5)
    seats[-1]["agent_id"] = editor
    options = {"task_kind": "swarm", "max_cost": "low", "seats": seats}

    async def guarded(name, call_id, **fields):
        tool = app.tools.get(name)
        raw = json.dumps(fields)
        wrapper = ToolContext(context=rc, tool_name=name, tool_call_id=call_id, tool_arguments=raw)
        result = await ToolGuard(app).wrap(tool).on_invoke_tool(wrapper, raw)
        assert len(result) <= 1000
        return json.loads(result)

    found = await guarded("list_agents", "discover", **options)
    assert found["compact"] and found["agent_count"] == 101
    selected = found["routing"]
    assert len(selected["steps"]) == 6 and len(selected["preview_id"]) == 64
    assert selected["steps"][-1]["agent_id"] == editor
    assert selected["steps"][-1]["depends_on"] == [s["id"] for s in seats[:-1]]
    args = {
        **options,
        "title": "Example",
        "task_key": "example",
        "preview_id": selected["preview_id"],
        "steps": [
            {
                "id": step["id"],
                "agent_id": step["agent_id"],
                "depends_on": step["depends_on"],
                "prompt": "Use public samples only.",
                "acceptance": "",
            }
            for step in selected["steps"]
        ],
    }
    saved = await guarded("delegate_agents", "save", **args)
    assert saved["compact"] and saved["approval_required"] and saved["review_path"]
    # The approval receipt has less room for optional role labels than the preview.
    for actual, planned in zip(saved["routing"]["steps"], selected["steps"], strict=True):
        for field in ("id", "agent_id", "depends_on"):
            assert actual[field] == planned[field]
    assert saved == await guarded("delegate_agents", "retry", **args)
    summary = await guarded("agent_task_status", "status", task_id=saved["task_id"], view="summary")
    assert summary["task"]["swarm"]["synthesis"]["id"] == "synthesis"
    assert summary["task"]["swarm"]["synthesis"]["agent_id"] == editor
    assert summary["task"]["id"] == saved["task_id"]
    default = await guarded("agent_task_status", "detail", task_id=saved["task_id"])
    assert default["compact"] and default["task"]["swarm"]["member_count"] == 5
    assert default["task"]["steps"][0]["agent_id"] == selected["steps"][0]["agent_id"]
    blocked = await guarded("list_agents", "blocked", **{**options, "max_cost": "included"})
    assert blocked["routing"]["reasons"] == ["cost_over_limit"]
    assert not blocked["routing"]["steps"] and not blocked["routing"]["preview_id"]
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_tasks") == 1
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts")
    assert not app.db.scalar("SELECT COUNT(*) FROM orchestration_wakes")

    approve(app, saved["task_id"])
    runs = [store.claim(s["agent_id"], "worker")["attempt"] for s in selected["steps"][:-1]]
    for run in runs:
        report(app, run, "Long incoming report" * 600, [])
    page = await guarded("agent_task_status", "reports", task_id=saved["task_id"])
    assert page["compact"] and "Long incoming" not in json.dumps(page)
    references = []
    while True:
        assert not page["task"]["swarm"]["synthesis_unlocked"]
        references.extend(entry["attempt_id"] for entry in page["task"]["delivery"]["evidence"])
        if page.get("next_offset") is None:
            break
        offset = page["next_offset"]
        page = await guarded(
            "agent_task_status",
            f"reports-{offset}",
            task_id=saved["task_id"],
            view="summary",
            offset=offset,
        )
    assert references == [run["id"] for run in runs]
    assert store.claim(editor, "too-early")["attempt"] is None
