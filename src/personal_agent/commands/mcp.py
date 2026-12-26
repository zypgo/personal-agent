"""Review MCP servers from the instance owner's local command line.

Tools and read-only catalog access have separate grants. Skill review is opt-in and local.
Remote text is quoted or rendered as literal text. Diagnostic errors use fixed messages.

实例主人通过本机命令行审阅 MCP 服务器。工具和只读目录分别授权。技能需主动开启审阅。
远端文字按字面量安全展示。诊断错误只使用固定提示。
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import os
import re
import sys
import threading
import unicodedata
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, TypeVar
from urllib.parse import urlsplit

import typer
from rich.markup import escape
from rich.text import Text

from personal_agent.commands.common import USAGE, console, fail, opened, say, table
from personal_agent.config import env_references
from personal_agent.plugins.mcp_config import ConfigEditError, add_server, remove_server
from personal_agent.plugins.mcp_convert import (
    LIST_ITEMS,
    clean_text,
    model_view,
    public_name,
    render_contents,
    render_prompt,
    render_prompts,
    render_resources,
)
from personal_agent.plugins.mcp_pins import Pin, Review
from personal_agent.security.sanitize import hides_text, strip_invisible

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.config import McpServerConfig
    from personal_agent.plugins.mcp import ServerReport, ServerSummary, ToolInfo
    from personal_agent.plugins.mcp_auth import AuthReview
    from personal_agent.plugins.mcp_conn import CompletionPage
    from personal_agent.plugins.mcp_skills import SkillItem

T = TypeVar("T")
SHOWN_CHARS = 20_000

app = typer.Typer(
    help="Review MCP tools, resources, prompts and optional skills.",
    invoke_without_command=True,
)

NameArg = Annotated[str, typer.Argument(help="The server's name, as in `pa mcp list`.")]
Yes = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]


_ERRORS = {
    "disabled": "Enable this capability in the server configuration first.",
    "unsupported": "The server and client did not agree on this capability.",
    "review_required": "Review the server again. Check the outcome of any earlier request.",
    "stale": "The server or your access changed. Review the current listing again.",
    "invalid": "Check the target and arguments against the current listing.",
    "invalid_cursor": "The listing changed. Start a new listing.",
    "limit": "The listing or request exceeded a safety limit.",
    "too_large": "The response exceeds the size limit.",
    "integrity": "The file did not match the reviewed entry.",
    "unavailable": "Check the server configuration and availability.",
}
_CATALOG = ("resources", "templates", "prompts")


def _owner_revision(agent: App) -> tuple[int, int]:
    """Only the root owner's local CLI may select the privileged Hub path.

    只允许实例主人从根个人空间的本机命令行走显式管理路径。
    """
    from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE, AccessDenied

    directory = agent.identities
    if (
        directory is None
        or agent.space_id != OWNER_SPACE
        or agent.space_owner_id != OWNER_ID
        or agent.collaboration is None
        or agent.collaboration.root is not agent
    ):
        fail("Use the owner's personal space for MCP commands.")
    try:
        owner = directory.require_admin(OWNER_ID)
        member = directory.require_access(OWNER_ID, OWNER_SPACE, manage=True)
    except AccessDenied:
        fail("The owner's access is no longer active.")
    return owner.authz_version, member.version


@dataclass(frozen=True)
class _Listing:
    items: tuple[Any, ...]
    truncated: bool = False


@dataclass(frozen=True)
class _Server:
    agent: App
    name: str
    revision: tuple[int, int]

    def check(self) -> None:
        if _owner_revision(self.agent) != self.revision:
            fail("The owner's access changed. Start again.")

    def use(self, work: Callable[[ServerReport], Awaitable[T]], *, skills: bool = False) -> T:
        """Inspect and work on one connection. No implicit login or retry.

        检查与操作复用同一个连接，无隐式登录或重试。
        """
        hub = self.agent.mcp
        if hub.logout_pending(self.name):
            _logout_incomplete(self.name)
        if skills:
            state = hub.state_of(self.name)
            if state is None or not state.config.skills:
                fail("Skill review is off. Enable skills for this server first.")

        async def go() -> T:
            from personal_agent.plugins.mcp_conn import request_guard

            try:
                with request_guard(self.check):
                    report = await hub.inspect(self.name, skills=skills)
                    self.check()
                    if report.name != self.name:
                        fail("The inspected server changed. Start again.")
                    if report.status != "connected":
                        state = hub.state_of(self.name)
                        if state and state.config.auth == "client_credentials":
                            cfg = state.config
                            for key in (cfg.oauth_client_secret_env, cfg.oauth_private_key_env):
                                if key and not os.environ.get(key):
                                    fail(f"{key} is not set (put it in the owner's .env).")
                        hint = (
                            f"Sign in first: `pa mcp login {self.name}`."
                            if report.needs_login
                            else _ERRORS["unavailable"]
                        )
                        fail(f"Could not use {self.name}.", hint)
                    return await work(report)
            finally:
                await self.agent.stop_services()

        say(f"Connecting to {escape(self.name)} ...")
        result = asyncio.run(go())
        self.check()
        return result

    def look(self) -> ServerReport:
        async def keep(report: ServerReport) -> ServerReport:
            return report

        return self.use(keep)

    async def collect(self, kind: str) -> _Listing:
        """Local cursors expire with this command. Never display or persist one.

        游标只在这次命令中有效，不展示也不保存。
        """
        items: list[Any] = []
        cursor = None
        seen: set[str] = set()
        for _ in range(20):
            self.check()
            page = await self.agent.mcp.page(self.name, kind, cursor=cursor, owner_cli=True)
            self.check()
            room = LIST_ITEMS - len(items)
            items.extend(page.items[:room])
            cursor = page.next_cursor
            if page.truncated or len(page.items) > room:
                break
            if cursor is None:
                return _Listing(tuple(items))
            if not cursor or cursor in seen or len(items) >= LIST_ITEMS:
                break
            seen.add(cursor)
        return _Listing(tuple(items), truncated=True)


@contextmanager
def _selected(name: str) -> Iterator[_Server]:
    with opened() as agent:
        revision = _owner_revision(agent)
        if name not in agent.mcp.names():
            fail(f"No MCP server called {name}.", "See `pa mcp list`.")
        try:
            yield _Server(agent, name, revision)
        except (typer.Exit, typer.Abort):
            raise
        except Exception as exc:
            # Diagnostics, stderr and paging tokens can all carry credentials.
            # 远端错误、标准错误流和游标里都可能有凭据。
            from personal_agent.plugins.mcp import McpAccessError
            from personal_agent.plugins.mcp_wire import McpOperationError

            code = (
                exc.code if isinstance(exc, (McpAccessError, McpOperationError)) else "unavailable"
            )
            if code not in _ERRORS:
                code = "unavailable"
            fail(f"Could not use {name} ({code}).", _ERRORS[code])


def _catalog_valid(report: ServerReport) -> bool:
    facts = report.facts
    allowed = {
        kind
        for kind in _CATALOG
        if facts.capabilities_known and (facts.prompts if kind == "prompts" else facts.resources)
    }
    groups = report.catalog_kinds, report.catalog_checked, report.catalog_failed
    if any(tuple(kind for kind in _CATALOG if kind in group) != group for group in groups):
        return False
    hits, checked, failed = map(set, groups)
    return (
        hits <= checked <= allowed
        and failed <= allowed
        and checked.isdisjoint(failed)
        and report.has_resources == bool({"resources", "templates"} & hits)
        and report.has_templates == ("templates" in hits)
        and report.has_prompts == ("prompts" in hits)
    )


def _catalog_state(report: ServerReport, kind: str) -> str:
    facts = report.facts
    if not facts.capabilities_known:
        return "unknown"
    if not _catalog_valid(report) or kind in report.catalog_failed:
        return "check failed"
    if not (facts.prompts if kind == "prompts" else facts.resources):
        return "unsupported"
    if kind not in report.catalog_checked:
        return "not checked"
    return "yes" if kind in report.catalog_kinds else "declared, nothing there"


def _literal(text: str) -> None:
    console.print(Text(strip_invisible(text, formatting=True)), soft_wrap=True)


def _kind(info: ToolInfo) -> str:
    return "read" if info.reads_only else "action"


# ---- list ---------------------------------------------------------------------------------
# ---- 列表 ----
def _sign_in_cell(item: ServerSummary, pending: bool) -> str:
    if pending:
        local = "stored locally, " if item.signed_in else ""
        return f"[yellow]{local}cleanup pending: `pa mcp logout {escape(item.name)}`[/yellow]"
    if item.auth == "oauth":
        if item.signed_in:
            return "stored locally, unverified"
        return f"[yellow]no: `pa mcp login {escape(item.name)}`[/yellow]"
    if item.auth == "client_credentials":
        return "as itself"  # nobody to sign in: it presents its own credentials
    return "-"


def _list_servers() -> None:
    with opened() as agent:
        _owner_revision(agent)
        summaries = agent.mcp.summaries()
        if not summaries:
            say(
                "[dim]No MCP servers yet. Add one with `pa mcp add NAME -- COMMAND ARGS...` "
                "or `pa mcp add NAME --url https://...`.[/dim]"
            )
            return
        pending = {item.name for item in summaries if agent.mcp.logout_pending(item.name)}
        signs = bool(pending) or any(item.auth != "none" for item in summaries)
        rows = table("name", "kind", "runs", "state", "reviewed", *(["sign-in"] if signs else []))
        for item in summaries:
            reviewed = f"{item.reviewed_tools} tool(s)" if item.reviewed_tools else ""
            if item.catalog_grants:
                kinds = ", ".join(k for k in _CATALOG if k in item.catalog_grants)
                reviewed = ", ".join(filter(None, (reviewed, f"read-only {kinds}")))
            if not reviewed:
                reviewed = (
                    "accepted on first connection (tools only)"
                    if item.pin == "auto" and not agent.mcp.pins.fingerprint(item.name)
                    else f"[yellow]no: run `pa mcp trust {escape(item.name)}`[/yellow]"
                )
            rows.add_row(
                escape(item.name),
                item.transport,
                escape(item.target if len(item.target) <= 60 else item.target[:59] + "…"),
                "on" if item.enabled else "off",
                reviewed,
                *([_sign_in_cell(item, item.name in pending)] if signs else []),
            )
        console.print(rows)


@app.callback()
def _default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        _list_servers()


@app.command("list")
def list_() -> None:
    """The configured servers and whether their tools have been reviewed (does not connect)."""
    _list_servers()


# ---- tools --------------------------------------------------------------------------------
# ---- 工具 ----
@app.command("tools")
def tools(name: NameArg) -> None:
    """Connect to a server and list its tools and what will happen to each."""
    with _selected(name) as server:
        report = server.look()
        if not report.tools:
            if not report.facts.capabilities_known:
                say("Tool availability is unknown.")
                return
            say(f"{escape(name)} is working but offers no tools.")
            if report.catalog_kinds and _catalog_valid(report):
                say(f"Review read-only access with `pa mcp trust {escape(name)} --catalog`.")
            return
        rows = table("tool (as the model sees it)", "kind", "state")
        waiting = 0
        for info in report.tools:
            if info.filtered:
                state = f"[dim]left out: {escape(info.filtered)}[/dim]"
            elif info.offered:
                state = "[green]offered[/green]"
            else:
                waiting += 1
                state = f"[yellow]withheld: {escape(info.withheld)}[/yellow]"
            rows.add_row(escape(public_name(name, info.name, set())), _kind(info), state)
        console.print(rows)
        say(
            "[dim]read: runs without asking. action: asks you first, each time, "
            "unless a rule allows it.[/dim]"
        )
        if waiting:
            say(f"Read {waiting} definition(s) before use: `pa mcp trust {escape(name)}`.")
        if report.catalog_kinds and _catalog_valid(report):
            say(
                f"[dim]It also has resources or prompts: `pa mcp resources {escape(name)}`, "
                f"`pa mcp prompts {escape(name)}`.[/dim]"
            )


# ---- info, resources, prompts --------------------------------------------------------------
# ---- 信息、资源、提示模板 ----
def _server_words(text: str, limit: int) -> str:
    """Something the server wrote about itself: cleaned, shortened, and safe for the terminal.

    服务器写的关于它自己的话：清理过、缩短过、在终端里安全。
    """
    return escape(clean_text(text, limit))


@app.command("info")
def info(name: NameArg) -> None:
    """Connect to a server and show which parts of the protocol it speaks, and what you allow."""
    with _selected(name) as server:
        report = server.look()
        facts = report.facts
        cfg = server.agent.mcp.state_of(name)
        assert cfg is not None
        conf = cfg.config
        yes, no = "[green]yes[/green]", "[dim]no[/dim]"
        era = (
            "2026-07-28 or newer: stateless, no handshake"
            if facts.modern
            else "older: with the `initialize` handshake"
        )
        rows = table("", "")
        rows.add_row(
            "server",
            _server_words(" ".join(p for p in (facts.title or facts.name, facts.version) if p), 120)
            or "-",
        )
        known = facts.capabilities_known
        rows.add_row(
            "protocol", f"{_server_words(facts.protocol, 40)} ({era})" if known else "unknown"
        )
        offered = sum(1 for t in report.tools if t.offered)
        tool_status = (
            f"{len(report.tools)} listed, {offered} offered to the model" if facts.tools else no
        )
        rows.add_row("tools", tool_status if known else "unknown")
        for kind in _CATALOG:
            rows.add_row(kind, _catalog_state(report, kind))
        rows.add_row("completions", (yes if facts.completions else no) if known else "unknown")
        rows.add_row("logging", (yes if facts.logging else no) if known else "unknown")
        if known and facts.list_changed:
            how = "a change stream" if facts.modern and conf.listen else "notices"
            changes = _server_words(", ".join(sorted(facts.list_changed)), 160)
            rows.add_row("tells when lists change", f"{changes} ({how})")
        if known and facts.extensions:
            rows.add_row("extensions", _server_words(", ".join(sorted(facts.extensions)), 480))
        console.print(rows)

        allowed = table("what the server may ask of you", "")
        allowed.add_row(
            "questions",
            "yes: put to you in chat" if conf.elicitation == "ask" else "off",
        )
        allowed.add_row(
            "model replies",
            "yes, one request at a time, only if you say so" if conf.sampling == "ask" else "off",
        )
        allowed.add_row("folders", escape(", ".join(conf.roots)) if conf.roots else "none listed")
        tasks = "not offered by this server"
        if facts.tasks:
            tasks = "on"
        elif "io.modelcontextprotocol/tasks" in facts.extensions:
            tasks = "not negotiated"
        allowed.add_row(
            "long-running tasks", (tasks if known else "unknown") if conf.tasks else "off"
        )
        allowed.add_row("skill review", "on request in the CLI" if conf.skills else "off")
        if conf.auth == "oauth":
            allowed.add_row(
                "sign-in",
                "stored locally, unverified" if server.agent.mcp.signed_in(name) else "not yet",
            )
        elif conf.auth == "client_credentials":
            allowed.add_row("sign-in", "as itself, with its own credentials")
        console.print(allowed)
        if facts.instructions:
            say(
                "[dim]The server's own instructions for using it (the model is not given these):[/dim]"
            )
            say(_server_words(facts.instructions, 1_200))


def _show_catalog(name: str, *kinds: str) -> None:
    """List each requested domain independently. A failed lookup is never an empty result.

    各类清单独立列出。查询出错不能判为空。
    """
    with _selected(name) as server:

        async def work(report: ServerReport) -> dict[str, _Listing | None]:
            result: dict[str, _Listing | None] = {}
            for kind in kinds:
                state = _catalog_state(report, kind)
                if state == "unknown":
                    fail("Server capabilities are unknown. Check the protocol configuration.")
                if state == "check failed":
                    result[kind] = None
                elif state in ("unsupported", "declared, nothing there"):
                    result[kind] = _Listing(())
                else:
                    result[kind] = await server.collect(kind)
            return result

        listings = server.use(work)
        incomplete = [key for key, page in listings.items() if page is None]
        clipped = any(page and page.truncated for page in listings.values())
        prompts_only = kinds == ("prompts",)
        if any(page and page.items for page in listings.values()):
            if prompts_only:
                prompts = listings["prompts"]
                assert prompts is not None
                text = render_prompts(prompts.items, next_cursor=None, room=SHOWN_CHARS)
            else:
                resources = listings.get("resources") or _Listing(())
                templates = listings["templates"] or _Listing(())
                text = render_resources(
                    resources.items, templates.items, next_cursor=None, room=SHOWN_CHARS
                )
            _literal(text)
            if prompts_only:
                say(
                    f"[dim]Fill one in: `pa mcp prompt {escape(name)} PROMPT --arg NAME=VALUE`.[/dim]"
                )
            else:
                say(f"[dim]Read one: `pa mcp read {escape(name)} ADDRESS`.[/dim]")
        elif not (incomplete or clipped):
            if prompts_only:
                say(f"{escape(name)} has no prompt templates.")
            elif kinds == ("templates",):
                say(f"{escape(name)} exposes no resource templates.")
            else:
                say(f"{escape(name)} exposes no resources.")
        if clipped:
            say("[yellow]Listing truncated. Some entries were omitted.[/yellow]")
        if incomplete:
            fail(f"Catalog check failed for {', '.join(incomplete)}.", _ERRORS["unavailable"])


@app.command("resources")
def resources(name: NameArg) -> None:
    """List resources and address templates on one connection."""
    _show_catalog(name, "resources", "templates")


@app.command("templates")
def templates(name: NameArg) -> None:
    """List only resource address templates."""
    _show_catalog(name, "templates")


@app.command("read")
def read(
    name: NameArg, uri: Annotated[str, typer.Argument(help="The resource's address.")]
) -> None:
    """Read one resource through the selected server."""
    with _selected(name) as server:

        async def work(_report: ServerReport) -> str:
            result = await server.agent.mcp.read_resource(name, uri, owner_cli=True)
            return render_contents(result, room=SHOWN_CHARS).text

        _literal(server.use(work))


@app.command("prompts")
def prompts(name: NameArg) -> None:
    """List the server's prompt templates."""
    _show_catalog(name, "prompts")


@app.command("prompt")
def prompt(
    name: NameArg,
    prompt_name: Annotated[str, typer.Argument(help="The prompt template's name.")],
    arg: Annotated[
        list[str] | None, typer.Option("--arg", "-a", help="NAME=VALUE for the template.")
    ] = None,
) -> None:
    """Show one prompt template with the supplied arguments."""
    values: dict[str, str] = {}
    for item in arg or []:
        key, has_value, value = item.partition("=")
        if not has_value or not key.strip():
            fail("An argument needs a value in NAME=VALUE form.", code=USAGE)
        if key in values:
            fail("Give each argument only once.", code=USAGE)
        values[key] = value
    with _selected(name) as server:

        async def work(_report: ServerReport) -> str:
            result = await server.agent.mcp.get_prompt(
                name, prompt_name, values or None, owner_cli=True
            )
            return render_prompt(result, room=SHOWN_CHARS).text

        _literal(server.use(work))


@app.command("complete")
def complete(
    name: NameArg,
    kind: Annotated[str, typer.Argument(help="prompt or template")],
    target: Annotated[str, typer.Argument(help="Prompt name or original URI template.")],
    argument: Annotated[str, typer.Argument(help="One argument name.")],
    value: Annotated[str, typer.Argument(help='Prefix to send. Use "" for an empty prefix.')],
) -> None:
    """Ask for suggestions once, without filling in or running anything."""
    if kind not in ("prompt", "template") or not target.strip() or not argument.strip():
        fail("Give prompt or template, a target and an argument name.", code=USAGE)
    with _selected(name) as server:

        async def work(_report: ServerReport) -> CompletionPage:
            return await server.agent.mcp.complete(
                name, kind, target, argument, value, owner_cli=True
            )

        page = server.use(work)
        if len(page.values) > 100:
            fail(_ERRORS["limit"])
        room = SHOWN_CHARS
        more = page.has_more
        for suggestion in page.values:
            # Quoting preserves spaces and empty values and keeps one suggestion per line.
            # 每项独占一行，用引号保留空格和空值。
            line = json.dumps(strip_invisible(suggestion, formatting=True), ensure_ascii=False)
            if len(line) + 1 > room:
                more = True
                break
            _literal(line)
            room -= len(line) + 1
        if more:
            say("[dim]More suggestions are available. Try a longer prefix.[/dim]")
        elif not page.values:
            say("No suggestions.")


# ---- Optional Skills extension, owner CLI only ---------------------------------------------
# ---- 可选技能扩展，仅限本人主动执行 ----
def _skill_name(value: str) -> str:
    return " ".join(clean_text(value, 80).split())


def _previewable(item: SkillItem) -> bool:
    return (
        type(item.size) is int
        and 0 < item.size <= 65_536
        and isinstance(item.digest, str)
        and re.fullmatch(r"sha256:[0-9a-f]{64}", item.digest) is not None
    )


def _skill_line(item: SkillItem) -> str:
    description = " ".join(clean_text(item.description, 220).split())
    metadata = f"{item.size} bytes  {item.digest}" if _previewable(item) else "no static preview"
    return f"{_skill_name(item.name)}  {metadata}\n  {description}"


async def _skills(server: _Server, report: ServerReport) -> _Listing:
    if not (report.facts.capabilities_known and report.facts.resources and report.facts.skills):
        fail("Skill review was not negotiated with this server.")
    return await server.collect("skills")


@app.command("skills")
def skills(name: NameArg) -> None:
    """List skill metadata without fetching any files."""
    with _selected(name) as server:

        async def work(report: ServerReport) -> _Listing:
            return await _skills(server, report)

        listing = server.use(work, skills=True)
        room = SHOWN_CHARS
        for item in listing.items:
            line = _skill_line(item)
            if len(line) + 1 > room:
                break
            _literal(line)
            room -= len(line) + 1
        else:
            if not listing.truncated:
                if not listing.items:
                    say("No skills.")
                return
        say("[yellow]Listing truncated. Some skills were omitted.[/yellow]")


@app.command("skill")
def skill(
    name: NameArg,
    skill_name: Annotated[str, typer.Argument(help="Exact name from the skill list.")],
) -> None:
    """Review one static SKILL.md as external text. No installation or execution."""
    with _selected(name) as server:

        async def work(report: ServerReport) -> str:
            listing = await _skills(server, report)
            if listing.truncated:
                fail("Incomplete skill list. Cannot confirm a unique match.")

            def key(value: str) -> str:
                return unicodedata.normalize("NFKC", _skill_name(value)).casefold()

            entries = {key(entry.name): entry for entry in listing.items}
            item = entries.get(key(skill_name))
            if (
                "" in entries
                or len(entries) != len(listing.items)
                or len({entry.uri for entry in listing.items}) != len(listing.items)
                or item is None
                or item.name != skill_name
                or _skill_name(skill_name) != skill_name
            ):
                fail("Choose a unique, exact skill name from the current listing.")
            if not _previewable(item):
                fail("This skill has no verified static preview within the size limit.")
            server.check()
            _literal(_skill_line(item))
            if not typer.confirm("Read only SKILL.md from this server?", default=False):
                fail("Nothing was downloaded.")
            server.check()
            preview = await server.agent.mcp.preview_skill(name, item.uri, owner_cli=True)
            server.check()
            raw = preview.text.encode("utf-8")
            if (
                (preview.name, preview.size, preview.digest) != (item.name, item.size, item.digest)
                or len(raw) != item.size
                or "sha256:" + hashlib.sha256(raw).hexdigest() != item.digest
            ):
                fail(_ERRORS["integrity"])
            return preview.text

        text = server.use(work, skills=True)
        say("[dim]External SKILL.md · preview only[/dim]")
        _literal(text)


# ---- sign-in ------------------------------------------------------------------------------
# ---- 登录 ----
def _login_terminal() -> bool:
    try:
        return sys.stdin.isatty() is True and sys.stdout.isatty() is True
    except (AttributeError, OSError, ValueError):
        return False


def _issuer_label(issuer: str, *, verified: bool) -> str | None:
    """Only a known issuer may have a hidden path. Match the full value before display.

    只对能核实的原签发方或预绑定签发方隐藏路径。完整值先核对，再显示来源。
    """
    if len(issuer) > 2048 or not re.fullmatch(
        r"https?://(?:[A-Za-z0-9][A-Za-z0-9.-]{0,252}|\[::1\])(?::[1-9][0-9]{0,4})?(?:/[A-Za-z0-9._~/-]*)?",
        issuer,
    ):
        return None
    parts = urlsplit(issuer)
    if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        return None
    try:
        if parts.port == 0:
            return None
    except ValueError:
        return None
    origin = f"{parts.scheme}://{parts.netloc}"
    if parts.path in ("", "/"):
        return origin
    return f"{origin} (verified path)" if verified else None


def _login_summary(cfg: McpServerConfig, request: AuthReview) -> str | None:
    """Review the original sign-in operation, never a tool, external description or parameters.

    只审阅本次登录的原始只读操作。远端工具、说明和参数都不作为确认内容。
    """
    from mcp.client.auth.utils import issuers_match

    from personal_agent.security.redact import known_secret_values, redact

    if (
        cfg.auth != "oauth"
        or request.server != cfg.name
        or request.method not in ("server/discover", "initialize")
        or request.tool is not None
        or request.reason not in ("login", "scope", "issuer")
    ):
        return None
    previous = request.previous_issuer
    unchanged = previous is not None and issuers_match(previous, request.issuer)
    pinned = cfg.oauth_issuer is not None
    if (
        (pinned and not issuers_match(cfg.oauth_issuer or "", request.issuer))
        or ((previous is not None and not unchanged) != (request.reason == "issuer"))
        or (request.reason == "issuer" and (pinned or cfg.oauth_client_id))
    ):
        return None
    origin = _issuer_label(request.issuer, verified=pinned or unchanged)
    old = _issuer_label(previous, verified=unchanged) if previous is not None else None
    if not origin or (previous is not None and not old):
        return None
    for items in (request.previous_scopes, request.scopes):
        if (
            not isinstance(items, tuple)
            or len(items) > 64
            or len(set(items)) != len(items)
            or any(
                not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}", s) or "://" in s
                for s in items
            )
        ):
            return None
    before, after = set(request.previous_scopes), set(request.scopes)
    if (cfg.oauth_scopes and not after.issubset(cfg.oauth_scopes)) or (
        request.reason == "scope" and not (old and before < after)
    ):
        return None
    lines = [
        f"Sign in to {cfg.name} · {request.method}",
        f"Issuer  {origin}" if not old or old == origin else f"Issuer  {old} -> {origin}",
        "Previous scopes  " + (", ".join(sorted(before)) or "none recorded"),
        "Requested scopes  " + (", ".join(sorted(after)) or "none listed"),
    ]
    if before and after - before:
        lines.append("Additional scopes  " + ", ".join(sorted(after - before)))
    summary = "\n".join(lines)
    if len(summary) > 2048 or redact(summary, known_secret_values()) != summary:
        return None
    return summary


async def _review_login(server: _Server, cfg: McpServerConfig, request: AuthReview) -> bool:
    from personal_agent.plugins.mcp_auth import MAX_REQUEST_BYTES, read_line

    if not _login_terminal():
        return False
    server.check()
    summary = _login_summary(cfg, request)
    if not summary:
        return False
    _literal(summary)
    _literal("Allow this sign-in and continue the same read-only request once? [y/N]")
    stop = threading.Event()
    try:
        decision = await asyncio.to_thread(read_line, stop)
    finally:
        stop.set()
    server.check()
    if not _login_terminal() or not decision or len(decision) > MAX_REQUEST_BYTES:
        return False
    return bool(re.fullmatch(r"[ \t]*y(?:es)?[ \t]*(?:\r?\n)?", decision, re.ASCII | re.I))


@app.command("login")
def login(
    name: NameArg,
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Only print the address; do not open it.")
    ] = False,
    paste: Annotated[
        bool,
        typer.Option(
            "--paste",
            help=(
                "For a machine with no browser (a shell into the container the agent runs in): "
                "open the address anywhere, then paste back the address the browser ends on."
            ),
        ),
    ] = False,
) -> None:
    """Sign in to a server that asks for OAuth (the browser opens; this waits for you)."""
    with _selected(name) as server:
        agent = server.agent
        state = agent.mcp.state_of(name)
        if state is None:
            fail(f"No MCP server called {name}.", "See `pa mcp list`.")
        assert state is not None
        by_itself = state.config.auth == "client_credentials"
        if state.config.auth not in ("oauth", "client_credentials"):
            fail(
                f"{name} does not sign in with OAuth.",
                f'Add it with `pa mcp add {name} --url ADDRESS --oauth`, or set auth = "oauth".',
            )
        if by_itself and (paste or no_browser):
            fail(f"{name} signs in as itself: there is no browser and nothing to paste.")

        if agent.mcp.logout_pending(name):
            _logout_incomplete(name)
        already = agent.mcp.signed_in(name)
        shown = False

        def show(address: str) -> None:
            nonlocal shown
            server.check()
            shown = True
            if paste:
                say(
                    "Open this address in a browser, on any machine (check that it is the service you expect):"
                )
                say(f"  {escape(address)}")
                say(
                    "Sign in. The browser will then fail to open an address on 127.0.0.1: that is "
                    "expected. Copy the whole address from its address bar and paste it here, then Enter:"
                )
                return
            say("Open this address to sign in (check that it is the service you expect):")
            say(f"  {escape(address)}")
            port = agent.mcp.config.oauth_port
            say(
                f"[dim]Waiting for you to finish in the browser (listening on 127.0.0.1:{port}) ...[/dim]"
            )

        async def go() -> Any:
            from personal_agent.plugins.mcp_auth import read_line

            active = True
            interactive = not by_itself and _login_terminal()
            cfg = state.config

            def current() -> None:
                if not active or (interactive and not _login_terminal()):
                    raise PermissionError
                server.check()

            async def review(request: AuthReview) -> bool:
                current()
                return await _review_login(server, cfg, request)

            try:
                return await agent.mcp.login(
                    name,
                    show=show,
                    open_browser=not no_browser,
                    ask=read_line if paste else None,
                    review=review if interactive else None,
                    require_current=current,
                )
            finally:
                active = False
                await agent.stop_services()

        if by_itself:
            say(f"Checking the credentials {escape(name)} signs in with ...")
        elif already:
            say(f"Stored sign-in for {escape(name)}. Checking the server ...")
        else:
            say(f"Signing in to {escape(name)} ...")
        try:
            facts = asyncio.run(go())
        except Exception as exc:
            from mcp.client.auth import OAuthFlowError

            from personal_agent.plugins.mcp import McpLoginUnverified, McpLogoutError
            from personal_agent.plugins.mcp_conn import unwrap

            cause = unwrap(exc)
            port = agent.mcp.config.oauth_port
            hint = "Check the sign-in configuration and try again."
            if isinstance(cause, McpLoginUnverified):
                fail(
                    "Sign-in not verified.",
                    "Use auto or legacy with a server that requires sign-in during the handshake.",
                )
            if isinstance(cause, McpLogoutError):
                _logout_incomplete(name)
            if isinstance(cause, OAuthFlowError):
                if str(cause).startswith(f"port {port} is not free"):
                    hint = f"port {port} is not free. Choose another oauth_port."
                elif str(cause).startswith("the provider refused"):
                    hint = "The provider refused sign-in. Review access before signing in again."
                elif str(cause) in {
                    "invalid authorization response",
                    "ambiguous authorization response",
                }:
                    hint = "Invalid sign-in response. Retry with one complete line up to 16 KiB."
            fail("Could not sign in:", hint)
        server.check()
        who = _server_words(facts.title or facts.name, 80)
        if by_itself:
            say(
                f"[green]Connected[/green] to {escape(name)}{f' ({who})' if who else ''} with its own "
                f"credentials. It signs in again by itself whenever the token runs out. "
                f"Next: `pa mcp trust {escape(name)}`."
            )
            return
        say(f"[green]Signed in[/green] to {escape(name)}{f' ({who})' if who else ''}.")
        if already and not shown:
            say(
                f"[dim]The sign-in you had still works. To sign in as someone else, "
                f"`pa mcp logout {escape(name)}` first.[/dim]"
            )
        say(
            f"The sign-in is kept in {escape(str(agent.mcp.auth_file(name)))} (readable only by "
            f"you). `pa mcp logout {escape(name)}` forgets it. Next: `pa mcp trust {escape(name)}`."
        )


def _logout_incomplete(name: str) -> NoReturn:
    fail(
        "Local sign-in not cleared. Credentials may remain on disk.",
        f"Check file permissions, then retry `pa mcp logout {name}`.",
    )


@app.command("logout")
def logout(name: NameArg) -> None:
    """Forget the sign-in to a server."""
    with _selected(name) as server:
        from personal_agent.plugins.mcp import McpLogoutError

        try:
            cleared = server.agent.mcp.logout(name)
        except McpLogoutError:
            _logout_incomplete(name)
        if cleared:
            say(f"Forgot the sign-in to {escape(name)}.")
        else:
            say(f"There was no sign-in to {escape(name)}.")


# ---- trust --------------------------------------------------------------------------------
# ---- 信任 ----
def _show_definition(info: ToolInfo, before: Pin | None) -> None:
    label, colour = {
        Review.UNREVIEWED: ("not reviewed yet", "yellow"),
        Review.NEW: ("new", "yellow"),
        Review.CHANGED: ("CHANGED since you reviewed it", "red"),
    }[info.review]
    kind = "read: runs without asking" if info.reads_only else "action: asks you each time"
    say(f"\n[bold]{escape(info.name)}[/bold]  [{colour}]{label}[/{colour}]  ({kind})")
    now = model_view(info.definition)
    if before is not None and info.review is Review.CHANGED:
        then = model_view(before.definition)
        changes = [
            line
            for line in difflib.unified_diff(then, now, lineterm="", n=2)
            if not line.startswith(("---", "+++", "@@"))
        ]
        if not changes:
            say("  The text the model reads is the same. Something it does not show changed.")
        for line in changes:
            style = {"+": "green", "-": "red"}.get(line[:1])
            text = escape(line)
            say(f"  [{style}]{text}[/{style}]" if style else f"  [dim]{text}[/dim]")
    else:
        for line in now:
            say(f"  {escape(line)}")
    if hides_text(
        " ".join(str(info.definition.get(key) or "") for key in ("name", "title", "description"))
        + str(info.definition.get("inputSchema"))
    ):
        say(
            "  [yellow]This definition contained hidden characters (invisible text or "
            "text-direction codes). They were removed from what is shown here and from what "
            "the model reads.[/yellow]"
        )


@app.command("trust")
def trust(
    name: NameArg,
    yes: Yes = False,
    catalog: Annotated[
        bool,
        typer.Option("--catalog", help="Review read-only catalog access separately from tools."),
    ] = False,
) -> None:
    """Review the current tool definitions or read-only catalog access."""
    with _selected(name) as server:
        agent = server.agent
        report = server.look()
        if catalog:
            if not _catalog_valid(report):
                fail("The catalog evidence is inconsistent. Inspect the server again.")
            kinds = report.catalog_kinds
            if not kinds:
                fail("No verified catalog entries to review.", f"Check `pa mcp info {name}`.")
            say(f"Read-only access for [bold]{escape(name)}[/bold] · {', '.join(kinds)}")
            if not yes and not typer.confirm("Allow the agent to read these kinds?", default=False):
                fail("Nothing was changed.")
            with agent.db.tx():
                server.check()
                count = agent.mcp.pin_catalog(name, report)
            say(f"[green]Reviewed {count} catalog kind(s).[/green]")
            return
        reviewable = [t for t in report.tools if not t.filtered]
        if not reviewable:
            if not report.facts.capabilities_known:
                fail("Tool availability is unknown. Check the protocol configuration.")
            if report.catalog_kinds and _catalog_valid(report):
                fail(
                    f"{name} offers no tools to review.",
                    f"Review read-only access with `pa mcp trust {name} --catalog`.",
                )
            fail(f"{name} offers no tools to review (after your allow_tools/deny_tools).")
        pending = [t for t in reviewable if t.review is not Review.TRUSTED]
        if not pending:
            say(
                f"[green]Nothing new:[/green] all {len(reviewable)} tool(s) of {escape(name)} "
                "are as you reviewed them."
            )
            return
        before = agent.mcp.pins.for_server(name)
        say(
            f"[bold]{escape(name)}[/bold] offers {len(reviewable)} tool(s); "
            f"{len(pending)} need your review."
        )
        for info in pending:
            _show_definition(info, before.get(info.name))
        gone = sorted(set(before) - {t.name for t in reviewable})
        if gone:
            say(
                f"\n{len(gone)} tool(s) you reviewed before are no longer offered: "
                + escape(", ".join(gone))
            )
        if not yes and not typer.confirm("Trust these definitions?", default=False):
            say("Nothing was changed.")
            raise typer.Exit(1)
        with agent.db.tx():
            server.check()
            count = agent.mcp.pin(name, report)
        say(
            f"[green]Reviewed {count} tool(s).[/green] A running agent picks this up on its "
            "next run; any change to a definition later will ask you again."
        )


@app.command("revoke-catalog")
def revoke_catalog(name: NameArg, yes: Yes = False) -> None:
    """Stop the agent reading this catalog. Keep the tools and sign-in. No connection."""
    with _selected(name) as server:
        hub = server.agent.mcp
        revision = hub.catalog_revision(name)
        if revision is None:
            say("No catalog access to revoke.")
            return
        if not yes and not typer.confirm(
            f"Stop the agent reading the catalog of {name}? Reviewed tools and sign-in stay.",
            default=False,
        ):
            fail("Nothing was changed.")
        with server.agent.db.tx():
            server.check()
            if not hub.forget_catalog(name, expected_revision=revision):
                fail("Catalog access changed. Review the current access before trying again.")
        say(f"Revoked catalog access for {escape(name)}.")


# ---- add / remove -------------------------------------------------------------------------
# ---- 添加和移除 ----
@app.command("add")
def add(
    name: Annotated[str, typer.Argument(help="A short name: letters, digits, hyphens.")],
    command: Annotated[
        list[str] | None,
        typer.Argument(help="For a program: the command and its arguments, after `--`."),
    ] = None,
    url: Annotated[
        str | None, typer.Option("--url", help="For a web service: its address.")
    ] = None,
    sse: Annotated[
        bool, typer.Option("--sse", help="The address is an older SSE endpoint.")
    ] = False,
    env: Annotated[
        list[str] | None,
        typer.Option(
            "--env",
            "-e",
            help="KEY=VALUE for the program, or just KEY to pass the value of KEY from .env.",
        ),
    ] = None,
    header: Annotated[
        list[str] | None,
        typer.Option(
            "--header",
            "-H",
            help="Name=Value; write secrets as '${NAME}' (single quotes) and keep them in .env.",
        ),
    ] = None,
    read_only: Annotated[
        list[str] | None,
        typer.Option("--read-only", help="Tools that only look at things, e.g. 'get_*'."),
    ] = None,
    skills: Annotated[
        bool,
        typer.Option("--skills", help="Allow explicit read-only skill review in this CLI."),
    ] = False,
    auto: Annotated[
        bool,
        typer.Option(
            "--accept-first-listing",
            help="On first use of a new server, trust tools only. Review catalog access separately.",
        ),
    ] = False,
    oauth: Annotated[
        bool,
        typer.Option("--oauth", help="The service signs you in with OAuth (then `pa mcp login`)."),
    ] = False,
    client_credentials: Annotated[
        bool,
        typer.Option(
            "--client-credentials",
            help=(
                "The agent signs in as itself, no person and no browser (needs --oauth-client-id, "
                "--oauth-issuer and --oauth-secret-env or --oauth-key-env)."
            ),
        ),
    ] = False,
    client_id: Annotated[
        str | None,
        typer.Option("--oauth-client-id", help="A client id the provider gave you, if any."),
    ] = None,
    secret_env: Annotated[
        str | None,
        typer.Option(
            "--oauth-secret-env",
            help="The name of the .env variable holding the client secret the provider gave you.",
        ),
    ] = None,
    key_env: Annotated[
        str | None,
        typer.Option(
            "--oauth-key-env",
            help="The name of the .env variable holding a PEM private key the agent signs in with.",
        ),
    ] = None,
    issuer: Annotated[
        str | None,
        typer.Option(
            "--oauth-issuer",
            help="The authorization server the client belongs to: the secret goes to it and no other.",
        ),
    ] = None,
    auth_method: Annotated[
        str | None,
        typer.Option(
            "--oauth-auth-method",
            help="How the secret is sent: client_secret_basic (default) or client_secret_post.",
        ),
    ] = None,
    scope: Annotated[
        list[str] | None, typer.Option("--scope", help="An OAuth scope to ask for (repeatable).")
    ] = None,
) -> None:
    """Add a server to config.toml. Tools require review by default."""
    entry: dict[str, Any] = {"name": name}
    if url:
        if command:
            fail("Give either --url or a command, not both.", code=USAGE)
        entry.update(transport="sse" if sse else "http", url=url)
    elif command:
        entry.update(command=command[0], args=command[1:])
    else:
        fail("Give a command after `--`, or an address with --url.", code=USAGE)

    values: dict[str, str] = {}
    for item in env or []:
        key, has_value, value = item.partition("=")
        values[key] = value if has_value else "${" + key + "}"
    if values:
        entry["env"] = values
    headers: dict[str, str] = {}
    for item in header or []:
        key, has_value, value = item.partition("=")
        if not has_value:
            fail("A header needs a value in Name=Value form.", code=USAGE)
        headers[key.strip()] = value
    if headers:
        entry["headers"] = headers
    if read_only:
        entry["read_only"] = list(read_only)
    if auto:
        entry["pin"] = "auto"
    if skills:
        entry["skills"] = True
    if oauth and client_credentials:
        fail("Give --oauth or --client-credentials, not both.", code=USAGE)
    if oauth or client_credentials:
        entry["auth"] = "client_credentials" if client_credentials else "oauth"
        for field, given in (
            ("oauth_client_id", client_id),
            ("oauth_issuer", issuer),
            ("oauth_client_secret_env", secret_env),
            ("oauth_private_key_env", key_env),
            ("oauth_auth_method", auth_method),
        ):
            if given:
                entry[field] = given
        if scope:
            entry["oauth_scopes"] = list(scope)
    elif any((client_id, secret_env, key_env, issuer, auth_method, scope)):
        fail(
            "--oauth-client-id, --oauth-secret-env, --oauth-key-env, --oauth-issuer, "
            "--oauth-auth-method and --scope need --oauth or --client-credentials.",
            code=USAGE,
        )

    with opened() as agent:
        _owner_revision(agent)
        try:
            add_server(agent.paths.config_file, entry)
        except ConfigEditError as exc:
            fail("Not added:", str(exc))
        say(f"[green]Added[/green] {escape(name)} to {escape(str(agent.paths.config_file))}")
        referenced = sorted(
            {ref for text in (*values.values(), *headers.values()) for ref in env_references(text)}
            | {held for held in (secret_env, key_env) if held}
        )
        if referenced:
            say(
                f"It reads {', '.join(referenced)} from {escape(str(agent.paths.env_file))}; "
                "put the value(s) there."
            )
        if oauth:
            say(f"Next: `pa mcp login {escape(name)}` signs you in.")
        if client_credentials:
            say(f"Next: `pa mcp login {escape(name)}` checks that its credentials are accepted.")
        if auto and not agent.mcp.pins.fingerprint(name):
            say("First use automatically accepts tools only.")
        else:
            say(
                f"Review tools with `pa mcp tools {escape(name)}`, "
                f"then `pa mcp trust {escape(name)}`."
            )
        say(
            f"Review read-only catalog access separately with `pa mcp trust {escape(name)} --catalog`."
        )
        if skills:
            say(f"List skill metadata with `pa mcp skills {escape(name)}`.")


@app.command("remove")
def remove(name: NameArg, yes: Yes = False) -> None:
    """Take a server out of config.toml and forget what you reviewed of it."""
    with _selected(name) as server:
        agent = server.agent
        if not yes and not typer.confirm(
            f"Remove {name} and forget reviewed tools and catalog access?", default=False
        ):
            say("Kept.")
            raise typer.Exit(1)
        server.check()
        if agent.mcp.logout_pending(name):
            # Keep the named entry available for retrying a failed logout.
            # 退出未完成时保留同名配置，供主人重试清理。
            _logout_incomplete(name)
        try:
            removed = remove_server(agent.paths.config_file, name)
        except ConfigEditError as exc:
            fail("Not removed:", str(exc))
        if not removed:
            fail(f"{name} is not in {agent.paths.config_file}.")
        try:
            agent.mcp.pins.forget(name)
        except Exception:
            fail("Server removed from configuration. Review data could not be cleared.")
        say(f"Removed {escape(name)}. A running agent stops using it when restarted.")
