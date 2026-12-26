"""`pa doctor`: find setup problems before they surface as confusing runtime failures.

`static_checks` never calls the network and never creates anything. `capability_checks` starts a
trivial process to find out whether the sandbox really isolates (it creates the sandbox's scratch
directories). `live_checks` makes two
real model calls (a few cents) to prove the parts that cannot be unit-tested: the API key, the
tool schemas, and replaying stored history (including encrypted reasoning) back to the API.

`pa doctor`：在配置问题变成让人困惑的运行时故障之前，把它们找出来。

`static_checks` 从不联网，也从不创建任何东西。`capability_checks` 会启动一个很简单的进程，来看沙箱是
不是真的隔离（它会创建沙箱的临时目录）。`live_checks` 会做两次真实的模型调用（几分钱），来证明那些没
法做单元测试的部分：API 密钥、工具的 schema，以及把保存的历史（包括加密的推理）重放给 API。
"""

from __future__ import annotations

import os
import shutil
import socket
import sqlite3
import stat
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from personal_agent.clock import get_tz, valid_zone
from personal_agent.config import Config, ConfigError, load_config, read_text_file
from personal_agent.db import SCHEMA_VERSION
from personal_agent.harness.endpoints import (
    DEFAULT_KEY_ENV,
    Endpoint,
    breakpoints_supported,
    is_native_openai,
    model_endpoint,
    supports_hosted_search,
    transcription_endpoint,
)
from personal_agent.harness.pricing import is_known
from personal_agent.maintenance import footprint, size
from personal_agent.memory.store import index_tokens
from personal_agent.paths import Paths
from personal_agent.presence import LOCK_NAME, EngineLock

if TYPE_CHECKING:
    from personal_agent.app import App
    from personal_agent.launchd import ServiceManager

Status = Literal["ok", "warn", "fail"]


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str = ""
    fix: str = ""


def _fts5_available() -> bool:
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        finally:
            conn.close()
    except sqlite3.OperationalError:
        return False
    return True


def _env_file_check(paths: Paths) -> Check:
    if not paths.env_file.exists():
        return Check("env file", "warn", "no .env file", "Run: pa init")
    try:
        read_text_file(paths.env_file)
    except ConfigError as exc:
        return Check("env file", "fail", str(exc), f"Save {paths.env_file} as UTF-8 text")
    if problems := paths.env_file_warnings():
        return Check("env file", "warn", problems[0])
    return Check("env file", "ok", "private (owner only)")


def _home_check(paths: Paths) -> Check:
    if not paths.home.is_dir():
        return Check("home", "fail", f"{paths.home} does not exist", "Run: pa init")
    mode = stat.S_IMODE(paths.home.stat().st_mode)
    if mode & 0o077:
        return Check(
            "home",
            "warn",
            f"{paths.home} is accessible by other users ({mode:04o})",
            f"chmod 700 {paths.home}",
        )
    return Check("home", "ok", str(paths.home))


def _key_check(paths: Paths, cfg: Config) -> Check:
    endpoint = model_endpoint(cfg.model)
    name = "OpenAI key" if endpoint.api_key_env == DEFAULT_KEY_ENV else "model key"
    return _endpoint_key_check(paths, name, endpoint)


def _endpoint_key_check(paths: Paths, name: str, endpoint: Endpoint) -> Check:
    if endpoint.key:
        return Check(name, "ok", f"{endpoint.api_key_env} is set")
    if not endpoint.missing_key:
        return Check(name, "warn", "no key, but a custom endpoint is configured")
    return Check(
        name,
        "fail",
        f"{endpoint.api_key_env} is not set",
        f"Put {endpoint.api_key_env}=... in {paths.env_file}",
    )


def _speech_checks(paths: Paths, cfg: Config) -> list[Check]:
    if not cfg.media.voice:
        return []
    endpoint = transcription_endpoint(cfg.model, cfg.media)
    routing = "independent" if cfg.media.transcribe_base_url else "inherited from model"
    return [
        _endpoint_key_check(paths, "speech key", endpoint),
        Check(
            "speech endpoint",
            "ok",
            f"{routing}; requires /audio/transcriptions support (not probed)",
        ),
    ]


def _model_checks(cfg: Config) -> list[Check]:
    checks = []
    for role, name in (("main model", cfg.model.main), ("fast model", cfg.model.fast)):
        if is_known(name):
            checks.append(Check(role, "ok", name))
        else:
            detail = f"{name}: no price on file, so cost estimates assume the highest rate"
            checks.append(Check(role, "warn", detail))
    checks.append(_tier_check(cfg))
    return checks


def _tier_check(cfg: Config) -> Check:
    """Whether the conversation with the owner runs in OpenAI's Fast mode: quicker, at twice the
    price. Only OpenAI's own Responses endpoint is asked for it, so a compatible server is told
    why it is not.

    和主人的对话是不是在 OpenAI 的 Fast 模式下跑：更快，价钱是两倍。只有 OpenAI 自己的 Responses
    端点才会被要求，所以兼容服务会被告知为什么没有。
    """
    model = cfg.model
    if model.service_tier not in ("fast", "priority"):
        return Check("service tier", "ok", "standard")
    if model.api != "responses" or not is_native_openai(model_endpoint(model).base_url):
        return Check(
            "service tier", "ok", "standard (Fast mode is only asked of OpenAI's own endpoint)"
        )
    return Check(
        "service tier",
        "ok",
        "Fast mode for conversations with you (twice the price); timers and background work stay standard",
    )


def _cache_check(cfg: Config) -> Check:
    """How the start of each request is laid out for the provider's prompt cache, and why. Nothing
    here is wrong when the answer is "one block of instructions": that is the layout every endpoint
    accepts, and it only loses the finer cache lifetimes.

    每个请求的开头，为服务商的提示词缓存怎么排布，以及为什么这样排。答案是“一整块指令”的时候，这里没有
    什么是错的：那是每个端点都接受的布局，只是少了更细的缓存寿命。
    """
    model = cfg.model
    if model.cache_layout == "layered":
        return Check(
            "prompt cache",
            "ok",
            f"layered, as set in config.toml: rules kept {model.cache_ttl}, notes 30m "
            "(the endpoint has to understand prompt_cache_breakpoint)",
        )
    why = ""
    if model.cache_layout == "classic":
        why = "set in config.toml"
    elif model.api != "responses":
        why = "the chat completions API has no cache breakpoints"
    elif not is_native_openai(model_endpoint(model).base_url):
        why = "not OpenAI's own endpoint"
    elif not breakpoints_supported(model.main):
        why = f"{model.main} does not take cache breakpoints"
    if why:
        return Check("prompt cache", "ok", f"one block of instructions ({why})")
    return Check(
        "prompt cache",
        "ok",
        f"layered: rules kept {model.cache_ttl}, notes 30m ({model.main})",
    )


def _timezone_check(cfg: Config) -> Check:
    zone = cfg.agent.timezone
    if not zone:
        return Check("timezone", "ok", f"detected: {get_tz(None)}")
    if valid_zone(zone):
        return Check("timezone", "ok", zone)
    return Check("timezone", "warn", f"unknown timezone {zone!r}; using the system's")


def _sqlite_check() -> Check:
    if _fts5_available():
        return Check("sqlite", "ok", f"{sqlite3.sqlite_version}, FTS5 available")
    return Check(
        "sqlite",
        "warn",
        f"{sqlite3.sqlite_version} without FTS5",
        "Memory search will be slower and less precise.",
    )


EMPTY_SPACE_WARN_BYTES = 50_000_000
"""A database is worth mentioning when this much of it, and half of it, is space deleted rows left."""


def _database_check(paths: Paths) -> Check:
    if not paths.db_file.exists():
        return Check("database", "warn", "not created yet", "Run: pa init")
    try:
        conn = sqlite3.connect(f"file:{paths.db_file}?mode=ro", uri=True)
        try:
            found = footprint(conn, paths.db_file, rows=False)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return Check("database", "fail", f"cannot open {paths.db_file.name}: {exc}")
    if found.schema > SCHEMA_VERSION:
        return Check(
            "database",
            "fail",
            f"schema v{found.schema} is newer than this program (v{SCHEMA_VERSION})",
            "Upgrade Qixu.",
        )
    if exposed := [path for path in paths.exposed_files() if path != paths.env_file]:
        names = ", ".join(path.name for path in exposed)
        return Check(
            "database",
            "warn",
            f"{names} can be read by other users",
            f"Run: pa init (it makes them private), or chmod 600 on {names}",
        )
    detail = f"schema v{found.schema}, {size(found.total_bytes)}"
    if (
        found.reclaimable_bytes >= EMPTY_SPACE_WARN_BYTES
        and found.reclaimable_bytes * 2 >= found.db_bytes
    ):
        return Check(
            "database",
            "warn",
            f"{detail}, over half of it is empty space ({size(found.reclaimable_bytes)})",
            "Stop the agent, then run: pa db vacuum",
        )
    return Check("database", "ok", detail)


def _preferences_check(paths: Paths) -> Check:
    unreadable = []
    files = sorted(paths.preferences_dir.glob("*")) if paths.preferences_dir.is_dir() else []
    for path in files:
        try:
            path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            unreadable.append(f"{path.name}: {exc}")
    if unreadable:
        return Check(
            "preferences",
            "fail",
            "; ".join(unreadable),
            "The agent refuses to run without being able to read your rules.",
        )
    return Check("preferences", "ok", str(paths.preferences_dir))


def _index_check(paths: Paths, cfg: Config) -> Check:
    """How full the memory index is: the one note every request carries, cut off after
    `memory.index_max_tokens`.

    记忆索引有多满：每个请求都带着的那一篇笔记，超过 `memory.index_max_tokens` 的部分会被切掉。
    """
    path = paths.state_dir / "MEMORY.md"
    try:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    except (OSError, UnicodeDecodeError) as exc:
        return Check("memory index", "warn", f"{path.name} cannot be read: {exc}")
    used, shown = index_tokens(text), cfg.memory.index_max_tokens
    detail = f"about {used:,} of the {shown:,} tokens that go with every request"
    if used > shown:
        return Check(
            "memory index",
            "warn",
            f"{detail}; the rest is cut off",
            "The tidy-up pass shortens it; or ask the agent to condense MEMORY.md",
        )
    if used >= shown * 0.8:
        return Check(
            "memory index",
            "warn",
            f"{detail}, nearly full",
            "The tidy-up pass shortens it; or ask the agent to condense MEMORY.md",
        )
    return Check("memory index", "ok", detail)


def static_checks(paths: Paths) -> list[Check]:
    """Everything that can be known from the home directory alone, in the order a person would
    look: the home, then its settings, then what the settings point at. It stops where there is
    nothing to read on (no home, a config that does not parse).

    只凭家目录就能知道的一切，按人会去看的顺序：先是家目录，再是它的设置，再是设置指向的东西。在没有
    东西可继续读的地方就停下（没有家目录、配置解析不了）。
    """
    # 最低版本由 pyproject.toml 设定
    python = Check("python", "ok", sys.version.split()[0])  # pyproject.toml sets the minimum
    home = _home_check(paths)
    if home.status == "fail":
        return [python, home]
    checks = [python, home, _env_file_check(paths)]

    try:
        cfg = load_config(paths)
    except ConfigError as exc:
        return [*checks, Check("config", "fail", str(exc), f"Fix {paths.config_file}")]
    where = str(paths.config_file) if paths.config_file.exists() else "defaults (no config.toml)"
    checks.append(Check("config", "ok", where))

    return [
        *checks,
        _key_check(paths, cfg),
        *_speech_checks(paths, cfg),
        *_model_checks(cfg),
        _cache_check(cfg),
        _timezone_check(cfg),
        _sqlite_check(),
        _database_check(paths),
        _preferences_check(paths),
        _index_check(paths, cfg),
    ]


PROBE_HOST = "example.com"


def _resolve_probe(name: str, timeout: float = 3.0) -> list[str]:
    """The addresses DNS gives for `name` on this machine; empty if it cannot be resolved in time.

    DNS 在这台机器上给出的 `name` 的地址；如果没能及时解析出来，就是空。
    """
    found: list[str] = []

    def work() -> None:
        try:
            found.extend(
                sorted(
                    {str(a[4][0]) for a in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM)}
                )
            )
        except OSError:
            pass

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(timeout)
    return list(found)


def _sandbox_check(paths: Paths, cfg: Config) -> Check:
    from personal_agent.security.sandbox import SandboxProvider

    if not cfg.tools.shell:
        return Check("shell", "ok", "switched off in config.toml")
    sandbox, reason = SandboxProvider(paths, cfg.sandbox).resolve()
    if sandbox is None:
        return Check(
            "shell sandbox",
            "warn",
            f"the shell tool is off: {reason}",
            "On macOS the built-in sandbox needs /usr/bin/sandbox-exec; elsewhere install "
            f"Docker and run `docker pull {cfg.sandbox.image}`.",
        )
    if sandbox.name == "none":
        return Check(
            "shell sandbox", "warn", sandbox.describe(), "Remove backend = none to isolate it."
        )
    return Check("shell sandbox", "ok", sandbox.describe())


def _secret_checks(paths: Paths, cfg: Config) -> list[Check]:
    checks = []
    for name, secret in cfg.secrets.items():
        if os.environ.get(secret.env):
            hosts = ", ".join(secret.hosts)
            checks.append(
                Check(f"secret {name}", "ok", f"{secret.env} is set; sent only to {hosts}")
            )
        else:
            checks.append(
                Check(
                    f"secret {name}",
                    "warn",
                    f"{secret.env} is not set, so {{{{secret:{name}}}}} will not work",
                    f"Put {secret.env}=... in {paths.env_file}",
                )
            )
    return checks


def capability_checks(paths: Paths) -> list[Check]:
    """What the agent will be able to do on this machine: sandbox, secrets for the web tools.

    agent 在这台机器上将能做什么：沙箱、给 web 工具用的密钥。
    """
    try:
        cfg = load_config(paths)
    except ConfigError:
        return []  # static_checks reports the broken config / static_checks 会报告配置坏了
    return [
        _sandbox_check(paths, cfg),
        *_web_checks(cfg),
        *_skills_checks(paths, cfg),
        *_mcp_checks(paths, cfg),
        *_obsidian_checks(paths, cfg),
        *_plugin_checks(cfg),
        *_channel_checks(paths, cfg),
        *_chat_page_checks(paths, cfg),
        *_webhook_checks(paths, cfg),
        *_service_checks(paths),
        *_service_reach_checks(paths, cfg),
        *_secret_checks(paths, cfg),
    ]


def _service_checks(paths: Paths, manager: ServiceManager | None = None) -> list[Check]:
    """The background service, if one was installed for this home: loaded, still pointing at a
    program that exists, and not somewhere macOS keeps background jobs out of.

    后台服务，如果为这个家目录装了的话：是否已加载、是否仍然指向一个存在的程序、是否放在 macOS 不让
    后台任务待的地方。
    """
    platform = sys.platform
    if platform != "darwin":
        return []
    from personal_agent.launchd import ServiceError, ServiceManager, protected_folder

    manager = manager or ServiceManager(paths)
    if not manager.plist_file.exists():
        return []  # nobody asked for one: nothing to report / 没人要求装一个：没什么可报告的
    python = manager.installed_python()
    if python is None:
        return [
            Check(
                "background service",
                "warn",
                f"{manager.plist_file} is not a job file this version wrote",
                "Run: pa service install",
            )
        ]
    if not os.path.exists(python):
        return [
            Check(
                "background service",
                "warn",
                f"it runs {python}, which no longer exists",
                "Run: pa service install (from where the agent is installed now)",
            )
        ]
    if folder := protected_folder(python):
        return [
            Check(
                "background service",
                "warn",
                f"it runs {python}, in your {folder} folder; macOS keeps background jobs out of it",
                "Move the project elsewhere (or `uv tool install .`), then: pa service install",
            )
        ]
    try:
        status = manager.status()
    except ServiceError as exc:
        return [Check("background service", "warn", str(exc))]
    if not status.loaded:
        return [
            Check(
                "background service",
                "warn",
                "installed, but not loaded (it loads at your next login)",
                "Run: pa service install",
            )
        ]
    if status.pid is None:
        return [
            Check(
                "background service",
                "warn",
                f"loaded but not running ({status.state or 'unknown'}; last exit {status.last_exit})",
                "See why: pa service logs --launchd",
            )
        ]
    return [Check("background service", "ok", f"running (pid {status.pid})")]


def _service_reach_checks(
    paths: Paths, cfg: Config, manager: ServiceManager | None = None
) -> list[Check]:
    """Notes the background service cannot read: a knowledge base or an Obsidian vault in a folder
    macOS keeps background jobs out of (Downloads, Documents, Desktop, iCloud Drive).

    A program started in a terminal reads there with the terminal's permission; one started by
    launchd gets "Operation not permitted" and is not asked. So this only matters once a service
    was installed for this home.

    后台服务读不到的笔记：知识库，或者 Obsidian 仓库，放在 macOS 不让后台任务进去的文件夹里（下载、
    文稿、桌面、iCloud 云盘）。在终端里启动的程序，借终端的权限读那里；launchd 启动的会得到
    "Operation not permitted"，而且没有人会问。所以只有为这个家目录装了服务之后，它才有关系。
    """
    if sys.platform != "darwin":
        return []
    from personal_agent.launchd import ServiceManager, protected_folder

    manager = manager or ServiceManager(paths)
    if not manager.plist_file.exists():
        return []
    places = []
    if cfg.vault.enabled and cfg.vault.path:
        places.append(("knowledge base", cfg.vault.path))
    if cfg.obsidian.enabled and cfg.obsidian.vault:
        places.append(("Obsidian vault", cfg.obsidian.vault))
    return [
        Check(
            f"background service and the {what}",
            "warn",
            f"the {what} is in your {folder} folder; macOS keeps background jobs out of it",
            "Move it elsewhere (for Obsidian: Manage vaults), or run `pa serve` in a terminal "
            "instead of the service",
        )
        for what, path in places
        if (folder := protected_folder(path))
    ]


def _skills_checks(paths: Paths, cfg: Config) -> list[Check]:
    from personal_agent.skills.store import SkillStore

    if not cfg.skills.enabled:
        return [Check("skills", "ok", "switched off in config.toml")]
    scan = SkillStore(paths, cfg.skills).scan()
    skipped = [p for p in scan.problems if p.fatal]
    warned = [p for p in scan.problems if not p.fatal]
    if not scan.skills and not skipped:
        return [
            Check(
                "skills",
                "ok",
                "none installed",
                "`pa init` adds the starter skills; `pa skills install <folder or https address>` adds more.",
            )
        ]
    detail = f"{len(scan.skills)} installed"
    if warned:
        detail += f", {len(warned)} warning(s)"
    if skipped:
        shown = "; ".join(f"{p.folder}: {p.message}" for p in skipped[:3])
        return [
            Check("skills", "warn", f"{detail}, {len(skipped)} skipped ({shown})", "Run: pa skills")
        ]
    return [Check("skills", "ok", detail)]


def _reviewed_tool_counts(paths: Paths) -> dict[str, int]:
    """How many MCP tools the owner has reviewed, per server (read-only; empty if unknowable).

    主人审阅过多少个 MCP 工具，按服务器统计（只读；无从得知就是空）。
    """
    if not paths.db_file.exists():
        return {}
    try:
        conn = sqlite3.connect(f"file:{paths.db_file}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT server, COUNT(*) FROM mcp_pins GROUP BY server").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return {}
    return {str(server): int(count) for server, count in rows}


def _mcp_checks(paths: Paths, cfg: Config) -> list[Check]:
    """MCP servers are programs or services the owner chose: say what would stop them working.

    MCP 服务器是主人选的程序或服务：说明什么会让它们没法工作。
    """
    if not cfg.mcp.servers:
        return []  # nothing configured, nothing to report / 没有配置，没什么可报告的
    if not cfg.mcp.enabled:
        return [Check("mcp", "ok", "switched off in config.toml")]
    reviewed = _reviewed_tool_counts(paths)
    checks: list[Check] = []
    for server in cfg.mcp.servers:
        label = f"mcp {server.name}"
        if not server.enabled:
            checks.append(Check(label, "ok", "switched off"))
            continue
        problems: list[str] = []
        hints: list[str] = []
        if server.transport == "stdio" and not shutil.which(
            os.path.expanduser(server.command or "")
        ):
            problems.append(f"the program {server.command!r} was not found")
            hints.append("Install it, or fix `command` in config.toml.")
        missing = [name for name in server.referenced_env() if not os.environ.get(name)]
        if missing:
            problems.append(f"{', '.join(missing)} is not set")
            hints.append(f"Put {missing[0]}=... in {paths.env_file}")
        count = reviewed.get(server.name, 0)
        # A local row count cannot establish current tool or catalog access.
        # 同名历史记录不能证明当前工具或目录仍有权限。
        if count:
            reviewed_text = f"{count} local tool review record(s)"
        elif server.pin == "auto":
            reviewed_text = "automatic tool review configured"
        else:
            reviewed_text = "no tool review records"
            if server.resources:
                reviewed_text += ", catalog access separate"
                hints.append("Check catalog permissions with pa mcp list.")
            if problems or not server.resources:
                problems.append("its tools have not been reviewed locally")
            hints.append(f"Review tools with pa mcp trust {server.name}.")
        signed_in = False
        if server.auth == "oauth":
            from personal_agent.plugins.mcp_auth import FileTokenStorage, token_file

            signed_in = FileTokenStorage(token_file(paths.auth_dir, server.name)).signed_in()
            if not signed_in:
                problems.append("it asks for a sign-in that has not been made")
                hints.append(f"Run: pa mcp login {server.name}")
        key = os.environ.get(server.oauth_private_key_env or "")
        if server.auth == "client_credentials" and key:
            # A key pasted into .env with its line breaks lost is found out here, not at 3 a.m.
            # 粘进 .env 时丢了换行的密钥，在这里发现，而不是半夜三点。
            from personal_agent.plugins.mcp_auth import pem_text, signing_algorithm
            from personal_agent.plugins.mcp_conn import McpStartError

            try:
                signing_algorithm(pem_text(key))
            except McpStartError as exc:
                problems.append(f"{server.oauth_private_key_env}: {exc}")
                hints.append("Write the key's line breaks as \\n in .env.")
        if problems:
            checks.append(Check(label, "warn", "; ".join(problems), " ".join(hints)))
        else:
            sign_in_text = (
                "; credentials stored locally, unverified"
                if signed_in
                else "; client credentials configured"
                if server.auth == "client_credentials"
                else ""
            )
            detail = f"{server.transport}; {reviewed_text}{sign_in_text}; connection not probed"
            checks.append(Check(label, "ok", detail, " ".join(hints)))
    if cfg.mcp.client_metadata_url:
        checks.append(_client_id_check(cfg))
    return checks


def _client_id_check(cfg: Config) -> Check:
    """Whether the address named as the agent's client ID document is one this agent serves.

    作为 agent 客户端 ID 文档写下的那个地址，是不是这个 agent 自己提供的。
    """
    from personal_agent.plugins.mcp_auth import CLIENT_METADATA_PATH

    named = cfg.mcp.client_metadata_url or ""
    if not cfg.web.public_url:
        return Check(
            "mcp client id",
            "warn",
            f"{named} is named as the agent's client ID document, but the web page has no "
            "public_url, so nothing serves it",
            "Set [web] public_url (on Railway, this is automatic), or clear [mcp] client_metadata_url.",
        )
    served = cfg.web.public_url.rstrip("/") + CLIENT_METADATA_PATH
    if named.rstrip("/") != served:
        return Check(
            "mcp client id",
            "warn",
            f"the web page serves the client ID document at {served}, not at {named}",
            f"Set [mcp] client_metadata_url = {served!r}.",
        )
    return Check("mcp client id", "ok", f"served by the web page at {named}")


def _obsidian_checks(paths: Paths, cfg: Config) -> list[Check]:
    """The way to the owner's Obsidian: what is in place, and what would stop it working.

    通向主人的 Obsidian 的路：什么已经就位，什么会让它没法工作。
    """
    if not cfg.obsidian.enabled:
        return []  # nobody asked for it: nothing to report / 没人要求用它：没什么可报告的
    from personal_agent.obsidian import skills
    from personal_agent.obsidian.connector import Connector

    own = Path(cfg.vault.path) if cfg.vault.path else paths.vault_dir
    connector = Connector(cfg.obsidian, cfg.vault, own_folder=own if cfg.vault.enabled else None)
    checks = [
        Check(f"obsidian {found.name}", found.status, found.detail, found.fix)
        for found in connector.findings()
    ]
    have = skills.present(paths)
    if have:
        checks.append(Check("obsidian skills", "ok", ", ".join(have)))
    else:
        checks.append(
            Check(
                "obsidian skills",
                "warn",
                "the official skills are not installed",
                "Run: pa obsidian connect",
            )
        )
    return checks


def _approved_senders(paths: Paths, channel: str) -> int | None:
    """How many accounts are approved on `channel` (None if the database cannot say).

    `channel` 上有多少个账号被批准了（数据库说不出来就是 None）。
    """
    if not paths.db_file.exists():
        # 还什么都没运行过，所以不可能有人被批准
        return 0  # nothing has run yet, so nobody can have been approved
    try:
        conn = sqlite3.connect(f"file:{paths.db_file}?mode=ro", uri=True, timeout=1.0)
        try:
            row = conn.execute(
                "SELECT COUNT(*) FROM senders WHERE channel = ?", (channel,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else 0


def _channel_checks(paths: Paths, cfg: Config) -> list[Check]:
    """Chat channels: is what they need there, and will unprompted messages have somewhere to go?

    聊天渠道：它们需要的东西在不在，主动发出的消息有没有地方可去？
    """
    checks: list[Check] = []
    telegram = cfg.telegram
    if telegram.enabled:
        if not os.environ.get(telegram.token_env):
            checks.append(
                Check(
                    "telegram",
                    "fail",
                    f"enabled, but {telegram.token_env} is not set",
                    f"Create a bot with @BotFather and put {telegram.token_env}=... in {paths.env_file}",
                )
            )
        else:
            approved = _approved_senders(paths, "telegram")
            if approved == 0:
                checks.append(
                    Check(
                        "telegram",
                        "warn",
                        "the token is set, but no Telegram account is approved yet",
                        "Start `pa serve`, message your bot, then run "
                        "`pa channels approve telegram CODE` with the code it sends back.",
                    )
                )
            else:
                checks.append(
                    Check(
                        "telegram",
                        "ok",
                        "token set"
                        + (f"; {approved} account(s) approved" if approved else "")
                        + (
                            f"; via proxy {telegram.proxy.split('@')[-1]}" if telegram.proxy else ""
                        ),
                    )
                )
        if cfg.media.voice and shutil.which("ffmpeg") is None:
            checks.append(
                Check(
                    "voice notes",
                    "warn",
                    "Telegram voice notes are Ogg/Opus, which the speech API's documented formats "
                    "leave out, and ffmpeg (which converts them) is not installed",
                    "brew install ffmpeg   (or set [media] voice = false)",
                )
            )
    dingtalk = cfg.dingtalk
    if dingtalk.enabled:
        missing = [
            name
            for name in (dingtalk.client_id_env, dingtalk.client_secret_env)
            if not os.environ.get(name, "").strip()
        ]
        if missing:
            checks.append(
                Check(
                    "dingtalk",
                    "fail",
                    "enabled, but missing " + ", ".join(missing),
                    f"Put the application credentials in {paths.env_file}; see docs/DINGTALK.md.",
                )
            )
        else:
            approved = _approved_senders(paths, "dingtalk")
            checks.append(
                Check(
                    "dingtalk",
                    "ok" if approved else "warn",
                    f"credentials set; {approved} account(s) approved; connection not probed",
                    "Run `pa channels test dingtalk` to check gateway authentication. "
                    "Start `pa serve`, message the private bot, then "
                    "`pa channels approve dingtalk CODE`.",
                )
            )
    if cfg.feishu.enabled:
        from personal_agent.channels.feishu.config import REQUIRED_ENV

        missing = [name for name in REQUIRED_ENV if not os.environ.get(name, "").strip()]
        checks.append(
            Check(
                "feishu",
                "fail" if missing else "ok",
                "enabled, but missing " + ", ".join(missing)
                if missing
                else "private owner binding configured",
                "See docs/FEISHU.md and use `pa channels test feishu` to check gateway authentication.",
            )
        )
    notify = cfg.notify.channel
    known = (
        {"cli", "auto"}
        | ({"telegram"} if telegram.enabled else set())
        | ({"web"} if cfg.web.enabled else set())
        | ({"dingtalk"} if dingtalk.enabled else set())
        | ({"feishu"} if cfg.feishu.enabled else set())
    )
    if notify not in known:
        if cfg.plugins.enabled and notify not in {"telegram", "web", "dingtalk", "feishu"}:
            # Doctor does not run plugin code, so it cannot see which channels they offer.
            # doctor 不运行插件代码，所以看不到它们提供了哪些渠道。
            checks.append(
                Check(
                    "notify channel",
                    "warn",
                    f"[notify] channel = {notify!r} is not a built-in channel; it works only if "
                    "an enabled plugin provides it",
                    "`pa plugins` lists the channels the plugins offer.",
                )
            )
        else:
            checks.append(
                Check(
                    "notify channel",
                    "warn",
                    f"[notify] channel = {notify!r}, but no such channel is switched on",
                    "Messages the agent sends on its own would wait for a channel that never "
                    "runs. Enable it in config.toml or pick another.",
                )
            )
    return checks


LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _open_to_other_devices(host: str) -> bool:
    return host not in LOOPBACK_HOSTS


def _is_https(url: str | None) -> bool:
    return url is not None and url.startswith("https://")


def _public_host(url: str) -> str:
    from urllib.parse import urlsplit

    return (urlsplit(url).hostname or "").lower()


def _live_count(paths: Paths, query: str) -> int | None:
    """One number from the database (read-only), or None if it cannot be had (no database yet, an
    older schema).

    数据库里的一个数字（只读），拿不到就是 None（还没有数据库，或者表结构太旧）。
    """
    if not paths.db_file.exists():
        return 0
    try:
        conn = sqlite3.connect(f"file:{paths.db_file}?mode=ro", uri=True, timeout=1.0)
        try:
            row = conn.execute(query, (time.time(),)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return int(row[0]) if row else 0


def _port_check(name: str, paths: Paths, host: str, port: int) -> Check | None:
    """Can `pa serve` take this address? Asked only while nothing is running the agent: a running
    agent holds its own ports.

    `pa serve` 能用这个地址吗？只有在没有东西在运行 agent 的时候才问：一个正在运行的 agent 自己占着
    它的端口。
    """
    import ipaddress

    if EngineLock.is_taken(paths.run_dir / LOCK_NAME):
        return None
    try:
        family = socket.AF_INET6 if ipaddress.ip_address(host).version == 6 else socket.AF_INET
    except ValueError:
        family = socket.AF_INET  # "localhost"
    probe = socket.socket(family, socket.SOCK_STREAM)
    try:
        # 和服务器一样
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as the server does
        probe.bind((host, port))
    except OSError as exc:
        return Check(
            f"{name} port",
            "warn",
            f"{host}:{port} cannot be used: {exc.strerror or exc}",
            f"Stop the program that uses it, or choose another port under [{name}] in config.toml.",
        )
    finally:
        probe.close()
    return None


def _chat_page_checks(paths: Paths, cfg: Config) -> list[Check]:
    """The chat page: where it can be reached from, and whether any browser is paired.

    聊天页面：从哪里可以访问，以及有没有配对过的浏览器。
    """
    web = cfg.web
    if not web.enabled:
        return []
    where = f"{web.host}:{web.port}"
    public = web.public_url
    if _open_to_other_devices(web.host) and not _is_https(public):
        checks = [
            Check(
                "chat page",
                "warn",
                f"listening on {where}: other devices on the network can reach it, and without "
                "HTTPS what you type and read can be seen on the way",
                'Keep host = "127.0.0.1" and put HTTPS in front, for example '
                f"`tailscale serve --bg {web.port}`, then set public_url.",
            )
        ]
    elif public and not _is_https(public) and _public_host(public) not in LOOPBACK_HOSTS:
        checks = [
            Check(
                "chat page",
                "warn",
                f"public_url {public} is not https: the browser will not keep a Secure cookie "
                "and the traffic is readable",
                "Use the https address of your proxy (Tailscale Serve gives one).",
            )
        ]
    else:
        reach = f"reached as {public}" if public else "this computer only"
        checks = [Check("chat page", "ok", f"on {where}; {reach}")]
    paired = _live_count(
        paths, "SELECT COUNT(*) FROM web_sessions WHERE revoked_at IS NULL AND expires_at > ?"
    )
    if paired == 0:
        checks.append(
            Check(
                "chat page browsers",
                "warn",
                "no browser is paired yet",
                "Run `pa web pair` and open the link in the browser (the page cannot be used before).",
            )
        )
    elif paired:
        checks.append(Check("chat page browsers", "ok", f"{paired} paired"))
    if port := _port_check("web", paths, web.host, web.port):
        checks.append(port)
    return checks


def _webhook_checks(paths: Paths, cfg: Config) -> list[Check]:
    """Webhooks: is every route's secret there and strong enough, and how is the listener exposed?

    Webhook：每条路由的密钥在不在、够不够强，监听器是怎么暴露出去的？
    """
    from personal_agent.channels.webhooks.service import route_secret

    hooks = cfg.webhooks
    if not hooks.enabled:
        return []
    if not hooks.routes:
        return [
            Check(
                "webhooks",
                "warn",
                "switched on, but there is no route, so nothing listens",
                "Add [webhooks.routes.NAME] to config.toml (scheme, secret_env, prompt).",
            )
        ]
    checks: list[Check] = []
    for name, route in hooks.routes.items():
        key, problem = route_secret(route, os.environ)
        label = f"webhook {name}"
        if key is None:
            fix = f"Run `pa webhooks secret {name}` and put the line it prints in {paths.env_file}."
            checks.append(Check(label, "fail", f"{problem}; deliveries are refused", fix))
        else:
            detail = f"{route.scheme}; secret set"
            if route.events:
                detail += f"; only {', '.join(route.events)}"
            checks.append(Check(label, "ok", detail))
    where = f"{hooks.host}:{hooks.port}"
    public = hooks.public_url
    if _open_to_other_devices(hooks.host) and not _is_https(public):
        checks.append(
            Check(
                "webhook listener",
                "warn",
                f"listening on {where} without HTTPS: deliveries are signed, but their content "
                "travels in the clear",
                'Put a tunnel or proxy with HTTPS in front and keep host = "127.0.0.1".',
            )
        )
    elif public and not _is_https(public) and _public_host(public) not in LOOPBACK_HOSTS:
        checks.append(
            Check(
                "webhook listener",
                "warn",
                f"public_url {public} is not https: the content of deliveries is readable on the way",
                "Use the https address of your tunnel.",
            )
        )
    elif not public:
        checks.append(
            Check(
                "webhook listener",
                "ok",
                f"on {where}; reachable from this computer only (set public_url once a tunnel "
                "exposes it)",
            )
        )
    else:
        checks.append(Check("webhook listener", "ok", f"on {where}; reached as {public}"))
    if port := _port_check("webhooks", paths, hooks.host, hooks.port):
        checks.append(port)
    return checks


def _plugin_checks(cfg: Config) -> list[Check]:
    """Plugins are code the owner switched on: say if one that is enabled is not even installed.
    (Loading them is `pa plugins`' job; doctor does not run plugin code.)

    插件是主人打开的代码：如果一个已启用的插件根本没装，就说出来。（加载它们是 `pa plugins` 的事；
    doctor 不运行插件代码。）
    """
    if not cfg.plugins.enabled:
        return []
    from personal_agent.plugins.registry import installed

    present = installed()
    checks = []
    for name in dict.fromkeys(cfg.plugins.enabled):
        if name in present:
            checks.append(Check(f"plugin {name}", "ok", f"installed ({present[name].value})"))
        else:
            checks.append(
                Check(
                    f"plugin {name}",
                    "warn",
                    "switched on in config.toml, but no installed package provides it",
                    f"Install the package, or remove {name!r} from [plugins] enabled.",
                )
            )
    return checks


def _web_checks(cfg: Config) -> list[Check]:
    import ipaddress

    tools = [
        name
        for name, on in (
            ("web_fetch", cfg.tools.web_fetch),
            ("http_request", cfg.tools.http_request),
        )
        if on
    ]
    if cfg.tools.web_search == "off":
        search = "off"
    elif cfg.model.api != "responses":
        search = "unavailable (needs model.api = responses)"
    elif not supports_hosted_search(cfg.model):
        search = "unavailable (endpoint has not enabled hosted search support)"
    else:
        search = cfg.tools.web_search
    checks = [Check("web", "ok", f"tools: {', '.join(tools) or 'none'}; hosted search: {search}")]

    if tools:
        checks.extend(_fake_ip_check(cfg))

    broad: list[str] = []
    for entry in cfg.net.allow_private:
        try:
            network = ipaddress.ip_network(entry.strip(), strict=False)
        except ValueError:
            continue  # a host name / 一个主机名
        if network.num_addresses > 65_536:
            broad.append(entry)
    if broad:
        checks.append(
            Check(
                "private network access",
                "warn",
                f"net.allow_private opens very large ranges ({', '.join(broad)})",
                "List only the hosts or small networks the agent needs, such as 192.168.1.0/24.",
            )
        )
    elif cfg.net.allow_private:
        checks.append(
            Check("private network access", "ok", f"allowed: {', '.join(cfg.net.allow_private)}")
        )
    return checks


def _fake_ip_check(cfg: Config) -> list[Check]:
    """A VPN/proxy in fake-IP mode makes every public name resolve to 198.18.x.x, which the network
    gate refuses by default: all web tools would fail. Say so, with the fix and its price.

    处于 fake-IP 模式的 VPN 或代理，会让每个公开域名都解析成 198.18.x.x，而网络闸门默认拒绝这个地址：
    所有 web 工具都会失败。要说明这一点，连同解决办法和它的代价。
    """
    import ipaddress

    from personal_agent.security.ssrf import FAKE_IP_NETWORK as fake_net
    from personal_agent.security.ssrf import NetPolicy

    fake = []
    for text in _resolve_probe(PROBE_HOST):
        try:
            if ipaddress.ip_address(text) in fake_net:
                fake.append(text)
        except ValueError:
            continue
    if not fake:
        return []
    policy = NetPolicy.from_config(cfg.net)
    if all(policy.check(PROBE_HOST, ipaddress.ip_address(a)) is None for a in fake):
        return [
            Check(
                "proxy fake-IP DNS",
                "ok",
                f"a VPN/proxy tool answers DNS with {fake_net} addresses; [net] allow_private allows it",
            )
        ]
    return [
        Check(
            "proxy fake-IP DNS",
            "warn",
            f"{PROBE_HOST} resolves to {fake[0]}: a VPN/proxy tool is answering DNS in fake-IP mode, "
            "so web_fetch and http_request refuse every site",
            f'Add "{fake_net}" to [net] allow_private in config.toml (the proxy then decides where '
            "connections really go and the agent cannot check the destination itself), or turn "
            "fake-IP mode off.",
        )
    ]


LIVE_PROMPTS = (
    "This is a connectivity self-test. Use the memory tool to view /memories, then reply with the "
    "single word READY.",
    "Second self-test turn. In one short sentence, say what I asked you to do in my previous message.",
)


async def live_checks(app: App) -> list[Check]:
    """Two real turns on a throwaway session. Costs a few cents.

    Turn 1 proves the key, the model name and the tool schemas. Turn 2 replays the stored
    history, including reasoning items, back to the API, which is the part a stateless
    (`store = false`) setup can get wrong.

    在一个用完即弃的会话上做两次真实的回合。要花几分钱。

    第 1 回合证明密钥、模型名和工具的 schema。第 2 回合把保存的历史（包括推理条目）重放给 API，这是
    无状态（`store = false`）的配置容易出错的地方。
    """
    from personal_agent.core.events import Kind, NewEvent
    from personal_agent.core.worker import Worker

    checks: list[Check] = []
    session = f"doctor-{int(app.clock.now())}"
    worker = Worker(app)
    total = 0.0
    for number, prompt in enumerate(LIVE_PROMPTS, start=1):
        app.inbox.add(
            NewEvent(source="cli", kind=Kind.MESSAGE, session_key=session, payload={"text": prompt})
        )
        result = await worker.run_once(session_key=session, on_failure="drop")
        name = f"live turn {number}"
        if result is None or result.failure is not None or result.outcome is None:
            detail = result.failure.summary if result and result.failure else "no run happened"
            hint = (result.failure.user_hint if result and result.failure else None) or ""
            checks.append(Check(name, "fail", detail, hint))
            break
        run = app.runs.get(result.outcome.run_id)
        if run is None:
            checks.append(Check(name, "fail", "the run left no record in the database"))
            break
        total += run.cost_usd
        detail = (
            f"{run.requests} model calls, {run.tool_calls} tool calls, about ${run.cost_usd:.4f}"
        )
        if result.outcome.status != "completed":
            checks.append(Check(name, "fail", f"run ended as {result.outcome.status}: {detail}"))
            break
        if number == 1 and run.tool_calls == 0:
            checks.append(Check(name, "warn", f"the model did not call the memory tool; {detail}"))
        else:
            checks.append(Check(name, "ok", detail))
    else:
        checks.append(
            Check(
                "history replay",
                "ok",
                f"stored history was accepted by the API; total about ${total:.4f}",
            )
        )

    app.sessions.clear(session)
    for message in app.outbox.recent(status="pending"):
        if message.session_key == session:
            app.outbox.cancel(message.id)
    return checks
