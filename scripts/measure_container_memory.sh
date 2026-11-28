#!/usr/bin/env bash
# How much memory the service holds when it is just sitting there, measured the way Railway runs it:
# the image, a 500 MB limit with no swap, a fresh volume, the same variables the deployment sets.
# 服务闲着不动时占多少内存，按 Railway 运行它的方式量：同一个镜像、500 MB 的上限且不能用交换空间、一个
# 全新的卷、部署时设的那几个变量。
#
#   scripts/measure_container_memory.sh              build the image from this tree and measure it
#   scripts/measure_container_memory.sh IMAGE [SECONDS]   measure an image that is already built
#
# It prints the resident size of the service process (VmRSS), the peak, the split between memory the
# process allocated and memory that is only mapped code (RssAnon / RssFile), and the container's
# cgroup figures, which are what the platform bills against. The numbers that matter are in
# docs/RAILWAY.md ("内存占用"); a change that moves RssAnon by more than a couple of MB is worth
# reading twice.
# 它会打印服务进程的常驻大小（VmRSS）、峰值、进程自己申请的内存和只是映射进来的代码之间的划分
#（RssAnon / RssFile），以及容器的 cgroup 数字（平台按这个计费）。要紧的数字写在 docs/RAILWAY.md 的
# “内存占用”里；一次改动让 RssAnon 动了超过几 MB，就值得再看一遍。
#
# Needs Docker. Nothing it starts outlives the script.
# 需要 Docker。它启动的东西，脚本结束时都会清掉。
set -euo pipefail
cd "$(dirname "$0")/.."

image="${1:-}"
wait_s="${2:-25}"
name="qixu-memory-probe"
volume="qixu-memory-probe-data"
port="${MEASURE_PORT:-18766}"

if [ -z "$image" ]; then
  image="qixu-memory-probe:local"
  docker build -q -t "$image" . >/dev/null
fi

cleanup() {
  docker rm -f "$name" >/dev/null 2>&1 || true
  docker volume rm -f "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

docker run -d --name "$name" -m 500m --memory-swap 500m \
  -e PA_WEB_PUBLIC_URL=https://agent.example.test -e PORT=8080 -e OPENAI_API_KEY=sk-test \
  -v "$volume":/data -p "$port":8080 "$image" >/dev/null

for i in $(seq 1 60); do
  if curl -fsS -m 2 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then
    echo "healthy after about ${i}s"
    break
  fi
  sleep 1
done
sleep "$wait_s"

docker exec "$name" sh -c '
  echo "--- the service process"
  grep -E "^(VmRSS|VmHWM|RssAnon|RssFile|Threads)" /proc/1/status
  echo "--- the container (cgroup)"
  for f in memory.current memory.peak; do
    [ -f /sys/fs/cgroup/$f ] && echo "$f $(( $(cat /sys/fs/cgroup/$f) / 1024 / 1024 )) MB"
  done
  grep -E "^(anon|file|kernel|slab|shmem) " /sys/fs/cgroup/memory.stat |
    awk "{printf \"%s %d MB\n\", \$1, \$2/1024/1024}"
'
