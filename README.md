# LiteLLM -> SAP AI Core

This repo exposes SAP AI Core behind a local LiteLLM proxy, so coding agents can talk to SAP-hosted models through their own native API. One proxy (default `http://127.0.0.1:4000`), one key, four client-facing API shapes:

- OpenAI `Responses API` (`/v1/responses`) — for **Codex**
- Anthropic `Messages API` (`/v1/messages`) — for **Claude Code**
- OpenAI `Chat Completions` (`/v1/chat/completions`) — for most generic agents
- Google `generateContent` (`/v1beta/models/{model}:generateContent`) — for **Antigravity CLI (`agy`)**, Gemini models only

The endpoint you call only decides the wire format; the `model` field in the body decides which SAP model runs. The complete model list lives in [litellm.proxy.yaml](./litellm.proxy.yaml); the aliases listed further down are what clients should use.

> Tip: if you manage agents with a switcher like **cc-switch**, just point each one at the proxy (base URL + the master key + a model alias) — you don't need to `source` the per-client `*.env.sh` scripts.

## Quick Start

First-time setup — install deps and create your `env.sh` from the template:

```bash
uv sync                      # create .venv from uv.lock
cp env.sh.example env.sh     # then edit env.sh with your SAP AI Core credentials
```

Start the proxy:

```bash
./run_proxy.sh
```

Use `./run_proxy.sh`, not `.venv/bin/litellm` directly. The wrapper exports the repo root on `PYTHONPATH` (so the local startup patches load) and sets a few env defaults.

The proxy reads SAP AI Core credentials and local proxy settings from [env.sh](./env.sh) (gitignored — see [Configuration](#configuration-envsh) below).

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

## Configuration (`env.sh`)

Copy [env.sh.example](./env.sh.example) to `env.sh` and fill it in. `env.sh` is **gitignored** because it holds secrets — never commit it. `run_proxy.sh` and the client `*.env.sh` scripts all `source` it.

| Variable | Required | What it is |
|---|---|---|
| `AICORE_AUTH_URL` | ✅ | XSUAA OAuth token URL from your SAP AI Core service key. |
| `AICORE_CLIENT_ID` | ✅ | XSUAA client id. |
| `AICORE_CLIENT_SECRET` | ✅ | XSUAA client secret. **Secret.** |
| `AICORE_BASE_URL` | ✅ | AI Core API base, ending in `/v2`. |
| `AICORE_RESOURCE_GROUP` | ✅ | AI Core resource group (usually `default`). |
| `AICORE_SERVICE_KEY` | alt | Full service-key JSON in one var; if set, the five above may be omitted. |
| `LITELLM_MASTER_KEY` | ✅ | Bearer key every client uses to call the proxy. Pick a random string. **Secret.** |
| `LITELLM_PROXY_HOST` / `LITELLM_PROXY_PORT` | — | Where the proxy binds (default `127.0.0.1:4000`). |
| `LITELLM_PROXY_BASE_URL` | — | Full base URL clients use (derived from host/port by default). |
| `DATABASE_URL` | optional | Postgres DSN for LiteLLM's DB-backed spend/keys/logs. Only needed if you set `store_model_in_db: true` in [litellm.proxy.yaml](./litellm.proxy.yaml); leave unset for the plain proxy. |
| `SAP_CODEX_MODEL` / `SAP_CODEX_FALLBACK_MODEL` | — | Default model aliases for Codex. |
| `SAP_CLAUDE_MODEL` | — | Default model alias for Claude Code. |
| `SAP_ANTIGRAVITY_MODEL` | — | Default Gemini alias for Antigravity CLI. |

Validate credentials without the proxy: `source ./env.sh && .venv/bin/python verify_sap_setup.py`.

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

Two local startup modules are loaded via `sitecustomize.py` (which the proxy picks up because `run_proxy.sh` puts the repo root on `PYTHONPATH`):

- **`litellm_sap_schema_coercion.py`** (always on; disable with `LITELLM_ENABLE_SAP_SCHEMA_COERCION=0`). Normalizes SAP AI Core & Gemini translation-boundary quirks:
  1. Coerces proto3-JSON string-encoded integer JSON Schema constraints (`minLength`/`maxLength`/`minItems`/`maxItems`/`minProperties`/`maxProperties`) to `int` inside `tools` and `response_format` (unblocks `agy` tool calls; see [docs/SAP_PITFALLS.md](./docs/SAP_PITFALLS.md) #11).
  2. Enables `thinking`, `reasoning_effort`, and `tool_choice` in `GenAIHubOrchestrationConfig.get_supported_openai_params` and restores `tool_choice` into `model.params` (upstream `transform_request` pops and discards `tool_choice`).
  3. Clamps Claude `thinking.budget_tokens` (`>= 1024`) and ensures `max_tokens > budget_tokens` so Sonnet/Haiku never fail with `400 - max_tokens must be greater than thinking.budget_tokens` (#5).
  4. Coerces empty or stringified `tool_calls[].function.arguments` (e.g. `'""'` from replayed no-arg `tool_use.input`) to `"{}"` (#6).
  5. Preserves Gemini `thoughtSignature` (`__sig_<base64>` on `tool_call.id`) across Turn 2+ tool calls and maps `generationConfig.thinkingConfig` to `reasoning_effort` in `GoogleGenAIAdapter`.
- **`litellm_codex_custom_tool_bridge.py`** (enabled by `LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE=1`, set by `run_proxy.sh`). Caches the SAP OAuth token creator and orchestration `deployment_url` at the process level (avoiding per-request synchronous management-API discovery calls that block the asyncio event loop) and runs `prewarm()` on startup. Note: as of `litellm>=1.113.5`, Responses API `custom` tool bridging (`apply_patch`) is handled natively by upstream `litellm.responses.litellm_completion_transformation.custom_tools`.

As of litellm `1.113.5` the `.venv` is **stock** — the former manual vendor deviation in `litellm/llms/sap/chat/transformation.py` (the `client_metadata` pop) is no longer present or needed upstream, so rebuilding `.venv` no longer drops a hand-edit.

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
