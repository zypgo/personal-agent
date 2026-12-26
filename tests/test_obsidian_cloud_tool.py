"""A scripted agent must earn a fresh owner approval for every remote read."""

from __future__ import annotations

import json

import pytest
from agents.testing import ScriptedModel, assistant_message, function_call
from agents.tool_context import ToolContext

from helpers import owner_message
from personal_agent.config import Config
from personal_agent.core.events import Trust
from personal_agent.harness.runctx import Origin, RunContext
from personal_agent.obsidian.cloud_tool import NAME
from personal_agent.obsidian.remote import RemoteVault
from personal_agent.tools.base import DREAM, FULL, SCHEDULED, UNTRUSTED
from personal_agent.tools.guard import ToolGuard
from tooling import drain, outputs

DESTINATION = "https://vault.example.test"
TOKEN = "test-only-obsidian-value"
REQUEST = {"action": "read", "path": "Review.md"}


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_URL", DESTINATION)
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_TOKEN", TOKEN)
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_FOLDER", "SharedOnly")
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_AGENT", "ask")
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_WRITE", "ask")
    calls = []

    async def read(self, action, *, guard, **kwargs):
        assert guard()
        calls.append((action, kwargs["path"]))
        return {"text": "Synthetic result", "rev": "private-version", "writable": True}

    async def reject(*args, **kwargs):
        pytest.fail("the agent cannot write to remote notes")

    monkeypatch.setattr(RemoteVault, "query", read)
    monkeypatch.setattr(RemoteVault, "write", reject)
    return calls


def turn():
    return [function_call(NAME, REQUEST, call_id="r1")]


async def start(app):
    app.inbox.add(owner_message("Read the remote Review note."))
    [result] = await drain(app)
    return result.outcome


def context(app, *, profile=FULL, interactive=True):
    run = app.runs.start(
        session_key="main", trigger="test", profile=profile, model="offline", event_ids=[]
    )
    return RunContext(app, run, "main", profile, Origin("web", interactive=interactive))


@pytest.mark.parametrize("opt", [None, "", "on", "auto", "true"])
def test_no_tool_without_exact_opt_in(make_app, monkeypatch, connection, opt):
    if opt is None:
        monkeypatch.delenv("PA_OBSIDIAN_REMOTE_AGENT")
    else:
        monkeypatch.setenv("PA_OBSIDIAN_REMOTE_AGENT", opt)
    app = make_app()
    assert app.tools.get(NAME) is None
    assert app.tools.get("vault_read") is not None
    assert not connection


def test_incomplete_connection_cannot_register(make_app, monkeypatch, connection):
    monkeypatch.delenv("PA_OBSIDIAN_REMOTE_TOKEN")
    assert make_app().tools.get(NAME) is None
    assert not connection


def test_no_project_or_background_access(make_app, connection):
    app = make_app()
    tool = app.tools.get(NAME)
    assert tool and tool.profiles == {FULL}
    assert tool.floor_of(context(app), REQUEST) is None
    for profile in (UNTRUSTED, SCHEDULED, DREAM):
        assert not ToolGuard(app).offered(tool, profile)
        assert tool.floor_of(context(app, profile=profile), REQUEST)
    assert tool.floor_of(context(app, interactive=False), REQUEST)
    rc = context(app)
    rc.trust = Trust.UNTRUSTED
    assert tool.floor_of(rc, REQUEST)
    rc.trust = Trust.OWNER
    rc.principal_version += 1
    assert tool.floor_of(rc, REQUEST)
    rc = context(app)
    rc.principal_id = "someone-else"
    assert tool.floor_of(rc, REQUEST)
    project = app.identities.create_project("owner", "Test project")
    child = app.collaboration.get(project.id)
    assert child.tools.get(NAME) is None and tool.unavailable(child)
    assert tool.floor_of(context(child), REQUEST)
    assert not connection


@pytest.mark.parametrize("mode", ["supervised", "auto", "autonomous", "read_only"])
async def test_owner_approval_even_when_all_tool_calls_are_allowed(make_app, connection, mode):
    cfg = Config.model_validate({"policy": {"mode": mode, "allow": ["*"]}})
    model = ScriptedModel([turn(), [assistant_message("Reviewed.")]])
    app = make_app(model, config=cfg)
    result = await start(app)
    assert result.status == "awaiting_approval"
    assert not connection and not cfg.policy.always_ask
    [approval] = app.approvals.pending()
    assert approval.tool == NAME and "Review.md" in approval.summary and "模型" in approval.summary
    [entry] = app.audit.recent()
    assert (entry.verdict, entry.layer) == ("ask", "always_ask")
    assert app.approvals.decide(approval.id, True, by="owner").resume_queued
    [continued] = await drain(app)
    assert continued.outcome.status == "completed"
    assert connection == [("read", "Review.md")]
    assert app.runs.get(result.run_id).tainted
    output = outputs(app)["r1"]
    assert "Synthetic result" in output and "private-version" not in output
    assert "writable" not in output
    visible = str((approval.summary, entry, output, model.calls[0].system_instructions))
    for secret in (TOKEN, DESTINATION, "SharedOnly"):
        assert secret not in visible


async def test_owner_denial_keeps_connection_idle(make_app, connection):
    app = make_app(ScriptedModel([turn(), [assistant_message("Declined.")]]))
    await start(app)
    [request] = app.approvals.pending()
    app.approvals.decide(request.id, False, by="owner")
    await drain(app)
    assert not connection


async def test_deny_rule_still_wins(make_app, connection):
    cfg = Config.model_validate({"policy": {"deny": [f"{NAME}:Review.md"]}})
    app = make_app(ScriptedModel([turn(), [assistant_message("Forbidden.")]]), config=cfg)
    assert (await start(app)).status == "completed"
    assert not app.approvals.pending() and not connection
    assert app.audit.recent()[0].verdict == "deny"


@pytest.mark.parametrize(
    "args",
    [
        {"action": "read", "path": "Review.md", "source": "local"},
        {"action": "read", "path": "../Other.md"},
        {"action": "list", "url": "https://other.example.test"},
        {"action": "append", "path": "Review.md", "text": "no"},
        {"action": "create", "path": "Review.md", "text": "no"},
        {"action": "search", "query": TOKEN},
        {"action": "search", "query": "x\napprove"},
        {"action": "search", "query": "x", "limit": True},
        {"action": "list", "offset": -1},
        {"action": "list", "offset": 5001},
        {"action": "check", "path": "Sub"},
    ],
)
def test_unsupported_inputs_are_blocked_before_approval(make_app, connection, args):
    app = make_app()
    tool = app.tools.get(NAME)
    assert tool.floor_of(context(app), args) and not connection


@pytest.mark.parametrize("change", ["FOLDER", "TOKEN", "URL", "AGENT", "WRITE"])
async def test_changed_source_or_opt_out_invalidates_pending_call(
    make_app, connection, monkeypatch, change
):
    app = make_app(ScriptedModel([turn(), [assistant_message("Stopped.")]]))
    await start(app)
    [request] = app.approvals.pending()
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_" + change, "different")
    assert app.tools.get(NAME).unavailable(app)
    app.approvals.decide(request.id, True, by="owner")
    await drain(app)
    assert not connection


async def test_tool_cannot_run_directly_or_reuse_a_finished_approval(make_app, connection):
    app = make_app(ScriptedModel([turn(), [assistant_message("Reviewed.")]]))
    first = await start(app)
    [approval] = app.approvals.pending()
    tool = app.tools.get(NAME).tool
    rc = RunContext(app, first.run_id, "main", FULL, Origin("cli"))
    raw = json.dumps(REQUEST)
    wrapper = ToolContext(context=rc, tool_name=NAME, tool_call_id="r1", tool_arguments=raw)
    assert (await tool.on_invoke_tool(wrapper, raw)).error
    app.approvals.decide(approval.id, True, by="owner")
    assert (await tool.on_invoke_tool(wrapper, raw)).error
    await drain(app)
    assert (await tool.on_invoke_tool(wrapper, raw)).error
    assert connection == [("read", "Review.md")]


async def test_each_call_asks_even_in_the_same_conversation(make_app, connection):
    app = make_app(
        ScriptedModel(
            [
                turn(),
                [function_call(NAME, {"action": "list"}, call_id="r2")],
                [assistant_message("Done.")],
            ]
        )
    )
    await start(app)
    [read] = app.approvals.pending()
    app.approvals.decide(read.id, True, by="owner")
    await drain(app)
    [listing] = app.approvals.pending()
    assert listing.id != read.id and connection == [("read", "Review.md")]
    app.approvals.decide(listing.id, False, by="owner")
    await drain(app)
    assert len(connection) == 1


async def test_revocation_while_reading_drops_result(monkeypatch, make_app, connection):
    app = make_app(ScriptedModel([turn(), [assistant_message("Unavailable.")]]))

    async def late(self, action, *, guard, **params):
        assert guard()
        monkeypatch.delenv("PA_OBSIDIAN_REMOTE_AGENT")
        assert not guard()
        return {"text": "late-private-content"}

    monkeypatch.setattr(RemoteVault, "query", late)
    await start(app)
    [request] = app.approvals.pending()
    app.approvals.decide(request.id, True, by="owner")
    await drain(app)
    assert "late-private-content" not in outputs(app)["r1"]
    assert "late-private-content" not in str(app.audit.recent())


async def test_no_configured_secret_survives_unknown_failures(
    monkeypatch, make_app, connection, caplog
):
    app = make_app(ScriptedModel([turn(), [assistant_message("Unavailable.")]]))

    async def broken(self, action, **params):
        raise RuntimeError(DESTINATION + " " + TOKEN)

    monkeypatch.setattr(RemoteVault, "query", broken)
    await start(app)
    [request] = app.approvals.pending()
    app.approvals.decide(request.id, True, by="owner")
    await drain(app)
    visible = str((caplog.text, outputs(app), app.audit.recent(), app.outbox.recent()))
    assert TOKEN not in visible and DESTINATION not in visible
    assert app.audit.recent()[0].outcome == "error"


async def test_same_clock_restart_cannot_apply_old_approval_to_new_share(
    make_app, connection, monkeypatch
):
    app = make_app(ScriptedModel([turn()]))
    await start(app)
    [request] = app.approvals.pending()
    monkeypatch.setenv("PA_OBSIDIAN_REMOTE_FOLDER", "ChangedFolder")
    replacement = make_app(ScriptedModel([[assistant_message("Request again.")]]))
    assert request.created_at == replacement.clock.now()
    assert replacement.approvals.decide(request.id, True, by="owner").resume_queued
    await drain(replacement)
    assert not connection


@pytest.mark.parametrize("changed", ["path", "session", "membership", "principal", "expired"])
async def test_approved_read_is_bound_to_target_session_and_live_owner(
    make_app, connection, monkeypatch, changed
):
    app = make_app(ScriptedModel([turn()]))
    await start(app)
    [request] = app.approvals.pending()
    assert app.approvals.decide(request.id, True, by="owner").resume_queued
    app.audit.set_outcome(request.run_id, request.call_id, "running")
    session = request.session_key + "-other" if changed == "session" else request.session_key
    rc = RunContext(app, request.run_id, session, FULL, Origin("web"))
    raw = json.dumps({**REQUEST, "path": "Other.md"} if changed == "path" else REQUEST)
    wrapper = ToolContext(
        context=rc, tool_name=NAME, tool_call_id=request.call_id, tool_arguments=raw
    )
    checks = []

    async def late(self, action, *, guard, **params):
        checks.append(guard())
        if changed == "principal":
            app.db.execute("UPDATE principals SET authz_version=authz_version+1 WHERE id='owner'")
        elif changed == "membership":
            app.db.execute("UPDATE memberships SET version=version+1 WHERE principal_id='owner'")
        elif changed == "expired":
            app.db.execute(
                "UPDATE approvals SET expires_at=? WHERE id=?", (app.clock.now(), request.id)
            )
        checks.append(guard())
        return {"text": "late-private-content"}

    monkeypatch.setattr(RemoteVault, "query", late)
    result = await app.tools.get(NAME).tool.on_invoke_tool(wrapper, raw)
    assert result.error and "late-private-content" not in result
    assert checks == ([] if changed in ("session", "path") else [True, False])
