"""Per-run, opt-in personal notes and evidence of successful model requests.

只保留本轮的少量资料。确认真实请求、确认回复已送达以及用户是否仍能打开笔记，分别核验。
"""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from itertools import islice
from time import monotonic
from typing import TYPE_CHECKING, Any

from personal_agent.collaboration.models import AccessDenied
from personal_agent.core.events import Batch, Kind, Trust
from personal_agent.core.tokens import estimate_tokens
from personal_agent.db import dumps, loads
from personal_agent.harness.instructions import wrap_untrusted
from personal_agent.memory.manager import MemoryManager, Ref
from personal_agent.memory.recall import MAX_QUERY, prefilter_terms, ranked_notes
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import strip_invisible

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.harness.runctx import RunContext

_SEARCH_S = 0.050
_CHECK_S = 0.020
_MAX_ITEMS = 3
# Reserve time for whole-note safety checks even when all 500 notes match.
_MAX_BYTES = 64 * 1024
_KEY = "recall:v1:"
_LIFETIME = 30 * 86400
_FIELDS = frozenset(
    {
        "text",
        "recipient",
        "client_request_id",
        "principal_id",
        "membership_version",
        "principal_version",
        "web_session_id",
        "skip_memory",
        "recall_version",
        "session_generation",
    }
)
_STATES = {"current", "updated", "paused", "expired", "removed", "unavailable"}


def _positive(value: object) -> bool:
    return type(value) is int and 0 < value < 2**53


def _device(ctx: RunContext, device: int) -> None:
    """Read the shared identity DB, without a bearer token or extending a session."""
    ctx.require_authorized()
    app = ctx.app
    db = app.web_auth.db
    if (
        not _active_app(app)
        or ctx.principal_id != app.space_owner_id
        or not db.scalar(
            """SELECT 1 FROM web_sessions WHERE id=? AND principal_id=? AND authz_version=?
               AND revoked_at IS NULL AND expires_at>?""",
            (device, ctx.principal_id, ctx.principal_version, app.clock.now()),
        )
    ):
        raise AccessDenied("Personal recall unavailable.")


def recall_for(ctx: RunContext, batch: Batch) -> RecallSession | None:
    """Check the complete original batch before the runner selects a safe model. No note I/O."""
    if (
        not batch.events
        or batch.lost
        or ctx.session_key != batch.session_key
        or ctx.profile != "full"
        or ctx.trust is not Trust.OWNER
        or ctx.tainted
        or ctx.origin.channel != "web"
        or ctx.origin.interactive is not True
        or ctx.origin.recipient is not None
        or ctx.recovery_run_ids
        or ctx.tool_verify_reason
        or ctx.approval_generation is not None
        or ctx.lease is not batch
        or (ctx.leased_ids and ctx.leased_ids != ctx.event_ids)
        or len(set(batch.ids)) != len(batch.events)
        or tuple(e.id for e in batch.events) != ctx.event_ids
        or tuple(batch.ids) != ctx.event_ids
        or ctx.membership_version is None
        or ctx.principal_version is None
    ):
        return None
    last = batch.events[-1]
    version = last.payload.get("recall_version")
    device = last.payload.get("web_session_id")
    if not isinstance(device, int) or not isinstance(version, int):
        return None
    for e in batch.events:
        p = e.payload
        client = p.get("client_request_id")
        if (
            e.kind != Kind.MESSAGE
            or e.source != "web"
            or e.trust is not Trust.OWNER
            or e.attempts != 1
            or e.session_key != ctx.session_key
            or not e.text.strip()
            or not _FIELDS.issuperset(p)
            or not isinstance(client, str)
            or not client.strip()
            or e.external_id != f"web:{ctx.principal_id}:{client}"
            or p.get("recipient") is not None
            or p.get("skip_memory") is not False
            or p.get("principal_id") != ctx.principal_id
            or not _positive(p.get("web_session_id"))
            or p["web_session_id"] != device
            or not _positive(p.get("recall_version"))
            or p["recall_version"] != version
            or not _positive(p.get("membership_version"))
            or p["membership_version"] != ctx.membership_version
            or not _positive(p.get("principal_version"))
            or p["principal_version"] != ctx.principal_version
            or type(p.get("session_generation")) is not int
            or p["session_generation"] != ctx.session_generation
        ):
            return None
    query = last.text.strip()[:MAX_QUERY]
    terms = prefilter_terms(query)
    if not terms:
        return None
    ctx.require_authorized()
    try:
        manager = MemoryManager(
            ctx.app,
            principal_id=ctx.principal_id,
            membership_version=ctx.membership_version,
            principal_version=ctx.principal_version,
            guard=lambda: _device(ctx, device),
        )
        pref = manager.preference()
        if pref.enabled and pref.version == version:
            return RecallSession(ctx, manager, device, version, query, terms)
    except Exception:
        # Optional search may fail. Authorization for the run itself is never optional.
        ctx.require_authorized()
    return None


@dataclass(frozen=True, slots=True)
class _Evidence:
    ref: Ref
    reason: str
    line_start: int
    line_end: int


@dataclass(frozen=True, slots=True)
class _Pick:
    evidence: _Evidence
    text: str = field(repr=False)


@dataclass(slots=True, repr=False)
class RecallSession:
    """One small selection per run. Every request separately revalidates its own subset."""

    ctx: RunContext
    manager: MemoryManager
    device: int
    version: int
    query: str
    terms: tuple[str, ...]
    _picks: tuple[_Pick, ...] | None = None
    _request: int = 0

    def _select(self) -> tuple[_Pick, ...]:
        deadline = monotonic() + _SEARCH_S
        candidates = self.manager.candidates(
            terms=self.terms,
            recall_version=self.version,
            limit=64,
            max_bytes=_MAX_BYTES,
            deadline=deadline,
        )
        if not candidates or len(candidates) > 64:
            return ()
        total = 0
        for candidate in candidates:
            size = len(candidate.text.encode())
            total += size
            if size > 65536 or total > _MAX_BYTES or monotonic() >= deadline:
                return ()
        secrets = known_secret_values()
        selected = []
        for candidate, hit in ranked_notes(
            self.query, candidates, expired=lambda: monotonic() >= deadline, known=secrets
        ):
            title = strip_invisible(candidate.title, formatting=True)
            body = f"{title}\n{hit.excerpt}"
            if redact(body, secrets) != body:
                continue
            ref = Ref(candidate.id, candidate.generation, candidate.revision)
            evidence = _Evidence(ref, hit.reason, hit.line_start, hit.line_end)
            snippet = wrap_untrusted(html.escape(body, quote=False), "personal-note") + "\n\n"
            selected.append(_Pick(evidence, snippet))
            if len(selected) == _MAX_ITEMS:
                break
        return tuple(selected) if monotonic() < deadline else ()

    def _valid(self, refs: tuple[Ref, ...]) -> bool:
        deadline = monotonic() + _CHECK_S
        if self.manager.verify(refs, recall_version=self.version, deadline=deadline):
            return monotonic() < deadline
        return False

    def prepare(self, *, max_tokens: int) -> RecallPart | None:
        self._request += 1
        if not _positive(max_tokens):
            return None
        self.ctx.require_authorized()
        try:
            if self._picks is None:
                self._picks = ()  # Don't rescan after an exception, retry or breakpoint fallback.
                try:
                    self._picks = self._select()
                finally:
                    self.query = ""
                    self.terms = ()
            text = ""
            entries = []
            for pick in self._picks:
                proposed = text + pick.text
                if (
                    len(proposed) <= 1200
                    and len(proposed.encode()) <= 4096
                    and estimate_tokens(proposed) <= min(max_tokens, 400)
                ):
                    text = proposed
                    entries.append(pick.evidence)
            if entries:
                if self._valid(tuple(item.ref for item in entries)):
                    return RecallPart(text, self, self._request, tuple(entries))
                self._picks = ()
        except Exception:
            self._picks = ()
            self.ctx.require_authorized()
        return None


@dataclass(slots=True, repr=False)
class RecallPart:
    """A one-shot handle for the exact data kept in the SDK's final input copy."""

    text: str
    _session: RecallSession
    _request: int
    _entries: tuple[_Evidence, ...]
    _before: int | None = None
    _consumed: bool = False

    def confirm(self) -> bool:
        session = self._session
        ctx = session.ctx
        if self._consumed or self._before is not None or self._request != session._request:
            return False
        ctx.require_authorized()
        try:
            before = _last_usage(ctx)
            if session._valid(tuple(item.ref for item in self._entries)):
                ctx.taint("personal-note")
                self._before = before
                return True
        except Exception:
            ctx.require_authorized()
        session._picks = ()
        self._consumed = True
        return False

    def sent(self) -> None:
        session = self._session
        if self._consumed or self._before is None or self._request != session._request:
            return
        self._consumed = True
        try:
            _record(session, self._entries, self._before)
        except Exception:
            # A receipt failure after billing must never replay an already successful call.
            return


def _last_usage(ctx: RunContext) -> int:
    # A delayed callback cannot attach evidence to a settled, substituted or resumed run.
    row = ctx.app.db.row(
        """SELECT (SELECT COALESCE(MAX(id),0) FROM usage_events
                   WHERE run_id=r.id AND source='agent' AND requests>0) AS usage_id
           FROM runs r WHERE r.id=? AND r.session_key=? AND r.event_ids=?
             AND r.status='running' AND r.profile='full' AND r.trigger='message'""",
        (ctx.run_id, ctx.session_key, dumps(ctx.event_ids)),
    )
    return int(row["usage_id"])


def _scope(
    app: App,
    principal_id: str,
    member: int,
    principal: int,
    key: str,
    run_id: str,
    event_ids: str,
    generation: int,
) -> str:
    # Bind to the app, original actor versions and run without copying those identifiers.
    return hashlib.sha256(
        dumps(
            [app.space_id, principal_id, member, principal, key, run_id, event_ids, generation]
        ).encode()
    ).hexdigest()


def _record(session: RecallSession, entries: tuple[_Evidence, ...], before: int) -> None:
    ctx = session.ctx
    if ctx.membership_version is None or ctx.principal_version is None:
        return
    app, key = ctx.app, _KEY + ctx.run_id
    now = app.clock.now()
    scope = _scope(
        app,
        ctx.principal_id,
        ctx.membership_version,
        ctx.principal_version,
        ctx.session_key,
        ctx.run_id,
        dumps(ctx.event_ids),
        ctx.session_generation,
    )
    with app.db.tx():
        _device(ctx, session.device)
        usage = _last_usage(ctx)
        if usage <= before:
            return
        old = loads(app.db.kv_get(key), {})
        if old and (old.get("scope") != scope or old.get("generation") != ctx.session_generation):
            return
        items = old.get("items", [])
        for entry in entries:
            if all(item["ref"]["id"] != entry.ref.id for item in items):
                items.append({**asdict(entry), "request": usage})
        if not 1 <= len(items) <= _MAX_ITEMS:
            return
        _device(ctx, session.device)
        data = {"scope": scope, "generation": ctx.session_generation, "items": items}
        app.db.kv_set(key, dumps(data), now=now)
        app.db.execute(
            """DELETE FROM kv WHERE key GLOB ? AND (updated_at<=? OR key IN
                (SELECT key FROM kv WHERE key GLOB ? ORDER BY updated_at DESC, rowid DESC
                 LIMIT -1 OFFSET 256))""",
            (_KEY + "*", now - _LIFETIME, _KEY + "*"),
        )


def _decode(raw: str, scope: str, generation: int) -> list[_Evidence]:
    data = loads(raw)
    if (
        not isinstance(data, dict)
        or data.get("scope") != scope
        or type(data.get("generation")) is not int
        or data["generation"] != generation
    ):
        return []
    items = data.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= _MAX_ITEMS:
        return []
    result: list[_Evidence] = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("ref"), dict):
            return []
        ref = item["ref"]
        if (
            not isinstance(ref.get("id"), str)
            or not re.fullmatch("[0-9a-f]{32}", ref["id"])
            or not _positive(ref.get("generation"))
            or not _positive(ref.get("revision"))
            or not _positive(item.get("request"))
            or not _positive(item.get("line_start"))
            or not _positive(item.get("line_end"))
            or not item["line_start"] <= item["line_end"] <= 65536
            or item.get("reason") not in ("phrase", "title", "terms")
        ):
            return []
        result.append(
            _Evidence(
                Ref(ref["id"], ref["generation"], ref["revision"]),
                item["reason"],
                item["line_start"],
                item["line_end"],
            )
        )
    if len({item.ref.id for item in result}) != len(result):
        return []
    return result


def _details(manager: MemoryManager, items: list[_Evidence]) -> list[dict[str, Any]]:
    deadline = monotonic() + _CHECK_S
    states = manager.states(tuple(item.ref for item in items), deadline=deadline)
    if monotonic() >= deadline or len(states) != len(items):
        return []
    result = []
    for item, state in zip(items, states, strict=True):
        if state not in _STATES:
            return []
        row: dict[str, Any] = {"status": state, "reason": item.reason}
        if state == "current":
            row.update(asdict(item.ref), line_start=item.line_start, line_end=item.line_end)
        result.append(row)
    return result


def _active_app(app: App) -> bool:
    spaces = app.collaboration
    return (
        spaces is not None
        and spaces.apps.get(app.space_id) is app
        and spaces.root.identities is app.identities
        and app.identities is not None
        and app.web_auth.db is app.identities.db
        and app.memory.db is app.db
        and app.db.path == str(app.paths.db_file)
        and app.paths == app.memory.paths
    )


def receipts_for(
    app: App,
    turn_ids: Iterable[int],
    *,
    principal_id: str,
    guard: Callable[[], object],
    detail: bool = False,
) -> dict[int, dict[str, Any]]:
    """Expose only delivered Web replies. Search hits alone cannot create a badge.

    列表只批取数量。用户主动展开时再复核笔记，旧版本不提供打开新正文的入口。
    """
    ids = list(islice(turn_ids, 201))
    if (
        not ids
        or len(ids) > 200
        or (detail and len(ids) != 1)
        or not all(_positive(tid) for tid in ids)
        or not principal_id
        or principal_id != app.space_owner_id
        or app.identities is None
        or not callable(guard)
        or not _active_app(app)
        or guard() is not None
    ):
        return {}

    def require_access() -> None:
        if guard() is not None:
            raise AccessDenied("Session changed.")

    directory = app.identities
    try:
        space = directory.space(app.space_id)
        if space.kind != "personal" or space.owner_id != principal_id:
            return {}
        member = directory.require_access(principal_id, app.space_id, manage=True).version
        principal = directory.principal(principal_id).authz_version
        # Joining on the delivered outbox row excludes draft text, notices and tool messages.
        # No title, file path, user text, assistant text or query is selected.
        rows = app.db.query(
            f"""SELECT t.id, o.run_id, o.session_key, r.event_ids, k.value
                FROM transcript t JOIN outbox o ON o.id=t.outbox_id
                JOIN runs r ON r.id=o.run_id AND r.session_key=o.session_key
                JOIN kv k ON k.key=? || r.id
                WHERE t.id IN ({",".join("?" * len(ids))})
                 AND t.direction='out' AND t.channel='web' AND t.kind='message'
                 AND o.channel='web' AND o.status='sent' AND o.kind='message'
                 AND o.recipient IS NULL AND o.dedupe_key='run:' || r.id || ':final'
                 AND r.profile='full' AND r.status='completed' AND r.trigger='message'
                 AND length(r.event_ids)<=2048
                 AND json_type(t.meta,'$.final_response')='true'
                 AND json_extract(t.meta,'$.run_id')=r.id
                 AND json_type(o.payload,'$.final_response')='true'
                 AND json_extract(o.payload,'$.text')=t.text
                 AND json_extract(o.payload,'$.principal_id')=?
                 AND json_type(o.payload,'$.membership_version')='integer'
                 AND json_extract(o.payload,'$.membership_version')=?
                 AND json_type(o.payload,'$.principal_version')='integer'
                 AND json_extract(o.payload,'$.principal_version')=?
                 AND k.updated_at>? AND length(k.value)<=4096 AND json_valid(k.value)
                 AND NOT EXISTS (
                    SELECT 1 FROM json_each(k.value,'$.items') i
                    LEFT JOIN usage_events u ON u.id=json_extract(i.value,'$.request')
                      AND u.run_id=r.id AND u.source='agent' AND u.requests>0
                    WHERE u.id IS NULL)""",
            (_KEY, *ids, principal_id, member, principal, app.clock.now() - _LIFETIME),
        )
        result: dict[int, dict[str, Any]] = {}
        generations: dict[str, int] = {}
        for row in rows:
            key = row["session_key"]
            if key not in generations:
                generations[key] = app.sessions.generation(key)
            generation = generations[key]
            scope = _scope(
                app,
                principal_id,
                member,
                principal,
                key,
                row["run_id"],
                row["event_ids"],
                generation,
            )
            entries = _decode(row["value"], scope, generation)
            if not entries:
                continue
            receipt: dict[str, Any] = {"count": len(entries)}
            if detail:
                manager = MemoryManager(
                    app,
                    principal_id=principal_id,
                    membership_version=member,
                    principal_version=principal,
                    guard=require_access,
                )
                items = _details(manager, entries)
                if not items:
                    continue
                receipt["items"] = items
            result[row["id"]] = receipt
        app.require_actor(principal_id, version=member, principal_version=principal)
    except Exception:
        # A missing/malformed receipt cannot suppress unrelated chat history.
        return {}
    return result if guard() is None and _active_app(app) else {}
