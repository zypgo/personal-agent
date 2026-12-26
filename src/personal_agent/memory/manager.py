"""Owner-managed ordinary memory notes. Automatic lookup is a separate, read-only path.

All identities and controls are scoped to the selected personal App. Markdown never grants
permission. A reference is usable only while its control, journal and projection still agree.

个人记忆的管理和自动查找分别鉴权。正文不能授权，笔记标识、修订与磁盘投影必须一致。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sqlite3
import stat
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from personal_agent.collaboration.models import AccessDenied
from personal_agent.memory.journal import (
    MAX_INT,
    MISSING,
    NOTE_ID,
    REMOVED,
    STATE_ROOT,
    NoteControl,
    ProjectionChanged,
    ordinary,
    positive,
)
from personal_agent.memory.store import PathError, clean_text, lines_of
from personal_agent.security.redact import contains_secret
from personal_agent.security.sanitize import strip_invisible

if TYPE_CHECKING:
    from personal_agent.app import App

_PREF = "memory:auto-lookup"
_REQUEST = "memory:create:"
_PAGE = "memory:page:"
_CHANGED = "memory:review-generation"
_MAX_FILE = 65536
_MAX_PATHS = 2048
_MAX_BYTES = 256 * 1024
_MAX_DOCS = 64
_ID = re.compile(r"[0-9a-f]{32}")
_BINARY = re.compile("[\\x00-\\x08\\x0b\\x0c\\x0e-\\x1f\\x7f-\\x9f]")
_END = "/memories/state0"
# Never transfer oversized bodies into Python, even if a writer changed the BLOB since selection.
_COLUMNS = """
    d.path, d.kind, d.revision, d.projected_revision, d.updated_at,
    CASE WHEN typeof(d.content)='blob' THEN length(d.content) END AS size,
    CASE WHEN length(k.value)<=2048 THEN k.value END AS control
"""
_JOIN = " FROM memory_documents d LEFT JOIN kv k ON k.key='memory:note:' || d.path "


class ManagementError(Exception):
    """Safe public failure code. Do not include the query, note, ID or local path."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Preference:
    enabled: bool
    version: int


@dataclass(frozen=True, slots=True)
class Ref:
    id: str
    generation: int
    revision: int


@dataclass(frozen=True, slots=True)
class Candidate(Ref):
    title: str = field(repr=False)
    text: str = field(repr=False)


@dataclass(slots=True)
class ScanStats:
    documents: int = 0
    scan_bytes: int = 0
    batches: int = 0
    candidates: int = 0
    candidate_bytes: int = 0
    disk_bytes: int = 0
    timed_out: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class _Note:
    key: str
    control: NoteControl
    revision: int
    updated: float
    data: bytes

    @property
    def ref(self) -> Ref:
        return Ref(self.control.id, self.control.generation, self.revision)

    @property
    def text(self) -> str:
        return clean_text(self.data.decode())

    @property
    def title(self) -> str:
        return _title(self.key, self.control)


def _title(key: str, ctl: NoteControl) -> str:
    return ctl.title or key.rsplit("/", 1)[1].rsplit(".", 1)[0][:120]


def _valid_ref(ref: Ref) -> bool:
    return (
        isinstance(ref, Ref)
        and isinstance(ref.id, str)
        and bool(_ID.fullmatch(ref.id))
        and positive(ref.generation)
        and positive(ref.revision)
    )


def _fingerprint(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).hexdigest()


def _expired(ctl: NoteControl, now: float) -> bool:
    return ctl.expires_at is not None and ctl.expires_at <= now


def _check_text(text: str, *, empty: bool = False) -> None:
    if (
        not isinstance(text, str)
        or (not empty and not text.strip())
        or "\x00" in text
        or clean_text(text) != text
    ):
        raise ManagementError("invalid")
    if len(text.encode()) > _MAX_FILE:
        raise ManagementError("too_large")


def _unsafe_content(text: str) -> bool:
    visible = strip_invisible(text, formatting=True)
    return bool(_BINARY.search(text) or not visible.strip() or contains_secret(visible))


def _valid_text(data: bytes, title: str, *, automatic: bool = False) -> bool:
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return False
    return bool(
        text.strip()
        and not _BINARY.search(text)
        and title.strip()
        and not any(c in title for c in "\r\n\x00")
        and not contains_secret(title)
        and not contains_secret(text)
        # Automatic candidates are internal. The ranker independently checks the
        # full de-obfuscated source before exposing even a single excerpt.
        and (automatic or (not _unsafe_content(title) and not _unsafe_content(text)))
    )


def _preference(raw: str | None) -> Preference:
    if raw is None:
        return Preference(False, 0)
    if not isinstance(raw, str) or len(raw) > 128:
        raise ManagementError("unavailable")
    try:
        data = json.loads(raw)
        if (
            isinstance(data, dict)
            and set(data) == {"enabled", "version"}
            and type(data["enabled"]) is bool
            and positive(data["version"])
        ):
            return Preference(data["enabled"], data["version"])
    except (KeyError, TypeError, ValueError, RecursionError):
        pass
    raise ManagementError("unavailable")


def _deadline(deadline: float) -> None:
    if (
        type(deadline) not in (float, int)
        or not 0 < deadline <= MAX_INT
        or time.monotonic() >= deadline
    ):
        raise TimeoutError


class MemoryManager:
    """One authenticated request or run. The caller supplies its original authorization proof."""

    def __init__(
        self,
        app: App,
        *,
        principal_id: str,
        membership_version: int,
        principal_version: int,
        guard: Callable[[], None],
    ) -> None:
        self.app = app
        self.db = app.db
        self.store = app.memory
        self.journal = self.store._journal
        self.space = app.space_id
        self.principal = principal_id
        self.membership = membership_version
        self.version = principal_version
        self.guard = guard
        self.limit = min(self.store.cfg.max_file_bytes, _MAX_FILE)
        self.last_scan = ScanStats()

    def _authorize(self, *, write: bool = False) -> None:
        app = self.app
        directory = app.identities
        spaces = app.collaboration
        if (
            not self.principal
            or self.principal != app.space_owner_id
            or not positive(self.membership)
            or not positive(self.version)
            or not callable(self.guard)
            or directory is None
            or spaces is None
            or self.space != app.space_id
            or spaces.apps.get(self.space) is not app
            or spaces.root.identities is not directory
            or app.memory is not self.store
            or app.db is not self.db
            or self.store.db is not self.db
            or self.db.path != str(app.paths.db_file)
            or app.paths != self.store.paths
        ):
            raise AccessDenied("Personal space required.")
        if self.guard() is not None:
            raise AccessDenied("Session changed.")
        space = directory.space(self.space)
        if (
            space.kind != "personal"
            or space.owner_id != self.principal
            or directory.principal(self.principal).authz_version != self.version
        ):
            raise AccessDenied("Authorization changed.")
        directory.require_access(
            self.principal, self.space, write=write, manage=True, version=self.membership
        )

    @contextmanager
    def _access(self, *, write: bool = False) -> Iterator[None]:
        try:
            self._authorize(write=write)
            yield
            self._authorize(write=write)
        except ProjectionChanged:
            raise ManagementError("conflict") from None
        except PathError as exc:
            raise ManagementError("too_large" if str(exc) == "too_large" else "invalid") from None
        except (OSError, sqlite3.Error, UnicodeError):
            raise ManagementError("unavailable") from None

    def preference(self) -> Preference:
        with self._access():
            return _preference(self.db.kv_get(_PREF))

    def set_preference(self, *, enabled: bool, version: int) -> Preference:
        with self._access(write=True), self.db.tx():
            if type(enabled) is not bool or type(version) is not int or not 0 <= version < MAX_INT:
                raise ManagementError("invalid")
            current = _preference(self.db.kv_get(_PREF))
            if current.version != version:
                raise ManagementError("conflict")
            if current.enabled == enabled:
                return current
            if enabled and version == 0:
                # Only a deliberate first opt-in can enrol existing pre-upgrade journal rows.
                rows = self.db.query(
                    """SELECT path FROM memory_documents WHERE path>=? AND path<?
                       AND kind='file' AND revision=projected_revision ORDER BY path LIMIT ?""",
                    (STATE_ROOT, _END, _MAX_PATHS + 1),
                )
                for row in rows[:_MAX_PATHS]:
                    path = row["path"]
                    if ordinary(path):
                        self.journal.enrol(path)
            self.db.kv_set(
                _PREF,
                json.dumps({"enabled": enabled, "version": version + 1}),
                now=self.app.clock.now(),
            )
            self._authorize(write=True)
            return Preference(enabled, version + 1)

    def _entry(self, key: str) -> sqlite3.Row | None:
        return self.db.one(
            "SELECT "
            + _COLUMNS
            + ", CASE WHEN typeof(d.content)='blob' AND length(d.content)<=? THEN d.content END AS content"
            + _JOIN
            + " WHERE d.path=?",
            (self.limit, key),
        )

    def _resolve(self, ref: Ref) -> _Note:
        if not _valid_ref(ref):
            raise ManagementError("invalid")
        key = self.db.kv_get(NOTE_ID + ref.id)
        if not key or not ordinary(key):
            raise ManagementError("not_found")
        row = self._entry(key)
        ctl = NoteControl.parse(row["control"]) if row is not None else None
        if row is None or row["kind"] != "file" or ctl is None or ref.id != ctl.id:
            raise ManagementError("not_found")
        if row["revision"] != row["projected_revision"]:
            raise ManagementError("unconfirmed")
        if ref.generation != ctl.generation or ref.revision != row["revision"]:
            raise ManagementError("conflict")
        data = row["content"]
        if data is None or not _valid_text(data, _title(key, ctl)):
            raise ManagementError("unavailable")
        if self.journal.bounded_disk(key, self.limit) != ("file", data):
            raise ManagementError("conflict")
        return _Note(key, ctl, row["revision"], row["updated_at"], data)

    def _item(self, note: _Note, *, detail: bool = False) -> dict[str, Any]:
        ctl = note.control
        source: dict[str, Any] = {"kind": ctl.source}
        if ctl.source == "chat" and ctl.turn_id and self._turn(ctl.turn_id):
            source["turn_id"] = ctl.turn_id
        result: dict[str, Any] = {
            "id": ctl.id,
            "generation": ctl.generation,
            "revision": note.revision,
            "title": note.title,
            "paused": ctl.paused,
            "expired": _expired(ctl, self.app.clock.now()),
            "updated_at": note.updated,
            "source": source,
        }
        if detail:
            result.update(text=note.text, can_edit=True)
        return result

    def _turn(self, turn_id: int, text: str | None = None) -> bool:
        # The HTTP layer also checks visibility and session ownership. Never infer an
        # original quotation from the actor of an old version or a triggering run.
        return (
            self.db.one(
                """SELECT 1 FROM transcript WHERE id=? AND channel='web'
               AND kind='message' AND (? IS NULL OR instr(text,?)>0)""",
                (turn_id, text, text),
            )
            is not None
        )

    def open(self, ref: Ref) -> dict[str, Any]:
        with self._access():
            return self._item(self._resolve(ref), detail=True)

    def _inventory(self, *, quota: bool = False) -> tuple[dict[str, int], str]:
        """A bounded, metadata-only walk for owner refresh, cursors and quota accounting."""
        sizes: dict[str, int] = {}
        versions: list[tuple[str, int, int, int]] = []
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        seen = 0

        def visit(parent: int, prefix: str, depth: int) -> None:
            nonlocal seen
            with os.scandir(parent) as files:
                for entry in files:
                    seen += 1
                    if depth > 32 or seen > _MAX_PATHS:
                        raise ManagementError("too_large")
                    if entry.name.startswith("."):
                        continue
                    info = entry.stat(follow_symlinks=False)
                    path = prefix + entry.name
                    if stat.S_ISDIR(info.st_mode):
                        if not quota and not ordinary(path, directory=True):
                            continue
                        child = os.open(entry.name, flags, dir_fd=parent)
                        try:
                            visit(child, path + "/", depth + 1)
                        finally:
                            os.close(child)
                    elif stat.S_ISREG(info.st_mode):
                        sizes[path] = info.st_size
                        if ordinary(path):
                            versions.append((path, info.st_ino, info.st_ctime_ns, info.st_size))

        memory = os.open(self.store.paths.memory_dir, flags)
        try:
            root = os.open(self.store.paths.state_dir.name, flags, dir_fd=memory)
            try:
                visit(root, STATE_ROOT, 0)
            finally:
                os.close(root)
        finally:
            os.close(memory)
        return sizes, _fingerprint(sorted(versions), self.db.kv_get(_CHANGED))

    def _save(self, key: str, before: bytes | None, text: str | None) -> int:
        sizes: dict[str, int] = {}
        if text is not None:
            if _unsafe_content(text):
                raise ManagementError("invalid")
            sizes, _ = self._inventory(quota=True)
            pending = self.db.query(
                """SELECT path,kind,length(content) AS size FROM memory_documents
                   WHERE revision!=projected_revision AND path>=? AND path<? LIMIT ?""",
                (STATE_ROOT, _END, _MAX_PATHS + 1),
            )
            if len(pending) > _MAX_PATHS:
                raise ManagementError("too_large")
            for row in pending:
                if row["kind"] == "file":
                    sizes[row["path"]] = row["size"]
                else:
                    sizes.pop(row["path"], None)
        self.store.commit_note(key, before, text, sizes=sizes)
        self.db.kv_set(_CHANGED, secrets.token_hex(8), now=self.app.clock.now())
        revision = int(self.db.scalar("SELECT revision FROM memory_documents WHERE path=?", (key,)))
        if not positive(revision):
            raise ManagementError("unavailable")
        return revision

    def _remember(self, prefix: str, token: str, value: str, *, limit: int, age: int) -> None:
        now = self.app.clock.now()
        with self.db.tx():
            self.db.kv_set(prefix + token, value, now=now)
            self.db.execute(
                """DELETE FROM kv WHERE key IN (
                    SELECT key FROM kv WHERE key GLOB ? ORDER BY updated_at DESC, rowid DESC
                    LIMIT -1 OFFSET ?) OR (key GLOB ? AND updated_at < ?)""",
                (prefix + "*", limit, prefix + "*", now - age),
            )

    def _confirmed(self, ref: Ref) -> dict[str, Any]:
        try:
            return self._item(self._resolve(ref), detail=True)
        except (ManagementError, OSError, sqlite3.Error):
            # The outer transaction already committed. A failed projection or competing
            # edit is not permission to retry the mutation.
            raise ManagementError("unconfirmed") from None

    def create(
        self, *, title: str, text: str, request_id: str, source: dict[str, int] | None = None
    ) -> dict[str, Any]:
        with self._access(write=True):
            if (
                not isinstance(title, str)
                or not title.strip()
                or len(title) > 120
                or len(title.splitlines()) != 1
                or "\n" in title
                or "\r" in title
                or "\x00" in title
                or contains_secret(title)
                or _unsafe_content(title)
                or clean_text(title) != title
                or not isinstance(request_id, str)
                or not re.fullmatch(r"[a-zA-Z0-9._-]{1,128}", request_id)
            ):
                raise ManagementError("invalid")
            _check_text(text)
            if source is not None and (
                not isinstance(source, dict)
                or set(source) != {"turn_id"}
                or not positive(source["turn_id"])
            ):
                raise ManagementError("invalid")
            turn = source["turn_id"] if source else None
            request = _fingerprint(self.space, self.principal, request_id)
            digest = _fingerprint(title, text, turn)
            with self.store._lock, self.db.tx():
                known = self.db.kv_get(_REQUEST + request)
                if known is not None:
                    try:
                        receipt = json.loads(known)
                        if not isinstance(receipt, list) or len(receipt) != 4:
                            raise ManagementError("unconfirmed")
                        old_digest, note_id, generation, revision = receipt
                    except (TypeError, ValueError, RecursionError):
                        raise ManagementError("unconfirmed") from None
                    if digest != old_digest:
                        raise ManagementError("conflict")
                    ref = Ref(note_id, generation, revision)
                else:
                    if turn and not self._turn(turn, text):
                        turn = None
                    key = STATE_ROOT + "note-" + secrets.token_hex(16) + ".md"
                    revision = self._save(key, None, text)
                    ctl = self.journal.control(key)
                    if not ctl:
                        raise ManagementError("unavailable")
                    self.journal.put_control(
                        key,
                        replace(
                            ctl, title=title, source="chat" if turn else "manual", turn_id=turn
                        ),
                    )
                    ref = Ref(ctl.id, ctl.generation, revision)
                    self._remember(
                        _REQUEST,
                        request,
                        json.dumps([digest, ref.id, ref.generation, revision]),
                        limit=1024,
                        age=30 * 86400,
                    )
                self._authorize(write=True)
            return self._confirmed(ref)

    def correct(
        self, ref: Ref, *, line_start: int, line_end: int, expected: str, replacement: str
    ) -> dict[str, Any]:
        with self._access(write=True):
            if (
                not positive(line_start)
                or not positive(line_end)
                or not line_start <= line_end <= _MAX_FILE
            ):
                raise ManagementError("invalid")
            _check_text(expected, empty=True)
            _check_text(replacement, empty=True)
            with self.store._lock, self.db.tx():
                current = self._resolve(ref)
                lines = lines_of(current.text)
                if (
                    line_end > len(lines)
                    or "".join(lines[line_start - 1 : line_end]).removesuffix("\n") != expected
                ):
                    raise ManagementError("conflict")
                # Locate boundaries in the original string. Only the LF-normalized view is
                # exposed to the browser. Preserve mixed CRLF/CR and all unselected bytes.
                original = current.data.decode()
                endings = list(re.finditer(r"\r\n?|\n", original))
                start = endings[line_start - 2].end() if line_start > 1 else 0
                end = endings[line_end - 1].start() if line_end <= len(endings) else len(original)
                text = original[:start] + replacement + original[end:]
                if not text.strip():
                    raise ManagementError("invalid")
                if len(text.encode()) > self.limit:
                    raise ManagementError("too_large")
                revision = self._save(current.key, current.data, text)
                self._authorize(write=True)
            return self._confirmed(replace(ref, revision=revision))

    def pause(self, ref: Ref, *, paused: bool) -> dict[str, Any]:
        with self._access(write=True):
            if type(paused) is not bool:
                raise ManagementError("invalid")
            with self.store._lock, self.db.tx():
                current = self._resolve(ref)
                ctl = current.control
                if ctl.paused != paused:
                    if ctl.generation == MAX_INT:
                        raise ManagementError("unavailable")
                    ctl = replace(ctl, generation=ctl.generation + 1, paused=paused)
                    self.journal.put_control(current.key, ctl)
                    self.journal.reviewed(current.key)
                    self.db.kv_set(_CHANGED, secrets.token_hex(8), now=self.app.clock.now())
                self._authorize(write=True)
            return self._confirmed(replace(ref, generation=ctl.generation))

    def delete(self, ref: Ref, *, confirm: bool) -> dict[str, Any]:
        with self._access(write=True):
            if confirm is not True:
                raise ManagementError("invalid")
            with self.store._lock, self.db.tx():
                current = self._resolve(ref)
                revision = self._save(current.key, current.data, None)
                self._authorize(write=True)
            try:
                row = self._entry(current.key)
                if (
                    row is None
                    or row["kind"] != "missing"
                    or row["revision"] != revision
                    or row["projected_revision"] != revision
                    or self.journal.bounded_disk(current.key, 0) != MISSING
                ):
                    raise ManagementError("unconfirmed")
            except (sqlite3.Error, OSError):
                raise ManagementError("unconfirmed") from None
            return {
                "id": ref.id,
                "generation": ref.generation,
                "revision": ref.revision,
                "status": "removed",
            }

    def _refresh(self, key: str, size: int) -> _Note | None:
        """Only explicit owner reads can enrol hand-created notes or import hand edits."""
        disk = self.journal.bounded_disk(key, min(size, self.limit))
        data = disk[1]
        if data is None or len(data) != size:
            return None
        row = self._entry(key)
        if row is not None and (
            row["revision"] != row["projected_revision"]
            or not positive(row["revision"])
            or row["kind"] == "directory"
            or (row["kind"] == "file" and row["content"] is None)
        ):
            return None
        if not _valid_text(data, _title(key, NoteControl(""))):
            return None
        if row is None or disk != (row["kind"], row["content"]):
            # Recheck the snapshot under the same write lock used by other processes.
            if row is not None and row["revision"] == MAX_INT:
                return None
            if self.journal.bounded_disk(key, size) != disk:
                return None
            self.journal._import(key, disk, row)
            row = self._entry(key)
        assert row is not None
        ctl = NoteControl.parse(row["control"])
        if ctl is None:
            ctl = self.journal.enrol(key)
        if not ctl or self.db.kv_get(NOTE_ID + ctl.id) != key or contains_secret(_title(key, ctl)):
            return None
        return _Note(key, ctl, row["revision"], row["updated_at"], data)

    def _retire_missing(self, sizes: dict[str, int]) -> bool:
        """Record observable external deletions before a later same-path create.

        A missing list item alone proves nothing. Only an exactly verified absence in
        a projected, ordinary path may retire its reference. Never follow a symlink.
        """
        rows = self.db.query(
            """SELECT path,length(content) AS size FROM memory_documents
               WHERE path>=? AND path<? AND kind='file' AND revision=projected_revision
               AND typeof(content)='blob' ORDER BY path LIMIT ?""",
            (STATE_ROOT, _END, _MAX_PATHS + 1),
        )
        partial = len(rows) > _MAX_PATHS
        for entry in rows[:_MAX_PATHS]:
            key = entry["path"]
            if key in sizes or not ordinary(key) or entry["size"] > self.limit:
                continue
            try:
                if self.journal.bounded_disk(key, 0) == MISSING:
                    self.journal._import(key, MISSING, self._entry(key))
            except OSError:
                partial = True
        return partial

    def list_notes(
        self,
        *,
        query: str = "",
        cursor: str | None = None,
        limit: int = 20,
        include_paused: bool = False,
    ) -> dict[str, Any]:
        with self._access(), self.store._lock, self.db.tx():
            if (
                not isinstance(query, str)
                or len(query) > 256
                or "\x00" in query
                or not positive(limit)
                or limit > _MAX_DOCS
                or type(include_paused) is not bool
                or (
                    cursor is not None
                    and (not isinstance(cursor, str) or not _ID.fullmatch(cursor))
                )
            ):
                raise ManagementError("invalid")
            query = query.strip()
            sizes, stamp = self._inventory()
            scope = _fingerprint(
                self.space,
                self.principal,
                self.membership,
                self.version,
                query,
                include_paused,
                limit,
                stamp,
            )
            offset = 0
            if cursor is not None:
                saved = self.db.one(
                    "SELECT value FROM kv WHERE key=? AND updated_at>?",
                    (_PAGE + cursor, self.app.clock.now() - 900),
                )
                if saved is None:
                    raise ManagementError("conflict")
                try:
                    previous, offset = json.loads(saved["value"])
                except (TypeError, ValueError):
                    raise ManagementError("conflict") from None
                if previous != scope or not positive(offset):
                    raise ManagementError("conflict")

            keys = sorted(key for key in sizes if ordinary(key))
            items: list[tuple[int, dict[str, Any]]] = []
            partial = self._retire_missing(sizes)
            spent = 0
            start = offset
            while offset < len(keys) and offset - start < _MAX_DOCS and len(items) < limit:
                key = keys[offset]
                size = sizes[key]
                if size > self.limit:
                    partial = True
                    offset += 1
                    continue
                if spent + size > _MAX_BYTES:
                    break
                offset += 1
                spent += size
                try:
                    note = self._refresh(key, size)
                except (OSError, UnicodeError):
                    note = None
                if note is None:
                    partial = True
                    continue
                item = self._item(note)
                score = 0
                if query:
                    from personal_agent.memory.recall import match_note

                    if item["expired"] or (item["paused"] and not include_paused):
                        continue
                    hit = match_note(query, title=note.title, text=note.text, automatic=False)
                    if hit is None:
                        continue
                    score = hit.score
                    item["hit"] = {
                        "reason": hit.reason,
                        "line_start": hit.line_start,
                        "line_end": hit.line_end,
                        "excerpt": hit.excerpt[:240],
                    }
                items.append((score, item))
            following = None
            if offset < len(keys):
                following = secrets.token_hex(16)
                self._remember(_PAGE, following, json.dumps([scope, offset]), limit=128, age=900)
            self._authorize()
            items.sort(key=lambda pair: -pair[0])
            return {
                "items": [item for _, item in items],
                "next_cursor": following,
                "partial": partial or following is not None,
            }

    def _state(self, ref: Ref) -> str:
        if not _valid_ref(ref):
            return "unavailable"
        key = self.db.kv_get(NOTE_ID + ref.id)
        if not key:
            old = self.db.kv_get(REMOVED + ref.id)
            if old and ordinary(old):
                row = self._entry(old)
                if row is not None and row["revision"] == row["projected_revision"]:
                    if row["kind"] == "missing" and self.journal.bounded_disk(old, 0) == MISSING:
                        return "removed"
                    other = NoteControl.parse(row["control"])
                    if other and other.id != ref.id:
                        return "removed"
            return "unavailable"
        if not ordinary(key):
            return "unavailable"
        row = self._entry(key)
        ctl = NoteControl.parse(row["control"]) if row else None
        if (
            not row
            or row["kind"] != "file"
            or not ctl
            or ctl.id != ref.id
            or row["projected_revision"] != row["revision"]
            or row["content"] is None
        ):
            return "unavailable"
        if ctl.paused:
            return "paused"
        if _expired(ctl, self.app.clock.now()):
            return "expired"
        if ctl.generation != ref.generation or row["revision"] != ref.revision:
            return "updated"
        if self.journal.bounded_disk(key, self.limit) != ("file", row["content"]):
            return "unavailable"
        return "current"

    def states(self, refs: Sequence[Ref], *, deadline: float) -> tuple[str, ...]:
        if not 1 <= len(refs) <= 3:
            raise ManagementError("invalid")
        unavailable = ("unavailable",) * len(refs)
        try:
            _deadline(deadline)
            with self._access():
                current = []
                for ref in refs:
                    _deadline(deadline)
                    try:
                        current.append(self._state(ref))
                    except OSError:
                        current.append("unavailable")
            _deadline(deadline)
            return tuple(current)
        except (TimeoutError, ManagementError, sqlite3.Error):
            return unavailable

    def verify(self, refs: Sequence[Ref], *, recall_version: int, deadline: float) -> bool:
        if (
            not positive(recall_version)
            or not 1 <= len(refs) <= 3
            or not all(_valid_ref(ref) for ref in refs)
            or len({ref.id for ref in refs}) != len(refs)
        ):
            return False
        required = Preference(True, recall_version)
        try:
            _deadline(deadline)
            if self.preference() != required:
                return False
            states = self.states(refs, deadline=deadline)
            if any(status != "current" for status in states) or not self._unchanged(refs, required):
                return False
            self._authorize()
            _deadline(deadline)
            return True
        except (TimeoutError, ManagementError, sqlite3.Error):
            return False

    def candidates(
        self,
        *,
        terms: tuple[str, ...],
        recall_version: int,
        limit: int = _MAX_DOCS,
        max_bytes: int = _MAX_BYTES,
        deadline: float,
    ) -> tuple[Candidate, ...]:
        """Bounded preselection only. No write, implicit file discovery or usage statistics."""
        self.last_scan = ScanStats()
        started = time.monotonic()
        if (
            not positive(recall_version)
            or not positive(limit)
            or not positive(max_bytes)
            or not isinstance(terms, tuple)
            or not 1 <= len(terms) <= 3
            or not all(
                isinstance(term, str)
                and 2 <= len(term) <= 32
                and term == term.strip()
                and "\x00" not in term
                for term in terms
            )
        ):
            return ()
        terms = tuple(dict.fromkeys(term.lower() for term in terms))
        required = Preference(True, recall_version)
        try:
            _deadline(deadline)
            deadline = min(deadline, started + 0.050)
            cutoff = min(deadline - 0.015, started + 0.035)
            _deadline(cutoff)
            if self.preference() != required:
                return ()
            path = self.app.paths.db_file
            if path.is_symlink() or not path.is_file():
                return ()
            with closing(
                sqlite3.connect(
                    path.absolute().as_uri() + "?mode=ro",
                    uri=True,
                    timeout=0,
                )
            ) as db:
                db.row_factory = sqlite3.Row
                db.set_progress_handler(lambda: int(time.monotonic() >= cutoff), 256)
                db.execute("BEGIN")
                pending = self._prefilter(db, terms, cutoff)
                _deadline(cutoff)
                db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 256)
                results = self._read_batch(
                    db,
                    pending,
                    min(_MAX_DOCS, limit),
                    min(_MAX_BYTES, max_bytes),
                    deadline,
                )
            # A preference or document may have changed while reading the WAL snapshot.
            if not self._unchanged(results, required):
                return ()
            self._authorize()
            _deadline(deadline)
            return results
        except (TimeoutError, sqlite3.OperationalError) as exc:
            self.last_scan.timed_out = isinstance(exc, TimeoutError) or (
                getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT
            )
            return ()
        except (ManagementError, OSError, sqlite3.Error, UnicodeError):
            return ()

    def _prefilter(
        self,
        db: sqlite3.Connection,
        terms: tuple[str, ...],
        cutoff: float,
    ) -> list[tuple[sqlite3.Row, NoteControl]]:
        """Rank by coverage, rarity and first-hit span before fetching any note bodies."""
        _deadline(cutoff)
        rows = db.execute(
            "SELECT " + _COLUMNS + _JOIN + " WHERE d.path>=? AND d.path<? ORDER BY d.path LIMIT ?",
            (STATE_ROOT, _END, _MAX_PATHS + 1),
        ).fetchall()
        if len(rows) > _MAX_PATHS:
            return []
        eligible: dict[str, tuple[sqlite3.Row, NoteControl]] = {}
        now = self.app.clock.now()
        for row in rows:
            if (
                row["kind"] != "file"
                or row["revision"] != row["projected_revision"]
                or not positive(row["revision"])
                or not positive(row["size"])
                or row["size"] > self.limit
                or not ordinary(row["path"])
            ):
                continue
            ctl = NoteControl.parse(row["control"])
            if not ctl or ctl.paused or _expired(ctl, now):
                continue
            eligible[row["path"]] = row, ctl
            self.last_scan.scan_bytes += row["size"]
        self.last_scan.documents = len(eligible)
        if len(eligible) > min(self.store.cfg.max_files, 500) or self.last_scan.scan_bytes > min(
            self.store.cfg.max_total_bytes, 4 * 1024 * 1024
        ):
            return []

        # Return just the first byte offset of each anchor. Reuse the same instr
        # probes for membership and proximity, without transferring any note text.
        expressions = []
        for term in terms:
            column = "CAST(lower(content) AS BLOB)" if re.search("[a-z]", term) else "content"
            expressions.append(f"instr({column},?)")
        offsets = ",".join(expressions)
        values = [word.encode() for word in terms]
        keys = list(eligible)
        counts = [0] * len(terms)
        matches: list[tuple[str, int, int]] = []
        for start in range(0, len(keys), _MAX_DOCS):
            _deadline(cutoff)
            group = keys[start : start + _MAX_DOCS]
            placeholders = ",".join("?" * len(group))
            self.last_scan.batches += 1
            for key, *positions in db.execute(
                f"SELECT path,{offsets} FROM memory_documents WHERE path IN ({placeholders})",
                (*values, *group),
            ):
                title = _title(key, eligible[key][1]).lower()
                mask = 0
                left, right = _MAX_FILE + 1, 0
                for index, word in enumerate(terms):
                    # Like the final ranker, only the terms missing from the title
                    # need to occur together in the body. A title-only hit spans zero.
                    if word not in title:
                        position = positions[index]
                        if not position:
                            continue
                        left = min(left, position)
                        right = max(right, position + len(values[index]))
                    mask |= 1 << index
                    counts[index] += 1
                if mask:
                    matches.append((key, mask, right - left if right else 0))

        def relevance(pair: tuple[str, int, int]) -> tuple[int, float, int, str]:
            path, mask, span = pair
            rarity = sum(1 / n for i, n in enumerate(counts) if mask & (1 << i))
            return -mask.bit_count(), -rarity, span, eligible[path][1].id

        # Automatic ranking needs all anchors. If the corpus has an exact anchor group,
        # avoid loading incidental one-word distractors. With no full match, retain the
        # ranked partial group so Unicode normalization may still find all the anchors.
        full = (1 << len(terms)) - 1
        exact = [pair for pair in matches if pair[1] == full]
        matches = exact or matches
        matches.sort(key=relevance)
        _deadline(cutoff)
        return [eligible[path] for path, _, _ in matches]

    def _read_batch(
        self,
        db: sqlite3.Connection,
        pending: list[tuple[sqlite3.Row, NoteControl]],
        limit: int,
        max_bytes: int,
        deadline: float,
    ) -> tuple[Candidate, ...]:
        selected: list[tuple[sqlite3.Row, NoteControl]] = []
        for row, ctl in pending:
            if row["size"] > max_bytes:
                continue
            max_bytes -= row["size"]
            selected.append((row, ctl))
            if len(selected) == limit:
                break
        if not selected:
            return ()
        _deadline(deadline)
        keys = [row["path"] for row, _ in selected]
        data = dict(
            db.execute(
                f"SELECT path,content FROM memory_documents WHERE path IN ({','.join('?' * len(keys))})",
                keys,
            )
        )
        stats = self.last_scan
        stats.candidates = len(data)
        stats.candidate_bytes = sum(map(len, data.values()))
        results = []
        for row, ctl in selected:
            _deadline(deadline)
            key = row["path"]
            raw = data[key]
            title = _title(key, ctl)
            if not _valid_text(raw, title, automatic=True):
                continue
            try:
                disk = self.journal.bounded_disk(key, len(raw))
            except OSError:
                continue
            stats.disk_bytes += len(disk[1] or b"")
            if disk == ("file", raw):
                results.append(
                    Candidate(
                        ctl.id, ctl.generation, row["revision"], title, clean_text(raw.decode())
                    )
                )
        return tuple(results)

    def _unchanged(self, refs: Sequence[Ref], required: Preference) -> bool:
        """Check controls and preference in one new statement after the disk reads."""
        if not refs:
            return True
        identities = {NOTE_ID + ref.id: ref for ref in refs}
        if len(identities) != len(refs):
            return False
        rows = self.db.query(
            "SELECT r.key, (SELECT value FROM kv WHERE key=?) AS preference,"
            + _COLUMNS
            + _JOIN
            + "JOIN kv r ON r.value=d.path WHERE r.key IN ("
            + ",".join("?" * len(refs))
            + ")",
            (_PREF, *identities),
        )
        if len(rows) != len(refs) or _preference(rows[0]["preference"]) != required:
            return False
        for row in rows:
            ref = identities[row["key"]]
            control = NoteControl.parse(row["control"])
            if (
                not control
                or control.paused
                or _expired(control, self.app.clock.now())
                or ref.id != control.id
                or ref.generation != control.generation
                or row["kind"] != "file"
                or not ordinary(row["path"])
                or row["revision"] != ref.revision
                or row["projected_revision"] != ref.revision
            ):
                return False
        return True
