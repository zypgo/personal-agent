# Official release image, pinned to the multi-platform manifest; no runtime download.
# 官方发布的镜像，固定到多平台的 manifest；运行时不下载任何东西。
FROM restic/restic:0.19.1@sha256:136600b6ff6843d61d355f7f71f460a166429f35de6fd11b568fece3c9a4d510 AS restic

FROM python:3.12-slim-bookworm AS dws
RUN python - <<'PY'
import hashlib
import io
import pathlib
import platform
import tarfile
import urllib.request

arch, expected = {
    "x86_64": ("amd64", "b3273c91b23d7f300c5b1dae0a6737919fffc2badd3a9834de3289d3e89cdb81"),
    "aarch64": ("arm64", "b5631700e7c86f88fdfcb9278aa28ca83577832991089a23cf77968e414d02b8"),
}[platform.machine()]
url = (
    "https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/releases/download/"
    f"v1.0.70/dws-linux-{arch}.tar.gz"
)
request = urllib.request.Request(url, headers={"User-Agent": "personal-agent-build"})
with urllib.request.urlopen(request, timeout=60) as response:
    archive = response.read(32 * 1024 * 1024)
if hashlib.sha256(archive).hexdigest() != expected:
    raise SystemExit("DWS release checksum mismatch")
with tarfile.open(fileobj=io.BytesIO(archive)) as package:
    [binary] = [m for m in package if pathlib.PurePosixPath(m.name).name == "dws" and m.isfile()]
    output = pathlib.Path("/usr/local/bin/dws")
    output.write_bytes(package.extractfile(binary).read())
    output.chmod(0o755)
PY

FROM python:3.12-slim-bookworm AS builder
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/
# Bytecode is compiled here, once, and without the column tables that only the carets in a
# traceback use. The running container never writes bytecode (PYTHONDONTWRITEBYTECODE below), so
# without this every start would compile everything from source, and what that leaves behind stays
# in memory for as long as the service runs: about 5 MB of the 147 that an idle service takes.
# 字节码在这里一次编译好，并且不带只有回溯里的插入符才用的列号表。运行中的容器从不写字节码（见下面的
# PYTHONDONTWRITEBYTECODE），所以不这样做的话，每次启动都要把一切从源码编译一遍，而它留下的东西会在服务
# 运行期间一直占着内存：一个空闲的服务占用的 147 MB 里，大约有 5 MB。
RUN pip install --no-cache-dir uv==0.13.6 \
    && PYTHONNODEBUGRANGES=1 uv sync --frozen --no-dev --no-editable --compile-bytecode

FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates openssh-client \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 agent \
    && useradd --uid 10001 --gid 10001 --home-dir /data --no-create-home --shell /usr/sbin/nologin agent
WORKDIR /app
COPY --from=builder /app/.venv /app/.venv
COPY --from=restic /usr/bin/restic /usr/local/bin/restic
COPY --from=dws /usr/local/bin/dws /usr/local/bin/dws
COPY docs/licenses/restic-BSD-2-Clause.txt /usr/share/doc/restic/LICENSE
COPY docs/licenses/dws-LICENSE.txt /usr/share/doc/dws/LICENSE
COPY docs/licenses/dws-NOTICE.txt /usr/share/doc/dws/NOTICE
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNODEBUGRANGES=1 \
    PYTHONUNBUFFERED=1 \
    DWS_CONFIG_DIR=/data/.qixu-dws/config \
    DWS_KEYCHAIN_DIR=/data/.qixu-dws/keychain \
    XDG_CACHE_HOME=/data/.qixu-dws/cache \
    PA_HOME=/data \
    PA_CONTROL_ONLY=1
# Railway volumes are root-owned at mount time. deploy prepares only /data and drops to 10001
# before loading the application. Workloads execute on paired owned nodes, never here.
# 卷在挂载时归 root 所有。deploy 只准备 /data，并在加载应用之前，降权到 10001。工作负载在配对的、自有的节点上执行，绝不在这里。
CMD ["python", "-m", "personal_agent.deploy"]
