"""Where commands run.

A policy decides *whether* a command may run; a sandbox limits what it can do when it does.
Both are needed and neither replaces the other: a guard that reads the command text is trivially
bypassed by a command that builds another command, but a process that is not allowed to read
your keys, write outside its workspace or open a network connection cannot do those things however
it was talked into running.

Backends, all behind `Sandbox.execute(command) -> ExecResult`:

- `seatbelt` (macOS): `sandbox-exec` with a `(deny default)` profile. Reads are limited to system
  and tool directories plus the workspace, writes to the workspace and two scratch directories,
  and there is no network at all.
- `docker`: a throwaway container with no network, a read-only root, no capabilities and only the
  workspace mounted. You provide the image (we never pull one for you).
- `none`: no isolation; commands run as you.

The child gets a tiny fixed environment. API keys and the rest of your environment are never
passed on.

命令在哪里运行。

策略决定一条命令*能不能*运行；沙箱则限制它运行时能做什么。两者都需要，谁也不能替代谁：一个读命令文本
的守卫，很容易被一条拼出另一条命令的命令绕过，但一个不被允许读你的密钥、不被允许写工作区之外、也不被
允许建立网络连接的进程，不管它是怎么被说服去运行的，都做不了这些事。

后端，全都在 `Sandbox.execute(command) -> ExecResult` 后面：

- `seatbelt`（macOS）：带 `(deny default)` profile 的 `sandbox-exec`。读取限定在系统和工具目录加工作
  区，
写入限定在工作区和两个临时目录，完全没有网络。
- `docker`：一个用完即弃的容器，没有网络，根文件系统只读，没有任何 capability，只挂载工作区。镜像由
  你提供（我们从不替你拉取）。
- `none`：没有隔离；命令以你的身份运行。

子进程拿到的是一个很小的固定环境。API 密钥和你环境里的其余东西，绝不会传下去。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from personal_agent.config import SandboxConfig
from personal_agent.paths import Paths

DEFAULT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
_CS_DARWIN_USER_TEMP_DIR = 65537  # not exported by Python's os module / Python 的 os 模块没有导出它
STREAM_CAP = 256_000
"""Bytes kept per stream; the rest is read and thrown away so the process never blocks on a full pipe."""
SHELL = "/bin/sh"
# ulimit -f counts 512-byte blocks: refuse to create files bigger than 256 MB; no core dumps.
# ulimit -f 按 512 字节的块计数：拒绝创建大于 256 MB 的文件；不产生 core dump。
LIMITS = "ulimit -c 0; ulimit -f 524288 2>/dev/null; "


@dataclass(frozen=True)
class ExecResult:
    exit_code: int | None
    """None when the command was killed (timeout) or could not start."""
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    truncated: bool = False
    duration_s: float = 0.0
    error: str | None = None
    """The sandbox itself failed (not the command): nothing ran."""


@dataclass(frozen=True)
class Probe:
    ok: bool
    detail: str


class Sandbox(Protocol):
    name: str

    async def execute(self, command: str, *, timeout_s: float) -> ExecResult: ...

    def probe(self) -> Probe:
        """Run a trivial command inside the sandbox: does isolation actually work here?

        在沙箱里运行一条很简单的命令：隔离在这里真的有效吗？
        """
        ...

    def describe(self) -> str:
        """One line for `pa doctor`: what this sandbox allows.

        给 `pa doctor` 的一行：这个沙箱允许什么。
        """
        ...


# ---- shared plumbing ---------------------------------------------------------------------
# ---- 共用的管道 ----
def child_env(home: Path, tmp: Path) -> dict[str, str]:
    """The only environment a sandboxed command sees. Never a copy of ours.

    沙箱里的命令能看到的唯一环境。绝不是我们环境的副本。
    """
    return {
        "PATH": DEFAULT_PATH,
        "HOME": str(home),
        "TMPDIR": str(tmp),
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
        "TERM": "dumb",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "PAGER": "cat",
        "NO_COLOR": "1",
    }


class _Sink:
    """Collects a stream up to a cap. What was read stays available even if we stop waiting.

    把一个流收集起来，直到上限。读到的部分，即使我们不再等了，也仍然保留。
    """

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.data = bytearray()
        self.truncated = False

    async def drain(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(65_536):
            room = self.cap - len(self.data)
            if room > 0:
                self.data += chunk[:room]
            if len(chunk) > room:
                self.truncated = True

    def text(self) -> str:
        return bytes(self.data).decode("utf-8", "replace")


PIPE_GRACE_S = 1.0
"""How long to drain output after the command's process group has been stopped. Cleanup never
depends on whether a background process kept its output pipes open."""


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


async def _exited(proc: asyncio.subprocess.Process) -> None:
    """Return once the process itself has ended, whether or not its output pipes are still open.

    `proc.wait()` is not that before Python 3.12: it also waits for the pipes to close, so a
    command that leaves a background job behind (`(sleep 60 &); echo started`) would be waited
    for until the timeout. The exit status is known as soon as the child is reaped, so ask for it.

    进程本身结束之后就返回，不管它的输出管道是不是还开着。

    在 Python 3.12 之前，`proc.wait()` 不是这样：它还会等管道关闭，所以一条留下后台任务的命令
    （`(sleep 60 &); echo started`），会一直被等到超时。子进程一旦被回收，退出状态就知道了，所以直接
    去要它。
    """
    pause = 0.001
    while proc.returncode is None:
        await asyncio.sleep(pause)
        pause = min(pause * 2, 0.05)


async def _finish_process(
    proc: asyncio.subprocess.Process,
    readers: list[asyncio.Task[None]],
    on_stop: Callable[[], Awaitable[None]] | None,
) -> None:
    """Stop the whole job and reap it on every exit path, including a cancelled caller.

    停掉整个任务并回收它，每条退出路径上都这样做，包括被取消的调用方。
    """
    _kill_group(proc)
    try:
        if on_stop is not None:
            # 比如销毁容器，而不只是它本地的 Docker 客户端
            await on_stop()  # e.g. destroy the container, not just its local Docker client
    finally:
        _, pending = await asyncio.wait(readers, timeout=PIPE_GRACE_S)
        for reader in pending:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        await asyncio.wait_for(proc.wait(), 2)


async def run_process(
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    timeout_s: float,
    on_stop: Callable[[], Awaitable[None]] | None = None,
) -> ExecResult:
    """Run `argv`, cap its output, and stop its process group after exit, timeout or cancellation.

    `on_stop`, when provided, also destroys resources beyond the local process group (a Docker
    container). Cleanup finishes before cancellation is propagated to the caller.

    运行 `argv`，限制它的输出，并在退出、超时或取消之后停掉它的进程组。

    提供了 `on_stop` 时，还会销毁本地进程组之外的资源（一个 Docker 容器）。清理在取消传播给调用方之
    前就做完。
    """
    started = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    except OSError as exc:
        return ExecResult(None, error=f"could not start: {exc}")
    assert proc.stdout is not None and proc.stderr is not None
    out, err = _Sink(STREAM_CAP), _Sink(STREAM_CAP)
    readers = [
        asyncio.create_task(out.drain(proc.stdout)),
        asyncio.create_task(err.drain(proc.stderr)),
    ]
    timed_out = False
    try:
        await asyncio.wait_for(_exited(proc), timeout_s)
    except TimeoutError:
        timed_out = True
    finally:
        # A background child may close both pipes and keep working. The group must be stopped
        # regardless, and cancelling the tool must not leave cleanup running in the background.
        # 一个后台子进程可能关掉两个管道却继续工作。进程组必须无论如何都被停掉，而且取消这个工具，不
        # 能让清理还在后台继续运行。
        cleanup = asyncio.create_task(_finish_process(proc, readers, on_stop))
        interrupted = False
        while not cleanup.done():
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                # 第二次取消，不能取消后端的清理
                interrupted = True  # a second cancellation must not cancel backend cleanup
        cleanup.result()
        if interrupted:
            raise asyncio.CancelledError
    return ExecResult(
        exit_code=None if timed_out else proc.returncode,
        stdout=out.text(),
        stderr=err.text(),
        timed_out=timed_out,
        truncated=out.truncated or err.truncated,
        duration_s=time.monotonic() - started,
    )


def _real(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()


def _is_macos() -> bool:
    """Runtime platform check: this module is type-checked on every supported host.

    运行时的平台检查：这个模块在每个受支持的主机上都要做类型检查。
    """
    return sys.platform == "darwin"


def _sbpl(path: Path | str) -> str:
    """A path as an SBPL string literal.  一个路径，写成 SBPL 的字符串字面量。"""
    text = str(path).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


# ---- seatbelt (macOS) ------------------------------------------------------------------------
# ---- seatbelt（macOS） ----
SYSTEM_READ = (
    "/usr",
    "/bin",
    "/sbin",
    "/System",
    "/Library/Developer/CommandLineTools",
    "/Library/Apple",
    "/Library/Frameworks",
    "/private/etc",
    "/private/var/select",
    "/private/var/db/dyld",
    "/private/var/db/timezone",
    "/private/var/db/xcode_select_link",
    "/dev",
)
DENIED_SERVICES = (
    "com.apple.coreservices.appleevents",
    "com.apple.pasteboard.1",
    "com.apple.SecurityServer",
    "com.apple.securityd",
    "com.apple.secd",
    "com.apple.windowserver.active",
)
TOOL_ROOTS = ("bin", "lib", "opt", "Cellar", "share", "include", "Frameworks")
"""Under /opt/homebrew and /usr/local: where programs live. `etc` and `var` are left out."""


def developer_dir() -> Path | None:
    """The active Xcode / Command Line Tools directory (git and python are shims into it).

    当前的 Xcode / Command Line Tools 目录（git 和 python 都是指向它的垫片）。
    """
    try:
        out = subprocess.run(
            ["/usr/bin/xcode-select", "-p"], capture_output=True, text=True, timeout=5, check=False
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return _real(out) if out and Path(out).exists() else None


class SeatbeltSandbox:
    name = "seatbelt"

    def __init__(
        self,
        paths: Paths,
        cfg: SandboxConfig,
        *,
        extra_read: list[Path] | None = None,
        extra_write: list[Path] | None = None,
    ) -> None:
        self.workspace = _real(paths.workspace_dir)
        self.skills = _real(paths.skills_dir)
        self.home = _real(paths.run_dir) / "sandbox-home"
        self.tmp = _real(paths.run_dir) / "sandbox-tmp"
        self.cfg = cfg
        self.extra_read = [_real(p) for p in (extra_read or [])]
        self.extra_write = [_real(p) for p in (extra_write or [])]
        for directory in (self.workspace, self.home, self.tmp):
            directory.mkdir(parents=True, exist_ok=True)
        self.profile = self.build_profile()

    # The profile -------------------------------------------------------------------------
    # profile（配置文件）
    def read_roots(self) -> list[Path]:
        roots = [Path(p) for p in SYSTEM_READ]
        for prefix in ("/opt/homebrew", "/usr/local"):
            roots += [Path(prefix) / name for name in TOOL_ROOTS]
        dev = developer_dir()
        if dev is not None:
            roots.append(dev)
        roots += [self.skills, *self.extra_read]
        return [_real(p) for p in roots if p.exists()]

    def write_roots(self) -> list[Path]:
        return [self.workspace, self.home, self.tmp, *self.extra_write]

    def build_profile(self) -> str:
        writable = self.write_roots()
        readable = [*self.read_roots(), *writable]
        ancestors: set[Path] = set()
        for root in readable:
            ancestors.update(p for p in root.parents)
        xcrun = self.xcrun_cache_rule()
        lines = [
            "(version 1)",
            "(deny default)",
            '(import "system.sb")',
            "(allow process-exec)",
            "(allow process-fork)",
            "(allow signal (target self))",
            "(allow sysctl-read)",
            "(allow file-read*",
            *(f"  (subpath {_sbpl(p)})" for p in readable),
            ")",
            "(allow file-read-metadata",
            *(f"  (literal {_sbpl(p)})" for p in sorted(ancestors)),
            ")",
            "(allow file-write*",
            *(f"  (subpath {_sbpl(p)})" for p in writable),
            '  (literal "/dev/null") (literal "/dev/dtracehelper")',
            '  (literal "/dev/tty") (regex #"^/dev/fd/[0-9]+$")',
            ")",
            *xcrun,
            "(deny network*)",
            # Defense in depth: system services through which a process could reach beyond its
            # files, network and environment (other apps via Apple events, the clipboard, the
            # keychain). Later rules win in a seatbelt profile, so these override anything above.
            # 纵深防御：一些系统服务，进程可以通过它们够到自己的文件、网络和环境之外的东西（通过
            # Apple 事件控制别的应用、剪贴板、钥匙串）。在 seatbelt 的 profile 里，后面的规则优先，
            # 所以这些会覆盖上面的任何东西。
            "(deny mach-lookup",
            *(f"  (global-name {_sbpl(name)})" for name in DENIED_SERVICES),
            ")",
        ]
        return "\n".join(lines) + "\n"

    @staticmethod
    def xcrun_cache_rule() -> list[str]:
        """`/usr/bin/python3` and `/usr/bin/git` are shims that run `xcrun`, which wants to write
        a small cache file into the per-user temp directory. Allow exactly those files (and
        nothing else there) so the tools work without printing errors.

        `/usr/bin/python3` 和 `/usr/bin/git` 是运行 `xcrun` 的垫片，它想往每个用户的临时目录里写一个
        小缓存文件。恰好允许这些文件（那里别的都不允许），这样工具就能正常工作，也不打印错误。
        """
        try:
            value = os.confstr(_CS_DARWIN_USER_TEMP_DIR)
        except (AttributeError, ValueError, OSError):
            return []
        if not value:  # defined but empty: nothing to allow / 定义了但是空的：没有什么要放行的
            return []
        user_tmp = _real(value)
        text = str(user_tmp)
        if not re.fullmatch(r"[A-Za-z0-9/_-]+", text):
            return []
        return [
            f'(allow file-read* file-write* (regex #"^{text}/xcrun_db"))',
            f"(allow file-read-metadata (literal {_sbpl(user_tmp)}))",
        ]

    # Running ------------------------------------------------------------------------------
    # 运行
    def argv(self, command: str) -> list[str]:
        return ["/usr/bin/sandbox-exec", "-p", self.profile, SHELL, "-c", LIMITS + command]

    async def execute(self, command: str, *, timeout_s: float) -> ExecResult:
        return await run_process(
            self.argv(command),
            env=child_env(self.home, self.tmp),
            cwd=self.workspace,
            timeout_s=timeout_s,
        )

    def probe(self) -> Probe:
        if not _is_macos() or not Path("/usr/bin/sandbox-exec").exists():
            return Probe(False, "sandbox-exec is not available on this system")
        try:
            done = subprocess.run(
                self.argv("echo ok; test ! -r ~/.ssh/id_rsa"),
                capture_output=True,
                text=True,
                timeout=15,
                env=child_env(self.home, self.tmp),
                cwd=self.workspace,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return Probe(False, f"sandbox-exec failed to start: {exc}")
        if done.returncode != 0 or "ok" not in done.stdout:
            tail = (done.stderr or done.stdout).strip().splitlines()[-1:] or ["no output"]
            return Probe(False, f"sandbox-exec could not run a trivial command: {tail[0]}")
        return Probe(True, "sandbox-exec works")

    def describe(self) -> str:
        return (
            f"seatbelt: no network; writes only in {self.workspace}; reads system and tool "
            "directories and the workspace"
        )


# ---- docker ------------------------------------------------------------------------------------
class DockerSandbox:
    name = "docker"

    def __init__(self, paths: Paths, cfg: SandboxConfig) -> None:
        self.workspace = _real(paths.workspace_dir)
        self.skills = _real(paths.skills_dir)
        self.cfg = cfg
        self.workspace.mkdir(parents=True, exist_ok=True)

    def argv(self, command: str, container: str) -> list[str]:
        cfg = self.cfg
        uid, gid = os.getuid(), os.getgid()
        return [
            "docker", "run", "--rm", "--name", container,
            "--network", "none",
            "--read-only",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "256",
            "--memory", f"{cfg.memory_mb}m",
            "--cpus", "1",
            "--user", f"{uid}:{gid}",
            "--tmpfs", "/tmp:rw,nosuid,size=256m",  # noqa: S108 (inside the container)
            "-e", "HOME=/tmp",
            "-e", "LANG=C.UTF-8",
            "-e", "TERM=dumb",
            "-v", f"{self.workspace}:/workspace:rw",
            "-v", f"{self.skills}:/skills:ro",
            "-w", "/workspace",
            cfg.image, SHELL, "-c", LIMITS + command,
        ]  # fmt: skip

    async def execute(self, command: str, *, timeout_s: float) -> ExecResult:
        container = f"pa-{uuid.uuid4().hex[:12]}"
        env = {"PATH": os.environ.get("PATH", DEFAULT_PATH), "HOME": os.environ.get("HOME", "/")}
        # The Docker client needs a few variables (DOCKER_HOST, DOCKER_CONFIG) to find the daemon.
        # Docker 客户端需要几个变量（DOCKER_HOST、DOCKER_CONFIG）才能找到守护进程。
        env.update({k: v for k, v in os.environ.items() if k.startswith("DOCKER_")})

        async def stop_container() -> None:
            killer = await asyncio.create_subprocess_exec(
                "docker", "rm", "--force", container,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )  # fmt: skip
            try:
                await asyncio.wait_for(killer.wait(), 10)
            except BaseException:
                with contextlib.suppress(ProcessLookupError):
                    killer.kill()
                await killer.wait()
                raise

        return await run_process(
            self.argv(command, container),
            env=env,
            cwd=self.workspace,
            timeout_s=timeout_s,
            on_stop=stop_container,
        )

    def probe(self) -> Probe:
        if shutil.which("docker") is None:
            return Probe(False, "the `docker` command was not found")
        try:
            info = subprocess.run(
                ["docker", "info", "--format", "{{.ServerVersion}}"],
                capture_output=True, text=True, timeout=15, check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as exc:
            return Probe(False, f"docker could not be run: {exc}")
        if info.returncode != 0:
            return Probe(False, "the Docker daemon is not running")
        try:
            image = subprocess.run(
                ["docker", "image", "inspect", self.cfg.image],
                capture_output=True, timeout=15, check=False,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as exc:
            return Probe(False, f"docker could not be run: {exc}")
        if image.returncode != 0:
            return Probe(
                False, f"image {self.cfg.image} is not present: run `docker pull {self.cfg.image}`"
            )
        return Probe(True, f"docker {info.stdout.strip()} with image {self.cfg.image}")

    def describe(self) -> str:
        return (
            f"docker ({self.cfg.image}): no network, read-only root, no capabilities, only "
            f"{self.workspace} is mounted"
        )


# ---- none ------------------------------------------------------------------------------------------
class NoSandbox:
    """Commands run directly as you. Only available when the owner explicitly asks for it.

    命令直接以你的身份运行。只有在主人明确要求时才可用。
    """

    name = "none"

    def __init__(self, paths: Paths, cfg: SandboxConfig) -> None:
        self.workspace = _real(paths.workspace_dir)
        self.home = _real(paths.run_dir) / "sandbox-home"
        self.tmp = _real(paths.run_dir) / "sandbox-tmp"
        for directory in (self.workspace, self.home, self.tmp):
            directory.mkdir(parents=True, exist_ok=True)

    def argv(self, command: str) -> list[str]:
        return [SHELL, "-c", LIMITS + command]

    async def execute(self, command: str, *, timeout_s: float) -> ExecResult:
        return await run_process(
            self.argv(command),
            env=child_env(self.home, self.tmp),
            cwd=self.workspace,
            timeout_s=timeout_s,
        )

    def probe(self) -> Probe:
        return Probe(True, "no isolation")

    def describe(self) -> str:
        return "NONE: commands run as you with full access to your files and network"


# ---- choosing -----------------------------------------------------------------------------------------
def select_sandbox(paths: Paths, cfg: SandboxConfig) -> tuple[Sandbox | None, str]:
    """The sandbox to use, or None with the reason there is none (the shell tool is then not
    offered).

    要用的沙箱，如果没有，则返回 None 和没有的原因（这时不提供 shell 工具）。
    """
    backend = cfg.backend
    if backend == "none":
        return NoSandbox(paths, cfg), "no isolation (by your choice)"
    candidates: list[Sandbox] = []
    if backend in ("auto", "seatbelt") and sys.platform == "darwin":
        candidates.append(
            SeatbeltSandbox(
                paths,
                cfg,
                extra_read=[Path(p) for p in cfg.extra_read],
                extra_write=[Path(p) for p in cfg.extra_write],
            )
        )
    if backend in ("auto", "docker"):
        candidates.append(DockerSandbox(paths, cfg))
    problems: list[str] = []
    for candidate in candidates:
        probe = candidate.probe()
        if probe.ok:
            return candidate, probe.detail
        problems.append(f"{candidate.name}: {probe.detail}")
    if not candidates:
        problems.append(f"no {backend} sandbox exists on {sys.platform}")
    return None, "; ".join(problems)


Chooser = Callable[[Paths, SandboxConfig], tuple[Sandbox | None, str]]


class SandboxProvider:
    """Picks the sandbox the first time somebody needs one. Choosing means probing (starting a
    process, asking Docker), which is not something every `pa status` should pay for.

    第一次有人需要沙箱时，才选一个。选择就意味着探测（启动一个进程、问 Docker），这不是每次
    `pa status` 都该付出的代价。
    """

    def __init__(
        self, paths: Paths, cfg: SandboxConfig, *, chooser: Chooser = select_sandbox
    ) -> None:
        self._paths = paths
        self._cfg = cfg
        self._chooser = chooser
        self._chosen: tuple[Sandbox | None, str] | None = None

    @classmethod
    def fixed(cls, sandbox: Sandbox | None, reason: str = "fixed") -> SandboxProvider:
        """A provider that always answers the same (tests, embedding).

        一个总是给出同样答案的提供者（测试、嵌入用）。
        """
        provider = cls.__new__(cls)
        provider._chosen = (sandbox, reason)
        return provider

    def resolve(self) -> tuple[Sandbox | None, str]:
        if self._chosen is None:
            self._chosen = self._chooser(self._paths, self._cfg)
        return self._chosen

    @property
    def sandbox(self) -> Sandbox | None:
        return self.resolve()[0]

    @property
    def reason(self) -> str:
        return self.resolve()[1]
