#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"
mkdir -p logs

if [[ -n "${UV_BIN:-}" ]]; then
    UV="$UV_BIN"
elif command -v uv >/dev/null 2>&1; then
    UV="$(command -v uv)"
elif [[ -x "$HOME/.local/bin/uv" ]]; then
    UV="$HOME/.local/bin/uv"
else
    echo "uv не найден" >&2
    exit 1
fi

exec "$UV" run prime replay >> "$PROJECT_DIR/logs/schedule.log" 2>&1
