"""SQLite is the source of truth; the editable memory files are a copy of it (a "projection").

If the process crashes, the copy can be rebuilt. Every change stores the complete new content of
the file, not an instruction like "append", so replaying a change after a crash cannot append
twice. Reads inside a transaction see the changes made so far; the files themselves change only
after COMMIT. If the owner edits a file that has no pending change, that edit is imported. If the
owner edits a file while a committed change to it is still waiting to be written, the owner's
content wins and is saved as a new version instead of being overwritten. A file that still matches
either the old or the new content is safe to write again, even after a crash that came after the
file was replaced but before the change was marked as done.

SQLite 是事实的来源；可编辑的记忆文件是它的一份副本（一种“投影”）。

进程崩溃的话，副本可以重建。每次改动存的都是文件完整的新内容，而不是像“追加”这样的指令，所以崩溃之后
重放一次改动，不会追加两次。事务内部的读取，能看到到目前为止所做的改动；文件本身只在 COMMIT 之后才改
变。主人编辑了一个没有待处理改动的文件，这次编辑就会被导入。主人编辑的文件，如果有一次已提交的改动还
在等着写入，就以主人的内容为准，保存成一个新版本，而不是被覆盖。一个仍然和旧内容或新内容之一一致的文
件，可以放心再写一次，哪怕崩溃发生在文件被替换之后、改动被标记为完成之前。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from personal_agent.clock import Clock
from personal_agent.db import Database

Snapshot = tuple[str, bytes | None]
MISSING: Snapshot = ("missing", None)
STATE_ROOT = "/memories/state/"
NOTE_KEY = "memory:note:"
NOTE_ID = "memory:ref:"
REMOVED = "memory:removed:"
REVIEW = "memory:review:"
MAX_INT = 2**53 - 1


def positive(value: object) -> bool:
    return type(value) is int and 0 < value <= MAX_INT


def ordinary(key: str, *, directory: bool = False) -> bool:
    """The same allowlist applies to disk imports, management and automatic lookup."""
    if not isinstance(key, str) or not key.startswith(STATE_ROOT) or len(key) > 1024:
        return False
    name = key[len(STATE_ROOT) :].lower()
    parts = name.split("/")
    return (
        (directory or name.endswith((".md", ".markdown", ".txt")))
        and not any(c in name for c in ("\\", "\x00", "%2e", "%2f", "%5c", "\r", "\n"))
        and all(part and not part.startswith(".") for part in parts)
        and not {"tasks", "knowledge", "node_modules", "memory.md", "proposals.md"}.intersection(
            parts
        )
    )


@dataclass(frozen=True, slots=True)
class NoteControl:
    """Non-model-editable identity and recommendation state, committed with the file."""

    id: str
    generation: int = 1
    paused: bool = False
    title: str | None = None
    source: str = "unknown"
    turn_id: int | None = None
    expires_at: float | None = None

    @classmethod
    def parse(cls, raw: str | None) -> NoteControl | None:
        if not isinstance(raw, str) or not raw or len(raw) > 2048:
            return None
        try:
            data = json.loads(raw)
            if not {"id", "generation", "paused", "expires_at"}.issubset(data):
                return None
            value = cls(**data)
            if (
                re.fullmatch("[0-9a-f]{32}", value.id)
                and positive(value.generation)
                and type(value.paused) is bool
                and value.source in ("manual", "chat", "agent", "dream", "external", "unknown")
                and (value.turn_id is None or positive(value.turn_id))
                and (
                    value.title is None
                    or (isinstance(value.title, str) and 0 < len(value.title) <= 120)
                )
                and (
                    value.expires_at is None
                    or (type(value.expires_at) in (float, int) and math.isfinite(value.expires_at))
                )
            ):
                return value
        except (TypeError, ValueError, OverflowError, RecursionError):
            pass
        return None


class ProjectionChanged(OSError):
    """The filesystem is no longer the verified copy."""


def _text(data: bytes | None) -> str | None:
    if data is None:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


class MemoryJournal:
    def __init__(self, root: Path, db: Database, clock: Clock) -> None:
        self.root = root.resolve()
        self.original_root = root
        self.db = db
        self.clock = clock

    def control(self, key: str) -> NoteControl | None:
        return NoteControl.parse(self.db.kv_get(NOTE_KEY + key))

    def put_control(self, key: str, value: NoteControl) -> None:
        with self.db.tx():
            self.db.kv_set(NOTE_KEY + key, json.dumps(asdict(value)), now=self.clock.now())
            self.db.kv_set(NOTE_ID + value.id, key, now=self.clock.now())

    def reviewed(self, key: str) -> None:
        """Fence earlier runs, including ones with the same clock tick as this review."""
        self.db.kv_set(
            REVIEW + key,
            str(self.db.scalar("SELECT coalesce(max(rowid),0) FROM runs")),
            now=self.clock.now(),
        )

    def enrol(self, key: str, source: str = "unknown") -> NoteControl | None:
        """Only enrol an untracked file. A dangling reference could be a paused note."""
        if self.db.kv_get(NOTE_KEY + key) is not None or self.db.one(
            "SELECT 1 FROM kv WHERE key GLOB 'memory:ref:*' AND value=? LIMIT 1", (key,)
        ):
            return None
        ctl = NoteControl(secrets.token_hex(16), source=source, paused=source == "external")
        self.put_control(key, ctl)
        return ctl

    def _track(self, key: str, kind: str, source: str, *, moved_from: str | None = None) -> None:
        # Called inside the transaction which changes the document. Moving a directory moves
        # each child separately. Never infer identity by comparing filenames or text.
        if moved_from:
            previous = self.control(moved_from)
            if previous is not None:
                # Preserve the old path against stale re-creation and protect the new
                # name too. A more recent review of the destination must win.
                self.db.execute(
                    """INSERT INTO kv(key,value,updated_at)
                       SELECT ?,value,updated_at FROM kv WHERE key=?
                       ON CONFLICT(key) DO UPDATE SET
                           value=excluded.value,updated_at=excluded.updated_at
                       WHERE excluded.updated_at>kv.updated_at
                          OR (excluded.updated_at=kv.updated_at
                              AND CAST(excluded.value AS INTEGER)>CAST(kv.value AS INTEGER))""",
                    (REVIEW + key, REVIEW + moved_from),
                )
                self.db.execute("DELETE FROM kv WHERE key=?", (NOTE_KEY + moved_from,))
                self.put_control(key, replace(previous, generation=previous.generation + 1))
                return
            source = "external"
        raw = self.db.kv_get(NOTE_KEY + key)
        if kind == "file":
            if raw is None and ordinary(key):
                self.enrol(key, source)
            return
        previous = NoteControl.parse(raw)
        if previous is None:
            return
        self.db.execute(
            "DELETE FROM kv WHERE key IN (?,?)", (NOTE_KEY + key, NOTE_ID + previous.id)
        )
        # A short-lived pointer lets a receipt distinguish removal from projection failure.
        now = self.clock.now()
        self.db.kv_set(REMOVED + previous.id, key, now=now)
        self.db.execute(
            """DELETE FROM kv WHERE key IN (
                SELECT key FROM kv WHERE key GLOB 'memory:removed:*'
                ORDER BY updated_at DESC, rowid DESC LIMIT -1 OFFSET 2048)
                OR (key GLOB 'memory:removed:*' AND updated_at < ?)""",
            (now - 30 * 86400,),
        )

    @contextmanager
    def directory(self, key: str) -> Iterator[int]:
        """Open relative to the memory root without following any link, including parents."""
        if not ordinary(key) or self.original_root.is_symlink():
            raise ProjectionChanged
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.root, flags)
        try:
            for part in key.removeprefix("/memories/").split("/")[:-1]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def bounded_disk(self, key: str, limit: int) -> Snapshot:
        """Read only a small regular file. Refuse replaced, growing or multiply-linked files."""
        name = key.rsplit("/", 1)[-1]
        try:
            with self.directory(key) as parent:
                info = os.stat(name, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
                    raise ProjectionChanged
                fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
                try:
                    actual = os.fstat(fd)
                    if not os.path.samestat(info, actual) or actual.st_size != info.st_size:
                        raise ProjectionChanged
                    data = os.read(fd, info.st_size)
                    final = os.stat(name, dir_fd=parent, follow_symlinks=False)
                    if (
                        not os.path.samestat(info, final)
                        or final.st_nlink != 1
                        or len(data) != info.st_size
                        or info.st_size != final.st_size
                        or info.st_ctime_ns != final.st_ctime_ns
                    ):
                        raise ProjectionChanged
                    return "file", data
                finally:
                    os.close(fd)
        except FileNotFoundError:
            return MISSING

    def key(self, path: Path) -> str:
        relative = path.relative_to(self.root).as_posix()
        return "/memories" if relative == "." else "/memories/" + relative

    def path(self, key: str) -> Path:
        if not key.startswith("/memories/"):
            raise ValueError("invalid memory projection path")
        relative = Path(key.removeprefix("/memories/"))
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("invalid memory projection path")
        target = self.root / relative
        # Never replay through an owner-created symlink out of the memory tree.
        # 绝不通过主人创建的、指向记忆树之外的符号链接去重放。
        resolved = target.resolve()
        if self.root not in resolved.parents:
            raise OSError("memory projection resolves outside its root")
        return target

    @staticmethod
    def disk(path: Path) -> Snapshot:
        if path.is_symlink():
            raise OSError("memory projections cannot replace symbolic links")
        if path.is_dir():
            return "directory", None
        try:
            if path.exists() and not path.is_file():
                raise OSError("memory projections require regular files")
            return "file", path.read_bytes()
        except (FileNotFoundError, NotADirectoryError):
            return MISSING

    def _import(self, key: str, current: Snapshot, row: Any = None) -> None:
        revision = int(row["revision"]) + 1 if row is not None else 1
        kind, data = current
        with self.db.tx():
            self.db.execute(
                """INSERT INTO memory_documents(path, kind, content, revision, projected_revision,
                                                base_kind, base_content, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(path) DO UPDATE SET kind=excluded.kind, content=excluded.content,
                       revision=excluded.revision, projected_revision=excluded.projected_revision,
                       base_kind=excluded.base_kind, base_content=excluded.base_content,
                       updated_at=excluded.updated_at""",
                (key, kind, data, revision, revision, kind, data, self.clock.now()),
            )
            self._track(key, kind, "external")
            if row is not None and (row["kind"] == "file" or kind == "file"):
                if ordinary(key):
                    self.reviewed(key)
                self.db.execute(
                    """INSERT INTO memory_versions(path, action, old_content, new_content, actor, created_at)
                       VALUES (?, ?, ?, ?, 'user', ?)""",
                    (
                        key,
                        "delete"
                        if kind == "missing"
                        else "create"
                        if row["kind"] == "missing"
                        else "update",
                        _text(row["content"]),
                        _text(data),
                        self.clock.now(),
                    ),
                )

    def get(self, path: Path) -> Snapshot:
        key = self.key(path)
        row = self.db.one("SELECT * FROM memory_documents WHERE path = ?", (key,))
        if row is not None and row["revision"] != row["projected_revision"]:
            return row["kind"], row["content"]
        current = self.disk(path)
        if (row is None and current == MISSING) or (
            row is not None and current == (row["kind"], row["content"])
        ):
            # 普通的读取路径不拿 SQLite 的写锁
            return current  # the ordinary read path takes no SQLite write lock
        with self.db.tx():
            latest = self.db.one("SELECT * FROM memory_documents WHERE path = ?", (key,))
            if latest is not None and (
                latest["revision"] != latest["projected_revision"]
                or row is None
                or latest["revision"] != row["revision"]
            ):
                return latest["kind"], latest["content"]
            self._import(key, current, latest)
            return current

    def stage(
        self,
        path: Path,
        snapshot: Snapshot,
        *,
        source: str = "unknown",
        moved_from: str | None = None,
        expected: Snapshot | None = None,
    ) -> None:
        key = self.key(path)
        with self.db.tx():
            before = (
                self.get(path)
                if expected is None
                else self.bounded_disk(key, len(expected[1] or b""))
            )
            row = self.db.one("SELECT * FROM memory_documents WHERE path = ?", (key,))
            if expected is not None and (
                before != expected
                or (row is None and expected != MISSING)
                or (
                    row is not None
                    and (
                        row["revision"] != row["projected_revision"]
                        or expected != (row["kind"], row["content"])
                    )
                )
            ):
                raise ProjectionChanged
            revision = int(row["revision"]) + 1 if row else 1
            projected = int(row["projected_revision"]) if row else 0
            base = (row["base_kind"], row["base_content"]) if row else before
            self.db.execute(
                """INSERT INTO memory_documents(path, kind, content, revision, projected_revision,
                                                base_kind, base_content, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(path) DO UPDATE SET kind=excluded.kind, content=excluded.content,
                       revision=excluded.revision, updated_at=excluded.updated_at""",
                (key, *snapshot, revision, projected, *base, self.clock.now()),
            )
            self._track(key, snapshot[0], source, moved_from=moved_from)
            self.db.after_commit(self.recover if expected is None else self._recover_review)

    def _recover_review(self) -> None:
        # The generic callback logs exception text and tracebacks, which may identify
        # a private note. Preserve the pending projection and a safe diagnostic only.
        try:
            self.recover()
        except Exception:
            logging.getLogger(__name__).error("post-commit projection failed, recovery will retry")

    def entries(
        self, directory: Path, *, recursive: bool = True, ignore_errors: bool = False
    ) -> dict[Path, Snapshot]:
        """Visible descendants, including staged creations/deletions in an outer transaction.

        可见的后代，包括外层事务里已暂存的创建和删除。
        """
        paths: set[Path] = set()
        if directory.is_dir():
            for parent, dirs, files in os.walk(directory, followlinks=False):
                dirs[:] = [
                    name
                    for name in dirs
                    if not name.startswith(".") and not (Path(parent) / name).is_symlink()
                ]
                paths.update(
                    Path(parent) / name
                    for name in [*dirs, *files]
                    if not name.startswith(".") and not (Path(parent) / name).is_symlink()
                )
                if not recursive:
                    break
        prefix = self.key(directory).rstrip("/") + "/"
        for row in self.db.query(
            "SELECT path FROM memory_documents WHERE substr(path, 1, ?) = ?",
            (len(prefix), prefix),
        ):
            try:
                path = self.path(row["path"])
            except OSError:
                if ignore_errors:
                    continue
                raise
            if recursive or path.parent == directory:
                paths.add(path)
        entries: dict[Path, Snapshot] = {}
        for path in paths:
            try:
                value = self.get(path)
            except OSError:
                if ignore_errors:
                    continue
                raise
            if value != MISSING:
                entries[path] = value
        return entries

    def modified_at(self, path: Path) -> float:
        """Pending revisions use their commit time; projected files retain owner mtime edits.

        待处理的修订用它们的提交时间；已投影的文件保留主人对 mtime 的编辑。
        """
        row = self.db.one(
            "SELECT revision, projected_revision, updated_at FROM memory_documents WHERE path = ?",
            (self.key(path),),
        )
        if row is not None and row["revision"] != row["projected_revision"]:
            return float(row["updated_at"])
        return path.stat().st_mtime

    def _replace(self, path: Path, data: bytes) -> None:
        key = self.key(path)
        if ordinary(key):
            # Recheck *after* writing the temporary file. An editor can change the
            # projection between recover() inspecting it and the final replacement.
            row = self.db.row(
                "SELECT base_kind,base_content FROM memory_documents WHERE path=?", (key,)
            )
            base = row["base_kind"], row["base_content"]
            with self.directory(key) as parent:
                temp = ".projection-" + secrets.token_hex(12)
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
                try:
                    with os.fdopen(fd, "wb") as file:
                        file.write(data)
                        file.flush()
                        os.fsync(file.fileno())
                    if self.bounded_disk(key, len(base[1] or b"")) != base:
                        raise ProjectionChanged
                    if base == MISSING:
                        # Atomic create-if-absent, even if another writer won the last race.
                        os.link(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                    else:
                        os.replace(temp, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                finally:
                    with suppress(FileNotFoundError):
                        os.unlink(temp, dir_fd=parent)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp-{secrets.token_hex(4)}")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def recover(self) -> None:
        """Idempotently project committed bytes. Called at startup and after every commit.

        幂等地投影已提交的字节。启动时和每次提交之后调用。
        """
        rows = self.db.query(
            "SELECT path, kind FROM memory_documents WHERE revision != projected_revision"
        )
        # Parents before children when creating, children before parents when removing.
        # 创建时先父后子，删除时先子后父。
        rows.sort(
            key=lambda row: (
                row["kind"] == "missing",
                -len(row["path"]) if row["kind"] == "missing" else len(row["path"]),
            )
        )
        for candidate in rows:
            with self.db.tx():
                row = self.db.one(
                    "SELECT * FROM memory_documents WHERE path = ?", (candidate["path"],)
                )
                if row is None or row["revision"] == row["projected_revision"]:
                    continue
                path = self.path(row["path"])
                desired = row["kind"], row["content"]
                base = row["base_kind"], row["base_content"]
                note = ordinary(row["path"]) and "directory" not in (desired[0], base[0])
                limit = max(65536, len(desired[1] or b""), len(base[1] or b""))
                actual = self.bounded_disk(row["path"], limit) if note else self.disk(path)
                if actual not in (desired, base):
                    # 保留主人同时做的编辑
                    self._import(row["path"], actual, row)  # preserve a concurrent owner edit
                    continue
                if actual != desired:
                    if desired[0] == "file":
                        self._replace(path, desired[1] or b"")
                    elif desired[0] == "directory":
                        path.mkdir(parents=True, exist_ok=True)
                    elif note:
                        with self.directory(row["path"]) as parent:
                            if self.bounded_disk(row["path"], limit) != base:
                                raise ProjectionChanged
                            os.unlink(path.name, dir_fd=parent)
                    elif path.is_dir():
                        # 绝不递归删除新加进来的主人文件
                        path.rmdir()  # never recursively delete a newly added owner file
                    else:
                        path.unlink(missing_ok=True)
                if note and self.bounded_disk(row["path"], limit) != desired:
                    raise ProjectionChanged
                self.db.execute(
                    """UPDATE memory_documents SET projected_revision=revision,
                           base_kind=kind, base_content=content WHERE path = ?""",
                    (row["path"],),
                )
