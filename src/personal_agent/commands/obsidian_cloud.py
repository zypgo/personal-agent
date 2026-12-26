"""Owner commands for hosted Markdown and the optional remote folder.

No desktop discovery, plugin loading, model, or daemon. The status command only
uses configuration. JSON output preserves Markdown, including non-ASCII names.

只打开当前实例需要的身份目录和笔记库，查看配置时也不打开数据库。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer

from personal_agent.commands.common import FAILED, USAGE
from personal_agent.config import ConfigError, load_config, load_env
from personal_agent.paths import Paths

app = typer.Typer(help="Railway Markdown and remote Obsidian. Returns JSON.", no_args_is_help=True)
Source = Annotated[str, typer.Option("--source", help="Choose local or remote explicitly.")]
Folder = Annotated[str, typer.Option("--folder", help="Relative subfolder, without a trailing /.")]
Limit = Annotated[int, typer.Option("--limit", min=1, max=50)]
Offset = Annotated[int, typer.Option("--offset", min=0, max=5000)]
Confirm = Annotated[
    bool, typer.Option("--confirm", help="I confirm this write to the named source and note.")
]


def _emit(data: dict[str, Any]) -> None:
    # JSON escapes terminal controls. Also escape C1 and directional formatting marks.
    # 保留文字原值，避免终端把外部内容解释为控制序列。
    import unicodedata

    line = json.dumps(data, ensure_ascii=False, allow_nan=False)
    for key in ("PA_OBSIDIAN_REMOTE_URL", "PA_OBSIDIAN_REMOTE_TOKEN"):
        value = os.environ.get(key)
        if value and json.dumps(value, ensure_ascii=False)[1:-1] in line:
            _fail("unsafe")
    typer.echo(
        "".join(
            json.dumps(ch)[1:-1]
            if unicodedata.category(ch) in {"Cc", "Cf", "Cs", "Zl", "Zp"}
            else ch
            for ch in line
        )
    )


def _fail(code: str, *, usage: bool = False) -> NoReturn:
    typer.echo(json.dumps({"error": code}), err=True)
    raise typer.Exit(USAGE if usage else FAILED)


def _call(action: str, source: str = "", **params: Any) -> None:
    from personal_agent.clock import SystemClock, get_tz
    from personal_agent.collaboration.scopes import SPACE_ID
    from personal_agent.collaboration.store import IdentityStore
    from personal_agent.db import open_database
    from personal_agent.obsidian.cloud import MAX_WRITE_BYTES, CloudError, CloudVault, OwnerContext
    from personal_agent.vault.store import Vault

    writing = action in {"create", "append"}
    submitted = False
    try:
        if action != "status" and source not in ("local", "remote"):
            _fail("invalid_request", usage=True)
        if writing and params.get("confirm") is not True:
            _fail("confirmation_required", usage=True)
        paths = Paths.resolve()
        if not paths.home.is_dir():
            _fail("not_initialized", usage=True)
        if paths.home.parent.name == "spaces" and SPACE_ID.fullmatch(paths.home.name):
            _fail("forbidden")
        load_env(paths)
        cfg = load_config(paths)
        if action == "status":
            _emit(CloudVault(OwnerContext(config=cfg)).status())
            return
        if writing:
            raw = sys.stdin.buffer.read(MAX_WRITE_BYTES + 1)
            if len(raw) > MAX_WRITE_BYTES:
                _fail("too_large")
            params["text"] = raw.decode("utf-8")
        clock = SystemClock()
        with closing(open_database(paths.db_file)) as db:
            vault = None
            if source == "local" and cfg.vault.enabled:
                vault = Vault(
                    Path(cfg.vault.path) if cfg.vault.path else paths.vault_dir,
                    db,
                    cfg.vault,
                    clock,
                    lock_path=paths.run_dir / "vault.lock",
                    tz=get_tz(cfg.agent.timezone),
                )
            owner = OwnerContext(config=cfg, vault=vault, identities=IdentityStore(db, clock))
            cloud = CloudVault(owner)
            # CLI authority comes from access to the instance home. The façade takes
            # and rechecks the owner's actual principal and membership generations.
            # 命令行由实例操作者运行。门面另行核对主人身份及成员代次。
            if writing:
                submitted = True
                result = asyncio.run(cloud.write(source, action, guard=lambda: True, **params))
            else:
                result = asyncio.run(cloud.query(source, action, guard=lambda: True, **params))
        _emit(result)
    except typer.Exit:
        raise
    except CloudError as exc:
        _fail(exc.code, usage=exc.code == "invalid_request")
    except (ConfigError, UnicodeDecodeError):
        if submitted:
            _fail("write_unknown")
        _fail("invalid_request", usage=True)
    except (KeyboardInterrupt, asyncio.CancelledError):
        # The server may already have committed before the operator cancelled.
        # 中断发生时提交可能已经成功，避免把未知结果误报为未写入。
        if submitted:
            _fail("write_unknown")
        raise
    except Exception:
        # A transport exception can contain the private host or authentication details.
        _fail("write_unknown" if submitted else "unavailable")


@app.command()
def status() -> None:
    """Show configuration and permissions without checking the connection."""
    _call("status")


@app.command()
def check(source: Source) -> None:
    """Check current read access to the selected root."""
    _call("check", source)


@app.command("list")
def list_notes(source: Source, folder: Folder = "", limit: Limit = 20, offset: Offset = 0) -> None:
    """Browse one folder. Use next_offset to continue when available."""
    _call("list", source, path=folder, limit=limit, offset=offset)


@app.command()
def search(
    source: Source, query: str, folder: Folder = "", limit: Limit = 20, offset: Offset = 0
) -> None:
    """Search the selected source within the permitted folder."""
    _call("search", source, path=folder, query=query, limit=limit, offset=offset)


@app.command()
def read(source: Source, path: str) -> None:
    """Read a relative .md path. Keep its rev to append to this exact note."""
    _call("read", source, path=path)


@app.command()
def backlinks(source: Source, path: str, limit: Limit = 20, offset: Offset = 0) -> None:
    """Find references to a local note."""
    _call("backlinks", source, path=path, limit=limit, offset=offset)


@app.command()
def tags(source: Source, folder: Folder = "", limit: Limit = 20, offset: Offset = 0) -> None:
    """List local tags and counts."""
    _call("tags", source, path=folder, limit=limit, offset=offset)


@app.command()
def tasks(source: Source, folder: Folder = "", limit: Limit = 20, offset: Offset = 0) -> None:
    """List local Markdown tasks."""
    _call("tasks", source, path=folder, limit=limit, offset=offset)


@app.command()
def daily(source: Source) -> None:
    """Read today's local daily note in the configured time zone."""
    _call("daily", source)


@app.command()
def create(source: Source, path: str, confirm: Confirm = False) -> None:
    """Create a new .md note from UTF-8 stdin. Never replace an existing note."""
    _call("create", source, path=path, confirm=confirm)


@app.command()
def append(
    source: Source,
    path: str,
    rev: Annotated[str, typer.Option("--rev", help="Revision returned by read.")],
    confirm: Confirm = False,
) -> None:
    """Append UTF-8 stdin only if this note still has the reviewed revision."""
    _call("append", source, path=path, rev=rev, confirm=confirm)
