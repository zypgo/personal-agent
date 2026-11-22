"""One row per task that the owner can follow like a conversation: where it was handed out from,
whether it is put away, and where its note is. Everything else about a task is derived.

主人可以像对话一样跟进的每个任务一行：它是从哪里派出去的，有没有被收起来，它的笔记在哪里。任务的其他
一切，都是推导出来的。
"""

from __future__ import annotations

import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE threads (
            task_id TEXT PRIMARY KEY, session_key TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL DEFAULT '', recipient TEXT,
            archived_at REAL, snoozed_until REAL, note_path TEXT, created_at REAL NOT NULL
        )"""
    )
    conn.execute("CREATE INDEX threads_archived ON threads(archived_at)")
