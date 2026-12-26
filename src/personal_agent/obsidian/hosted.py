"""Markdown on the instance's persistent volume. No desktop or sync client is involved.

使用实例原有知识库的文件、搜索索引和写入锁，不另建副本。
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import islice
from pathlib import Path
from typing import Any

from personal_agent.clock import to_local
from personal_agent.memory.store import Actor
from personal_agent.obsidian.cloud import (
    MAX_LIMIT,
    MAX_OFFSET,
    CloudError,
    Guard,
    ambiguous_front,
    check_guard,
    private_note,
    validate_path,
    within,
)
from personal_agent.vault import note as md
from personal_agent.vault.generated import daily_path
from personal_agent.vault.index import Entry, tokens
from personal_agent.vault.store import (
    GENERATED,
    MAX_DEPTH,
    MAX_READ_BYTES,
    Note,
    Vault,
    VaultConflict,
    VaultError,
    VaultMissing,
    clean_path,
    revision,
)

MAX_VIEW_CHARS = 65_536
MAX_SCAN_BYTES = 8 * 1024 * 1024
MAX_SCAN_NOTES = MAX_OFFSET + MAX_LIMIT + 1
_TASK = re.compile(r"^[ \t]*(?:[-+*]|\d+[.)])[ \t]+\[([ xX])\][ \t]+(.+)$")


def _write_access(target: Path) -> bool:
    # A directory's write bit would otherwise allow atomic replacement of a
    # read-only note. Check the bits even for a privileged container process.
    return bool(target.lstat().st_mode & 0o222) and os.access(target, os.W_OK)


class HostedVault:
    """One synchronous operation, run off the event loop. Only the existing index is shared."""

    def __init__(
        self,
        vault: Vault,
        *,
        writable: bool,
        read_only: Sequence[str],
        unsafe: Callable[[str], bool],
    ) -> None:
        self.vault = vault
        self.writable = writable
        self.read_only = read_only
        self.unsafe = unsafe
        self.remaining = MAX_SCAN_BYTES
        self.scanned = 0
        self.partial = False

    def _version(self, path: str, text: str) -> str:
        # A replacement file with identical text, or the same name in another
        # volume, must not inherit a previous confirmation.
        info = self.vault._full(path).lstat()
        identity = f"{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}"
        return "local-" + hashlib.sha256(f"{identity}\0{path}\0{text}".encode()).hexdigest()

    def _path(self, path: str, *, folder: bool = False) -> os.stat_result | None:
        if self.vault.root.is_symlink() or within(path, self.vault.cfg.exclude):
            raise CloudError("forbidden")
        if not path:
            return None
        if path.casefold() in GENERATED or self.unsafe(path):
            raise CloudError("forbidden")
        if path.count("/") + 1 + int(folder) > MAX_DEPTH:
            raise CloudError("invalid_request")
        if not folder and clean_path(path, strict=True) != path:
            raise CloudError("invalid_request")
        self.vault._check_open(path)
        full = self.vault._full(path)
        try:
            info = full.lstat()
        except FileNotFoundError:
            return None
        if folder:
            if not stat.S_ISDIR(info.st_mode):
                raise CloudError("not_found")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise CloudError("forbidden")
        elif info.st_size > MAX_READ_BYTES:
            raise CloudError("too_large")
        return info

    def _content(self, entry: Entry | None, guard: Guard) -> str | None:
        """Recheck the file before exposing even a title, tag, path or backlink.

        The index is a ranking aid. A newly private file can have the same size and
        modification time as its previous version, so its cached flag is not authority.
        """
        if entry is None or entry.private or entry.generated or entry.front_error:
            return None
        if self.scanned >= MAX_SCAN_NOTES or entry.size > self.remaining:
            self.partial = True
            return None
        if self.scanned and self.scanned % 64 == 0:
            check_guard(guard)
        self.scanned += 1
        try:
            path = validate_path(entry.path)
            info = self._path(path)
            if info is None or info.st_size != entry.size or info.st_mtime_ns != entry.mtime_ns:
                self.partial = True
                return None
            self.remaining -= entry.size
            text = self.vault.read_text(path)
        except (CloudError, VaultError, OSError):
            return None
        if text is None or self.unsafe(text) or ambiguous_front(text):
            return None
        parsed = md.parse(text)
        if private_note(parsed) or md.truthy(parsed.front.get("generated")):
            return None
        return text

    def _related(self, paths: Sequence[str], guard: Guard) -> list[str]:
        found = []
        for path in paths:
            if self._content(self.vault.index.entry(path), guard) is not None:
                found.append(path)
                if len(found) == MAX_LIMIT:
                    break
        return found

    def _appendable(self, path: str, old: str, size: int) -> bool:
        # Vault's text reader normalises line endings. Never silently rewrite a
        # byte of the old note as a side effect of an append.
        if (
            not self.writable
            or within(path, self.read_only)
            or len(old) > MAX_VIEW_CHARS
            or size >= self.vault.cfg.max_note_bytes
        ):
            return False
        raw = old.encode()
        full = self.vault._full(path)
        if size != len(raw) or not _write_access(full) or not _write_access(full.parent):
            return False
        if "\n" in old or "\ufffd" in old:
            with full.open("rb") as handle:
                if handle.read(size + 1) != raw:
                    return False
        return self.vault._edit(old, "append", "x", "", path, Actor.USER).startswith(old)

    def _note(self, path: str) -> Note:
        note = self.vault.read(path, actor=Actor.AGENT)
        if (
            ambiguous_front(note.text)
            or private_note(md.parse(note.text))
            or md.truthy(note.front.get("generated"))
        ):
            raise CloudError("not_found")
        if self.unsafe(note.text) or self.unsafe(note.title):
            raise CloudError("unsafe")
        return note

    def _read(self, path: str, guard: Guard) -> dict[str, Any]:
        note = self._note(path)
        writable = self._appendable(path, note.text, note.size)
        return {
            "path": path,
            "title": note.title,
            "text": note.text[:MAX_VIEW_CHARS],
            "rev": self._version(path, note.text) if writable else "",
            "writable": writable,
            "truncated": len(note.text) > MAX_VIEW_CHARS,
            "tags": [tag[:200] for tag in note.tags[:MAX_LIMIT] if not self.unsafe(tag)],
            "links": self._related(note.outgoing, guard),
            "backlinks": self._related(note.backlinks, guard),
        }

    def _listing(
        self, entries: Iterable[Entry], prefix: str, guard: Guard
    ) -> Iterator[dict[str, Any]]:
        folders: set[str] = set()
        notes = []
        for entry in entries:
            if not entry.path.startswith(prefix):
                continue
            name, slash, _ = entry.path[len(prefix) :].partition("/")
            if not slash:
                notes.append(entry)
            elif name not in folders and self._content(entry, guard) is not None:
                folders.add(name)
        for name in sorted(folders):
            yield {"kind": "folder", "path": prefix + name, "title": name}
        for entry in notes:
            if self._content(entry, guard) is not None and not self.unsafe(entry.title):
                yield {"kind": "note", "path": entry.path, "title": entry.title}

    def _search(
        self, path: str, query: str, limit: int, guard: Guard
    ) -> Iterator[dict[str, Any] | None]:
        if not tokens(query):
            return
        index = self.vault.index
        visible: set[str] = set()

        def read(candidate: str) -> str:
            text = self._content(index.entry(candidate), guard)
            if text is None:
                return ""
            visible.add(candidate)
            return text

        hits = index.search(query, folder=path, limit=limit, now=self.vault.clock.now(), read=read)
        for hit in hits:
            # Count candidates for pagination. A filtered hit must not hide later
            # results by making the current page look like the final one.
            if hit.path not in visible or self.unsafe(hit.title) or self.unsafe(hit.excerpt):
                yield None
                continue
            yield {
                "kind": "note",
                "path": hit.path,
                "title": hit.title,
                "snippet": hit.excerpt[:300],
            }

    def _aggregate(
        self,
        action: str,
        entries: Iterable[Entry],
        prefix: str,
        guard: Guard,
    ) -> Iterator[dict[str, Any]]:
        counts: Counter[str] = Counter()
        for entry in entries:
            if not entry.path.startswith(prefix):
                continue
            if action == "tags" and not entry.tags:
                self.partial |= entry.truncated and not entry.private and not entry.generated
                continue
            text = self._content(entry, guard)
            if text is None:
                continue
            if action == "tags":
                for tag in entry.tags:
                    if len(counts) >= MAX_SCAN_NOTES and tag not in counts:
                        self.partial = True
                    elif not self.unsafe(tag):
                        counts[tag] += 1
                self.partial |= entry.truncated
                continue
            body = md.parse(text).body
            start = 1 + text.count("\n") - body.count("\n")
            for line, row in enumerate(md.mask_code(body, spans=False).split("\n"), start):
                match = _TASK.match(row)
                if match and (title := match[2].strip()):
                    yield {
                        "kind": "task",
                        "path": entry.path,
                        "title": title[:300],
                        "line": line,
                        "done": match[1] != " ",
                    }
        for tag, count in sorted(counts.items(), key=lambda pair: (-pair[1], pair[0])):
            yield {"kind": "tag", "title": tag[:200], "count": count}

    def _backlinks(self, path: str, guard: Guard) -> Iterator[dict[str, Any]]:
        note = self._note(path)
        for source in note.backlinks:
            entry = self.vault.index.entry(source)
            if entry and self._content(entry, guard) is not None and not self.unsafe(entry.title):
                yield {"kind": "note", "path": source, "title": entry.title}

    def query(
        self,
        action: str,
        *,
        path: str,
        query: str,
        limit: int,
        offset: int,
        guard: Guard,
    ) -> dict[str, Any]:
        check_guard(guard)
        if action == "daily":
            path = daily_path(to_local(self.vault.clock.now(), self.vault.tz).date())
        try:
            self._path(path, folder=action not in ("read", "daily", "backlinks"))
            if action == "check":
                with os.scandir(self.vault.root):
                    writable = self.writable and _write_access(self.vault.root)
                    return {"readable": True, "write": "ask" if writable else "off"}
            if action in ("read", "daily"):
                return self._read(path, guard)
            rows: Iterator[dict[str, Any] | None]
            if action == "backlinks":
                rows = self._backlinks(path, guard)
            elif action == "search":
                rows = self._search(path, query, offset + limit + 1, guard)
            else:
                prefix = path + "/" if path else ""
                entries = self.vault.entries().values()
                if action == "list":
                    rows = self._listing(entries, prefix, guard)
                elif action in ("tags", "tasks"):
                    rows = self._aggregate(action, entries, prefix, guard)
                else:
                    raise CloudError("unsupported")
            page = list(islice(rows, offset, offset + limit + 1))
            more = len(page) > limit
            return {
                "items": [item for item in page[:limit] if item is not None],
                "truncated": more or self.partial or self.vault.index.skipped > 0,
                "next_offset": offset + limit if more and offset + limit <= MAX_OFFSET else None,
            }
        except (VaultMissing, FileNotFoundError, NotADirectoryError):
            raise CloudError("not_found") from None
        except (VaultError, PermissionError):
            raise CloudError("forbidden") from None

    def write(
        self,
        action: str,
        *,
        path: str,
        text: str,
        rev: str,
        guard: Guard,
    ) -> dict[str, Any]:
        if not self.writable or within(path, self.read_only):
            raise CloudError("read_only")
        check_guard(guard)
        try:
            # Vault.write normally permits append-to-missing. Check the old text
            # under its re-entrant process/file lock so deletion cannot turn an
            # explicitly versioned append into creation.
            with self.vault._locked():
                self._path(path)
                old = self.vault.read_text(path)
                if (action == "create") != (old is None):
                    raise CloudError("conflict")
                new = text
                if old is None:
                    parent = (self.vault.root / path).parent
                    while parent != self.vault.root and not parent.exists():
                        parent = parent.parent
                    if parent.exists() and not _write_access(parent):
                        raise CloudError("read_only")
                else:
                    if ambiguous_front(old) or private_note(md.parse(old)) or self.unsafe(old):
                        raise CloudError("forbidden")
                    if rev != self._version(path, old):
                        raise CloudError("conflict")
                    if not self._appendable(path, old, (self.vault.root / path).stat().st_size):
                        raise CloudError("read_only")
                    new = self.vault._edit(old, "append", text, "", path, Actor.USER)
                if len(new.encode()) > self.vault.cfg.max_note_bytes:
                    raise CloudError("too_large")
                parsed = md.parse(new)
                if (
                    private_note(parsed)
                    or md.truthy(parsed.front.get("generated"))
                    or self.unsafe(new)
                ):
                    raise CloudError("unsafe")

                def verify(current: str | None, candidate: str) -> None:
                    if current != old or candidate != new:
                        raise CloudError("conflict")
                    if (self._path(path) is None) != (current is None):
                        raise CloudError("conflict")
                    if current is not None and self._version(path, current) != rev:
                        raise CloudError("conflict")
                    check_guard(guard)

                written = self.vault.write(
                    path,
                    text,
                    mode=action,
                    actor=Actor.USER,
                    rev=revision(old) if old is not None else None,
                    log_change=False,
                    before_save=verify,
                )
                return {
                    "path": written.path,
                    "created": written.created,
                    "rev": self._version(path, new),
                }
        except (VaultConflict, VaultMissing):
            raise CloudError("conflict") from None
        except (VaultError, PermissionError):
            raise CloudError("forbidden") from None
