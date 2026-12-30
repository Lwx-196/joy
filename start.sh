#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-5291}"

case "$HOST" in
  127.0.0.1|localhost|::1)
    ;;
  *)
    if [ -z "${CASE_WORKBENCH_API_TOKEN:-}" ]; then
      echo "ERROR: Refusing to bind non-loopback host '$HOST' without CASE_WORKBENCH_API_TOKEN." >&2
      echo "错误：非本机监听（HOST=${HOST}）必须设置 CASE_WORKBENCH_API_TOKEN。" >&2
      exit 1
    fi
    ;;
esac

export CASE_WORKBENCH_BIND_HOST="$HOST"
exec .venv/bin/python -m uvicorn backend.main:app --host "$HOST" --port "$PORT" --reload
