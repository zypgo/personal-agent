"""In-process V4 delivery, evidence access and owner stop attestations."""

from __future__ import annotations

import base64
import hashlib
import json

from test_agent_orchestration_http import accept, approve, claim, create_task, report
from test_agent_orchestration_http import agents as agents
from test_agent_orchestration_http import site as site
from test_threads import Desk, said
from test_v3_collaboration_http import group as group
from test_v3_collaboration_http import post


def test_summary_only_carries_metadata_and_leaves_evidence_for_the_detail(site, agents, clock):
    created, worker, path = agents("muse")
    plan = approve(site, create_task(site, [created["agent"]["id"]]))
    base = f"/api/v4/tasks/{plan['id']}"
    run = claim(worker, path, "private-worker-name")
    assert (
        report(
            worker,
            path,
            run,
            "question",
            request_id="format",
            text="Which private format?",
            choices=["Private option", "Private alternative"],
        ).status_code
        == 200
    )
    [asking] = site.client.get("/api/v4/tasks?view=summary").json()["tasks"]
    assert asking["questions"][0]["can_answer"] and asking["thread"]["need"] == "answer"
    assert not {"text", "choices", "answer"} & asking["questions"][0].keys()
    assert (
        site.client.post(
            base + "/questions/format/answer", headers=site.write, json={"answer": "Private option"}
        ).status_code
        == 200
    )
    payload = b"tiny file"
    file = {
        "name": "private-attachment.txt",
        "mime": "text/plain",
        "content_base64": base64.b64encode(payload).decode(),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    body = "private-body" * 5000
    assert report(worker, path, run, text=body, artifacts=[file]).status_code == 200
    full = site.client.get("/api/v4/tasks")
    short = site.client.get("/api/v4/tasks?view=summary")
    [summary] = short.json()["tasks"]
    [task] = full.json()["tasks"]
    assert site.client.get(base).json()["task"] == task
    assert task["steps"][0]["attempt"]["result"]["text"] == body
    assert task["questions"][0]["answer"] == "Private option"
    assert summary["delivery"] == task["delivery"] and summary["thread"] == task["thread"]
    assert summary["delivery"]["evidence"][0]["artifact_count"] == 1
    assert not summary["questions"][0]["can_answer"]
    [step] = summary["steps"]
    assert step["can_accept"] and step["can_reject"]
    assert not {"prompt", "acceptance", "rejection_reason"} & step.keys()
    assert not {"result", "worker_id", "lease_token", "stop_note"} & step["attempt"].keys()
    assert "private-" not in short.text.lower() and "private option" not in short.text.lower()
    assert len(short.content) < len(full.content) / 10
    print(
        f"synthetic_body={len(body)} full_bytes={len(full.content)} summary_bytes={len(short.content)}"
    )
    assert worker.get("/api/v4/tasks?view=summary").status_code == 401
    clock.set(plan["deadline_at"])
    [expired] = site.client.get("/api/v4/tasks?view=summary").json()["tasks"]
    assert expired["delivery"]["stage"] == "acceptance_timeout"
    assert expired["delivery"]["evidence"] == task["delivery"]["evidence"]
    assert not expired["can_accept"] and "result" not in expired["steps"][0]["attempt"]
    assert site.client.get(base).json()["task"]["steps"][0]["attempt"]["result"]["text"] == body


def test_expired_receipt_keeps_file_and_timeline_without_new_actions(site, agents, clock):
    first, worker, path = agents("muse")
    second, peer, peer_path = agents("codex")
    plan = approve(site, create_task(site, [first["agent"]["id"], second["agent"]["id"]]))
    base = f"/api/v4/tasks/{plan['id']}"
    run = claim(worker, path)
    payload = b"sample evidence"
    file = {
        "name": "sample.txt",
        "mime": "text/plain",
        "content_base64": base64.b64encode(payload).decode(),
        "sha256": hashlib.sha256(payload).hexdigest(),
    }
    for _ in range(2):
        assert report(worker, path, run, text="", artifacts=[file]).status_code == 200
    pending = site.client.get(base).json()["task"]
    assert pending["thread"]["need"] == "accept"
    assert pending["delivery"]["evidence"][0]["artifact_count"] == 1
    before = site.client.get(base + "/events").json()
    assert sum(e["event_type"] == "attempt.result_reported" for e in before["events"]) == 1
    clock.set(plan["deadline_at"])
    [closed] = site.client.get("/api/v4/tasks").json()["tasks"]
    assert closed == site.client.get(base).json()["task"]
    assert closed["delivery"]["stage"] == "acceptance_timeout"
    assert closed["thread"]["phase"] == "closed" and closed["thread"]["label"] == "验收超时"
    assert not closed["delivery"]["needs_you"] and not closed["can_accept"]
    assert "lease_token" not in json.dumps(closed)
    attachment = closed["steps"][0]["attempt"]["result"]["artifacts"][0]
    assert site.client.get("/api/v4/artifacts/" + attachment["id"]).content == payload
    assert claim(peer, peer_path) is None
    for decision in ("accept", "reject"):
        denied = site.client.post(
            base + "/" + decision,
            headers=site.write,
            json={
                "step_id": "step0",
                "attempt_id": run["id"],
                "revision": 1,
                "plan_hash": plan["plan_hash"],
            },
        )
        assert denied.status_code == 409
    after = site.client.get(base + "/events", params={"after": before["cursor"]}).json()
    [event] = after["events"]
    assert event["event_type"] == "task.deadline_elapsed"
    assert event["data"] == {"state": "expired", "stage": "acceptance_timeout"}
    assert not site.client.get(base + "/events", params={"after": after["cursor"]}).json()["events"]
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_artifacts") == 1
    assert site.app.db.scalar("SELECT count(*) FROM orchestration_wakes") == 0


def test_accepted_stop_is_optional_owner_only_and_preserves_the_original_generation(site, agents):
    created, worker, path = agents("muse")
    agent_id = created["agent"]["id"]
    plan = approve(site, create_task(site, [agent_id]))
    base = f"/api/v4/tasks/{plan['id']}"
    run = claim(worker, path)
    assert report(worker, path, run, text="One report").status_code == 200
    assert not site.client.get(base).json()["task"]["steps"][0]["can_record_stop"]
    accepted = accept(site, plan, "step0", run)
    assert accepted["steps"][0]["can_record_stop"]
    assert not accepted["steps"][0]["can_confirm_stopped"]
    assert not accepted["delivery"]["needs_you"]
    rotated = site.client.post(f"/api/v4/agents/{agent_id}/token", headers=site.write).json()
    worker.headers["Authorization"] = "Bearer " + rotated["worker_token"]
    current = site.client.get(base).json()["task"]
    assert current["steps"][0]["can_record_stop"]
    assert current["thread"]["phase"] == "done"
    proof = {"step_id": "step0", "attempt_id": run["id"], "note": "Verified local exit"}
    url = base + "/stopped"
    assert worker.post(url, headers=site.write, json=proof).status_code == 401
    assert (
        site.client.post(url, headers=site.write, json={**proof, "attempt_id": "other"}).status_code
        == 409
    )
    for _ in range(2):
        saved = site.client.post(url, headers=site.write, json=proof).json()["task"]
        assert saved["state"] == "succeeded" and not saved["steps"][0]["can_record_stop"]
        assert saved["delivery"] == current["delivery"]
        assert saved["steps"][0]["attempt"]["result"] == current["steps"][0]["attempt"]["result"]
    assert (
        site.client.post(url, headers=site.write, json={**proof, "note": "Other"}).status_code
        == 409
    )
    receipt = worker.get(path + f"/runs/{run['id']}/stop-receipt").json()
    assert receipt == {
        "attempt_id": run["id"],
        "generation": run["generation"],
        "agent_generation": run["agent_generation"],
        "state": "accepted",
        "stopped_at": saved["steps"][0]["attempt"]["stopped_at"],
        "stopped_by": "owner",
    }
    events = site.client.get(base + "/events").json()["events"]
    assert sum(e["event_type"] == "attempt.stop_confirmed" for e in events) == 1
    assert claim(worker, path, "again") is None


def test_approval_power_in_a_shared_space_does_not_confer_resource_ownership(group):
    root, shared, _private, member, owner, user = group
    actor = member.principal.id
    params = {"space": shared.space_id}
    store = shared.orchestration
    agent_id = store.create_agent(actor, name="Sample", kind="muse")["agent"]["id"]
    plan = store.create_task(
        actor,
        request_id="shared",
        title="Review",
        visibility="space",
        steps=[{"id": "step", "agent_id": agent_id, "prompt": "Check"}],
    )
    base = f"/api/v4/tasks/{plan['id']}"
    store.approve_task(plan["id"], "owner", revision=1, plan_hash=plan["plan_hash"])
    run = store.claim(agent_id, "first")["attempt"]
    store.report_result(
        run["id"], agent_id, generation=1, lease_token=run["lease_token"], text="OK"
    )
    store.accept_result(
        plan["id"], "step", "owner", attempt_id=run["id"], revision=1, plan_hash=plan["plan_hash"]
    )
    stop = {"step_id": "step", "attempt_id": run["id"], "note": "Checked"}
    assert user.client.get(base, params=params).json()["task"]["steps"][0]["can_record_stop"]
    assert not owner.client.get(base, params=params).json()["task"]["steps"][0]["can_record_stop"]
    assert post(owner, base + "/stopped", stop, shared.space_id).status_code == 403
    root.identities.set_role("owner", shared.space_id, actor, "viewer")
    viewer = user.client.get(base, params=params).json()["task"]
    assert viewer["delivery"]["evidence"] and not viewer["steps"][0]["can_record_stop"]
    assert not viewer["delivery"]["needs_you"]
    assert post(user, base + "/stopped", stop, shared.space_id).status_code == 403
    assert owner.client.get(base).status_code == 404
    assert owner.client.get(base + "/events").status_code == 404


def test_keeper_catching_up_announces_only_the_timeout_and_keeps_the_receipt(make_app, clock):
    app = make_app()
    app.threads.follow()
    desk = Desk(app)
    desk.approve()
    desk.claim()
    desk.ask()
    desk.hand_in("A synthetic report")
    clock.set(desk.task["deadline_at"])
    desk.store.reconcile()
    assert app.threads.follow() == 1
    [notice] = said(app)
    assert "验收超过时限" in notice["text"] and "不能再验收" in notice["text"]
    assert "A synthetic report" not in notice["text"]
    assert app.threads.follow() == 0
    original = app.orchestration.get_task(desk.task["id"], "owner")
    assert original["steps"][0]["attempt"]["result"]["text"] == "A synthetic report"
    assert original["questions"][0]["state"] == "closed"


def test_keeper_does_not_prompt_to_answer_or_accept_after_the_decision(make_app):
    app = make_app()
    app.threads.follow()
    desk = Desk(app)
    desk.approve()
    desk.claim()
    desk.ask()
    desk.store.answer_question(desk.task["id"], "q1", "owner", answer="Sample")
    assert app.threads.follow() == 0
    desk.hand_in()
    desk.accept()
    assert app.threads.follow() == 0
    assert not said(app)
