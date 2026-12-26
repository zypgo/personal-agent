"""A retry can change syntax without changing the actual write."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call

from helpers import owner_message
from obsidian_fakes import world
from personal_agent.config import Config, PolicyConfig
from personal_agent.core.approvals import PendingCall
from personal_agent.core.sessions import INTERRUPTED_RESULT
from personal_agent.core.worker import Worker
from personal_agent.security.sandbox import ExecResult, SandboxProvider
from personal_agent.tools.base import Category
from personal_agent.tools.guard import ToolGuard
from test_obsidian_cloud_tool import connection as connection
from test_shell_tool import FakeSandbox, sh
from test_v4_agent_tools import context as agent_context
from test_v4_agent_tools import create_agent, plan, shared_member
from test_v4_audit_recovery import call, context, persist, setup
from tooling import drain, outputs

NOTE = "/memories/state/replay.md"
INSERT = {"command": "insert", "path": NOTE, "insert_text": "entry", "insert_line": 1}
EDIT = {"path": "example.txt", "old_text": "tag", "new_text": "tag+"}
WRITE = {"path": "example.txt", "content": "original"}


def test_only_known_obsidian_read_definitions_are_exempt_from_write_recovery(
    make_app, tmp_path, connection
):
    fixture = world(tmp_path)
    app = make_app(config=Config(obsidian=fixture.config))
    app.obsidian = fixture.connector()
    rc = context(app)
    local = app.tools.get("obsidian")
    remote = app.tools.get("obsidian_remote")
    read = {"command": "read", "params": {"path": "Top.md"}}
    assert not local.may_write(rc, read)
    assert local.may_write(rc, {"command": "create", "params": {"path": "Top.md"}})
    assert local.may_write(rc, {"command": "unknown"})
    assert not remote.may_write(rc, {"action": "read", "path": "Top.md"})
    for tool in (local, remote):
        lookalike = replace(tool, effect=None, category=Category.READ, category_for=None)
        assert lookalike.may_write(rc, read)
        assert replace(lookalike, source="mcp").may_write(rc, read)
    assert connection == []


@pytest.mark.parametrize("approve", [True, False])
async def test_shell_stdout_requires_review_before_further_commands(make_app, approve):
    box = FakeSandbox(ExecResult(0, stdout="from-shell\n"))
    model = ScriptedModel(
        [
            [sh("first")],
            [function_call("read_file", {"path": "out.txt"}, call_id="c2")],
            [sh("second", "c3"), sh("third", "c4")],
            [assistant_message("done")],
        ]
    )
    app = make_app(
        model,
        config=Config(policy=PolicyConfig(allow=["shell", "read_file"])),
        sandbox=SandboxProvider.fixed(box),
    )
    (app.paths.workspace_dir / "out.txt").write_text("from-shell\n")
    app.inbox.add(owner_message("go"))
    [first] = await drain(app)
    assert first.outcome.status == "awaiting_approval"
    assert box.commands == ["first"] and set(outputs(app)) == {"c1", "c2"}
    reviews = app.approvals.pending()
    assert {row.call_id for row in reviews} == {"c3", "c4"}
    assert {r.call_id for r in app.audit.recent() if r.layer == "taint"} == {"c3", "c4"}
    assert not app.approvals.decide(reviews[0].id, approve, by="owner").resume_queued
    assert await drain(app) == [] and box.commands == ["first"]
    assert app.approvals.decide(reviews[1].id, approve, by="owner").resume_queued
    [resumed] = await drain(app)
    assert resumed.outcome.status == "completed"
    assert box.commands == (["first", "second", "third"] if approve else ["first"])
    assert all(
        r.outcome == ("ok" if approve else "rejected")
        for r in app.audit.recent()
        if r.call_id in {"c3", "c4"}
    )


def app_for(make_app, model=None, *, box=None):
    return make_app(
        model,
        config=Config(
            policy=PolicyConfig(allow=["write_file", "edit_file", "shell", "memory", "schedule"])
        ),
        sandbox=SandboxProvider.fixed(box) if box else None,
    )


async def record(rc, name, args):
    output = await call(rc, tool=name, arguments=args)
    assert rc.app.audit.outcome_of(rc.run_id, "c") == "ok", output
    rc.app.sessions.append(
        rc.session_key,
        [
            {"type": "function_call", "name": name, "call_id": "c", "arguments": json.dumps(args)},
            {"type": "function_call_output", "call_id": "c", "output": output},
        ],
        run_id=rc.run_id,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"old_str": None},
        {"insert_line": "1"},
        {"insert_text": "entry\n"},
        {"insert_text": "entry\r\n"},
        {"path": "/memories//state/./replay.md"},
    ],
)
async def test_worker_resubmitting_the_same_insert_changes_one_line_only(make_app, clock, changes):
    model = ScriptedModel(
        [
            [function_call("memory", INSERT, call_id="first")],
            RuntimeError("after the durable result"),
            [function_call("memory", {**INSERT, **changes}, call_id="retry")],
            [assistant_message("checked")],
            [function_call("memory", INSERT, call_id="new")],
            [assistant_message("new request done")],
        ]
    )
    app = app_for(make_app, model)
    app.memory.create(NOTE, "Header\n")
    app.inbox.add(owner_message("add one entry"))
    worker = Worker(app)
    first = await worker.run_once()
    assert first.failure is not None and app.memory.view(NOTE).count("entry") == 1
    clock.advance(100)
    retry = await worker.run_once()
    assert app.memory.view(NOTE).count("entry") == 1
    assert retry.outcome.status == "completed"
    assert [r.outcome for r in app.audit.recent(tool="memory")] == ["reused", "ok"]
    assert not app.approvals.pending()
    app.inbox.add(owner_message("add another entry"))
    assert (await worker.run_once()).outcome.status == "completed"
    assert app.memory.view(NOTE).count("entry") == 2


async def test_two_distinct_original_insert_calls_can_intentionally_write_twice(make_app):
    app = app_for(make_app)
    app.memory.create(NOTE, "Header\n")
    rc = context(app)
    await record(rc, "memory", INSERT)
    await call(rc, "again", tool="memory", arguments=INSERT)
    assert not rc.tool_verify_reason
    assert app.memory.view(NOTE).count("entry") == 2
    assert [r.outcome for r in app.audit.recent(tool="memory")] == ["ok", "ok"]


@pytest.mark.parametrize("changes", [{"insert_line": 0}, {"insert_text": "entry\n\n"}])
async def test_changed_range_or_extra_line_is_a_conflict_on_the_previous_target(make_app, changes):
    app = app_for(make_app)
    app.memory.create(NOTE, "Header\n")
    rc = context(app)
    await record(rc, "memory", INSERT)
    retry = context(app, prior=(rc.run_id,))
    assert (
        await call(retry, "changed", tool="memory", arguments={**INSERT, **changes})
        == INTERRUPTED_RESULT
    )
    assert retry.tool_verify_reason
    assert app.memory.view(NOTE).count("entry") == 1


@pytest.mark.parametrize(
    "name,first,changes",
    [
        ("edit_file", EDIT, {"replace_all": False}),
        ("edit_file", EDIT, {"replace_all": "false"}),
        ("write_file", WRITE, {"path": "./example.txt"}),
        ("write_file", WRITE, {"path": "folder/../example.txt"}),
    ],
)
async def test_defaulted_edit_and_path_alias_cannot_clobber_a_later_change(
    make_app, name, first, changes
):
    app = app_for(make_app)
    file = app.paths.workspace_dir / "example.txt"
    file.write_text("tag")
    rc = context(app)
    await record(rc, name, first)
    current = "tag+" if name == "edit_file" else "owner's later revision"
    file.write_text(current)
    retry = context(app, prior=(rc.run_id,))
    await call(retry, "again", tool=name, arguments={**first, **changes})
    assert file.read_text() == current
    assert app.audit.outcome_of(retry.run_id, "again") == "reused"


async def test_a_proven_new_file_remains_writable_but_a_different_edit_of_old_file_stops(make_app):
    app = app_for(make_app)
    rc = context(app)
    await record(rc, "write_file", WRITE)
    retry = context(app, prior=(rc.run_id,))
    await call(retry, "another", tool="write_file", arguments={**WRITE, "path": "other.txt"})
    assert (app.paths.workspace_dir / "other.txt").read_text() == "original"
    assert (
        await call(
            retry,
            "overwrite",
            tool="edit_file",
            arguments={
                "path": "./example.txt",
                "old_text": "original",
                "new_text": "different",
            },
        )
        == INTERRUPTED_RESULT
    )
    assert (app.paths.workspace_dir / "example.txt").read_text() == "original"


async def test_equivalent_parameters_never_grant_an_approval_for_a_new_payload(make_app):
    app = make_app()
    file = app.paths.workspace_dir / "example.txt"
    file.write_text("tag")
    rc = context(app)
    await ToolGuard(app).decide(app.tools.get("edit_file"), EDIT, rc, "c")
    [pending] = app.approvals.create(rc.run_id, "main", [PendingCall("c", "edit_file", "tag")])
    app.approvals.decide(pending.id, True, by="owner")
    await call(rc, tool="edit_file", arguments={**EDIT, "replace_all": False})
    assert rc.tool_verify_reason and file.read_text() == "tag"


@pytest.mark.parametrize("unchanged", [True, False])
async def test_command_defaults_can_never_start_a_second_command_on_recovery(make_app, unchanged):
    box = FakeSandbox(ExecResult(0))
    app = app_for(make_app, box=box)
    rc = context(app)
    await record(rc, "shell", {"command": "synthetic"})
    retry = context(app, prior=(rc.run_id,))
    args = {"command": "synthetic" if unchanged else "something else", "timeout_s": None}
    await call(retry, "retry", tool="shell", arguments=args)
    assert box.commands == ["synthetic"]
    assert bool(retry.tool_verify_reason) != unchanged
    assert not app.approvals.pending()


async def test_unclassified_action_is_never_fuzzily_reused_or_automatically_repeated(make_app):
    app, spy = setup(make_app)
    rc = context(app)
    persist(rc, await call(rc))
    retry = context(app, prior=(rc.run_id,))
    assert await call(retry, "next", "draft ") == INTERRUPTED_RESULT
    assert spy.ran() == ["draft"] and retry.tool_verify_reason


async def test_changed_message_priority_latches_before_another_write_or_settlement(make_app):
    app = app_for(make_app)
    rc = context(app)
    await record(rc, "send_message", {"text": "synthetic reminder"})
    assert (
        await call(
            rc,
            "conflict",
            tool="send_message",
            arguments={"text": " synthetic reminder ", "urgency": "urgent"},
        )
        == INTERRUPTED_RESULT
    )
    assert len(app.outbox.recent()) == 1
    result, stop = app.audit.recovery_for(rc, (rc.run_id,))
    assert (result.state, stop.state) == ("recorded", "verify")
    assert await call(rc, "blocked", tool="write_file", arguments=WRITE) == INTERRUPTED_RESULT
    assert not (app.paths.workspace_dir / "example.txt").exists()


async def test_message_defaults_reuse_only_the_previous_queue_receipt(make_app):
    app = app_for(make_app)
    rc = context(app)
    await record(rc, "send_message", {"text": "synthetic reminder"})
    retry = context(app, prior=(rc.run_id,))
    await call(
        retry,
        "second",
        tool="send_message",
        arguments={"text": "synthetic reminder ", "urgency": "normal", "after_sent": []},
    )
    assert not retry.tool_verify_reason
    assert app.audit.outcome_of(retry.run_id, "second") == "reused"
    assert len(app.outbox.recent()) == 1 and not retry.queued_messages


async def test_delay_defaults_do_not_move_the_wakeup_when_the_retry_is_late(make_app, clock):
    app = app_for(make_app)
    args = {"action": "create", "name": "later", "prompt": "remind", "delay_minutes": 60}
    rc = context(app)
    await record(rc, "schedule", args)
    [original] = app.timers.scheduled()
    clock.advance(100)
    retry = context(app, prior=(rc.run_id,))
    await call(
        retry,
        "second",
        tool="schedule",
        arguments={
            **args,
            "name": " later ",
            "session": "own",
            "delay_minutes": 60.0,
        },
    )
    assert not retry.tool_verify_reason and app.timers.scheduled() == [original]
    assert app.audit.outcome_of(retry.run_id, "second") == "reused"
    await call(retry, "different", tool="schedule", arguments={**args, "name": "another"})
    assert len(app.timers.scheduled()) == 2
    assert (
        await call(
            retry, "changed", tool="schedule", arguments={**args, "prompt": "change the plan"}
        )
        == INTERRUPTED_RESULT
    )


async def test_cancel_by_id_and_name_cannot_affect_a_later_timer_with_the_same_name(make_app):
    app = app_for(make_app)
    original = app.timers.add_followup(name="later", prompt="old", due_at=app.clock.now() + 3600)
    rc = context(app)
    await record(rc, "schedule", {"action": "cancel", "name": str(original.id)})
    replacement = app.timers.add_followup(name="later", prompt="new", due_at=app.clock.now() + 7200)
    retry = context(app, prior=(rc.run_id,))
    await call(retry, "again", tool="schedule", arguments={"action": "cancel", "name": "later"})
    assert retry.tool_verify_reason
    assert app.timers.scheduled() == [replacement]


@pytest.mark.parametrize("cut", ["inside", "committed", "missing", "changed"])
async def test_only_a_local_enqueue_can_prove_an_interrupted_message_was_queued(
    make_app, monkeypatch, cut
):
    class Crash(BaseException):
        pass

    app = app_for(make_app)
    rc = context(app)
    args = {"text": "one local queue record"}
    enqueue = app.outbox.enqueue

    def crash(*args, **kwargs):
        if cut == "inside":
            assert enqueue(*args, **kwargs) is not None
        raise Crash

    with monkeypatch.context() as change:
        if cut == "inside":
            change.setattr(app.outbox, "enqueue", crash)
        else:
            change.setattr(app.audit, "finish_call", crash)
        with pytest.raises(Crash):
            await call(rc, tool="send_message", arguments=args)
    assert len(app.outbox.recent()) == int(cut != "inside")
    if cut == "missing":
        app.db.execute("DELETE FROM outbox")
    elif cut == "changed":
        app.db.execute("UPDATE outbox SET urgency = 'urgent'")
    app.close()
    restarted = app_for(make_app)
    restarted.recover()
    retry = context(restarted, prior=(rc.run_id,))
    [evidence] = restarted.audit.recovery_for(retry, retry.recovery_run_ids)
    before = len(restarted.outbox.recent())
    await call(retry, "next", tool="send_message", arguments=args)
    if cut == "inside":
        assert evidence.state == "not_started" and not retry.tool_verify_reason
        assert len(restarted.outbox.recent()) == 1 and len(retry.queued_messages) == 1
    elif cut == "committed":
        assert evidence.state == "recorded" and not retry.tool_verify_reason
        assert len(restarted.outbox.recent()) == 1 and not retry.queued_messages
    else:
        assert evidence.state == "verify" and retry.tool_verify_reason
        assert len(restarted.outbox.recent()) == before and not retry.queued_messages


async def test_file_target_switch_after_claim_never_authorizes_a_different_write(
    make_app, monkeypatch
):
    app = app_for(make_app)
    root = app.paths.workspace_dir
    first, second, link = root / "first", root / "second", root / "link"
    first.write_text("one")
    second.write_text("two")
    link.symlink_to(first)
    rc = context(app)
    check = app.audit.before_call

    def change_target(*args, **kwargs):
        result = check(*args, **kwargs)
        if kwargs.get("claim") and result is None:
            link.unlink()
            link.symlink_to(second)
        return result

    monkeypatch.setattr(app.audit, "before_call", change_target)
    result = await call(rc, tool="write_file", arguments={**WRITE, "path": "link"})
    assert link.resolve() == second.resolve()
    assert (first.read_text(), second.read_text()) == ("one", "two")
    assert result == INTERRUPTED_RESULT and rc.tool_verify_reason == "binding_changed"


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("vault_read", {"path": "wiki/not-here.md"}),
        ("vault_search", {"query": "missing"}),
    ],
)
async def test_known_vault_read_failure_does_not_block_an_independent_write(
    make_app, monkeypatch, tool, arguments
):
    app = app_for(make_app)
    rc = context(app)

    def unavailable(*args, **kwargs):
        raise OSError("synthetic")

    monkeypatch.setattr(app.vault, tool.removeprefix("vault_"), unavailable)
    await call(rc, tool=tool, arguments=arguments)
    assert app.audit.outcome_of(rc.run_id, "c") == "error"
    assert rc.tool_verify_reason is None
    await call(rc, "later", tool="write_file", arguments=WRITE)
    assert (app.paths.workspace_dir / "example.txt").read_text() == "original"


@pytest.mark.parametrize("started", [False, True])
async def test_vault_write_failure_distinguishes_preflight_from_an_interrupted_save(
    make_app, monkeypatch, started
):
    app = app_for(make_app)
    rc = context(app)
    path = "wiki/synthetic.md"
    if started:
        write = app.vault._write_file

        def fail_after_replace(file, text):
            write(file, text)
            raise OSError("interrupted after replace")

        monkeypatch.setattr(app.vault, "_write_file", fail_after_replace)
    await call(
        rc, tool="vault_write", arguments={"path": path, "text": "sample" if started else ""}
    )
    assert app.audit.outcome_of(rc.run_id, "c") == "error"
    found = app.audit.recovery_of(rc, rc.run_id, "c")
    assert found.state == ("verify" if started else "not_started")
    assert bool(rc.tool_verify_reason) == started
    await call(rc, "later", tool="write_file", arguments=WRITE)
    assert (app.paths.workspace_dir / "example.txt").exists() != started


@pytest.mark.parametrize(
    "change", ["none", "rotate", "plan", "step", "payload", "missing", "different"]
)
async def test_proposal_receipt_never_reenters_delegation_or_accepts_a_stale_plan(
    make_app, monkeypatch, change
):
    app = make_app()
    agent_id = create_agent(app)["agent"]["id"]
    rc = agent_context(app)
    args = plan(agent_id)
    first = await call(rc, "save", tool="delegate_agents", arguments=args)
    task_id = json.loads(first)["task_id"]
    assert json.loads(first)["approval_required"]
    if change != "none":
        # An old session result alone must never rescue a withdrawn proposal.
        app.sessions.append(
            "main",
            [
                {
                    "type": "function_call",
                    "name": "delegate_agents",
                    "call_id": "save",
                    "arguments": json.dumps(args),
                },
                {"type": "function_call_output", "call_id": "save", "output": first},
            ],
            run_id=rc.run_id,
        )
    if change == "rotate":
        app.orchestration.rotate_agent_token(agent_id, "owner")
    elif change == "plan":
        app.db.execute("UPDATE orchestration_tasks SET plan_hash='different'")
    elif change == "step":
        app.db.execute("UPDATE orchestration_steps SET prompt='replacement'")
    elif change == "payload":
        app.db.execute(
            """UPDATE kv SET value=json_set(value,'$.payload_hash','different')
               WHERE key GLOB 'agent_delegate:*'"""
        )
    elif change == "missing":
        with app.db.tx():
            app.db.execute("DELETE FROM orchestration_events WHERE task_id=?", (task_id,))
            app.db.execute("DELETE FROM orchestration_steps WHERE task_id=?", (task_id,))
            app.db.execute("DELETE FROM orchestration_tasks WHERE id=?", (task_id,))
    elif change == "different":
        args["title"] = "another plan"

    def unexpected(*args, **kwargs):
        pytest.fail("Receipt lookup must not write to the controller or re-adopt a thread")

    monkeypatch.setattr(app.orchestration, "create_task", unexpected)
    monkeypatch.setattr(app.orchestration, "get_task", unexpected)
    if app.threads:
        monkeypatch.setattr(app.threads, "adopt", unexpected)
    second = await call(rc, "retry", tool="delegate_agents", arguments=args)
    if change == "none":
        assert second == first and not rc.tool_verify_reason
        assert app.audit.outcome_of(rc.run_id, "retry") == "reused"
    else:
        assert second == INTERRUPTED_RESULT and rc.tool_verify_reason
    assert app.db.scalar("SELECT count(*) FROM orchestration_tasks") == int(change != "missing")
    assert app.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0


async def test_proposal_reference_does_not_cross_a_space_or_a_revocation(make_app):
    root = make_app()
    shared, actor = shared_member(root)
    agent_id = create_agent(shared, actor)["agent"]["id"]
    rc = agent_context(shared, actor)
    args = plan(agent_id)
    await call(rc, tool="delegate_agents", arguments=args)
    ref = shared.audit.recovery_of(rc, rc.run_id, "c").receipt_ref
    assert ref
    from personal_agent.tools.agents import delegate_receipt

    assert delegate_receipt(agent_context(root), ref) is None
    root.identities.revoke_member("owner", shared.space_id, actor)
    from personal_agent.collaboration.models import AccessDenied

    with pytest.raises(AccessDenied):
        await call(rc, "again", tool="delegate_agents", arguments=args)
    assert shared.db.scalar("SELECT count(*) FROM orchestration_tasks") == 1
    assert shared.db.scalar("SELECT count(*) FROM orchestration_attempts") == 0
