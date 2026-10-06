#!/usr/bin/env bash
# Optional Server B verification only; does not install dependencies or call APIs.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${AGROPIPE_NATIVE_PYTHON:-$ROOT/build/r07/venv/bin/python}"
if [ ! -x "$PYTHON" ]; then
  echo 'Prepare an isolated environment with requirements-dev.txt and both optional provider requirements.' >&2
  exit 2
fi
cd "$ROOT"
"$PYTHON" -B - <<'PY'
from importlib.metadata import version
from llm_execution.openai_provider import OPENAI_SDK_VERSION
from llm_execution.anthropic_provider import ANTHROPIC_SDK_VERSION
assert version('openai') == OPENAI_SDK_VERSION
assert version('anthropic') == ANTHROPIC_SDK_VERSION
PY
mkdir -p build/test-results
export PYTHONDONTWRITEBYTECODE=1
export MAX_BOT_TOKEN=r07-synthetic-test-token OWNER_USER_ID=900000099
export OPENAI_API_KEY= ANTHROPIC_API_KEY=
export R07_NETWORK_EVIDENCE="${R07_NETWORK_EVIDENCE:-$ROOT/build/test-results/native-sdk-network.json}"
exec "$PYTHON" -B -m pytest tests/native_sdk/native_contract.py \
  --junitxml="$ROOT/build/test-results/native-sdk.xml" "$@"
