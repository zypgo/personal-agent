"""SQLite access: WAL, short busy timeout, explicit transactions, forward-only migrations.

One `Database` object owns one connection. The agent's I/O volume is tiny and every
statement is a local file operation, so synchronous calls are fine even from async code;
an RLock keeps the connection safe if a tool runs in a worker thread.

SQLite 访问：WAL、很短的忙等待超时、显式事务、只向前的迁移。

一个 `Database` 对象拥有一个连接。agent 的 I/O 量很小，每条语句都只是对本地文件的操作，所以即使在异
步代码里，同步调用也没问题；如果一个工具在工作线程里运行，RLock 能保证连接是安全的。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from personal_agent.collaboration.schema import migrate as migrate_collaboration
from personal_agent.execution.schema import migrate as migrate_execution
from personal_agent.nodes.schema import migrate as migrate_nodes
from personal_agent.orchestration.artifact_schema import migrate as migrate_agent_artifacts
from personal_agent.orchestration.schema import migrate as migrate_orchestration
from personal_agent.orchestration.thread_schema import migrate as migrate_threads
from personal_agent.parsing import loads_json
from personal_agent.security.sanitize import scrub_tree
from personal_agent.vault.schema import migrate as migrate_vault_versions

log = logging.getLogger(__name__)


def _transcript_search_index(conn: sqlite3.Connection) -> None:
    """A full-text index over what the owner and the agent said (`Transcript.search`).

    Trigram tokenizer: any word of three or more characters is found as a part of a longer one,
    and Chinese, Japanese and Korean text, which has no spaces to split on, works the same way.
    Words shorter than that are looked up by scanning instead.

    Skipped, not failed, when this SQLite was built without FTS5 or without that tokenizer: the
    search scans the table then, which is slower and unranked but finds the same messages. The
    triggers keep the index in step with the table, and an index added later is filled from it.

    对主人和 agent 说过的话做的全文索引（`Transcript.search`）。

    三元组分词器：任何三个字符以上的词，都能作为更长的词的一部分被找到，没有空格可以切分的中文、日文
    和韩文，也同样可以。比这更短的词，改用扫描来查。

    如果这个 SQLite 编译时没带 FTS5，或没带这种分词器，就跳过，不算失败：这时搜索改为扫描整张表，更
    慢、没有排序，但能找到同样的消息。触发器让索引和表保持同步，以后才加上的索引，会用表里的数据填充。
    """
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE transcript_fts USING fts5("
            "text, content='transcript', content_rowid='id', tokenize='trigram')"
        )
    except sqlite3.OperationalError:
        return
    conn.execute(
        """CREATE TRIGGER transcript_fts_insert AFTER INSERT ON transcript BEGIN
             INSERT INTO transcript_fts(rowid, text) VALUES (new.id, new.text);
           END"""
    )
    conn.execute(
        """CREATE TRIGGER transcript_fts_delete AFTER DELETE ON transcript BEGIN
             INSERT INTO transcript_fts(transcript_fts, rowid, text) VALUES ('delete', old.id, old.text);
           END"""
    )
    conn.execute(
        """CREATE TRIGGER transcript_fts_update AFTER UPDATE OF text ON transcript BEGIN
             INSERT INTO transcript_fts(transcript_fts, rowid, text) VALUES ('delete', old.id, old.text);
             INSERT INTO transcript_fts(rowid, text) VALUES (new.id, new.text);
           END"""
    )
    conn.execute("INSERT INTO transcript_fts(transcript_fts) VALUES ('rebuild')")


# --------------------------------------------------------------------------------------
# Migrations. Append only; never edit a released migration. A step is a SQL script, or a function
# for the rare change that has to look at what this SQLite can do before it acts.
# 迁移。只追加，绝不修改已经发布的迁移。一个步骤是一个 SQL 脚本，或者一个函数，用于那种少见的、在动
# 手之前必须先看这个 SQLite 能做什么的改动。
# --------------------------------------------------------------------------------------
MIGRATIONS: list[str | Callable[[sqlite3.Connection], None]] = [
    # ---- 1: iteration 1 kernel ----------------------------------------------------------
    # ---- 1：第 1 轮迭代，内核 ----
    """
    -- Event inbox: everything that can wake the agent lands here first.
    CREATE TABLE events (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        source           TEXT NOT NULL,     -- cli | web | telegram | webhook:<name> | timer | system
        kind             TEXT NOT NULL,     -- message | timer | approval_response | webhook | system
        session_key      TEXT NOT NULL,
        payload          TEXT NOT NULL,     -- JSON
        external_id      TEXT,              -- idempotency key within `source`
        trust            TEXT NOT NULL DEFAULT 'owner',   -- owner | untrusted
        status           TEXT NOT NULL DEFAULT 'pending', -- pending | leased | done | dead
        attempts         INTEGER NOT NULL DEFAULT 0,      -- claims so far (poison-pill guard)
        lease_owner      TEXT,
        lease_expires_at REAL,
        last_error       TEXT,
        created_at       REAL NOT NULL,
        available_at     REAL NOT NULL,     -- not claimable before this (retry backoff / delay)
        done_at          REAL
    );
    CREATE UNIQUE INDEX events_dedupe ON events(source, external_id) WHERE external_id IS NOT NULL;
    CREATE INDEX events_ready ON events(status, available_at);
    CREATE INDEX events_session ON events(session_key, status);

    -- Append-only transcript. The model-visible history is a projection of this table.
    CREATE TABLE session_events (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        session_key TEXT NOT NULL,
        kind        TEXT NOT NULL,          -- item | tombstone | clear | compaction
        item        TEXT NOT NULL,          -- JSON
        event_id    INTEGER,                -- inbox event this item came from (idempotent append)
        run_id      TEXT,
        created_at  REAL NOT NULL
    );
    CREATE INDEX session_events_key ON session_events(session_key, id);
    CREATE UNIQUE INDEX session_events_event ON session_events(session_key, event_id)
        WHERE event_id IS NOT NULL AND kind = 'item';

    -- Outbox: everything the agent says goes through here. "Sent" means confirmed delivered.
    CREATE TABLE outbox (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        session_key TEXT NOT NULL,
        channel     TEXT NOT NULL,          -- cli | web | telegram | ...
        recipient   TEXT,                   -- channel-specific address (chat id, ...)
        kind        TEXT NOT NULL DEFAULT 'message',  -- message | approval_request | notice
        payload     TEXT NOT NULL,          -- JSON {text, ...}
        urgency     TEXT NOT NULL DEFAULT 'normal',   -- urgent | normal | low
        status      TEXT NOT NULL DEFAULT 'pending',  -- pending | sending | sent | maybe_sent | failed | cancelled
        on_sent     TEXT,                   -- JSON list of memory commands applied after confirmation
        run_id      TEXT,
        attempts    INTEGER NOT NULL DEFAULT 0,
        last_error  TEXT,
        dedupe_key  TEXT,
        created_at  REAL NOT NULL,
        not_before  REAL NOT NULL,
        claimed_at  REAL,                   -- when the dispatcher started sending (crash detection)
        sent_at     REAL
    );
    CREATE UNIQUE INDEX outbox_dedupe ON outbox(dedupe_key) WHERE dedupe_key IS NOT NULL;
    CREATE INDEX outbox_due ON outbox(status, not_before);

    -- One row per agent run (a wake-up): what triggered it, how it ended, what it cost.
    CREATE TABLE runs (
        id               TEXT PRIMARY KEY,
        session_key      TEXT NOT NULL,
        trigger          TEXT NOT NULL,     -- comma separated event kinds
        profile          TEXT NOT NULL,     -- full | scheduled | untrusted | dream
        status           TEXT NOT NULL,     -- running | completed | silent | failed | paused_budget | awaiting_approval | cancelled
        model            TEXT,
        event_ids        TEXT,              -- JSON list
        started_at       REAL NOT NULL,
        finished_at      REAL,
        requests         INTEGER NOT NULL DEFAULT 0,
        input_tokens     INTEGER NOT NULL DEFAULT 0,
        cached_tokens    INTEGER NOT NULL DEFAULT 0,
        output_tokens    INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd         REAL NOT NULL DEFAULT 0,
        tool_calls       INTEGER NOT NULL DEFAULT 0,
        tainted          INTEGER NOT NULL DEFAULT 0,
        final_text       TEXT,
        error            TEXT
    );
    CREATE INDEX runs_session ON runs(session_key, started_at);
    CREATE INDEX runs_started ON runs(started_at);

    -- Every write to agent memory is versioned so it can be inspected and rolled back.
    CREATE TABLE memory_versions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        path        TEXT NOT NULL,          -- virtual path, e.g. /memories/state/notes.md
        action      TEXT NOT NULL,          -- create | update | delete | rename
        old_content TEXT,
        new_content TEXT,
        actor       TEXT NOT NULL,          -- agent | user | dream | system
        run_id      TEXT,
        created_at  REAL NOT NULL
    );
    CREATE INDEX memory_versions_path ON memory_versions(path, id);

    -- Small key/value state (last dream time, counters, ...).
    CREATE TABLE kv (
        key        TEXT PRIMARY KEY,
        value      TEXT NOT NULL,
        updated_at REAL NOT NULL
    );
    """,
    # ---- 2: iteration 2 always-on loop ----------------------------------------------------
    # ---- 2：第 2 轮迭代，一直开着的循环 ----
    """
    -- Timers: follow-ups the agent sets for itself, and recurring schedules.
    CREATE TABLE timers (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        name          TEXT NOT NULL,
        kind          TEXT NOT NULL CHECK (kind IN ('followup', 'schedule')),
        cron          TEXT,                  -- 5-field cron expression (schedule only)
        tz            TEXT,                  -- IANA zone the cron expression is evaluated in
        due_at        REAL NOT NULL,         -- next firing, UTC epoch seconds
        prompt        TEXT NOT NULL,         -- what the agent is told when it fires
        session_key   TEXT NOT NULL,
        trust         TEXT NOT NULL DEFAULT 'owner' CHECK (trust IN ('owner', 'untrusted')),
        status        TEXT NOT NULL DEFAULT 'active'
                      CHECK (status IN ('active', 'paused', 'fired', 'cancelled')),
        misfire       TEXT NOT NULL DEFAULT 'fire_once' CHECK (misfire IN ('fire_once', 'skip')),
        created_by    TEXT NOT NULL DEFAULT 'owner',   -- owner | agent | system
        created_at    REAL NOT NULL,
        last_fired_at REAL,
        fire_count    INTEGER NOT NULL DEFAULT 0
    );
    CREATE UNIQUE INDEX timers_live_name ON timers(name) WHERE status IN ('active', 'paused');
    CREATE INDEX timers_due ON timers(due_at) WHERE status = 'active';

    -- Approvals: a tool call that must wait for the owner. The run is suspended (run_states)
    -- until every approval of that run is decided.
    CREATE TABLE approvals (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id      TEXT NOT NULL,
        session_key TEXT NOT NULL,
        call_id     TEXT NOT NULL,           -- the model's tool call id
        tool        TEXT NOT NULL,
        summary     TEXT NOT NULL,           -- what the owner is asked to approve (redacted)
        status      TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'denied', 'expired', 'superseded')),
        created_at  REAL NOT NULL,
        expires_at  REAL NOT NULL,
        decided_at  REAL,
        decided_by  TEXT,
        note        TEXT
    );
    CREATE UNIQUE INDEX approvals_call ON approvals(run_id, call_id);
    CREATE INDEX approvals_status ON approvals(status, expires_at);
    CREATE INDEX approvals_session ON approvals(session_key, status);

    -- A suspended run: the SDK's serialized RunState plus what we need to rebuild its context.
    -- Stays on this machine; it contains the conversation so far.
    CREATE TABLE run_states (
        run_id      TEXT PRIMARY KEY,
        session_key TEXT NOT NULL,
        state       TEXT NOT NULL,
        meta        TEXT NOT NULL,           -- JSON: profile, origin, trust, taint reasons
        created_at  REAL NOT NULL
    );

    -- Every tool call and what the policy decided about it.
    CREATE TABLE audit (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        ts          REAL NOT NULL,
        run_id      TEXT,
        session_key TEXT,
        call_id     TEXT,                    -- the model's tool call id
        tool        TEXT NOT NULL,
        category    TEXT,
        verdict     TEXT NOT NULL,           -- allow | ask | deny
        layer       TEXT,                    -- which policy layer decided
        reason      TEXT,
        args        TEXT,                    -- redacted and truncated
        detail      TEXT,
        outcome     TEXT,                    -- ok | error | denied | rejected | expired | superseded | unavailable | timeout | pending
        duration_ms INTEGER,
        tainted     INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX audit_ts ON audit(ts);
    CREATE INDEX audit_run ON audit(run_id);
    CREATE UNIQUE INDEX audit_call ON audit(run_id, call_id) WHERE call_id IS NOT NULL;
    """,
    # ---- 3: iteration 3b, MCP tool pins -------------------------------------------------
    # ---- 3：第 3b 轮迭代，MCP 工具的固定 ----
    """
    -- What the owner reviewed of each MCP tool: a tool whose definition differs from its pin
    -- (a changed description is how a server turns hostile after an update) is withheld.
    CREATE TABLE mcp_pins (
        server      TEXT NOT NULL,
        tool        TEXT NOT NULL,
        digest      TEXT NOT NULL,           -- sha256 of the canonical definition
        definition  TEXT NOT NULL,           -- JSON, kept so a review can show what changed
        pinned_at   REAL NOT NULL,
        pinned_by   TEXT NOT NULL,           -- owner | auto
        PRIMARY KEY (server, tool)
    );
    """,
    # ---- 4: iteration 4a, chat channels --------------------------------------------------
    # ---- 4：第 4a 轮迭代，聊天渠道 ----
    """
    -- Who may talk to the agent on a chat channel. Only the owner, at this machine, adds rows.
    CREATE TABLE senders (
        channel      TEXT NOT NULL,
        sender       TEXT NOT NULL,          -- the channel's stable id (a Telegram user id)
        label        TEXT NOT NULL DEFAULT '',   -- a display name, for the owner's eyes only
        approved_at  REAL NOT NULL,
        last_seen_at REAL,
        PRIMARY KEY (channel, sender)
    );

    -- Someone who is not approved yet and was given a code to show the owner.
    CREATE TABLE pairings (
        code         TEXT PRIMARY KEY,
        channel      TEXT NOT NULL,
        sender       TEXT NOT NULL,
        label        TEXT NOT NULL DEFAULT '',
        created_at   REAL NOT NULL,
        expires_at   REAL NOT NULL,
        notified_at  REAL                    -- when the code was actually shown to the requester
    );
    CREATE UNIQUE INDEX pairings_sender ON pairings(channel, sender);

    -- What the owner said and what reached them, in order, on every channel: the history the
    -- apps show. Separate from session_events, which is what the *model* sees (and which
    -- `/new` and compaction rewrite the view of).
    CREATE TABLE transcript (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        at         REAL NOT NULL,
        direction  TEXT NOT NULL,            -- in | out
        channel    TEXT NOT NULL,
        kind       TEXT NOT NULL,            -- message | notice | approval_request
        text       TEXT NOT NULL,
        outbox_id  INTEGER,                  -- the delivered message this row records
        meta       TEXT NOT NULL DEFAULT '{}'    -- JSON: attachments, approval ids, urgency
    );
    CREATE UNIQUE INDEX transcript_outbox ON transcript(outbox_id) WHERE outbox_id IS NOT NULL;

    -- Money spent outside of runs (speech-to-text). Counts toward the daily budget.
    CREATE TABLE spend (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        at      REAL NOT NULL,
        kind    TEXT NOT NULL,               -- transcription
        usd     REAL NOT NULL,
        detail  TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX spend_at ON spend(at);
    """,
    # ---- 5: iteration 4b, the web page ----------------------------------------------------
    # ---- 5：第 4b 轮迭代，网页 ----
    """
    -- A pairing link from `pa web pair`. Only a hash of the code is kept, and it works once.
    CREATE TABLE web_invites (
        token_hash  TEXT PRIMARY KEY,        -- sha256 of the code in the link
        label       TEXT NOT NULL DEFAULT '',
        created_at  REAL NOT NULL,
        expires_at  REAL NOT NULL,
        used_at     REAL
    );

    -- A browser that redeemed a link. The cookie holds a random token; only its hash is kept, so
    -- a copy of this database cannot be used to open the page.
    CREATE TABLE web_sessions (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        token_hash    TEXT NOT NULL UNIQUE,
        label         TEXT NOT NULL DEFAULT '',      -- named by the owner when pairing
        agent         TEXT NOT NULL DEFAULT '',      -- what the browser called itself, for recognising it
        created_at    REAL NOT NULL,
        last_seen_at  REAL NOT NULL,
        expires_at    REAL NOT NULL,
        revoked_at    REAL
    );
    """,
    # ---- 6: iteration 5, searching what was said --------------------------------------------
    # ---- 6：第 5 轮迭代，搜索说过的话 ----
    _transcript_search_index,
    # ---- 7: iteration 9, the question every worker asks every second ----------------------------
    # ---- 7：第 9 轮迭代，每个 worker 每秒都要问的那个问题 ----
    """
    -- "Has a lease run out?" asks about the few events that are leased, among the many that were
    -- handled long ago. `events_ready` cannot answer it: it counts three kinds of status and so
    -- guesses that a third of the table is leased, and the question read all of it, twice a second.
    -- An index of only the leased rows is exactly as big as the answer.
    CREATE INDEX events_leased ON events(lease_expires_at) WHERE status = 'leased';
    """,
    # ---- recovery identities, usage ledger, durable notifications and memory journal -----
    # ---- 恢复身份、用量账本、持久通知和记忆日志 ----
    """
    ALTER TABLE run_states ADD COLUMN generation INTEGER NOT NULL DEFAULT 1;
    UPDATE run_states SET generation = MAX(1, (
        SELECT COUNT(*) FROM approvals WHERE approvals.run_id = run_states.run_id));

    CREATE TABLE usage_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        at REAL NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        cached_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        reasoning_tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0
    );
    CREATE INDEX usage_events_at ON usage_events(at);
    CREATE INDEX usage_events_run ON usage_events(run_id, at);
    -- Historical calls have no individual timestamps; preserve the old attribution once.
    INSERT INTO usage_events(run_id, at, requests, input_tokens, cached_tokens, output_tokens,
                             reasoning_tokens, cost_usd)
        SELECT id, started_at, requests, input_tokens, cached_tokens, output_tokens,
               reasoning_tokens, cost_usd FROM runs
        WHERE requests != 0 OR cost_usd != 0;

    CREATE TABLE dead_event_notices (
        event_id INTEGER PRIMARY KEY,
        created_at REAL NOT NULL
    );

    CREATE TABLE memory_documents (
        path TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        content BLOB,
        revision INTEGER NOT NULL,
        projected_revision INTEGER NOT NULL,
        base_kind TEXT NOT NULL,
        base_content BLOB,
        updated_at REAL NOT NULL
    );
    CREATE INDEX memory_documents_pending ON memory_documents(revision, projected_revision)
        WHERE revision != projected_revision;

    CREATE TABLE ingress_receipts (
        source TEXT NOT NULL,
        external_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        state TEXT NOT NULL,
        result TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        lease_until REAL NOT NULL,
        PRIMARY KEY(source, external_id)
    );
    CREATE INDEX ingress_receipts_updated ON ingress_receipts(updated_at);
    """,
    """
    CREATE TABLE artifacts (
        id TEXT PRIMARY KEY,
        session_key TEXT NOT NULL,
        work_id TEXT NOT NULL,
        source_path TEXT NOT NULL,
        name TEXT NOT NULL,
        mime TEXT NOT NULL,
        size INTEGER NOT NULL CHECK(size >= 0),
        sha256 TEXT NOT NULL,
        run_id TEXT,
        created_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        outbox_id INTEGER REFERENCES outbox(id) ON DELETE SET NULL,
        UNIQUE(session_key, work_id, source_path)
    );
    CREATE INDEX artifacts_expiry ON artifacts(expires_at);
    """,
]


def migrate_notes_and_threads(conn: sqlite3.Connection) -> None:
    """The change history of the knowledge notes, and the table of task threads.

    知识笔记的变更历史，以及任务线索的表。
    """
    migrate_vault_versions(conn)
    migrate_threads(conn)


# ---- what the prompt cache did for each model call (0.12.0) ----------------------------------
# ---- 提示词缓存对每次模型调用做了什么（0.12.0） ----
# A cached prompt start is paid for at a tenth of the price, so the only way to know whether the
# layout of the prompt and the memory in it are worth anything is to write down, per call, how
# much was read, how much was written (and for how long), and why a call did not read what the
# one before it had written. Every column is an optional addition: rows written before this keep
# the defaults, and the report treats an empty `layout` as "not a call of the agent loop".
# 缓存下来的提示词开头，只付十分之一的价钱，所以要知道提示词的布局和里面的记忆值不值，唯一的办法，就是
# 每次调用都记下：读了多少、写了多少（保留多久），以及一次调用为什么没有读到前一次写下的东西。每一列都
# 是可选的补充：在此之前写的行保留默认值，报告把空的 `layout` 当作“不是 agent 循环的调用”。
CACHE_LEDGER = """
ALTER TABLE usage_events ADD COLUMN source TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_events ADD COLUMN model TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_events ADD COLUMN cache_write_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE usage_events ADD COLUMN cache_write_12h_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE usage_events ADD COLUMN layout TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_events ADD COLUMN tools_fp TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_events ADD COLUMN static_fp TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_events ADD COLUMN memory_fp TEXT NOT NULL DEFAULT '';
ALTER TABLE usage_events ADD COLUMN items_n INTEGER NOT NULL DEFAULT 0;
ALTER TABLE usage_events ADD COLUMN miss TEXT;
ALTER TABLE usage_events ADD COLUMN lost_tokens INTEGER NOT NULL DEFAULT 0;
"""

# ---- which service tier a call was billed at, and what the memory files are used for (0.13.0) ----
# ---- 一次调用按哪个服务档计费，以及记忆文件被用来做什么（0.13.0） ----
# `tier` is what the request asked for (`priority` is OpenAI's Fast mode, which costs twice the
# standard price); an empty value is the standard tier, and rows from before keep it. `memory_usage`
# counts, per memory file, how often a real run opened it and when it did last: the nightly tidy-up
# uses it to tell the notes that earn their place from the ones nobody opens.
# `tier` 是请求要求的档位（`priority` 是 OpenAI 的 Fast 模式，价钱是标准档的两倍）；空值就是标准档，以前
# 的行保持原样。`memory_usage` 按记忆文件记下：真正的运行打开过它几次、最近一次是什么时候：夜间整理靠它
# 分清哪些笔记配得上它的位置、哪些没人翻。
SERVICE_TIER_AND_MEMORY_USE = """
ALTER TABLE usage_events ADD COLUMN tier TEXT NOT NULL DEFAULT '';
CREATE TABLE memory_usage (
    path TEXT PRIMARY KEY,
    reads INTEGER NOT NULL DEFAULT 0 CHECK(reads >= 0),
    last_read_at REAL,
    last_run_id TEXT
);
"""

MIGRATIONS.extend(
    [
        migrate_collaboration,
        migrate_execution,
        migrate_nodes,
        migrate_orchestration,
        migrate_agent_artifacts,
        migrate_notes_and_threads,
        CACHE_LEDGER,
        SERVICE_TIER_AND_MEMORY_USE,
        """
        CREATE TABLE feishu_preview_deliveries (
            outbox_id INTEGER PRIMARY KEY REFERENCES outbox(id) ON DELETE CASCADE,
            recipient TEXT NOT NULL,
            message_id TEXT NOT NULL,
            remaining TEXT NOT NULL,
            next_offset INTEGER NOT NULL DEFAULT 0
        );
        CREATE TRIGGER clear_finished_feishu_delivery AFTER UPDATE OF status ON outbox
        WHEN NEW.channel='feishu' AND NEW.status IN ('sent','cancelled')
        BEGIN
            DELETE FROM feishu_preview_deliveries WHERE outbox_id=NEW.id;
        END;
        """,
    ]
)
SCHEMA_VERSION = len(MIGRATIONS)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def loads(text: str | None, default: Any = None) -> Any:
    if text is None or text == "":
        return default
    try:
        return loads_json(text)
    except ValueError:
        return default


WAL_KEEP_BYTES = 64 * 1024 * 1024


class DatabaseTooNew(RuntimeError):
    """The file was last written by a newer version of this program, which this one must not touch.

    这个文件最后是由本程序的更新版本写的，这个版本不能碰它。
    """


CHECKPOINT_MODES = ("PASSIVE", "FULL", "RESTART", "TRUNCATE")


def _create_private(path: str) -> None:
    """Make an empty file readable by its owner only, unless there is one already.

    SQLite would create it with the process's umask (usually readable by the whole group), and
    copies the permissions of the database to its write-ahead log. Everything the agent has been
    told and has done is in here.

    建一个只有所有者能读的空文件，除非已经有了。

    SQLite 会按进程的 umask 创建它（通常整个用户组都能读），并且把数据库的权限复制给它的预写日志。
    agent 被告知的和做过的一切都在这里面。
    """
    try:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    # 已经存在，或者建不出来：SQLite 会说明是哪里不对
    except OSError:  # there already, or cannot be made: SQLite says what is wrong
        pass


class Database:
    def __init__(self, path: str | Path, *, busy_timeout_ms: int = 5_000) -> None:
        self.path = str(path)
        self._lock = threading.RLock()
        self._depth = 0
        self._after_commit: list[Callable[[], None]] = []
        if self.path != ":memory:":
            _create_private(self.path)
        self._conn = sqlite3.connect(
            self.path,
            isolation_level=None,  # autocommit; transactions are explicit / 自动提交；事务是显式的
            check_same_thread=False,
            timeout=busy_timeout_ms / 1000,
        )
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
            self._conn.execute("PRAGMA foreign_keys = ON")
            if self.path != ":memory:":
                self._conn.execute("PRAGMA journal_mode = WAL")
                self._conn.execute("PRAGMA synchronous = NORMAL")
                # A busy minute can swell the write-ahead log; once it is checkpointed it is cut
                # back to this size instead of keeping the disk space for as long as the agent runs.
                # 忙碌的一分钟可能让预写日志膨胀；做完检查点之后，把它裁回这个大小，而不是只要 agent
                # 在运行就一直占着这些磁盘空间。
                self._conn.execute(f"PRAGMA journal_size_limit = {WAL_KEEP_BYTES}")
        # 不是数据库，或者是一个损坏的：不要让文件一直开着
        except sqlite3.Error:  # not a database, or a damaged one: do not leave the file open
            self._conn.close()
            raise

    # ---- statements -------------------------------------------------------------------
    # ---- 语句 ----
    def _run(self, sql: str, params: Sequence[Any] | dict[str, Any]) -> sqlite3.Cursor:
        """One statement. A string that SQLite cannot encode (a lone surrogate, see
        `scrub_surrogates`) is saved with U+FFFD in its place rather than refused: refusing it
        would mean the same message fails on every retry. Binding happens before anything is
        executed, so trying again changes nothing twice.

        一条语句。SQLite 无法编码的字符串（孤立的代理字符，见 `scrub_surrogates`），会用 U+FFFD 代替
        后保存，而不是被拒绝：拒绝它，意味着同一条消息每次重试都会失败。绑定发生在任何东西执行之前，
        所以重试不会让任何东西改变两次。
        """
        try:
            return self._conn.execute(sql, params)
        except UnicodeEncodeError:
            return self._conn.execute(sql, scrub_tree(params))

    def execute(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._run(sql, params)

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.executemany(sql, scrub_tree(list(rows)))

    def query(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._run(sql, params).fetchall()

    def one(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._run(sql, params).fetchone()
        return row

    def row(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> sqlite3.Row:
        """The one row a query must find (what a statement just wrote, say).

        查询必须找到的那一行（比如一条语句刚写进去的）。
        """
        found = self.one(sql, params)
        if found is None:
            raise LookupError(f"expected a row: {' '.join(sql.split())[:120]}")
        return found

    def insert(self, sql: str, params: Sequence[Any] | dict[str, Any] = ()) -> int | None:
        """Run an INSERT; the new row's id, or None when `OR IGNORE` skipped it.

        运行一条 INSERT；返回新行的 id，如果被 `OR IGNORE` 跳过了就返回 None。
        """
        cur = self.execute(sql, params)
        return cur.lastrowid if cur.rowcount == 1 else None

    def scalar(
        self, sql: str, params: Sequence[Any] | dict[str, Any] = (), default: Any = None
    ) -> Any:
        row = self.one(sql, params)
        return default if row is None or row[0] is None else row[0]

    # ---- small key/value state ---------------------------------------------------------
    # ---- 小型的键值状态 ----
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        return default if row is None else row["value"]

    def kv_set(self, key: str, value: str, *, now: float = 0.0) -> None:
        with self.tx():
            self.execute(
                """INSERT INTO kv(key, value, updated_at) VALUES (?, ?, ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at""",
                (key, value, now),
            )

    # ---- transactions -----------------------------------------------------------------
    # ---- 事务 ----
    @contextmanager
    def tx(self) -> Iterator[Database]:
        """`BEGIN IMMEDIATE` transaction; nested use becomes a savepoint.

        `BEGIN IMMEDIATE` 事务；嵌套使用时变成保存点。
        """
        callbacks: list[Callable[[], None]] = []
        with self._lock:
            if self._depth == 0:
                self._conn.execute("BEGIN IMMEDIATE")
                self._depth = 1
                try:
                    yield self
                    self._conn.execute("COMMIT")
                    if self._conn.in_transaction:
                        raise sqlite3.OperationalError("COMMIT left the transaction open")
                except BaseException:
                    # A refused COMMIT can leave the writer lock held. Keep the original
                    # error and retire the connection if rollback cannot be confirmed.
                    # 提交被拒后可能仍持有写锁。保留原异常，无法确认事务结束就关闭连接。
                    recovered = False
                    with suppress(BaseException):
                        if self._conn.in_transaction:
                            self._conn.execute("ROLLBACK")
                        recovered = not self._conn.in_transaction
                    if not recovered:
                        with suppress(BaseException):
                            self._conn.close()
                    raise
                else:
                    callbacks, self._after_commit = self._after_commit, []
                finally:
                    self._depth = 0
                    self._after_commit = []
            else:
                name = f"sp{self._depth}"
                callback_start = len(self._after_commit)
                self._conn.execute(f"SAVEPOINT {name}")
                self._depth += 1
                try:
                    yield self
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO {name}")
                    self._conn.execute(f"RELEASE {name}")
                    del self._after_commit[callback_start:]
                    raise
                else:
                    self._conn.execute(f"RELEASE {name}")
                finally:
                    self._depth -= 1
        for callback in callbacks:
            try:
                callback()
            except Exception:
                # The database already committed. Durable projection work remains pending;
                # report it honestly, and let recovery retry instead of pretending rollback.
                # 数据库已经提交了。持久的投影工作仍在待办；要如实报告，让恢复流程去重试，而不是假装
                # 回滚了。
                log.exception("post-commit projection failed; recovery will retry")

    def after_commit(self, callback: Callable[[], None]) -> None:
        """Run a recoverable projection only after the outermost transaction commits.

        只有在最外层事务提交之后，才运行一个可恢复的投影。
        """
        with self._lock:
            if self._depth:
                self._after_commit.append(callback)
                return
        callback()

    # ---- schema -----------------------------------------------------------------------
    # ---- 表结构 ----
    @property
    def version(self) -> int:
        return int(self.scalar("PRAGMA user_version", default=0))

    def migrate(self) -> int:
        """Apply pending migrations; returns the resulting schema version.

        应用待执行的迁移；返回得到的表结构版本。
        """
        current = self.version
        if current > SCHEMA_VERSION:
            raise DatabaseTooNew(
                f"database schema v{current} is newer than this program (v{SCHEMA_VERSION}); "
                "upgrade Qixu"
            )
        for number in range(current + 1, SCHEMA_VERSION + 1):
            script = MIGRATIONS[number - 1]
            with self._lock:
                # executescript() runs in autocommit mode here; wrap it in one transaction so a
                # failed migration leaves the database untouched.
                # executescript() 在这里是在自动提交模式下运行的；把它包进一个事务里，这样迁移失败时
                # 数据库保持原样。
                try:
                    if callable(script):
                        self._conn.execute("BEGIN IMMEDIATE")
                        script(self._conn)
                        self._conn.execute(f"PRAGMA user_version = {number}")
                        self._conn.execute("COMMIT")
                    else:
                        self._conn.executescript(
                            f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {number};\nCOMMIT;"
                        )
                except BaseException:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                    raise
        return self.version

    # ---- upkeep -----------------------------------------------------------------------
    # ---- 维护 ----
    def checkpoint(self, mode: str = "PASSIVE") -> None:
        """Move what the write-ahead log holds into the database file. `PASSIVE` never waits for
        anyone; `TRUNCATE` also empties the log file, waiting (up to the busy timeout) for readers.

        把预写日志里的内容挪进数据库文件。`PASSIVE` 从不等任何人；`TRUNCATE` 还会清空日志文件，并等
        待读取者（最多等忙等待超时那么久）。
        """
        if mode not in CHECKPOINT_MODES:
            raise ValueError(f"unknown checkpoint mode {mode!r}")
        with self._lock:
            self._conn.execute(f"PRAGMA wal_checkpoint({mode})")

    def optimize(self) -> None:
        """Refresh the statistics the query planner relies on, where they have gone stale.

        刷新查询规划器依赖的统计信息，只处理已经过时的那些。
        """
        with self._lock:
            self._conn.execute("PRAGMA optimize")

    def vacuum(self) -> None:
        """Rewrite the file without the pages that deleted rows left empty. It needs the whole
        database to itself for as long as it takes, and room for a second copy on disk.

        重写文件，去掉被删除的行留下的空页。它在运行期间需要独占整个数据库，并且磁盘上要有放得下第二
        份副本的空间。
        """
        with self._lock:
            if self._depth:
                raise RuntimeError("VACUUM cannot run inside a transaction")
            self._conn.execute("VACUUM")

    def backup(self, dest: str | Path) -> None:
        """A consistent copy of the database in a new file that only the owner can read, taken
        while other connections keep working. An existing file is never overwritten.

        数据库的一份一致的副本，写到一个只有所有者能读的新文件里，拍摄时其他连接可以继续工作。已经存
        在的文件绝不会被覆盖。
        """
        fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        copy = sqlite3.connect(str(dest))
        try:
            with self._lock:
                self._conn.backup(copy)
            # One self-contained file: without this the copy remembers it was in WAL mode and
            # opening it would leave a `-wal` and a `-shm` file next to it.
            # 一个自包含的文件：没有这一步，副本会记得自己处于 WAL 模式，打开它时，旁边会留下一个
            # `-wal` 和一个 `-shm` 文件。
            copy.execute("PRAGMA journal_mode = DELETE")
        except BaseException:
            copy.close()
            Path(dest).unlink(missing_ok=True)
            raise
        copy.close()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def open_database(path: str | Path) -> Database:
    db = Database(path)
    try:
        db.migrate()
    except BaseException:
        db.close()
        raise
    return db
