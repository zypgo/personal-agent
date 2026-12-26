"""Owner CLI boundaries with the real app and in-process MCP peers. No network or child processes.

用真实应用和进程内对端检查本人命令行边界，不联网或创建子进程。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import replace

import pytest
import typer
from mcp.client.auth import OAuthFlowError
from mcp.types import (
    ListPromptsResult,
    ListResourcesResult,
    ListResourceTemplatesResult,
    Prompt,
    PromptArgument,
    Resource,
    ResourceTemplate,
)

from helpers import invoke
from mcp_fakes import FakeServer, factory_for, tool
from personal_agent.config import Config, load_config
from personal_agent.logs import OWN_LOG
from personal_agent.plugins.mcp import ServerReport
from personal_agent.plugins.mcp_conn import CompletionPage, ServerFacts
from personal_agent.plugins.mcp_pins import definition_of, digest_of
from personal_agent.plugins.mcp_skills import SkillItem, SkillPage, SkillPreview
from personal_agent.plugins.mcp_wire import check_current


@pytest.fixture
def cli(make_app, use_app):
    def connect(peer, **options):
        server = {"name": "fake", "command": "unused", **options}
        config = Config.model_validate({"mcp": {"servers": [server]}})
        factory, _ = factory_for(peer)
        return use_app(make_app(config=config, mcp_factory=factory))

    return connect


def peer(**features):
    return FakeServer(facts=ServerFacts(protocol="2026-07-28", name="fake", **features))


def flat(result):
    return " ".join(result.output.split())


def test_each_list_follows_its_own_empty_first_page_without_exposing_cursors(cli):
    server = peer(resources=True)
    seen = []

    async def resources(cursor=None):
        seen.append(("resources", cursor))
        if cursor is None:
            return ListResourcesResult(resources=[], next_cursor="private-first")
        assert cursor == "private-first"
        return ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])

    async def templates(cursor=None):
        seen.append(("templates", cursor))
        if cursor is None:
            return ListResourceTemplatesResult(resource_templates=[], next_cursor="private-other")
        assert cursor == "private-other"
        return ListResourceTemplatesResult(
            resource_templates=[ResourceTemplate(name="item", uri_template="note://item/{id}")]
        )

    server.list_resources = resources
    server.list_resource_templates = templates
    cli(server)
    result = invoke("mcp", "resources", "fake")
    assert result.exit_code == 0, result.output
    assert "note://item/one" in result.output and "note://item/{id}" in result.output
    assert "private-" not in result.output
    assert ("resources", "private-first") in seen and ("templates", "private-other") in seen
    assert server.connects == server.cleanups == 1


def test_template_only_trust_is_separate_from_tools_and_revoke_does_not_connect(cli):
    server = peer(resources=True)
    server.templates = ListResourceTemplatesResult(
        resource_templates=[ResourceTemplate(name="item", uri_template="note://item/{id}")]
    )
    agent = cli(server)
    tools = invoke("mcp", "trust", "fake", "--yes")
    assert tools.exit_code == 1
    assert "pa mcp trust fake --catalog" in flat(tools) and "auto" not in flat(tools)
    assert agent.mcp.catalog_revision("fake") is None
    denied = invoke("mcp", "trust", "fake", "--catalog", input="n\n")
    assert denied.exit_code == 1 and agent.mcp.catalog_revision("fake") is None
    result = invoke("mcp", "trust", "fake", "--catalog", input="y\n")
    assert result.exit_code == 0, result.output
    assert "templates" in flat(result) and "resources" not in flat(result)
    assert agent.mcp.pins.count("fake") == 0
    rev = agent.mcp.catalog_revision("fake")
    assert rev
    count = server.connects
    assert invoke("mcp", "revoke-catalog", "fake", input="n\n").exit_code == 1
    assert agent.mcp.catalog_revision("fake") == rev
    assert invoke("mcp", "revoke-catalog", "fake", input="y\n").exit_code == 0
    assert agent.mcp.catalog_revision("fake") != rev
    assert server.connects == server.cleanups == count


def test_a_failed_catalog_is_distinct_from_empty_and_stderr_is_private(cli):
    server = peer(resources=True, prompts=True)

    async def broken(cursor=None):
        raise ValueError("private-diagnostic")

    server.list_prompts = broken
    cli(server)
    result = invoke("mcp", "info", "fake")
    out = flat(result)
    assert result.exit_code == 0 and "resources declared, nothing there" in out
    assert "templates declared, nothing there" in out and "prompts check failed" in out
    assert "private-diagnostic" not in out
    failed = invoke("mcp", "prompts", "fake")
    assert failed.exit_code == 1 and "private-diagnostic" not in failed.output
    assert "no prompt" not in failed.output


def test_missing_or_invalid_completion_arguments_never_connect(cli):
    server = peer(resources=True, completions=True)
    cli(server)
    for args in (("template", "note://{id}", "id"), ("resource", "note://{id}", "id", "")):
        result = invoke("mcp", "complete", "fake", *args)
        assert result.exit_code == 2
        assert "No such command" not in result.output
    assert server.connects == 0


def test_inactive_or_non_root_owner_gets_no_mcp_inspection(cli):
    server = peer(resources=True)
    agent = cli(server)
    agent.space_id = "project-other"
    result = invoke("mcp", "resources", "fake")
    assert result.exit_code == 1 and server.connects == 0
    assert "owner" in result.output.lower()


def test_fixed_protocol_is_unknown_instead_of_empty(cli):
    server = peer(capabilities_known=False)
    cli(server)
    result = invoke("mcp", "info", "fake")
    assert result.exit_code == 0, result.output
    for name in ("resources", "templates", "prompts", "completions", "tools"):
        assert f"{name} unknown" in flat(result)
    assert "nothing there" not in result.output and server.listings == 0


def test_template_only_can_be_listed_without_exposing_a_failed_resources_request(cli):
    server = peer(resources=True)
    server.templates = ListResourceTemplatesResult(
        resource_templates=[ResourceTemplate(name="item", uri_template="note://item/{id}")]
    )

    async def broken(cursor=None):
        raise ValueError("private-diagnostic")

    server.list_resources = broken
    cli(server)
    result = invoke("mcp", "templates", "fake")
    assert result.exit_code == 0 and "note://item/{id}" in result.output
    assert "private-diagnostic" not in result.output


@pytest.mark.parametrize(
    ("hits", "checked", "failed"),
    [
        (("resources",), (), ()),
        (("resources",), ("resources",), ("resources",)),
        (("resources", "resources"), ("resources",), ()),
        (("other",), ("other",), ()),
        (("prompts",), ("prompts",), ()),
    ],
)
def test_no_confirmation_for_inconsistent_or_undeclared_evidence(
    cli, monkeypatch, hits, checked, failed
):
    server = peer(resources=True)
    agent = cli(server)

    async def inspect(*args, **kwargs):
        return ServerReport(
            name="fake",
            status="connected",
            transport="stdio",
            tools=[],
            error="",
            facts=server.facts,
            catalog_kinds=hits,
            catalog_checked=checked,
            catalog_failed=failed,
        )

    monkeypatch.setattr(agent.mcp, "inspect", inspect)
    monkeypatch.setattr(agent.mcp, "pin_catalog", lambda *_: pytest.fail("unverified pin"))
    monkeypatch.setattr(typer, "confirm", lambda *a, **k: pytest.fail("ambiguous confirmation"))
    result = invoke("mcp", "trust", "fake", "--catalog")
    assert result.exit_code == 1 and "inconsistent" in result.output


def test_earlier_catalog_revision_cannot_be_replaced_by_a_later_one(cli, monkeypatch):
    server = peer(resources=True)
    agent = cli(server)
    checks = []

    def revision(name):
        checks.append(name)
        return "reviewed" if len(checks) == 1 else "later"

    attempts = []

    def forget(name, *, expected_revision):
        attempts.append((name, expected_revision))
        return False

    monkeypatch.setattr(agent.mcp, "catalog_revision", revision)
    monkeypatch.setattr(agent.mcp, "forget_catalog", forget)
    result = invoke("mcp", "revoke-catalog", "fake", input="y\n")
    assert result.exit_code == 1 and "changed" in result.output
    assert checks == ["fake"] and attempts == [("fake", "reviewed")] and server.connects == 0


@pytest.mark.parametrize("over_limit", [False, True])
def test_templates_only_review_never_grants_failed_or_empty_domains(cli, over_limit):
    server = peer(resources=True, prompts=True)
    calls = []

    async def resources(cursor=None):
        calls.append(cursor)
        return ListResourcesResult(
            resources=[], next_cursor="only-more" if cursor is None else None
        )

    attempts = []

    async def broken(cursor=None):
        attempts.append(cursor)
        if over_limit:
            return ListPromptsResult(prompts=[], next_cursor=f"private-{len(attempts)}")
        raise TimeoutError("private-timeout")

    server.list_resources = resources
    server.list_prompts = broken
    server.templates = ListResourceTemplatesResult(
        resource_templates=[ResourceTemplate(name="item", uri_template="note://item/{id}")]
    )
    agent = cli(server)
    result = invoke("mcp", "trust", "fake", "--catalog", input="yes\n")
    assert result.exit_code == 0, result.output
    assert calls == [None, "only-more"] and server.connects == server.cleanups == 1
    assert len(attempts) == (20 if over_limit else 1)
    assert "private-" not in result.output
    assert agent.mcp.summaries()[0].catalog_grants == ("templates",)
    out = flat(invoke("mcp", "list"))
    assert "read-only templates" in out and "private-timeout" not in out
    assert server.connects == 1


@pytest.mark.parametrize(
    ("kind", "target"), [("template", "note://item/{id}"), ("prompt", "label")]
)
def test_explicit_empty_prefix_sends_once_and_keeps_more_without_followup(cli, kind, target):
    server = peer(resources=True, prompts=True, completions=True)
    server.templates = ListResourceTemplatesResult(
        resource_templates=[ResourceTemplate(name="item", uri_template="note://item/{id}")]
    )
    server.prompt_list = ListPromptsResult(
        prompts=[Prompt(name="label", arguments=[PromptArgument(name="id")])]
    )
    calls = []

    async def complete(*args, **kwargs):
        calls.append((args, kwargs))
        return CompletionPage(("[red]only[/red]\x1b\u202e",), True)

    async def must_not_run(*args, **kwargs):
        pytest.fail("completion must not read or execute suggestions")

    server.complete = complete
    server.get_prompt = server.read_resource = must_not_run
    cli(server)
    result = invoke("mcp", "complete", "fake", kind, target, "id", "")
    assert result.exit_code == 0, result.output
    assert calls == [((kind, target, "id", ""), {})]
    assert result.output.count("[red]only[/red]") == 1 and "More suggestions" in result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output
    assert server.connects == server.cleanups == 1


@pytest.mark.parametrize("param", ["private-value", "=private-value", "bad=private-value"])
def test_bad_or_undeclared_prompt_argument_is_not_sent_or_echoed(cli, param):
    server = peer(prompts=True)
    server.prompt_list = ListPromptsResult(prompts=[Prompt(name="label")])

    async def denied(*args, **kwargs):
        pytest.fail("unlisted argument reached get_prompt")

    server.get_prompt = denied
    cli(server)
    result = invoke("mcp", "prompt", "fake", "label", "--arg", param)
    assert result.exit_code == (1 if param.startswith("bad") else 2)
    assert "private-value" not in result.output


def test_completion_of_an_unlisted_argument_stops_before_sending_the_prefix(cli):
    server = peer(prompts=True, completions=True)
    server.prompt_list = ListPromptsResult(prompts=[Prompt(name="label")])

    async def denied(*args, **kwargs):
        pytest.fail("unlisted parameter reached completion")

    server.complete = denied
    cli(server)
    result = invoke("mcp", "complete", "fake", "prompt", "label", "nope", "private-prefix")
    assert result.exit_code == 1 and "private-prefix" not in result.output
    assert "invalid" in result.output


def test_declining_or_revoking_while_confirming_has_no_grant(cli, monkeypatch):
    server = peer(resources=True)
    server.resources = ListResourcesResult(resources=[Resource(name="item", uri="note://a")])
    agent = cli(server)

    def revoke(*args, **kwargs):
        agent.db.execute(
            "UPDATE principals SET authz_version = authz_version + 1 WHERE id = 'owner'"
        )
        return True

    monkeypatch.setattr(typer, "confirm", revoke)
    result = invoke("mcp", "trust", "fake", "--catalog")
    assert result.exit_code == 1 and "changed" in result.output
    assert agent.mcp.catalog_revision("fake") is None


SKILL = "io.modelcontextprotocol/skills"
DOC = "---\nname: demo\ndescription: sample\n---\n[red]external[/red]\x1b\u202e"
ITEM = SkillItem(
    "demo",
    "notes://private-skill-id/SKILL.md",
    "[bold]about[/bold]\x07",
    len(DOC.encode()),
    "sha256:" + hashlib.sha256(DOC.encode()).hexdigest(),
)


def skills_peer(*pages, altered=False, resources=True):
    server = peer(resources=resources, extensions=(SKILL,), client_extensions=(SKILL,))
    calls = []

    async def listing(cursor=None):
        calls.append(("list", cursor))
        index = int(cursor) if cursor is not None else 0
        after = str(index + 1) if index + 1 < len(pages) else None
        return SkillPage(tuple(pages[index]), after)

    async def preview(uri):
        calls.append(("preview", uri))
        text = DOC if not altered else DOC.replace("external", "tampered")
        return SkillPreview(ITEM.name, text, ITEM.size, ITEM.digest)

    server.list_skills = listing
    server.preview_skill = preview
    return server, calls


def test_skills_without_resources_never_allow_discovery(cli):
    server, calls = skills_peer([ITEM], resources=False)
    agent = cli(server, skills=True)
    assert invoke("mcp", "skills", "fake").exit_code == 1
    assert not calls and agent.mcp.catalog_revision("fake") is None


def test_enabled_skill_review_does_not_probe_skills_during_info(cli):
    server, calls = skills_peer([ITEM])
    cli(server, skills=True)
    result = invoke("mcp", "info", "fake")
    assert result.exit_code == 0 and "on request in the CLI" in flat(result)
    assert server.handlers.skills is False and calls == []


def test_discovery_is_opt_in_and_never_part_of_ordinary_info(cli):
    server, calls = skills_peer([ITEM])
    cli(server)
    off = invoke("mcp", "skills", "fake")
    assert off.exit_code == 1 and "off" in off.output and server.connects == 0
    assert invoke("mcp", "info", "fake").exit_code == 0
    assert server.handlers.skills is False and calls == []


def test_skill_option_for_add_is_explicit_and_does_not_change_tool_trust(cli):
    server, calls = skills_peer([ITEM])
    agent = cli(server)
    result = invoke("mcp", "add", "review", "--skills", "--", "unused")
    assert result.exit_code == 0, result.output
    [conf] = load_config(agent.paths).mcp.servers
    assert conf.skills and conf.pin == "ask" and not calls and server.connects == 0


def test_skill_list_is_metadata_only_and_review_is_on_one_confirmed_connection(cli):
    server, calls = skills_peer([], [ITEM])
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    agent = cli(server, skills=True)
    result = invoke("mcp", "skills", "fake")
    assert result.exit_code == 0 and "[bold]about[/bold]" in result.output
    assert ITEM.digest in result.output and "private-skill-id" not in result.output
    assert "\x07" not in result.output and "external" not in result.output
    assert calls == [("list", None), ("list", "1")]
    calls.clear()
    result = invoke("mcp", "skill", "fake", ITEM.name, input="n\n")
    assert result.exit_code == 1 and "Nothing was downloaded" in result.output
    assert calls == [("list", None), ("list", "1")]
    calls.clear()
    result = invoke("mcp", "skill", "fake", ITEM.name, input="y\n")
    assert result.exit_code == 0, result.output
    assert calls == [("list", None), ("list", "1"), ("preview", ITEM.uri)]
    assert server.connects == server.cleanups == 3
    assert agent.mcp.catalog_revision("fake") is None and not agent.mcp.pins.count("fake")
    assert "[red]external[/red]" in result.output and "private-skill-id" not in result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output


@pytest.mark.parametrize(
    "pages",
    [
        [[ITEM], [replace(ITEM, uri="notes://different/SKILL.md")]],
        [[ITEM], [replace(ITEM, name="de\u200bmo", uri="notes://different/SKILL.md")]],
        [[ITEM], [replace(ITEM, name="another")]],
        [
            [ITEM],
            [
                replace(ITEM, name="other", uri="notes://a/SKILL.md"),
                replace(ITEM, name="OTHER", uri="notes://b/SKILL.md"),
            ],
        ],
        [[replace(ITEM, size=None, digest=None)]],
        [[replace(ITEM, size=65_537)]],
        [[replace(ITEM, digest="private-untrusted-digest")]],
        [[ITEM] * 61],
        [[ITEM]] + [[]] * 20,
    ],
)
def test_ambiguous_dynamic_or_truncated_skills_cannot_be_confirmed(cli, pages, monkeypatch):
    server, calls = skills_peer(*pages)
    cli(server, skills=True)
    monkeypatch.setattr(typer, "confirm", lambda *a, **k: pytest.fail("cannot confirm"))
    result = invoke("mcp", "skill", "fake", ITEM.name)
    assert result.exit_code == 1
    assert calls and all(action == "list" for action, _ in calls) and len(calls) <= 20
    assert "private-" not in result.output and "external" not in result.output


def test_skill_uri_is_never_an_alternative_name(cli):
    server, calls = skills_peer([ITEM])
    cli(server, skills=True)
    result = invoke("mcp", "skill", "fake", ITEM.uri, input="y\n")
    assert result.exit_code == 1 and "private-skill-id" not in result.output
    assert calls == [("list", None)]


def test_skill_return_with_unchanged_metadata_and_altered_text_is_never_rendered(cli):
    server, calls = skills_peer([ITEM], altered=True)
    cli(server, skills=True)
    result = invoke("mcp", "skill", "fake", ITEM.name, input="y\n")
    assert result.exit_code == 1 and "tampered" not in result.output
    assert calls == [("list", None), ("preview", ITEM.uri)]


def test_owner_version_change_while_confirming_cannot_read_the_skill(cli, monkeypatch):
    server, calls = skills_peer([ITEM])
    agent = cli(server, skills=True)

    def change(*args, **kwargs):
        agent.db.execute(
            "UPDATE principals SET authz_version = authz_version + 1 WHERE id = 'owner'"
        )
        return True

    monkeypatch.setattr(typer, "confirm", change)
    result = invoke("mcp", "skill", "fake", ITEM.name)
    assert result.exit_code == 1 and "changed" in result.output
    assert calls == [("list", None)]


PRIVATE = "https://diagnostic.invalid/private-reason?input=private-argument"
STDERR = "private-process-stderr"


@pytest.mark.parametrize("stage", ["connect", "call", "close"])
def test_failed_operations_keep_diagnostics_out_of_the_terminal_and_app_log(cli, stage):
    server = peer(resources=True)
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    agent = cli(server)
    log = logging.getLogger("personal_agent.plugins.mcp")
    cli_log = agent.paths.logs_dir / OWN_LOG
    assert invoke("mcp", "list").exit_code == 0
    # Check the logger actually reached the file we inspect. A disabled capture cannot pass.
    # 先证明日志能送达检查的文件，避免停用捕获后出现假通过。
    log.warning("cli-log-positive-control")
    agent.mcp.log_path("fake").write_text(STDERR)

    async def broken(*args, **kwargs):
        raise ValueError(PRIVATE)

    if stage == "connect":
        server.connect_error = ConnectionRefusedError(PRIVATE)
    elif stage == "call":
        server.read_resource = broken
    else:
        server.aclose = broken
    result = (
        invoke("mcp", "read", "fake", "note://item/one")
        if stage == "call"
        else invoke("mcp", "info", "fake")
    )
    logs = cli_log.read_text()
    assert "cli-log-positive-control" in logs
    if stage == "close":
        assert "close" in logs.lower()
    else:
        assert result.exit_code == 1 and "Could not use fake" in result.output
        assert "configuration" in result.output or "unavailable" in result.output
    for marker in ("diagnostic.invalid", "private-reason", "private-argument", STDERR):
        assert marker not in result.output and marker not in logs


def test_untrusted_report_error_and_stderr_cannot_be_printed(cli, monkeypatch):
    agent = cli(peer())

    async def inspect(*args, **kwargs):
        return ServerReport(
            name="fake",
            status="failed",
            transport="stdio",
            tools=[],
            error=PRIVATE,
            log_tail=STDERR,
            needs_login=True,
        )

    monkeypatch.setattr(agent.mcp, "inspect", inspect)
    result = invoke("mcp", "info", "fake")
    assert result.exit_code == 1 and "pa mcp login fake" in result.output
    assert STDERR not in result.output and "diagnostic.invalid" not in result.output


@pytest.mark.parametrize(
    ("reason", "hint"),
    [
        ("the provider refused: ", "The provider refused sign-in"),
        ("port 33418 is not free ", "port 33418 is not free"),
        ("", "Check the sign-in configuration"),
    ],
)
def test_login_problems_give_local_guidance_without_echoing_the_provider(
    monkeypatch, make_app, use_app, reason, hint
):
    config = Config.model_validate(
        {
            "mcp": {
                "oauth_port": 33418,
                "servers": [
                    {
                        "name": "fake",
                        "transport": "http",
                        "url": "https://service.invalid/mcp",
                        "auth": "oauth",
                    }
                ],
            }
        }
    )
    agent = use_app(make_app(config=config))
    attempts = []

    async def login(*args, **kwargs):
        attempts.append(args)
        raise OAuthFlowError(reason + PRIVATE)

    monkeypatch.setattr(agent.mcp, "login", login)
    result = invoke("mcp", "login", "fake", "--no-browser")
    assert result.exit_code == 1 and hint in result.output, result.output
    assert attempts == [("fake",)] and not agent.mcp.signed_in("fake")
    assert "private-" not in result.output and "diagnostic.invalid" not in result.output
    assert not agent.mcp.auth_file("fake").exists()


def test_first_tool_review_does_not_silently_grant_new_catalog_kinds(cli):
    server = peer(tools=True, resources=True, prompts=True)
    server.tools = [tool("find", "Find a note.")]
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    agent = cli(server)
    result = invoke("mcp", "trust", "fake", "--yes")
    assert result.exit_code == 0 and agent.mcp.pins.count("fake") == 1
    assert agent.mcp.summaries()[0].catalog_grants == ()
    assert agent.mcp.catalog_revision("fake") is None
    result = invoke("mcp", "trust", "fake", "--catalog", input="y\n")
    assert result.exit_code == 0 and agent.mcp.summaries()[0].catalog_grants == ("resources",)
    assert invoke("mcp", "revoke-catalog", "fake", "--yes").exit_code == 0
    server.tools = [tool("find", "Find a public note.")]
    assert invoke("mcp", "trust", "fake", "--yes").exit_code == 0
    assert agent.mcp.summaries()[0].catalog_grants == () and agent.mcp.pins.count("fake") == 1


def test_unbound_older_tool_review_needs_fresh_owner_evidence(cli):
    server = peer(resources=True, tools=True)
    server.tools = [tool("list", "List notes.")]
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    agent = cli(server, pin="auto")
    definition = definition_of(server.tools[0])
    agent.db.execute(
        "INSERT INTO mcp_pins(server,tool,digest,definition,pinned_at,pinned_by) VALUES(?,?,?,?,?,?)",
        ("fake", "list", digest_of(definition), json.dumps(definition), agent.clock.now(), "owner"),
    )
    assert not agent.mcp.summaries()[0].catalog_grants
    result = invoke("mcp", "tools", "fake")
    assert result.exit_code == 0 and "withheld" in result.output
    assert invoke("mcp", "trust", "fake", "--yes").exit_code == 0
    assert agent.mcp.summaries()[0].reviewed_tools == 1
    assert not agent.mcp.summaries()[0].catalog_grants


def test_removing_then_recreating_the_same_server_never_restores_prior_grants(cli):
    server = peer(resources=True, tools=True)
    server.tools = [tool("list", "List notes.")]
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    agent = cli(server)
    assert invoke("mcp", "add", "fake", "--", "unused").exit_code == 0
    for flags in ((), ("--catalog",)):
        assert invoke("mcp", "trust", "fake", *flags, input="y\n").exit_code == 0
    assert agent.mcp.summaries()[0].catalog_grants == ("resources",)
    assert agent.mcp.pins.count("fake") == 1
    assert invoke("mcp", "remove", "fake", "--yes").exit_code == 0
    assert invoke("mcp", "add", "fake", "--", "unused").exit_code == 0
    assert agent.mcp.pins.count("fake") == 0 and not agent.mcp.summaries()[0].catalog_grants
    assert invoke("mcp", "trust", "fake", "--yes").exit_code == 0
    assert agent.mcp.pins.count("fake") == 1 and not agent.mcp.summaries()[0].catalog_grants


def test_remove_explains_a_partial_configuration_change(cli, monkeypatch):
    agent = cli(peer())
    assert invoke("mcp", "add", "fake", "--", "unused").exit_code == 0

    def blocked(name):
        raise ValueError(PRIVATE)

    monkeypatch.setattr(agent.mcp.pins, "forget", blocked)
    result = invoke("mcp", "remove", "fake", "--yes")
    assert result.exit_code == 1 and "removed from configuration" in result.output
    assert "could not be cleared" in result.output and "private-" not in result.output
    assert not load_config(agent.paths).mcp.servers


def test_access_changed_during_completion_blocks_the_next_packet_and_drops_results(cli):
    server = peer(prompts=True, completions=True)
    server.prompt_list = ListPromptsResult(
        prompts=[Prompt(name="label", arguments=[PromptArgument(name="id")])]
    )
    agent = cli(server)
    sent = []

    async def complete(*args, **kwargs):
        check_current(required=True)
        sent.append("first")
        agent.db.execute(
            "UPDATE principals SET authz_version = authz_version + 1 WHERE id = 'owner'"
        )
        check_current(required=True)
        sent.append("second")
        return CompletionPage(("private-answer",), False)

    server.complete = complete
    result = invoke("mcp", "complete", "fake", "prompt", "label", "id", "")
    assert result.exit_code == 1 and sent == ["first"]
    assert "private-answer" not in result.output and server.cleanups == 1


def test_cancellation_propagates_and_releases_the_inspected_connection(cli):
    server = peer(prompts=True, completions=True)
    server.prompt_list = ListPromptsResult(
        prompts=[Prompt(name="label", arguments=[PromptArgument(name="id")])]
    )

    async def cancel(*args, **kwargs):
        raise asyncio.CancelledError

    server.complete = cancel
    cli(server)
    with pytest.raises(asyncio.CancelledError):
        invoke("mcp", "complete", "fake", "prompt", "label", "id", "")
    assert server.cleanups == 1


def test_auto_review_only_accepts_tools_and_does_not_follow_a_reused_name(make_app, use_app):
    def open_config(cfg, server):
        factory, _ = factory_for(server)
        return use_app(make_app(config=cfg, mcp_factory=factory))

    async def prepare(agent):
        try:
            await agent.mcp.prepare()
        finally:
            await agent.stop_services()

    server = peer(tools=True, resources=True)
    server.tools = [tool("find", "Find a note.")]
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    owner = open_config(Config(), server)

    def add(host):
        added = invoke(
            "mcp", "add", "fake", "--accept-first-listing", "--url", f"https://{host}.example/mcp"
        )
        assert added.exit_code == 0, added.output
        config = load_config(owner.paths)
        [entry] = config.mcp.servers
        assert entry.pin == "auto" and not entry.skills
        return config, flat(added)

    config, message = add("first")
    assert server.connects == 0
    agent = open_config(config, server)
    assert invoke("mcp", "info", "fake").exit_code == 0
    assert agent.mcp.pins.count("fake") == 0
    asyncio.run(prepare(agent))
    [summary] = agent.mcp.summaries()
    assert summary.reviewed_tools == 1 and summary.catalog_grants == ()
    assert "tools only" in message and "pa mcp trust fake --catalog" in message
    assert invoke("mcp", "trust", "fake", "--catalog", input="y\n").exit_code == 0
    assert agent.mcp.summaries()[0].catalog_grants == ("resources",)
    assert invoke("mcp", "revoke-catalog", "fake", "--yes").exit_code == 0
    assert invoke("mcp", "remove", "fake", "--yes").exit_code == 0
    replacement = peer(tools=True, resources=True)
    replacement.tools = server.tools
    replacement.resources = server.resources
    config, next_steps = add("second")
    assert "automatically accepts" not in next_steps and "pa mcp tools fake" in next_steps
    new = open_config(config, replacement)
    asyncio.run(prepare(new))
    [summary] = new.mcp.summaries()
    assert summary.reviewed_tools == 0 and not summary.catalog_grants
    assert "accepted on first" not in flat(invoke("mcp", "list"))
    assert replacement.connects == 0
    assert "withheld" in flat(invoke("mcp", "tools", "fake"))
    assert invoke("mcp", "trust", "fake", "--yes").exit_code == 0
    assert new.mcp.summaries()[0].reviewed_tools == 1
    assert not new.mcp.summaries()[0].catalog_grants


def test_doctor_separates_local_tool_history_and_catalog_review_from_availability(cli):
    from personal_agent.doctor import capability_checks

    server = peer(resources=True)
    server.resources = ListResourcesResult(resources=[Resource(name="one", uri="note://item/one")])
    agent = cli(server, command="python3")
    agent.paths.config_file.write_text('[[mcp.servers]]\nname="fake"\ncommand="python3"\n')
    assert invoke("mcp", "trust", "fake", "--catalog", input="yes\n").exit_code == 0
    assert agent.mcp.summaries()[0].catalog_grants == ("resources",)
    check = next(c for c in capability_checks(agent.paths) if c.name == "mcp fake")
    assert check.status == "ok" and "not probed" in check.detail and "catalog" in check.detail
    assert "pa mcp list" in check.fix and "none are offered" not in check.detail
    assert server.connects == 1 and agent.mcp.pins.count("fake") == 0
