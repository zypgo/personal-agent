"""On-demand access to a dedicated Markdown folder behind a trusted HTTPS gateway.

The plugin lists names, not filesystem metadata. The gateway must confine the share
on disk (no symlinks) and preserve preconditions. Nothing here syncs or indexes it.

按需访问可信 HTTPS 网关后的独立 Markdown 目录。插件只列名称，网关必须在磁盘上
隔离分享目录、禁止软链接并保留条件头。这里不做同步或持久化索引。
"""

from __future__ import annotations

import hmac
import re
import unicodedata
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from personal_agent.obsidian.cloud import (
    MAX_LIMIT,
    MAX_OFFSET,
    MAX_QUERY_CHARS,
    MAX_REV_CHARS,
    MAX_WRITE_BYTES,
    REMOTE_ACTIONS,
    CloudError,
    Guard,
    ambiguous_front,
    check_guard,
    private_note,
    validate_path,
    within,
)
from personal_agent.obsidian.remote_transport import NOTE_BYTES, Exchange, exchange, https_origin
from personal_agent.security.redact import find_secrets, known_secret_values
from personal_agent.security.sanitize import hides_text, strip_invisible
from personal_agent.vault import note as md

_BEARER = re.compile(r"[A-Za-z0-9._~+/-]+=*")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)
_MAX_DIRECTORIES = 12
_MAX_ENTRIES = MAX_OFFSET + MAX_LIMIT
_SETTINGS = tuple(f"PA_OBSIDIAN_REMOTE_{key}" for key in ("URL", "TOKEN", "FOLDER", "WRITE"))


def _validate(path: str, *, folder: bool) -> str:
    path = validate_path(path, folder=folder)
    # A plugin URL after an existing file can address a section or an extension
    # instead of a child. Only descend through directory entries.
    # 文件后的路径也可能指向段落或插件扩展，只沿目录项下钻。
    parts = path.split("/")
    for part in parts if folder else parts[:-1]:
        if part.casefold().endswith(".md") or part in ("heading", "block", "frontmatter"):
            raise CloudError("invalid_request")
    if any(_DEVICE.fullmatch(part) or re.search(r"~[0-9]+(?:\.|$)", part) for part in parts):
        raise CloudError("invalid_request")
    return path


@dataclass(frozen=True, slots=True, repr=False)
class _Note:
    text: str
    title: str
    tag: str

    @property
    def appendable(self) -> bool:
        return (
            bool(self.tag)
            and len(self.text.encode()) + int(not self.text.endswith("\n")) < NOTE_BYTES
        )


@dataclass(frozen=True, slots=True, repr=False)
class RemoteVault:
    _state: str
    _origin: httpx.URL | None = None
    _token: str = ""
    _folder: str = ""
    _ask: bool = False
    _exclude: tuple[str, ...] = ()
    _read_only: tuple[str, ...] = ()
    _secrets: tuple[str, ...] = ()
    _unchanged: Guard | None = None

    @classmethod
    def from_env(
        cls, environ: Mapping[str, str], *, exclude: Sequence[str], read_only: Sequence[str]
    ) -> RemoteVault:
        settings = tuple(environ.get(key, "") for key in _SETTINGS)
        if not any(settings):
            return cls("unconfigured")
        if not all(isinstance(s, str) for s in settings):
            return cls("incomplete")
        url, token, folder, write = settings
        origin = https_origin(url)
        try:
            folder = _validate(folder, folder=True)
        except CloudError:
            return cls("incomplete")
        if (
            origin is None
            or not folder
            or within(folder, exclude)
            or len(token) > 4096
            or not _BEARER.fullmatch(token)
            or (len(token) >= 8 and (token in folder or token in url))
        ):
            return cls("incomplete")
        excluded, locked = tuple(exclude), tuple(read_only)

        def unchanged() -> bool:
            return (
                settings == tuple(environ.get(key, "") for key in _SETTINGS)
                and excluded == tuple(exclude)
                and locked == tuple(read_only)
            )

        return cls(
            "configured",
            origin,
            token,
            folder,
            write == "ask" and not within(folder, read_only),
            excluded,
            locked,
            tuple(known_secret_values(environ)),
            unchanged,
        )

    def status(self) -> dict[str, Any]:
        return {
            "source": "remote",
            "state": self._state,
            "write": "ask" if self._ask else "off",
            "actions": list(REMOTE_ACTIONS) if self._origin else [],
        }

    def _ready(self, guard: Guard) -> tuple[httpx.URL, Guard]:
        check_guard(guard)
        if self._origin is None:
            raise CloudError(self._state)

        def current() -> bool:
            return guard() is True and self._unchanged is not None and self._unchanged()

        return self._origin, current

    def _unsafe(self, value: str) -> bool:
        assert self._origin is not None
        folded = value.casefold()
        return (
            self._token in value
            or self._origin.host in folded
            or self._origin.raw_host.decode("ascii") in folded
            or any(secret in value for secret in self._secrets)
            or bool(find_secrets(value))
        )

    def _path(self, path: str, *, folder: bool) -> str:
        path = _validate(path, folder=folder)
        if within(path, self._exclude) or within(f"{self._folder}/{path}", self._exclude):
            raise CloudError("forbidden")
        if self._unsafe(path):
            raise CloudError("unsafe")
        return path

    def _writable(self, path: str) -> bool:
        return (
            self._ask
            and not within(path, self._read_only)
            and not within(f"{self._folder}/{path}", self._read_only)
        )

    def _revision(self, path: str, note: _Note) -> str:
        # Only a fresh upstream read can supply If-Match. Bind the opaque client
        # revision to the share, exact note, entire content and server version.
        # 条件头只取自重新读取的上游响应。客户端版本绑定来源、路径、正文和上游版本。
        value = "\0".join((str(self._origin), self._folder, path, note.tag, note.text))
        return hmac.digest(self._token.encode(), value.encode(), "sha256").hex()

    def _parse(self, text: str) -> md.Parsed:
        normalized = text.lstrip("\ufeff").replace("\r\n", "\n")
        if (
            strip_invisible(normalized) != normalized
            or self._unsafe(text)
            or ambiguous_front(normalized)
        ):
            raise CloudError("unsafe")
        parsed = md.parse(normalized)
        if private_note(parsed):
            raise CloudError("unsafe")
        return parsed

    async def _note(self, call: Exchange, path: str) -> _Note:
        text, tag = await call.read(path)
        parsed = self._parse(text)
        title = md.title_of(parsed, path.rsplit("/", 1)[-1][:-3])
        if hides_text(title) or self._unsafe(title):
            raise CloudError("unsafe")
        return _Note(text, title, tag)

    @staticmethod
    async def _directory(call: Exchange, path: str) -> list[str]:
        files = await call.directory("")
        prefix = ""
        if path:
            for part in path.split("/"):
                if part + "/" not in files:
                    raise CloudError("not_found")
                prefix = f"{prefix}/{part}" if prefix else part
                files = await call.directory(prefix)
        return files

    async def query(
        self, action: str, *, path: str, query: str, limit: int, offset: int, guard: Guard
    ) -> dict[str, Any]:
        origin, current = self._ready(guard)
        if action not in REMOTE_ACTIONS:
            raise CloudError("unsupported")
        if (
            type(limit) is not int
            or not 1 <= limit <= MAX_LIMIT
            or type(offset) is not int
            or not 0 <= offset <= MAX_OFFSET
            or not isinstance(query, str)
            or len(query) > MAX_QUERY_CHARS
            or hides_text(query)
            or "\n" in query
            or "\t" in query
            or (not query.strip() if action == "search" else query != "")
            or (action == "check" and path)
            or (action in ("check", "read") and (limit != 20 or offset != 0))
        ):
            raise CloudError("invalid_request")
        if self._unsafe(query):
            raise CloudError("unsafe")
        path = self._path(path, folder=action != "read")

        async def fetch(call: Exchange) -> dict[str, Any]:
            supported = await call.supports_writes()
            directory, _, name = path.rpartition("/") if action == "read" else (path, "", "")
            files = await self._directory(call, directory)
            if action == "check":
                return {"readable": True, "write": "ask" if self._ask and supported else "off"}
            if action == "read":
                if name not in files:
                    raise CloudError("not_found")
                note = await self._note(call, path)
                writable = supported and self._writable(path) and note.appendable
                return {
                    "path": path,
                    "title": note.title,
                    "text": note.text,
                    "truncated": False,
                    "writable": writable,
                    "rev": self._revision(path, note) if writable else "",
                }
            return await self._page(call, path, files, query.strip().casefold(), limit, offset)

        return await exchange(origin, self._token, self._folder, current, fetch)

    async def _page(
        self, call: Exchange, root: str, files: list[str], term: str, limit: int, offset: int
    ) -> dict[str, Any]:
        # /search/simple/ searches the whole vault and puts the term in the URL.
        # Walk only the share. A cursor counts candidates, including filtered notes.
        # 上游简单搜索会扫全库并把搜索词写进网址。只走分享目录，游标按候选项计数。
        items: list[dict[str, str]] = []
        pending: deque[str] = deque([root])
        visited = index = entries = 0
        cut = False

        def page(more: bool = False) -> dict[str, Any]:
            return {
                "items": items,
                "truncated": more or cut,
                "next_offset": index if more and offset < index <= MAX_OFFSET else None,
            }

        while pending:
            directory = pending.popleft()
            if visited >= _MAX_DIRECTORIES:
                cut = True
                break
            if visited:
                if len(items) == limit or not call.can_continue():
                    return page(True)
                files = await call.directory(directory)
            visited += 1
            for entry in dict.fromkeys(files):
                entries += 1
                if entries > _MAX_ENTRIES:
                    cut = True
                    return page()
                folder = entry.endswith("/")
                name = entry.removesuffix("/")
                if not name or "/" in name or (not folder and not name.casefold().endswith(".md")):
                    continue
                raw = f"{directory}/{name}" if directory else name
                try:
                    path = self._path(raw, folder=folder)
                except CloudError:
                    continue
                if path != raw:
                    continue
                if folder and term:
                    pending.append(path)
                    continue
                if index < offset:
                    index += 1
                    continue
                if len(items) == limit or (not folder and not call.can_continue()):
                    return page(True)
                index += 1
                if folder:
                    items.append({"kind": "folder", "path": path, "title": name})
                    continue
                # Never reveal even a filename before checking the note's privacy.
                # 先查笔记私密属性，再决定能否显示文件名。
                try:
                    note = await self._note(call, path)
                except CloudError as exc:
                    if exc.code not in ("unsafe", "not_found", "too_large"):
                        raise
                    cut |= exc.code == "too_large"
                    continue
                item = {"kind": "note", "path": path, "title": note.title}
                if term:
                    hit = note.text.casefold().find(term)
                    if (
                        hit < 0
                        and term not in path.casefold()
                        and term not in note.title.casefold()
                    ):
                        continue
                    start = max(0, hit - 48)
                    item["snippet"] = " ".join(note.text[start : start + 160].split())
                items.append(item)
        return page()

    async def write(
        self, action: str, *, path: str, text: str, rev: str, guard: Guard
    ) -> dict[str, Any]:
        origin, current = self._ready(guard)
        path = self._path(path, folder=False)
        if not self._writable(path):
            raise CloudError("read_only")
        create = action == "create"
        if (
            action not in ("create", "append")
            or not isinstance(text, str)
            or not text.strip()
            or not isinstance(rev, str)
            or len(rev) > MAX_REV_CHARS
            or not rev.isprintable()
            or (rev != "" if create else not rev.strip())
        ):
            raise CloudError("invalid_request")
        if hides_text(text):
            raise CloudError("unsafe")
        if len(text) > MAX_WRITE_BYTES or len(text.encode()) > MAX_WRITE_BYTES:
            raise CloudError("too_large")
        self._parse(text)

        async def apply(call: Exchange) -> dict[str, Any]:
            if not await call.supports_writes():
                raise CloudError("read_only")
            parent, _, name = path.rpartition("/")
            files = await self._directory(call, parent)
            match = None
            if create:
                if any(
                    unicodedata.normalize("NFC", f.removesuffix("/")).casefold() == name.casefold()
                    for f in files
                ):
                    raise CloudError("conflict")
                try:
                    await call.read(path)
                except CloudError as exc:
                    if exc.code != "not_found":
                        raise
                else:
                    raise CloudError("conflict")
            else:
                if name not in files:
                    raise CloudError("conflict")
                note = await self._note(call, path)
                if not note.appendable:
                    raise CloudError("read_only")
                if not rev.isascii() or not hmac.compare_digest(rev, self._revision(path, note)):
                    raise CloudError("conflict")
                combined = note.text + ("" if note.text.endswith("\n") else "\n") + text
                if len(combined.encode()) > NOTE_BYTES:
                    raise CloudError("too_large")
                self._parse(combined)
                match = note.tag
            await call.commit(path, text, match=match)
            return {"path": path, "created": create, "rev": ""}

        return await exchange(origin, self._token, self._folder, current, apply)
