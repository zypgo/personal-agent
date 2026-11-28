"""What the provider's prompt cache saved over a period, and where it did not read.

Worked out from `usage_events`, the table every model call writes one row to: what it read from the
cache, what it wrote into it, what it cost, and (for the agent's own requests) why a request that
should have read more did not (see `harness/cachewatch.py`). Nothing here changes what the agent
does; it is the instrument you read before deciding that the cache needs attention.

提供方的提示词缓存在一段时间里省了多少，以及哪里没读到。

由 `usage_events` 算出来：每次模型调用都往这张表里写一行，记着它从缓存里读了多少、往里写了多少、花了多
少钱，（对 agent 自己的请求）还有一个本该多读却没多读的请求为什么没读到（见 `harness/cachewatch.py`）。
这里的一切都不改变 agent 做什么；它是你在决定缓存要不要关注之前读的那件仪器。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from personal_agent.db import Database
from personal_agent.harness.cachewatch import EXPECTED, REASONS
from personal_agent.harness.pricing import (
    FAST_MULTIPLIER,
    price_for,
    tier_multiplier,
    uncached_cost_usd,
)

BEFORE_LEDGER = "earlier"
"""The source shown for rows written before the ledger knew which call they were."""

MEANING = {
    "cold": "the first request of a conversation: nothing earlier to read",
    "idle": "the conversation had been quiet for longer than the cache lives",
    "summary": "the conversation was summarised, so its earlier part is new text",
    "window": "the oldest messages slid out of view on purpose",
    "tools": "the list of tools changed (a server connected or went away)",
    "instructions": "the rules or the owner's standing instructions changed",
    "memory": "the agent's notes or its open tasks changed",
    "history": "earlier messages changed in some other way",
    "layout": "the prompt was laid out differently from the request before",
    "model": "a different model answered",
    "tier": "the request asked for another service tier (Fast or standard); each reads only its own",
    "provider": "nothing on our side changed: the provider did not serve what it had stored",
}
"""What each reason a request read less than expected means, in the words `pa cache report` uses."""


@dataclass(frozen=True)
class Call:
    """One row of `usage_events`, as far as the report needs it.

    `usage_events` 的一行，只取报告用得到的部分。
    """

    requests: int
    input_tokens: int
    cached_tokens: int
    written_tokens: int
    cost: float
    uncached: float


@dataclass
class Tally:
    """Sums over a set of model calls.

    一组模型调用的合计。
    """

    requests: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    written_tokens: int = 0
    cost_usd: float = 0.0
    uncached_usd: float = 0.0

    def add(self, call: Call) -> None:
        self.requests += call.requests
        self.input_tokens += call.input_tokens
        self.cached_tokens += call.cached_tokens
        self.written_tokens += call.written_tokens
        self.cost_usd += call.cost
        self.uncached_usd += call.uncached

    @property
    def read_share(self) -> float:
        """The part of the input that was read from the cache (0 when there was no input).

        输入里从缓存读的那部分（没有输入时为 0）。
        """
        return self.cached_tokens / self.input_tokens if self.input_tokens else 0.0

    @property
    def saved_usd(self) -> float:
        return self.uncached_usd - self.cost_usd


@dataclass
class Miss:
    """Requests that read less than the one before them had written, for one reason.

    读到的比上一次写下的少的那些请求，某一个原因。
    """

    reason: str
    requests: int = 0
    lost_tokens: int = 0
    extra_usd: float = 0.0

    @property
    def expected(self) -> bool:
        return self.reason in EXPECTED


@dataclass
class Report:
    since: float
    until: float
    total: Tally = field(default_factory=Tally)
    by_source: dict[str, Tally] = field(default_factory=dict)
    by_model: dict[str, Tally] = field(default_factory=dict)
    by_layout: dict[str, Tally] = field(default_factory=dict)
    misses: list[Miss] = field(default_factory=list)
    ok_requests: int = 0
    """Agent requests that read what they should have, or were too small for the cache."""
    unpriced_requests: int = 0
    """Requests whose model is not known to the ledger, counted at what they cost."""
    fast_requests: int = 0
    """Requests sent in Fast mode (twice the standard price, answered sooner)."""
    fast_premium_usd: float = 0.0
    """What those requests cost on top of the standard price."""

    @property
    def judged(self) -> int:
        return self.ok_requests + sum(m.requests for m in self.misses)

    @property
    def avoidable(self) -> list[Miss]:
        return [m for m in self.misses if not m.expected]

    def to_json(self) -> dict[str, Any]:
        def tally(t: Tally) -> dict[str, Any]:
            return {
                **asdict(t),
                "read_share": round(t.read_share, 4),
                "saved_usd": round(t.saved_usd, 6),
            }

        return {
            "since": self.since,
            "until": self.until,
            "total": tally(self.total),
            "by_source": {k: tally(v) for k, v in self.by_source.items()},
            "by_model": {k: tally(v) for k, v in self.by_model.items()},
            "by_layout": {k: tally(v) for k, v in self.by_layout.items()},
            "misses": [{**asdict(m), "expected": m.expected} for m in self.misses],
            "ok_requests": self.ok_requests,
            "unpriced_requests": self.unpriced_requests,
            "fast_requests": self.fast_requests,
            "fast_premium_usd": round(self.fast_premium_usd, 6),
        }


def build_report(db: Database, *, since: float, until: float) -> Report:
    """Everything in `usage_events` from `since` up to and including `until`.

    `usage_events` 里从 `since` 到 `until`（含）的全部内容。
    """
    report = Report(since=since, until=until)
    misses: dict[str, Miss] = {}
    rows = db.query(
        """SELECT requests, input_tokens, cached_tokens, output_tokens, cost_usd, source, model,
                  cache_write_tokens, layout, miss, lost_tokens, tier
           FROM usage_events WHERE at >= ? AND at <= ? ORDER BY at""",
        (since, until),
    )
    for row in rows:
        source = row["source"] or BEFORE_LEDGER
        model = row["model"] or ""
        tier = row["tier"] or ""
        cost = float(row["cost_usd"])
        priced = bool(model) and price_for(model) is not None
        # What the call would have cost with no cache, at the tier it was sent at. A call whose
        # model is not known has nothing to compare with, so it claims no saving.
        # 这次调用在没有缓存时会花多少，按它发出时的服务档算。模型未知的调用没有可比较的东西，所以它不
        # 声称省了钱。
        uncached = (
            uncached_cost_usd(
                model,
                input_tokens=row["input_tokens"],
                output_tokens=row["output_tokens"],
                service_tier=tier,
            )
            if priced and row["input_tokens"]
            else cost
        )
        if row["requests"] and not priced:
            report.unpriced_requests += int(row["requests"])
        if tier_multiplier(tier) > 1.0:
            report.fast_requests += int(row["requests"])
            report.fast_premium_usd += cost * (1.0 - 1.0 / FAST_MULTIPLIER)
        call = Call(
            requests=int(row["requests"]),
            input_tokens=int(row["input_tokens"]),
            cached_tokens=int(row["cached_tokens"]),
            written_tokens=int(row["cache_write_tokens"]),
            cost=cost,
            uncached=uncached,
        )
        report.total.add(call)
        report.by_source.setdefault(source, Tally()).add(call)
        if model and row["requests"]:
            report.by_model.setdefault(model, Tally()).add(call)
        if source == "agent":
            report.by_layout.setdefault(row["layout"] or BEFORE_LEDGER, Tally()).add(call)
        if row["layout"]:
            if row["miss"] is None:
                report.ok_requests += int(row["requests"])
                continue
            miss = misses.setdefault(row["miss"], Miss(row["miss"]))
            miss.requests += int(row["requests"])
            miss.lost_tokens += int(row["lost_tokens"])
            price = price_for(model) if model else None
            if price is not None:
                miss.extra_usd += (
                    row["lost_tokens"]
                    * (price.input - price.cached_input)
                    * tier_multiplier(tier)
                    / 1e6
                )
    order = {reason: i for i, reason in enumerate(REASONS)}
    report.misses = sorted(misses.values(), key=lambda m: order.get(m.reason, len(order)))
    return report
