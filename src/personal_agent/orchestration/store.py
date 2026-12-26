"""Saved plans, grants and attempts for remote personal agents.

An attempt is "fenced" (made unusable) once a newer authorization replaces it.

为远端个人 agent 保存的计划、授权和尝试。

一次尝试被“隔离”（变得不能用），是指有更新的授权替代了它。
"""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import secrets
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Sequence
from itertools import groupby, islice
from operator import itemgetter
from typing import Any

from personal_agent.clock import Clock, SystemClock
from personal_agent.db import Database, loads
from personal_agent.orchestration.delivery import (
    WAKE_CODES,
    ReceiptStats,
    intact_swarm,
    project_delivery,
    swarm_plan,
)
from personal_agent.orchestration.models import (
    ACTIVE_ATTEMPTS,
    AGENT_KINDS,
    AVAILABILITIES,
    MAX_RESULT_CHARS,
    STEP_TERMINAL,
    TASK_TERMINAL,
    WAKE_MODES,
    OrchestrationAccessDenied,
    OrchestrationConflict,
    OrchestrationError,
    OrchestrationNotFound,
    artifact_metadata,
    bounded_text,
    canonical,
    digest,
    duration,
    event_data,
    identifier,
    secret_references,
    steps_plan,
    string_list,
)

AuthorizationSnapshot = Callable[[str], dict[str, int]]
_Snapshots = dict[str, dict[str, int] | None]

_TASK_FIELDS = (
    "id",
    "actor_id",
    "request_id",
    "title",
    "visibility",
    "revision",
    "plan_hash",
    "state",
    "desired_state",
    "stop_reason",
    "approved_by",
    "approved_at",
    "deadline_at",
    "created_at",
    "updated_at",
)
# One indexed lookup per task, independent of surviving steps. Read the immutable
# plan only if the creation event is missing. Do not load prompts into a summary.
# 席位从索引首条事件读取，不依赖步骤是否齐全。仅事件缺失时回看计划，摘要不加载指令正文。
_SWARM_VALUE = """NULLIF(COALESCE((
    SELECT CASE WHEN e.event_type='task.created' AND json_valid(e.data)
                THEN COALESCE(json_extract(e.data,'$.swarm'),'null') END
    FROM orchestration_events e WHERE e.task_id=t.id ORDER BY e.id LIMIT 1),
    CASE WHEN json_valid(t.plan) THEN json_extract(t.plan,'$.swarm') END),'null')"""
_SWARM_COLUMN = f"{_SWARM_VALUE} AS swarm"
_TASK_HEADERS = f"""SELECT {",".join(_TASK_FIELDS)}, authorization, approver_authorization, {_SWARM_COLUMN}
                    FROM orchestration_tasks t"""
_ATTEMPT_FIELDS = (
    "task_id",
    "step_id",
    "agent_id",
    "agent_generation",
    "worker_id",
    "generation",
    "lease_expires_at",
    "state",
    "desired_state",
    "last_sequence",
    "claimed_at",
    "last_seen_at",
    "finished_at",
    "result_received_at",
    "stopped_by",
    "stopped_at",
    "stop_note",
)
_ATTEMPT_SUMMARY = tuple(k for k in _ATTEMPT_FIELDS if k not in {"worker_id", "stop_note"})
_STEP_SUMMARY = (
    "id",
    "agent_id",
    "agent_generation",
    "state",
    "generation",
    "current_attempt",
    "accepted_by",
    "accepted_at",
)
_STEP_FIELDS = (*_STEP_SUMMARY, "prompt", "acceptance", "rejection_reason")
_QUESTION_SUMMARY = "task_id,id,step_id,attempt_id,state,created_at,answered_at"
# A worker's request ID is local to its attempt. The task's answer endpoint
# needs a distinct public ID when two workers happen to use the same one.
# 执行端各自编号。若两个席位使用同一编号，任务的回答入口需要区分它们。
_WORKER_QUESTIONS = """
    SELECT q.*,CASE WHEN q.id GLOB 'swq_*' THEN (
        SELECT json_extract(e.data,'$.worker_question_id') FROM orchestration_events e
        WHERE e.task_id=q.task_id AND e.attempt_id=q.attempt_id AND e.event_type='question.asked'
          AND json_extract(e.data,'$.question_id')=q.id LIMIT 1
    ) END AS worker_question_id FROM orchestration_questions q"""
_WAKE_SUMMARY = (
    "id,agent_id,agent_generation,task_id,step_id,state,detail,reserved_at,expires_at,"
    "finished_at,claimed_at,attempt_id,stopped_by,stopped_at"
)
# Use SQLite's JSON functions to return tiny receipt metadata, never a worker's full result.
# Legacy rows may not have a receipt timestamp, so test the stored object itself.
# 用 SQLite 提取回执摘要。旧回执可能没有时间，不能据此判断是否存在回执。
_RECEIPT_SUMMARY = """
    CASE WHEN json_valid(a.result) THEN json_type(a.result)='object' END AS has_result,
    CASE WHEN json_valid(a.result) THEN json_extract(a.result,'$.outcome') END AS outcome,
    CASE WHEN json_valid(a.result) THEN json_array_length(a.result,'$.artifacts') END AS artifact_count"""

# A missing prerequisite must block this step, without hiding other ready tasks.
# Use the same direct, current receipts when admitting work and building its input.
# 缺前置时只阻止本步骤。领取与生成输入使用相同的直接依赖和当前回执。
_DEPENDENCIES = """
    json_each(s.depends_on) d
    LEFT JOIN orchestration_steps p ON p.task_id=s.task_id AND p.id=d.value
      AND d.type='text' AND p.state='accepted'
    LEFT JOIN orchestration_attempts r ON r.id=p.current_attempt AND r.task_id=p.task_id
      AND r.step_id=p.id AND r.agent_id=p.agent_id AND r.generation=p.generation
      AND r.agent_generation=p.agent_generation AND r.state='accepted' AND r.result_eligible=1
      AND (r.result_received_at IS NULL OR r.result_received_at < min(r.lease_expires_at,t.deadline_at))
      AND CASE WHEN json_valid(r.result) THEN json_extract(r.result,'$.outcome')='succeeded' END"""

# A reported failure cannot be accepted. Hold new Swarm admissions while the
# owner reviews it. Existing attempts can still reconnect and hand in evidence.
# 失败不能验收通过。显式 Swarm 暂停新领取，原尝试仍可重连并交回证据。
_READY = f"""
    FROM orchestration_steps s JOIN orchestration_tasks t ON t.id=s.task_id
    JOIN orchestration_agents g ON g.id=s.agent_id AND g.generation=s.agent_generation
    WHERE s.state='queued' AND s.current_attempt IS NULL AND g.state='active'
      AND t.approved_at IS NOT NULL AND t.desired_state='run' AND t.deadline_at>:now
      AND t.state IN ('queued','running','waiting_input','awaiting_acceptance')
      AND CASE WHEN s.depends_on='[]' THEN 1
               WHEN json_valid(s.depends_on) THEN json_type(s.depends_on)='array'
                 AND NOT EXISTS (SELECT 1 FROM {_DEPENDENCIES} WHERE r.id IS NULL) END
      AND (NOT EXISTS (
          SELECT 1 FROM orchestration_steps f JOIN orchestration_attempts a ON a.id=f.current_attempt
          WHERE f.task_id=t.id AND f.state='result_reported' AND a.task_id=t.id AND a.step_id=f.id
            AND CASE WHEN json_valid(a.result) THEN json_extract(a.result,'$.outcome')='failed' END
      ) OR {_SWARM_VALUE} IS NULL)"""
_NOT_WOKEN = """
    AND NOT EXISTS (SELECT 1 FROM orchestration_wakes w
                    WHERE w.task_id=s.task_id AND w.step_id=s.id
                      AND w.agent_generation=s.agent_generation)"""
_READY_ORDER = "ORDER BY t.created_at,s.position,t.id"

# Rank metadata after reconciliation. This does not grant permission to perform any action.
# The requester/space owner reviews work. Only the agent owner can vouch for an execution.
# 校准后只按元数据排序。请求者或空间主人审核，只有执行端的所有者能核实停止。
_INBOX_ORDER = """
    AND NOT EXISTS (SELECT 1 FROM threads th WHERE th.task_id=t.id AND th.archived_at IS NOT NULL)
    ORDER BY CASE WHEN :writer IS NOT NULL AND (
      ((:writer=t.actor_id OR :writer=:owner) AND t.desired_state='run' AND t.deadline_at>:now
       AND (t.state='planned' OR EXISTS (
           SELECT 1 FROM orchestration_steps s JOIN orchestration_attempts a ON a.id=s.current_attempt
           WHERE s.task_id=t.id AND a.task_id=t.id AND a.step_id=s.id AND (
             (a.state='result_reported' AND a.result_eligible=1) OR
             (a.state='waiting_input' AND a.lease_expires_at>:now AND EXISTS (
                 SELECT 1 FROM orchestration_questions q WHERE q.task_id=t.id
                 AND q.step_id=s.id AND q.attempt_id=a.id AND q.state='open'))))))
      OR EXISTS (
          SELECT 1 FROM orchestration_steps s JOIN orchestration_agents g ON g.id=s.agent_id
          JOIN orchestration_attempts a ON a.id=s.current_attempt
          WHERE s.task_id=t.id AND g.owner_id=:writer AND
            (a.state IN ('uncertain','revoked') OR
             (a.desired_state='cancel' AND a.state IN ('claimed','running','waiting_input'))))
      OR EXISTS (
          SELECT 1 FROM orchestration_wakes w JOIN orchestration_agents g ON g.id=w.agent_id
          WHERE w.task_id=t.id AND g.owner_id=:writer AND w.claimed_at IS NULL AND
            (w.state='uncertain' OR (w.state='sent' AND t.desired_state='cancel')))
    ) THEN 0 ELSE 1 END, t.created_at DESC,t.id"""


def _id_batches(ids: Iterable[str]) -> Iterator[tuple[tuple[str, ...], str]]:
    """Bound the parameter count even on older SQLite builds."""
    values = iter(ids)
    while batch := tuple(islice(values, 500)):
        yield batch, ",".join("?" for _ in batch)


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _saved_dependencies(step: sqlite3.Row) -> list[str] | None:
    if step["depends_on"] == "[]":
        return []
    values = loads(step["depends_on"])
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        return None
    return values


class OrchestrationStore:
    def __init__(
        self,
        db: Database,
        clock: Clock | None = None,
        authorization_snapshot: AuthorizationSnapshot | None = None,
        *,
        space_id: str | None = None,
        space_owner_id: str | None = None,
        read_authorization_snapshot: AuthorizationSnapshot | None = None,
    ) -> None:
        self.db = db
        self.clock = clock or SystemClock()
        self.authorization_snapshot = authorization_snapshot
        self.read_authorization_snapshot = read_authorization_snapshot
        self.space_id = space_id
        self.space_owner_id = space_owner_id

    def _snapshot(self, actor_id: str, *, write: bool = True) -> dict[str, int]:
        identifier(actor_id, "actor ID")
        callback = (
            self.authorization_snapshot
            if write
            else (self.read_authorization_snapshot or self.authorization_snapshot)
        )
        if callback is None:
            return {}
        try:
            value = callback(actor_id)
        except Exception as exc:
            raise OrchestrationAccessDenied("Current space membership is required.") from exc
        if not isinstance(value, dict) or any(
            not isinstance(k, str) or type(v) is not int for k, v in value.items()
        ):
            raise OrchestrationAccessDenied("Invalid authorization snapshot.")
        return dict(value)

    def _matches(
        self, actor_id: str, saved: str | None, snapshots: _Snapshots | None = None
    ) -> bool:
        if snapshots is None:
            snapshots = {}
        if actor_id not in snapshots:
            try:
                snapshots[actor_id] = self._snapshot(actor_id)
            except OrchestrationAccessDenied:
                snapshots[actor_id] = None
        current = snapshots[actor_id]
        return current is not None and current == loads(saved, {})

    def _agent(self, agent_id: str) -> sqlite3.Row:
        row = self.db.one("SELECT * FROM orchestration_agents WHERE id=?", (agent_id,))
        if row is None:
            raise OrchestrationNotFound("Agent not found.")
        return row

    def _task(self, task_id: str) -> sqlite3.Row:
        row = self.db.one(
            f"SELECT t.*,{_SWARM_COLUMN} FROM orchestration_tasks t WHERE id=?", (task_id,)
        )
        if row is None:
            raise OrchestrationNotFound("Task not found.")
        return row

    def _step(self, task_id: str, step_id: str) -> sqlite3.Row:
        row = self.db.one(
            "SELECT * FROM orchestration_steps WHERE task_id=? AND id=?", (task_id, step_id)
        )
        if row is None:
            raise OrchestrationNotFound("Step not found.")
        return row

    def _current_attempt(self, step: sqlite3.Row, attempt_id: str) -> sqlite3.Row:
        # Bind a decision to the exact admitted generation, even if the
        # connection has since rotated and only a stop attestation is possible.
        # 决定必须对应当时领取的代次。连接轮换后仍可核对原执行的停止证明。
        if step["current_attempt"] == attempt_id:
            row = self.db.one(
                """SELECT * FROM orchestration_attempts WHERE id=? AND task_id=? AND step_id=?
                   AND agent_id=? AND generation=? AND agent_generation=?""",
                (
                    attempt_id,
                    step["task_id"],
                    step["id"],
                    step["agent_id"],
                    step["generation"],
                    step["agent_generation"],
                ),
            )
            if row is not None:
                return row
        raise OrchestrationConflict("This is not the step's current attempt.")

    def _agent_current(self, row: sqlite3.Row, snapshots: _Snapshots | None = None) -> bool:
        return row["state"] == "active" and self._matches(
            row["owner_id"], row["owner_authorization"], snapshots
        )

    def _can_use_agent(
        self, row: sqlite3.Row, actor_id: str, snapshots: _Snapshots | None = None
    ) -> bool:
        return self._agent_current(row, snapshots) and (
            actor_id == row["owner_id"] or actor_id in loads(row["allowed_actor_ids"], [])
        )

    def _require_agent_owner(self, row: sqlite3.Row, actor_id: str) -> None:
        self._snapshot(actor_id)
        if row["owner_id"] != actor_id:
            raise OrchestrationAccessDenied("Only the agent owner can change its grants.")

    def _view_agent(self, row: sqlite3.Row, *, owner: bool = False) -> dict[str, Any]:
        result = {
            key: row[key]
            for key in (
                "id",
                "owner_id",
                "name",
                "kind",
                "availability",
                "wake_mode",
                "state",
                "generation",
                "runtime_version",
                "last_seen_at",
                "created_at",
                "updated_at",
            )
        }
        result.update(
            shared_environment=bool(row["shared_environment"]),
            capabilities=loads(row["capabilities"], []),
            observed_capabilities=loads(row["observed_capabilities"], []),
        )
        # A grant to use someone else's agent does not reveal their other grants or env refs.
        # 获准使用别人的 agent，并不会让人看到他的其他授权或环境引用。
        if owner:
            result["allowed_actor_ids"] = loads(row["allowed_actor_ids"], [])
            result["secret_env"] = loads(row["secret_env"], {})
        return result

    def _require_task_access(
        self,
        task: sqlite3.Row,
        actor_id: str,
        *,
        write: bool = False,
        snapshot: dict[str, int] | None = None,
    ) -> None:
        if snapshot is None:
            snapshot = self._snapshot(actor_id, write=write)
        if actor_id == task["actor_id"]:
            if snapshot != loads(task["authorization"], {}) and (
                write or task["visibility"] != "space"
            ):
                raise OrchestrationAccessDenied("This task belongs to an earlier authorization.")
            return
        if task["visibility"] != "space":
            raise OrchestrationNotFound("Task not found.")
        if write and actor_id != self.space_owner_id:
            raise OrchestrationAccessDenied(
                "Only the requester or space owner can change this task."
            )

    def _task_authorized(self, task: sqlite3.Row) -> bool:
        return task["id"] in self._authorized_task_ids([task])

    def _authorized_task_ids(
        self,
        tasks: Iterable[sqlite3.Row],
        *,
        incomplete: set[str] | None = None,
    ) -> set[str]:
        """Check every grant, sharing snapshots only within this check.

        按批检查每一步的授权。成员快照只在这一次检查内复用。
        """
        snapshots: _Snapshots = {}
        valid = {
            task["id"]: task
            for task in tasks
            if self._matches(task["actor_id"], task["authorization"], snapshots)
            and (
                not task["approved_by"]
                or self._matches(task["approved_by"], task["approver_authorization"], snapshots)
            )
        }
        checked: set[str] = set()
        for ids, marks in _id_batches(valid):
            # Stream one layout at a time. A grant can be shared by many tasks in
            # this statement, but the generation and visibility checks are per step.
            # 游标逐单核对。不跨语句复用授权，每步单独核对代次和可见性。
            grants = self.db.execute(
                f"""SELECT s.task_id,s.id,s.agent_id,s.required,s.depends_on,
                           s.agent_generation,a.generation,a.state,a.owner_id,
                           a.owner_authorization,a.allowed_actor_ids,a.shared_environment
                    FROM orchestration_steps s LEFT JOIN orchestration_agents a ON a.id=s.agent_id
                    WHERE s.task_id IN ({marks}) ORDER BY s.task_id,s.position""",
                ids,
            )
            permissions: dict[tuple[str, str], bool] = {}
            for key, rows in groupby(grants, itemgetter("task_id")):
                task = valid[key]
                actor = task["actor_id"]
                private = task["visibility"] == "private"
                plan = task["swarm"]
                steps = []
                for grant in rows:
                    agent = grant["agent_id"]
                    permission = (actor, agent)
                    if permission not in permissions:
                        permissions[permission] = self._can_use_agent(grant, actor, snapshots)
                    if (
                        grant["generation"] != grant["agent_generation"]
                        or not permissions[permission]
                        or (private and grant["shared_environment"] and grant["owner_id"] != actor)
                    ):
                        break
                    if plan is not None:
                        steps.append(
                            {
                                "id": grant["id"],
                                "agent_id": agent,
                                "agent_generation": grant["agent_generation"],
                                "required": grant["required"],
                                "depends_on": _saved_dependencies(grant),
                            }
                        )
                else:
                    if plan is None or (isinstance(plan, str) and intact_swarm(loads(plan), steps)):
                        checked.add(key)
                    elif incomplete is not None:
                        incomplete.add(key)
        return checked

    def authorized(self, task_id: str) -> bool:
        return self._task_authorized(self._task(task_id))

    def _event(
        self,
        task_id: str,
        event_type: str,
        data: dict[str, Any] | None = None,
        *,
        step_id: str | None = None,
        attempt_id: str | None = None,
        sequence: int | None = None,
        event_hash: str | None = None,
    ) -> int:
        cursor = self.db.insert(
            """INSERT INTO orchestration_events
               (task_id,step_id,attempt_id,event_type,data,worker_sequence,event_hash,created_at)
               VALUES (?,?,?,?,?,?,?,?)""",
            (
                task_id,
                step_id,
                attempt_id,
                event_type,
                canonical(data or {}),
                sequence,
                event_hash,
                self.clock.now(),
            ),
        )
        assert cursor is not None
        return cursor

    # ---- agent ownership, grants and single-display credentials -----------------------
    # ---- agent 的所有权、授权，和只显示一次的凭据 ----
    def create_agent(
        self,
        actor_id: str,
        *,
        name: str,
        kind: str,
        allowed_actor_ids: list[str] | None = None,
        shared_environment: bool = False,
        capabilities: list[str] | None = None,
        availability: str = "unknown",
        secret_env: dict[str, str] | None = None,
        wake_mode: str = "manual",
    ) -> dict[str, Any]:
        snapshot = self._snapshot(actor_id)
        name = bounded_text(name, "agent name", 200)
        if (
            not isinstance(kind, str)
            or kind not in AGENT_KINDS
            or not isinstance(availability, str)
            or availability not in AVAILABILITIES
            or not isinstance(wake_mode, str)
            or wake_mode not in WAKE_MODES
        ):
            raise OrchestrationError("Invalid agent kind, availability or wake mode.")
        if not isinstance(shared_environment, bool):
            raise OrchestrationError("Shared environment must be a boolean.")
        if kind == "grok":
            shared_environment = True
        allowed = string_list(
            [] if allowed_actor_ids is None else allowed_actor_ids, "allowed actor ID"
        )
        declared = string_list([] if capabilities is None else capabilities, "capability")
        refs = secret_references({} if secret_env is None else secret_env)
        agent_id = _id("ag")
        token = "pa4_" + secrets.token_urlsafe(32)
        now = self.clock.now()
        with self.db.tx():
            self.db.execute(
                """INSERT INTO orchestration_agents
                   (id,owner_id,name,kind,allowed_actor_ids,shared_environment,capabilities,
                    availability,secret_env,wake_mode,token_hash,owner_authorization,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    agent_id,
                    actor_id,
                    name,
                    kind,
                    canonical(allowed),
                    int(shared_environment),
                    canonical(declared),
                    availability,
                    canonical(refs),
                    wake_mode,
                    hashlib.sha256(token.encode()).hexdigest(),
                    canonical(snapshot),
                    now,
                    now,
                ),
            )
        return {"agent": self._view_agent(self._agent(agent_id), owner=True), "worker_token": token}

    def get_agent(self, agent_id: str, actor_id: str) -> dict[str, Any]:
        self._snapshot(actor_id, write=False)
        agent = self._agent(agent_id)
        if agent["owner_id"] != actor_id and not self._can_use_agent(agent, actor_id):
            raise OrchestrationNotFound("Agent not found.")
        return self._view_agent(agent, owner=agent["owner_id"] == actor_id)

    def list_agents(self, actor_id: str) -> list[dict[str, Any]]:
        self._snapshot(actor_id, write=False)
        snapshots: _Snapshots = {}
        return [
            self._view_agent(row, owner=row["owner_id"] == actor_id)
            for row in self.db.query("SELECT * FROM orchestration_agents ORDER BY created_at,id")
            if row["owner_id"] == actor_id or self._can_use_agent(row, actor_id, snapshots)
        ]

    def routing_agents(self, actor_id: str) -> list[dict[str, Any]]:
        """Current grants and occupancy hints for a proposal, without task identities.

        An unresolved execution occupies the resource even across rotation. A
        wake reservation belongs to one connection generation. No reservation,
        reconciliation or new grant is made here.

        给计划建议提供当前可用授权和占用提示，不暴露任务身份。执行占用跨代保留，
        唤醒按连接代次统计。这里仅查询，不领取、不唤醒、不授权。
        """
        snapshots: _Snapshots = {actor_id: self._snapshot(actor_id)}
        rows = self.db.query(
            """WITH occupied AS (
                   SELECT DISTINCT agent_id FROM orchestration_attempts
                   WHERE state IN ('claimed','running','waiting_input','uncertain')
               ), pending AS (
                   SELECT DISTINCT agent_id,agent_generation FROM orchestration_wakes
                   WHERE claimed_at IS NULL AND state IN ('reserved','sent','uncertain')
               )
               SELECT a.id,a.owner_id,a.name,a.kind,a.availability,a.wake_mode,a.state,
                      a.generation,a.runtime_version,a.last_seen_at,a.created_at,a.updated_at,
                      a.shared_environment,a.capabilities,a.observed_capabilities,
                      a.allowed_actor_ids,a.owner_authorization,
                      occupied.agent_id IS NOT NULL AS occupied,
                      pending.agent_id IS NOT NULL AS wake_pending
               FROM orchestration_agents a
               LEFT JOIN occupied ON occupied.agent_id=a.id
               LEFT JOIN pending ON pending.agent_id=a.id AND pending.agent_generation=a.generation
               WHERE a.state='active' ORDER BY a.created_at,a.id"""
        )
        return [
            {
                **self._view_agent(row),
                "occupied": bool(row["occupied"]),
                "wake_pending": bool(row["wake_pending"]),
            }
            for row in rows
            if self._can_use_agent(row, actor_id, snapshots)
        ]

    def update_agent(self, agent_id: str, actor_id: str, **changes: Any) -> dict[str, Any]:
        allowed_fields = {
            "name",
            "kind",
            "allowed_actor_ids",
            "shared_environment",
            "capabilities",
            "availability",
            "secret_env",
            "wake_mode",
        }
        if not changes or set(changes) - allowed_fields:
            raise OrchestrationError("Invalid agent update fields.")
        with self.db.tx():
            row = self._agent(agent_id)
            self._require_agent_owner(row, actor_id)
            if row["state"] != "active":
                raise OrchestrationConflict("A revoked agent cannot be changed.")
            values = {key: row[key] for key in allowed_fields}
            for key, value in changes.items():
                if key == "name":
                    value = bounded_text(value, "agent name", 200)
                elif key in {"allowed_actor_ids", "capabilities"}:
                    value = canonical(string_list(value, key))
                elif key == "secret_env":
                    value = canonical(secret_references(value))
                elif key == "shared_environment":
                    if not isinstance(value, bool):
                        raise OrchestrationError("Shared environment must be a boolean.")
                    value = int(value)
                elif (
                    (key == "kind" and value not in AGENT_KINDS)
                    or (key == "availability" and value not in AVAILABILITIES)
                    or (key == "wake_mode" and value not in WAKE_MODES)
                ):
                    raise OrchestrationError("Invalid agent declaration.")
                values[key] = value
            if values["kind"] == "grok":
                values["shared_environment"] = 1
            if "availability" not in changes and values["availability"] == "online":
                values["availability"] = "unknown"
            fields = sorted(values)
            self.db.execute(
                "UPDATE orchestration_agents SET "
                + ",".join(f"{key}=?" for key in fields)
                + ",observed_capabilities='[]',runtime_version=NULL,last_seen_at=NULL"
                + ",generation=generation+1,owner_authorization=?,updated_at=? WHERE id=?",
                [
                    *(values[key] for key in fields),
                    canonical(self._snapshot(actor_id)),
                    self.clock.now(),
                    agent_id,
                ],
            )
            self._fence_agent_tasks(agent_id, "agent_configuration_changed")
            return self._view_agent(self._agent(agent_id), owner=True)

    def rotate_agent_token(self, agent_id: str, actor_id: str) -> dict[str, Any]:
        with self.db.tx():
            row = self._agent(agent_id)
            self._require_agent_owner(row, actor_id)
            if row["state"] != "active":
                raise OrchestrationConflict("A revoked agent cannot issue a credential.")
            token = "pa4_" + secrets.token_urlsafe(32)
            self.db.execute(
                """UPDATE orchestration_agents SET token_hash=?,generation=generation+1,
                   observed_capabilities='[]',runtime_version=NULL,last_seen_at=NULL,
                   availability=CASE WHEN availability='online' THEN 'unknown' ELSE availability END,
                   owner_authorization=?,updated_at=? WHERE id=?""",
                (
                    hashlib.sha256(token.encode()).hexdigest(),
                    canonical(self._snapshot(actor_id)),
                    self.clock.now(),
                    agent_id,
                ),
            )
            self._fence_agent_tasks(agent_id, "agent_credential_rotated")
            return {
                "agent": self._view_agent(self._agent(agent_id), owner=True),
                "worker_token": token,
            }

    def revoke_agent(self, agent_id: str, actor_id: str) -> dict[str, Any]:
        with self.db.tx():
            row = self._agent(agent_id)
            self._require_agent_owner(row, actor_id)
            if row["state"] != "revoked":
                self.db.execute(
                    """UPDATE orchestration_agents SET state='revoked',generation=generation+1,
                       updated_at=? WHERE id=?""",
                    (self.clock.now(), agent_id),
                )
                self._fence_agent_tasks(agent_id, "agent_revoked")
            return self._view_agent(self._agent(agent_id), owner=True)

    def authenticate_worker(self, token: str) -> dict[str, Any]:
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            raise OrchestrationAccessDenied("Invalid worker credential.")
        row = self.db.one(
            "SELECT * FROM orchestration_agents WHERE token_hash=?",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
        if row is None or not self._agent_current(row):
            raise OrchestrationAccessDenied("Invalid worker credential.")
        return self._view_agent(row)

    def hello(
        self,
        agent_id: str,
        *,
        capabilities: list[str] | None = None,
        runtime_version: str | None = None,
    ) -> dict[str, Any]:
        declared = string_list([] if capabilities is None else capabilities, "observed capability")
        if runtime_version is not None:
            bounded_text(runtime_version, "runtime version", 200)
        with self.db.tx():
            if not self._agent_current(self._agent(agent_id)):
                raise OrchestrationAccessDenied("Agent authorization was revoked.")
            self.db.execute(
                """UPDATE orchestration_agents SET observed_capabilities=?,runtime_version=?,
                   last_seen_at=?,availability='online',updated_at=? WHERE id=?""",
                (
                    canonical(declared),
                    runtime_version,
                    self.clock.now(),
                    self.clock.now(),
                    agent_id,
                ),
            )
            return self._view_agent(self._agent(agent_id))

    def worker_status(self, agent_id: str) -> dict[str, Any]:
        self.reconcile()
        row = self._agent(agent_id)
        if not self._agent_current(row):
            raise OrchestrationAccessDenied("Agent authorization was revoked.")
        active = self.db.query(
            """SELECT * FROM orchestration_attempts WHERE agent_id=? AND agent_generation=?
               AND state IN ('claimed','running','waiting_input','uncertain') ORDER BY claimed_at""",
            (agent_id, row["generation"]),
        )
        return {
            "agent": self._view_agent(row),
            "attempts": [self._view_attempt(a, worker=True, payload=False) for a in active],
        }

    # ---- immutable plans and explicit approval ---------------------------------------
    # ---- 不可变的计划和明确的批准 ----
    def create_task(
        self,
        actor_id: str,
        *,
        request_id: str,
        title: str,
        steps: list[dict[str, Any]],
        deadline_at: float | None = None,
        visibility: str = "private",
        routing_hash: str | None = None,
        validate_routing: Callable[[], None] | None = None,
        swarm: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snapshot = self._snapshot(actor_id)
        request_id = identifier(request_id, "request ID")
        title = bounded_text(title, "task title", 300)
        clean = steps_plan(steps)
        if not isinstance(visibility, str) or visibility not in {"private", "space"}:
            raise OrchestrationError("Invalid task visibility.")
        if deadline_at is not None and (
            not isinstance(deadline_at, int | float)
            or isinstance(deadline_at, bool)
            or not math.isfinite(deadline_at)
        ):
            raise OrchestrationError("Invalid task deadline.")
        # The first receipt owns its deadline. HTTP clients commonly turn a relative
        # timeout into now+timeout again after losing the creation response.
        # 第一份回执拥有它的截止时间。HTTP 客户端在丢了创建的响应之后，通常会把相对超时重新变成
        # now+timeout。
        request: dict[str, Any] = {"title": title, "steps": clean, "visibility": visibility}
        if swarm is not None:
            swarm = swarm_plan(swarm, clean)
            request["swarm"] = swarm
        if routing_hash is not None or validate_routing is not None:
            if (
                not isinstance(routing_hash, str)
                or not re.fullmatch(r"[0-9a-f]{64}", routing_hash)
                or not callable(validate_routing)
            ):
                raise OrchestrationError("Routing requires both a digest and a validator.")
            request["routing_hash"] = routing_hash
        request_hash = digest(request)
        with self.db.tx():
            existing = self.db.one(
                f"SELECT t.*,{_SWARM_COLUMN} FROM orchestration_tasks t WHERE actor_id=? AND request_id=?",
                (actor_id, request_id),
            )
            if existing is not None:
                self._require_task_access(existing, actor_id)
                if existing["request_hash"] != request_hash:
                    raise OrchestrationConflict("Request ID already belongs to another plan.")
                # A retried creation can be the first read after a member's
                # lease elapsed, long before the deadline for the whole team.
                # 重试建单可能是某席失联后的首次读取，整单尚未到期也须核对。
                if existing["state"] not in TASK_TERMINAL and (
                    swarm is not None
                    or (routing_hash is not None and existing["deadline_at"] <= self.clock.now())
                ):
                    self._reconcile_locked()
                    existing = self._task(existing["id"])
                return self._view_task(existing, actor_id=actor_id)
            now = self.clock.now()
            deadline = now + 86400 if deadline_at is None else float(deadline_at)
            if not now < deadline <= now + 30 * 86400:
                raise OrchestrationError("The deadline must be within the next 30 days.")
            if validate_routing is not None:
                # The caller rechecks the selected agents against this write snapshot.
                # Exact retries above must not depend on today's availability or pricing.
                # 只在首次建单的事务内复核选择。重试不依赖此刻的在线情况或价格。
                validate_routing()
                snapshot = self._snapshot(actor_id)
            for step in clean:
                agent = self._agent(step["agent_id"])
                if not self._can_use_agent(agent, actor_id):
                    raise OrchestrationAccessDenied(
                        "The requester is not authorized to use a selected agent."
                    )
                if (
                    visibility == "private"
                    and agent["shared_environment"]
                    and agent["owner_id"] != actor_id
                ):
                    raise OrchestrationAccessDenied(
                        "A private task cannot use another owner's shared environment."
                    )
                step["agent_generation"] = agent["generation"]
            task_id = _id("task")
            plan: dict[str, Any] = {
                "revision": 1,
                "title": title,
                "steps": clean,
                "deadline_at": deadline,
                "visibility": visibility,
            }
            if swarm is not None:
                plan["swarm"] = {
                    **swarm,
                    "agents": [[s["agent_id"], s["agent_generation"]] for s in clean],
                }
            plan_hash = digest(plan)
            self.db.execute(
                """INSERT INTO orchestration_tasks
                   (id,actor_id,request_id,request_hash,title,visibility,plan_hash,plan,authorization,
                    state,deadline_at,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,'planned',?,?,?)""",
                (
                    task_id,
                    actor_id,
                    request_id,
                    request_hash,
                    title,
                    visibility,
                    plan_hash,
                    canonical(plan),
                    canonical(snapshot),
                    deadline,
                    now,
                    now,
                ),
            )
            for position, step in enumerate(clean):
                self.db.execute(
                    """INSERT INTO orchestration_steps
                       (task_id,id,position,agent_id,agent_generation,prompt,acceptance,depends_on,required,state)
                       VALUES (?,?,?,?,?,?,?,?,?,'planned')""",
                    (
                        task_id,
                        step["id"],
                        position,
                        step["agent_id"],
                        step["agent_generation"],
                        step["prompt"],
                        step["acceptance"],
                        canonical(step["depends_on"]),
                        int(step["required"]),
                    ),
                )
            created: dict[str, Any] = {"revision": 1, "plan_hash": plan_hash}
            if swarm is not None:
                # The short creation event lets the board restore seat identities without
                # parsing every plan's instructions. The immutable plan binds their hash.
                # 从创建事件还原精简席位，无需解析整批计划正文。席位纳入不可变计划的校验值。
                created["swarm"] = plan["swarm"]
            self._event(task_id, "task.created", created)
            return self._view_task(self._task(task_id), actor_id=actor_id)

    def _require_plan(self, task: sqlite3.Row, revision: int, plan_hash: str) -> None:
        if (
            type(revision) is not int
            or revision != task["revision"]
            or plan_hash != task["plan_hash"]
        ):
            raise OrchestrationConflict("The plan revision or hash is stale.")

    def approve_task(
        self, task_id: str, actor_id: str, *, revision: int, plan_hash: str
    ) -> dict[str, Any]:
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            self._require_task_access(task, actor_id, write=True)
            self._require_plan(task, revision, plan_hash)
            if not self._task_authorized(task):
                raise OrchestrationConflict("A plan authorization changed; create a new plan.")
            if task["approved_at"] is not None:
                return self._view_task(task, actor_id=actor_id)
            if task["state"] != "planned" or task["deadline_at"] <= self.clock.now():
                raise OrchestrationConflict("This plan can no longer be approved.")
            self.db.execute(
                """UPDATE orchestration_tasks SET state='queued',approved_by=?,approver_authorization=?,
                   approved_at=?,updated_at=? WHERE id=?""",
                (
                    actor_id,
                    canonical(self._snapshot(actor_id)),
                    self.clock.now(),
                    self.clock.now(),
                    task_id,
                ),
            )
            self.db.execute(
                "UPDATE orchestration_steps SET state='queued' WHERE task_id=?", (task_id,)
            )
            self._event(
                task_id,
                "task.approved",
                {"actor_id": actor_id, "revision": revision, "plan_hash": plan_hash},
            )
            return self._view_task(self._task(task_id), actor_id=actor_id)

    def get_task(self, task_id: str, actor_id: str, *, summary: bool = False) -> dict[str, Any]:
        with self.db.tx():
            self._reconcile_locked()
            task = self.db.one(f"{_TASK_HEADERS} WHERE t.id=?", (task_id,))
            if task is None:
                raise OrchestrationNotFound("Task not found.")
            self._require_task_access(task, actor_id)
            return self._view_tasks([task], actor_id, summary=summary)[0]

    def list_tasks(
        self, actor_id: str, *, limit: int | None = None, summary: bool = False
    ) -> list[dict[str, Any]]:
        return self._list_tasks(actor_id, limit=limit, summary=summary, inbox=False)

    def inbox_tasks(self, actor_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        """Unarchived tasks, prioritizing the viewer's own decisions before recent activity."""
        if type(limit) is not int or not 1 <= limit <= 20:
            raise OrchestrationError("The inbox limit must be between 1 and 20.")
        return self._list_tasks(actor_id, limit=limit, summary=False, inbox=True)

    def _list_tasks(
        self, actor_id: str, *, limit: int | None, summary: bool, inbox: bool
    ) -> list[dict[str, Any]]:
        """Apply a caller's limit after visibility checks, before reading any step payloads."""
        if limit is not None and (type(limit) is not int or limit < 1):
            raise OrchestrationError("A positive task limit is required.")
        with self.db.tx():
            self._reconcile_locked()
            snapshot = self._snapshot(actor_id, write=False)
            order = "ORDER BY t.created_at DESC,t.id"
            params: dict[str, Any] = {"actor": actor_id}
            if inbox:
                order = _INBOX_ORDER
                params.update(owner=self.space_owner_id, now=self.clock.now(), writer=actor_id)
                try:
                    self._snapshot(actor_id)
                except OrchestrationAccessDenied:
                    params["writer"] = None
            visible = []
            for row in self.db.execute(
                f"{_TASK_HEADERS} WHERE (t.actor_id=:actor OR t.visibility='space') {order}",
                params,
            ):
                try:
                    self._require_task_access(row, actor_id, snapshot=snapshot)
                except (OrchestrationAccessDenied, OrchestrationNotFound):
                    continue
                visible.append(row)
                if len(visible) == limit:
                    break
            return self._view_tasks(visible, actor_id, summary=summary)

    def _question_view(self, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["id"] = result.pop("worker_question_id", None) or result["id"]
        result["choices"] = loads(row["choices"], [])
        return result

    def _view_task(self, task: sqlite3.Row, *, actor_id: str) -> dict[str, Any]:
        return self._view_tasks([task], actor_id)[0]

    def _view_tasks(
        self, tasks: Sequence[sqlite3.Row], actor_id: str, *, summary: bool = False
    ) -> list[dict[str, Any]]:
        """Load only visible tasks and their current attempts, in one consistent snapshot.

        在同一事务里批量加载已获准查看的任务和它们当前的尝试。
        """
        if not tasks:
            return []
        try:
            write_snapshot = self._snapshot(actor_id)
        except OrchestrationAccessDenied:
            write_snapshot = None
        views: dict[str, dict[str, Any]] = {}
        for task in tasks:
            view = {key: task[key] for key in _TASK_FIELDS}
            view.update(space_id=self.space_id, steps=[], questions=[], wakes=[], can_manage=False)
            if write_snapshot is not None:
                try:
                    self._require_task_access(task, actor_id, write=True, snapshot=write_snapshot)
                    view["can_manage"] = True
                except (OrchestrationAccessDenied, OrchestrationNotFound):
                    pass
            views[task["id"]] = view
            if task["swarm"] is not None:
                view["swarm"] = loads(task["swarm"], {}) if isinstance(task["swarm"], str) else {}
        authorized = self._authorized_task_ids(
            (
                row
                for row in tasks
                if views[row["id"]]["can_manage"] and row["state"] not in TASK_TERMINAL
            ),
        )
        stats: ReceiptStats | None = {} if summary else None
        for ids, marks in _id_batches(views):
            self._load_details(
                views, ids, marks, actor_id if write_snapshot is not None else None, stats
            )
        if summary:
            active = {
                step["attempt"]["id"]: step
                for view in views.values()
                for step in view["steps"]
                if step["attempt"] and step["attempt"]["state"] in ACTIVE_ATTEMPTS
            }
            for attempt_id, text in self.latest_progress(active).items():
                active[attempt_id]["progress_text"] = text
        now = self.clock.now()
        for task_id, view in views.items():
            project_delivery(view, authorized=task_id in authorized, now=now, stats=stats)
            if summary:
                del view["stop_reason"]
        return list(views.values())

    def _load_details(
        self,
        views: dict[str, dict[str, Any]],
        ids: tuple[str, ...],
        marks: str,
        writer: str | None,
        stats: ReceiptStats | None,
    ) -> None:
        # Iterate inside the caller's transaction. Avoid keeping a second
        # copy of every result and prompt while assembling the response.
        # 在调用方的事务内逐行读取，避免组装响应时保留整批正文的第二份副本。
        summary = stats is not None
        attempts = {}
        attempt_fields = _ATTEMPT_SUMMARY if summary else _ATTEMPT_FIELDS
        result = _RECEIPT_SUMMARY if summary else "a.result"
        for row in self.db.execute(
            f"""SELECT a.id,{result},a.result_eligible,a.{",a.".join(attempt_fields)}
                    FROM orchestration_steps s
                    JOIN orchestration_attempts a ON a.id=s.current_attempt
                      AND a.task_id=s.task_id AND a.step_id=s.id AND a.agent_id=s.agent_id
                      AND a.generation=s.generation AND a.agent_generation=s.agent_generation
                    WHERE s.task_id IN ({marks})""",
            ids,
        ):
            if stats is not None and row["has_result"]:
                stats[row["id"]] = (row["outcome"], row["artifact_count"] or 0)
            attempts[row["task_id"], row["step_id"]] = self._view_attempt(row, summary=summary)
        owned: set[str] = set()
        step_fields = _STEP_SUMMARY if summary else _STEP_FIELDS
        for step in self.db.execute(
            f"""SELECT s.task_id,s.required,s.depends_on,s.{",s.".join(step_fields)},
                       a.name AS agent_name, a.kind AS agent_kind,
                       a.owner_id AS agent_owner_id, a.shared_environment,
                       CASE WHEN s.agent_generation=a.generation THEN a.wake_mode END AS agent_wake_mode,
                       CASE WHEN s.id='synthesis' AND s.state='queued' THEN
                           s.agent_id IN (SELECT agent_id FROM orchestration_attempts
                             WHERE state IN ('claimed','running','waiting_input','uncertain'))
                       END AS synthesis_busy
                FROM orchestration_steps s JOIN orchestration_agents a ON a.id=s.agent_id
                WHERE s.task_id IN ({marks}) ORDER BY s.task_id,s.position""",
            ids,
        ):
            if step["synthesis_busy"] and "swarm" in views[step["task_id"]]:
                views[step["task_id"]]["_synthesis_busy"] = True
            view = {
                key: step[key]
                for key in (
                    *step_fields,
                    "agent_name",
                    "agent_kind",
                    "agent_owner_id",
                    "agent_wake_mode",
                )
            }
            view["required"] = bool(step["required"])
            view["shared_environment"] = bool(step["shared_environment"])
            deps = _saved_dependencies(step)
            if deps is None and "swarm" in views[step["task_id"]]:
                views[step["task_id"]]["swarm"] = {}
            view["depends_on"] = deps or []
            if writer == step["agent_owner_id"]:
                owned.add(step["agent_id"])
            attempt = attempts.get((step["task_id"], step["id"]))
            view["attempt"] = attempt
            view["can_record_stop"] = bool(
                step["agent_id"] in owned
                and attempt
                and step["state"] == attempt["state"] == "accepted"
                and attempt["stopped_at"] is None
            )
            view["can_confirm_stopped"] = bool(
                step["agent_id"] in owned
                and attempt
                and (
                    attempt["state"] in {"uncertain", "revoked"}
                    or (
                        attempt["desired_state"] == "cancel" and attempt["state"] in ACTIVE_ATTEMPTS
                    )
                )
            )
            views[step["task_id"]]["steps"].append(view)
        questions = _QUESTION_SUMMARY if summary else "*"
        for row in self.db.execute(
            f"""SELECT {questions} FROM orchestration_questions WHERE task_id IN ({marks})
                ORDER BY task_id,created_at,id""",
            ids,
        ):
            views[row["task_id"]]["questions"].append(
                dict(row) if summary else self._question_view(row)
            )
        wakes = _WAKE_SUMMARY if summary else "*"
        for row in self.db.execute(
            f"""SELECT {wakes} FROM orchestration_wakes WHERE task_id IN ({marks})
                ORDER BY task_id,reserved_at,id""",
            ids,
        ):
            wake = self._view_wake(row)
            if summary and wake["detail"] not in WAKE_CODES:
                wake["detail"] = None
            wake["can_confirm_stopped"] = (
                row["state"] in {"sent", "uncertain"}
                and row["claimed_at"] is None
                and row["agent_id"] in owned
            )
            views[row["task_id"]]["wakes"].append(wake)

    # ---- single-admission claims, renewable leases and worker receipts ----------------
    # ---- 单次接纳的领取、可续期的租约和 worker 的回执 ----
    def _view_attempt(
        self,
        attempt: sqlite3.Row,
        *,
        worker: bool = False,
        payload: bool = False,
        summary: bool = False,
    ) -> dict[str, Any]:
        fields = _ATTEMPT_SUMMARY if summary else _ATTEMPT_FIELDS
        result = {key: attempt[key] for key in fields}
        result["attempt_id"] = attempt["id"]
        result["id"] = attempt["id"]
        if not summary:
            result["result"] = loads(attempt["result"])
        result["result_eligible"] = bool(attempt["result_eligible"])
        result["desired_cancel"] = attempt["desired_state"] == "cancel"
        if worker:
            result["lease_token"] = attempt["lease_token"]
            task = self._task(attempt["task_id"])
            current = self._task_authorized(task) and task["state"] != "revoked"
            result["questions"] = (
                []
                if not current
                else [
                    self._question_view(row)
                    for row in self.db.query(
                        f"{_WORKER_QUESTIONS} WHERE q.attempt_id=? ORDER BY q.created_at,q.id",
                        (attempt["id"],),
                    )
                ]
            )
            if payload and current:
                step = self._step(attempt["task_id"], attempt["step_id"])
                dependencies = self._accepted_inputs(step, task)
                agent = self._agent(attempt["agent_id"])
                result["payload"] = {
                    "prompt": step["prompt"],
                    "acceptance": step["acceptance"],
                    "requester_id": task["actor_id"],
                    "agent_owner_id": agent["owner_id"],
                    "shared_environment": bool(agent["shared_environment"]),
                    "visibility": task["visibility"],
                    "dependencies": dependencies,
                    "plan_hash": task["plan_hash"],
                    "revision": task["revision"],
                    "deadline_at": task["deadline_at"],
                    "space_id": self.space_id,
                }
        return result

    def _accepted_inputs(self, step: sqlite3.Row, task: sqlite3.Row) -> list[dict[str, Any]]:
        ids = _saved_dependencies(step)
        if ids == []:
            return []
        if ids is None:
            raise OrchestrationConflict("Invalid dependencies.")
        receipts = self.db.query(
            f"""SELECT p.id,r.result FROM orchestration_steps s
                JOIN orchestration_tasks t ON t.id=s.task_id CROSS JOIN {_DEPENDENCIES}
                WHERE s.task_id=? AND s.id=? ORDER BY d.key""",
            (task["id"], step["id"]),
        )
        if [r["id"] for r in receipts] != ids:
            raise OrchestrationConflict("A dependency is no longer accepted.")
        inputs = []
        for receipt in receipts:
            accepted = loads(receipt["result"])
            if not accepted:
                raise OrchestrationConflict("A dependency is no longer accepted.")
            inputs.append(
                {
                    "step_id": receipt["id"],
                    "text": accepted.get("text", ""),
                    "artifacts": accepted.get("artifacts", []),
                }
            )
        return inputs

    def _worker_attempt(
        self,
        attempt_id: str,
        agent_id: str,
        *,
        generation: int | None = None,
        lease_token: str | None = None,
        require_lease: bool = False,
    ) -> sqlite3.Row:
        if require_lease and (
            type(generation) is not int or not isinstance(lease_token, str) or not lease_token
        ):
            raise OrchestrationConflict("Current generation and lease token are required.")
        attempt = self.db.one(
            "SELECT * FROM orchestration_attempts WHERE id=? AND agent_id=?", (attempt_id, agent_id)
        )
        if attempt is None:
            raise OrchestrationNotFound("Attempt not found.")
        agent = self._agent(agent_id)
        if not self._agent_current(agent):
            raise OrchestrationAccessDenied("Agent authorization was revoked.")
        step = self._step(attempt["task_id"], attempt["step_id"])
        if agent["generation"] != attempt["agent_generation"] or (
            step["current_attempt"] != attempt_id or step["generation"] != attempt["generation"]
        ):
            raise OrchestrationConflict("The attempt was fenced by a newer authorization.")
        if generation is not None and (
            type(generation) is not int or generation != attempt["generation"]
        ):
            raise OrchestrationConflict("Stale attempt generation.")
        if lease_token is not None and (
            not isinstance(lease_token, str)
            or not hmac.compare_digest(lease_token.encode(), attempt["lease_token"].encode())
        ):
            raise OrchestrationConflict("Stale attempt lease.")
        return attempt

    def _require_live(self, attempt: sqlite3.Row) -> sqlite3.Row:
        task = self._task(attempt["task_id"])
        if not self._task_authorized(task):
            raise OrchestrationConflict("Task authorization changed.")
        if (
            attempt["state"] not in ACTIVE_ATTEMPTS
            or attempt["lease_expires_at"] <= self.clock.now()
        ):
            raise OrchestrationConflict("The lease is no longer live; execution must not restart.")
        if task["desired_state"] == "cancel" or task["deadline_at"] <= self.clock.now():
            raise OrchestrationConflict("Cancellation was requested.")
        return task

    def _ready_steps(
        self, agent_id: str, task_id: str | None = None, *, for_wake: bool = False
    ) -> list[sqlite3.Row]:
        return self.db.query(
            f"""SELECT s.task_id,s.id,s.generation {_READY}
                AND s.agent_id=:agent AND (:task IS NULL OR s.task_id=:task)
                {_NOT_WOKEN if for_wake else ""} {_READY_ORDER}""",
            {"now": self.clock.now(), "agent": agent_id, "task": task_id},
        )

    def claim(
        self,
        agent_id: str,
        worker_id: str,
        *,
        task_id: str | None = None,
        lease_seconds: float = 300,
    ) -> dict[str, Any]:
        """worker_id is a durable *claim nonce*, reused only to recover that admission.

        This gives one admitted attempt, not exactly-once external execution. The worker
        must durably record the attempt before starting a provider and reuse that receipt.

        worker_id 是一个持久的*领取随机数*，只用来恢复那次接纳。

        这给出的是一次被接纳的尝试，而不是恰好一次的外部执行。worker 必须在启动服务商之前，先持久地
        记下这次尝试，并复用那份回执。
        """
        worker_id = identifier(worker_id, "worker claim nonce")
        lease = duration(lease_seconds)
        with self.db.tx():
            self._reconcile_locked()
            agent = self._agent(agent_id)
            if not self._agent_current(agent):
                raise OrchestrationAccessDenied("Agent authorization was revoked.")
            existing = self.db.one(
                "SELECT * FROM orchestration_attempts WHERE agent_id=? AND worker_id=?",
                (agent_id, worker_id),
            )
            if existing is not None:
                existing = self._worker_attempt(existing["id"], agent_id)
                if task_id is not None and task_id != existing["task_id"]:
                    raise OrchestrationConflict("Claim nonce already belongs to another task.")
                return {"attempt": self._view_attempt(existing, worker=True, payload=True)}
            # One unresolved execution per identity; an expired worker may still be running.
            # 每个身份只有一个未了结的执行；一个过期的 worker 可能仍在运行。
            if self.db.scalar(
                """SELECT count(*) FROM orchestration_attempts WHERE agent_id=?
                   AND state IN ('claimed','running','waiting_input','uncertain')""",
                (agent_id,),
            ):
                return {"attempt": None}
            for step in self._ready_steps(agent_id, task_id):
                task = self._task(step["task_id"])
                if not self._task_authorized(task):
                    self._invalidate_task(task, "authorization_changed")
                    continue
                now = self.clock.now()
                if now >= task["deadline_at"]:
                    continue
                attempt_id = _id("attempt")
                # A claim ID, not a standalone credential. The separately hashed bearer
                # credential and current agent/task generations authorize every use.
                # 一个领取 ID，不是独立的凭据。单独哈希存放的 bearer 凭据，加上当前 agent 和任务的各
                # 代，才为每一次使用授权。
                claim_id = secrets.token_hex(24)
                generation = step["generation"] + 1
                self.db.execute(
                    """INSERT INTO orchestration_attempts
                       (id,task_id,step_id,agent_id,agent_generation,worker_id,generation,lease_token,
                        lease_expires_at,state,claimed_at,last_seen_at)
                       VALUES (?,?,?,?,?,?,?,?,?,'claimed',?,?)""",
                    (
                        attempt_id,
                        task["id"],
                        step["id"],
                        agent_id,
                        agent["generation"],
                        worker_id,
                        generation,
                        claim_id,
                        min(now + lease, task["deadline_at"]),
                        now,
                        now,
                    ),
                )
                self.db.execute(
                    """UPDATE orchestration_steps SET state='claimed',generation=?,current_attempt=?
                       WHERE task_id=? AND id=? AND state='queued'""",
                    (generation, attempt_id, task["id"], step["id"]),
                )
                self._event(
                    task["id"],
                    "attempt.claimed",
                    {"generation": generation},
                    step_id=step["id"],
                    attempt_id=attempt_id,
                )
                self.db.execute(
                    """UPDATE orchestration_wakes SET claimed_at=?,attempt_id=?
                       WHERE agent_id=? AND task_id=? AND agent_generation=? AND claimed_at IS NULL""",
                    (now, attempt_id, agent_id, task["id"], agent["generation"]),
                )
                self._refresh_task(task["id"])
                attempt = self.db.row(
                    "SELECT * FROM orchestration_attempts WHERE id=?", (attempt_id,)
                )
                return {"attempt": self._view_attempt(attempt, worker=True, payload=True)}
        return {"attempt": None}

    def attempt_status(self, attempt_id: str, agent_id: str) -> dict[str, Any]:
        self.reconcile()
        return self._view_attempt(self._worker_attempt(attempt_id, agent_id), worker=True)

    def stop_receipt(self, attempt_id: str, agent_id: str) -> dict[str, Any]:
        """Let the same resource reconcile local locks after credential rotation.

        Current worker authentication is still required by the transport. This
        deliberately bypasses attempt-generation fencing only for the minimal
        stop attestation, never for payloads, results, questions or lease tokens.

        在凭据轮换之后，让同一个资源对本地的锁做对账。

        传输层仍然要求当前 worker 的认证。这里有意只为最小的停止证明绕过尝试代的隔离，绝不用于负载、
        结果、问题或租约 token。
        """
        agent = self._agent(agent_id)
        if not self._agent_current(agent):
            raise OrchestrationAccessDenied("Agent authorization was revoked.")
        attempt = self.db.one(
            "SELECT id,state,generation,agent_generation,stopped_by,stopped_at "
            "FROM orchestration_attempts WHERE id=? AND agent_id=?",
            (attempt_id, agent_id),
        )
        if attempt is None:
            raise OrchestrationNotFound("Attempt not found.")
        return {
            "attempt_id": attempt["id"],
            **{
                key: attempt[key]
                for key in ("state", "generation", "agent_generation", "stopped_by", "stopped_at")
            },
        }

    def heartbeat(
        self,
        attempt_id: str,
        agent_id: str,
        *,
        generation: int,
        lease_token: str,
        lease_seconds: float = 300,
        state: str = "running",
    ) -> dict[str, Any]:
        lease = duration(lease_seconds)
        if not isinstance(state, str) or state not in ACTIVE_ATTEMPTS:
            raise OrchestrationError("Invalid heartbeat state.")
        self.reconcile()
        with self.db.tx():
            attempt = self._worker_attempt(
                attempt_id,
                agent_id,
                generation=generation,
                lease_token=lease_token,
                require_lease=True,
            )
            # A worker must still be able to discover cancellation through its old live run.
            # worker 仍然必须能通过它旧的实时运行发现取消。
            if attempt["desired_state"] == "cancel":
                return self._view_attempt(attempt, worker=True)
            task = self._require_live(attempt)
            if state == "claimed" and attempt["state"] != "claimed":
                raise OrchestrationConflict("An attempt cannot return to its claimed state.")
            if state == "running" and self.db.scalar(
                "SELECT count(*) FROM orchestration_questions WHERE attempt_id=? AND state='open'",
                (attempt_id,),
            ):
                state = "waiting_input"
            now = self.clock.now()
            self.db.execute(
                "UPDATE orchestration_attempts SET state=?,lease_expires_at=?,last_seen_at=? WHERE id=?",
                (state, min(now + lease, task["deadline_at"]), now, attempt_id),
            )
            self.db.execute(
                "UPDATE orchestration_steps SET state=? WHERE task_id=? AND id=?",
                (state, task["id"], attempt["step_id"]),
            )
            self.db.execute(
                "UPDATE orchestration_agents SET last_seen_at=?,availability='online' WHERE id=?",
                (now, agent_id),
            )
            if state != attempt["state"]:
                self._event(
                    task["id"],
                    "attempt." + state,
                    step_id=attempt["step_id"],
                    attempt_id=attempt_id,
                )
            self._refresh_task(task["id"])
            return self._view_attempt(self._worker_attempt(attempt_id, agent_id), worker=True)

    def report_event(
        self,
        attempt_id: str,
        agent_id: str,
        *,
        generation: int,
        lease_token: str,
        sequence: int,
        event_type: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        identifier(event_type, "event type")
        if type(sequence) is not int or sequence < 1:
            raise OrchestrationError("Event sequence must be a positive integer.")
        clean = event_data(data)
        event_hash = digest({"event_type": event_type, "data": clean})
        self.reconcile()
        with self.db.tx():
            attempt = self._worker_attempt(
                attempt_id,
                agent_id,
                generation=generation,
                lease_token=lease_token,
                require_lease=True,
            )
            previous = self.db.one(
                "SELECT event_hash FROM orchestration_events WHERE attempt_id=? AND worker_sequence=?",
                (attempt_id, sequence),
            )
            if previous is not None:
                if previous["event_hash"] != event_hash:
                    raise OrchestrationConflict("Event sequence already has different content.")
                return self._view_attempt(attempt, worker=True)
            self._require_live(attempt)
            if sequence != attempt["last_sequence"] + 1:
                raise OrchestrationConflict("Events must arrive in contiguous sequence order.")
            self._event(
                attempt["task_id"],
                "worker." + event_type,
                clean,
                step_id=attempt["step_id"],
                attempt_id=attempt_id,
                sequence=sequence,
                event_hash=event_hash,
            )
            self.db.execute(
                "UPDATE orchestration_attempts SET last_sequence=? WHERE id=?",
                (sequence, attempt_id),
            )
            return self._view_attempt(self._worker_attempt(attempt_id, agent_id), worker=True)

    def report_result(
        self,
        attempt_id: str,
        agent_id: str,
        *,
        generation: int,
        lease_token: str,
        text: str,
        artifacts: list[dict[str, Any]] | None = None,
        outcome: str = "succeeded",
    ) -> dict[str, Any]:
        text = bounded_text(text, "result text", MAX_RESULT_CHARS, empty=True)
        clean = artifact_metadata([] if artifacts is None else artifacts)
        if not isinstance(outcome, str) or outcome not in {"succeeded", "failed", "cancelled"}:
            raise OrchestrationError("Invalid result outcome.")
        if outcome == "succeeded" and not text.strip() and not clean:
            raise OrchestrationError("A successful result needs text or an artifact.")
        result = {"text": text, "artifacts": clean, "outcome": outcome}
        result_hash = digest(result)
        self.reconcile()
        with self.db.tx():
            attempt = self._worker_attempt(
                attempt_id,
                agent_id,
                generation=generation,
                lease_token=lease_token,
                require_lease=True,
            )
            task = self._task(attempt["task_id"])
            if not self._task_authorized(task):
                raise OrchestrationConflict(
                    "Task authorization changed; this receipt cannot publish a result."
                )
            if attempt["result_hash"] is not None:
                if attempt["result_hash"] != result_hash:
                    raise OrchestrationConflict("This attempt already reported a different result.")
                return self._view_attempt(attempt, worker=True)
            if attempt["state"] not in ACTIVE_ATTEMPTS | {"uncertain"}:
                raise OrchestrationConflict("This attempt can no longer report a result.")
            now = self.clock.now()
            eligible = (
                attempt["state"] in ACTIVE_ATTEMPTS
                and attempt["lease_expires_at"] > now
                and task["deadline_at"] > now
                and task["desired_state"] == "run"
            )
            # A late report is evidence, not permission to publish or release dependencies.
            # 迟到的报告只是证据，不等于允许发布或放行依赖。
            if outcome == "cancelled":
                state = "cancelled"
                eligible = False
            else:
                state = "result_reported" if eligible else "uncertain"
            self.db.execute(
                """UPDATE orchestration_attempts SET state=?,result=?,result_hash=?,result_received_at=?,
                   result_eligible=?,finished_at=?,last_seen_at=? WHERE id=?""",
                (state, canonical(result), result_hash, now, int(eligible), now, now, attempt_id),
            )
            self.db.execute(
                "UPDATE orchestration_steps SET state=? WHERE task_id=? AND id=?",
                (state, task["id"], attempt["step_id"]),
            )
            self.db.execute(
                "UPDATE orchestration_questions SET state='closed' WHERE attempt_id=? AND state='open'",
                (attempt_id,),
            )
            self._event(
                task["id"],
                "attempt." + state,
                {"outcome": outcome, "eligible": eligible},
                step_id=attempt["step_id"],
                attempt_id=attempt_id,
            )
            self._refresh_task(task["id"])
            return self._view_attempt(self._worker_attempt(attempt_id, agent_id), worker=True)

    def ask_question(
        self,
        attempt_id: str,
        agent_id: str,
        *,
        generation: int,
        lease_token: str,
        question_id: str,
        text: str,
        choices: list[str] | None = None,
    ) -> dict[str, Any]:
        question_id = identifier(question_id, "question ID")
        text = bounded_text(text, "question", 8_000)
        options = [] if choices is None else choices
        if not isinstance(options, list) or len(options) > 16:
            raise OrchestrationError("Invalid question choices.")
        options = [bounded_text(option, "question choice", 300) for option in options]
        if len(set(options)) != len(options):
            raise OrchestrationError("Question choices must be distinct.")
        self.reconcile()
        with self.db.tx():
            attempt = self._worker_attempt(
                attempt_id,
                agent_id,
                generation=generation,
                lease_token=lease_token,
                require_lease=True,
            )
            worker_question_id = question_id
            select = f"{_WORKER_QUESTIONS} WHERE q.task_id=? AND q.id=?"
            existing = self.db.one(select, (attempt["task_id"], question_id))
            if (
                existing is not None
                and (existing["attempt_id"] != attempt_id or existing["worker_question_id"])
                and self._task(attempt["task_id"])["swarm"] is not None
            ):
                question_id = "swq_" + digest([attempt_id, worker_question_id])
                existing = self.db.one(select, (attempt["task_id"], question_id))
            if existing is not None:
                if (
                    existing["attempt_id"] != attempt_id
                    or (existing["worker_question_id"] or existing["id"]) != worker_question_id
                    or existing["text"] != text
                    or loads(existing["choices"], []) != options
                ):
                    raise OrchestrationConflict("Question ID already has different content.")
                return self._view_attempt(attempt, worker=True)
            self._require_live(attempt)
            if (
                self.db.scalar(
                    "SELECT count(*) FROM orchestration_questions WHERE attempt_id=?", (attempt_id,)
                )
                >= 32
            ):
                raise OrchestrationError("The question limit for this attempt was reached.")
            self.db.execute(
                """INSERT INTO orchestration_questions (task_id,id,step_id,attempt_id,text,choices,created_at)
                   VALUES (?,?,?,?,?,?,?)""",
                (
                    attempt["task_id"],
                    question_id,
                    attempt["step_id"],
                    attempt_id,
                    text,
                    canonical(options),
                    self.clock.now(),
                ),
            )
            self.db.execute(
                "UPDATE orchestration_attempts SET state='waiting_input' WHERE id=?", (attempt_id,)
            )
            self.db.execute(
                "UPDATE orchestration_steps SET state='waiting_input' WHERE task_id=? AND id=?",
                (attempt["task_id"], attempt["step_id"]),
            )
            data = {"question_id": question_id}
            if question_id != worker_question_id:
                data["worker_question_id"] = worker_question_id
            self._event(
                attempt["task_id"],
                "question.asked",
                data,
                step_id=attempt["step_id"],
                attempt_id=attempt_id,
            )
            self._refresh_task(attempt["task_id"])
            return self._view_attempt(self._worker_attempt(attempt_id, agent_id), worker=True)

    def answer_question(
        self, task_id: str, question_id: str, actor_id: str, *, answer: str
    ) -> dict[str, Any]:
        answer = bounded_text(answer, "answer", 8_000)
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            self._require_task_access(task, actor_id, write=True)
            row = self.db.one(
                "SELECT * FROM orchestration_questions WHERE task_id=? AND id=?",
                (task_id, question_id),
            )
            if row is None:
                raise OrchestrationNotFound("Question not found.")
            if row["state"] == "answered":
                if row["answer"] != answer:
                    raise OrchestrationConflict("This question already has another answer.")
                return self._view_task(task, actor_id=actor_id)
            if row["state"] != "open":
                raise OrchestrationConflict("This question is no longer open.")
            attempt = self._current_attempt(self._step(task_id, row["step_id"]), row["attempt_id"])
            self._require_live(attempt)
            options = loads(row["choices"], [])
            if options and answer not in options:
                raise OrchestrationError("Choose one of the question's offered answers.")
            self.db.execute(
                "UPDATE orchestration_questions SET state='answered',answer=?,answered_by=?,answered_at=? WHERE task_id=? AND id=?",
                (answer, actor_id, self.clock.now(), task_id, question_id),
            )
            self._event(
                task_id,
                "question.answered",
                {"question_id": question_id},
                step_id=row["step_id"],
                attempt_id=row["attempt_id"],
            )
            return self._view_task(self._task(task_id), actor_id=actor_id)

    # ---- acceptance, cancellation and durable recovery --------------------------------
    # ---- 验收、取消和持久的恢复 ----
    def _require_reviewable(
        self, task: sqlite3.Row, step: sqlite3.Row, attempt: sqlite3.Row
    ) -> None:
        if (
            not self._task_authorized(task)
            or task["desired_state"] != "run"
            or task["state"] in TASK_TERMINAL
            or task["deadline_at"] <= self.clock.now()
        ):
            raise OrchestrationConflict("This task is no longer authorized for acceptance.")
        received = attempt["result_received_at"]
        if (
            step["state"] != "result_reported"
            or attempt["state"] != "result_reported"
            or not attempt["result_eligible"]
            or (
                received is not None
                and received >= min(task["deadline_at"], attempt["lease_expires_at"])
            )
        ):
            raise OrchestrationConflict("Only a current, timely reported result can be accepted.")

    def accept_result(
        self,
        task_id: str,
        step_id: str,
        actor_id: str,
        *,
        attempt_id: str,
        revision: int,
        plan_hash: str,
    ) -> dict[str, Any]:
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            self._require_task_access(task, actor_id, write=True)
            self._require_plan(task, revision, plan_hash)
            step = self._step(task_id, step_id)
            attempt = self._current_attempt(step, attempt_id)
            if step["state"] == "accepted":
                return self._view_task(task, actor_id=actor_id)
            self._require_reviewable(task, step, attempt)
            if loads(attempt["result"], {}).get("outcome") != "succeeded":
                raise OrchestrationConflict(
                    "A failed or cancelled execution cannot be accepted as successful."
                )
            now = self.clock.now()
            self.db.execute(
                "UPDATE orchestration_steps SET state='accepted',accepted_by=?,accepted_at=? WHERE task_id=? AND id=?",
                (actor_id, now, task_id, step_id),
            )
            self.db.execute(
                "UPDATE orchestration_attempts SET state='accepted' WHERE id=?", (attempt_id,)
            )
            self._event(
                task_id,
                "result.accepted",
                {"actor_id": actor_id, "revision": revision, "plan_hash": plan_hash},
                step_id=step_id,
                attempt_id=attempt_id,
            )
            self._refresh_task(task_id)
            return self._view_task(self._task(task_id), actor_id=actor_id)

    def reject_result(
        self,
        task_id: str,
        step_id: str,
        actor_id: str,
        *,
        attempt_id: str,
        revision: int,
        plan_hash: str,
        reason: str = "",
    ) -> dict[str, Any]:
        reason = bounded_text(reason, "rejection reason", 4_000, empty=True)
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            self._require_task_access(task, actor_id, write=True)
            self._require_plan(task, revision, plan_hash)
            step = self._step(task_id, step_id)
            attempt = self._current_attempt(step, attempt_id)
            if step["state"] == "rejected":
                if step["rejection_reason"] != reason:
                    raise OrchestrationConflict(
                        "This result was already rejected with another reason."
                    )
                return self._view_task(task, actor_id=actor_id)
            self._require_reviewable(task, step, attempt)
            self.db.execute(
                "UPDATE orchestration_steps SET state='rejected',rejection_reason=? WHERE task_id=? AND id=?",
                (reason, task_id, step_id),
            )
            self.db.execute(
                "UPDATE orchestration_attempts SET state='rejected',result_eligible=0 WHERE id=?",
                (attempt_id,),
            )
            self._event(
                task_id,
                "result.rejected",
                {"actor_id": actor_id, "reason": reason},
                step_id=step_id,
                attempt_id=attempt_id,
            )
            self._refresh_task(task_id)
            return self._view_task(self._task(task_id), actor_id=actor_id)

    def cancel_task(self, task_id: str, actor_id: str) -> dict[str, Any]:
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            self._require_task_access(task, actor_id, write=True)
            if task["state"] in TASK_TERMINAL or task["desired_state"] == "cancel":
                return self._view_task(task, actor_id=actor_id)
            self._stop_unclaimed(task_id, "cancelled")
            self.db.execute(
                "UPDATE orchestration_tasks SET desired_state='cancel',stop_reason='user_cancelled',updated_at=? WHERE id=?",
                (self.clock.now(), task_id),
            )
            self._event(task_id, "task.cancel_requested", {"actor_id": actor_id})
            self._refresh_task(task_id)
            return self._view_task(self._task(task_id), actor_id=actor_id)

    def confirm_stopped(
        self,
        task_id: str,
        step_id: str,
        actor_id: str,
        attempt_id: str,
        note: str,
    ) -> dict[str, Any]:
        """An accountable owner attests external execution stopped; never requeue it.

        由一位负责的主人证明外部执行已经停止；绝不重新排队。
        """
        note = bounded_text(note, "stop confirmation note", 1_000)
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            step = self._step(task_id, step_id)
            self._require_agent_owner(self._agent(step["agent_id"]), actor_id)
            attempt = self._current_attempt(step, attempt_id)
            if attempt["state"] == "stopped" or (
                attempt["state"] == "accepted" and attempt["stopped_at"] is not None
            ):
                if attempt["stop_note"] != note or attempt["stopped_by"] != actor_id:
                    raise OrchestrationConflict(
                        "This attempt already has a different stop confirmation."
                    )
            elif attempt["state"] == "accepted":
                # Accepting a result does not prove the agent's own process has stopped. All we
                # record is the owner saying "I checked, it stopped". The acceptance, the result's
                # eligibility and the work that depends on it stay as they were, even after the
                # agent's token has been rotated.
                # 接受一个结果，并不能证明 agent 自己的进程已经停了。我们记录的，只是主人说“我检查过
                # 了，它停了”。验收、结果是否合格，以及依赖它的工作，都保持原样，即使 agent 的 token
                # 已经轮换过。
                self.db.execute(
                    """UPDATE orchestration_attempts SET stopped_by=?,stopped_at=?,stop_note=?
                       WHERE id=?""",
                    (actor_id, self.clock.now(), note, attempt_id),
                )
                self._event(
                    task_id,
                    "attempt.stop_confirmed",
                    {"actor_id": actor_id, "note": note},
                    step_id=step_id,
                    attempt_id=attempt_id,
                )
            else:
                if attempt["state"] not in {"uncertain", "revoked"} and not (
                    attempt["state"] in ACTIVE_ATTEMPTS and attempt["desired_state"] == "cancel"
                ):
                    raise OrchestrationConflict(
                        "Only an accepted, revoked, uncertain or cancellation-pending attempt needs confirmation."
                    )
                now = self.clock.now()
                # A configuration change marks a result that was already reported as revoked.
                # The owner can still confirm the agent's process has stopped, which frees it.
                # That does not make the result usable again, and it does not change when the
                # result was received.
                # 配置变更，会把一个已经汇报的结果标成已撤销。主人仍然可以确认 agent 的进程已经停了，
                # 这样就释放了它。这不会让结果重新变得可用，也不会改变结果是什么时候收到的。
                finished_at = (
                    attempt["finished_at"]
                    if attempt["state"] == "revoked" and attempt["finished_at"] is not None
                    else now
                )
                self.db.execute(
                    """UPDATE orchestration_attempts SET state='stopped',desired_state='cancel',result_eligible=0,
                       stopped_by=?,stopped_at=?,stop_note=?,finished_at=? WHERE id=?""",
                    (actor_id, now, note, finished_at, attempt_id),
                )
                step_state = (
                    "revoked"
                    if task["state"] == "revoked"
                    else ("cancelled" if task["stop_reason"] == "user_cancelled" else "failed")
                )
                self.db.execute(
                    "UPDATE orchestration_steps SET state=? WHERE task_id=? AND id=?",
                    (step_state, task_id, step_id),
                )
                self._event(
                    task_id,
                    "attempt.stop_confirmed",
                    {"actor_id": actor_id, "note": note},
                    step_id=step_id,
                    attempt_id=attempt_id,
                )
                self._refresh_task(task_id)
            task = self._task(task_id)
            try:
                self._require_task_access(task, actor_id)
            except (OrchestrationAccessDenied, OrchestrationNotFound):
                return {
                    "task_id": task_id,
                    "step_id": step_id,
                    "attempt_id": attempt_id,
                    "state": "accepted" if attempt["state"] == "accepted" else "stopped",
                    "redacted": True,
                }
            return self._view_task(task, actor_id=actor_id)

    def _stop_unclaimed(self, task_id: str, state: str) -> None:
        self._stop_waiting((task_id,), state)

    def _stop_waiting(self, ids: tuple[str, ...], state: str) -> None:
        marks = ",".join("?" for _ in ids)
        self.db.execute(
            f"""UPDATE orchestration_steps SET state=? WHERE task_id IN ({marks})
                AND state IN ('planned','queued','result_reported')""",
            (state, *ids),
        )
        self.db.execute(
            f"""UPDATE orchestration_attempts SET desired_state='cancel',result_eligible=0,
               state=CASE WHEN state='result_reported' THEN ? ELSE state END
               WHERE task_id IN ({marks}) AND state NOT IN ('accepted','rejected','failed','cancelled','revoked')""",
            (state, *ids),
        )
        self.db.execute(
            f"UPDATE orchestration_questions SET state='closed' WHERE task_id IN ({marks}) AND state='open'",
            ids,
        )

    def _invalidate_task(self, task: sqlite3.Row, reason: str) -> None:
        if task["state"] in TASK_TERMINAL:
            return
        self._stop_unclaimed(task["id"], "revoked")
        self.db.execute(
            """UPDATE orchestration_attempts SET state='uncertain',desired_state='cancel',result_eligible=0
               WHERE task_id=? AND state IN ('claimed','running','waiting_input')""",
            (task["id"],),
        )
        self.db.execute(
            "UPDATE orchestration_steps SET state='uncertain' WHERE task_id=? AND state IN ('claimed','running','waiting_input')",
            (task["id"],),
        )
        self.db.execute(
            "UPDATE orchestration_tasks SET state='revoked',desired_state='cancel',stop_reason=?,updated_at=? WHERE id=?",
            (reason, self.clock.now(), task["id"]),
        )
        self._event(task["id"], "task.revoked", {"reason": reason})

    def _fence_agent_tasks(self, agent_id: str, reason: str) -> None:
        for task in self.db.query(
            """SELECT DISTINCT t.* FROM orchestration_tasks t JOIN orchestration_steps s ON s.task_id=t.id
               WHERE s.agent_id=? AND t.state NOT IN ('succeeded','failed','cancelled','expired','revoked')""",
            (agent_id,),
        ):
            self._invalidate_task(task, reason)

    def _uncertain(self, attempt: sqlite3.Row, reason: str) -> None:
        self.db.execute(
            "UPDATE orchestration_attempts SET state='uncertain',desired_state='cancel',result_eligible=0 WHERE id=?",
            (attempt["id"],),
        )
        self.db.execute(
            "UPDATE orchestration_steps SET state='uncertain' WHERE task_id=? AND id=?",
            (attempt["task_id"], attempt["step_id"]),
        )
        self._stop_unclaimed(attempt["task_id"], "cancelled")
        self.db.execute(
            "UPDATE orchestration_tasks SET desired_state='cancel',stop_reason=COALESCE(stop_reason,?) WHERE id=?",
            (reason, attempt["task_id"]),
        )
        self._event(
            attempt["task_id"],
            "attempt.uncertain",
            {"reason": reason},
            step_id=attempt["step_id"],
            attempt_id=attempt["id"],
        )
        self._refresh_task(attempt["task_id"])

    def mark_uncertain(
        self,
        attempt_id: str,
        agent_id: str,
        *,
        generation: int,
        lease_token: str,
        reason: str = "execution_status_unknown",
    ) -> dict[str, Any]:
        reason = bounded_text(reason, "uncertainty reason", 1_000)
        self.reconcile()
        with self.db.tx():
            attempt = self._worker_attempt(
                attempt_id,
                agent_id,
                generation=generation,
                lease_token=lease_token,
                require_lease=True,
            )
            if attempt["state"] in ACTIVE_ATTEMPTS:
                self._uncertain(attempt, reason)
            elif attempt["state"] != "uncertain":
                raise OrchestrationConflict("This attempt already has a settled outcome.")
            return self._view_attempt(self._worker_attempt(attempt_id, agent_id), worker=True)

    def _refresh_task(self, task_id: str) -> None:
        task = self._task(task_id)
        if task["state"] in TASK_TERMINAL:
            return
        rows = self.db.query("SELECT * FROM orchestration_steps WHERE task_id=?", (task_id,))
        # A failed prerequisite permanently blocks descendants in this immutable plan.
        # 一个失败的前置步骤，会永久阻塞这份不可变计划里的所有后代。
        while True:
            states = {row["id"]: row["state"] for row in rows}
            blocked = [
                row
                for row in rows
                if row["state"] in {"planned", "queued"}
                and (
                    (deps := _saved_dependencies(row)) is None
                    or any(
                        states.get(dep, "skipped") in STEP_TERMINAL - {"accepted"} for dep in deps
                    )
                )
            ]
            if not blocked:
                break
            for row in blocked:
                self.db.execute(
                    "UPDATE orchestration_steps SET state='skipped' WHERE task_id=? AND id=?",
                    (task_id, row["id"]),
                )
            rows = self.db.query("SELECT * FROM orchestration_steps WHERE task_id=?", (task_id,))
        states_list = [row["state"] for row in rows]
        required_failure = any(
            row["required"] and row["state"] in STEP_TERMINAL - {"accepted"} for row in rows
        )
        if required_failure and task["desired_state"] != "cancel":
            # Stop other work once an indispensable step has failed; keep live external
            # attempts visible until they acknowledge cancellation or become uncertain.
            # 一个不可或缺的步骤失败之后，停掉其他工作；仍在运行的外部尝试保持可见，直到它们确认取消，
            # 或者变成不确定。
            self._stop_unclaimed(task_id, "skipped")
            self.db.execute(
                "UPDATE orchestration_tasks SET desired_state='cancel',stop_reason='required_step_failed' WHERE id=?",
                (task_id,),
            )
            rows = self.db.query("SELECT * FROM orchestration_steps WHERE task_id=?", (task_id,))
            states_list = [row["state"] for row in rows]
        if "uncertain" in states_list:
            state = "uncertain"
        elif any(s in ACTIVE_ATTEMPTS for s in states_list):
            if task["desired_state"] == "cancel" or required_failure:
                state = "cancelling"
            else:
                state = "waiting_input" if "waiting_input" in states_list else "running"
        elif required_failure:
            if task["stop_reason"] == "user_cancelled":
                state = "cancelled"
            elif task["stop_reason"] == "deadline_elapsed":
                state = "expired"
            else:
                state = "failed"
        elif task["desired_state"] == "cancel":
            state = "cancelled"
        elif all(row["state"] in STEP_TERMINAL for row in rows):
            state = (
                "succeeded"
                if all(row["state"] == "accepted" for row in rows if row["required"])
                else "failed"
            )
        elif "result_reported" in states_list:
            state = "awaiting_acceptance"
        else:
            state = "queued" if task["approved_at"] is not None else "planned"
        if state != task["state"]:
            self.db.execute(
                "UPDATE orchestration_tasks SET state=?,updated_at=? WHERE id=?",
                (state, self.clock.now(), task_id),
            )
            self._event(task_id, "task.state", {"state": state})

    def reconcile(self) -> dict[str, int]:
        """Recover from restarts without converting an unobserved execution into a retry.

        从重启中恢复，但不把一个没被观察到的执行转成重试。
        """
        with self.db.tx():
            return self._reconcile_locked()

    def _reconcile_locked(self) -> dict[str, int]:
        counts = {
            "tasks_revoked": 0,
            "tasks_expired": 0,
            "leases_uncertain": 0,
            "wakes_uncertain": 0,
        }
        now = self.clock.now()
        tasks = self.db.query(
            f"""SELECT id,actor_id,authorization,approved_by,approver_authorization,visibility,
                      state,deadline_at,{_SWARM_COLUMN}
               FROM orchestration_tasks t WHERE state NOT IN ('succeeded','failed','cancelled','expired','revoked')"""
        )
        incomplete: set[str] = set()
        authorized = self._authorized_task_ids(tasks, incomplete=incomplete)
        due = {}
        for task in tasks:
            if task["id"] not in authorized:
                reason = "incomplete_plan" if task["id"] in incomplete else "authorization_changed"
                self._invalidate_task(task, reason)
                counts["tasks_revoked"] += 1
            elif task["deadline_at"] <= now:
                due[task["id"]] = task["state"]
        # Recover in event-time order even after a long pause. A lease capped
        # exactly at the task deadline belongs to the deadline transition.
        # 即使很久没有读取，也先处理更早到期的租约。与任务同时到期的归入执行超时。
        for attempt in self.db.query(
            """SELECT a.id,a.task_id,a.step_id FROM orchestration_attempts a
               JOIN orchestration_tasks t ON t.id=a.task_id
               WHERE a.state IN ('claimed','running','waiting_input')
                 AND a.lease_expires_at<=? AND a.lease_expires_at<t.deadline_at
               ORDER BY a.lease_expires_at,a.id""",
            (now,),
        ):
            self._uncertain(attempt, "lease_expired")
            if attempt["task_id"] in due:
                due[attempt["task_id"]] = "uncertain"
            counts["leases_uncertain"] += 1
        self._expire_due(due, now, counts)
        for wake in self.db.query(
            "SELECT * FROM orchestration_wakes WHERE state='reserved' AND expires_at<=?", (now,)
        ):
            self.db.execute(
                "UPDATE orchestration_wakes SET state='uncertain',detail='dispatch_receipt_timeout',finished_at=? WHERE id=?",
                (now, wake["id"]),
            )
            self._event(
                wake["task_id"],
                "wake.uncertain",
                {"wake_id": wake["id"], "reason": "dispatch_receipt_timeout"},
                step_id=wake["step_id"],
            )
            counts["wakes_uncertain"] += 1
        return counts

    def _expire_due(self, due: dict[str, str], now: float, counts: dict[str, int]) -> None:
        """Expire waiting work in batches. A live attempt still needs its own stop evidence.

        批量关闭等待中的任务。已领取的任务仍须逐次留下停止或待核对的记录。
        """
        for ids, marks in _id_batches(due):
            occupied: dict[str, list[sqlite3.Row]] = {}
            for row in self.db.query(
                f"""SELECT id,task_id,step_id,state FROM orchestration_attempts
                    WHERE task_id IN ({marks}) AND state IN ('claimed','running','waiting_input','uncertain')""",
                ids,
            ):
                occupied.setdefault(row["task_id"], []).append(row)
            waiting = tuple(task_id for task_id in ids if task_id not in occupied)
            if waiting:
                self._expire_waiting(waiting, now)
                counts["tasks_expired"] += len(waiting)
            for task_id, attempts in occupied.items():
                live = [a for a in attempts if a["state"] in ACTIVE_ATTEMPTS]
                if not live and due[task_id] == "uncertain":
                    # An unresolved run must not look newly updated on every page refresh.
                    # 不要让待核对的执行在每次刷新页面时都变成刚刚更新。
                    continue
                self._stop_unclaimed(task_id, "expired")
                for attempt in live:
                    self._uncertain(attempt, "deadline_elapsed")
                    counts["leases_uncertain"] += 1
                self.db.execute(
                    """UPDATE orchestration_tasks SET state='uncertain',desired_state='cancel',
                       stop_reason=COALESCE(stop_reason,'deadline_elapsed'),updated_at=? WHERE id=?""",
                    (now, task_id),
                )
                if due[task_id] != "uncertain":
                    self._event(
                        task_id,
                        "task.deadline_elapsed",
                        {"state": "uncertain", "stage": "execution_timeout"},
                    )
                    counts["tasks_expired"] += 1

    def _expire_waiting(self, ids: tuple[str, ...], now: float) -> None:
        marks = ",".join("?" for _ in ids)
        # Capture the phase before the existing expiry transition erases it.
        # 在原有过期转换覆盖步骤状态前，留下当时所处的环节。
        self.db.execute(
            f"""INSERT INTO orchestration_events (task_id,event_type,data,created_at)
                SELECT t.id,'task.deadline_elapsed',
                       CASE WHEN t.approved_at IS NULL THEN ?
                            WHEN EXISTS (SELECT 1 FROM orchestration_steps s
                                         WHERE s.task_id=t.id AND s.state='result_reported') THEN ?
                            ELSE ? END, ?
                FROM orchestration_tasks t WHERE t.id IN ({marks})""",
            (
                canonical({"state": "expired", "stage": "approval_timeout"}),
                canonical({"state": "expired", "stage": "acceptance_timeout"}),
                canonical({"state": "expired", "stage": "claim_timeout"}),
                now,
                *ids,
            ),
        )
        self._stop_waiting(ids, "expired")
        self.db.execute(
            f"""UPDATE orchestration_tasks SET state='expired',desired_state='cancel',
                stop_reason=COALESCE(stop_reason,'deadline_elapsed'),updated_at=? WHERE id IN ({marks})""",
            (now, *ids),
        )

    # ---- wake intent is committed before HTTP; a lost reply is never a retry signal ----
    # ---- 唤醒的意图在 HTTP 之前就提交了；丢了的回复，绝不是重试的信号 ----
    def _view_wake(self, row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result["wake_id"] = row["id"]
        return result

    def _unclaimed_wake(self, agent: sqlite3.Row) -> bool:
        return (
            self.db.one(
                """SELECT id FROM orchestration_wakes WHERE agent_id=? AND agent_generation=?
               AND claimed_at IS NULL AND state IN ('reserved','sent','uncertain') LIMIT 1""",
                (agent["id"], agent["generation"]),
            )
            is not None
        )

    def wake_candidates(
        self,
        *,
        limit: int = 100,
        kind: str | None = None,
        wake_mode: str | None = None,
    ) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise OrchestrationError("Invalid wake limit.")
        result = []
        snapshots: _Snapshots = {}
        with self.db.tx():
            self._reconcile_locked()
            # Rank only the small queue columns. Return one candidate per free identity.
            # 只对轻量队列字段排序，每个空闲的执行端最多返回一个候选步骤。
            for row in self.db.execute(
                f"""WITH ready AS (
                       SELECT s.task_id,s.id AS step_id,s.agent_id,t.deadline_at,t.created_at,
                              s.position,row_number() OVER (PARTITION BY s.agent_id {_READY_ORDER}) AS rank
                       {_READY} {_NOT_WOKEN}
                       AND (:kind IS NULL OR g.kind=:kind)
                       AND (:mode IS NULL OR g.wake_mode=:mode)
                       AND g.id NOT IN (SELECT agent_id FROM orchestration_attempts
                           WHERE state IN ('claimed','running','waiting_input','uncertain'))
                       AND (g.id,g.generation) NOT IN (
                           SELECT agent_id,agent_generation FROM orchestration_wakes
                           WHERE claimed_at IS NULL AND state IN ('reserved','sent','uncertain'))
                   )
                   SELECT g.*,q.task_id,q.step_id,q.deadline_at FROM ready q
                   JOIN orchestration_agents g ON g.id=q.agent_id
                   WHERE q.rank=1 ORDER BY q.created_at,q.position,q.task_id""",
                {"now": self.clock.now(), "kind": kind, "mode": wake_mode},
            ):
                if not self._agent_current(row, snapshots):
                    continue
                result.append(
                    {
                        "agent_id": row["id"],
                        "task_id": row["task_id"],
                        "step_id": row["step_id"],
                        "agent": self._view_agent(row, owner=True),
                        "deadline_at": row["deadline_at"],
                    }
                )
                if len(result) >= limit:
                    break
        return result

    def reserve_wake(
        self, agent_id: str, task_id: str, *, timeout_seconds: float = 60
    ) -> dict[str, Any] | None:
        timeout = duration(timeout_seconds, maximum=600)
        with self.db.tx():
            self._reconcile_locked()
            agent = self._agent(agent_id)
            if not self._agent_current(agent) or self._unclaimed_wake(agent):
                return None
            task = self._task(task_id)
            if not self._task_authorized(task):
                return None
            if self.db.scalar(
                "SELECT count(*) FROM orchestration_attempts WHERE agent_id=? AND state IN ('claimed','running','waiting_input','uncertain')",
                (agent_id,),
            ):
                return None
            for step in self._ready_steps(agent_id, task_id, for_wake=True):
                wake_id = _id("wake")
                now = self.clock.now()
                if now >= task["deadline_at"]:
                    return None
                self.db.execute(
                    """INSERT INTO orchestration_wakes
                       (id,agent_id,agent_generation,task_id,step_id,state,reserved_at,expires_at)
                       VALUES (?,?,?,?,?,'reserved',?,?)""",
                    (
                        wake_id,
                        agent_id,
                        agent["generation"],
                        task_id,
                        step["id"],
                        now,
                        min(now + timeout, task["deadline_at"]),
                    ),
                )
                self._event(task_id, "wake.reserved", {"wake_id": wake_id}, step_id=step["id"])
                return self._view_wake(
                    self.db.row("SELECT * FROM orchestration_wakes WHERE id=?", (wake_id,))
                )
        return None

    def finish_wake(
        self,
        wake_id: str,
        *,
        outcome: str,
        detail: str = "",
        http_status: int | None = None,
    ) -> dict[str, Any]:
        if not isinstance(outcome, str) or outcome not in {"sent", "failed", "uncertain"}:
            raise OrchestrationError("Invalid wake outcome.")
        detail = bounded_text(detail, "wake detail", 1_000, empty=True)
        if http_status is not None and (
            type(http_status) is not int or not 100 <= http_status <= 599
        ):
            raise OrchestrationError("Invalid wake HTTP status.")
        with self.db.tx():
            row = self.db.one("SELECT * FROM orchestration_wakes WHERE id=?", (wake_id,))
            if row is None:
                raise OrchestrationNotFound("Wake not found.")
            if row["state"] == outcome:
                return self._view_wake(row)
            if row["state"] not in {"reserved", "uncertain"}:
                raise OrchestrationConflict("The wake already has a settled dispatch receipt.")
            # A late receipt may settle the original dispatch, but cannot create another send.
            # 迟到的回执可以了结最初那次派发，但不能引出另一次发送。
            self.db.execute(
                "UPDATE orchestration_wakes SET state=?,detail=?,http_status=?,finished_at=? WHERE id=?",
                (outcome, detail, http_status, self.clock.now(), wake_id),
            )
            self._event(
                row["task_id"],
                "wake." + outcome,
                {"wake_id": wake_id, "http_status": http_status},
                step_id=row["step_id"],
            )
            return self._view_wake(
                self.db.row("SELECT * FROM orchestration_wakes WHERE id=?", (wake_id,))
            )

    def events(
        self, task_id: str, actor_id: str, *, after: int = 0, limit: int = 100
    ) -> dict[str, Any]:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 500:
            raise OrchestrationError("Invalid event cursor or limit.")
        self.reconcile()
        self._require_task_access(self._task(task_id), actor_id)
        rows = self.db.query(
            "SELECT * FROM orchestration_events WHERE task_id=? AND id>? ORDER BY id LIMIT ?",
            (task_id, after, limit),
        )
        items = []
        for row in rows:
            item = dict(row)
            item["data"] = loads(row["data"], {})
            item.pop("event_hash", None)
            items.append(item)
        return {"events": items, "cursor": rows[-1]["id"] if rows else after}

    def latest_progress(self, attempt_ids: Iterable[str]) -> dict[str, str]:
        """The last line each of these attempts said about itself, flattened and short, for a task
        panel that shows what a running task is doing. Attempts that have said nothing are left out.
        The caller has already chosen which tasks the person may see; this reads no one else's.

        这些尝试各自最后说的一句话，压平并截短，给显示「正在做什么」的任务面板用。什么都没说过的尝试不会
        出现在结果里。调用方已经选好了这个人能看到的任务；这里不会读到别人的。
        """
        said: dict[str, str] = {}
        for ids, marks in _id_batches(dict.fromkeys(attempt_ids)):
            for row in self.db.query(
                f"""SELECT attempt_id, data FROM orchestration_events WHERE id IN (
                        SELECT MAX(id) FROM orchestration_events
                        WHERE attempt_id IN ({marks}) AND event_type='worker.progress'
                        GROUP BY attempt_id)""",
                ids,
            ):
                text = loads(row["data"], {}).get("text")
                if isinstance(text, str) and text.strip():
                    said[row["attempt_id"]] = " ".join(text.split())[:200]
        return said

    def owner_occupancy(self, agent_id: str, actor_id: str) -> dict[str, Any]:
        """Resource ownership reveals occupancy identities, never another requester's payload.

        资源的所有权，会暴露占用情况的身份，但绝不暴露别的请求者的负载。
        """
        self.reconcile()
        self._require_agent_owner(self._agent(agent_id), actor_id)
        attempts = []
        for row in self.db.query(
            """SELECT a.* FROM orchestration_attempts a
               JOIN orchestration_steps s ON s.task_id=a.task_id AND s.id=a.step_id
               WHERE a.agent_id=? AND s.current_attempt=a.id
               AND a.state IN ('claimed','running','waiting_input','uncertain','revoked')
               ORDER BY a.claimed_at""",
            (agent_id,),
        ):
            attempts.append(
                {
                    "task_id": row["task_id"],
                    "step_id": row["step_id"],
                    "attempt_id": row["id"],
                    "state": row["state"],
                    "desired_state": row["desired_state"],
                    "can_confirm_stopped": row["state"] in {"uncertain", "revoked"}
                    or row["desired_state"] == "cancel",
                }
            )
        wakes = [
            {
                "task_id": row["task_id"],
                "wake_id": row["id"],
                "state": row["state"],
                "can_confirm_stopped": row["state"] in {"sent", "uncertain"},
            }
            for row in self.db.query(
                "SELECT * FROM orchestration_wakes WHERE agent_id=? AND claimed_at IS NULL AND state IN ('reserved','sent','uncertain') ORDER BY reserved_at",
                (agent_id,),
            )
        ]
        return {"attempts": attempts, "wakes": wakes}

    def confirm_wake_stopped(
        self,
        task_id: str,
        wake_id: str,
        actor_id: str,
        *,
        note: str,
    ) -> dict[str, Any]:
        """Release an unclaimed wake after its resource owner reconciles the provider.

        Its original HTTP receipt and this separate stop attestation remain in the event
        log. Cancellation cannot recall a webhook; the old plan is never resent.

        在资源所有者和服务商对完账之后，释放一个没被领取的唤醒。

        它最初的 HTTP 回执，和这份单独的停止证明，都保留在事件日志里。取消没法召回一个 webhook；旧的
        计划绝不会重发。
        """
        note = bounded_text(note, "wake stop confirmation", 1_000)
        self.reconcile()
        with self.db.tx():
            task = self._task(task_id)
            wake = self.db.one(
                "SELECT * FROM orchestration_wakes WHERE id=? AND task_id=?", (wake_id, task_id)
            )
            if wake is None:
                raise OrchestrationNotFound("Wake not found.")
            self._require_agent_owner(self._agent(wake["agent_id"]), actor_id)
            if wake["state"] == "stopped":
                if wake["stop_note"] != note or wake["stopped_by"] != actor_id:
                    raise OrchestrationConflict("This wake already has another stop confirmation.")
            else:
                if wake["claimed_at"] is not None or wake["state"] not in {"sent", "uncertain"}:
                    raise OrchestrationConflict(
                        "Only a settled or uncertain unclaimed wake can be reconciled."
                    )
                self.db.execute(
                    "UPDATE orchestration_wakes SET state='stopped',stopped_by=?,stopped_at=?,stop_note=? WHERE id=?",
                    (actor_id, self.clock.now(), note, wake_id),
                )
                self._event(
                    task_id,
                    "wake.stop_confirmed",
                    {
                        "wake_id": wake_id,
                        "previous_state": wake["state"],
                        "actor_id": actor_id,
                        "note": note,
                    },
                    step_id=wake["step_id"],
                )
                if task["state"] not in TASK_TERMINAL:
                    self._stop_unclaimed(task_id, "cancelled")
                    self.db.execute(
                        "UPDATE orchestration_tasks SET desired_state='cancel',stop_reason='wake_stop_confirmed',updated_at=? WHERE id=?",
                        (self.clock.now(), task_id),
                    )
                    self._refresh_task(task_id)
            try:
                self._require_task_access(self._task(task_id), actor_id)
            except (OrchestrationAccessDenied, OrchestrationNotFound):
                return {
                    "task_id": task_id,
                    "wake_id": wake_id,
                    "state": "stopped",
                    "redacted": True,
                }
            return self._view_task(self._task(task_id), actor_id=actor_id)

    def allowed_artifact(self, attempt_id: str, agent_id: str, artifact_id: str) -> bool:
        """Worker downloads are confined to this run and its accepted direct inputs.

        worker 的下载，限定在这次运行及其已接受的直接输入范围内。
        """
        with self.db.tx():
            self._reconcile_locked()
            try:
                attempt = self._worker_attempt(attempt_id, agent_id)
                task = self._task(attempt["task_id"])
                if (
                    not self._task_authorized(task)
                    or task["desired_state"] != "run"
                    or attempt["desired_state"] != "run"
                    or attempt["lease_expires_at"] <= self.clock.now()
                    or attempt["state"] not in ACTIVE_ATTEMPTS | {"result_reported", "accepted"}
                ):
                    return False
                step = self._step(attempt["task_id"], attempt["step_id"])
                inputs = self._accepted_inputs(step, task)
            except OrchestrationError:
                return False
            return any(
                item.get("id", item.get("artifact_id")) == artifact_id
                for receipt in (loads(attempt["result"], {}), *inputs)
                if isinstance(receipt, dict) and isinstance(receipt.get("artifacts"), list)
                for item in receipt["artifacts"]
                if isinstance(item, dict)
            )
