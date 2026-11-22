"""Spending limits: a hard cap per run and per day.

A runaway loop or a flood of events must cost a bounded amount of money. The per-run cap stops one
run (failed, the owner is told, not retried); the daily cap pauses all work until the next local
midnight (events wait in the inbox, nothing is lost). The owner can lift today's cap by hand.

花费上限：每次运行一个硬上限，每天一个硬上限。

失控的循环或者涌进来的一大堆事件，花的钱必须有个上限。每次运行的上限会让这一次运行停下（失败，告诉主
人，不重试）；每天的上限会暂停所有工作，直到下一个本地午夜（事件留在收件箱里等着，什么都不会丢）。主
人可以手动提高今天的上限。
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import tzinfo

from personal_agent.clock import Clock, SystemClock, start_of_day, start_of_next_day, to_local
from personal_agent.config import BudgetConfig
from personal_agent.core.runs import RunStore
from personal_agent.db import Database


class BudgetExceeded(Exception):
    """A spending limit was reached; the run stops (per-run) or all work pauses (daily).

    达到了某个花费上限；这次运行停止（每次运行的上限），或者所有工作暂停（每天的上限）。
    """

    def __init__(self, scope: str, spent: float, limit: float, resets_in_s: float = 0.0) -> None:
        super().__init__(f"{scope} budget reached: ${spent:.2f} of ${limit:.2f}")
        self.scope = scope
        self.spent = spent
        self.limit = limit
        self.resets_in_s = resets_in_s


@dataclass(frozen=True)
class BudgetStatus:
    spent_today: float
    daily_limit: float
    extra_today: float
    per_run_limit: float
    resets_in_s: float

    @property
    def remaining_today(self) -> float:
        return max(0.0, self.daily_limit - self.spent_today)


class BudgetGuard:
    def __init__(
        self, runs: RunStore, db: Database, cfg: BudgetConfig, *, clock: Clock | None, tz: tzinfo
    ) -> None:
        self.runs = runs
        self.db = db
        self.cfg = cfg
        self.clock = clock or SystemClock()
        self.tz = tz
        self.instance_guard: Callable[[], None] | None = None

    # ---- today ------------------------------------------------------------------------
    # ---- 今天 ----
    def _day_key(self) -> str:
        return f"budget_extra:{to_local(self.clock.now(), self.tz):%Y-%m-%d}"

    def extra_today(self) -> float:
        return self._extra_for(self._day_key())

    def _extra_for(self, key: str) -> float:
        try:
            extra = float(self.db.kv_get(key, "0") or 0)
        except ValueError:
            return 0.0
        # Older versions accepted NaN and infinity via `pa budget extend`. A malformed
        # saved allowance must not turn the daily comparison into an always-false one.
        # 旧版本通过 `pa budget extend` 接受过 NaN 和无穷大。保存下来的格式错误的额度，不能让每日的
        # 比较变成永远为假。
        if extra < 0 or not math.isfinite(extra) or not math.isfinite(self.cfg.daily_usd + extra):
            return 0.0
        return extra

    def extend_today(self, amount: float) -> float:
        """Raise today's cap by `amount` dollars. Returns today's new limit.

        把今天的上限提高 `amount` 美元。返回今天新的上限。
        """
        if not math.isfinite(amount) or amount <= 0:
            raise ValueError("the extension must be a finite positive amount")
        # Read and write one day's allowance under the same transaction, so concurrent
        # extensions cannot overwrite each other or carry yesterday's allowance forward.
        # 在同一个事务里读取并写入某一天的额度，这样并发的追加不会互相覆盖，也不会把昨天的额度带到今
        # 天。
        with self.db.tx():
            key = self._day_key()
            extra = self._extra_for(key) + amount
            limit = self.cfg.daily_usd + extra
            if not math.isfinite(limit):
                raise ValueError("the extension would exceed the supported budget limit")
            self.db.kv_set(key, repr(extra), now=self.clock.now())
        return limit

    def daily_limit(self) -> float:
        return self.cfg.daily_usd + self.extra_today()

    def spent_today(self) -> float:
        since = start_of_day(self.clock.now(), self.tz)
        return self.runs.cost_since(since) + self.spend_since(since)

    # ---- money spent outside of runs (speech-to-text) ----------------------------------
    # ---- 运行之外花掉的钱（语音转文字） ----
    def record_spend(self, kind: str, usd: float, detail: str = "") -> None:
        """Count money that no run paid for, so the daily cap sees it.

        记下没有任何一次运行付过的钱，让每日的上限能看到它。
        """
        self.db.execute(
            "INSERT INTO spend(at, kind, usd, detail) VALUES (?, ?, ?, ?)",
            (self.clock.now(), kind, max(0.0, float(usd)), detail[:200]),
        )

    def spend_since(self, since: float) -> float:
        return float(
            self.db.scalar("SELECT SUM(usd) FROM spend WHERE at >= ?", (since,), default=0.0)
        )

    def resets_in(self) -> float:
        now = self.clock.now()
        return max(1.0, start_of_next_day(now, self.tz) - now)

    def status(self) -> BudgetStatus:
        return BudgetStatus(
            spent_today=self.spent_today(),
            daily_limit=self.daily_limit(),
            extra_today=self.extra_today(),
            per_run_limit=self.cfg.per_run_usd,
            resets_in_s=self.resets_in(),
        )

    # ---- checks -----------------------------------------------------------------------
    # ---- 检查 ----
    def check_day(self) -> None:
        if self.instance_guard is not None:
            self.instance_guard()
        spent, limit = self.spent_today(), self.daily_limit()
        if spent >= limit:
            raise BudgetExceeded("daily", spent, limit, self.resets_in())

    def check_run(self, run_id: str, limit: float | None = None) -> None:
        """Raise if this run has used up its allowance: `limit` (a smaller one for work that
        should stay cheap) or the configured per-run cap, whichever is lower.

        如果这次运行用完了它的额度就抛出异常：额度取 `limit`（给应该保持便宜的工作用的一个更小的值）
        和配置的每次运行上限中较低的那个。
        """
        cap = self.cfg.per_run_usd if limit is None else min(limit, self.cfg.per_run_usd)
        run = self.runs.get(run_id)
        if run is not None and run.cost_usd >= cap:
            raise BudgetExceeded("run", run.cost_usd, cap)
        self.check_day()
