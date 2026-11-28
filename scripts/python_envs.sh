#!/usr/bin/env bash
# Python on this machine comes from conda, and only from conda.
# One conda environment per Python version, named personal-agent-py313, personal-agent-py311, ...:
# each holds an interpreter and nothing else. The dependencies stay where the lock file puts them
# (.venv, built by uv on top of the interpreter that .python-version names).
# 这台机器上的 Python 来自 conda，而且只来自 conda。
# 每个 Python 版本一个 conda 环境，叫 personal-agent-py313、personal-agent-py311……：里面只放解释器。
# 依赖仍然由锁文件决定，放在 .venv 里（uv 建的，建在 .python-version 写的那个解释器上）。
#
#   scripts/python_envs.sh              make the environment for .python-version, and .venv sit on it
#   scripts/python_envs.sh path 3.11    print that version's interpreter (the environment is made if missing)
#   scripts/python_envs.sh list         the environments that exist
#
# 上面各条依次是：建好 .python-version 对应的环境，并让 .venv 建在它上面；打印某个版本的解释器路径
#（环境不存在就先建）；列出已有的环境。
#
# uv is told not to fetch or prefer interpreters of its own (see docs/DEVELOPMENT.md), so
# nothing here can quietly fall back to another Python.
# uv 被设成不自己下载、也不优先用自带的解释器（见 docs/DEVELOPMENT.md），所以这里不会悄悄换成别的 Python。
set -euo pipefail
cd "$(dirname "$0")/.."

find_conda() {
  if [ -n "${CONDA_EXE:-}" ] && [ -x "$CONDA_EXE" ]; then
    printf '%s\n' "$CONDA_EXE"
    return
  fi
  if command -v conda >/dev/null 2>&1; then
    command -v conda
    return
  fi
  local dir
  for dir in /opt/anaconda3 /opt/miniconda3 "$HOME/anaconda3" "$HOME/miniconda3" "$HOME/miniforge3" \
    /opt/homebrew/Caskroom/miniconda/base /opt/homebrew/Caskroom/miniforge/base; do
    if [ -x "$dir/bin/conda" ]; then
      printf '%s\n' "$dir/bin/conda"
      return
    fi
  done
  echo "conda was not found: install Miniconda or Anaconda first (找不到 conda：先装 Miniconda 或 Anaconda)" >&2
  exit 1
}

# $1 is a version like 3.13. Prints the interpreter of its environment, making the environment first
# when it does not exist.
# $1 是 3.13 这样的版本号。打印它的环境里的解释器；环境不存在，就先建。
interpreter() {
  local version="$1" conda name prefix
  case "$version" in
    3.[0-9] | 3.[0-9][0-9]) ;;
    *)
      echo "give a version like 3.13, not '$version' (版本号要像 3.13 这样)" >&2
      exit 2
      ;;
  esac
  conda="$(find_conda)"
  name="personal-agent-py${version//./}"
  prefix="$("$conda" info --base)/envs/$name"
  if [ ! -x "$prefix/bin/python" ]; then
    echo "making the conda environment $name (python $version)" >&2
    "$conda" create -y -q -n "$name" "python=$version" >&2
  fi
  printf '%s\n' "$prefix/bin/python"
}

case "${1:-}" in
  "")
    default="$(tr -d '[:space:]' <.python-version | cut -d. -f1,2)"
    python="$(interpreter "$default")"
    # .venv has to sit on this interpreter; rebuilt from the lock file when it does not.
    # .venv 必须建在这个解释器上；不是的话，就按锁文件重建。
    if ! grep -qx "home = $(dirname "$python")" .venv/pyvenv.cfg 2>/dev/null; then
      uv sync --frozen --python "$python"
    fi
    printf '.venv is on %s (%s)\n' "$("$python" -c 'import sys; print(sys.version.split()[0])')" "$python"
    ;;
  path)
    interpreter "${2:?usage: scripts/python_envs.sh path VERSION}"
    ;;
  list)
    "$(find_conda)" env list | grep -E '^personal-agent-py[0-9]+' || echo "(none yet)"
    ;;
  *)
    echo "usage: scripts/python_envs.sh [path VERSION | list]" >&2
    exit 2
    ;;
esac
