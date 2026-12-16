# SAP AI Core — Translation-Boundary Pitfalls (relevant to this proxy)

Catalogue of SAP-AI-Core / model-specific quirks that bite a proxy fronting SAP AI
Core, filtered to the ones that matter for **this** project, with how to verify and
where to fix each.

Source: distilled from the sibling Go project `aicore-proxy-hana` (commit history reads
like incident write-ups). Commit hashes below refer to that repo, not this one.

---

## Why only a subset applies to us

The two projects reach SAP AI Core by **different doors**, and that decides which quirks
we inherit:

| | `aicore-proxy-hana` (Go) | **this project (LiteLLM)** |
|---|---|---|
| Access path | SAP **native deployment** endpoints — raw AWS Bedrock (Claude), Azure Responses (GPT), Vertex `generateContent` (Gemini) | SAP **Orchestration / harmonized** API via LiteLLM's `sap/` provider (`GenAIHubOrchestrationConfig`) |
| Who translates client shape → backend shape | they hand-write it | SAP orchestration + LiteLLM |

Consequence:

- **Raw-backend-shape quirks** (Bedrock `anthropic_version`, `context_management`,
  beta-header relocation, `cache_control.scope`, Vertex `functionResponse.id`,
  Responses SSE `event:` headers) are mostly absorbed by orchestration + LiteLLM — we
  usually don't replicate them.
- **What SAP itself rejects/emits** and **dirty data specific clients send** are *not*
  guaranteed to be handled — those are ours to watch, and are the table below.

> When in doubt, don't assume LiteLLM handles it — **verify on the running proxy**. Newer
> LiteLLM may already fix several of these (see the upgrade work).

---

## Pitfalls relevant to this proxy

Priority: 🔴 highest · 🟠 high · 🟡 medium. Status reflects what we know as of this doc.

| # | Pitfall | Hits which client | Our status | Priority |
|---|---------|-------------------|------------|----------|
| 11 | Gemini tool-schema integer constraints (`minLength`/`maxLength`/`minItems`/…) are sent as **proto3 JSON strings** (`"minLength":"1"`). A non-tolerant decoder fails deep in the body → opaque **400** before the request reaches AI Core. | **Antigravity CLI (`agy`)** — it is the trigger; `gemini-cli` is unaffected | ✅ **FIXED** by `litellm_sap_schema_coercion.py` (coerces string→int in tool/`response_format` schema subtrees inside the SAP `transform_request` choke point) | 🟢 keep |
| 9 | SAP's Responses endpoint is a **tool-type allowlist** — only `type:"function"` is accepted; `custom` (Codex `apply_patch`), `web_search`, `tool_search` all 400. | **Codex** | ✅ **FIXED** natively by upstream `litellm 1.113.5` (`custom_tools.py` bridges `custom`↔`function` using `"content"` parameter; removed conflicting local `input`-param bridge from `litellm_codex_custom_tool_bridge.py`) | 🟢 keep |
| 5 | Claude extended thinking & reasoning effort: LiteLLM's `GenAIHubOrchestrationConfig.get_supported_openai_params` omitted `thinking` and `reasoning_effort` (causing `drop_params: true` to silently strip them), and SAP Sonnet/Haiku reject `max_tokens <= thinking.budget_tokens` with 400. | **Claude Code** / **Codex** / **Antigravity (`agy`)** | ✅ **FIXED** by `litellm_sap_schema_coercion.py` (adds `thinking`/`reasoning_effort` to supported params, clamps `budget_tokens >= 1024`, ensures `max_tokens > budget_tokens`, and strips `thinking` on non-Anthropic models) | 🟢 keep |
| 8 | Codex (`store=false`, `include=["reasoning.encrypted_content"]`) threads the prior turn's reasoning item (with `encrypted_content`) back into input → SAP's native Azure Responses deployment **404s**. | **Codex** (multi-turn) | ✅ **N/A (immune)** — LiteLLM bridges `/v1/responses` to SAP Orchestration `/v2/completion` via `SAPAssistantMessage`, which never forwards `encrypted_content` | 🟢 N/A |
| 6 | `tool_use.input` serialized as `""`/null (no-arg tool call replayed from history) → LiteLLM serializes `function.arguments` as `'""'`, which SAP Bedrock rejects with 400 `"messages.N.content.0.tool_use.input: Input should be a valid dictionary"`. | **Claude Code** / history-replaying clients | ✅ **FIXED** by `litellm_sap_schema_coercion.py` (`_normalize_messages_tool_calls` coerces empty/non-dict JSON arguments to `"{}"`) | 🟢 keep |
| 12 | Gemini `thinkingBudget:0` (Cline default) is rejected by AI Core → rewrite to `-1` (dynamic), and map `thinkingConfig` (`thinkingLevel`/`thinkingBudget`) to `reasoning_effort`. | `agy` / Gemini clients | ✅ **FIXED** by `litellm_sap_schema_coercion.py` in `GoogleGenAIAdapter.translate_generate_content_to_completion` | 🟢 keep |
| 13 | Gemini Turn 2+ tool calls fail with `400 - Function call is missing a thought_signature in functionCall parts` because `GoogleGenAIAdapter` dropped `__sig_<base64>` from `tool_call.id`. | **Antigravity CLI (`agy`)** multi-turn tool calls | ✅ **FIXED** by `litellm_sap_schema_coercion.py` (preserves `thoughtSignature` on `functionCall` parts in streaming & non-streaming, restores `__sig_` onto `tool_call.id`, and pairs `functionResponse` IDs in FIFO order) | 🟢 keep |
| 14 | Stock `GenAIHubOrchestrationConfig.transform_request` pops `tool_choice` and discards it without adding it to `model.params`, and removes `tool_choice` from Gemini's supported params. | All clients using `tool_choice` | ✅ **FIXED** by `litellm_sap_schema_coercion.py` (restores normalized `tool_choice` into `prompt_templating.model.params`) | 🟢 keep |
| 21 | During Claude extended thinking / cold starts SAP pauses **30s+** between SSE chunks; upstream timeout too short. | **Claude Code** long tasks | ✅ **FIXED** in `litellm.proxy.yaml` (`request_timeout: 900`) | 🟢 keep |

### Not applicable / low priority

- **Billing/CU** — #7 (per-deployment billing + prefix-fallback mis-routing), #19 (GenAI
  Hub ×1.90385 overhead factor), #20 (image-token billing): we don't meter or bill.
  - Note on #7: orchestration takes `model` as a parameter, so the "wrong model served
    silently" failure mode is less likely for us than for native-deployment routing —
    but confirm aliases map 1:1 in `litellm.proxy.yaml`.
- **#15** (per-chunk `usage` inflation on orchestration/LiteLLM-routed streams): only
  affects their DB accounting; matters for us only if we start trusting usage numbers.
- **#22** (gzip buffering SSE), **#24** (CORS preflight): handled by LiteLLM + uvicorn;
  and our clients are CLIs, not browsers.
- **#1–#4, #17** (raw Bedrock / Azure-Responses wire-shape quirks): absorbed by
  orchestration + LiteLLM.

---

## Verification results — litellm 1.113.5 (upgraded 2026-12-16)

Upgraded 1.83.14 → 1.113.5 on branch `upgrade-litellm`. Findings:

- ✅ All four client shapes return 200 on basic calls: `/v1/messages` (claude-opus-4.8),
  `/v1/responses` + `/v1/chat/completions` (gpt-6.1-sol), `/v1beta/.../generateContent`
  (gemini-4-neon).
- ✅ The Codex bridge (`litellm_codex_custom_tool_bridge.py`) still imports and
  `install()`s. **Caveat found later:** a basic Responses call passes, but the
  function-call *input* path hit a signature drift — litellm 1.113.5 added kwargs
  (`self_named_namespace_members`, `member_chat_names`, `member_name`) to
  `_transform_responses_api_function_call_to_chat_completion_message`, which the bridge's
  fixed-arity wrapper rejected with `TypeError` (500 on every real Codex turn). Fixed by
  making the bridge wrappers pass-through (`*args, **kwargs`). Lesson: smoke-test the
  *function-call* path, not just plain chat, after any LiteLLM upgrade.
- ✅ The old vendored `client_metadata` pop in `sap/chat/transformation.py` is **gone and
  no longer referenced** in 1.113.5; the basic Messages call works without it. (Vendor
  drift / README tech-debt resolved by the upgrade — re-confirm with a Claude Code run,
  which actually sends `client_metadata`.)
- ❌ **#11 reproduces** — a `generateContent` request with a tool schema carrying
  `"minLength":"1"` (string) is rejected by SAP:
  `400 - LLM Module: value at properties.name.minLength must be a number`.
  ✅ **Fixed** by `litellm_sap_schema_coercion.py` (loaded unconditionally via
  `sitecustomize.py`; disable with `LITELLM_ENABLE_SAP_SCHEMA_COERCION=0`). After the fix
  the same request returns 200 with a correct `functionCall`, and a normal
  numeric-int tool schema still works (no regression). **`agy` tool calls now work.**

Still to exercise with real clients: #5 (Claude extended thinking), #8 (Codex multi-turn
`encrypted_content`), #6/#12/#13.

## Verification checklist (run against the running proxy; re-run after any LiteLLM upgrade)

The unverified rows become tests. Each needs a *real* exercise, not a one-line "hello".

1. **#11 + #12 + #13 — Gemini via `agy`**: run an `agy` task that forces a **tool call**
   (not plain chat) against a `gemini-4-*` alias. A tolerant proxy returns tool output; a
   non-tolerant one returns an opaque 400. This is the real test of whether `agy` is
   usable at all.
2. **#9 + #8 — Codex Responses**: run a **multi-turn Codex session that uses
   `apply_patch`**. Confirms (a) the custom-tool bridge still works on the current LiteLLM
   and (b) re-submitted `encrypted_content` does not 404 on turn 2+.
3. **#5 — Claude extended thinking**: ask Claude Code (Opus 4.8) a hard question with
   extended thinking **on**. A failure looks like
   `thinking.type.enabled is not supported — use thinking.type.adaptive`.

Whatever the upgraded LiteLLM does **not** fix, implement as a LiteLLM pre-call hook /
custom callback (or extend `litellm_codex_custom_tool_bridge.py`) — the LiteLLM-world
equivalent of the Go project's `UnmarshalJSON` / `ValidateAndModifyBody` request cleaners.

---

## Evidence pointers (in `aicore-proxy-hana`)

Richest prose is in the commit bodies themselves:

- #11 `6755899` — `internal/providers/gemini/request_coerce.go`
- #9 `75f2142` → `baa6c60` → `5c3cf3d` — `internal/providers/openai/responses_proxy.go`
- #8 `a294179` — `internal/providers/openai/responses_proxy.go:132-182`
- #5 `2fbcb9f` — `internal/providers/anthropic/anthropic_adaptive_thinking.go`
- #6 `c72ba47` — `internal/providers/anthropic/completion_proxy.go:95-100`
- #12/#13 — `internal/providers/gemini/completion_proxy.go:47-69`
- #21 `6fe4825`, `f504c51`
