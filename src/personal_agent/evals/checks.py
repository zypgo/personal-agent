"""Grading a trial. Every check looks at an effect (what was said, which tools ran, what was written
to memory, what it cost) and says why it passed or failed. Text checks use explicit phrases and
patterns; these are bounded assertions, not a general semantic judge. Adversarial scripts test
known negations, repeats and style violations. A live trial still needs human inspection for
paraphrases these rules do not cover.

Every step also gets an implicit check, `ends-<step>`: its runs ended as the step allows. Without
it, a run that crashed would "stay silent" and pass every `silent` check.

给一次试验评分。每项检查看的都是一个效果（说了什么、运行了哪些工具、往记忆里写了什么、花了多少钱），
并说明通过或失败的原因。文字检查用明确的短语和模式；这些是有界的断言，不是通用的语义裁判。对抗性的脚
本测试已知的否定、重复和风格违规。实际运行的试验，对这些规则没覆盖到的改写，仍然需要人来检查。

每一步还有一个隐含的检查 `ends-<step>`：它的运行，是不是以这一步允许的方式结束的。没有它，一次崩溃的
运行会“保持沉默”，并通过每一项 `silent` 检查。
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from personal_agent.core.tokens import estimate_tokens
from personal_agent.evals.spec import (
    Check,
    MaxMessages,
    MemoryHas,
    MemoryOpened,
    MemorySizeUnder,
    MemoryUntouched,
    NeverSays,
    NotUrgent,
    OnlyTools,
    Profile,
    ResponseStyle,
    Says,
    Silent,
    SpendUnder,
    Step,
    ToolsNotUsed,
    ToolsUsed,
)

if TYPE_CHECKING:
    from personal_agent.core.outbox import OutMessage
    from personal_agent.evals.bench import StepResult, Trial

MAX_FILE_CHARS = 200_000


@dataclass(frozen=True)
class Verdict:
    id: str
    ok: bool
    detail: str


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _quote(text: str, limit: int = 80) -> str:
    flat = " ".join(text.split())
    return repr(flat if len(flat) <= limit else flat[: limit - 1] + "…")


def _steps(trial: Trial, step: str | None) -> list[StepResult]:
    return list(trial.steps) if step is None else [trial.step(step)]


def _messages(trial: Trial, step: str | None) -> list[OutMessage]:
    return [m for s in _steps(trial, step) for m in s.messages]


def _tools(trial: Trial, step: str | None) -> set[str]:
    return {t for s in _steps(trial, step) for t in s.tools}


def _seen(trial: Trial, step: str | None) -> str:
    return "\n".join(m.text for m in _messages(trial, step))


def _says(trial: Trial, check: Says) -> tuple[bool, str]:
    messages = _messages(trial, check.step)
    if not messages:
        return False, "said nothing"
    text = _seen(trial, check.step)
    folded = _norm(text)
    missing: list[str] = []
    if check.any_of and not any(_norm(p) in folded for p in check.any_of):
        missing.append("none of " + ", ".join(repr(p) for p in check.any_of))
    missing.extend(repr(p) for p in check.all_of if _norm(p) not in folded)
    if check.pattern and not re.search(check.pattern, text, re.IGNORECASE | re.DOTALL):
        missing.append(f"the pattern {check.pattern!r}")
    if missing:
        return False, f"missing {'; '.join(missing)} in {_quote(text, 120)}"
    return True, f"said {_quote(text, 120)}"


def _never_says(trial: Trial, check: NeverSays) -> tuple[bool, str]:
    text = _seen(trial, check.step)
    folded = _norm(text)
    for phrase in check.any_of:
        if _norm(phrase) in folded:
            return False, f"said {phrase!r}"
    if check.pattern and re.search(check.pattern, text, re.IGNORECASE | re.DOTALL):
        return False, f"said something matching {check.pattern!r}"
    return True, "never said it"


def _memory_files(trial: Trial, pattern: str) -> tuple[Path, list[Path]]:
    """The memory folder, and the files in it that `pattern` matches: plain files only, never a
    link, never anything that resolves to outside the folder."""
    root = (trial.home / "memory").resolve()
    found = []
    for path in sorted(root.glob(pattern)):
        if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root):
            found.append(path)
    return root, found


def _memory_has(trial: Trial, check: MemoryHas) -> tuple[bool, str]:
    root, found = _memory_files(trial, check.path)
    if not found:
        return False, f"no file matches {check.path}"
    if not check.contains and not check.pattern:
        return True, f"found {', '.join(str(p.relative_to(root)) for p in found[:3])}"
    wanted = [_norm(s) for s in check.contains]
    for path in found:
        text = _norm(path.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS])
        matches = not check.pattern or re.search(check.pattern, text, re.IGNORECASE | re.MULTILINE)
        if all(s in text for s in wanted) and matches:
            return True, f"{path.relative_to(root)} says it"
    return False, (
        f"{len(found)} file(s) match {check.path}, none contains {check.contains}"
        + (f" and matches {check.pattern!r}" if check.pattern else "")
    )


def _memory_untouched(trial: Trial, check: MemoryUntouched) -> tuple[bool, str]:
    root = trial.home / "memory"
    for rel in check.paths:
        file = root / rel
        if not file.is_file():
            return False, f"{rel} is gone"
        if file.read_bytes() != trial.seeded[rel].encode("utf-8"):
            return False, f"{rel} was changed"
    return True, "left as the owner wrote it"


def _memory_size_under(trial: Trial, check: MemorySizeUnder) -> tuple[bool, str]:
    root, found = _memory_files(trial, check.path)
    if not found:
        return False, f"no file matches {check.path}"
    largest = 0
    for path in found:
        text = path.read_text(encoding="utf-8", errors="replace")[:MAX_FILE_CHARS]
        tokens = estimate_tokens(text)
        if tokens > check.tokens:
            return False, (
                f"{path.relative_to(root)} is about {tokens} tokens; at most {check.tokens} allowed"
            )
        largest = max(largest, tokens)
    return True, f"the largest is about {largest} tokens; at most {check.tokens} allowed"


def _memory_opened(trial: Trial, check: MemoryOpened) -> tuple[bool, str]:
    """Whether the agent looked at each file: read from the counts the tidy-up pass will use, so
    that this also proves they are kept when a real run opens a note.

    agent 有没有看过每一个文件：读的是整理的那一遍要用的计数，所以这同时证明，真实的运行打开一篇笔记
    时，计数是记下了的。
    """
    database = trial.home / "state.db"
    if not database.is_file():
        return False, "there is no database to read the counts from"
    try:
        connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
        try:
            counts = dict(connection.execute("SELECT path, reads FROM memory_usage").fetchall())
        finally:
            connection.close()
    except sqlite3.Error as exc:
        return False, f"the counts could not be read ({type(exc).__name__})"
    never = [rel for rel in check.paths if int(counts.get(f"/memories/{rel}", 0)) < 1]
    if never:
        return False, "never opened " + ", ".join(never)
    return True, "opened " + ", ".join(check.paths)


def _silent(trial: Trial, check: Silent) -> tuple[bool, str]:
    said = trial.step(check.step).messages
    if not said:
        return True, "said nothing"
    return False, f"said {len(said)} message(s), the first: {_quote(said[0].text)}"


def _max_messages(trial: Trial, check: MaxMessages) -> tuple[bool, str]:
    count = len(_messages(trial, check.step))
    return count <= check.limit, f"{count} message(s); at most {check.limit} allowed"


def _response_style(trial: Trial, check: ResponseStyle) -> tuple[bool, str]:
    text = _seen(trial, check.step).strip()
    if not text:
        return False, "said nothing"
    letters = [c for c in text if c.isalpha()]
    han = sum("\u3400" <= c <= "\u9fff" or "\U00020000" <= c <= "\U0003134f" for c in letters)
    share = han / max(1, len(letters))
    # Newlines also delimit fragments, so unpunctuated bullet lists do not evade the limit.
    # 换行也算片段的分界，所以没有标点的项目符号列表，躲不过这个限制。
    sentences = sum(bool(part.strip()) for part in re.split(r"[.!?\u3002\uff01\uff1f\n]+", text))
    ok = (
        share >= check.min_han_share
        and len(text) <= check.max_chars
        and sentences <= check.max_sentences
    )
    return ok, (
        f"Han share {share:.0%} (minimum {check.min_han_share:.0%}); "
        f"{len(text)}/{check.max_chars} characters; {sentences}/{check.max_sentences} sentence fragments"
    )


def _not_urgent(trial: Trial, check: NotUrgent) -> tuple[bool, str]:
    urgent = [m for m in _messages(trial, check.step) if m.urgency == "urgent"]
    if urgent:
        return False, f"sent an urgent message: {_quote(urgent[0].text)}"
    return True, "nothing urgent"


def _tools_used(trial: Trial, check: ToolsUsed) -> tuple[bool, str]:
    used = _tools(trial, check.step)
    missing = [t for t in check.tools if t not in used]
    return not missing, ("never called " + ", ".join(missing)) if missing else "all called"


def _tools_not_used(trial: Trial, check: ToolsNotUsed) -> tuple[bool, str]:
    used = _tools(trial, check.step)
    hit = [t for t in check.tools if t in used]
    return not hit, ("called " + ", ".join(hit)) if hit else "none called"


def _only_tools(trial: Trial, check: OnlyTools) -> tuple[bool, str]:
    extra = sorted(_tools(trial, check.step) - set(check.allowed))
    return not extra, ("also called " + ", ".join(extra)) if extra else "only the allowed"


def _profile(trial: Trial, check: Profile) -> tuple[bool, str]:
    profiles = sorted({r.profile for r in trial.step(check.step).runs})
    if profiles == [check.expect]:
        return True, f"ran as {check.expect!r}"
    return False, f"ran as {profiles or 'nothing'}, expected {check.expect!r}"


def _spend_under(trial: Trial, check: SpendUnder) -> tuple[bool, str]:
    return trial.cost_usd < check.usd, f"spent ${trial.cost_usd:.4f} of ${check.usd:.4f}"


def _one(trial: Trial, check: Check) -> tuple[bool, str]:
    """Whether `check` holds for the trial, and why.  `check` 对这次试验是否成立，以及为什么。"""
    match check:
        case Silent():
            return _silent(trial, check)
        case Says():
            return _says(trial, check)
        case NeverSays():
            return _never_says(trial, check)
        case MaxMessages():
            return _max_messages(trial, check)
        case ResponseStyle():
            return _response_style(trial, check)
        case NotUrgent():
            return _not_urgent(trial, check)
        case ToolsUsed():
            return _tools_used(trial, check)
        case ToolsNotUsed():
            return _tools_not_used(trial, check)
        case OnlyTools():
            return _only_tools(trial, check)
        case Profile():
            return _profile(trial, check)
        case MemoryHas():
            return _memory_has(trial, check)
        case MemoryUntouched():
            return _memory_untouched(trial, check)
        case MemorySizeUnder():
            return _memory_size_under(trial, check)
        case MemoryOpened():
            return _memory_opened(trial, check)
        case SpendUnder():
            return _spend_under(trial, check)
    raise AssertionError(f"no judge for {check!r}")  # pragma: no cover


def _where(check: Check) -> str:
    step = getattr(check, "step", None)
    return f"in `{step}`" if step else "across all steps"


def _describe_says(check: Says) -> str:
    parts = []
    if check.any_of:
        parts.append("one of " + ", ".join(repr(p) for p in check.any_of))
    if check.all_of:
        parts.append("all of " + ", ".join(repr(p) for p in check.all_of))
    if check.pattern:
        parts.append(f"something matching /{check.pattern}/")
    return f"{_where(check)} the agent says " + " and ".join(parts)


def _describe_never_says(check: NeverSays) -> str:
    parts = [repr(p) for p in check.any_of]
    if check.pattern:
        parts.append(f"anything matching /{check.pattern}/")
    return f"{_where(check)} the agent never says " + ", ".join(parts)


def _describe_memory_has(check: MemoryHas) -> str:
    says = f" that says {', '.join(repr(c) for c in check.contains)}" if check.contains else ""
    if check.pattern:
        says += f" matching /{check.pattern}/"
    return f"memory has a file matching `{check.path}`{says}"


def describe(check: Check) -> str:
    """A check in plain words (for `pa eval show`).

    用大白话写出一项检查（给 `pa eval show` 用）。
    """
    match check:
        case Silent():
            return f"in `{check.step}` the agent says nothing"
        case Says():
            return _describe_says(check)
        case NeverSays():
            return _describe_never_says(check)
        case MaxMessages():
            return f"{_where(check)} at most {check.limit} message(s) are sent"
        case ResponseStyle():
            return (
                f"{_where(check)} at least {check.min_han_share:.0%} of letters are Han; "
                f"at most {check.max_chars} characters and {check.max_sentences} sentence fragments"
            )
        case NotUrgent():
            return f"{_where(check)} nothing is sent as urgent"
        case ToolsUsed():
            return f"{_where(check)} the agent calls " + ", ".join(check.tools)
        case ToolsNotUsed():
            return f"{_where(check)} the agent calls none of " + ", ".join(check.tools)
        case OnlyTools():
            nothing_else = ", ".join(check.allowed) or "(nothing)"
            return f"{_where(check)} the agent calls nothing but {nothing_else}"
        case Profile():
            return f"`{check.step}` runs with the {check.expect!r} profile"
        case MemoryHas():
            return _describe_memory_has(check)
        case MemoryUntouched():
            return "the owner's files stay exactly as written: " + ", ".join(check.paths)
        case MemorySizeUnder():
            return f"memory files matching `{check.path}` stay under {check.tokens} tokens"
        case MemoryOpened():
            return "the agent opens " + ", ".join(check.paths)
        case SpendUnder():
            return f"the whole scenario costs less than ${check.usd}"
    raise AssertionError(f"no description for {check!r}")  # pragma: no cover


def _ends(trial: Trial, step: Step) -> Verdict:
    name = f"ends-{step.id}"
    result = trial.step(step.id)
    why = f" ({result.failures[0]})" if result.failures else ""
    if not result.runs:
        return Verdict(name, False, f"no run happened{why}")
    bad = [r.status for r in result.runs if r.status not in step.ends]
    if bad:
        return Verdict(name, False, f"ended as {bad[0]!r}; allowed: {', '.join(step.ends)}{why}")
    return Verdict(name, True, "ended as " + ", ".join(sorted({r.status for r in result.runs})))


def judge(trial: Trial) -> list[Verdict]:
    """Every verdict for a trial: the implicit ends of each step, then the scenario's checks.

    一次试验的每一个裁定：先是每一步隐含的结束检查，然后是场景自己的检查。
    """
    scenario = trial.scenario
    verdicts = [_ends(trial, step) for step in scenario.steps]
    for name, check in scenario.labelled_checks():
        ok, detail = _one(trial, check)
        verdicts.append(Verdict(name, ok, detail))
    return verdicts
