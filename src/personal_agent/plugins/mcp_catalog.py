"""Bounded catalog reads on an already-open MCP connection.

The owner and model have different grants. Every page and operation, including a
continuation of a previous listing, is checked against the original caller.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import unicodedata
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import mcp_types as types

from personal_agent.plugins import mcp_conn
from personal_agent.plugins.mcp_convert import LIST_ITEMS, clean_text
from personal_agent.plugins.mcp_skills import SkillItem, SkillPreview

MAX_PAGE_CHARS = 65_536
MAX_CURSORS = 128
MAX_CURSOR_CHARS = 4096
MAX_REF_S = 300
MAX_SKILL_BYTES = 65_536
MAX_PREFIX = 256


class McpAccessError(Exception):
    """A local error that is safe to pass to an interface."""

    def __init__(self, code: str, *, timed_out: bool = False) -> None:
        self.timed_out = timed_out
        self.code = (
            code
            if code
            in {
                "disabled",
                "unsupported",
                "review_required",
                "stale",
                "invalid",
                "invalid_cursor",
                "limit",
                "too_large",
                "integrity",
                "unavailable",
            }
            else "unavailable"
        )
        super().__init__(self.code)


@dataclass(frozen=True)
class McpPage:
    items: tuple[Any, ...]
    next_cursor: str | None = None
    truncated: bool = False


@dataclass(frozen=True)
class _Continuation:
    kind: str
    scope: str
    expires: float
    path: tuple[str, ...] = field(repr=False)
    traversal: str = ""


@dataclass
class CatalogState:
    """In-memory references only. Replaced as a unit with the listing generation."""

    pages: dict[str, _Continuation] = field(default_factory=dict, repr=False)
    skills: list[SkillItem] = field(default_factory=list, repr=False)
    traversal: str = ""
    complete: bool = False


def _text(value: str, limit: int, *, empty: bool = False) -> None:
    if (
        not isinstance(value, str)
        or len(value) > limit
        or (not empty and not value.strip())
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise McpAccessError("invalid")


async def _fetch(
    conn: mcp_conn.Connection, kind: str, path: tuple[str, ...], check: Callable[[], None]
) -> tuple[tuple[Any, ...], str | None, bool]:
    """Fetch one raw page, without inferring absence from errors or empty continuations."""
    if len(path) >= mcp_conn.MAX_LIST_PAGES:
        raise McpAccessError("limit")
    cursor = path[-1] if path else None
    entries: list[Any] | tuple[Any, ...]
    with mcp_conn.request_guard(check):
        if kind == "resources":
            resources = await conn.list_resources(cursor)
            entries, following = resources.resources, resources.next_cursor
        elif kind == "templates":
            templates = await conn.list_resource_templates(cursor)
            entries, following = templates.resource_templates, templates.next_cursor
        elif kind == "prompts":
            prompts = await conn.list_prompts(cursor)
            entries, following = prompts.prompts, prompts.next_cursor
        elif kind == "skills":
            skills = await conn.list_skills(cursor)
            entries, following = skills.items, skills.next_cursor
        else:
            raise McpAccessError("invalid")
    if following is not None and (
        not isinstance(following, str)
        or not following
        or len(following) > MAX_CURSOR_CHARS
        or following in path
    ):
        raise McpAccessError("invalid_cursor")
    if not isinstance(entries, list | tuple):
        raise McpAccessError("invalid")
    items = []
    remaining = MAX_PAGE_CHARS
    for entry in entries[:LIST_ITEMS]:
        size = (
            len(entry.name) + len(entry.description) + len(entry.uri) + len(entry.digest or "")
            if isinstance(entry, SkillItem)
            else len(entry.model_dump_json())
        )
        remaining -= size
        if remaining < 0:
            break
        items.append(entry)
    clipped = len(items) < len(entries)
    return tuple(items), following, clipped


async def probe(conn: mcp_conn.Connection, kind: str, check: Callable[[], None]) -> bool:
    """Stop on the first visible item. Absence needs a terminal page."""
    path: tuple[str, ...] = ()
    while True:
        items, cursor, clipped = await _fetch(conn, kind, path, check)
        if items:
            return True
        if clipped:
            raise McpAccessError("too_large")
        if cursor is None:
            return False
        path += (cursor,)


def _variables(template: str) -> tuple[str, ...]:
    # Only expand a bounded subset of RFC 6570. Completion needs the exact
    # variable names, never values parsed out of arbitrary URLs.
    tokens = re.findall(r"\{([^{}]+)\}", template)
    if (
        not tokens
        or len(tokens) > 32
        or len(tokens) != template.count("{")
        or len(tokens) != template.count("}")
    ):
        return ()
    variables = []
    for token in tokens:
        for name in token[1:].split(",") if token[0] in "+#./;?&" else token.split(","):
            match = re.fullmatch(r"([\w.%-]{1,128})(?::[1-9]\d{0,3}|\*)?", name, re.ASCII)
            if not match:
                return ()
            variables.append(match[1])
    return tuple(variables)


def _matches(template: str, uri: str) -> bool:
    """Match simple, unambiguous path components. No URL fetching or regex from the peer."""
    if len(template) > 2048 or not _variables(template):
        return False
    parts, actual = template.split("/"), uri.split("/")
    if len(parts) != len(actual):
        return False
    values: dict[str, str] = {}
    for pattern, part in zip(parts, actual, strict=True):
        match = re.fullmatch(r"([^{}]*)\{([\w.%-]{1,128})\}([^{}]*)", pattern, re.ASCII)
        if not match:
            if part != pattern or "{" in pattern or "}" in pattern:
                return False
            continue
        prefix, key, suffix = match.groups()
        if not part.startswith(prefix) or not part.endswith(suffix):
            return False
        value = part[len(prefix) : len(part) - len(suffix)]
        if (
            not re.fullmatch(r"[\w.~\-]+", value, re.ASCII)
            or value in (".", "..")
            or values.setdefault(key, value) != value
        ):
            return False
    return True


@dataclass(frozen=True)
class CatalogAccess:
    """An ephemeral operation bound to one listing, actor, policy and live connection."""

    conn: mcp_conn.Connection
    state: CatalogState
    scope: str
    allowed: frozenset[str]
    check: Callable[[], None]
    now: Callable[[], float]
    timeout: float

    def _require(self, kind: str) -> None:
        if kind not in self.allowed:
            raise McpAccessError("unsupported")
        self.check()

    @asynccontextmanager
    async def _operation(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(self.timeout):
                with mcp_conn.request_guard(self.check):
                    yield
        except McpAccessError:
            raise
        except Exception as exc:
            cause = mcp_conn.unwrap(exc)
            code = cause.code if isinstance(cause, mcp_conn.McpOperationError) else "unavailable"
            raise McpAccessError(code, timed_out=isinstance(cause, TimeoutError)) from None

    async def page(self, kind: str, cursor: str | None) -> McpPage:
        self._require(kind)
        state = self.state
        expires = self.now() + MAX_REF_S
        path: tuple[str, ...] = ()
        traversal = ""
        if cursor is not None:
            ref = state.pages.get(cursor) if isinstance(cursor, str) else None
            if (
                not ref
                or ref.kind != kind
                or ref.scope != self.scope
                or self.now() >= ref.expires
                or (kind == "skills" and ref.traversal != state.traversal)
            ):
                raise McpAccessError("invalid_cursor")
            del state.pages[cursor]
            path, expires, traversal = ref.path, ref.expires, ref.traversal
        elif kind == "skills":
            traversal = state.traversal = secrets.token_hex(16)
            state.skills.clear()
            state.complete = False
        async with self._operation():
            while True:
                items, following, clipped = await _fetch(self.conn, kind, path, self.check)
                if following is not None and len(path) + 1 == mcp_conn.MAX_LIST_PAGES:
                    following, clipped = None, True
                if items or following is None or clipped:
                    break
                path += (following,)
        if kind == "skills":
            if traversal != state.traversal:
                raise McpAccessError("stale")
            if clipped:
                state.traversal = ""
                state.skills.clear()
                following = None
            else:
                state.skills.extend(items)
                state.complete = following is None
        token = None
        if following is not None:
            token = secrets.token_urlsafe(24)
            if len(state.pages) >= MAX_CURSORS:
                del state.pages[next(iter(state.pages))]
            state.pages[token] = _Continuation(
                kind, self.scope, expires, (*path, following), traversal
            )
        return McpPage(items, token, clipped)

    async def _entries(self, kind: str) -> AsyncIterator[Any]:
        """A complete, bounded traversal for unique target checks. No new public cursors."""
        self._require(kind)
        path: tuple[str, ...] = ()
        while True:
            items, following, clipped = await _fetch(self.conn, kind, path, self.check)
            if clipped:
                raise McpAccessError("limit")
            for item in items:
                yield item
            if following is None:
                return
            path += (following,)

    async def _target(self, kind: str, target: str) -> Any:
        _text(target, 2048)
        found = None
        async for item in self._entries(kind):
            key = item.name if kind == "prompts" else item.uri_template
            if key == target:
                if found is not None:
                    raise McpAccessError("invalid")
                found = item
        if found is None:
            raise McpAccessError("invalid")
        return found

    async def read_resource(self, uri: str) -> types.ReadResourceResult:
        _text(uri, 2048)
        async with self._operation():
            matches = 0
            if "resources" in self.allowed:
                async for resource in self._entries("resources"):
                    if str(resource.uri) == uri:
                        matches += 1
            if not matches and "templates" in self.allowed:
                async for template in self._entries("templates"):
                    if _matches(template.uri_template, uri):
                        matches += 1
            if matches != 1:
                raise McpAccessError("invalid")
            self.check()
            return await self.conn.read_resource(uri)

    async def get_prompt(
        self, prompt: str, arguments: dict[str, str] | None
    ) -> types.GetPromptResult:
        self._require("prompts")
        if arguments is not None and (
            not isinstance(arguments, dict)
            or len(arguments) > 64
            or any(
                not isinstance(k, str) or not isinstance(v, str) or len(v) > 4096
                for k, v in arguments.items()
            )
        ):
            raise McpAccessError("invalid")
        arguments = None if arguments is None else dict(arguments)
        async with self._operation():
            item = await self._target("prompts", prompt)
            params = item.arguments or ()
            names = {a.name for a in params}
            supplied = set(arguments or {})
            if (
                len(names) != len(params)
                or not supplied <= names
                or any(a.required and a.name not in supplied for a in params)
            ):
                raise McpAccessError("invalid")
            self.check()
            return await self.conn.get_prompt(prompt, arguments)

    async def complete(
        self, kind: str, target: str, argument: str, value: str
    ) -> mcp_conn.CompletionPage:
        self._require("completions")
        if kind not in ("prompt", "template"):
            raise McpAccessError("invalid")
        _text(argument, 128)
        _text(value, MAX_PREFIX, empty=True)
        async with self._operation():
            item = await self._target(f"{kind}s", target)
            names = (
                [p.name for p in item.arguments or ()] if kind == "prompt" else _variables(target)
            )
            if names.count(argument) != 1:
                raise McpAccessError("invalid")
            self.check()
            page = await self.conn.complete(kind, target, argument, value)
            if len(page.values) > 100:
                raise McpAccessError("limit")
            if not isinstance(page.has_more, bool) or any(
                not isinstance(v, str) for v in page.values
            ):
                raise McpAccessError("invalid")
            remaining = MAX_PAGE_CHARS
            values = []
            for candidate in page.values:
                remaining -= len(candidate)
                if remaining < 0:
                    break
                values.append(candidate)
            return mcp_conn.CompletionPage(
                tuple(values), page.has_more or len(values) < len(page.values)
            )

    async def preview_skill(self, uri: str) -> SkillPreview:
        self._require("skills")
        _text(uri, 2048)
        state = self.state
        if not state.complete:
            raise McpAccessError("limit")
        # Ambiguity anywhere in the actual, fully enumerated listing disqualifies
        # preview. Do not try an alternative URI with the same display name.
        names = {
            unicodedata.normalize("NFKC", clean_text(s.name, 80)).casefold() for s in state.skills
        }
        if (
            "" in names
            or len(names) != len(state.skills)
            or len({s.uri for s in state.skills}) != len(state.skills)
        ):
            raise McpAccessError("invalid")
        selected = next((s for s in state.skills if s.uri == uri), None)
        if (
            not selected
            or not isinstance(selected.digest, str)
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", selected.digest)
            or type(selected.size) is not int
            or selected.size < 0
        ):
            raise McpAccessError("integrity")
        if selected.size > MAX_SKILL_BYTES:
            raise McpAccessError("too_large")
        traversal = state.traversal
        async with self._operation():
            preview = await self.conn.preview_skill(uri)
            if (
                state.traversal != traversal
                or preview.name != selected.name
                or preview.size != selected.size
                or preview.digest != selected.digest
                or type(preview.size) is not int
                or len(preview.text.encode()) != preview.size
                or f"sha256:{hashlib.sha256(preview.text.encode()).hexdigest()}" != selected.digest
            ):
                raise McpAccessError("integrity")
            return preview
