#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
echo "Spec2Manual Agent · bootstrap"
echo "项目目录：$ROOT"

if [[ ! -x ".venv/bin/python" ]]; then
  PYTHON=""
  for candidate in python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      version="$("$candidate" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
      if [[ "$version" == "3.11" || "$version" == "3.12" ]]; then
        PYTHON="$candidate"
        break
      fi
    fi
  done
  if [[ -z "$PYTHON" ]]; then
    echo "需要 Python 3.11 或 3.12。" >&2
    exit 1
  fi
  "$PYTHON" -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip --quiet
.venv/bin/python -m pip install -e ".[dev]" --quiet
.venv/bin/spec2manual demo "$@"
echo
echo "完成。产物在：$ROOT/runs"
