#!/bin/sh
# macOS offline runner. Set CONFORMANCE_DIR to the reviewed, read-only 0.2.0
# installation. The Python environment must already have MCP 2.4.1.
#   scripts/conformance.sh --check
#   scripts/conformance.sh --scenario tools_call --spec-version 2026-07-28
#   scripts/conformance.sh --group plain
#   scripts/conformance.sh   # both dated client requirements, one case per process
#   scripts/conformance.sh --include-extras   # also exercise both key-free extras per date
set -eu
umask 077
repo=$(CDPATH= cd -- "$(/usr/bin/dirname "$0")/.." && pwd -P)
python=${CONFORMANCE_PYTHON:-"$repo/.venv/bin/python"}
: "${CONFORMANCE_DIR:?Set CONFORMANCE_DIR to the verified production tree}"
node=${CONFORMANCE_NODE:-$(command -v node)}
exec /usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin LANG=en_US.UTF-8 TZ=UTC \
  TMPDIR="${TMPDIR:-/tmp}" CONFORMANCE_NODE="$node" CONFORMANCE_DIR="$CONFORMANCE_DIR" \
  "$python" -IBS "$repo/scripts/conformance_supervisor.py" "$@"
