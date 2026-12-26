"""SQLite transaction failures on isolated connections. / 隔离连接上的 SQLite 事务故障。"""

import sqlite3
from contextlib import closing
from functools import partial

import pytest

from personal_agent.db import Database, open_database


@pytest.fixture
def connections(tmp_path):
    path = tmp_path / "state.db"
    with closing(open_database(path)) as writer, closing(Database(path, busy_timeout_ms=0)) as peer:
        yield writer, peer


@pytest.mark.parametrize("decision", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE])
def test_refused_commit_releases_the_writer_and_discards_nested_callbacks(connections, decision):
    writer, peer = connections
    actions = []
    events = []

    def refuse_commit(action, operation, *_):
        if action == sqlite3.SQLITE_TRANSACTION:
            actions.append(operation)
            if operation == "COMMIT":
                return decision
        return sqlite3.SQLITE_OK

    writer._conn.set_authorizer(refuse_commit)
    with pytest.raises(sqlite3.DatabaseError) as failure, writer.tx():
        writer.after_commit(lambda: events.append("outer"))
        with writer.tx():
            writer.kv_set("key", "uncommitted")
            writer.after_commit(lambda: events.append("inner"))
    writer._conn.set_authorizer(None)
    if decision == sqlite3.SQLITE_DENY:
        assert failure.value.sqlite_errorcode == sqlite3.SQLITE_AUTH
    assert actions == ["BEGIN", "COMMIT", "ROLLBACK"]
    assert not writer._conn.in_transaction
    assert writer.kv_get("key") is None and peer.kv_get("key") is None
    assert events == []

    peer.kv_set("key", "peer")
    assert writer.kv_get("key") == "peer"
    with writer.tx():
        writer.after_commit(lambda: events.append(peer.kv_get("key")))
        with pytest.raises(ValueError), writer.tx():
            writer.after_commit(lambda: events.append("discarded"))
            raise ValueError("abort savepoint")
        with writer.tx():
            writer.kv_set("key", "committed")
            writer.after_commit(lambda: events.append("nested"))
        assert events == []
    assert events == ["committed", "nested"]


@pytest.mark.parametrize("decision", [sqlite3.SQLITE_DENY, sqlite3.SQLITE_IGNORE])
def test_failed_rollback_retires_connection_and_preserves_commit_error(connections, decision):
    writer, peer = connections
    events = []
    writer.execute("CREATE TEMP TABLE parent (id INTEGER PRIMARY KEY)")
    writer.execute(
        "CREATE TEMP TABLE child (id REFERENCES parent(id) DEFERRABLE INITIALLY DEFERRED)"
    )

    def refuse_rollback(action, operation, *_):
        if action == sqlite3.SQLITE_TRANSACTION and operation == "ROLLBACK":
            return decision
        return sqlite3.SQLITE_OK

    writer._conn.set_authorizer(refuse_rollback)
    with pytest.raises(sqlite3.IntegrityError) as failure, writer.tx():
        writer.kv_set("key", "uncommitted")
        writer.execute("INSERT INTO child VALUES (1)")
        writer.after_commit(lambda: events.append("unexpected"))
    assert failure.value.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY
    assert events == []
    with pytest.raises(sqlite3.ProgrammingError):
        writer.execute("DELETE FROM kv")
    with pytest.raises(sqlite3.ProgrammingError):
        writer.kv_set("key", "unavailable")
    assert peer.kv_get("key") is None
    peer.kv_set("key", "recovered")


def test_interruption_after_sqlite_committed_never_attempts_rollback(tmp_path, monkeypatch):
    path = tmp_path / "state.db"
    interruption = InterruptedError("commit acknowledgement lost")
    statements = []
    events = []

    class InterruptedConnection(sqlite3.Connection):
        def execute(self, sql, *args):
            statements.append(sql)
            result = super().execute(sql, *args)
            if sql == "COMMIT":
                raise interruption
            return result

    with closing(open_database(path)) as peer, monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=InterruptedConnection))
        with closing(Database(path)) as writer:
            with pytest.raises(InterruptedError) as failure, writer.tx():
                writer.kv_set("key", "durable")
                writer.after_commit(lambda: events.append("unconfirmed"))
            assert failure.value is interruption
            assert "ROLLBACK" not in statements
            assert not writer._conn.in_transaction
            assert peer.kv_get("key") == "durable"
            assert events == []


def test_callback_failure_does_not_undo_commit_or_skip_later_callbacks(connections, caplog):
    writer, peer = connections
    events = []

    def fail():
        raise RuntimeError("projection failed")

    with writer.tx():
        writer.kv_set("key", "durable")
        writer.after_commit(fail)
        writer.after_commit(lambda: events.append(peer.kv_get("key")))
    assert events == ["durable"]
    assert "post-commit projection failed" in caplog.text


def test_lost_connection_does_not_mask_original_interruption(db):
    interruption = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt) as failure, db.tx():
        db.close()
        raise interruption
    assert failure.value is interruption
    with pytest.raises(sqlite3.ProgrammingError):
        db.kv_set("key", "unavailable")
