#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

source "$ROOT_DIR/env.sh"

# Antigravity CLI (`agy`) speaks the Gemini wire protocol only.
# It can therefore only use the Gemini-family aliases from litellm.proxy.yaml
# (gemini-4-argon / gemini-4-neon / gemini-4-hydrogen / gemini-4-carbon).
#
# GOOGLE_GEMINI_BASE_URL takes the service ROOT (no API path); the proxy
# exposes the Gemini-compatible endpoint at /v1beta/models/{model}:generateContent.
export GOOGLE_GEMINI_BASE_URL="$LITELLM_PROXY_BASE_URL"
export GEMINI_API_KEY="$LITELLM_MASTER_KEY"
export ANTIGRAVITY_MODEL="${ANTIGRAVITY_MODEL:-$SAP_ANTIGRAVITY_MODEL}"

# One-time setup this script CANNOT do (it is a file setting, not an env var):
#   echo '{"modelProvider": "gemini"}' into ~/.gemini/antigravity-cli/settings.json
# Then launch with the model picked above, e.g.:
#   agy --model "$ANTIGRAVITY_MODEL"
