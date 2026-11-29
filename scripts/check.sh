#!/usr/bin/env bash
# The quality gate: what has to pass before something is committed and pushed.
# 质量关口：提交和推送之前必须通过的检查。
#
#   scripts/check.sh              format, lint, types, offline tests, frontend contract/build/tests
#   scripts/check.sh --fast       the same without the tests (a few seconds)
#   scripts/check.sh --python 3.11  the offline tests on another interpreter (default 3.11, the
#                                 oldest one `requires-python` allows), from conda, in a private environment
#   PA_TEST_WORKERS=2 scripts/check.sh  reduce parallel workers on memory-limited machines
#
# 上面各条依次是：完整检查（格式、lint、类型、离线测试、前端契约/构建/测试）、不跑测试的快速检查（几秒钟）、
# 在另一个解释器上跑离线测试（默认 3.11，`requires-python` 允许的最旧版本，解释器来自 conda，用私有环境），以及在内存有限的机器上减少并行进程数。
#
# Not part of it, because they cost money or time:
#   PA_LIVE=1 uv run pytest tests/live                                  the real model (about $0.65)
#   uv run python scripts/mutation/run.py scripts/mutation/lists/X.py   break the code on purpose
#   HYPOTHESIS_PROFILE=thorough uv run pytest tests -q -n 4             many more random cases
# 不在关口里的，是花钱或花时间的几项：用真实模型的测试（约 0.65 美元）、故意破坏代码的变异测试、跑多得多的随机用例。
set -euo pipefail
cd "$(dirname "$0")/.."

fast=0
workers="${PA_TEST_WORKERS:-4}"
case "${1:-}" in
  "") ;;
  --fast) fast=1 ;;
  --python)
    # What is declared has to be what is tested: some behaviour of asyncio and the standard
    # library differs between 3.11 and 3.13, and the default environment only has one of them.
    # 声明了什么，就必须测试什么：asyncio 和标准库的一些行为，在 3.11 和 3.13 之间不同，而默认环境只有其中一个。
    version="${2:-3.11}"
    # The interpreter comes from conda: scripts/python_envs.sh makes its environment when it is
    # missing. Where conda is not installed (a CI machine, say), uv finds one by the version.
    # 解释器来自 conda：环境不存在时，scripts/python_envs.sh 会建好它。没有装 conda 的机器（比如 CI），
    # 由 uv 按版本号找一个。
    python="$(scripts/python_envs.sh path "$version")" || python="$version"
    tag=conda
    [ "$python" = "$version" ] && tag=uv
    # The dependencies sit in a private environment in the user's cache folder, not in the system
    # temp folder. uv clones every package file with the old timestamps of its cache copy, and the
    # system sweeps the temp folder at night (macOS, 03:35 here), deleting what nobody has read for
    # days: METADATA, RECORD, licenses. An environment kept there was found damaged the next
    # morning, every dist-info emptied in the same second, and the import of `agents` failed with
    # "'NoneType' object has no attribute 'partition'". If one is ever damaged anyway, delete the
    # folder named below and run this again.
    # 依赖放在用户缓存文件夹里的一个私有环境里，不放在系统临时文件夹。uv 克隆每个包文件的时候，连同它在缓存里
    # 的旧时间戳一起克隆；而系统夜里会清扫临时文件夹（macOS，这里是凌晨 03:35），把好几天没人读过的文件删掉：
    # METADATA、RECORD、licenses。放在那里的环境，第二天早上发现坏了，每个 dist-info 在同一秒被清空，导入
    # `agents` 失败，报 "'NoneType' object has no attribute 'partition'"。万一还是坏了，删掉下面说的那个文件夹，
    # 再运行一次。
    envs="${XDG_CACHE_HOME:-$HOME/.cache}/personal-agent"
    mkdir -p "$envs"
    printf '\n== tests on python %s (%s)\n' "$version" "$python"
    UV_PROJECT_ENVIRONMENT="$envs/venv-$tag-py$version" \
      HYPOTHESIS_PROFILE=ci \
      uv run --python "$python" --frozen pytest tests -q -p no:cacheprovider -n "$workers"
    printf '\npython %s: all tests passed\n' "$version"
    exit 0
    ;;
  *) echo "usage: scripts/check.sh [--fast | --python VERSION]" >&2; exit 2 ;;
esac

step() { printf '\n== %s\n' "$1"; }

step "format"; uv run ruff format --check .
step "lint"; uv run ruff check .
step "types"; uv run mypy

if [ "$fast" -eq 0 ]; then
  # `ci` makes the random cases the same on every run, so a red run can be repeated.
  # `ci` 让每次运行的随机用例都一样，所以一次红灯可以重现。
  step "tests"; HYPOTHESIS_PROFILE=ci uv run pytest tests -q -p no:cacheprovider -n "$workers"
  step "web page"
  if command -v node >/dev/null 2>&1; then
    if [ ! -d node_modules ]; then
      echo "Install locked frontend build dependencies with npm ci, then rerun this check." >&2
      exit 1
    fi
    npm run check
  else
    echo "node is not installed: the page's tests were skipped"
  fi
fi

printf '\nall checks passed\n'
