#!/usr/bin/env bash
# Install, or upgrade, `pa` for daily use from this folder: on conda's Python (the version
# .python-version names), with the dependency versions that uv.lock fixes, the same ones the tests
# ran against and Railway installs. `uv tool install .` alone would resolve newer ones.
# Your data in ~/.personal-agent is not touched; the first command that opens the database
# upgrades it, one way, so copy state.db first if you may want the old version back.
# 从这个文件夹安装或升级日常用的 `pa`：用 conda 的 Python（.python-version 写的那个版本），依赖版本取
# uv.lock 里定死的那一套，也就是测试跑过的、Railway 上装的那一套。单用 `uv tool install .` 会解析出更新的版本。
# ~/.personal-agent 里的数据不会被动：第一个打开数据库的命令会把它升级，而且是单向的，
# 以后可能想退回旧版本的话，先拷一份 state.db。
set -euo pipefail
cd "$(dirname "$0")/.."

python="$(scripts/python_envs.sh path "$(tr -d '[:space:]' <.python-version | cut -d. -f1,2)")"
pins="$(mktemp)"
trap 'rm -f "$pins"' EXIT
uv export --frozen --no-dev --no-hashes --no-emit-project --quiet >"$pins"
uv tool install --reinstall --python "$python" --constraints "$pins" .
printf '\n'
pa --version
grep -E '^(home|version_info)' "$(uv tool dir)/personal-agent/pyvenv.cfg"
