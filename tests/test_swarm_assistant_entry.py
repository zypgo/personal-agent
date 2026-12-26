"""Chat and workspace entry points, using only temporary, synthetic connections."""

from __future__ import annotations

import json

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from personal_agent.assistant import AssistantError, action_cards, inspect_workspace
from personal_agent.channels.ingress import Ingress
from personal_agent.channels.pairing import MAX_LABEL
from personal_agent.config import Config, RuntimeConfig
from personal_agent.core.worker import Worker
from personal_agent.tools.agents import delegate_agents_tool
from personal_agent.tools.guard import ToolGuard
from personal_agent.tools.workspace import inspect_workspace_tool
from test_routing_agents import approve, preview
from test_routing_plans import decision, report
from test_v4_agent_tools import context, invoke, shared_member


def connection(app, name, *, kind="muse", **options):
    return app.orchestration.create_agent("owner", name=name, kind=kind, **options)["agent"]["id"]


def lookup(app, query, *, actor="owner", **options):
    return inspect_workspace(app, actor, topic="agents", query=query, **options)["data"]


def test_names_are_exact_and_unique_across_the_whole_authorized_directory(make_app):
    app = make_app()
    first = connection(app, "Atlas", availability="offline")
    second = connection(app, "ATLAS", kind="codex", availability="online")
    other = connection(app, "Atlas West")
    ambiguous = lookup(app, " atlas ", limit=1)
    assert ambiguous["status"] == "ambiguous" and ambiguous["agent_id"] is None
    assert ambiguous["next_action"] == "ask_for_connection_id"
    assert ambiguous["match_count"] == 2 and len(ambiguous["matches"]) == 1
    assert {row["id"] for row in lookup(app, "Atlas")["matches"]} == {first, second}
    picked = lookup(app, "Atlas", resource_id=first)
    assert picked["agent_id"] == first and picked["next_action"] == "preview"
    assert picked["matches"][0]["availability"] == "offline"
    missing = lookup(app, "Atla")
    assert missing["agent_id"] is None and missing["status"] == "not_found"
    assert lookup(app, "Atlas", resource_id=other) == missing
    assert lookup(app, "muse") == missing
    with pytest.raises(AssistantError):
        lookup(app, "   ")
    app.orchestration.revoke_agent(first, "owner")
    assert lookup(app, "Atlas", resource_id=first) == missing
    assert lookup(app, "Atlas")["agent_id"] == second
    assert app.orchestration.list_tasks("owner") == []


@pytest.mark.parametrize(
    "first,second,shown",
    [
        ("  A\u200btLAS\t团队  ", "atlas 团队", "atlas 团队"),
        ("Café", "Cafe\u0301", "Café"),
        ("x" * MAX_LABEL + "a", "x" * MAX_LABEL + "b", "x" * MAX_LABEL),
    ],
)
def test_same_display_label_always_needs_the_owners_choice(make_app, first, second, shown):
    app = make_app()
    ids = [connection(app, text) for text in (first, second)]
    found = lookup(app, shown)
    assert found["status"] == "ambiguous" and found["agent_id"] is None
    assert {row["id"] for row in found["matches"]} == set(ids)
    assert all(row["name"].casefold() == shown.casefold() for row in found["matches"])
    assert lookup(app, shown, resource_id=ids[1])["agent_id"] == ids[1]
    assert app.orchestration.get_agent(ids[0], "owner")["name"] == first
    with pytest.raises(AssistantError):
        lookup(app, "\u200b")


def test_long_queries_cannot_choose_a_different_connection_by_shared_prefix(make_app):
    app = make_app()
    prefix = "核" * MAX_LABEL
    first = connection(app, prefix + "甲")
    assert lookup(app, prefix + "甲")["agent_id"] == first
    assert lookup(app, prefix + "乙")["status"] == "not_found"
    second = connection(app, prefix + "乙")
    assert lookup(app, prefix + "甲")["status"] == "ambiguous"
    assert lookup(app, prefix + "甲", resource_id=second)["status"] == "not_found"
    assert lookup(app, prefix + "乙", resource_id=second)["agent_id"] == second


async def test_short_tool_budget_preserves_ambiguity_and_progress(make_app):
    app = make_app(config=Config(runtime=RuntimeConfig(tool_output_chars=1000)))
    name = "核" * MAX_LABEL
    ids = {connection(app, name) for _ in range(24)}
    tool = ToolGuard(app).wrap(app.tools.get("inspect_workspace"))
    raw = await invoke(tool, context(app), topic="agents", query=name, limit=50)
    found = json.loads(raw)
    data = found["data"]
    assert len(raw) <= 1000 and found["compact"] and found["omitted"] > 0
    assert data["status"] == "ambiguous" and data["agent_id"] is None
    assert data["match_count"] == len(ids) == len(data["matches"]) + found["omitted"]
    assert data["next_action"] == "ask_for_connection_id"
    assert {r["id"] for r in data["matches"]} < ids
    assert lookup(app, name, resource_id=data["matches"][0]["id"])["agent_id"] in ids
    first = swarm_task(app, synthesis=True)
    second = swarm_task(app, synthesis=False, request_id="another")
    raw = await invoke(tool, context(app), topic="agent_tasks")
    tasks = json.loads(raw)
    assert len(raw) <= 1000 and tasks["compact"]
    assert len(tasks["data"]) + tasks["omitted"] == 2
    row = tasks["data"][0]
    assert row["id"] in {first["id"], second["id"]}
    assert row["swarm"]["phase"] == "awaiting_approval"
    assert row["swarm"]["member_count"] == 2
    assert row["delivery"]["needs_you"] and row["delivery"]["next_action"] == "approve"
    assert "PRIVATE_" not in raw


async def test_lookup_checks_space_grants_roles_and_credential_boundaries(make_app):
    root = make_app()
    app, actor = shared_member(root)
    outside = connection(root, "核对")
    hidden = connection(app, "核对")
    granted = connection(app, "核对", allowed_actor_ids=[actor])
    rc = context(app, actor)
    result = await invoke(inspect_workspace_tool, rc, topic="agents", query="核对")
    assert result.untrusted and not result.error
    data = json.loads(result)["data"]
    assert data["agent_id"] == granted and data["match_count"] == 1
    assert set(data["matches"][0]) == {"id", "name", "kind", "availability", "wake_mode"}
    missing = lookup(app, "不存在", actor=actor)
    for unavailable in (outside, hidden):
        assert unavailable not in result
        assert lookup(app, "核对", actor=actor, resource_id=unavailable) == missing
    app.orchestration.update_agent(granted, "owner", allowed_actor_ids=[])
    assert lookup(app, "核对", actor=actor) == missing
    root.identities.set_role("owner", app.space_id, actor, "viewer")
    denied = await invoke(inspect_workspace_tool, rc, topic="agents", query="核对")
    assert denied.error and granted not in denied and hidden not in denied


async def test_chat_lookup_returns_a_choice_without_creating_a_plan(make_app):
    model = ScriptedModel(
        [
            [
                function_call(
                    "inspect_workspace", {"topic": "agents", "query": "核对"}, call_id="pick"
                )
            ],
            [assistant_message("有两条同名连接。你要用哪条？")],
        ]
    )
    app = make_app(model)
    ids = [connection(app, "核对", kind=kind) for kind in ("codex", "muse")]
    await Ingress(app).owner_message(channel="web", text="指定助手「核对」检查这份提纲。")
    assert (await Worker(app).run_once()).outcome.status == "completed"
    system = model.calls[0].system_instructions
    for word in (
        "inspect_workspace",
        "task_kind=single",
        "task_kind=swarm",
        "我来汇总",
        "preview_id",
    ):
        assert word in system
    answer = json.dumps(model.calls[-1].input, ensure_ascii=False)
    assert "ambiguous" in answer and all(i in answer for i in ids)
    assert app.orchestration.list_tasks("owner") == []


@pytest.mark.parametrize("kind", ["single", "swarm"])
async def test_chat_proposes_the_named_connection_and_waits_for_approval(make_app, kind):
    app = make_app()
    chosen = connection(app, "查证", capabilities=["research"])
    second = connection(app, "复核", capabilities=["review"])
    chosen_id = lookup(app, "查证")["agent_id"]
    seats = [{"id": "single", "role": "research", "agent_id": chosen_id}]
    if kind == "swarm":
        seats[0]["id"] = "member_1"
        seats.append({"id": "member_2", "role": "review", "agent_id": "auto"})
    options = {"task_kind": kind, "seats": seats}
    # A scripted model needs the real preview key before we build its fixed sequence.
    routing = (await preview(context(app), **options))["routing"]
    assert routing["preview_id"] and routing["seats"] == seats
    steps = [
        {
            "id": seat["id"],
            "agent_id": seat["agent_id"],
            "depends_on": [],
            "prompt": "核对数据来源" if i == 0 else "独立检查反例",
            "acceptance": "",
        }
        for i, seat in enumerate(seats)
    ]
    args = {
        **options,
        "preview_id": routing["preview_id"],
        "task_key": "example",
        "title": "检查提纲",
        "steps": steps,
    }
    model = ScriptedModel(
        [
            [
                function_call(
                    "inspect_workspace", {"topic": "agents", "query": "查证"}, call_id="id"
                )
            ],
            [function_call("list_agents", options, call_id="preview")],
            [function_call("delegate_agents", args, call_id="propose")],
            [assistant_message("分工已拟好，等你批准。")],
        ]
    )
    app.model_factory = lambda _: model
    text = "让「查证」核对来源。"
    if kind == "swarm":
        text += "用 Swarm 再选一位并行查找反例，我来汇总。"
    await Ingress(app).owner_message(channel="web", text=text)
    assert (await Worker(app).run_once()).outcome.status == "completed"
    [card] = action_cards(app, "owner")["cards"]
    assert card["kind"] == "agent_plan" and card["status"] == "planned"
    task = card["data"]["task"]
    assert [step["agent_id"] for step in task["steps"]] == (
        [chosen, second] if kind == "swarm" else [chosen]
    )
    if kind == "swarm":
        assert task["swarm"]["synthesis"] is None
        assert [member["pinned"] for member in task["swarm"]["members"]] == [True, False]
    else:
        assert "swarm" not in task
    assert app.orchestration.claim(chosen, "test-worker")["attempt"] is None
    assert len(app.orchestration.list_tasks("owner")) == 1


async def test_grant_lost_after_lookup_cannot_fall_back_to_another_connection(make_app):
    app = make_app()
    chosen = connection(app, "目标")
    connection(app, "其他")
    rc = context(app)
    lookup_id = lookup(app, "目标")["agent_id"]
    seat = {"id": "single", "role": "general", "agent_id": lookup_id}
    options = {"task_kind": "single", "seats": [seat]}
    routing = (await preview(rc, **options))["routing"]
    assert routing["preview_id"]
    app.orchestration.revoke_agent(chosen, "owner")
    denied = await invoke(
        delegate_agents_tool,
        rc,
        **options,
        preview_id=routing["preview_id"],
        task_key="blocked",
        title="核对",
        steps=[
            {
                "id": "single",
                "agent_id": "auto",
                "depends_on": [],
                "prompt": "核查来源",
                "acceptance": "",
            }
        ],
    )
    assert denied.error and "pinned_agent_unavailable" in denied
    assert not app.orchestration.list_tasks("owner")


def swarm_task(app, *, synthesis, visibility="private", request_id="example"):
    members = [{"id": f"member_{index}", "role": "general", "pinned": True} for index in (1, 2)]
    final = {"id": "synthesis", "role": "synthesis", "pinned": False} if synthesis else None
    seats = [*members, final] if final else members
    names = ["核对", "找反例", "汇总员"]
    steps = [
        {
            "id": seat["id"],
            "agent_id": connection(app, names[i]),
            "depends_on": ["member_1", "member_2"] if i == 2 else [],
            "prompt": f"PRIVATE_BRIEF_{i}",
            "acceptance": "",
            "required": True,
        }
        for i, seat in enumerate(seats)
    ]
    return app.orchestration.create_task(
        "owner",
        request_id=request_id,
        title="核查提纲",
        visibility=visibility,
        steps=steps,
        swarm={"members": members, "synthesis": final},
    )


@pytest.mark.parametrize("synthesis", [True, False])
def test_progress_agrees_with_cards_across_parallel_receipts_and_acceptance(make_app, synthesis):
    app = make_app()
    store = app.orchestration
    task = swarm_task(app, synthesis=synthesis)
    [plan] = action_cards(app, "owner")["cards"]
    assert plan["kind"] == "agent_plan" and "2 人并行" in plan["summary"]
    assert ("汇总员" if synthesis else "发起人汇总") in plan["summary"]
    assert "核对" in plan["summary"] and "找反例" in plan["summary"]
    assert "等你批准" in plan["summary"]
    [summary] = inspect_workspace(app, "owner")["data"]["agent_tasks"]
    assert summary["delivery"]["next_action"] == "approve"
    task = approve(app, task["id"])
    workers = [
        store.claim(step["agent_id"], f"worker-{i}")["attempt"]
        for i, step in enumerate(task["steps"][:2])
    ]
    for i, attempt in enumerate(workers):
        report(app, attempt, f"PRIVATE_RESULT_{i}", [])
        [summary] = inspect_workspace(app, "owner", topic="agent_tasks")["data"]
        assert "PRIVATE_" not in json.dumps(summary)
        assert summary["delivery"]["next_action"] == "review_result"
        assert summary["swarm"]["synthesis_ready"] is False
        assert summary["swarm"]["blocking_step_ids"] == ["member_1", "member_2"][i:]
        cards = action_cards(app, "owner")["cards"]
        [status] = [card for card in cards if card["kind"] == "task_status"]
        assert f"已交回 {i + 1}/2" in status["summary"]
        assert f"已验收 {i}/2" in status["summary"]
        assert status["data"]["task"]["swarm"]["phase"] == summary["swarm"]["phase"]
        assert len([card for card in cards if card["kind"] == "agent_result"]) == 1
        task = store.accept_result(
            task["id"], f"member_{i + 1}", "owner", **decision(task, attempt)
        )
    [summary] = inspect_workspace(app, "owner", topic="agent_tasks")["data"]
    assert summary["swarm"]["accepted_step_ids"] == ["member_1", "member_2"]
    assert summary["swarm"]["blocking_step_ids"] == []
    assert summary["swarm"]["synthesis_unlocked"] is synthesis
    assert summary["swarm"]["synthesis_ready"] is synthesis
    if synthesis:
        assert summary["swarm"]["synthesis"]["agent_name"] == "汇总员"
        assert summary["swarm"]["phase"] == "synthesis"
    else:
        assert summary["swarm"]["synthesis"] is None
        assert summary["state"] == "succeeded"


def test_private_swarm_stays_private_and_a_shared_viewer_gets_no_approval(make_app):
    root = make_app()
    app, actor = shared_member(root)
    private = swarm_task(app, synthesis=False)
    assert inspect_workspace(app, actor, topic="agent_tasks")["data"] == []
    assert action_cards(app, actor)["cards"] == []
    other, reader = shared_member(root)
    root.identities.set_role("owner", other.space_id, reader, "viewer")
    swarm_task(other, synthesis=True, visibility="space")
    [view] = inspect_workspace(other, reader, topic="agent_tasks")["data"]
    assert view["id"] != private["id"] and not view["delivery"]["needs_you"]
    [card] = action_cards(other, reader)["cards"]
    assert card["kind"] == "task_status" and card["actions"] == []
    assert "等你批准" not in card["summary"]


def test_incomplete_swarm_never_appears_as_an_approvable_or_empty_team(make_app):
    app = make_app()
    task = swarm_task(app, synthesis=True)
    app.orchestration.db.execute(
        "DELETE FROM orchestration_steps WHERE task_id=? AND id='member_2'", (task["id"],)
    )
    [summary] = inspect_workspace(app, "owner", topic="agent_tasks")["data"]
    assert summary["swarm"]["blocked_reason"] == "incomplete_plan"
    assert summary["swarm"]["members"] == [] and not summary["swarm"]["synthesis_ready"]
    [card] = action_cards(app, "owner")["cards"]
    assert "分工记录不完整" in card["summary"] and "0 人" not in card["summary"]
    assert card["kind"] == "task_status" and card["actions"] == []
    assert not card["data"]["task"]["can_approve"]


def test_failed_swarm_receipt_has_no_accept_action_in_chat(make_app):
    app = make_app()
    task = approve(app, swarm_task(app, synthesis=True)["id"])
    first, second, _ = task["steps"]
    run = app.orchestration.claim(first["agent_id"], "worker")["attempt"]
    app.orchestration.report_result(
        run["id"],
        first["agent_id"],
        generation=run["generation"],
        lease_token=run["lease_token"],
        text="PRIVATE_FAILURE",
        outcome="failed",
    )
    assert app.orchestration.claim(second["agent_id"], "another")["attempt"] is None
    cards = {card["kind"]: card for card in action_cards(app, "owner")["cards"]}
    result = cards["agent_result"]
    assert "失败" in result["summary"] and "PRIVATE_FAILURE" not in result["summary"]
    assert [action["id"] for action in result["actions"]] == ["reject"]
    assert "等待处理失败结果" in cards["task_status"]["summary"]
    [summary] = inspect_workspace(app, "owner", topic="agent_tasks")["data"]
    assert summary["swarm"]["blocked_reason"] == "member_failed"
    assert summary["delivery"]["step_id"] == first["id"]
    assert summary["swarm"]["members"][1]["waiting_for"] == "acceptance"
