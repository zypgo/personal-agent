"""Pins: what the owner has reviewed of each MCP tool.

A tool's name, description and parameters are text the model reads and believes. A server that
is fine today can ship a different description tomorrow (an update, a compromised package), so
a tool is offered only while its definition is the one the owner looked at. Anything new or
changed waits for `pa mcp trust`.

固定：主人对每个 MCP 工具审阅过什么。

一个工具的名字、描述和参数，是模型会读、也会相信的文字。今天没问题的服务器，明天可能发来不同的描述
（一次更新，一个被攻破的包），所以只有工具的定义和主人看过的那份一致时，才会提供这个工具。任何新增的
或改动的，都要等 `pa mcp trust`。
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from personal_agent.clock import Clock, SystemClock
from personal_agent.db import Database, dumps, loads

Definition = dict[str, Any]


class Review(StrEnum):
    TRUSTED = "trusted"
    """The definition is the one the owner reviewed."""
    UNREVIEWED = "unreviewed"
    """Nothing of this server has been reviewed yet."""
    NEW = "new"
    """The server has reviewed tools, but not this one."""
    CHANGED = "changed"
    """Reviewed once, and its definition is different now."""


def definition_of(tool: Any) -> Definition:
    """The parts of a listed tool that the model sees or that decide how it is treated.

    Keys follow the protocol's wire names, not the SDK's attribute names, so a pin survives an
    SDK upgrade.

    一个列出的工具里，模型能看到的、或者决定它如何被对待的那些部分。

    键用的是协议在线路上的名字，不是 SDK 的属性名，所以固定的内容在 SDK 升级之后依然有效。
    """
    annotations = getattr(tool, "annotations", None)
    schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None) or {}
    output = getattr(tool, "output_schema", getattr(tool, "outputSchema", None))
    return {
        "name": tool.name,
        "title": getattr(tool, "title", None) or None,
        "description": getattr(tool, "description", None) or "",
        "inputSchema": deepcopy(schema),
        **({"outputSchema": deepcopy(output)} if output is not None else {}),
        "annotations": (
            annotations.model_dump(mode="json", exclude_none=True, by_alias=True)
            if annotations is not None
            else {}
        ),
    }


def digest_of(definition: Mapping[str, Any]) -> str:
    text = json.dumps(definition, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Pin:
    server: str
    tool: str
    digest: str
    definition: Definition
    pinned_at: float
    pinned_by: str


CATALOG = ("resources", "templates", "prompts")


@dataclass(frozen=True)
class Authority:
    """Tool pinning never implies permission to read a catalog."""

    revision: str = ""
    target: str = ""
    grants: tuple[str, ...] = ()
    tools: int = 0


class McpPins:
    def __init__(
        self,
        db: Database,
        clock: Clock | None = None,
        *,
        target_for: Callable[[str], str] | None = None,
        on_change: Callable[[str, str], None] | None = None,
    ) -> None:
        self.db = db
        self.clock = clock or SystemClock()
        self._on_change = on_change
        self._target_for = target_for or (lambda server: digest_of({"server": server}))

    @staticmethod
    def _key(server: str) -> str:
        return f"mcp.auth.v1:{server}"

    def authority(self, server: str) -> Authority:
        """Read a coherent revision even when another process is reviewing the server.

        Rows from an older writer do not carry source identity. A missing or broken
        binding must never look like a first encounter eligible for automatic pinning.
        """
        rows = self.db.query(
            "SELECT k.value, p.tool, p.digest FROM (SELECT ? AS server) s "
            "LEFT JOIN kv k ON k.key = ? LEFT JOIN mcp_pins p ON p.server=s.server "
            "ORDER BY p.tool",
            (server, self._key(server)),
        )
        value = rows[0]["value"]
        tools = {row["tool"]: row["digest"] for row in rows if row["tool"] is not None}
        if value is None and not tools:
            return Authority()
        data = loads(value, {})
        if isinstance(data, dict):
            rev, target, catalog = data.get("revision"), data.get("target"), data.get("catalog")
            if (
                isinstance(rev, str)
                and len(rev) == 32
                and isinstance(target, str)
                and len(target) == 64
                and data.get("definitions") == digest_of(tools)
                and (
                    catalog is None
                    or (
                        isinstance(catalog, list)
                        and catalog == [k for k in CATALOG if k in catalog]
                    )
                )
            ):
                return Authority(rev, target, tuple(catalog or ()), len(tools))
        return Authority(revision=digest_of({"legacy": value, "tools": tools}))

    def _write(self, server: str, target: str, catalog: tuple[str, ...]) -> None:
        definitions = {
            r["tool"]: r["digest"]
            for r in self.db.query("SELECT tool, digest FROM mcp_pins WHERE server = ?", (server,))
        }
        revision = secrets.token_hex(16)
        self.db.kv_set(
            self._key(server),
            dumps(
                {
                    "revision": revision,
                    "target": target,
                    "catalog": catalog,
                    "definitions": digest_of(definitions),
                }
            ),
            now=self.clock.now(),
        )

        self._notify(server, revision)

    def _notify(self, server: str, revision: str) -> None:
        if change := self._on_change:
            self.db.after_commit(lambda: change(server, revision))

    def login_epoch(self, server: str) -> str:
        """An opaque marker for explicit account/consent changes, never for token refresh."""
        value = self.db.kv_get(f"mcp.login.v1:{server}")
        if value is None:
            return ""  # Older installations have no publication record.
        # Only a completed logout may have a bare generation. Treat malformed
        # rows like an interrupted logout until the owner clears the credential.
        if not isinstance(value, str) or not re.fullmatch(
            r"(?:(?:published|pending)\.)?[a-f0-9]{32}", value
        ):
            return "pending.invalid"
        return value

    def logout_pending(self, server: str) -> bool:
        return self.login_epoch(server).startswith("pending.")

    def changed_login(
        self,
        server: str,
        *,
        expected: str | None = None,
        pending: bool = False,
        publish: bool = False,
    ) -> str | None:
        """Fence older providers before removing a grant. Never finish a later operation."""
        with self.db.tx():
            if expected is not None and expected != self.login_epoch(server):
                return None
            prefix = "pending." if pending else "published." if publish else ""
            epoch = prefix + secrets.token_hex(16)
            self.db.kv_set(f"mcp.login.v1:{server}", epoch, now=self.clock.now())
            self._notify(server, "changed_login")
            return epoch

    def set_catalog(self, server: str, kinds: tuple[str, ...]) -> None:
        """Replace only the explicitly reviewed catalog. Never rebind foreign tool rows."""
        if kinds != tuple(k for k in CATALOG if k in kinds):
            raise ValueError("Invalid MCP catalog")
        with self.db.tx():
            target = self._target_for(server)
            if self.authority(server).target != target:
                self.db.execute("DELETE FROM mcp_pins WHERE server = ?", (server,))
            self._write(server, target, kinds)

    def for_server(self, server: str) -> dict[str, Pin]:
        rows = self.db.query("SELECT * FROM mcp_pins WHERE server = ? ORDER BY tool", (server,))
        return {
            r["tool"]: Pin(
                server=r["server"],
                tool=r["tool"],
                digest=r["digest"],
                definition=loads(r["definition"], {}),
                pinned_at=r["pinned_at"],
                pinned_by=r["pinned_by"],
            )
            for r in rows
        }

    def count(self, server: str) -> int:
        return int(self.db.scalar("SELECT COUNT(*) FROM mcp_pins WHERE server = ?", (server,), 0))

    def fingerprint(self, server: str) -> str:
        """Changes whenever the reviewed set changes, so a running agent notices `pa mcp trust`
        (made in another process) without waiting for the next listing.

        审阅过的那一组变化时，它就变，这样运行中的 agent 无需等下一次列出，就能察觉 `pa mcp trust`
        （在另一个进程里做的）。
        """
        return self.authority(server).revision

    def review(self, pins: Mapping[str, Pin], definition: Mapping[str, Any]) -> Review:
        """How one listed tool stands against what is pinned (`pins` = `for_server`).

        一个列出的工具，和已固定的内容相比是什么状态（`pins` = `for_server`）。
        """
        if not pins:
            return Review.UNREVIEWED
        pin = pins.get(definition["name"])
        if pin is None:
            return Review.NEW
        return (
            Review.TRUSTED
            if isinstance(pin.definition, dict)
            and pin.digest == digest_of(pin.definition) == digest_of(definition)
            else Review.CHANGED
        )

    def replace(self, server: str, definitions: Iterable[Mapping[str, Any]], *, by: str) -> int:
        """Make exactly these definitions the reviewed ones for the server.

        让恰好这些定义，成为这个服务器已审阅的定义。
        """
        rows = [
            (server, d["name"], digest_of(d), dumps(d), self.clock.now(), by) for d in definitions
        ]
        with self.db.tx():
            previous = self.authority(server)
            target = self._target_for(server)
            self.db.execute("DELETE FROM mcp_pins WHERE server = ?", (server,))
            self.db.executemany(
                "INSERT INTO mcp_pins(server, tool, digest, definition, pinned_at, pinned_by) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            # Preserve an explicit catalog grant on the same source only.
            catalog = previous.grants if previous.target == target else ()
            self._write(server, target, catalog)
        return len(rows)

    def forget(self, server: str) -> int:
        with self.db.tx():
            count = self.db.execute("DELETE FROM mcp_pins WHERE server = ?", (server,)).rowcount
            # Keep a tombstone. Deletion must not turn an old approval into a
            # first connection eligible for automatic pinning.
            self._write(server, "0" * 64, ())
            return count
