"""Docker's supported Python API behind the node's existing receipt protocol.

One worker owns the SDK client. Cancelling an await never releases that worker early or
turns an unknown remote result into a successful cancellation. The next pass must inspect
the same persisted resource. No method pulls an image or starts a stopped container.

Docker 官方支持的 Python API，套在节点现有的回执协议后面。

一个 worker 独占 SDK 客户端。取消一次 await，绝不会提前释放那个 worker，也不会把一个未知的远端结果当
成取消成功。下一轮必须检查同一个已持久化的资源。没有任何方法会去拉取镜像，或者启动一个已停止的容器。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import re
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any, TypeVar

import docker
from docker.errors import APIError, NotFound
from docker.types import LogConfig, Mount, Ulimit

from personal_agent.nodes.backend import BackendError, DockerBackend, Observation
from personal_agent.nodes.store import Receipt
from personal_agent.nodes.transfers import MAX_LOG_BYTES

T = TypeVar("T")


class _Operation:
    """Close SDK log streams on cancellation; the receipt still requires reconciliation.

    取消时关闭 SDK 的日志流；回执仍然需要对账。
    """

    def __init__(self) -> None:
        self.stopped = threading.Event()
        self._lock = threading.Lock()
        self._stream: Any = None

    def check(self) -> None:
        if self.stopped.is_set():
            raise BackendError("Docker operation was interrupted; reconcile the same container")

    def stream(self, stream: Any) -> None:
        with self._lock:
            self._stream = stream
            stopped = self.stopped.is_set()
        if stopped:
            self.cancel()
            self.check()

    def clear(self) -> None:
        with self._lock:
            self._stream = None

    def cancel(self) -> None:
        self.stopped.set()
        with self._lock:
            stream = self._stream
        if stream is not None:
            # This is Docker's public streaming cancellation API. It shuts down the socket
            # even while the worker is blocked reading (the SDK removes streaming timeouts).
            # 这是 Docker 公开的流式取消 API。即使 worker 正阻塞在读取上，它也会把 socket 关掉（SDK
            # 会去掉流式的超时）。
            with contextlib.suppress(Exception):
                stream.close()


class DockerSDKBackend(DockerBackend):
    """Structured Docker operations, with explicit CLI fallback selected by the owner.

    结构化的 Docker 操作，由主人选择明确的 CLI 回退。
    """

    def __init__(
        self,
        image: str = "python:3.12-slim",
        *,
        memory_mb: int = 512,
        cpus: float = 1,
        timeout_s: float = 20,
        client_factory: Callable[[], docker.DockerClient] | None = None,
    ) -> None:
        super().__init__(image, memory_mb=memory_mb, cpus=cpus)
        if not 0 < timeout_s <= 120:
            raise ValueError("invalid Docker API timeout")
        self.timeout_s = timeout_s
        self._client_factory = client_factory
        self._client: docker.DockerClient | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pa-docker")
        self._slot = asyncio.Semaphore(1)
        self._operation: _Operation | None = None
        self._closing: Future[None] | None = None
        self._closed = False

    def _connect(self) -> docker.DockerClient:
        if self._client is None:
            if self._client_factory is not None:
                client = self._client_factory()
            else:

                def configured(version: str) -> docker.DockerClient:
                    client = docker.from_env(
                        timeout=math.ceil(self.timeout_s),
                        version=version,
                        environment=self._env(),
                        use_context=True,
                        use_ssh_client=True,
                        max_pool_size=1,
                    )
                    client.api.trust_env = False
                    return client

                # version="auto" performs a network request inside the constructor, before
                # we can disable inherited proxy/netrc credentials. Construct without I/O,
                # negotiate through the public API, then build the real client explicitly.
                # version="auto" 会在构造函数里发起一次网络请求，那时我们还没法禁用继承来的代理或
                # netrc 凭据。所以先不带 I/O 地构造，通过公开 API 协商，再明确地构建真正的客户端。
                discovery = configured("1.44")
                try:
                    self._check_transport(discovery)
                    version = discovery.version(api_version=False).get("ApiVersion")
                    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", version):
                        raise BackendError("Docker returned an invalid API version")
                finally:
                    discovery.close()
                client = configured(version)
            client.api.trust_env = False
            self._client = client
        self._check_transport(self._client)
        return self._client

    @staticmethod
    def _check_transport(client: docker.DockerClient) -> None:
        if client.api.base_url.startswith(("ssh://", "http+docker://ssh")):
            # Docker's CancellableStream explicitly cannot interrupt SSH streams.
            # The bounded CLI backend supports the owner's SSH Docker context instead.
            # Docker 的 CancellableStream 明确无法打断 SSH 流。有界的 CLI 后端则支持主人的 SSH
            # Docker 上下文。
            raise BackendError("Use --backend cli for an SSH Docker context")

    def _require_open(self) -> None:
        if self._closed:
            raise BackendError("Docker backend is closed")

    async def _call(self, action: Callable[[docker.DockerClient, _Operation], T]) -> T:
        self._require_open()
        operation: _Operation | None = None
        try:
            async with asyncio.timeout(self.timeout_s + 1):
                await self._slot.acquire()
                try:
                    self._require_open()
                except BackendError:
                    self._slot.release()
                    raise
                operation = _Operation()
                self._operation = operation
                loop = asyncio.get_running_loop()

                def invoke() -> T:
                    assert operation is not None
                    operation.check()
                    client = self._connect()
                    operation.check()
                    return action(client, operation)

                try:
                    future = loop.run_in_executor(self._executor, invoke)
                except Exception:
                    self._operation = None
                    self._slot.release()
                    raise

                def finished(completed: asyncio.Future[T]) -> None:
                    self._operation = None
                    self._slot.release()
                    # A cancelled caller must not leave unobserved SDK exceptions/logs.
                    # 被取消的调用方，不能留下没被观察到的 SDK 异常或日志。
                    if not completed.cancelled():
                        completed.exception()

                future.add_done_callback(finished)
                return await asyncio.shield(future)
        except asyncio.CancelledError:
            if operation is not None:
                operation.cancel()
            # Keep the slot until the worker actually exits: otherwise cancellation could
            # submit another start/create while the first request is still in flight.
            # 一直占着名额，直到 worker 真的退出：否则取消之后，可能在第一个请求还在途中时，又提交另
            # 一个 start 或 create。
            raise
        except TimeoutError:
            if operation is not None:
                operation.cancel()
            raise BackendError("Docker operation timed out; reconcile the same container") from None
        except BackendError:
            raise
        except Exception:
            # Docker errors may include commands, paths or remote credentials.
            # Docker 的错误里可能带着命令、路径或远端凭据。
            raise BackendError("Docker operation failed; reconcile the same container") from None

    @staticmethod
    def _owned(client: docker.DockerClient, receipt: Receipt) -> tuple[str, Observation]:
        try:
            item = client.api.inspect_container(receipt.resource_id)
        except NotFound:
            return "", Observation("missing")
        try:
            labels = item["Config"].get("Labels") or {}
            if (
                labels.get("pa.attempt") != receipt.attempt_id
                or labels.get("pa.plan") != receipt.plan_hash
                or labels.get("pa.generation") != str(receipt.generation)
            ):
                raise BackendError("execution container ownership does not match its receipt")
            identifier = item["Id"]
            if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{64}", identifier):
                raise ValueError("invalid ID")
            state = item["State"]
            status = state["Status"]
            if status in {"exited", "dead"}:
                code = state["ExitCode"]
                if type(code) is not int:
                    raise ValueError("invalid exit status")
                return identifier, Observation("exited", code)
            return identifier, Observation(
                status if status in {"created", "running"} else "unknown"
            )
        except (TypeError, KeyError, ValueError, AttributeError):
            raise BackendError("Docker returned an invalid execution state") from None

    async def inspect(self, receipt: Receipt) -> Observation:
        return await self._call(lambda client, _operation: self._owned(client, receipt)[1])

    async def probe(self) -> None:
        def check(client: docker.DockerClient, operation: _Operation) -> None:
            client.ping()
            operation.check()
            try:
                client.images.get(self.image)
            except NotFound:
                raise BackendError(
                    "Preinstall the configured Docker image before starting this Runner"
                ) from None

        await self._call(check)

    async def create(self, receipt: Receipt, workspace: Path) -> None:
        def create(client: docker.DockerClient, operation: _Operation) -> None:
            if self._owned(client, receipt)[1].state != "missing":
                return
            if "," in str(workspace):
                raise BackendError("Docker bind mount path cannot contain a comma")
            if os.getuid() == 0:
                for directory, _, files in os.walk(workspace):
                    os.chown(directory, 65532, 65532)
                    for name in files:
                        os.chown(Path(directory) / name, 65532, 65532, follow_symlinks=False)
            uid, gid = os.getuid() or 65532, os.getgid() or 65532
            host = client.api.create_host_config(
                auto_remove=False,
                init=True,
                network_mode="none",
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges"],
                pids_limit=128,
                mem_limit=f"{self.memory_mb}m",
                memswap_limit=f"{self.memory_mb}m",
                nano_cpus=int(self.cpus * 1_000_000_000),
                ulimits=[
                    Ulimit(name="fsize", soft=67108864, hard=67108864),
                    Ulimit(name="nofile", soft=256, hard=256),
                ],
                log_config=LogConfig(type="local", config={"max-size": "5m", "max-file": "2"}),
                tmpfs={"/tmp": "rw,nosuid,size=128m"},  # noqa: S108
                mounts=[
                    Mount(
                        target="/workspace",
                        source=str(workspace.resolve()),
                        type="bind",
                        read_only=False,
                    )
                ],
            )
            # Share the fixed-deadline shell with the legacy backend. Container policy is
            # expressed through SDK fields, not parsed back from Docker command-line flags.
            # 和旧的后端共用固定截止时间的 shell。容器策略用 SDK 字段来表达，而不是从 Docker 命令行
            # 参数里反向解析。
            command = self.create_argv(receipt, workspace)[-6:]
            operation.check()
            try:
                client.api.create_container(
                    image=self.image,
                    command=command,
                    name=receipt.resource_id,
                    labels={
                        "pa.attempt": receipt.attempt_id,
                        "pa.plan": receipt.plan_hash,
                        "pa.generation": str(receipt.generation),
                    },
                    user=f"{uid}:{gid}",
                    environment={"HOME": "/tmp", "LANG": "C.UTF-8"},  # noqa: S108
                    working_dir="/workspace",
                    host_config=host,
                    network_disabled=True,
                    use_config_proxy=False,
                )
            except APIError:
                # A conflict or lost creation response can still name our original container.
                # Never call containers.run(), which implicitly pulls missing images.
                # 冲突或丢了创建的响应，仍然可能指向我们最初的那个容器。绝不调用 containers.run()，
                # 它会隐式拉取缺少的镜像。
                operation.check()
                if self._owned(client, receipt)[1].state == "missing":
                    raise BackendError(
                        "Docker could not create the container; preinstall its image"
                    ) from None

        await self._call(create)

    async def start(self, receipt: Receipt) -> None:
        def start(client: docker.DockerClient, operation: _Operation) -> None:
            identifier, observed = self._owned(client, receipt)
            if observed.state == "created":
                operation.check()
                client.api.start(identifier)

        await self._call(start)

    async def stop(self, receipt: Receipt) -> None:
        def stop(client: docker.DockerClient, operation: _Operation) -> None:
            identifier, observed = self._owned(client, receipt)
            if observed.state in {"missing", "created", "exited"}:
                return
            if observed.state != "running":
                raise BackendError("execution cancellation could not be confirmed")
            operation.check()
            try:
                client.api.kill(identifier)
            except APIError:
                operation.check()
                if self._owned(client, receipt)[1].state != "exited":
                    raise BackendError("execution cancellation could not be confirmed") from None

        await self._call(stop)

    async def logs(self, receipt: Receipt) -> tuple[str, str]:
        def logs(client: docker.DockerClient, operation: _Operation) -> tuple[str, str]:
            identifier, observed = self._owned(client, receipt)
            if observed.state == "missing":
                raise BackendError("Docker could not confirm execution logs")
            result = []
            for stdout in (True, False):
                operation.check()
                stream = client.api.logs(
                    identifier,
                    stdout=stdout,
                    stderr=not stdout,
                    stream=True,
                    follow=False,
                    tail=1000,
                )
                operation.stream(stream)
                data = bytearray()
                try:
                    for chunk in stream:
                        operation.check()
                        data.extend(chunk[: max(0, MAX_LOG_BYTES - len(data))])
                        if len(data) >= MAX_LOG_BYTES:
                            break
                finally:
                    with contextlib.suppress(Exception):
                        stream.close()
                    operation.clear()
                operation.check()
                result.append(bytes(data).decode(errors="replace"))
            return result[0], result[1]

        return await self._call(logs)

    async def cleanup(self, receipt: Receipt) -> None:
        def cleanup(client: docker.DockerClient, operation: _Operation) -> None:
            identifier, observed = self._owned(client, receipt)
            if observed.state == "missing":
                return
            if observed.state not in {"created", "exited"}:
                raise BackendError("refusing to clean a running or uncertain execution")
            operation.check()
            try:
                client.api.remove_container(identifier, force=False)
            except APIError:
                operation.check()
                if self._owned(client, receipt)[1].state != "missing":
                    raise BackendError("execution cleanup is pending") from None

        await self._call(cleanup)

    async def aclose(self) -> None:
        if self._closing is None:
            self._closed = True
            if self._operation is not None:
                self._operation.cancel()

            def close() -> None:
                if self._client is not None:
                    self._client.close()

            # Queue finalization behind the active request before any cancellable await.
            # The worker owns the client, so it must close it even if shutdown's caller
            # times out, is cancelled, or closes the event loop before the request returns.
            # 在任何可取消的 await 之前，先让收尾排在当前请求的后面。客户端归 worker 所有，所以即使
            # 关闭的调用方超时、被取消，或者在请求返回之前就关掉了事件循环，worker 也必须把它关掉。
            self._closing = self._executor.submit(close)
            self._executor.shutdown(wait=False, cancel_futures=False)
        closing = asyncio.wrap_future(self._closing)
        closing.add_done_callback(
            lambda completed: completed.exception() if not completed.cancelled() else None
        )
        await asyncio.wait_for(asyncio.shield(closing), self.timeout_s + 2)
