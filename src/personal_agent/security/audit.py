"""Audit log: every tool call, what the policy decided about it, and how it ended.

This answers "what did the agent actually do while I was away?". Arguments are redacted and
truncated before they are stored; the log lives in the same database as everything else and is
only ever appended to (except that a row's outcome is filled in once the call finishes).

审计日志：每次工具调用、策略对它做了什么决定，以及它怎么结束的。

这回答的是“我不在的时候，agent 到底做了什么？”。参数在存储之前先打码并截断；日志和其他一切放在同一个
数据库里，只追加（只有一行的结果，会在调用结束后补上）。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from personal_agent.clock import Clock, SystemClock
from personal_agent.collaboration.models import AccessDenied
from personal_agent.db import Database, dumps, loads
from personal_agent.security.redact import known_secret_values, redact
from personal_agent.security.sanitize import clipped, scrub_surrogates

if TYPE_CHECKING:
    from personal_agent.harness.runctx import RunContext
    from personal_agent.tools.base import ToolDef

MAX_ARGS_CHARS = 1500
DETAIL_CHARS = 500
"""A call's detail as stored; the tool layer already keeps it shorter and marks what it cut."""

_PREFIX = "audit:tool:v1:"
_VERIFY_REASONS = frozenset(
    {
        "effect_unknown",
        "binding_changed",
        "approval_changed",
        "receipt_missing",
        "receipt_lost",
        "result_conflict",
        "ambiguous_call",
        "missing_result",
        "missing_decision",
        "claim_lost",
    }
)
_NOT_STARTED = frozenset(
    {
        None,
        "pending",
        "denied",
        "invalid",
        "rejected",
        "expired",
        "superseded",
        "unavailable",
        "reused",
    }
)
_REQUEST_KEYS = {
    "submit_job": "task_key",
    "delegate_agents": "task_key",
    "ask_task_input": "question_key",
    "prepare_workspace_action": "action_key",
    "send_message": "text",
}


@dataclass(frozen=True)
class ToolRecovery:
    """A local reference to evidence. Never a grant to perform a write."""

    run_id: str
    call_id: str
    state: Literal["recorded", "not_started", "verify"]
    reason_code: str
    result_id: int | None = None
    receipt_ref: str | None = None
    tainted: bool = False


def _digest(value: Any) -> str:
    # Compare full inputs, including values removed from the human audit summary.
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("ascii")).hexdigest()


def _authority(ctx: RunContext) -> str:
    return _digest(
        [
            ctx.app.space_id,
            ctx.session_key,
            ctx.session_generation,
            ctx.authority(),
            ctx.origin.to_json(),
            ctx.profile,
            ctx.trust.value,
        ]
    )


def bind_call(ctx: RunContext, tool: ToolDef, args: dict[str, Any]) -> dict[str, Any]:
    """Keep the binding separate from redacted arguments and owner-facing policy text."""
    key = _REQUEST_KEYS.get(tool.name) if tool.source == "builtin" else None
    request = args.get(key) if key else None
    if tool.name == "send_message" and isinstance(request, str):
        request = request.strip()
    write = tool.may_write(ctx, args)
    operation = targets = None
    if write and tool.source == "builtin" and tool.write_intent is not None:
        try:
            intent = tool.write_intent(ctx, args)
            # A case-insensitive or normalizing filesystem can map these names
            # to the same file. Fold only to reject uncertainty, never for reuse.
            targets = [_digest(unicodedata.normalize("NFC", t).casefold()) for t in intent.targets]
            operation = _digest([tool.name, intent.operation])
        except Exception:
            # An unparseable request cannot prove that it has a new target.
            operation = targets = None
    local_queue = False
    proposal = False
    if tool.source == "builtin" and tool.name == "send_message":
        from personal_agent.tools.builtin import send_message_tool

        local_queue = tool.tool is send_message_tool
    elif tool.source == "builtin" and tool.name == "delegate_agents":
        from personal_agent.tools.agents import delegate_agents_tool

        proposal = tool.tool is delegate_agents_tool
    return {
        "authority": _authority(ctx),
        "events": _digest(ctx.event_ids) if ctx.event_ids else None,
        "definition": _digest(
            [tool.source, tool.name, tool.definition_id, tool.tool.params_json_schema]
        ),
        "arguments": _digest(args),
        "request": _digest([tool.name, request]) if request else None,
        "operation": operation,
        "targets": targets,
        "write": write,
        "local_queue": local_queue,
        "proposal": proposal,
        "mcp": tool.source == "mcp" or tool.source.startswith("mcp:"),
    }


def _compare_write(
    ctx: RunContext,
    row: sqlite3.Row,
    meta: dict[str, Any],
    tool: str,
    binding: dict[str, Any],
    *,
    approved: bool,
) -> Literal["different", "same", "conflict"]:
    """Classify a *different* call id. It never grants permission to start the tool."""
    other = row["tool"]
    exact = meta.get("arguments") == binding["arguments"]
    request = binding["request"] and binding["request"] == meta.get("request")
    targets, old_targets = binding["targets"], meta.get("targets")
    # A call executed during this response is distinct from one recovered at
    # entry. A separately approved new call must still match its own decision
    # and its own live permit under the claim transaction.
    live = row["run_id"] == ctx.run_id and (row["call_id"] not in ctx.prior_call_ids or approved)
    if (
        live
        and not request
        and (other != tool or not exact or (targets and row["outcome"] == "ok"))
    ):
        return "different"
    previous = old_targets if isinstance(old_targets, list) else []
    both_known = bool(targets and previous)
    separate = both_known and not any(t in previous for t in targets)
    if other != tool:
        if not separate and (both_known or {other, tool} == {"write_file", "edit_file"}):
            return "conflict"
        return "different"
    if not request and not exact and separate:
        return "different"
    same_operation = binding["operation"] == meta.get("operation")
    if (
        meta.get("definition") == binding["definition"]
        and same_operation
        and (exact or binding["operation"] is not None)
    ):
        return "same"
    # A new spelling, a fresh remote call id, or a different free-form
    # command cannot prove a new intent for the same original event.
    return "conflict"


def _key(row_id: int) -> str:
    return f"{_PREFIX}{row_id:020}"


def remove_detached_bindings(db: Database, batch: Sequence[int]) -> None:
    """Called inside the retention transaction. The final live-row check also protects a
    call which became ineligible between batch selection and deletion.
    """
    db.execute(
        """DELETE FROM kv WHERE key IN (
               SELECT ? || printf('%020d', candidate.value) FROM json_each(?) AS candidate
               WHERE NOT EXISTS (SELECT 1 FROM audit WHERE id = candidate.value)
           )""",
        (_PREFIX, dumps(batch)),
    )


def _metadata(row: sqlite3.Row) -> dict[str, Any]:
    value = loads(row["binding"], {})
    return value if isinstance(value, dict) else {}


def _verification_code(reason: str) -> str:
    return reason if reason in _VERIFY_REASONS else "effect_unknown"


def _write(row: sqlite3.Row, meta: dict[str, Any]) -> bool:
    if meta or row["binding"] is not None:
        return meta.get("write") is not False
    # Old, explicitly read-only local calls remain retryable. Remote annotations
    # alone never establish that a request did not change anything.
    return (
        row["category"] != "read" or row["tool"] == "schedule" or str(row["tool"]).startswith("mcp")
    )


def _unqueued(row: sqlite3.Row, meta: dict[str, Any]) -> bool:
    # Only the built-in outbox can prove that a stopped call made no change.
    # Never infer this from an absent outbox row, which could have aged out.
    return (
        row["tool"] == "send_message"
        and row["outcome"] == "interrupted"
        and meta.get("local_queue") is True
        and meta.get("queue") == "prepared"
        and isinstance(meta.get("claim"), str)
    )


def _uncertain(row: sqlite3.Row, reason: str, receipt: str | None = None) -> ToolRecovery:
    meta = _metadata(row)
    return ToolRecovery(
        row["run_id"],
        row["call_id"],
        "verify",
        reason,
        receipt_ref=receipt,
        tainted=bool(row["tainted"] or row["run_tainted"] or meta.get("untrusted")),
    )


@dataclass(frozen=True)
class AuditRow:
    id: int
    ts: float
    run_id: str | None
    session_key: str | None
    call_id: str | None
    tool: str
    category: str | None
    verdict: str
    layer: str | None
    reason: str | None
    args: str | None
    detail: str | None
    outcome: str | None
    duration_ms: int | None
    tainted: bool


def _row(row: sqlite3.Row) -> AuditRow:
    return AuditRow(
        id=row["id"],
        ts=row["ts"],
        run_id=row["run_id"],
        session_key=row["session_key"],
        call_id=row["call_id"],
        tool=row["tool"],
        category=row["category"],
        verdict=row["verdict"],
        layer=row["layer"],
        reason=row["reason"],
        args=row["args"],
        detail=row["detail"],
        outcome=row["outcome"],
        duration_ms=row["duration_ms"],
        tainted=bool(row["tainted"]),
    )


def safe_args(args: Any) -> str:
    """Arguments as text with credentials removed and a size cap.

    参数转成文本，去掉凭据，并设一个大小上限。
    """
    try:
        text = json.dumps(args, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(args)
    secrets = known_secret_values(os.environ)
    # A quote or backslash in a value changes its spelling inside a JSON string.
    encoded = [json.dumps(value, ensure_ascii=False)[1:-1] for value in secrets]
    text = scrub_surrogates(redact(text, [*secrets, *encoded]))
    if len(text) > MAX_ARGS_CHARS:
        text = text[:MAX_ARGS_CHARS] + f"... [{len(text) - MAX_ARGS_CHARS} more characters]"
    return text


class Audit:
    def __init__(self, db: Database, clock: Clock | None = None) -> None:
        self.db = db
        self.clock = clock or SystemClock()

    def record(
        self,
        *,
        run_id: str | None,
        session_key: str | None,
        call_id: str | None,
        tool: str,
        category: str | None,
        verdict: str,
        layer: str | None,
        reason: str | None,
        args: Any,
        detail: str = "",
        outcome: str | None = None,
        tainted: bool = False,
        binding: dict[str, Any] | None = None,
    ) -> int | None:
        """Record a decision. A second record for the same (run, call) is ignored, so a decision
        made while asking for approval is not duplicated when the call later executes.

        记录一个决定。同一个（运行，调用）的第二条记录会被忽略，所以在请求审批时做的决定，在调用之后
        真的执行时不会重复。
        """
        with self.db.tx():
            row_id = self.db.insert(
                """INSERT OR IGNORE INTO audit
                   (ts, run_id, session_key, call_id, tool, category, verdict, layer, reason, args,
                    detail, outcome, tainted)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    self.clock.now(),
                    run_id,
                    session_key,
                    call_id,
                    tool,
                    category,
                    verdict,
                    layer,
                    redact(reason, known_secret_values(os.environ)) if reason else reason,
                    safe_args(args),
                    clipped(redact(detail, known_secret_values(os.environ)), DETAIL_CHARS),
                    outcome,
                    int(tainted),
                ),
            )
            if row_id is not None and binding is not None:
                self.db.kv_set(_key(row_id), dumps(binding), now=self.clock.now())
            return row_id

    def set_outcome(
        self,
        run_id: str,
        call_id: str,
        outcome: str,
        duration_ms: int | None = None,
    ) -> bool:
        """Only an undecided row can start. A late policy result cannot settle a live tool."""
        with self.db.tx():
            changed = self.db.execute(
                """UPDATE audit SET outcome = ?, duration_ms = COALESCE(?, duration_ms)
                   WHERE run_id = ? AND call_id = ?
                     AND (outcome IS NULL OR outcome = 'pending')
                     AND (? != 'running' OR verdict IN ('allow', 'ask'))""",
                (outcome, duration_ms, run_id, call_id, outcome),
            )
            return changed.rowcount == 1

    def finish_call(
        self,
        run_id: str,
        call_id: str,
        outcome: str,
        duration_ms: int,
        *,
        claim: str,
        output: Any = None,
        untrusted: bool = False,
        effect_state: str | None = None,
        receipt_ref: str | None = None,
        source_state: str = "unknown",
        clipped_output: bool = False,
        exit_code: int | None = None,
    ) -> bool:
        """Commit the outcome with minimal evidence, never an extra copy of the result."""
        with self.db.tx():
            row = self.db.one(
                """SELECT a.id, a.tool, k.value AS binding FROM audit AS a
                   JOIN kv AS k ON k.key = ? || printf('%020d', a.id)
                   WHERE a.run_id = ? AND a.call_id = ? AND a.outcome = 'running'""",
                (_PREFIX, run_id, call_id),
            )
            if row is None:
                return False
            key = _key(row["id"])
            meta = _metadata(row)
            if not claim or meta.pop("claim", None) != claim:
                return False
            changed = self.db.execute(
                """UPDATE audit SET outcome = ?, duration_ms = ?
                   WHERE id = ? AND outcome = 'running'""",
                (outcome, duration_ms, row["id"]),
            )
            if changed.rowcount != 1:
                return False
            meta.update(
                untrusted=untrusted,
                effect=effect_state,
                source=source_state if source_state in ("complete", "partial") else "unknown",
                clipped=clipped_output,
            )
            if isinstance(output, str):
                meta["output"] = _digest(output)
            if type(exit_code) is int:
                meta["exit_code"] = exit_code
            if (
                effect_state in ("acknowledged", "unknown")
                and isinstance(receipt_ref, str)
                and (
                    (meta.get("mcp") and re.fullmatch(r"t_[a-f0-9]{32}", receipt_ref))
                    or (
                        meta.get("proposal")
                        and re.fullmatch(r"proposal:[a-f0-9]{64}:[a-f0-9]{64}", receipt_ref)
                    )
                    or (
                        row["tool"] == "prepare_workspace_action"
                        and re.fullmatch(r"ac_[a-f0-9]{40}", receipt_ref)
                    )
                )
                and redact(receipt_ref, known_secret_values(os.environ)) == receipt_ref
            ):
                meta["receipt"] = receipt_ref
            self.db.kv_set(key, dumps(meta), now=self.clock.now())
            return True

    def outcome_of(self, run_id: str, call_id: str) -> str | None:
        row = self.db.one(
            "SELECT outcome FROM audit WHERE run_id = ? AND call_id = ?", (run_id, call_id)
        )
        return row["outcome"] if row else None

    def record_enqueue(self, ctx: RunContext, call_id: str, message_id: int | None) -> None:
        """Commit the queue reference inside the very transaction that inserts the message."""
        rows = self._calls(ctx, (ctx.run_id,), call_id=call_id)
        row = rows[0] if rows else None
        meta = _metadata(row) if row else {}
        if (
            row is None
            or row["tool"] != "send_message"
            or row["outcome"] != "running"
            or not meta.get("claim")
            or not meta.get("local_queue")
            or meta.get("queue") != "prepared"
        ):
            raise AccessDenied("This message no longer has an active claim.")
        meta["queue"] = message_id if message_id is not None else "duplicate"
        self.db.kv_set(_key(row["id"]), dumps(meta), now=self.clock.now())

    def verification_stop(self, ctx: RunContext) -> str | None:
        """Read the first stop for this run, without reconstructing results or changing state."""
        if ctx.app.db is not self.db:
            raise AccessDenied("Tool history is unavailable.")
        ctx.require_authorized()
        return self._verified_stop(ctx)

    def _verified_stop(self, ctx: RunContext) -> str | None:
        """The caller has just checked the live lease and authority."""
        row = self.db.one(
            """SELECT a.reason, a.session_key, k.value AS binding,
                      r.session_key AS run_session, r.profile, r.event_ids
               FROM audit AS a LEFT JOIN runs AS r ON r.id = a.run_id
               LEFT JOIN kv AS k ON k.key = ? || printf('%020d', a.id)
               WHERE a.run_id = ? AND a.call_id IS NULL AND a.layer = 'verification'
               ORDER BY a.id LIMIT 1""",
            (_PREFIX, ctx.run_id),
        )
        if row is None:
            return None
        meta = _metadata(row)
        if (
            row["session_key"] != ctx.session_key
            or row["run_session"] != ctx.session_key
            or row["profile"] != ctx.profile
            or meta.get("authority") != _authority(ctx)
            or meta.get("events") != (_digest(ctx.event_ids) if ctx.event_ids else None)
            or (ctx.event_ids and loads(row["event_ids"]) != list(ctx.event_ids))
        ):
            raise AccessDenied("Tool history is unavailable.")
        ctx.require_authorized()
        return _verification_code(row["reason"])

    def latch_verification(self, ctx: RunContext, reason_code: str) -> str:
        """Persist the first stop even if final settlement subsequently rolls back.

        This is a run decision, not a tool call. A NULL call id cannot collide with a
        provider-supplied id. BEGIN IMMEDIATE serializes competing first writers.
        """
        if ctx.app.db is not self.db:
            raise AccessDenied("Tool history is unavailable.")
        with self.db.tx():
            ctx.require_authorized()
            run = self.db.one(
                "SELECT session_key, profile, event_ids FROM runs WHERE id = ?",
                (ctx.run_id,),
            )
            if (
                not run
                or run["session_key"] != ctx.session_key
                or run["profile"] != ctx.profile
                or (ctx.event_ids and loads(run["event_ids"]) != list(ctx.event_ids))
            ):
                raise AccessDenied("Tool history is unavailable.")
            for record in self._calls(ctx, (ctx.run_id,)):
                if record["layer"] == "verification":
                    return _verification_code(record["reason"])
            code = _verification_code(reason_code)
            self.record(
                run_id=ctx.run_id,
                session_key=ctx.session_key,
                call_id=None,
                tool="tool_verification",
                category=None,
                verdict="deny",
                layer="verification",
                reason=code,
                args={},
                outcome="verify",
                tainted=ctx.tainted,
                binding={
                    "authority": _authority(ctx),
                    "events": _digest(ctx.event_ids) if ctx.event_ids else None,
                    "write": True,
                },
            )
            return code

    def _calls(
        self, ctx: RunContext, run_ids: Sequence[str], *, call_id: str | None = None
    ) -> list[sqlite3.Row]:
        ctx.require_authorized()
        if ctx.app.db is not self.db:
            raise AccessDenied("Tool history is unavailable.")
        if not run_ids:
            return []
        params: list[Any] = [_PREFIX, dumps(tuple(dict.fromkeys(run_ids)))]
        clause = ""
        if call_id is not None:
            clause = " AND a.call_id = ?"
            params.append(call_id)
        rows = self.db.query(
            """SELECT a.id, a.session_key, a.run_id, coalesce(a.call_id,'') AS call_id,
                      a.tool, a.category, a.verdict, a.outcome, a.tainted,
                      a.layer, a.reason, k.value AS binding,
                      r.session_key AS run_session, r.profile, r.tainted AS run_tainted,
                      r.event_ids
               FROM audit AS a LEFT JOIN runs AS r ON r.id = a.run_id
               LEFT JOIN kv AS k ON k.key = ? || printf('%020d', a.id)
               WHERE a.run_id IN (SELECT value FROM json_each(?))
                 AND (a.call_id IS NOT NULL OR a.layer = 'verification')
                 AND coalesce(a.layer, '') NOT IN ('hosted','mcp')"""
            + clause
            + " ORDER BY a.id",
            params,
        )
        authority = _authority(ctx)
        events = set(ctx.event_ids)
        for row in rows:
            meta = _metadata(row)
            original = loads(row["event_ids"], [])
            if (
                row["session_key"] != ctx.session_key
                or row["run_session"] not in (None, ctx.session_key)
                or row["profile"] not in (None, ctx.profile)
                or (meta and meta.get("authority") != authority)
                or (meta.get("events") and meta["events"] != _digest(original))
                or (
                    row["run_id"] == ctx.run_id
                    and meta.get("events")
                    and meta["events"] != _digest(ctx.event_ids)
                )
                or (
                    row["run_id"] != ctx.run_id
                    and (
                        not isinstance(original, list)
                        or not any(type(i) is int and i in events for i in original)
                    )
                )
            ):
                raise AccessDenied("Tool history is unavailable.")
        return rows

    def _result_ids(
        self, ctx: RunContext, rows: Sequence[sqlite3.Row]
    ) -> dict[tuple[str, str], int | None]:
        """Require an ordered, unique pair in the original run and generation.

        Bound the matching run's exchanges. An arbitrary tail of the session
        could hide a second copy or discard a valid earlier receipt.
        """
        wanted = {
            (row["run_id"], row["call_id"]): row
            for row in rows
            if row["outcome"] == "ok" and _metadata(row).get("output")
        }
        if not wanted:
            return {}
        limit = 2048
        candidates = self.db.query(
            """SELECT id, run_id, item FROM session_events
               WHERE session_key = ? AND id > ? AND kind = 'item'
                 AND run_id IN (SELECT value FROM json_each(?))
                 AND CASE WHEN json_valid(item) THEN json_extract(item, '$.type') END
                     IN ('function_call', 'function_call_output')
               ORDER BY id LIMIT ?""",
            (
                ctx.session_key,
                ctx.session_generation,
                dumps(sorted({k[0] for k in wanted})),
                limit + 1,
            ),
        )
        if len(candidates) > limit:
            return {key: None for key in wanted}  # uniqueness cannot be established
        calls: set[tuple[str, str]] = set()
        results: dict[tuple[str, str], int | None] = {}
        invalid: set[tuple[str, str]] = set()
        for record in candidates:
            item = loads(record["item"], {})
            if not isinstance(item, dict) or not isinstance(item.get("call_id"), str):
                continue
            key = (record["run_id"], item["call_id"])
            row = wanted.get(key)
            if row is None:
                continue
            meta = _metadata(row)
            if item["type"] == "function_call":
                args = item.get("arguments")
                if isinstance(args, str):
                    args = loads(args)
                if (
                    key in calls
                    or item.get("name") != row["tool"]
                    or not isinstance(args, dict)
                    or _digest(args) != meta.get("arguments")
                ):
                    invalid.add(key)
                calls.add(key)
            elif (
                key not in calls
                or key in results
                or not isinstance(item.get("output"), str)
                or _digest(item["output"]) != meta["output"]
            ):
                invalid.add(key)
            else:
                results[key] = record["id"]
        for key in invalid:
            results[key] = None  # contradictory evidence must not fall back to a different receipt
        return results

    @staticmethod
    def _current_receipt(ctx: RunContext, row: sqlite3.Row, meta: dict[str, Any]) -> str | None:
        queue_id = meta.get("queue")
        if (
            meta.get("local_queue") is True
            and row["tool"] == "send_message"
            and type(queue_id) is int
            and 0 < queue_id < 2**63
        ):
            message = ctx.app.outbox.get(queue_id)
            if (
                message is not None
                and message.kind == "message"
                and message.session_key == ctx.session_key
                and message.run_id == row["run_id"]
                and message.channel == ctx.origin.channel
                and message.recipient == ctx.origin.recipient
                and all(message.payload.get(k) == v for k, v in ctx.authority().items())
                and _digest([row["tool"], [message.text, message.urgency, message.on_sent]])
                == meta.get("operation")
            ):
                return f"outbox:{queue_id}"
            return None
        ref = meta.get("receipt")
        if not isinstance(ref, str):
            return None
        if meta.get("mcp"):
            return ref if ctx.app.mcp.receipt_current(ctx, ref) else None
        if meta.get("proposal"):
            from personal_agent.tools.agents import delegate_receipt

            return ref if delegate_receipt(ctx, ref) is not None else None
        if row["tool"] == "prepare_workspace_action":
            from personal_agent.tools.workspace import proposal_current

            return ref if proposal_current(ctx, ref) else None
        return None

    def _recover(self, ctx: RunContext, rows: Sequence[sqlite3.Row]) -> tuple[ToolRecovery, ...]:
        results = self._result_ids(ctx, rows)
        recovered: list[ToolRecovery] = []
        for row in rows:
            key = (row["run_id"], row["call_id"])
            meta = _metadata(row)
            outcome = row["outcome"]
            tainted = bool(row["tainted"] or row["run_tainted"] or meta.get("untrusted"))
            receipt = self._current_receipt(ctx, row, meta)
            result = results.get(key)
            if row["layer"] == "verification":
                recovered.append(_uncertain(row, _verification_code(row["reason"])))
            elif (
                outcome in _NOT_STARTED
                or meta.get("effect") == "not_started"
                or _unqueued(row, meta)
            ):
                recovered.append(
                    ToolRecovery(*key, "not_started", outcome or "decision", tainted=tainted)
                )
            elif not _write(row, meta) and result is None:
                # There was no write to start. Keep any outside-content taint
                # even when a retryable read lost its session result.
                recovered.append(ToolRecovery(*key, "not_started", "read_only", tainted=tainted))
            elif (
                receipt
                and receipt.startswith("outbox:")
                and outcome in ("running", "interrupted", "ok")
                and key not in results
                and meta.get("effect") != "unknown"
            ):
                recovered.append(ToolRecovery(*key, "recorded", "queued", None, receipt, tainted))
            elif meta.get("effect") == "unknown" or outcome in (
                "running",
                "interrupted",
                "timeout",
            ):
                recovered.append(_uncertain(row, "effect_unknown", receipt))
            elif (meta.get("proposal") or "receipt" in meta) and not receipt:
                # A saved output cannot restore a revoked task handle or an expired card.
                recovered.append(_uncertain(row, "receipt_lost"))
            elif key in results and result is None:
                recovered.append(_uncertain(row, "result_conflict"))
            elif result is not None or (meta.get("effect") == "acknowledged" and receipt):
                recovered.append(
                    ToolRecovery(
                        *key,
                        "recorded",
                        "result" if result is not None else "receipt",
                        result,
                        receipt,
                        tainted,
                    )
                )
            else:
                recovered.append(_uncertain(row, "receipt_missing"))
        ctx.require_authorized()
        return tuple(recovered)

    def recovery_for(
        self, scope: RunContext, prior_run_ids: Sequence[str]
    ) -> tuple[ToolRecovery, ...]:
        """Read-only batch projection. A pure read without a receipt needs no recovery."""
        return self._recover(scope, self._calls(scope, prior_run_ids))

    def recovery_of(self, scope: RunContext, run_id: str, call_id: str) -> ToolRecovery | None:
        rows = self._calls(scope, (run_id,), call_id=call_id)
        return next(iter(self._recover(scope, rows)), None)

    def _approval_problem(self, ctx: RunContext, call_id: str, tool: str) -> str | None:
        permit = self.db.one(
            """SELECT expires_at FROM approvals WHERE run_id = ? AND session_key = ? AND call_id = ?
               AND tool = ? AND status = 'approved'""",
            (ctx.run_id, ctx.session_key, call_id, tool),
        )
        if not permit or type(permit["expires_at"]) not in (int, float):
            return "approval_changed"
        return None if permit["expires_at"] > self.clock.now() else "expired"

    def start_problem(
        self, ctx: RunContext, call_id: str, tool: str, claim: str, *, approved: bool
    ) -> str | None:
        """Read the committed claim and any intervening stop before entering the body."""
        rows = self._calls(ctx, (ctx.run_id,), call_id=call_id)
        if (
            len(rows) != 1
            or rows[0]["tool"] != tool
            or rows[0]["outcome"] != "running"
            or _metadata(rows[0]).get("claim") != claim
        ):
            return "claim_lost"
        if stop := self._verified_stop(ctx):
            return stop
        return self._approval_problem(ctx, call_id, tool) if approved else None

    def before_call(
        self,
        ctx: RunContext,
        call_id: str,
        tool: str,
        binding: dict[str, Any],
        *,
        claim: str | None = None,
        approved: bool = False,
    ) -> ToolRecovery | None:
        """Check before asking and again under the short write transaction that claims the call."""
        prior = ctx.recovery_run_ids
        candidates = self._calls(
            ctx,
            (*prior, ctx.run_id) if binding["write"] else (ctx.run_id,),
            call_id=None if binding["write"] else call_id,
        )
        decision = None
        matches = []
        previous_writes = []
        for row in candidates:
            if row["layer"] == "verification":
                return _uncertain(row, _verification_code(row["reason"]))
            meta = _metadata(row)
            same = (row["run_id"], row["call_id"]) == (ctx.run_id, call_id)
            if same:
                if row["tool"] != tool or any(meta.get(k) != v for k, v in binding.items()):
                    return _uncertain(row, "binding_changed")
                if row["outcome"] in (None, "pending"):
                    decision = row
                    continue
                if row["outcome"] == "reused":
                    continue  # look up the original evidence again
                if row["outcome"] in _NOT_STARTED:
                    return ToolRecovery(ctx.run_id, call_id, "not_started", row["outcome"])
                matches.append(row)
            elif (
                _write(row, meta)
                and row["outcome"] not in _NOT_STARTED
                and meta.get("effect") != "not_started"
                and not _unqueued(row, meta)
            ):
                relation = _compare_write(ctx, row, meta, tool, binding, approved=approved)
                if relation == "conflict":
                    return _uncertain(row, "binding_changed")
                if relation == "same":
                    matches.append(row)
                elif row["run_id"] in prior:
                    # A previous attempt can finish between the runner's preflight
                    # and this claim. An 'ok' without its durable result is ambiguous.
                    previous_writes.append(row)
        if previous_writes:
            for evidence in self._recover(ctx, previous_writes):
                if evidence.state == "verify":
                    return evidence
        if len(matches) > 1:
            return _uncertain(matches[0], "ambiguous_call")
        if matches:
            return next(iter(self._recover(ctx, matches)), _uncertain(matches[0], "missing_result"))
        if not claim:
            return None
        if decision is None or decision["verdict"] != ("ask" if approved else "allow"):
            return ToolRecovery(ctx.run_id, call_id, "verify", "missing_decision")
        if approved and (problem := self._approval_problem(ctx, call_id, tool)):
            if problem != "expired":
                return _uncertain(decision, problem)
            self.set_outcome(ctx.run_id, call_id, "expired")
            return ToolRecovery(ctx.run_id, call_id, "not_started", "expired")
        ctx.require_authorized()
        if not self.set_outcome(ctx.run_id, call_id, "running"):
            return _uncertain(decision, "claim_lost")
        claimed = {**binding, "claim": claim}
        if binding["local_queue"]:
            claimed["queue"] = "prepared"
        self.db.kv_set(_key(decision["id"]), dumps(claimed), now=self.clock.now())
        return None

    def history_scope(self, ctx: RunContext) -> str | None:
        """Only the owner of a personal space can look up unbound legacy records."""
        ctx.require_authorized()
        if ctx.app.db is not self.db:
            raise AccessDenied("Tool history is unavailable.")
        identities = ctx.app.identities
        if identities is not None:
            space = identities.space(ctx.app.space_id)
            if space.kind != "personal":
                return _authority(ctx)
            if space.owner_id != ctx.principal_id:
                raise AccessDenied("Tool history is unavailable.")
        elif ctx.app.space_owner_id != ctx.principal_id:
            raise AccessDenied("Tool history is unavailable.")
        return None

    def can_read_result(self, ctx: RunContext, result_id: int) -> bool:
        """Whether the current reader can follow a reference emitted by context compaction."""
        from personal_agent.security.policy import ToolCall, Verdict

        scope = self.history_scope(ctx)
        tool = ctx.app.tools.get("search_tool_history")
        if (
            tool is None
            or ctx.profile not in tool.profiles
            or type(result_id) is not int
            or not 0 < result_id < 2**63
        ):
            return False
        check = ToolCall(
            tool.name, tool.category, str(result_id), ctx.profile, ctx.tainted, tool.profiles
        )
        if ctx.app.policy.evaluate(check).verdict is not Verdict.ALLOW:
            return False
        row = self.db.one(
            "SELECT session_key, run_id, item FROM session_events WHERE id = ? AND kind = 'item'",
            (result_id,),
        )
        item = loads(row["item"]) if row else None
        if not row or not isinstance(item, dict) or item.get("type") != "function_call_output":
            return False
        call_id = item.get("call_id")
        if not isinstance(call_id, str) or not isinstance(item.get("output"), str):
            return False
        if scope is not None and (
            row["session_key"] != ctx.session_key
            or result_id <= ctx.session_generation
            or self.history_row(
                ctx.session_key, row["run_id"], call_id, item["output"], required_scope=scope
            )
            is None
        ):
            return False
        return self.history_scope(ctx) == scope

    def history_page(self, ctx: RunContext, before: int, limit: int) -> list[sqlite3.Row]:
        """Apply the reader's scope before computing search counts or cursors."""
        scope = self.history_scope(ctx)
        if scope is None:
            return self.db.query(
                "SELECT * FROM session_events WHERE id < ? ORDER BY id DESC LIMIT ?",
                (before, limit),
            )
        return self.db.query(
            """SELECT s.* FROM session_events AS s
               JOIN audit AS a ON a.run_id = s.run_id AND a.session_key = s.session_key
                AND a.call_id = CASE WHEN json_valid(s.item) THEN json_extract(s.item, '$.call_id') END
               JOIN kv AS k ON k.key = ? || printf('%020d', a.id)
               WHERE s.session_key = ? AND s.id > ? AND s.id < ? AND s.kind = 'item'
                 AND CASE WHEN json_valid(s.item) THEN json_extract(s.item, '$.type') END = 'function_call_output'
                 AND CASE WHEN json_valid(k.value) THEN json_extract(k.value, '$.authority') END = ?
               ORDER BY s.id DESC LIMIT ?""",
            (_PREFIX, ctx.session_key, ctx.session_generation, before, scope, limit),
        )

    def history_row(
        self,
        session_key: str,
        run_id: str | None,
        call_id: str | None,
        output: Any,
        *,
        required_scope: str | None,
    ) -> dict[str, Any] | None:
        """Expose only recorded coverage, never the binding or a remote handle."""
        row = self.db.one(
            """SELECT a.tool, a.args, a.outcome, k.value AS binding
               FROM audit AS a LEFT JOIN kv AS k ON k.key = ? || printf('%020d', a.id)
               WHERE a.session_key = ? AND a.run_id = ? AND a.call_id = ?""",
            (_PREFIX, session_key, run_id, call_id),
        )
        meta = _metadata(row) if row else {}
        if not isinstance(output, str) or not meta or meta.get("output") != _digest(output):
            meta = {}
        if required_scope is not None and meta.get("authority") != required_scope:
            return None
        source, clipped = meta.get("source"), meta.get("clipped")
        result: dict[str, Any] = {
            "source_state": source if source in ("complete", "partial") else "unknown",
            "record_clipped": clipped if type(clipped) is bool else None,
            "outcome": row["outcome"] if row else "not recorded",
            "tool": row["tool"] if row else None,
            "args": row["args"] if row else None,
        }
        if type(meta.get("exit_code")) is int:
            result["exit_code"] = meta["exit_code"]
        return result

    def mark_interrupted(self) -> int:
        """Calls recorded as running by a process that died: their effect is unknown.

        被一个已经死掉的进程记录为正在运行的调用：它们的效果是未知的。
        """
        with self.db.tx():
            cur = self.db.execute(
                """UPDATE audit SET outcome = 'interrupted' WHERE outcome = 'running'
                   AND NOT EXISTS (SELECT 1 FROM runs WHERE runs.id = audit.run_id AND status = 'running')"""
            )
        return cur.rowcount

    def recent(
        self,
        limit: int = 50,
        *,
        run_id: str | None = None,
        tool: str | None = None,
        verdict: str | None = None,
    ) -> list[AuditRow]:
        # Internal verification stops do not count as another policy decision.
        clauses, params = ["coalesce(layer, '') != 'verification'"], []
        for column, value in (("run_id", run_id), ("tool", tool), ("verdict", verdict)):
            if value:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f"WHERE {' AND '.join(clauses)}"
        rows = self.db.query(
            f"SELECT * FROM audit {where} ORDER BY id DESC LIMIT ?", (*params, limit)
        )
        return [_row(r) for r in rows]

    def counts(self, since: float) -> dict[str, int]:
        rows = self.db.query(
            """SELECT verdict, COUNT(*) AS n FROM audit
               WHERE ts >= ? AND coalesce(layer, '') != 'verification' GROUP BY verdict""",
            (since,),
        )
        return {r["verdict"]: r["n"] for r in rows}
