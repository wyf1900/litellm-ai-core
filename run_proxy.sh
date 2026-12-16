#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source "$ROOT_DIR/env.sh"

export PYTHONPATH="$ROOT_DIR${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE="${LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE:-1}"

exec "$ROOT_DIR/.venv/bin/litellm" \
  --config "$ROOT_DIR/litellm.proxy.yaml" \
  --host "$LITELLM_PROXY_HOST" \
  --port "$LITELLM_PROXY_PORT"
