"""Owner-only access to the hosted Markdown vault and an optional remote folder.

Calling code authenticates the person and supplies a live session guard. Neither
selecting a source nor asking for its configuration checks a device or opens a note.

只有根实例主人能用。调用方验证会话并提供复核函数，查看配置不会探测设备或读取笔记。
"""

from __future__ import annotations

import asyncio
import os
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import yaml
from yaml.tokens import AliasToken

from personal_agent.collaboration.models import OWNER_ID, OWNER_SPACE
from personal_agent.security.redact import find_secrets, known_secret_values
from personal_agent.security.sanitize import hides_text, strip_invisible
from personal_agent.vault import note as md
from personal_agent.vault.index import exclude_key

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.collaboration.store import IdentityStore
    from personal_agent.config import Config
    from personal_agent.obsidian.remote import RemoteVault
    from personal_agent.vault.store import Vault

Guard = Callable[[], bool]
MAX_LIMIT = 50
MAX_OFFSET = 5_000
MAX_WRITE_BYTES = 65_536
MAX_QUERY_CHARS = 200
MAX_REV_CHARS = 256
TIMEOUT_S = 15.0
REMOTE_ACTIONS = ("check", "list", "search", "read")
LOCAL_ACTIONS = (*REMOTE_ACTIONS, "backlinks", "tags", "tasks", "daily")
_PAGED = ("list", "search", "backlinks", "tags", "tasks")
_UNSAFE_NAME = re.compile(r'[\\%<>:"|?*#^\[\]\t\n]')
_PRIVATE_LINE = re.compile(
    r"""(?im)^\s*["']?private["']?\s*:\s*["']?(?:true|yes|on|1|是)["']?\s*(?:#.*)?$"""
)
_ERRORS = frozenset(
    {
        "invalid_request",
        "forbidden",
        "unconfigured",
        "incomplete",
        "disabled",
        "not_found",
        "read_only",
        "conflict",
        "too_large",
        "unsafe",
        "unsupported",
        "unavailable",
        "timeout",
        "write_unknown",
    }
)


@dataclass(frozen=True, kw_only=True, repr=False)
class OwnerContext:
    """For a CLI that needs neither the full app nor a desktop connector."""

    config: Config
    vault: Vault | None = None
    identities: IdentityStore | None = None
    space_id: str = OWNER_SPACE
    space_owner_id: str = OWNER_ID


class CloudError(Exception):
    """Only fixed codes may cross the adapter boundary, never upstream details."""

    def __init__(self, code: str) -> None:
        self.code = code if code in _ERRORS else "unavailable"
        super().__init__(self.code)


def check_guard(guard: Guard) -> None:
    try:
        allowed = guard() is True
    except Exception:
        allowed = False
    if not allowed:
        raise CloudError("forbidden")


def validate_path(path: str, *, folder: bool = False) -> str:
    """A relative vault path with no implicit extension or ambiguous separators."""
    if not isinstance(path, str) or len(path) > 1024 or hides_text(path):
        raise CloudError("invalid_request")
    if folder and not path:
        return ""
    path = unicodedata.normalize("NFC", path)
    parts = path.split("/")
    if len(parts) > 16 or (not folder and not path.casefold().endswith(".md")):
        raise CloudError("invalid_request")
    for part in parts:
        name = unicodedata.normalize("NFKC", part)
        if (
            not name
            or name.startswith(".")
            or name.endswith(".")
            or name != name.strip()
            or "/" in name
            or _UNSAFE_NAME.search(name)
            or len(part.encode()) > 200
        ):
            raise CloudError("invalid_request")
    if find_secrets(path):
        raise CloudError("unsafe")
    return path


def within(path: str, folders: Sequence[str]) -> bool:
    """Match whole components, with the same case and Unicode rules as the vault."""
    key = exclude_key(path)
    return any(
        prefix and (key == prefix or key.startswith(prefix + "/"))
        for prefix in map(exclude_key, folders)
    )


def ambiguous_front(text: str) -> bool:
    """Reject YAML alias expansion before loading any untrusted properties."""
    raw, _ = md.split_front(text)
    if not raw or "*" not in raw:
        return False
    if len(raw) > md.MAX_FRONT_CHARS:
        return True
    try:
        return any(
            isinstance(token, AliasToken) for token in yaml.scan(raw, Loader=yaml.SafeLoader)
        )
    except (yaml.YAMLError, ValueError, RecursionError):
        return True


def private_note(parsed: md.Parsed) -> bool:
    """Fail closed on invalid front matter, including an unfinished properties block."""
    if parsed.front_error or md.declares_private(parsed):
        return True
    if parsed.front_raw is None:
        return parsed.body.partition("\n")[0].rstrip() == "---"
    # A duplicate key later in the YAML block must not undo an explicit flag.
    if _PRIVATE_LINE.search(parsed.front_raw):
        return True
    return any(
        key.strip().casefold() == "private"
        and (md.truthy(value) or str(value).strip().casefold() == "on")
        for key, value in parsed.front.items()
    )


def _check_query(action: str, path: str, query: str, limit: int, offset: int) -> str:
    if (
        action not in LOCAL_ACTIONS
        or type(limit) is not int
        or not 1 <= limit <= MAX_LIMIT
        or type(offset) is not int
        or not 0 <= offset <= MAX_OFFSET
        or (action not in _PAGED and (limit != 20 or offset != 0))
        or not isinstance(query, str)
        or len(query) > MAX_QUERY_CHARS
        or hides_text(query)
        or "\n" in query
        or "\t" in query
        or (not query.strip() if action == "search" else query != "")
        or (action in ("daily", "check") and path != "")
    ):
        raise CloudError("invalid_request")
    return validate_path(path, folder=action not in ("read", "backlinks"))


def _check_write(action: str, path: str, text: str, rev: str, confirm: bool) -> str:
    if confirm is not True:
        raise CloudError("forbidden")
    if (
        action not in ("create", "append")
        or not isinstance(rev, str)
        or len(rev) > MAX_REV_CHARS
        or any(not ch.isprintable() for ch in rev)
        or (not rev.strip() if action == "append" else rev != "")
        or not isinstance(text, str)
        or not text.strip()
    ):
        raise CloudError("invalid_request")
    if len(text) > MAX_WRITE_BYTES:
        raise CloudError("too_large")
    if hides_text(text) or ambiguous_front(text) or private_note(md.parse(text)):
        raise CloudError("unsafe")
    if len(text.encode()) > MAX_WRITE_BYTES:
        raise CloudError("too_large")
    return validate_path(path)


class CloudVault:
    """Per-request façade. There is no default source, fallback or automatic retry."""

    def __init__(
        self,
        app: App | OwnerContext,
        *,
        remote: RemoteVault | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._app = app
        self._remote = remote
        self._env = os.environ if environ is None else environ

    def _require_root(self) -> None:
        app = self._app
        if (
            app.space_id != OWNER_SPACE
            or app.space_owner_id != OWNER_ID
            or (
                not isinstance(app, OwnerContext)
                and (app.collaboration is None or app.collaboration.root is not app)
            )
        ):
            raise CloudError("forbidden")

    def _guard(self, guard: Guard) -> Guard:
        """Pin the owner generation as well as rechecking the live caller's session."""
        self._require_root()
        check_guard(guard)
        directory = self._app.identities
        config = self._app.config
        vault = self._app.vault
        root = vault.root if vault is not None else None
        exclude = tuple(config.vault.exclude)
        read_only = tuple(config.obsidian.read_only)
        if directory is None:
            raise CloudError("forbidden")

        def snapshot() -> tuple[int, int]:
            self._require_root()
            if (
                directory is not self._app.identities
                or config is not self._app.config
                or vault is not self._app.vault
                or (vault is not None and vault.root != root)
                or tuple(config.vault.exclude) != exclude
                or tuple(config.obsidian.read_only) != read_only
            ):
                raise CloudError("forbidden")
            space = directory.space(OWNER_SPACE)
            if space.kind != "personal" or space.owner_id != OWNER_ID:
                raise CloudError("forbidden")
            member = directory.require_access(OWNER_ID, OWNER_SPACE, manage=True)
            return member.version, directory.require_admin(OWNER_ID).authz_version

        try:
            versions = snapshot()
        except Exception:
            raise CloudError("forbidden") from None

        def current() -> bool:
            return guard() is True and snapshot() == versions

        return current

    def _write_enabled(self) -> bool:
        cfg = self._app.config
        return cfg.policy.mode != "read_only" and cfg.obsidian.write == "ask"

    def _remote_source(self) -> RemoteVault:
        if self._remote is not None:
            return self._remote
        from personal_agent.obsidian.remote import RemoteVault

        cfg = self._app.config
        return RemoteVault.from_env(
            self._env, exclude=cfg.vault.exclude, read_only=cfg.obsidian.read_only
        )

    def _status(self, source: str, remote: RemoteVault | None = None) -> dict[str, Any]:
        write = self._write_enabled()
        actions: tuple[str, ...]
        if source == "local":
            enabled = (
                isinstance(self._app, OwnerContext) or self._app.vault is not None
            ) and self._app.config.vault.enabled
            state = "configured" if enabled else "disabled"
            actions = LOCAL_ACTIONS
        elif source == "remote":
            try:
                info = (self._remote_source() if remote is None else remote).status()
                state = info["state"]
                if state not in ("configured", "incomplete", "unconfigured"):
                    state = "incomplete"
                write = write and info["write"] == "ask"
            except Exception:
                state = "incomplete"
            actions = REMOTE_ACTIONS
        else:
            raise CloudError("invalid_request")
        return {
            "source": source,
            "state": state,
            "write": "ask" if write and state == "configured" else "off",
            "actions": list(actions) if state == "configured" else [],
        }

    def status(self) -> dict[str, Any]:
        """Passive by design, including for an empty, not-yet-created hosted vault."""
        self._require_root()
        return {"sources": [self._status("local"), self._status("remote")]}

    async def query(
        self,
        source: str,
        action: str,
        *,
        path: str = "",
        query: str = "",
        limit: int = 20,
        offset: int = 0,
        guard: Guard,
    ) -> dict[str, Any]:
        current = self._guard(guard)
        path = _check_query(action, path, query, limit, offset)
        return await self._run(
            source, action, current, path, query=query, limit=limit, offset=offset
        )

    async def write(
        self,
        source: str,
        action: str,
        *,
        path: str,
        text: str,
        confirm: bool,
        rev: str = "",
        guard: Guard,
    ) -> dict[str, Any]:
        current = self._guard(guard)
        path = _check_write(action, path, text, rev, confirm)
        return await self._run(source, action, current, path, text=text, rev=rev)

    async def _run(
        self, source: str, action: str, current: Guard, path: str, **params: Any
    ) -> dict[str, Any]:
        from personal_agent.obsidian.hosted import HostedVault

        try:
            remote = self._remote_source() if source == "remote" else None
        except Exception:
            raise CloudError("incomplete") from None
        status = self._status(source, remote)
        if status["state"] != "configured":
            raise CloudError(status["state"])
        writing = action in ("create", "append")
        if not writing and action not in status["actions"]:
            raise CloudError("unsupported")
        if writing and (
            status["write"] != "ask" or within(path, self._app.config.obsidian.read_only)
        ):
            raise CloudError("read_only")
        if within(path, self._app.config.vault.exclude):
            raise CloudError("forbidden")

        known = known_secret_values(self._env)
        for key in ("PA_OBSIDIAN_REMOTE_URL", "PA_OBSIDIAN_REMOTE_TOKEN"):
            value = self._env.get(key)
            if value:
                known.append(value)
        try:
            host = urlsplit(self._env.get("PA_OBSIDIAN_REMOTE_URL", "")).hostname
        except ValueError:
            host = None

        def unsafe(value: str) -> bool:
            return (
                any(secret in value for secret in known)
                or bool(host and host in value.casefold())
                or strip_invisible(value) != value.replace("\r\n", "\n")
                or bool(find_secrets(value))
            )

        if unsafe(path) or any(
            unsafe(params[key]) for key in ("text", "query", "rev") if key in params
        ):
            raise CloudError("unsafe")

        # A cancelled or expired thread waiting for the vault lock must not later
        # acquire it and complete a write after the caller has gone away.
        active = True

        def permitted() -> bool:
            if not active:
                return False
            return current() and (not writing or self._write_enabled()) and active

        try:
            async with asyncio.timeout(TIMEOUT_S):
                if source == "local":
                    vault = self._app.vault
                    if vault is None:
                        raise CloudError("disabled")
                    hosted = HostedVault(
                        vault,
                        writable=status["write"] == "ask",
                        read_only=self._app.config.obsidian.read_only,
                        unsafe=unsafe,
                    )
                    method = hosted.write if writing else hosted.query
                    result = await asyncio.to_thread(
                        lambda: method(action, path=path, guard=permitted, **params)
                    )
                else:
                    assert remote is not None
                    call = remote.write if writing else remote.query
                    result = await call(action, path=path, guard=permitted, **params)
            check_guard(permitted)
            if status["write"] == "off":
                if action == "check":
                    result["write"] = "off"
                if action in ("read", "daily"):
                    result["writable"] = False
                    result["rev"] = ""
            return {**result, "source": source, "action": action}
        except CloudError:
            raise
        except TimeoutError:
            raise CloudError("write_unknown" if writing else "timeout") from None
        except Exception:
            raise CloudError("write_unknown" if writing else "unavailable") from None
        finally:
            active = False
