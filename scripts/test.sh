#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${AGROPIPE_PYTHON:-$ROOT/.venv/bin/python}"
GROUP="${1:-all}"

if [ ! -x "$PYTHON" ]; then
  echo "Python environment not found: $PYTHON" >&2
  echo "Run: python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-dev.txt" >&2
  exit 2
fi
if ! "$PYTHON" -c 'import pytest' >/dev/null 2>&1; then
  echo "pytest is not installed in $PYTHON" >&2
  echo "Run: $PYTHON -m pip install -r requirements-dev.txt" >&2
  exit 2
fi

case "$GROUP" in
  all) ;;
  fast|integration|render|privacy) ;;
  *)
    echo "Unknown group: $GROUP (expected all, fast, integration, render or privacy)" >&2
    exit 2
    ;;
esac

if [ "$#" -gt 0 ]; then
  shift
fi
mkdir -p "$ROOT/build/test-results"
cd "$ROOT"
if [ "$GROUP" = "all" ]; then
  exec "$PYTHON" -m pytest \
    --junitxml="$ROOT/build/test-results/junit.xml" "$@"
fi
exec "$PYTHON" -m pytest -m "$GROUP" \
  --junitxml="$ROOT/build/test-results/junit.xml" "$@"
