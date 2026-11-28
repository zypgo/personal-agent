"""The memory layer of the prompt, kept the same for the length of a conversation.

The model is shown the agent's own index and its open tasks at the start of every request. The
API reads a cached prompt start only while it is *identical*, and everything after the first
changed character is paid for again: the whole conversation sits after this layer. So every note
the agent took, which changes the index, made the next request pay for the conversation twice.

Here the layer is taken once, when a conversation starts, and shown unchanged until it is cheap to
take it again: when the conversation is summarised (its start changes anyway), when it has been
quiet for longer than the cache lives (nothing is cached any more), or after hours. In between, what
changed (a task opened or finished by a timer, the index edited by the nightly pass) is told to the
model in a line of the next message, at the end of the conversation, where changing costs nothing.

提示词的记忆层，在一段对话的长度里保持不变。

每次请求的开头，模型都会看到 agent 自己的索引和它未完成的任务。API 只在提示词开头*完全相同*时才会读缓
存，而第一个变了的字符之后的一切都要再付一次钱：整段对话都在这一层之后。所以 agent 每记一条笔记，索引
变了，下一次请求就要为整段对话多付一次钱。

这里，这一层在对话开始时取一次，之后原样展示，直到再取一次变得便宜：对话被总结的时候（它的开头反正要
变）、对话安静了比缓存的寿命更久的时候（已经没有东西被缓存了），或者过了几个小时。在这之间，变了什么
（定时器开了或做完一个任务，夜间整理改了索引），会在下一条消息里用一行告诉模型，位置在对话的末尾，
在那里变化不花钱。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from personal_agent.db import Database, dumps, loads
from personal_agent.harness.cachewatch import LIFETIME_S, digest
from personal_agent.harness.instructions import memory_layer

MAX_AGE_S = 6 * 3600.0
"""Even a conversation that never goes quiet takes a fresh copy this often."""

SWEEP_EVERY_S = 3600.0
"""How often snapshots that nobody can use any more are removed (at most once in this long)."""

MAX_NAMES = 6
"""Task files named in one notice; the rest are counted."""

_TASK_LINE = re.compile(r"^- (tasks/[^:\n]+): (.*)$", re.M)


@dataclass(frozen=True)
class Snapshot:
    """The memory a conversation was shown when it began (or was last refreshed).

    一段对话开始时（或上次刷新时）看到的记忆。
    """

    epoch: int
    """Where the conversation's visible part began then (a summary or a clear moves it)."""
    index: str
    tasks: str
    at: float
    told: str | None = None
    """Fingerprint of the notice that was already put in the conversation, if any."""


@dataclass(frozen=True)
class View:
    memory: str
    """The text of the memory layer to show."""
    notice: tuple[str, ...] = ()
    """Lines for the context block of the next message: what changed since the snapshot."""
    token: str | None = None
    """Pass to `MemoryViews.told` once the notice is stored, so it is not repeated."""
    fresh: bool = True
    """The snapshot was taken now, rather than carried over from earlier."""


def _tasks(text: str) -> dict[str, str]:
    return {m.group(1): m.group(2) for m in _TASK_LINE.finditer(text)}


def _names(names: Sequence[str]) -> str:
    shown = ", ".join(names[:MAX_NAMES])
    return shown + (f" and {len(names) - MAX_NAMES} more" if len(names) > MAX_NAMES else "")


def describe_change(old: Snapshot, index: str, tasks: str) -> str | None:
    """What differs between the snapshot and the notes as they are now, in one line; None when
    nothing the model would care about does.

    快照和笔记现在的样子之间有什么不同，用一行说；模型会在意的东西都没有变，就返回 None。
    """
    bits: list[str] = []
    if old.index != index:
        bits.append("the memory index (/memories/state/MEMORY.md) was edited")
    before, now = _tasks(old.tasks), _tasks(tasks)
    if opened := [name for name in now if name not in before]:
        bits.append("new open tasks: " + _names(opened))
    if updated := [name for name in now if name in before and now[name] != before[name]]:
        bits.append("tasks updated: " + _names(updated))
    if closed := [name for name in before if name not in now]:
        bits.append("no longer open: " + _names(closed))
    if not bits:
        return None
    return (
        "your notes changed after this conversation began, so the memory shown at its start is "
        "out of date (it is kept as it was so the conversation stays quick to continue): "
        + "; ".join(bits)
        + ". Read /memories/state/ for the current state."
    )


class MemoryViews:
    """One snapshot per conversation, in the small key/value table.

    每段对话一份快照，放在小型键值表里。
    """

    PREFIX = "memview:"

    def __init__(self, db: Database) -> None:
        self.db = db
        self._swept = 0.0

    @classmethod
    def _key(cls, session: str) -> str:
        return f"{cls.PREFIX}{session}"

    def sweep(self, now: float) -> int:
        """Remove the snapshots older than `MAX_AGE_S`. Every one of them would be replaced by a
        fresh look at the notes the next time its conversation speaks, so nothing is lost; without
        this a conversation that never comes back keeps its copy of the index for ever. Cheap
        enough to ask at any time: it does its work at most once in `SWEEP_EVERY_S`.

        删除比 `MAX_AGE_S` 更旧的快照。它们每一份，在各自的对话下次开口时，都会被换成对笔记的一次新
        看；所以什么也不会丢。不这样做，一段再也不会回来的对话，会永远留着它那份索引的副本。随时问都
        不贵：`SWEEP_EVERY_S` 里最多真的做一次。
        """
        if now - self._swept < SWEEP_EVERY_S:
            return 0
        self._swept = now
        with self.db.tx():
            cur = self.db.execute(
                "DELETE FROM kv WHERE substr(key, 1, ?) = ? AND updated_at < ?",
                (len(self.PREFIX), self.PREFIX, now - MAX_AGE_S),
            )
        return cur.rowcount

    def _load(self, session: str) -> Snapshot | None:
        data = loads(self.db.kv_get(self._key(session)), None)
        if not isinstance(data, dict):
            return None
        try:
            return Snapshot(
                epoch=int(data["epoch"]),
                index=str(data["index"]),
                tasks=str(data["tasks"]),
                at=float(data["at"]),
                told=None if data.get("told") is None else str(data["told"]),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def _save(self, session: str, snapshot: Snapshot) -> None:
        self.db.kv_set(
            self._key(session),
            dumps(
                {
                    "epoch": snapshot.epoch,
                    "index": snapshot.index,
                    "tasks": snapshot.tasks,
                    "at": snapshot.at,
                    "told": snapshot.told,
                }
            ),
            now=snapshot.at,
        )

    def drop(self, session: str) -> None:
        with self.db.tx():
            self.db.execute("DELETE FROM kv WHERE key = ?", (self._key(session),))

    def resolve(
        self,
        session: str,
        *,
        index: str,
        tasks: str,
        epoch: int,
        last_activity: float | None,
        now: float,
        freeze: bool = True,
    ) -> View:
        """The memory layer for the next request of `session`: the snapshot it already has, or a
        new one when taking it is free (see the top of this file). `index` and `tasks` are the
        notes as they are now; `epoch` says where the conversation's visible part starts and
        `last_activity` when anything last happened in it.

        `session` 下一次请求的记忆层：它已有的快照，或者在重新取一份不花钱的时候取一份新的（见本文件
        开头）。`index` 和 `tasks` 是笔记现在的样子；`epoch` 说明对话的可见部分从哪里开始，
        `last_activity` 是对话里最后一次有动静的时间。
        """
        if not freeze:
            self.drop(session)
            return View(memory_layer(index=index, tasks=tasks))
        stored = self._load(session)
        stale = (
            stored is None
            or stored.epoch != epoch
            or last_activity is None
            or now - last_activity > LIFETIME_S
            or now - stored.at > MAX_AGE_S
        )
        if stored is None or stale:
            taken = Snapshot(epoch=epoch, index=index, tasks=tasks, at=now)
            self._save(session, taken)
            self.sweep(now)
            return View(memory_layer(index=index, tasks=tasks))
        shown = memory_layer(index=stored.index, tasks=stored.tasks)
        change = describe_change(stored, index, tasks)
        if change is None:
            return View(shown, fresh=False)
        token = digest(change)
        if token == stored.told:
            return View(shown, fresh=False)
        return View(shown, notice=(change,), token=token, fresh=False)

    def told(self, session: str, token: str | None) -> None:
        """The notice for `token` is now part of the conversation: do not say it again.

        `token` 对应的提示已经成了对话的一部分：不要再说一遍。
        """
        if token is None:
            return
        stored = self._load(session)
        if stored is None:
            return
        self._save(
            session,
            Snapshot(stored.epoch, stored.index, stored.tasks, stored.at, told=token),
        )
