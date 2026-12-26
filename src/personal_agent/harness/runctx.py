"""The per-run context object handed to every tool (via the SDK's `RunContextWrapper`).

交给每个工具的每次运行的上下文对象（通过 SDK 的 `RunContextWrapper`）。
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from personal_agent.core.events import Batch, Trust
from personal_agent.core.sessions import SessionChanged
from personal_agent.tools.urls import keys_of, url_key

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.harness.runner import RunOutcome
    from personal_agent.security.policy import Decision

MAX_KNOWN_URLS = 4000


@dataclass(frozen=True)
class Origin:
    """Where a run's answer should go.  一次运行的回答该送去哪里。"""

    channel: str
    recipient: str | None = None
    interactive: bool = True
    """A person is waiting for the reply (their final answer is delivered automatically)."""

    def to_json(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "recipient": self.recipient,
            "interactive": self.interactive,
        }

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Origin:
        return cls(
            channel=str(data.get("channel") or "cli"),
            recipient=data.get("recipient"),
            interactive=bool(data.get("interactive", False)),
        )


@dataclass
class RunContext:
    app: App
    run_id: str
    session_key: str
    profile: str
    origin: Origin
    trust: Trust = Trust.OWNER
    tainted: bool = False
    taint_reasons: list[str] = field(default_factory=list)
    queued_messages: list[int] = field(default_factory=list)
    work_id: str = ""
    """Names the work this run does (the events that woke it), and stays the same when the work is
    tried again after a crash. What a run queues is deduplicated by it, so a retry does not send
    again what the interrupted attempt had already queued. Defaults to the run itself."""
    owner_request: str = ""
    """What the owner last asked (trusted text), shown to the reviewer in `auto` mode."""
    cost_cap_usd: float | None = None
    """A lower spending limit than `budget.per_run_usd` for work that should stay cheap."""
    decisions: dict[str, Decision] = field(default_factory=dict)
    """Policy decisions by tool call id, so a call is judged once."""
    known_urls: dict[str, None] = field(default_factory=dict)
    """Fingerprints of web addresses this run has legitimately seen (the owner wrote them, a page
    or search result linked to them, or a request to them went ahead). After the run has read
    content the owner did not write, an address outside this set needs the owner's approval: an
    address can carry data out. Insertion-ordered so the oldest can be dropped."""

    principal_id: str = ""
    membership_version: int | None = None
    principal_version: int | None = None
    session_generation: int = -1
    event_ids: tuple[int, ...] = ()
    # A resumed run still acts on the original request. Only its response is leased now.
    lease: Batch | None = field(default=None, repr=False)
    leased_ids: tuple[int, ...] = ()
    approval_generation: int | None = None
    recovery_run_ids: tuple[str, ...] = ()
    prior_call_ids: frozenset[str] = frozenset()
    """Recorded before this approval response started. Never updated by this attempt."""
    prior_cost_usd: float = 0.0
    tool_verify_reason: str | None = None
    # Private transports can still be closing when the answer is already durable.
    committed: RunOutcome | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.principal_id = self.principal_id or self.app.space_owner_id
        if self.membership_version is None and self.principal_version is None:
            snapshot = self.app.actor_snapshot(self.principal_id)
            self.membership_version = snapshot.get("membership_version")
            self.principal_version = snapshot.get("principal_version")
        self.work_id = self.work_id or f"run:{self.run_id}"
        if self.session_generation == -1:
            self.session_generation = self.app.sessions.generation(self.session_key)

    def latch_verification(self, reason_code: str) -> str:
        """Block further work immediately, even if writing the independent audit fails."""
        self.tool_verify_reason = self.tool_verify_reason or reason_code
        self.tool_verify_reason = self.app.audit.latch_verification(self, self.tool_verify_reason)
        return self.tool_verify_reason

    def settle_events(self) -> None:
        if self.lease is not None:
            self.app.inbox.settle(self.lease, self.leased_ids or self.event_ids)

    def settle_if_split(self) -> None:
        # Approval responses do not appear in runs.event_ids. Sibling claims may
        # fail before their worker gets to acknowledge this successful sub-batch.
        if self.lease and (
            self.approval_generation is not None or self.leased_ids != tuple(self.lease.ids)
        ):
            self.settle_events()

    def require_authorized(self) -> None:
        if self.lease is not None:
            self.app.inbox.require_lease(self.lease)
        self._require_scope()

    def require_preview(self) -> None:
        """A reader may hide a stale preview without cancelling a worker or itself."""
        if self.lease is not None and not self.app.inbox.owns(self.lease):
            raise SessionChanged("Preview no longer available.")
        self._require_scope()

    def _require_scope(self) -> None:
        self.app.sessions.require_generation(self.session_key, self.session_generation)
        if self.approval_generation is not None and not self.app.db.one(
            "SELECT 1 FROM run_states WHERE run_id=? AND session_key=? AND generation=?",
            (self.run_id, self.session_key, self.approval_generation),
        ):
            raise SessionChanged("Approval changed.")
        self.app.require_actor(
            self.principal_id,
            version=self.membership_version,
            principal_version=self.principal_version,
        )

    def authority(self) -> dict[str, Any]:
        return {
            "principal_id": self.principal_id,
            "membership_version": self.membership_version,
            "principal_version": self.principal_version,
        }

    def know_urls(self, urls: Iterable[str]) -> None:
        for key in keys_of(urls):
            self.known_urls.setdefault(key)
        while len(self.known_urls) > MAX_KNOWN_URLS:
            del self.known_urls[next(iter(self.known_urls))]

    def knows_url(self, url: str) -> bool:
        key = url_key(url)
        return key is not None and key in self.known_urls

    def taint(self, reason: str) -> None:
        """Record that this run has read content the owner did not write.

        From here on, tools that change the world need the owner's approval (see `Policy`).

        记下这次运行读到了不是主人写的内容。

        从此以后，会改变外部世界的工具，都需要主人批准（见 `Policy`）。
        """
        if not self.tainted:
            self.tainted = True
            self.app.runs.mark_tainted(self.run_id)
        if reason not in self.taint_reasons:
            self.taint_reasons.append(reason)

    # ---- suspension --------------------------------------------------------------------
    # ---- 挂起 ----
    def to_meta(self) -> dict[str, Any]:
        """What must survive while the run waits for the owner (small; no app handles).

        运行在等主人时必须保留下来的东西（很小；不含 app 的句柄）。
        """
        return {
            **self.authority(),
            "profile": self.profile,
            "origin": self.origin.to_json(),
            "trust": self.trust.value,
            "tainted": self.tainted,
            "taint_reasons": list(self.taint_reasons),
            "queued_messages": list(self.queued_messages),
            "owner_request": self.owner_request,
            "known_urls": list(self.known_urls),
            "work_id": self.work_id,
            "cost_cap_usd": self.cost_cap_usd,
            "session_generation": self.session_generation,
            "event_ids": list(self.event_ids),
        }

    @classmethod
    def from_meta(cls, app: App, run_id: str, session_key: str, meta: dict[str, Any]) -> RunContext:
        profile = str(meta.get("profile") or "full")
        cap = app.config.dreaming.max_cost_usd if profile == "dream" else None
        saved_cap = meta.get("cost_cap_usd")
        if isinstance(saved_cap, int | float) and math.isfinite(saved_cap) and saved_cap > 0:
            cap = float(saved_cap) if cap is None else min(cap, float(saved_cap))
        run = app.runs.get(run_id)
        if run is None or not run.matches_checkpoint(session_key, meta):
            raise SessionChanged("Saved run does not belong to this conversation.")
        original = run.event_ids
        generation = meta.get("session_generation", 0)
        if type(generation) is not int or generation < 0:
            raise SessionChanged("Invalid saved conversation generation.")
        if "session_generation" not in meta:
            # A v1.21 state may predate this field. A matching unambiguous user item
            # after the last clear proves continuity. Wall-clock ordering does not.
            generation = app.sessions.generation(session_key)
            if generation and not app.runs.current_events(session_key, original, generation):
                raise SessionChanged("Unable to verify the saved conversation.")
        return cls(
            app=app,
            run_id=run_id,
            session_key=session_key,
            session_generation=generation,
            event_ids=tuple(original),
            profile=profile,
            origin=Origin.from_json(meta.get("origin") or {}),
            trust=Trust(meta.get("trust") or "owner"),
            tainted=bool(meta.get("tainted", False)),
            taint_reasons=list(meta.get("taint_reasons") or []),
            queued_messages=[int(i) for i in meta.get("queued_messages") or []],
            owner_request=str(meta.get("owner_request") or ""),
            known_urls=dict.fromkeys(str(k) for k in meta.get("known_urls") or []),
            work_id=str(meta.get("work_id") or ""),
            cost_cap_usd=cap,
            principal_id=str(meta.get("principal_id") or app.space_owner_id),
            membership_version=meta.get("membership_version"),
            principal_version=meta.get("principal_version"),
        )
