"""`pa mcp`: the MCP servers the agent may use, and the review their tools need first.

A tool's description is text the model believes. So no tool of an MCP server is offered until the
owner has read its definition here (`pa mcp trust`), and a tool that is new or whose definition
changed later waits for another look. Nothing in this module lets a server's text reach the
terminal unescaped: control codes and hidden characters were already removed from it.

`pa mcp`：agent 可以用的 MCP 服务器，以及它们的工具必须先经过的审查。

工具的描述是模型会相信的文字。所以一个 MCP 服务器的任何工具，都要等主人在这里读过它的定义
（`pa mcp trust`）才会提供给模型，新增的工具，或者之后定义改了的工具，要等再看一次。这个模块里没有任
何东西会让服务器的文字原样到达终端：控制码和隐藏字符已经被去掉了。
"""

from __future__ import annotations

import asyncio
import difflib
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Annotated, Any, TypeVar

import typer
from rich.markup import escape

from personal_agent.commands.common import USAGE, console, fail, opened, say, table
from personal_agent.config import env_references
from personal_agent.plugins.mcp_config import ConfigEditError, add_server, remove_server
from personal_agent.plugins.mcp_convert import (
    clean_text,
    model_view,
    public_name,
    render_contents,
    render_prompt,
    render_prompts,
    render_resources,
)
from personal_agent.plugins.mcp_pins import Pin, Review
from personal_agent.security.sanitize import hides_text

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.plugins.mcp import ServerReport, ServerSummary, ToolInfo
    from personal_agent.plugins.mcp_conn import Connection

T = TypeVar("T")
SHOWN_CHARS = 20_000

app = typer.Typer(
    help="MCP servers: programs and web services that give the agent more tools.",
    invoke_without_command=True,
)

NameArg = Annotated[str, typer.Argument(help="The server's name, as in `pa mcp list`.")]
Yes = Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation.")]


def _unusable(report: ServerReport) -> None:
    """Say why a server could not be used, and end the command.

    说明一个服务器为什么用不了，并结束命令。
    """
    say(f"[red]Could not use {escape(report.name)}:[/red] {escape(report.error)}")
    if report.needs_login:
        say(f"Sign in first: `pa mcp login {escape(report.name)}`.")
    if report.log_tail:
        say("[dim]What the program printed on its way out:[/dim]")
        say(escape(report.log_tail[-1_500:]))
    raise typer.Exit(1)


def _use(
    agent: App, name: str, work: Callable[[Connection], Awaitable[T]]
) -> tuple[ServerReport, T]:
    """Connect to one server, do `work` with the live connection, and disconnect again. Ends the
    command if the server is unknown or cannot be used.

    连上一个服务器，用活着的连接做 `work`，然后再断开。如果服务器未知或用不了，就结束命令。
    """
    if name not in agent.mcp.names():
        fail(f"No MCP server called {name}.", "See `pa mcp list`.")

    async def go() -> tuple[ServerReport, T | None]:
        try:
            report = await agent.mcp.inspect(name)
            if report.status != "connected":
                return report, None
            return report, await work(agent.mcp.connection(name))
        finally:
            await agent.stop_services()

    say(f"Connecting to {escape(name)} ...")
    report, result = asyncio.run(go())
    if report.status != "connected":
        _unusable(report)
    return report, result  # type: ignore[return-value]


async def _nothing(_conn: Connection) -> None:
    return None


def _look(agent: App, name: str) -> ServerReport:
    """Connect to one server, read what it offers, and disconnect again. Ends the command if the
    server is unknown or cannot be used.

    连上一个服务器，读它提供什么，然后再断开。如果服务器未知或用不了，就结束命令。
    """
    return _use(agent, name, _nothing)[0]


def _kind(info: ToolInfo) -> str:
    return "read" if info.reads_only else "action"


# ---- list ---------------------------------------------------------------------------------
# ---- 列表 ----
def _sign_in_cell(item: ServerSummary) -> str:
    if item.auth == "oauth":
        if item.signed_in:
            return "[green]signed in[/green]"
        return f"[yellow]no: `pa mcp login {escape(item.name)}`[/yellow]"
    if item.auth == "client_credentials":
        return "as itself"  # nobody to sign in: it presents its own credentials
    return "-"


def _list_servers() -> None:
    with opened() as agent:
        summaries = agent.mcp.summaries()
        if not summaries:
            say(
                "[dim]No MCP servers yet. Add one with `pa mcp add NAME -- COMMAND ARGS...` "
                "or `pa mcp add NAME --url https://...`.[/dim]"
            )
            return
        signs = any(item.auth != "none" for item in summaries)
        rows = table("name", "kind", "runs", "state", "reviewed", *(["sign-in"] if signs else []))
        for item in summaries:
            if item.reviewed_tools:
                reviewed = f"{item.reviewed_tools} tool(s)"
            elif item.pin == "auto":
                reviewed = "accepted on first connection"
            else:
                reviewed = f"[yellow]no: run `pa mcp trust {escape(item.name)}`[/yellow]"
            rows.add_row(
                escape(item.name),
                item.transport,
                escape(item.target if len(item.target) <= 60 else item.target[:59] + "…"),
                "on" if item.enabled else "off",
                reviewed,
                *([_sign_in_cell(item)] if signs else []),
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
    with opened() as agent:
        report = _look(agent, name)
        if not report.tools:
            say(f"{escape(name)} is working but offers no tools.")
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
        if report.has_resources or report.has_prompts:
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
    with opened() as agent:
        report = _look(agent, name)
        facts = report.facts
        cfg = agent.mcp.state_of(name)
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
        rows.add_row("protocol", f"{escape(facts.protocol)} ({era})")
        offered = sum(1 for t in report.tools if t.offered)
        rows.add_row(
            "tools",
            f"{len(report.tools)} listed, {offered} offered to the model" if facts.tools else no,
        )
        empty = "[dim]declared, nothing there[/dim]"
        rows.add_row("resources", yes if report.has_resources else empty if facts.resources else no)
        rows.add_row("prompts", yes if report.has_prompts else empty if facts.prompts else no)
        rows.add_row("completions", yes if facts.completions else no)
        rows.add_row("logging", yes if facts.logging else no)
        if facts.list_changed:
            how = "a change stream" if facts.modern and conf.listen else "notices"
            rows.add_row(
                "tells when lists change", f"{', '.join(sorted(facts.list_changed))} ({how})"
            )
        if facts.extensions:
            rows.add_row(
                "extensions", escape(", ".join(clean_text(e, 80) for e in facts.extensions))
            )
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
        allowed.add_row("folders", ", ".join(conf.roots) if conf.roots else "none listed")
        allowed.add_row(
            "long-running tasks",
            ("on" if facts.tasks else "not offered by this server") if conf.tasks else "off",
        )
        if conf.auth == "oauth":
            allowed.add_row("sign-in", "signed in" if agent.mcp.signed_in(name) else "not yet")
        elif conf.auth == "client_credentials":
            allowed.add_row("sign-in", "as itself, with its own credentials")
        console.print(allowed)
        if facts.instructions:
            say(
                "[dim]The server's own instructions for using it (the model is not given these):[/dim]"
            )
            say(_server_words(facts.instructions, 1_200))


@app.command("resources")
def resources(name: NameArg) -> None:
    """Connect to a server and list the resources (documents, records, files) it exposes."""
    with opened() as agent:

        async def work(conn: Connection) -> str:
            if not conn.facts.resources:
                return ""
            listing = await conn.list_resources()
            try:
                templates = (await conn.list_resource_templates()).resource_templates
            except Exception:
                templates = []
            return render_resources(
                listing.resources, templates, next_cursor=listing.next_cursor, room=SHOWN_CHARS
            )

        _, text = _use(agent, name, work)
        if not text:
            say(f"{escape(name)} exposes no resources.")
            return
        say(escape(text))
        say(f"[dim]Read one: `pa mcp read {escape(name)} ADDRESS`.[/dim]")


@app.command("read")
def read(
    name: NameArg, uri: Annotated[str, typer.Argument(help="The resource's address.")]
) -> None:
    """Connect to a server and print one of its resources."""
    with opened() as agent:

        async def work(conn: Connection) -> str:
            if not conn.facts.resources:
                return ""
            return render_contents(await conn.read_resource(uri), room=SHOWN_CHARS).text

        _, text = _use(agent, name, work)
        if not text:
            fail(f"{name} exposes no resources.")
        say(escape(text))


@app.command("prompts")
def prompts(name: NameArg) -> None:
    """Connect to a server and list its prompt templates."""
    with opened() as agent:

        async def work(conn: Connection) -> str:
            if not conn.facts.prompts:
                return ""
            found = await conn.list_prompts()
            return render_prompts(found.prompts, next_cursor=found.next_cursor, room=SHOWN_CHARS)

        _, text = _use(agent, name, work)
        if not text:
            say(f"{escape(name)} has no prompt templates.")
            return
        say(escape(text))
        say(f"[dim]Fill one in: `pa mcp prompt {escape(name)} PROMPT --arg NAME=VALUE`.[/dim]")


@app.command("prompt")
def prompt(
    name: NameArg,
    prompt_name: Annotated[str, typer.Argument(help="The prompt template's name.")],
    arg: Annotated[
        list[str] | None, typer.Option("--arg", "-a", help="NAME=VALUE for the template.")
    ] = None,
) -> None:
    """Connect to a server and show one prompt template, filled in."""
    values: dict[str, str] = {}
    for item in arg or []:
        key, has_value, value = item.partition("=")
        if not has_value or not key:
            fail(f"An argument needs a value: {item} (NAME=VALUE).", code=USAGE)
        values[key] = value
    with opened() as agent:

        async def work(conn: Connection) -> str:
            if not conn.facts.prompts:
                return ""
            return render_prompt(
                await conn.get_prompt(prompt_name, values or None), room=SHOWN_CHARS
            ).text

        _, text = _use(agent, name, work)
        if not text:
            fail(f"{name} has no prompt templates.")
        say(escape(text))


# ---- sign-in ------------------------------------------------------------------------------
# ---- 登录 ----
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
    with opened() as agent:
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

        already = agent.mcp.signed_in(name)
        shown: list[str] = []

        def show(address: str) -> None:
            shown.append(address)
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
            from personal_agent.plugins.mcp_auth import read_line  # the SDK loads only here

            try:
                return await agent.mcp.login(
                    name,
                    show=show,
                    open_browser=not no_browser,
                    ask=read_line if paste else None,
                )
            finally:
                await agent.stop_services()

        if by_itself:
            say(f"Checking the credentials {escape(name)} signs in with ...")
        elif already:
            say(f"Already signed in to {escape(name)}; checking that it still works ...")
        else:
            say(f"Signing in to {escape(name)} ...")
        try:
            facts = asyncio.run(go())
        except Exception as exc:
            from personal_agent.plugins.mcp_conn import describe_error  # the SDK loads only here

            fail("Could not sign in:", escape(describe_error(exc, state.config.connect_timeout_s)))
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


@app.command("logout")
def logout(name: NameArg) -> None:
    """Forget the sign-in to a server."""
    with opened() as agent:
        if name not in agent.mcp.names():
            fail(f"No MCP server called {name}.", "See `pa mcp list`.")
        if agent.mcp.logout(name):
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
def trust(name: NameArg, yes: Yes = False) -> None:
    """Read what a server's tools say about themselves, and accept them."""
    with opened() as agent:
        report = _look(agent, name)
        reviewable = [t for t in report.tools if not t.filtered]
        if not reviewable:
            if report.has_resources or report.has_prompts:
                fail(
                    f"{name} offers no tools to review, only resources or prompts.",
                    'Set pin = "auto" for it in config.toml; they are fenced as outside content.',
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
        count = agent.mcp.pin(name, report)
        say(
            f"[green]Reviewed {count} tool(s).[/green] A running agent picks this up on its "
            "next run; any change to a definition later will ask you again."
        )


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
    auto: Annotated[
        bool,
        typer.Option(
            "--accept-first-listing", help="Trust the tools it lists on first connection."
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
    """Add a server to config.toml. Its tools stay off until you review them."""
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
            fail(f"A header needs a value: {item} (Name=Value).", code=USAGE)
        headers[key.strip()] = value
    if headers:
        entry["headers"] = headers
    if read_only:
        entry["read_only"] = list(read_only)
    if auto:
        entry["pin"] = "auto"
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
        say(
            f"Next: `pa mcp tools {escape(name)}` shows what it offers, "
            f"`pa mcp trust {escape(name)}` reviews it and switches its tools on."
        )


@app.command("remove")
def remove(name: NameArg, yes: Yes = False) -> None:
    """Take a server out of config.toml and forget what you reviewed of it."""
    with opened() as agent:
        if name not in agent.mcp.names():
            fail(f"No MCP server called {name}.")
        if not yes and not typer.confirm(f"Remove the MCP server {name}?", default=False):
            say("Kept.")
            raise typer.Exit(1)
        try:
            removed = remove_server(agent.paths.config_file, name)
        except ConfigEditError as exc:
            fail("Not removed:", str(exc))
        if not removed:
            fail(f"{name} is not in {agent.paths.config_file}.")
        agent.mcp.pins.forget(name)
        say(f"Removed {escape(name)}. A running agent stops using it when restarted.")
