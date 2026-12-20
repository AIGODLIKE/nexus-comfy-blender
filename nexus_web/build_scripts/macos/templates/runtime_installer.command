#!/bin/zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
RUNTIME_SRC="$SCRIPT_DIR/NexusWebUIRuntime.app"

if [[ ! -d "$RUNTIME_SRC" ]]; then
  echo "找不到本目录内的 Mac 运行包：$RUNTIME_SRC" >&2
  exit 1
fi

/usr/bin/python3 - "$RUNTIME_SRC" <<'PY'
__PYTHON_INSTALLER_SOURCE__
PY
