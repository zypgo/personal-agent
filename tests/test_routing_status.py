"""Bounded, least-disclosure evidence reads from the same task and attempt as the user sees."""

from __future__ import annotations

import json

from agents.tool_context import ToolContext

from personal_agent.config import Config, RuntimeConfig
from personal_agent.orchestration.models import MAX_RESULT_CHARS
from personal_agent.tools import agent_status
from personal_agent.tools.agents import agent_task_status_tool
from personal_agent.tools.base import ToolResult
from personal_agent.tools.guard import ToolGuard
from test_routing_agents import approve, connect, denied, proposal
from test_routing_plans import chain, decision, report
from test_v4_agent_tools import context, invoke, shared_member


async def example(app, text, *, actor="owner", files=None):
    agent_id = connect(app, "muse", "research", actor=actor, wake_mode="native_schedule")
    rc = context(app, actor)
    saved = json.loads(await proposal(rc, agent_id, task_kind="research", timeout_s=60))
    task = approve(app, saved["task_id"], actor)
    attempt = app.orchestration.claim(agent_id, "example-turn")["attempt"]
    report(app, attempt, text, files or [])
    return rc, {"task_id": task["id"], "step_id": attempt["step_id"], "attempt_id": attempt["id"]}


async def status(rc, **options):
    result = await invoke(agent_task_status_tool, rc, **options)
    assert isinstance(result, ToolResult) and result.untrusted and not result.error, result
    return result


async def guarded(rc, call_id, **options):
    tool = rc.app.tools.get("agent_task_status")
    raw = json.dumps(options)
    wrapper = ToolContext(context=rc, tool_name=tool.name, tool_call_id=call_id, tool_arguments=raw)
    return await ToolGuard(rc.app).wrap(tool).on_invoke_tool(wrapper, raw)


async def test_summary_and_reference_size_on_fixed_synthetic_result(make_app):
    app = make_app()
    text = "status-data " * 1500
    rc, ref = await example(app, text)
    full = await guarded(rc, "legacy", task_id=ref["task_id"])
    summary = await guarded(rc, "summary", view="summary", task_id=ref["task_id"])
    assert json.loads(full)["task"]["steps"][0]["result"]["text"] == text
    assert "status-data" not in summary
    task = json.loads(summary)["task"]
    assert task["delivery"]["stage"] == "awaiting_acceptance"
    assert task["delivery"]["next_action"] == "review_result"
    assert task["delivery"]["needs_you"] is True
    [evidence] = task["delivery"]["evidence"]
    assert evidence["step_id"] == ref["step_id"] and evidence["attempt_id"] == ref["attempt_id"]
    assert evidence["outcome"] == "succeeded" and evidence["late"] is False
    [step] = task["steps"]
    assert step["wake_mode"] == "native_schedule" and step["depends_on"] == []
    assert not {"result", "attempt", "prompt", "acceptance", "rejection_reason"} & step.keys()
    assert rc.tainted and "tool:agent_task_status" in rc.taint_reasons
    assert len(summary.encode()) < len(full.encode()) / 10
    print(
        f"synthetic_body={len(text)} full_bytes={len(full.encode())} summary_bytes={len(summary.encode())}"
    )


async def test_paged_results_are_complete_tainted_and_redacted_before_slicing(
    make_app, monkeypatch
):
    app = make_app(config=Config(runtime=RuntimeConfig(tool_output_chars=1000)))
    hidden = "synthetic-private-segment"
    monkeypatch.setattr(agent_status, "known_secret_values", lambda: [hidden])
    head = "样例" * 4
    tail = '引号 " 与换行\n' * 360
    rc, ref = await example(app, head + hidden + tail)
    initial_versions = app.db.scalar("SELECT COUNT(*) FROM memory_versions")
    expected = head + "[REDACTED]" + tail
    reconstructed = ""
    for index in range(30):
        raw = await guarded(
            rc,
            f"read-{index}",
            **ref,
            view="evidence",
            offset=len(reconstructed),
            chars=11 if index == 0 else 6000,
        )
        assert len(raw) <= 1000 and "omitted]" not in raw
        page = json.loads(raw)["evidence"]
        assert page["total_chars"] == len(expected) and page["offset"] == len(reconstructed)
        assert page["attempt_id"] == ref["attempt_id"]
        reconstructed += page["text"]
        if page["next_offset"] is None:
            break
        assert page["next_offset"] == len(reconstructed)
    assert reconstructed == expected
    assert rc.tainted and app.runs.get(rc.run_id).tainted
    assert app.db.scalar("SELECT COUNT(*) FROM memory_versions") == initial_versions
    assert app.db.scalar("SELECT COUNT(*) FROM orchestration_attempts") == 1


async def test_file_pages_contain_only_scoped_download_links_and_public_metadata(make_app):
    app = make_app(config=Config(runtime=RuntimeConfig(tool_output_chars=1000)))
    files = [
        {
            "id": f"file-{i}",
            "name": "x" * 160 + f"-{i}.txt",
            "size": 50,
            "path": f"unpublished-{i}.txt",
            "download_url": "https://example.invalid/untrusted",
        }
        for i in range(8)
    ]
    rc, ref = await example(app, "do not copy this into a file listing", files=files)
    seen = []
    for _ in files:
        raw = await status(rc, **ref, view="artifacts", offset=len(seen))
        assert len(raw) <= 1000
        assert (
            "example.invalid" not in raw and "unpublished" not in raw and "do not copy" not in raw
        )
        page = json.loads(raw)["evidence"]
        assert page["artifact_count"] == len(files)
        assert page["offset"] == len(seen)
        for file in page["artifacts"]:
            assert file["download_path"] == f"/api/v4/artifacts/{file['id']}?space={app.space_id}"
            seen.append(file["id"])
        if page["next_offset"] is None:
            break
        assert page["next_offset"] == len(seen)
    assert seen == [file["id"] for file in files]
    body = json.loads(await status(rc, **ref, view="evidence"))["evidence"]
    assert body["artifact_count"] == 8 and "artifacts" not in body


async def test_file_only_receipt_has_a_real_zero_length_text_page(make_app):
    app = make_app()
    rc, ref = await example(app, "", files=[{"id": "file-only", "name": "sample.txt", "size": 0}])
    page = json.loads(await status(rc, **ref, view="evidence"))["evidence"]
    assert page["total_chars"] == 0 and page["text"] == "" and page["next_offset"] is None
    assert page["artifact_count"] == 1
    files = json.loads(await status(rc, **ref, view="artifacts"))["evidence"]["artifacts"]
    assert files[0]["id"] == "file-only" and files[0]["size"] == 0


async def test_legacy_attachment_ids_match_browser_paths_and_missing_ids_stay_plain(make_app):
    app = make_app()
    valid = [
        {"id": "file-a"},
        {"artifact_id": "_v1.a:b-4"},
        {"id": "x" * 128},
    ]
    invalid = [
        {"name": "plain.txt"},
        {"id": "."},
        {"id": ".."},
        {"id": "../private"},
        {"id": "a/b"},
        {"id": "a\\b"},
        {"id": "a?space=other"},
        {"id": "#fragment"},
        {"id": "x" * 129},
        {"id": "%2e%2e"},
        {"id": "trailing\n"},
        {"id": "invalid id", "artifact_id": "no-fallback"},
    ]
    files = [{**item, "download_url": "https://example.invalid/ignore"} for item in valid + invalid]
    rc, ref = await example(app, "Sample", files=files)
    detail = json.loads(await status(rc, **ref))["task"]["steps"][0]["result"]["artifacts"]
    page = json.loads(await status(rc, **ref, view="artifacts"))["evidence"]
    assert page["artifacts"] == detail and page["artifact_count"] == len(files)
    assert [item["download_path"] for item in detail[:3]] == [
        f"/api/v4/artifacts/{encoded}?space={app.space_id}"
        for encoded in ("file-a", "_v1.a%3Ab-4", "x" * 128)
    ]
    assert detail[1]["id"] == "_v1.a:b-4"
    assert detail[3] == {"name": "plain.txt"}
    assert all("download_path" not in item and "id" not in item for item in detail[3:])
    assert "example.invalid" not in json.dumps(detail)


def test_malformed_historical_metadata_never_supplies_a_download_target():
    entries = [None, "raw", 1, {"id": 123}, {"id": {}, "size": True, "name": {"path": "raw"}}]
    assert agent_status._files({"artifacts": entries}, "space") == [{}] * len(entries)
    assert agent_status._files({"artifacts": None}, "space") == []
    assert agent_status._files({"artifacts": {"id": "raw"}}, "space") == []


async def test_maximum_result_works_in_full_across_bounded_pages_and_rejects_oversized_ids(
    make_app,
):
    app = make_app()
    text = "abc样" * (MAX_RESULT_CHARS // 4)
    assert len(text) == MAX_RESULT_CHARS
    rc, ref = await example(app, text)
    parts = []
    for offset in range(0, len(text), 6000):
        page = json.loads(
            await guarded(rc, f"page-{offset}", **ref, view="evidence", offset=offset, chars=6000)
        )["evidence"]
        assert page["total_chars"] == len(text)
        assert page["offset"] == offset
        parts.append(page["text"])
    assert page["next_offset"] is None and "".join(parts) == text
    for field in ("step_id", "attempt_id", "task_id"):
        oversized = {**ref, field: "x" * 16000}
        result = await invoke(agent_task_status_tool, rc, **oversized, view="evidence")
        denied(result, "Invalid")
        assert len(result) < 128


async def test_empty_attempt_has_no_result_and_list_is_limited_in_the_store(make_app, monkeypatch):
    app = make_app()
    agent = connect(app, "muse", "synthesis")
    rc = context(app)
    task_id = json.loads(await proposal(rc, agent))["task_id"]
    denied(
        await invoke(agent_task_status_tool, rc, task_id=task_id, view="evidence", step_id="work"),
        "no reported result",
    )
    original = app.orchestration.list_tasks
    limits = []

    def listing(actor, *, limit=None, summary=False):
        limits.append((limit, summary))
        return original(actor, limit=limit, summary=summary)

    monkeypatch.setattr(app.orchestration, "list_tasks", listing)
    await status(rc, view="summary")
    await status(rc)
    assert limits == [(20, True), (20, True)]


async def test_many_steps_and_tasks_do_not_break_summary_json_under_the_tool_cap(make_app, clock):
    app = make_app(config=Config(runtime=RuntimeConfig(tool_output_chars=1000)))
    rc = context(app)
    agent = connect(app, "muse", "synthesis")
    expected = [f"step-{index}" for index in range(16)]
    steps = chain(*expected)
    for step in steps:
        step["agent_id"] = agent
    ids = []
    for i in range(3):
        saved = json.loads(await proposal(rc, key=f"case-{i}", steps=steps))
        ids.append(saved["task_id"])
        clock.advance(1)

    async def collect(**args):
        items = []
        for i in range(20):
            raw = await guarded(
                rc, f"read-{len(args)}-{i}", view="summary", offset=len(items), **args
            )
            assert len(raw) <= 1000 and "omitted]" not in raw
            data = json.loads(raw)
            rows = data["task"]["steps"] if args else data["tasks"]
            assert rows
            items.extend(row["id"] for row in rows)
            if data.get("next_offset") is None:
                return items
            assert data["next_offset"] == len(items)
        raise AssertionError("Summary cursor did not terminate")

    assert await collect() == ids[::-1]
    assert await collect(task_id=ids[0]) == expected
    denied(await invoke(agent_task_status_tool, rc, view="summary", offset=21), "Offset")


async def test_selected_step_never_repeats_its_siblings_result_or_questions(make_app):
    app = make_app()
    writer = connect(app, "muse", "synthesis")
    reviewer = connect(app, "codex", "review")
    rc = context(app)
    steps = chain("draft", "review")
    steps[0]["agent_id"] = writer
    saved = json.loads(await proposal(rc, steps=steps, task_kind="independent_review"))
    task = approve(app, saved["task_id"])
    draft = app.orchestration.claim(writer, "draft")["attempt"]
    app.orchestration.ask_question(
        draft["id"],
        writer,
        generation=draft["generation"],
        lease_token=draft["lease_token"],
        question_id="draft-format",
        text="draft-only-question",
    )
    app.orchestration.answer_question(
        task["id"], "draft-format", "owner", answer="draft-only-answer"
    )
    report(app, draft, "draft-only-body", [])
    app.orchestration.accept_result(task["id"], "draft", "owner", **decision(task, draft))
    review = app.orchestration.claim(reviewer, "review")["attempt"]
    report(app, review, "review-only-body", [])
    ref = {"task_id": task["id"], "step_id": "review", "attempt_id": review["id"]}
    for view in ("summary", "default", "evidence", "artifacts"):
        raw = await status(rc, **ref, view=view)
        assert "draft-only" not in raw and draft["id"] not in raw
        assert ("review-only-body" in raw) == (view in ("default", "evidence"))
    summary = json.loads(await status(rc, **ref, view="summary"))["task"]
    assert [s["id"] for s in summary["steps"]] == ["review"]
    assert summary["steps"][0]["depends_on"] == ["draft"]
    assert [e["attempt_id"] for e in summary["delivery"]["evidence"]] == [review["id"]]
    forged = {**ref, "attempt_id": draft["id"]}
    denied(await invoke(agent_task_status_tool, rc, **forged, view="evidence"), "stale")


async def test_acceptance_timeout_evidence_is_read_only_and_never_promoted(make_app, clock):
    app = make_app()
    rc, ref = await example(app, "timely but unaccepted")
    clock.advance(61)
    summary = json.loads(await status(rc, **ref, view="summary"))["task"]
    assert summary["delivery"]["stage"] == "acceptance_timeout"
    assert summary["delivery"]["next_action"] == "view_evidence"
    assert not summary["delivery"]["needs_you"]
    assert (
        json.loads(await status(rc, **ref, view="evidence"))["evidence"]["text"]
        == "timely but unaccepted"
    )
    task = app.orchestration.get_task(ref["task_id"], "owner")
    assert task["state"] == "expired" and not task["can_accept"]
    assert task["steps"][0]["accepted_at"] is None


async def test_reread_checks_space_current_membership_and_task_visibility_on_every_page(make_app):
    root = make_app()
    shared, member = shared_member(root)
    rc, ref = await example(shared, "member-only-receipt", actor=member)
    first = json.loads(await status(rc, **ref, view="evidence", chars=3))["evidence"]
    assert first["next_offset"] == 3
    for outsider in (context(shared), context(root)):
        for view in ("summary", "default", "evidence", "artifacts"):
            result = await invoke(agent_task_status_tool, outsider, **ref, view=view)
            assert isinstance(result, ToolResult) and result.error and "member-only" not in result
    root.identities.revoke_member("owner", shared.space_id, member)
    denied(
        await invoke(agent_task_status_tool, rc, **ref, view="evidence", offset=3),
        "Authorization changed",
    )


async def test_invalid_selectors_and_new_store_fields_cannot_disclose_data(make_app, monkeypatch):
    app = make_app()
    rc, ref = await example(app, "public sample")
    original = app.orchestration.get_task

    def future_fields(*args, **kwargs):
        task = original(*args, **kwargs)
        step = task["steps"][0]
        if kwargs.get("summary"):
            assert "result" not in step["attempt"]
        for item in (
            task,
            task["delivery"],
            task["delivery"]["evidence"][0],
            step,
            step["attempt"],
            step["attempt"].get("result", {}),
        ):
            item["private_field"] = "must-never-be-returned"
        return task

    monkeypatch.setattr(app.orchestration, "get_task", future_fields)
    for view in ("default", "summary", "evidence", "artifacts"):
        raw = await status(rc, **ref, view=view)
        assert "must-never-be-returned" not in raw
        assert "lease_token" not in raw and "worker_id" not in raw
    for changes in (
        {"step_id": None},
        {"step_id": "missing"},
        {"task_id": None},
        {"offset": -1},
        {"chars": 0},
        {"chars": 6001},
        {"offset": 999},
        {"view": "summary", "offset": 1},
    ):
        result = await invoke(agent_task_status_tool, rc, **{**ref, "view": "evidence", **changes})
        assert isinstance(result, ToolResult) and result.error and "public sample" not in result
