"""One approved worker claim -> one native agent invocation, with durable ownership.

一次已批准的 worker 领取 → 一次原生 agent 调用，所有权可持久追溯。
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import os
import re
import stat
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

from personal_agent.agent_adapters.bridge import (
    BridgeError,
    WorkerBridge,
    _private_home,
    _read_private,
    _write_private,
    public_result,
)
from personal_agent.agent_adapters.host_protocol import (
    NativeCallbacks,
    NativeProvider,
    NativeRequest,
    NativeResult,
)
from personal_agent.agent_adapters.native_process import (
    process_matches,
    process_resolved,
    stop_recorded,
)

T = TypeVar("T")


def _worth_sending(sealed: list[Path]) -> list[Path]:
    """The sealed files that go back with a result.

    `collect` always seals its change manifest (`changes.json`) for the local record. On its own
    that manifest only says "nothing was changed", which is not a result: a written answer is a
    complete result, so nothing is attached. When the work did change files, the patch, the new
    files and the manifest that describes them all go back.

    `collect` 总会为本地记录封存一份改动清单（`changes.json`）。它单独存在时只说明
    “没有改动任何文件”，不算成果：文字回答本身就是完整的结果，所以不附任何文件。
    工作确实改了文件时，补丁、新文件和描述它们的清单才一起交回。
    """
    return sealed if len(sealed) > 1 else []


_CJK = re.compile(r"[\u3400-\u9fff]")


def native_brief(payload: dict[str, Any], files: list[dict[str, Any]]) -> str:
    """The task as one person would write it to another: the job, the result expected if one was
    given, what earlier steps handed in, and how to answer.

    It is in Chinese when the job is written in Chinese, because the owner may read it in the
    agent's own window. What the owner approved is `payload["prompt"]`; the claim's ids, hashes and
    visibility stay with the host and are not part of the brief.

    像一个人写给另一个人的那样写这个任务：要做的事、给了的话是预期结果、前面几步交回了什么、
    以及怎么回答。

    要做的事是用中文写的，这里也用中文，因为主人可能在 agent 自己的窗口里读到它。主人批准的是
    `payload["prompt"]`；这次领取的 id、哈希和可见范围留在 host 里，不属于这份任务说明。
    """
    job = str(payload.get("prompt", "")).strip()
    expected = str(payload.get("acceptance", "")).strip()
    earlier = [
        (str(item.get("step_id", "")), str(item.get("text", "")).strip())
        for item in payload.get("dependencies") or []
    ]
    earlier = [(step, text) for step, text in earlier if text]
    zh = _CJK.search(job) is not None
    parts = [job]
    if expected:
        parts.append(("想要的结果：" if zh else "What I expect back: ") + expected)
    if earlier:
        parts.append(
            ("前面几步交回的结果：" if zh else "What the earlier steps handed in:")
            + "\n\n"
            + "\n\n".join(f"[{step}]\n{text}" for step, text in earlier)
        )
    if files:
        parts.append(
            ("前面几步留下的文件：" if zh else "Files from the earlier steps:")
            + "\n"
            + "\n".join(f"- {item['path']}" for item in files)
        )
    parts.append(
        "做完直接回复结果：简短，先说结论。只有任务本身是要文件时，才写文件。"
        if zh
        else "When you're done, just reply with the result: short, the answer first. Only write "
        "files if the task itself is about files."
    )
    return "\n\n".join(parts)


def owner_request(payload: dict[str, Any]) -> str:
    """What the owner approved, as the native agent's guardian is shown it: the job, and the
    result expected when one was given.

    主人批准的内容，原生 agent 的守卫看到的样子：要做的事，给了预期结果的话再加上它。
    """
    job = str(payload.get("prompt", ""))
    expected = str(payload.get("acceptance", "")).strip()
    return job + (f"\nExpected: {expected}" if expected else "")


@contextlib.contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise BridgeError("Host lock must be owned by this user and private.")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BridgeError(
                "Another Agent Host owns this profile or working directory."
            ) from None
        yield
    finally:
        os.close(fd)


class AgentHost:
    def __init__(
        self,
        bridge: WorkerBridge,
        provider: NativeProvider,
        *,
        provider_name: str,
        cwd: Path,
        heartbeat_s: float = 30,
        question_poll_s: float = 2,
        allow_direct_workdir: bool = False,
        allow_shared_native_profile: bool = False,
    ) -> None:
        if provider_name not in {"codex", "cursor", "personal_agent"}:
            raise BridgeError("Unsupported native provider.")
        self.bridge, self.provider, self.provider_name = bridge, provider, provider_name
        self.cwd = cwd.expanduser().resolve(strict=True)
        self.allow_direct_workdir = allow_direct_workdir
        self.allow_shared_native_profile = allow_shared_native_profile
        if not self.cwd.is_dir():
            raise BridgeError("Host working directory must exist.")
        if not 0 < heartbeat_s <= 60 or not 0 < question_poll_s <= 60:
            raise BridgeError(
                "Host heartbeat and question polling intervals must be at most 60 seconds."
            )
        self.profile_dir = _private_home(bridge.home / "hosts" / provider_name)
        self.journal_path = self.profile_dir / "host.json"
        self.binding = {**bridge.binding, "provider": provider_name, "cwd": str(self.cwd)}
        self.heartbeat_s, self.question_poll_s = heartbeat_s, question_poll_s
        self.cancel = asyncio.Event()
        self.io_lock = asyncio.Lock()
        self.journal: dict[str, Any] = {}
        self.last_progress = 0.0
        self.cwd_record: Path | None = None

    def _save(self) -> None:
        _write_private(self.journal_path, self.journal)
        if self.cwd_record is not None:
            _write_private(self.cwd_record, {"profile": str(self.profile_dir), **self.journal})
        attempt_id = self.journal.get("attempt_id")
        if attempt_id:
            _write_private(self.profile_dir / "runs" / f"{attempt_id}.json", self.journal)

    async def _call(self, operation: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        async with self.io_lock:
            return await asyncio.to_thread(operation, *args, **kwargs)

    def _observe(self, response: dict[str, Any]) -> None:
        current = response.get("attempt", response)
        if current.get("desired_state") == "cancel" or current.get("desired_cancel"):
            self.cancel.set()
        if current.get("state") in {"cancelled", "expired", "failed", "revoked", "superseded"}:
            self.cancel.set()

    async def _monitor(self, attempt_id: str) -> None:
        while not self.cancel.is_set():
            try:
                response = await self._call(self.bridge.heartbeat, attempt_id)
                self._observe(response)
            except (BridgeError, OSError):
                self.cancel.set()
                return
            try:
                await asyncio.wait_for(self.cancel.wait(), timeout=self.heartbeat_s)
            except TimeoutError:
                pass

    async def _progress(self, text: str) -> None:
        now = time.monotonic()
        if self.cancel.is_set() or now - self.last_progress < 2:
            return
        self.last_progress = now
        try:
            response = await self._call(
                self.bridge.progress, self.journal["attempt_id"], text[:1000]
            )
            self._observe(response)
        except (BridgeError, OSError):
            self.cancel.set()

    async def _question(self, request_id: str, text: str, choices: list[str]) -> str | None:
        # Never truncate an approval: hiding part of an operation can change its meaning.
        # 审批内容永远不截断：藏起操作的一部分，可能改变它的意思。
        if self.cancel.is_set() or not text or len(text) > 4000 or len(choices) > 8:
            return None
        attempt_id = self.journal["attempt_id"]
        try:
            self._observe(
                await self._call(self.bridge.ask, attempt_id, text, choices, request_id=request_id)
            )
            while not self.cancel.is_set():
                response = await self._call(self.bridge.status, attempt_id)
                self._observe(response)
                for question in response.get("questions", []):
                    if (
                        question.get("id", question.get("request_id")) == request_id
                        and question.get("answer") is not None
                    ):
                        answer = question["answer"]
                        if self.cancel.is_set() or not isinstance(answer, str):
                            return None
                        return answer if not choices or answer in choices else None
                try:
                    await asyncio.wait_for(self.cancel.wait(), timeout=self.question_poll_s)
                except TimeoutError:
                    pass
        except (BridgeError, OSError):
            self.cancel.set()
        return None

    async def _state(self, updates: dict[str, Any]) -> None:
        allowed = {
            "phase",
            "process",
            "process_stopped",
            "exit_code",
            "session_id",
            "turn_id",
            "turn_id_kind",
            "usage",
            "cost_status",
            "native_terminal",
            "descendants",
            "descendant_coverage",
            "forced_kill",
        }
        self.journal.update({key: value for key, value in updates.items() if key in allowed})
        self._save()

    async def _report_saved(self) -> dict[str, Any]:
        attempt_id = self.journal["attempt_id"]
        candidate = self.journal["candidate"]
        receipt = self.bridge._read(attempt_id)
        pending = receipt.get("pending")
        recovered = receipt.get("result_receipt")
        if pending is not None:
            response = await self._call(self.bridge.retry, attempt_id)
            if pending["action"] == "result":
                recovered = response
        if recovered is not None:
            self.journal.update(
                {
                    "phase": "reported",
                    "result_receipt": public_result(
                        recovered, self.bridge.client.credentials.token
                    ),
                }
            )
            self._save()
            return dict(recovered)
        text = candidate["text"]
        files = [Path(path) for path in self.journal.get("artifact_paths", [])]
        if len(text) > 64_000:
            path = self.profile_dir / "runs" / f"{attempt_id}-result.txt"
            if not path.exists():
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    stream.write(text)
                    stream.flush()
                    os.fsync(stream.fileno())
            files.append(path)
            text = "Native result is attached; it remains a candidate pending acceptance."
        response = await self._call(
            self.bridge.report, attempt_id, status=candidate["status"], text=text, files=files
        )
        self.journal.update(
            {
                "phase": "reported",
                "result_receipt": public_result(response, self.bridge.client.credentials.token),
            }
        )
        self._save()
        return response

    async def run_once(self, *, task_id: str | None = None) -> dict[str, Any]:
        """Recover only receipts; a journal that reached native launch is never replayed.

        只恢复回执；已经走到原生启动那一步的日志，绝不重放。
        """
        lock_root = _private_home(Path("/tmp") / f"pa-agent-host-{os.geteuid()}")  # noqa: S108 — fixed per-user lock rendezvous, mode 0700
        digest = hashlib.sha256(str(self.cwd).encode()).hexdigest()
        with (
            exclusive_lock(self.profile_dir / "host.lock"),
            exclusive_lock(lock_root / f"{digest}.lock"),
        ):
            self.cwd_record = lock_root / f"{digest}.json"
            if self.cwd_record.exists():
                old = _read_private(self.cwd_record)
                if old.get("profile") != str(self.profile_dir) and old.get("phase") not in {
                    "reported",
                    "idle",
                    "reconciled",
                }:
                    raise BridgeError(
                        "Another profile has an unresolved execution in this working directory."
                    )
            if self.journal_path.exists():
                self.journal = _read_private(self.journal_path)
                if self.journal.get("binding") != self.binding:
                    raise BridgeError(
                        "Host profile is bound to a different agent, provider, or working directory."
                    )
                if self.journal.get("phase") == "native_done":
                    if not self.journal.get("process_stopped"):
                        raise BridgeError(
                            "Native process termination remains unconfirmed; reconcile before reporting."
                        )
                    return await self._report_saved()
                if self.journal.get("phase") not in {"claiming", "idle", "reported", "reconciled"}:
                    live = process_matches(self.journal.get("process", {}))
                    suffix = (
                        " Its original native process is still alive."
                        if live
                        else " Preserve its session/turn IDs for reconciliation."
                    )
                    raise BridgeError(
                        "An earlier execution is unresolved; this host will not restart it."
                        + suffix
                    )
            self.cancel.clear()
            connection = await self._call(self.bridge.status)
            if connection.get("agent", {}).get("kind") != self.provider_name:
                raise BridgeError(
                    "Registered agent kind does not match this Host provider; use the matching agent token before claiming work."
                )
            from personal_agent.agent_adapters import worktrees

            source = await asyncio.to_thread(
                worktrees.validate_source, self.cwd, allow_directory=self.allow_direct_workdir
            )
            if self.profile_dir.is_relative_to(Path(source["source_root"])):
                raise BridgeError(
                    "Keep the worker profile outside the source workspace before claiming work."
                )
            if self.journal.get("phase") != "claiming":
                worker = self.bridge.begin()
                self.journal = {
                    "binding": self.binding,
                    "phase": "claiming",
                    "worker_id": worker["worker_id"],
                    "task_id": task_id,
                }
                self._save()
            elif self.journal.get("task_id") != task_id:
                raise BridgeError("Resume the original host claim with its original task ID.")
            response = await self._call(
                self.bridge.claim, self.journal["worker_id"], task_id=task_id
            )
            attempt = response.get("attempt")
            if attempt is None:
                return response
            self.journal.update({"attempt_id": attempt["attempt_id"], "phase": "claimed"})
            self._save()
            payload = attempt["payload"]
            if (
                self.provider_name in {"codex", "cursor"}
                and (
                    not payload.get("requester_id")
                    or not payload.get("agent_owner_id")
                    or payload["requester_id"] != payload["agent_owner_id"]
                )
                and not (
                    self.allow_shared_native_profile
                    and payload.get("shared_environment") is True
                    and payload.get("visibility") == "space"
                )
            ):
                return await self._not_started(
                    "The existing native account profile is limited to its owner. Other members require an explicitly shared native profile and a space-visible task."
                )
            self._observe(attempt)
            if self.cancel.is_set() or attempt.get("state") not in {"claimed", "running"}:
                raise BridgeError(
                    "The recovered attempt is no longer executable; do not start a native process."
                )
            # Renew authority before native startup, not after a provider has begun work.
            # 在原生进程启动之前续期授权，而不是等服务商已经开工之后。
            self._observe(await self._call(self.bridge.heartbeat, attempt["attempt_id"]))
            if self.cancel.is_set():
                return await self._not_started(
                    "The task was cancelled before native startup.", status="cancelled"
                )
            config = _read_private(self.bridge.home / "agent.json")
            try:
                snapshot = await asyncio.to_thread(
                    worktrees.prepare,
                    self.cwd,
                    self.profile_dir,
                    attempt["attempt_id"],
                    allow_directory=self.allow_direct_workdir,
                    expected_base_commit=source.get("base_commit"),
                )
                self.journal["worktree"] = snapshot
                self._save()
                inputs = await self._call(
                    self.bridge.files, attempt["attempt_id"], Path(snapshot["input_dir"])
                )
            except (OSError, ValueError, BridgeError):
                return await self._not_started(
                    "Native execution was not started: the fixed workspace or dependency files could not be prepared."
                )
            self._observe(await self._call(self.bridge.heartbeat, attempt["attempt_id"]))
            if self.cancel.is_set():
                return await self._not_started(
                    "The task was cancelled while preparing its workspace.", status="cancelled"
                )
            # The agent is handed the job in plain words (see `native_brief`). What keeps a result
            # that came from another agent from being taken for an order is not this text: the
            # owner accepted those results, `has_untrusted_inputs` marks the run, and the native
            # agent's own approvals still apply.
            # agent 拿到的是白话写的任务（见 `native_brief`）。别的 agent 交回的结果不会被当成命令，
            # 靠的不是这段文字：那些结果主人验收过，`has_untrusted_inputs` 给这次运行打了标记，原生
            # agent 自己的审批照常有效。
            prompt = native_brief(payload, inputs.get("files", []))
            native_request = NativeRequest(
                prompt,
                Path(snapshot["cwd"]),
                self.profile_dir,
                attempt["attempt_id"],
                config.get("token_env"),
                trusted_prompt=owner_request(payload),
                has_untrusted_inputs=bool(payload.get("dependencies")),
            )
            callbacks = NativeCallbacks(self._progress, self._question, self._state)
            self.journal["phase"] = "launching"
            self._save()
            monitor = asyncio.create_task(self._monitor(attempt["attempt_id"]))
            result = NativeResult(
                "unknown", "Native invocation did not produce a confirmed outcome."
            )
            try:
                result = await self.provider.run(native_request, callbacks, self.cancel)
            except Exception:
                self.cancel.set()
            finally:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)
            if result.status == "unknown" or not self.journal.get("process_stopped"):
                self.journal.update({"phase": "unknown", "detail": result.text[:1000]})
                self._save()
                with contextlib.suppress(BridgeError, OSError):
                    await self._call(
                        self.bridge.uncertain, attempt["attempt_id"], "native_outcome_unconfirmed"
                    )
                raise BridgeError(
                    "Native outcome is unknown; retain this attempt and reconcile its original session."
                )
            safe_text = public_result(result.text, self.bridge.client.credentials.token)
            try:
                artifacts = await asyncio.to_thread(worktrees.collect, snapshot)
                self.journal["artifact_paths"] = [str(path) for path in _worth_sending(artifacts)]
            except (OSError, ValueError, BridgeError):
                self.journal.update(
                    {
                        "phase": "unknown",
                        "detail": "Native work ended but the immutable patch could not be sealed.",
                    }
                )
                self._save()
                with contextlib.suppress(BridgeError, OSError):
                    await self._call(
                        self.bridge.uncertain, attempt["attempt_id"], "result_artifact_unconfirmed"
                    )
                raise BridgeError(
                    "Result artifacts could not be sealed; preserve the original worktree for review."
                ) from None
            self.journal.update(
                {"phase": "native_done", "candidate": {"status": result.status, "text": safe_text}}
            )
            self._save()
            return await self._report_saved()

    async def _not_started(self, text: str, *, status: str = "failed") -> dict[str, Any]:
        self.journal.update(
            {
                "phase": "native_done",
                "process_stopped": True,
                "native_terminal": "not_started",
                "candidate": {"status": status, "text": text},
            }
        )
        self._save()
        return await self._report_saved()

    async def reconcile_local(self, *, stop: bool = False) -> dict[str, Any]:
        """Release a local journal only after local checks AND the owner's server attestation.

        本地检查通过，并且服务端也证明了主人的确认之后，才释放本地日志。
        """
        lock_root = _private_home(Path("/tmp") / f"pa-agent-host-{os.geteuid()}")  # noqa: S108 — shared per-user lock rendezvous
        digest = hashlib.sha256(str(self.cwd).encode()).hexdigest()
        with (
            exclusive_lock(self.profile_dir / "host.lock"),
            exclusive_lock(lock_root / f"{digest}.lock"),
        ):
            self.cwd_record = lock_root / f"{digest}.json"
            self.journal = _read_private(self.journal_path)
            if self.journal.get("binding") != self.binding or not self.journal.get("attempt_id"):
                raise BridgeError("No matching native attempt is available for reconciliation.")
            if self.cwd_record.exists():
                current = _read_private(self.cwd_record)
                if current.get("profile") != str(self.profile_dir) and current.get("phase") not in {
                    "reported",
                    "reconciled",
                    "idle",
                }:
                    raise BridgeError("Another profile owns unresolved work in this directory.")
            records = self.journal.get("descendants", [])
            if self.journal.get("process"):
                records = [self.journal["process"], *records]
            if not all(process_resolved(record) for record in records):
                if not stop:
                    raise BridgeError(
                        "Recorded native processes are alive. Stop them explicitly with reconcile-local --stop, then confirm stopping in the control console."
                    )
                if not await stop_recorded(records):
                    raise BridgeError(
                        "Recorded native processes could not be stopped; keep this attempt blocked."
                    )
            # The scoped worker cannot perform the owner's confirm_stopped operation.
            # 受限的 worker 做不了主人才能做的 confirm_stopped 操作。
            response = await self._call(self.bridge.stop_receipt, self.journal["attempt_id"])
            if not response.get("stopped_by") or response.get("stopped_at") is None:
                raise BridgeError(
                    "Local recorded processes are stopped. The agent/resource owner must use 'Confirm stopped' in the control console before this profile can resume."
                )
            self.journal.update(
                {
                    "phase": "reconciled",
                    "process_stopped": True,
                    "server_stopped_by": response["stopped_by"],
                    "server_stopped_at": response["stopped_at"],
                }
            )
            self._save()
            return {
                "reconciled": True,
                "attempt_id": self.journal["attempt_id"],
                "server_confirmed": True,
            }


# What each provider runs when `--executable` is not given.
# 没给 `--executable` 时，各个提供方运行什么。
DEFAULT_PROGRAMS = {"codex": "codex", "cursor": "agent"}


def program_for(name: str, executable: str | None = None) -> str | None:
    """The program a provider starts, or None when it starts no other program.

    提供方要启动的程序；如果它不启动别的程序，就返回 None。
    """
    return (executable or DEFAULT_PROGRAMS[name]) if name in DEFAULT_PROGRAMS else None


# The word that means "do not name one: let the program use its own setting".
# 表示“不指定，用程序自己的设置”的那个词。
OWN_SETTING = "default"
_CHOICE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,63}\Z")


def _choice(value: str | None, ours: str, flag: str) -> str | None:
    """`None` is Qixu's choice for this work, `default` leaves it to the program, else as given.

    `None` 表示由栖序为这项工作选，`default` 表示交给程序自己决定，其他的就按给的值。
    """
    if value is None:
        return ours
    if value.lower() == OWN_SETTING:
        return None
    if _CHOICE.match(value) is None:
        raise BridgeError(f"{flag} takes a plain name such as {ours!r}, or {OWN_SETTING!r}.")
    return value


def _tier(value: str | None, ours: str) -> str | None:
    """The service tier to send Codex, from what the person typed: `fast` is what Codex calls
    `priority` on the wire, `default` leaves the tier to Codex, `flex` is passed on.

    给 Codex 发的服务档，按人输入的写法：`fast` 在传输层，Codex 叫它 `priority`；`default` 把这一档交
    给 Codex 自己；`flex` 原样传过去。
    """
    if value is None:
        return ours
    name = value.lower()
    if name == OWN_SETTING:
        return None
    if name in ("fast", "priority"):
        return "priority"
    if name == "flex":
        return "flex"
    raise BridgeError(f"--tier is fast, flex or {OWN_SETTING!r}.")


def provider_for(
    name: str,
    executable: str | None = None,
    *,
    model: str | None = None,
    effort: str | None = None,
    tier: str | None = None,
) -> NativeProvider:
    """The provider that runs a claimed task.

    Only Codex is given a model, an effort and a service tier, and only here, for the tasks Qixu
    dispatches. Nothing is written to Codex's own configuration, so a Codex the person opens
    themselves is unchanged.

    只有 Codex 会被指定模型、推理强度和服务档，而且只在这里、只对栖序派出的任务生效。
    不会改动 Codex 自己的配置，所以你自己打开的 Codex 不受影响。
    """
    if name != "codex" and (model is not None or effort is not None or tier is not None):
        raise BridgeError("--model, --effort and --tier only apply to codex.")
    if name == "codex":
        from personal_agent.agent_adapters.codex import (
            DISPATCH_EFFORT,
            DISPATCH_MODEL,
            DISPATCH_TIER,
            CodexProvider,
        )

        return CodexProvider(
            (executable or DEFAULT_PROGRAMS[name], "app-server", "--listen", "stdio://"),
            model=_choice(model, DISPATCH_MODEL, "--model"),
            effort=_choice(effort, DISPATCH_EFFORT, "--effort"),
            service_tier=_tier(tier, DISPATCH_TIER),
        )
    if name == "cursor":
        from personal_agent.agent_adapters.cursor import CursorProvider

        return CursorProvider((executable or DEFAULT_PROGRAMS[name], "acp"))
    if name == "personal_agent":
        from personal_agent.agent_adapters.native_pa import PersonalAgentProvider

        return PersonalAgentProvider()
    raise BridgeError("Choose codex, cursor or personal_agent.")
