#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source "$ROOT_DIR/env.sh"

export PATH="$ROOT_DIR/.venv/bin:$PATH"
export PYTHONPATH="$ROOT_DIR${PYTHONPATH:+:$PYTHONPATH}"
export LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE="${LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE:-1}"

# Use the bundled model cost map instead of fetching it from GitHub on startup.
# This machine can't reach raw.githubusercontent.com, so the remote fetch just
# times out (~20s of retries + warnings) and falls back to local anyway. We don't
# use cost tracking, and SAP model pricing isn't in that map regardless.
export LITELLM_LOCAL_MODEL_COST_MAP="${LITELLM_LOCAL_MODEL_COST_MAP:-True}"

exec "$ROOT_DIR/.venv/bin/litellm" \
  --config "$ROOT_DIR/litellm.proxy.yaml" \
  --host "$LITELLM_PROXY_HOST" \
  --port "$LITELLM_PROXY_PORT"
