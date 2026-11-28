# Official release image, pinned to the multi-platform manifest; no runtime download.
# 官方发布的镜像，固定到多平台的 manifest；运行时不下载任何东西。
FROM restic/restic:0.19.1@sha256:136600b6ff6843d61d355f7f71f460a166429f35de6fd11b568fece3c9a4d510 AS restic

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
COPY docs/licenses/restic-BSD-2-Clause.txt /usr/share/doc/restic/LICENSE
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONNODEBUGRANGES=1 \
    PYTHONUNBUFFERED=1 \
    PA_HOME=/data \
    PA_CONTROL_ONLY=1
# Railway volumes are root-owned at mount time. deploy prepares only /data and drops to 10001
# before loading the application. Workloads execute on paired owned nodes, never here.
# 卷在挂载时归 root 所有。deploy 只准备 /data，并在加载应用之前，降权到 10001。工作负载在配对的、自有的节点上执行，绝不在这里。
CMD ["python", "-m", "personal_agent.deploy"]
