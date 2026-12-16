# LiteLLM -> SAP AI Core

This repo exposes SAP AI Core behind a local LiteLLM proxy with three client-facing APIs:

- OpenAI `Responses API` for `Codex`
- Anthropic `Messages API` for `Claude Code`
- OpenAI-compatible `Embeddings API` for embedding clients

The complete proxy model list lives in [litellm.proxy.yaml](./litellm.proxy.yaml). The aliases below are the names clients should use when calling the proxy.

## Quick Start

Start the proxy:

```bash
cd /Users/I522852/Dev/ai/litellm-ai-core
./run_proxy.sh
```

Use `./run_proxy.sh`, not `.venv/bin/litellm` directly. The wrapper exports the repo root on `PYTHONPATH` and enables the local Codex bridge patch described below.

The proxy reads SAP AI Core credentials and local proxy settings from [env.sh](./env.sh).

Defaults:

- host: `127.0.0.1`
- port: `4000`
- master key: `$LITELLM_MASTER_KEY`

If port `4000` is already in use, choose a different port before starting the proxy:

```bash
export LITELLM_PROXY_PORT=48823
export LITELLM_PROXY_BASE_URL="http://127.0.0.1:${LITELLM_PROXY_PORT}"
./run_proxy.sh
```

If you change the port, update Codex `base_url` and any client base URLs to the same port.

## Codex

`Codex` should use OpenAI `Responses API`, not `chat/completions`.

Prepare the environment:

```bash
source ./codex.env.sh
codex
```

`codex.env.sh` exports:

- `OPENAI_API_KEY=$LITELLM_MASTER_KEY`
- `SAP_OPENAI_API_KEY=$LITELLM_MASTER_KEY`
- `OPENAI_BASE_URL=$LITELLM_PROXY_BASE_URL/v1`
- `OPENAI_MODEL=${OPENAI_MODEL:-gpt-6.1-sol}`

This matches the current `~/.codex/config.toml` setup, which still uses:

- `env_key = "SAP_OPENAI_API_KEY"`
- `wire_api = "responses"`
- `base_url = "http://127.0.0.1:4000/v1"`

## Known Local Patches

- `sitecustomize.py` loads `litellm_codex_custom_tool_bridge.py` during proxy startup.
- That bridge is a local PoC for Codex on SAP AI Core. It rewrites outbound Responses `custom` tools and `custom` `tool_choice` into SAP-compatible `function` tools, and it accepts follow-up `custom_tool_call` / `custom_tool_call_output` items.
- `custom.format` grammar is not enforced by SAP or LiteLLM in this bridge. It is passed through as descriptive guidance only.
- Separate from the repo-local bridge above, the current `.venv` has one manual vendor deviation from stock `litellm==1.83.14`: `.venv/lib/python3.11/site-packages/litellm/llms/sap/chat/transformation.py` includes `optional_params.pop("client_metadata", None)` inside `transform_request()`.
- Revisit on the next cleanup pass: either upstream these changes properly or rebuild `.venv` and remove the vendor-side drift.

## Claude Code

Prepare the environment:

```bash
source ./claude_code.env.sh
```

`claude_code.env.sh` exports:

- `ANTHROPIC_API_KEY=$LITELLM_MASTER_KEY`
- `ANTHROPIC_BASE_URL=$LITELLM_PROXY_BASE_URL`
- `ANTHROPIC_MODEL=${ANTHROPIC_MODEL:-claude-sonnet-4.6}`

`Claude Code` should call `POST /v1/messages`.

## Direct SAP Check

Validate direct LiteLLM -> SAP AI Core connectivity:

```bash
source ./env.sh
.venv/bin/python verify_sap_setup.py
```

## Smoke Tests

OpenAI `Responses API`:

```bash
source ./env.sh
curl http://127.0.0.1:4000/v1/responses \
  -H "Authorization: Bearer $LITELLM_MASTER_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "gpt-6.1-sol",
    "input": "Reply with exactly OK",
    "max_output_tokens": 40
  }'
```

Anthropic `Messages API`:

```bash
source ./env.sh
curl http://127.0.0.1:4000/v1/messages \
  -H "x-api-key: $LITELLM_MASTER_KEY" \
  -H 'anthropic-version: 2023-06-01' \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "claude-opus-4.8",
    "messages": [{"role": "user", "content": "Reply with exactly OK"}],
    "max_tokens": 20
  }'
```

Embeddings:

> No embedding model is currently exposed by this proxy (the supported list below is chat/responses/messages models only). If you need embeddings again, add an embedding entry back to [litellm.proxy.yaml](./litellm.proxy.yaml).

## Supported Aliases

Configured aliases: `13`

All aliases map to SAP AI Core models per SAP Note [3437766 — Availability of Generative AI Models](https://me.sap.com/notes/3437766).

### OpenAI (Azure)

```text
gpt-6-astra
gpt-6-luna
gpt-6.1-sol
gpt-6.1-terra
```

### Anthropic (AWS Bedrock)

```text
claude-opus-4.8
claude-sonnet-4.6
claude-haiku-4.5
```

### Google (GCP Vertex AI)

```text
gemini-4-argon
gemini-4-neon
gemini-4-hydrogen
gemini-4-carbon
gemini-3-pro-image
gemini-3.1-flash-image
```

> `gemini-3-pro-image` and `gemini-3.1-flash-image` are image-generation models. They are listed here but may need a different client path than the chat/responses/messages wiring; verify before relying on them.

## Pricing (per SAP Note 3437766, GenAI Tokens per 1,000 model tokens)

| Alias | Executable | Input | Output | Cached Read | Cached Write | Rate limit (req/min/tenant) |
|---|---|---|---|---|---|---|
| gpt-6-astra | azure-openai | 0.00677 (long 0.03354) | 0.01346 (long 0.05027) | 0.00068 (long 0.00335) | 0.00846 (long 0.04192) | — |
| gpt-6-luna | azure-openai | 0.00014 (long 0.00021) | 0.00041 (long 0.00058) | 0.00001 (long 0.00002) | 0.00018 (long 0.00026) | — |
| gpt-6.1-sol | azure-openai | 0.00141 (long 0.00275) | 0.00677 (long 0.01011) | 0.00014 (long 0.00028) | 0.00176 (long 0.00344) | — |
| gpt-6.1-terra | azure-openai | 0.00069 (long 0.00136) | 0.00337 (long 0.00504) | 0.00003 (long 0.00007) | 0.00086 (long 0.00170) | — |
| claude-opus-4.8 | aws-bedrock | 0.00367 | 0.01806 | 0.00037 | 0.00459 | 100 |
| claude-sonnet-4.6 | aws-bedrock | 0.00223 | 0.01087 | 0.00020 | 0.00254 | 100 |
| claude-haiku-4.5 | aws-bedrock | 0.00079 | 0.00367 | 0.00008 | 0.00099 | 100 |
| gemini-4-argon | gcp-vertexai | 0.00233 | 0.01089 | 0.00011 | 0.00279 | — |
| gemini-4-neon | gcp-vertexai | 0.00332 | 0.01630 | 0.00017 | 0.00415 | — |
| gemini-4-hydrogen | gcp-vertexai | 0.00169 | 0.00818 | 0.00008 | 0.00212 | — |
| gemini-4-carbon | gcp-vertexai | 0.00233 | 0.01089 | 0.00011 | 0.00279 | — |
| gemini-3-pro-image | gcp-vertexai | text 0.00204 / image 0.00204 | text 0.01187 / image 0.11810 | — | — | 20 |
| gemini-3.1-flash-image | gcp-vertexai | text 0.00056 / image 0.00056 | text 0.00302 / image 0.05909 | — | — | 20 |

Notes:

- Prices are GenAI Tokens charged per 1,000 model tokens, per SAP Note 3437766 (version 170, released 2026-12-15).
- "long" = long-context pricing tier; the two image models are priced separately for text vs image tokens.
- The authoritative, landscape-specific list is always the discovery endpoint `/v2/lm/scenarios/foundation-models/models`.

## Not Wired Into This Proxy

These SAP AI Core offerings are not currently exposed by this LiteLLM proxy config because the current LiteLLM SAP provider wiring here covers chat/responses/messages and embeddings, but not SAP-specific rerank or RPT endpoints:

- `Cohere Reranker v3.5`
- `sap-rpt-1-small`
- `sap-rpt-1-large`

If you want those as well, they need a separate pass-through or custom endpoint layer instead of the current `model_list`-only setup.
