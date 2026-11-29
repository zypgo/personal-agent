"""Where the agent keeps its state on disk.

Everything personal lives under one directory (`PA_HOME`, default `~/.personal-agent`),
never inside the source repository.

agent 在磁盘上的什么位置保存它的状态。

所有个人的东西，都放在一个目录下（`PA_HOME`，默认 `~/.personal-agent`），绝不放在源代码仓库里。
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

DEFAULT_HOME = "~/.personal-agent"


@dataclass(frozen=True)
class Paths:
    home: Path

    # ---- files -----------------------------------------------------------
    @property
    def config_file(self) -> Path:
        return self.home / "config.toml"

    @property
    def env_file(self) -> Path:
        return self.home / ".env"

    @property
    def db_file(self) -> Path:
        return self.home / "state.db"

    # ---- directories ------------------------------------------------------
    @property
    def memory_dir(self) -> Path:
        return self.home / "memory"

    @property
    def preferences_dir(self) -> Path:
        """Owned by the user. The agent can read but never write here.

        归用户所有。agent 在这里可以读，但绝不能写。
        """
        return self.memory_dir / "preferences"

    @property
    def state_dir(self) -> Path:
        """Owned by the agent: notes, bookmarks, ledgers, proposals.

        归 agent 所有：笔记、书签、账本、提议。
        """
        return self.memory_dir / "state"

    @property
    def skills_dir(self) -> Path:
        return self.home / "skills"

    @property
    def workspace_dir(self) -> Path:
        """The only place shell/file tools may write.  shell 和文件工具唯一可以写的地方。"""
        return self.home / "workspace"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def run_dir(self) -> Path:
        return self.home / "run"

    @property
    def media_dir(self) -> Path:
        """Pictures the owner sent, stored by content hash.  主人发来的图片，按内容哈希存放。"""
        return self.home / "media"

    @property
    def artifacts_dir(self) -> Path:
        """Private, immutable snapshots of files published to the owner.

        发布给主人的文件的私有、不可变快照。
        """
        return self.home / "artifacts"

    @property
    def auth_dir(self) -> Path:
        """Sign-ins to MCP servers (`pa mcp login`), one private file each. Created by the first one.

        登录 MCP 服务器的凭据（`pa mcp login`），每个服务器一个私有文件。第一个登录时才创建。
        """
        return self.home / "mcp-auth"

    @property
    def vault_dir(self) -> Path:
        """The notes (Markdown files that Obsidian can open). Created when the first one is.

        笔记（Obsidian 能打开的 Markdown 文件）。第一篇笔记建好时才创建。
        """
        return self.home / "vault"

    @property
    def backups_dir(self) -> Path:
        """Copies of the database that `pa db backup` makes. Created when the first one is.

        `pa db backup` 做的数据库副本。第一份副本建好时才创建。
        """
        return self.home / "backups"

    @classmethod
    def resolve(cls, home: str | os.PathLike[str] | None = None) -> Paths:
        raw = home or os.environ.get("PA_HOME") or DEFAULT_HOME
        return cls(home=Path(raw).expanduser().resolve())

    def ensure(self) -> None:
        """Create the directory layout with owner-only permissions.

        用只有所有者可访问的权限，创建目录布局。
        """
        for directory in (
            self.home,
            self.memory_dir,
            self.preferences_dir,
            self.state_dir,
            self.skills_dir,
            self.workspace_dir,
            self.logs_dir,
            self.run_dir,
            self.media_dir,
            self.artifacts_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
            try:
                directory.chmod(0o700)
            except OSError:
                pass

    @property
    def private_files(self) -> list[Path]:
        """What holds the owner's secrets and conversations: the key file, the database with the
        write-ahead log SQLite keeps beside it, and the sign-ins to MCP servers.

        存放主人的秘密和对话的东西：密钥文件，数据库和 SQLite 放在它旁边的预写日志，以及登录 MCP 服务器
        的凭据。
        """
        beside = [self.db_file.with_name(self.db_file.name + suffix) for suffix in ("-wal", "-shm")]
        try:
            sign_ins = sorted(self.auth_dir.glob("*.json"))
        except OSError:
            sign_ins = []
        return [self.env_file, self.db_file, *beside, *sign_ins]

    def exposed_files(self) -> list[Path]:
        """The private files that other users can read.  其他用户能读到的那些私有文件。"""
        found = []
        for path in self.private_files:
            try:
                if stat.S_IMODE(path.stat().st_mode) & 0o077:
                    found.append(path)
            except OSError:
                continue  # not there (yet) / 还没有（或者不存在）
        return found

    def tighten(self) -> list[Path]:
        """Make the private files readable by their owner only. Returns the ones that were not.

        把私有文件改成只有所有者能读。返回那些没改成的。
        """
        changed = []
        for path in self.exposed_files():
            try:
                path.chmod(0o600)
            except OSError:
                continue
            changed.append(path)
        return changed

    def env_file_warnings(self) -> list[str]:
        """Human-readable problems with the `.env` file permissions (empty if fine).

        `.env` 文件权限方面，给人看的问题描述（没问题就是空）。
        """
        if not self.env_file.exists():
            return []
        mode = stat.S_IMODE(self.env_file.stat().st_mode)
        if mode & 0o077:
            return [
                f"{self.env_file} is readable by other users (mode {mode:04o}); run: chmod 600 {self.env_file}"
            ]
        return []
