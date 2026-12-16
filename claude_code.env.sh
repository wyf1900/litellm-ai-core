#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source "$ROOT_DIR/env.sh"

export ANTHROPIC_API_KEY="$LITELLM_MASTER_KEY"
export ANTHROPIC_BASE_URL="$LITELLM_PROXY_BASE_URL"
export ANTHROPIC_MODEL="${ANTHROPIC_MODEL:-$SAP_CLAUDE_MODEL}"
