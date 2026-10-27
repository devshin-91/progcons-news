#!/usr/bin/env bash
set -euo pipefail
ops_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -n "${PROGCONS_OPS_PYTHON:-}" ]]; then
  exec "$PROGCONS_OPS_PYTHON" "$ops_root/ops/ops.py" "$@"
fi
if [[ -x "$ops_root/venv/bin/python" ]]; then
  exec "$ops_root/venv/bin/python" "$ops_root/ops/ops.py" "$@"
fi
exec python3 "$ops_root/ops/ops.py" "$@"
