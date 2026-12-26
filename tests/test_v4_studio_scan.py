"""A deterministic corpus for lexical selection. Time the production deadline separately."""

from types import SimpleNamespace

import pytest

from personal_agent.harness import recall
from personal_agent.memory import manager
from personal_agent.memory.journal import NoteControl
from test_v4_studio_recall import NEW, _manager, _run

WEAK = {
    "middle": ("岭南疏散预案", "岭南疏散预案采用南侧通道", "岭南抢修预案启用备用设备"),
    "distance": ("机房 温度", "机房温度为二十四度", "机房换新\n" + "无关资料" * 72 + "\n冷库温度"),
}


def seed_corpus(app, *, position, size, dense=False, weak=None):
    """Seed existing, projected notes in bulk. No title gives away the target."""
    journal = app.memory._journal
    with app.db.tx():
        for number in range(1, 501):
            name = f"{number:04d}"
            path = app.paths.state_dir / f"{name}.md"
            key = journal.key(path)
            last = NEW if number == position else ("仅提及周报" if number % 2 else "仅提及口径")
            if dense:
                last = f"{NEW} {name}"
            if weak:
                _, strong, distractor = WEAK[weak]
                last = strong if number == position else distractor
            suffix = ("\n" + last).encode()
            filler = b"Reference material for an unrelated topic. " * (size // 40 + 1)
            data = filler[: size - len(suffix)] + suffix
            assert len(data) == size
            path.write_bytes(data)
            app.db.execute(
                """INSERT INTO memory_documents
                   (path, kind, content, revision, projected_revision, base_kind, base_content, updated_at)
                   VALUES (?, 'file', ?, 1, 1, 'file', ?, ?)""",
                (key, data, data, app.clock.now() - (number if weak else 501 - number)),
            )
            journal.put_control(key, NoteControl(id=f"{number:032x}", title=name))
    _manager(app).set_preference(enabled=True, version=0)


@pytest.mark.parametrize("position,size", [(1, 8192), (250, 8192), (500, 8192), (500, 2048)])
def test_body_only_match_survives_preselection(make_app, position, size, monkeypatch):
    # Deterministic correctness even on a heavily loaded machine. Production limits stay on
    # in separate timing trials, while the timeout tests advance a controlled clock.
    app = make_app()
    seed_corpus(app, position=position, size=size)
    ctx, batch = _run(app)
    monkeypatch.setattr(recall, "monotonic", lambda: 1.0)
    monkeypatch.setattr(manager, "time", SimpleNamespace(monotonic=lambda: 1.0))
    session = recall.recall_for(ctx, batch)
    part = session.prepare(max_tokens=400)
    assert part and part.confirm()
    assert NEW in part.text and "仅提及" not in part.text and part.text.count("<untrusted ") == 1
    stats = session.manager.last_scan
    assert (stats.documents, stats.scan_bytes) == (500, 500 * size)
    assert 0 < stats.batches <= 8
    assert 1 <= stats.candidates <= min(64, 65536 // size)
    assert stats.disk_bytes == stats.candidate_bytes == stats.candidates * size
    assert stats.candidate_bytes <= 65536


@pytest.mark.parametrize("size,limit", [(8192, 8), (2048, 32), (1024, 64)])
def test_many_strong_matches_bound_transfer_and_batch_queries(make_app, size, limit, monkeypatch):
    app = make_app()
    seed_corpus(app, position=1, size=size, dense=True)
    ctx, batch = _run(app)
    monkeypatch.setattr(recall, "monotonic", lambda: 1.0)
    monkeypatch.setattr(manager, "time", SimpleNamespace(monotonic=lambda: 1.0))
    connect = manager.sqlite3.connect
    statements = []

    class Counter(manager.sqlite3.Connection):
        def execute(self, sql, params=()):
            # Record only type and batch size, never expanded SQL or arguments.
            statements.append((sql.split()[0], len(params)))
            return super().execute(sql, params)

    def wrapped(path, **kwargs):
        assert path.endswith("?mode=ro") and kwargs["timeout"] == 0 and kwargs["uri"]
        return connect(path, factory=Counter, **kwargs)

    monkeypatch.setattr(manager.sqlite3, "connect", wrapped)
    session = recall.recall_for(ctx, batch)
    part = session.prepare(max_tokens=400)
    stats = session.manager.last_scan
    assert stats.candidates == limit
    assert stats.disk_bytes == stats.candidate_bytes == limit * size
    assert stats.scan_bytes == 500 * size
    assert len(statements) == 3 + stats.batches
    assert statements[-1] == ("SELECT", limit)
    assert part and part.confirm()
    assert part.text.count("<untrusted ") == 3
    assert NEW + " 0001" in part.text and NEW + " 0004" not in part.text
    assert not app.db.scalar("SELECT COUNT(*) FROM memory_usage")

    # Independently verify the storage boundary even if a caller asks for more.
    raw = session.manager.candidates(
        terms=("周报", "口径"), recall_version=1, limit=1000, max_bytes=10**7, deadline=2.0
    )
    assert len(raw) == min(64, 262144 // size)
    assert session.manager.last_scan.candidate_bytes == size * len(raw)


@pytest.mark.parametrize("weak", WEAK)
@pytest.mark.parametrize("size", [8192, 2048])
def test_oldest_strong_note_wins_against_499_weak_matches(make_app, weak, size, monkeypatch):
    app = make_app()
    seed_corpus(app, position=500, size=size, weak=weak)
    query, strong, _ = WEAK[weak]
    ctx, batch = _run(app, text=query)
    monkeypatch.setattr(recall, "monotonic", lambda: 1.0)
    monkeypatch.setattr(manager, "time", SimpleNamespace(monotonic=lambda: 1.0))
    session = recall.recall_for(ctx, batch)
    part = session.prepare(max_tokens=400)
    stats = session.manager.last_scan
    assert stats.documents == 500 and stats.scan_bytes == 500 * size
    assert stats.batches <= 8 and stats.candidate_bytes <= 65536
    assert part and strong in part.text and part.confirm()
    assert part.text.count("<untrusted ") == 1
    assert [item.ref.id for item in part._entries] == [f"{500:032x}"]
