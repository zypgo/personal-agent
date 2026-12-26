"""In-process V4 integration across routing, browser decisions and independent workers."""

from __future__ import annotations

import base64
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from personal_agent.tools.agents import (
    agent_task_status_tool,
    delegate_agents_tool,
    list_agents_tool,
)
from test_agent_orchestration_http import accept, approve, claim, report
from test_agent_orchestration_http import agents as agents
from test_agent_orchestration_http import site as site
from test_swarm_preview import PREVIEW, TASKS, totals
from test_swarm_verification import revision
from test_v3_collaboration_http import group as group
from test_v3_collaboration_http import post
from test_v4_agent_tools import context, invoke

ROUTED = "/api/v4/routing/tasks"


@pytest.fixture
def team(agents):
    def add(kind, name, *skills):
        saved, client, path = agents(kind, name=name, capabilities=["cost:low", *skills])
        assert client.post(path + "/hello", json={}).status_code == 200
        return saved["agent"]["id"], client, path

    # These labels coincide after removing invisible characters and folding case.
    add("cursor", " CHEC\u200bKER ", "review")
    return [
        add("codex", "Checker", "review", "verify"),
        add("grok", "Research", "research"),
        add("muse", "Editor", "synthesis"),
    ]


def choices(ids):
    return {
        "task_kind": "swarm",
        "max_cost": "low",
        "require_recent": True,
        "visibility": "private",
        "seats": [
            {"id": "member_1", "role": "review", "agent_id": ids[0]},
            {"id": "member_2", "role": "research", "agent_id": "auto"},
            {"id": "synthesis", "role": "synthesis", "agent_id": ids[2]},
        ],
    }


def plan(web, options, space=None):
    reply = post(web, PREVIEW, options, space)
    assert reply.status_code == 200
    preview = reply.json()["routing"]
    assert preview["preview_id"] and preview["requires_human_approval"]
    assert preview["seats"] == options["seats"]
    steps = preview["steps"]
    assert [s["pinned"] for s in steps] == [True, False, True]
    assert [s["depends_on"] for s in steps] == [[], [], ["member_1", "member_2"]]
    return {
        "client_request_id": "one-swarm",
        "title": "Compare two synthetic findings",
        "routing": {**options, "preview_id": preview["preview_id"]},
        "visibility": options["visibility"],
        "steps": [
            {
                "id": s["id"],
                "agent_id": s["agent_id"],
                "depends_on": s["depends_on"],
                "prompt": f"Only for {s['id']}.",
                "acceptance": "Return evidence.",
            }
            for s in steps
        ],
    }


def create(web, team):
    ids = [member[0] for member in team]
    body = plan(web, choices(ids))
    assert [s["agent_id"] for s in body["steps"]] == ids
    assert totals(web.app) == (0, 0, 0)
    reply = post(web, ROUTED, body)
    assert reply.status_code == 201
    task = reply.json()["task"]
    assert task["state"] == "planned" and task["swarm"]["phase"] == "awaiting_approval"
    assert totals(web.app) == (1, 0, 0)
    return body, task


def current(web, task):
    detail = web.client.get(f"{TASKS}/{task['id']}").json()["task"]
    listing = web.client.get(TASKS + "?view=summary")
    summary = next(t for t in listing.json()["tasks"] if t["id"] == task["id"])
    assert summary["swarm"] == detail["swarm"]
    for key in ("lease_token", "worker_token", "secret_env", "allowed_actor_ids"):
        assert key not in json.dumps(detail)
    assert "Only for member_" not in listing.text and "Finding from" not in listing.text
    return detail


def parallel(function):
    start = Barrier(2, timeout=10)

    def call(index):
        start.wait()
        return function(index)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(call, [0, 1]))


def evidence(run):
    text = f"Finding from {run['step_id']}"
    content = text.encode()
    return {
        "text": text,
        "artifacts": [
            {
                "name": "finding.txt",
                "content_base64": base64.b64encode(content).decode(),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        ],
    }


def test_mixed_picks_race_two_claims_and_two_reports_then_review_in_reverse(site, team):
    body, task = create(site, team)
    final = team[-1][1:]
    for _, worker, path in team:
        assert claim(worker, path, "early") is None
    approve(site, task)
    runs = parallel(lambda i: claim(*team[i][1:]))
    expected = ["member_1", "member_2"]
    assert [r["step_id"] for r in runs] == expected
    assert runs[0]["attempt_id"] != runs[1]["attempt_id"]
    for index, run in enumerate(runs):
        assert run["payload"]["prompt"] == body["steps"][index]["prompt"]
        assert run["payload"]["dependencies"] == []
        assert claim(*team[index][1:]) == run
        assert claim(*team[index][1:], "another") is None
    assert claim(*final, "early") is None
    assert current(site, task)["swarm"]["running_step_ids"] == expected
    assert post(site, ROUTED, body).json()["task"]["id"] == task["id"]
    assert totals(site.app) == (1, 2, 0)

    def finish(i):
        return report(*team[i][1:], runs[i], **evidence(runs[i]))

    for reply in parallel(finish):
        assert reply.status_code == 200
    assert finish(1).status_code == 200
    assert report(*team[0][1:], runs[0], text="Changed").status_code == 409
    saved = current(site, task)
    assert saved["swarm"]["received_step_ids"] == expected
    assert saved["swarm"]["blocking_step_ids"] == expected
    assert not saved["swarm"]["synthesis_ready"] and claim(*final, "waiting") is None
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_artifacts") == 2

    review = {**revision(task), "step_id": expected[0], "attempt_id": runs[1]["attempt_id"]}
    assert post(site, f"{TASKS}/{task['id']}/accept", review).status_code == 409
    for _ in range(2):
        half = accept(site, task, expected[1], runs[1])
        assert half["swarm"]["accepted_step_ids"] == [expected[1]]
        assert not half["swarm"]["synthesis_unlocked"] and claim(*final, "half") is None
    file_id = half["steps"][1]["attempt"]["result"]["artifacts"][0]["id"]
    _, peer, path = team[0]
    peer_file = f"{path}/runs/{runs[0]['attempt_id']}/artifacts/{file_id}"
    assert peer.get(peer_file).status_code == 404

    unlocked = accept(site, task, expected[0], runs[0])
    assert unlocked["swarm"]["synthesis_ready"] and unlocked["swarm"]["synthesis_unlocked"]
    last = claim(*final)
    assert last["step_id"] == "synthesis"
    inputs = last["payload"]["dependencies"]
    assert [(item["step_id"], item["text"]) for item in inputs] == [
        (run["step_id"], evidence(run)["text"]) for run in runs
    ]
    worker, path = final
    assert (
        worker.get(f"{path}/runs/{last['attempt_id']}/artifacts/{file_id}").content
        == inputs[1]["text"].encode()
    )
    assert not current(site, task)["swarm"]["synthesis_ready"]
    assert report(*final, last, text="Combined").status_code == 200
    assert accept(site, task, "synthesis", last)["state"] == "succeeded"
    assert post(site, ROUTED, body).json()["task"]["swarm"]["phase"] == "succeeded"
    assert totals(site.app) == (1, 3, 0)


def test_same_native_question_id_stays_local_to_each_parallel_run(site, team):
    _, task = create(site, team)
    approve(site, task)
    runs = parallel(lambda i: claim(*team[i][1:]))

    def ask(i):
        return report(*team[i][1:], runs[i], "question", request_id="choose", text=f"Question {i}?")

    for reply in parallel(ask):
        assert reply.status_code == 200
    view = current(site, task)
    assert len(view["questions"]) == 2
    for index, seat in enumerate(view["swarm"]["members"]):
        [question_id] = seat["question_ids"]
        [question] = [q for q in view["questions"] if q["id"] == question_id]
        assert question["attempt_id"] == runs[index]["attempt_id"]
        assert question["text"] == f"Question {index}?"
        endpoint = f"{TASKS}/{task['id']}/questions/{question_id}/answer"
        answer = f"Branch {index}"
        assert post(site, endpoint, {"answer": answer}).status_code == 200
        assert post(site, endpoint, {"answer": "Other"}).status_code == 409
        reply = ask(index)
        assert reply.status_code == 200
        [own] = reply.json()["questions"]
        assert own["id"] == "choose" and own["answer"] == answer
        assert f"Branch {1 - index}" not in reply.text
    assert claim(*team[-1][1:]) is None
    assert totals(site.app) == (1, 2, 0)


@pytest.mark.parametrize("stop", ["reject", "cancel", "rotate", "lease"])
def test_reopened_database_does_not_release_a_partial_or_unsafe_team(
    site, team, make_app, clock, stop
):
    body, task = create(site, team)
    approve(site, task)
    first, second, final = team
    left = claim(*first[1:])
    right = claim(*second[1:])
    assert report(*first[1:], left, text="Finding from the first member").status_code == 200
    accept(site, task, left["step_id"], left)
    endpoint = f"{TASKS}/{task['id']}"
    if stop == "reject":
        assert report(*second[1:], right, text="Finding from the second member").status_code == 200
        decision = {
            **revision(task),
            "step_id": right["step_id"],
            "attempt_id": right["attempt_id"],
        }
        assert post(site, endpoint + "/reject", decision).status_code == 200
        assert post(site, endpoint + "/accept", decision).status_code == 409
    elif stop == "rotate":
        site.app.orchestration.rotate_agent_token(second[0], "owner")
        assert report(*second[1:], right, text="Late").status_code == 401
    elif stop == "cancel":
        assert post(site, endpoint + "/cancel", {}).status_code == 200
        assert report(*second[1:], right, text="Stopped", status="cancelled").status_code == 200
    else:
        clock.set(right["lease_expires_at"])
        late = report(*second[1:], right, text="Late")
        assert late.status_code == 200 and not late.json()["result_eligible"]
    before = current(site, task)
    assert not before["swarm"]["synthesis_ready"]
    assert not before["swarm"]["synthesis_unlocked"]
    assert not before["steps"][1]["can_accept"]
    assert claim(*final[1:]) is None
    assert post(site, ROUTED, body).json()["task"]["id"] == task["id"]
    # A fresh app on the same synthetic home must reconstruct the same decisions.
    app = make_app()
    store = app.orchestration
    for _ in range(2):
        restored = store.get_task(task["id"], "owner")
        assert restored["swarm"] == before["swarm"]
        assert store.claim(final[0], "after-reopen")["attempt"] is None
        assert not store.wake_candidates()
    assert totals(app) == (1, 2, 0)


@pytest.mark.parametrize("peer", ["queued", "sent", "uncertain", "running", "legacy"])
def test_failure_preserves_inflight_work_and_closes_new_swarm_admission(site, team, make_app, peer):
    store = site.app.orchestration
    first, other, editor = team
    if peer == "legacy":
        body = plan(site, choices([agent[0] for agent in team]))
        body.pop("routing")
        reply = post(site, TASKS, body)
        assert reply.status_code == 201
        task = reply.json()["task"]
        assert "swarm" not in task
    else:
        body, task = create(site, team)
    approve(site, task)
    left = claim(*first[1:])
    right = claim(*other[1:]) if peer == "running" else None
    wake = None
    if peer in ("sent", "uncertain"):
        wake = store.reserve_wake(other[0], task["id"])
        assert wake
        store.finish_wake(wake["id"], outcome=peer)

    for _ in range(2):
        result = report(*first[1:], left, status="failed", text="Failed review")
        assert result.status_code == 200
    assert claim(*first[1:])["attempt_id"] == left["attempt_id"]
    assert claim(*first[1:], "another") is None
    assert claim(*editor[1:]) is None
    if peer == "legacy":
        assert store.reserve_wake(other[0], task["id"])
        assert claim(*other[1:])["step_id"] == "member_2"
        return

    snapshot = current(site, task)
    assert snapshot["delivery"]["step_id"] == "member_1"
    assert snapshot["swarm"]["blocked_reason"] == "member_failed"
    assert not snapshot["steps"][0]["can_accept"] and snapshot["steps"][0]["can_reject"]
    base = f"{TASKS}/{task['id']}"
    invalid = {**revision(task), "step_id": left["step_id"], "attempt_id": left["attempt_id"]}
    assert post(site, base + "/accept", invalid).status_code == 409
    assert not store.wake_candidates()
    if right:
        assert claim(*other[1:]) == right
        assert claim(*other[1:], "another") is None
        assert report(*other[1:], right, **evidence(right)).status_code == 200
        accept(site, task, right["step_id"], right)
    else:
        waiting = "verification" if wake else "acceptance"
        assert snapshot["swarm"]["members"][1]["waiting_for"] == waiting
        assert claim(*other[1:]) is None
        assert store.reserve_wake(other[0], task["id"]) is None
    if wake:
        assert snapshot["swarm"]["members"][1]["next_action"] == "verify_wake"
        assert snapshot["wakes"][0]["can_confirm_stopped"]
        endpoint = f"{base}/wakes/{wake['id']}/stopped"
        assert post(site, endpoint, {"note": "Verified stopped"}).status_code == 200
        assert claim(*other[1:], "after-stop") is None
    assert post(site, ROUTED, body).json()["task"]["id"] == task["id"]
    saved = current(site, task)
    assert saved["steps"][0]["attempt"]["result"]["text"] == "Failed review"
    assert saved["swarm"]["accepted_step_ids"] == (["member_2"] if right else [])
    assert not saved["swarm"]["synthesis_unlocked"] and not saved["swarm"]["synthesis_ready"]
    reopened = make_app()
    for agent, _, _ in team:
        assert reopened.orchestration.claim(agent, "after-reopen")["attempt"] is None
    assert not reopened.orchestration.wake_candidates()
    assert totals(reopened) == (1, 1 + int(bool(right)), int(bool(wake)))


async def test_two_named_agents_without_an_editor_go_from_chat_to_browser(site, team):
    rc = context(site.app)
    options = choices([member[0] for member in team])
    options["seats"].pop()
    options["seats"][1]["agent_id"] = team[1][0]
    preview = await invoke(list_agents_tool, rc, **options)
    selected = json.loads(preview)["routing"]
    assert [s["agent_id"] for s in selected["steps"]] == [member[0] for member in team[:2]]
    request = {
        **options,
        "preview_id": selected["preview_id"],
        "task_key": "self-summary",
        "title": "I will combine the findings",
        "steps": [
            {
                "id": seat["id"],
                "agent_id": seat["agent_id"],
                "depends_on": [],
                "prompt": f"Check the {seat['role']} sample.",
                "acceptance": "Return a finding.",
            }
            for seat in options["seats"]
        ],
    }
    saved = json.loads(await invoke(delegate_agents_tool, rc, **request))
    assert saved["approval_required"] and totals(site.app) == (1, 0, 0)
    task_id = saved["task_id"]
    task = site.client.get(f"{TASKS}/{task_id}").json()["task"]
    assert task["swarm"]["synthesis"] is None
    approve(site, task)
    for _, worker, path in team[:2]:
        run = claim(worker, path)
        assert report(worker, path, run, text="Independent finding").status_code == 200
        task = accept(site, task, run["step_id"], run)
        assert not task["swarm"]["synthesis_ready"] and not task["swarm"]["synthesis_unlocked"]
    assert task["state"] == "succeeded" and claim(*team[2][1:]) is None
    detail = await invoke(agent_task_status_tool, rc, task_id=task_id)
    assert json.loads(detail)["task"]["swarm"]["phase"] == "succeeded"
    assert json.loads(await invoke(delegate_agents_tool, rc, **request))["task_id"] == task_id
    assert totals(site.app) == (1, 2, 0)


def test_no_foreign_person_space_or_role_can_reuse_a_named_team(group):
    root, project, private, member, owner, user = group
    actor = member.principal.id
    sid = project.space_id
    store = project.orchestration
    ids = []
    for role in ("review", "research", "synthesis"):
        agent = store.create_agent(
            "owner",
            kind="muse",
            name=f"Shared {role}",
            allowed_actor_ids=[actor],
            capabilities=[role, "cost:low"],
        )["agent"]["id"]
        store.hello(agent)
        ids.append(agent)
    options = {**choices(ids), "visibility": "space"}
    mine = plan(owner, options, sid)
    theirs = plan(user, options, sid)
    assert mine["steps"] == theirs["steps"]
    assert mine["routing"]["preview_id"] != theirs["routing"]["preview_id"]
    assert post(user, ROUTED, mine, sid).status_code == 409
    assert post(owner, ROUTED, mine, private.space_id).status_code == 403
    assert post(owner, ROUTED, mine, root.space_id).status_code in (400, 403, 404, 409)
    # A shared connection is not permission to inspect its owner's private tasks.
    private_task = post(owner, ROUTED, plan(owner, choices(ids), sid), sid).json()["task"]
    endpoint = f"{TASKS}/{private_task['id']}?space={sid}"
    assert user.client.get(endpoint).status_code == 404
    assert private_task["id"] not in user.client.get(f"{TASKS}?view=summary&space={sid}").text
    root.identities.set_role("owner", sid, actor, "viewer")
    assert post(user, PREVIEW, options, sid).status_code == 403
    assert post(user, ROUTED, theirs, sid).status_code == 403
    assert totals(project) == (1, 0, 0)
    assert totals(root) == totals(private) == (0, 0, 0)
