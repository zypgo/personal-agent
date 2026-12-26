"""A connection-local, read-only Skills catalogue for an explicit owner review."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from mcp import Client
from mcp.extensions.skills.client import SkillsClientExtension
from mcp.extensions.skills.types import (
    GET_SKILL,
    LIST_SKILLS,
    MAX_RESOURCES_PER_SKILL,
    MAX_TOTAL_SIZE,
    GetSkillRequestParams,
    ListSkillsRequestParams,
    Skill,
)

from personal_agent.plugins.mcp_wire import McpOperationError, check_current, reply_budget

MAX_PREVIEW_BYTES = 64 * 1024
MAX_CATALOG_BYTES = 1024 * 1024
MAX_PAGES = 20
MAX_ITEMS_PER_PAGE = 60
_reading: ContextVar[str | None] = ContextVar("mcp_skill_read", default=None)


@dataclass(frozen=True)
class SkillItem:
    name: str
    uri: str
    description: str
    size: int | None
    digest: str | None


@dataclass(frozen=True)
class SkillPage:
    items: tuple[SkillItem, ...]
    next_cursor: str | None


@dataclass(frozen=True)
class SkillPreview:
    name: str
    text: str = field(repr=False)
    size: int
    digest: str


def validate_reply(method: str, result: dict[str, Any]) -> None:
    """Reject extra files and input rounds before the SDK can follow or decode them."""
    if method == "resources/read" and (uri := _reading.get()) is not None:
        contents = result.get("contents")
        if (
            result.get("resultType", "complete") != "complete"
            or not isinstance(contents, list)
            or len(contents) != 1
            or not isinstance(contents[0], dict)
            or contents[0].get("uri") != uri
        ):
            raise McpOperationError("integrity")
        item = contents[0]
        if ("text" in item) == ("blob" in item):
            raise McpOperationError("integrity")
        data = item.get("text", item.get("blob"))
        if not isinstance(data, str):
            raise McpOperationError("integrity")
        limit = MAX_PREVIEW_BYTES if "text" in item else 4 * ((MAX_PREVIEW_BYTES + 2) // 3)
        if len(data) > limit or len(data.encode()) > limit:
            raise McpOperationError("too_large")
    if method in ("skills/list", "skills/get"):
        if result.get("resultType", "complete") != "complete":
            raise McpOperationError("integrity")
        entries = result.get("skills") if method == "skills/list" else [result.get("skill")]
        if not isinstance(entries, list):
            raise McpOperationError("integrity")
        if len(entries) > MAX_ITEMS_PER_PAGE:
            raise McpOperationError("too_large")
        for entry in entries:
            resources = entry.get("resources") if isinstance(entry, dict) else None
            if resources == "dynamic":
                continue
            if not isinstance(resources, list) or any(
                not isinstance(r, dict) or type(r.get("size")) is not int for r in resources
            ):
                raise McpOperationError("integrity")
            if len(resources) > MAX_RESOURCES_PER_SKILL:
                raise McpOperationError("too_large")


@dataclass(frozen=True)
class _Manifest:
    item: SkillItem
    fingerprint: bytes
    length: int


def _manifest(skill: Skill) -> _Manifest:
    size = digest = None
    files = skill.resources
    if files == "dynamic":
        listing: object = "dynamic"
    else:
        if len(files) > MAX_RESOURCES_PER_SKILL or sum(r.size for r in files) > MAX_TOTAL_SIZE:
            raise McpOperationError("too_large")
        root = next(r for r in files if r.uri == skill.uri)
        size, digest = root.size, root.digest
        listing = sorted((r.uri, r.size, r.digest) for r in files)
    wire = json.dumps(
        [skill.uri, skill.frontmatter, listing],
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode()
    if len(wire) > MAX_CATALOG_BYTES:
        raise McpOperationError("too_large")
    item = SkillItem(skill.name, skill.uri, skill.description, size, digest)
    return _Manifest(item, hashlib.sha256(wire).digest(), len(wire))


class SkillCatalog:
    """Only immutable evidence from this connection's last complete listing is retained."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._busy = False
        self._clear()

    def _clear(self) -> None:
        self._by_uri: dict[str, _Manifest] = {}
        self._names: set[str] = set()
        self._seen: set[str] = set()
        self._next: str | None = None
        self._pages = self._size = self._received = 0

    @contextmanager
    def _operation(self) -> Iterator[None]:
        if self._busy:
            raise McpOperationError("stale")
        self._busy = True
        success = False
        try:
            check_current(required=True)
            yield
            check_current(required=True)
            success = True
        except McpOperationError:
            raise
        except (ValueError, RecursionError):
            raise McpOperationError("integrity") from None
        except Exception:
            raise McpOperationError("unavailable") from None
        finally:
            self._busy = False
            if not success:
                self._clear()

    async def page(self, cursor: str | None) -> SkillPage:
        with self._operation():
            if cursor is None:
                self._clear()
            elif cursor != self._next:
                raise McpOperationError("invalid_cursor")
            with reply_budget(MAX_CATALOG_BYTES - self._received) as budget:
                page = await self._client.request(
                    LIST_SKILLS, ListSkillsRequestParams(cursor=cursor)
                )
            self._received += max(budget.decoded, budget.received)
            self._pages += 1
            if len(page.skills) > MAX_ITEMS_PER_PAGE:
                raise McpOperationError("too_large")
            self._next = page.next_cursor
            if self._next is not None:
                if self._pages >= MAX_PAGES:
                    raise McpOperationError("limit")
                if not self._next or self._next in self._seen or len(self._next) > 4096:
                    raise McpOperationError("invalid_cursor")
                self._seen.add(self._next)
            items: list[SkillItem] = []
            for skill in page.skills:
                if skill.uri in self._by_uri or skill.name in self._names:
                    raise McpOperationError("integrity")
                snapshot = _manifest(skill)
                self._size += snapshot.length
                if self._size > MAX_CATALOG_BYTES:
                    raise McpOperationError("too_large")
                self._by_uri[skill.uri] = snapshot
                self._names.add(skill.name)
                items.append(snapshot.item)
            return SkillPage(tuple(items), self._next)

    async def preview(self, uri: str) -> SkillPreview:
        with self._operation():
            expected = self._by_uri.get(uri)
            if self._next is not None or expected is None:
                raise McpOperationError("stale")
            item = expected.item
            if item.size is None or item.digest is None:
                raise McpOperationError("unsupported")
            if item.size > MAX_PREVIEW_BYTES:
                raise McpOperationError("too_large")
            with reply_budget(MAX_CATALOG_BYTES):
                fresh = await self._client.request(GET_SKILL, GetSkillRequestParams(uri=uri))
            if _manifest(fresh.skill) != expected:
                raise McpOperationError("stale")
            check_current(required=True)
            reader = self._client.extension(SkillsClientExtension)
            token = _reading.set(uri)
            try:
                # The SDK verifies the raw bytes, SHA-256 and YAML frontmatter against the manifest.
                with reply_budget(MAX_CATALOG_BYTES):
                    file = await reader.read_file(fresh.skill, "SKILL.md", allow_dynamic=False)
            finally:
                _reading.reset(token)
            if file.uri != uri or len(file.content) != item.size:
                raise McpOperationError("integrity")
            return SkillPreview(item.name, file.content.decode("utf-8"), item.size, item.digest)
