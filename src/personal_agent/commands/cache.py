"""`pa cache`: what the provider's prompt cache saved, and where it did not read.

`pa cache`：提供方的提示词缓存省了多少，以及哪里没读到。
"""

from __future__ import annotations

import json
from typing import Annotated

import typer

from personal_agent.commands.common import console, opened, say, table, warn
from personal_agent.core.cachereport import MEANING, Report, Tally, build_report

app = typer.Typer(help="What the prompt cache saved.", no_args_is_help=True)


def _tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M"
    if count >= 10_000:
        return f"{count / 1000:.0f}K"
    if count >= 1000:
        return f"{count / 1000:.1f}K"
    return str(count)


def _usd(amount: float) -> str:
    return f"${amount:,.2f}" if amount >= 0.01 or amount == 0 else f"${amount:.4f}"


def _percent(share: float) -> str:
    return f"{share * 100:.0f}%"


def _row(label: str, tally: Tally) -> list[str]:
    return [
        label,
        str(tally.requests),
        _tokens(tally.input_tokens),
        _percent(tally.read_share) if tally.input_tokens else "-",
        _tokens(tally.written_tokens) if tally.written_tokens else "-",
        _usd(tally.cost_usd),
        _usd(tally.uncached_usd),
    ]


def _tallies(title: str, groups: dict[str, Tally], *, even_one: bool = False) -> None:
    """A table with one row per group; with a single group it only repeats the total, so it is left
    out unless the name of that group is itself the news.

    每组一行的表；只有一组时它只是把合计重复一遍，所以省略，除非那一组的名字本身就是消息。
    """
    if not groups or (len(groups) == 1 and not even_one):
        return
    say(f"\n[bold]{title}[/bold]")
    out = table("", "requests", "input", "read", "written", "cost", "without cache")
    for name, tally in sorted(groups.items(), key=lambda kv: -kv[1].cost_usd):
        out.add_row(*_row(name, tally))
    console.print(out)


def render(report: Report, days: float) -> None:
    total = report.total
    say(f"[bold]Prompt cache, last {days:g} day{'s' if days != 1 else ''}[/bold]")
    if not total.requests and not total.cost_usd:
        say("Nothing to report: no model calls in this period.")
        return
    out = table("", "requests", "input", "read", "written", "cost", "without cache")
    out.add_row(*_row("all", total))
    console.print(out)
    if total.saved_usd > 0.005:
        say(
            f"\nReading from the cache saved about {_usd(total.saved_usd)} "
            f"({_percent(total.saved_usd / total.uncached_usd)} of what it would have cost)."
        )
    if report.fast_requests:
        say(
            f"Fast mode answered {report.fast_requests} of the requests; the premium for it is "
            f'about {_usd(report.fast_premium_usd)} of that cost (`service_tier = "default"` in '
            "[model] turns it off)."
        )
    _tallies("By kind of call", report.by_source)
    _tallies("By model", report.by_model)
    _tallies(
        "The agent's own requests, by how the start of the prompt was laid out",
        report.by_layout,
        even_one=True,
    )

    if report.judged:
        say(
            f"\n[bold]Reads that came up short[/bold] ({sum(m.requests for m in report.misses)} "
            f"of {report.judged} judged requests)"
        )
        if report.misses:
            out = table("reason", "requests", "paid again", "extra cost", "")
            for miss in report.misses:
                out.add_row(
                    miss.reason,
                    str(miss.requests),
                    _tokens(miss.lost_tokens) if miss.lost_tokens else "-",
                    _usd(miss.extra_usd) if miss.extra_usd else "-",
                    MEANING.get(miss.reason, ""),
                )
            console.print(out)
        else:
            say("None: every request that could read from the cache did.")
        avoidable = report.avoidable
        if avoidable:
            warn(
                "Reasons other than cold, idle, summary and window are changes nobody meant: "
                + ", ".join(m.reason for m in avoidable)
                + "."
            )
    else:
        say(
            "\nNo request in this period was judged yet (the ledger only starts with the "
            "version that added this command)."
        )
    if report.unpriced_requests:
        say(
            f"\n{report.unpriced_requests} request(s) have a model the price list does not know "
            "(or were written before the ledger knew); they count at what they cost and claim "
            "no saving."
        )


@app.command("report")
def report_(
    days: Annotated[float, typer.Option("--days", min=0.01, help="How many days back.")] = 7.0,
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")] = False,
) -> None:
    """What the cache saved over the last few days, and why some requests did not read from it."""
    with opened() as agent:
        until = agent.clock.now()
        built = build_report(agent.db, since=until - days * 86400, until=until)
    if as_json:
        typer.echo(json.dumps(built.to_json(), ensure_ascii=False, indent=2))
        return
    render(built, days)
