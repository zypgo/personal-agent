"""Run the shipped editor against a cookie-authenticated ASGI app via JSON lines."""

from __future__ import annotations

import asyncio
import json
import os
import shutil

import pytest

from personal_agent.assistant import inspect_workspace
from personal_agent.tools.agents import agent_task_status_tool
from test_agent_orchestration_http import agents as agents
from test_agent_orchestration_http import claim, report
from test_agent_orchestration_http import site as site
from test_swarm_preview import PREVIEW, TASKS, totals
from test_swarm_v2_pipeline import ROUTED
from test_swarm_v2_pipeline import team as team
from test_swarm_verification import revision
from test_v3_collaboration_http import post
from test_v4_agent_tools import context, invoke
from test_web_static import ROOT, needs_node


async def decision_cards(site, task):
    # The assistant's decisions, the board and the summary exposed to a tool must
    # agree even if a success and a failure arrive before either is reviewed.
    reply = site.client.get("/api/assistant/cards")
    assert reply.status_code == 200
    cards = [c for c in reply.json()["cards"] if c["kind"] in {"agent_result", "task_status"}]
    [card] = [c for c in cards if c["kind"] == "task_status"]
    [workspace] = inspect_workspace(site.app, "owner", topic="agent_tasks")["data"]
    tool = await invoke(
        agent_task_status_tool, context(site.app), task_id=task["id"], view="summary"
    )
    summary = json.loads(tool)["task"]
    web = site.client.get(f"{TASKS}/{task['id']}").json()["task"]
    for view in (card["data"]["task"], workspace, summary):
        assert view["id"] == task["id"]
        for key in ("next_action", "step_id", "stage", "needs_you"):
            assert view["delivery"][key] == web["delivery"][key]
        for key in ("phase", "blocked_reason", "accepted_step_ids", "synthesis_ready"):
            assert view["swarm"][key] == web["swarm"][key]
    for view in (workspace, summary):
        assert "Prior brief" not in json.dumps(view) and "Prior result" not in json.dumps(view)
    assert web["swarm"]["blocked_reason"] == "member_failed"
    assert web["delivery"]["step_id"] == "member_2"
    assert not web["swarm"]["synthesis_ready"]
    for key in ("lease_token", "worker_token", "secret_env", "allowed_actor_ids"):
        assert key not in json.dumps(cards)
    return {"data": {"cards": cards}}


@needs_node
@pytest.mark.parametrize(
    "mode",
    [
        "single",
        "preset",
        "self",
        "swarm",
        "failed",
        "cards",
        "tampered",
        "unavailable",
        "unverified",
        "old404",
        "old405",
        "wide",
    ],
)
async def test_web_editor_and_real_browser_protocol_agree(
    site, agents, team, tmp_path, clock, mode
):
    ids = [worker[0] for worker in team]
    if mode == "wide":
        for i in range(3, 6):
            extra, client, path = agents("cursor", name=f"Peer {i}", capabilities=["cost:low"])
            assert client.post(path + "/hello", json={}).status_code == 200
            ids.insert(-1, extra["agent"]["id"])
    config = {"mode": mode, "space": site.app.space_id, "ids": ids, "now": clock.now()}
    tasks = []
    previews = []

    def exchange(item):
        path = item["path"]
        if item["method"] == "GET":
            permitted = {"/api/v4/agents", "/api/v3/members", TASKS, TASKS + "?view=summary"}
            permitted.update(f"{TASKS}/{task['id']}" for task in tasks)
            permitted.update(f"{TASKS}/{task['id']}/events?after=0" for task in tasks)
            assert path in permitted
            reply = site.client.get(path)
            assert reply.status_code == 200
            data = reply.json()
            for agent in data.get("agents", []):
                agent.pop("secret_env", None)
                agent.pop("allowed_actor_ids", None)
            return {"data": data}

        assert item["method"] == "POST"
        body = item["body"]
        if path == PREVIEW:
            assert "Prior brief" not in json.dumps(body) and "Only this sample" not in json.dumps(
                body
            )
            reply = post(site, path, body)
            assert reply.status_code == 200
            routing = reply.json()["routing"]
            assert routing["steps"] and routing["seats"] == body["seats"]
            previews.append(routing)
            if mode == "tampered":
                routing["steps"][-1]["depends_on"].pop()
            return {"data": {"routing": routing}}
        assert path != TASKS, "A named assignment must never fall back to an older manual endpoint"
        if path == ROUTED:
            assert len(tasks) + 1 == len(previews)
            assert mode != "tampered"
            assert body["routing"]["preview_id"] == previews[-1]["preview_id"]
            assert body["routing"]["seats"] == previews[-1]["seats"]
            expected = {"single": ids[:1], "preset": [ids[1], ids[2], ids[0]], "self": ids[:2]}
            assert [step["agent_id"] for step in body["steps"]] == expected.get(mode, ids)
            if mode == "wide":
                assert 65536 < len(json.dumps(body, ensure_ascii=False).encode()) < 1024**2
                assert body["steps"][-1]["depends_on"] == [f"member_{i}" for i in range(1, 6)]
            if mode in ("old404", "old405"):
                return {"status": int(mode[3:])}
            reply = post(site, path, body)
            assert reply.status_code == 201
            task = reply.json()["task"]
            tasks.append(task)
            assert task["state"] == "planned"
            if len(tasks) == 2:
                assert mode in ("self", "swarm")
                assert all(step["pinned"] for step in previews[-1]["steps"])
                assert task["request_id"] != tasks[0]["request_id"]
                assert task["visibility"] == "private"
                assert task["title"] == "Fresh plan"
                assert "Prior" not in json.dumps(task) and "Only this sample" not in json.dumps(
                    task
                )
                return {"data": reply.json()}
            assert totals(site.app) == (1, 0, 0)
            if mode not in ("single", "preset"):
                assert (task["swarm"]["synthesis"] is None) is (mode == "self")
                for step in task["steps"][:2]:
                    assert "Prior brief " + step["id"] in step["prompt"]
            else:
                assert "swarm" not in task
            if mode == "swarm":
                return {"lost": True}
            if mode == "unverified":
                incomplete = {k: v for k, v in task.items() if k != "swarm"}
                return {"data": {"task": incomplete}}
            if mode == "unavailable":
                site.app.orchestration.revoke_agent(ids[1], "owner")
            return {"data": reply.json()}

        if mode == "cards" and path == f"{TASKS}/{tasks[0]['id']}/accept":
            assert body["step_id"] == "member_1"
            reply = post(site, path, body)
            assert reply.status_code == 200
            assert reply.json()["task"]["swarm"]["accepted_step_ids"] == ["member_1"]
            assert claim(*team[-1][1:]) is None
            return {"data": reply.json()}
        if mode == "failed" and path == f"{TASKS}/{tasks[0]['id']}/reject":
            assert body["reason"] == "Missing proof" and body["step_id"] == "member_1"
            reply = post(site, path, body)
            assert reply.status_code == 200 and reply.json()["task"]["state"] == "failed"
            assert all(
                claim(client, endpoint, "after-reject") is None for _, client, endpoint in team
            )
            return {"data": reply.json()}
        assert mode in ("swarm", "failed", "cards") and path == f"{TASKS}/{tasks[0]['id']}/approve"
        assert body == revision(tasks[0])
        reply = post(site, path, body)
        assert reply.status_code == 200
        for _, client, endpoint in team[:2]:
            run = claim(client, endpoint)
            if mode == "failed":
                assert run["step_id"] == "member_1"
                failed = report(client, endpoint, run, status="failed", text="Review failed")
                assert failed.status_code == 200
                assert claim(*team[1][1:]) is None
                break
            status = "failed" if mode == "cards" and run["step_id"] == "member_2" else "succeeded"
            result = report(
                client, endpoint, run, text="Prior result " + run["step_id"], status=status
            )
            assert result.status_code == 200
        assert claim(*team[-1][1:]) is None
        return {"data": reply.json()}

    # Only the synthetic browser view crosses this pipe. No session or worker credential.
    node = await asyncio.create_subprocess_exec(
        shutil.which("node"),
        "scripts/verify_swarm_v2.mjs",
        json.dumps(config),
        cwd=ROOT,
        env={"HOME": str(tmp_path), "PATH": os.defpath, "TZ": "UTC"},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        limit=1024**2,
    )
    try:
        async with asyncio.timeout(20):
            for _ in range(48):
                line = await node.stdout.readline()
                if not line:
                    break
                item = json.loads(line)
                if item["path"] == "/api/assistant/cards":
                    assert mode == "cards" and item["method"] == "GET"
                    data = await decision_cards(site, tasks[0])
                else:
                    data = exchange(item)
                result = {"id": item["id"], **data}
                node.stdin.write((json.dumps(result) + "\n").encode())
                await node.stdin.drain()
            assert await node.wait() == 0, (await node.stderr.read()).decode()[:1000]
    finally:
        if node.returncode is None:
            node.kill()
        await node.communicate()
    count = 2 if mode in ("swarm", "self") else 1
    assert len(previews) == count
    saved = 0 if mode in ("tampered", "old404", "old405") else count
    assert totals(site.app) == (saved, {"swarm": 2, "cards": 2, "failed": 1}.get(mode, 0), 0)
