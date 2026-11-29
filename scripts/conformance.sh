#!/usr/bin/env bash
# Runs the official MCP conformance scenarios for clients against this product's connection layer.
# 对着本产品的连接层，运行官方 MCP 一致性测试里属于客户端的场景。
#
#   scripts/conformance.sh                 everything the 2026-07-28 revision requires (and, reported
#                                          but not scored, the extension scenarios: signing in as
#                                          itself passes; enterprise-managed authorization, DPoP and
#                                          workload identity are not built, see docs/MCP.md), then the
#                                          scenarios of the older handshake
#   scripts/conformance.sh --scenario NAME [--spec-version V]   one scenario, with the tool's own options
#
# The scenarios come from @modelcontextprotocol/conformance (the same version the clone in
# references/ is pinned to), installed into a folder of its own, not into this project: Node and npm
# are needed, nothing else changes. The client under test is scripts/conformance_client.py. What it
# does not pass, and why, is in scripts/conformance_expected.yml and docs/MCP.md.
# 场景来自 @modelcontextprotocol/conformance（和 references/ 里克隆所钉的版本相同），装在它自己的文件夹
# 里，不装进这个项目：需要 Node 和 npm，别的什么都不动。被测的客户端是 scripts/conformance_client.py。
# 它过不了什么、为什么，写在 scripts/conformance_expected.yml 和 docs/MCP.md 里。
set -euo pipefail
cd "$(dirname "$0")/.."
repo="$PWD"
work="${CONFORMANCE_DIR:-${TMPDIR:-/tmp}/pa-conformance}"
package="@modelcontextprotocol/conformance@0.2.0-alpha.12"

command -v node >/dev/null || { echo "Node is needed to run the conformance scenarios." >&2; exit 1; }
python="$repo/.venv/bin/python"
[ -x "$python" ] || { echo "Run 'uv sync' first: there is no $python" >&2; exit 1; }

mkdir -p "$work"
runner="$work/node_modules/.bin/conformance"
if [ ! -x "$runner" ]; then
  # A cache of its own, so that a cache the user's npm cannot write to does not get in the way.
  # 用它自己的缓存，免得用户的 npm 缓存写不进去而碍事。
  (cd "$work" && npm init -y >/dev/null 2>&1 && npm install --no-audit --no-fund --cache "$work/.npm-cache" "$package")
fi

# The tool starts the client as one command; a wrapper keeps paths with spaces in them working.
# 工具把客户端当作一条命令来启动；包一层，路径里有空格也不会出问题。
cat >"$work/client.sh" <<EOF
#!/usr/bin/env bash
exec "$python" "$repo/scripts/conformance_client.py" "\$@"
EOF
chmod +x "$work/client.sh"

run() { "$runner" client --command "$work/client.sh" "$@"; }

if [ "$#" -gt 0 ]; then
  run "$@"
  exit $?
fi

status=0
log="$work/suite.log"
run --requirements 2026-07-28 --expected-failures "$repo/scripts/conformance_expected.yml" 2>&1 | tee "$log" || status=1

# The suite counts a scenario by its checks: a client that passes every check and then dies is still
# a ✓ there. So each scenario that passed is run once more on its own, where a client that exits
# with an error is reported.
# 套件按检查项给场景计数：一个检查项全过、随后自己崩了的客户端，在那里仍然是 ✓。所以每个通过的场景，
# 再单独跑一遍；在那里，以错误退出的客户端会被报出来。
passed="$(LC_ALL=C sed -E $'s/\x1b\\[[0-9;]*m//g' "$log" | sed -nE 's/^✓ ([^:]+): .*/\1/p')"
for scenario in $passed; do
  out="$(run --scenario "$scenario" --spec-version 2026-07-28 --force 2>&1 || true)"
  if ! grep -q "OVERALL: PASSED" <<<"$out" || grep -q "CLIENT EXITED WITH ERROR" <<<"$out"; then
    echo "✗ $scenario passed its checks but the client did not finish cleanly:" >&2
    tail -n 20 <<<"$out" >&2
    status=1
  fi
done
echo "Each scenario that passed was also run alone: $(wc -w <<<"$passed" | tr -d ' ') of them."

for scenario in initialize elicitation-sep1034-client-defaults sse-retry; do
  run --scenario "$scenario" --spec-version 2025-11-25 || status=1
done
exit "$status"
