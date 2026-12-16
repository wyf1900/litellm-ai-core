#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source "$ROOT_DIR/env.sh"

export OPENAI_API_KEY="$LITELLM_MASTER_KEY"
export SAP_OPENAI_API_KEY="$LITELLM_MASTER_KEY"
export OPENAI_BASE_URL="$LITELLM_PROXY_BASE_URL/v1"
export OPENAI_API_BASE="$OPENAI_BASE_URL"
export OPENAI_MODEL="${OPENAI_MODEL:-$SAP_CODEX_MODEL}"
