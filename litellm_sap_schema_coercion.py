"""SAP AI Core request/response normalizations for LiteLLM Proxy.

Fixes translation-boundary pitfalls between CLI clients (Antigravity `agy`,
Claude Code, Codex) and SAP AI Core's Orchestration (`v2/completion`) endpoint:

1. **Proto3-JSON string-encoded integer schema constraints (#11)**:
   Clients such as the Antigravity CLI (`agy`) encode int64 JSON Schema keywords
   (`minLength`, `maxLength`, `minItems`, `maxItems`, `minProperties`,
   `maxProperties`) as strings (e.g. `{"minLength": "1"}`). SAP's LLM Module
   rejects these with `400 - value at ... must be a number`. We coerce them to
   `int` inside `tools` and `response_format`.

2. **Explicit `client_metadata` stripping**:
   Claude Code and certain Anthropic clients send `client_metadata`, which SAP
   Orchestration rejects if it reaches `model.params`. Always strip it at the
   `transform_request` choke point as defense-in-depth alongside `drop_params`.

3. **SAP supported OpenAI params (`thinking`, `reasoning_effort`, `tool_choice`)**:
   Stock `GenAIHubOrchestrationConfig.get_supported_openai_params` omits
   `thinking` and `reasoning_effort` (so `drop_params: true` silently strips
   extended thinking / reasoning effort for Claude Code, Codex, and Gemini) and
   removes `tool_choice` for Gemini. Moreover, `transform_request` pops
   `tool_choice` without forwarding it to `model.params`. We allow these
   parameters per model family (verified across all 11 SAP chat models) and
   preserve `tool_choice` in `model.params` when `tools` are present.

4. **Claude Extended Thinking & `reasoning_effort` budget clamping (#5)**:
   On SAP Orchestration, Claude Sonnet/Haiku require `max_tokens >
   thinking.budget_tokens` and `budget_tokens >= 1024` (and on Haiku 4.5, SAP
   translates `reasoning_effort` into `thinking.budget_tokens` behind the
   scenes). We ensure `max_tokens` is always strictly greater than the thinking
   budget so Sonnet/Haiku never fail with
   `400 - max_tokens must be greater than thinking.budget_tokens`.

5. **Empty / stringified `tool_calls[].function.arguments` (#6)**:
   When history-replaying clients send `tool_use.input` as `""` or `null`,
   LiteLLM's Anthropic adapter serializes `function.arguments` as `'""'`, which
   SAP's Bedrock backend rejects with
   `400 - messages.N.content.0.tool_use.input: Input should be a valid dictionary`.
   We coerce empty or non-object JSON arguments to `"{}"`.

6. **Gemini `thoughtSignature` round-tripping & parallel tool-call pairing (#13)**:
   SAP's Vertex Gemini backend embeds the required `thought_signature` in
   `tool_call.id` as `<id>__sig_<base64>`. Stock `GoogleGenAIAdapter` drops
   `tool_call.id` on outbound responses and fabricates `call_<name>` on inbound
   requests, causing Turn 2+ tool calls from `agy` to fail with
   `400 - Function call is missing a thought_signature in functionCall parts`.
   We post-process `GoogleGenAIAdapter` outputs (without relying on LiteLLM
   private helpers) to preserve `thoughtSignature` and pair `functionResponse`
   IDs 1-to-1.

Enabled by default; disable with ``LITELLM_ENABLE_SAP_SCHEMA_COERCION=0``.
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from collections.abc import Mapping, Sequence
import json
import logging
from typing import Any, Dict, List, Optional

_INSTALLED = False
_logger = logging.getLogger(__name__)

# proto3-JSON encodes these int64 JSON Schema keywords as strings.
_INT_SCHEMA_KEYS = frozenset(
    {
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minProperties",
        "maxProperties",
    }
)

_SAP_UNSUPPORTED_PARAMS = frozenset({"client_metadata"})

_MIN_THINKING_BUDGET_TOKENS = 1024
_DEFAULT_THINKING_HEADROOM_TOKENS = 4096
_REASONING_EFFORT_IMPLIED_BUDGET = {
    "low": 2048,
    "medium": 8192,
    "high": 16384,
}

# Bounded LRU cache mapping tool_name -> latest thought_signature (and
# (tool_name, canonical_args) -> thought_signature) as a fallback when a Gemini
# client does not echo `thoughtSignature` back on `functionCall` parts.
_MAX_SIGNATURE_CACHE = 512
_SIG_BY_NAME_AND_ARGS: "OrderedDict[tuple[str, str], str]" = OrderedDict()
_SIG_BY_NAME: "OrderedDict[str, str]" = OrderedDict()


def _remember_thought_signature(name: str, args_obj: Any, sig: str) -> None:
    if not name or not sig:
        return
    try:
        canonical_args = json.dumps(args_obj or {}, sort_keys=True, separators=(",", ":"))
    except Exception:
        canonical_args = "{}"
    key = (name, canonical_args)
    _SIG_BY_NAME_AND_ARGS[key] = sig
    _SIG_BY_NAME_AND_ARGS.move_to_end(key)
    while len(_SIG_BY_NAME_AND_ARGS) > _MAX_SIGNATURE_CACHE:
        _SIG_BY_NAME_AND_ARGS.popitem(last=False)

    _SIG_BY_NAME[name] = sig
    _SIG_BY_NAME.move_to_end(name)
    while len(_SIG_BY_NAME) > _MAX_SIGNATURE_CACHE:
        _SIG_BY_NAME.popitem(last=False)


def _lookup_thought_signature(name: str, args_obj: Any) -> Optional[str]:
    if not name:
        return None
    try:
        canonical_args = json.dumps(args_obj or {}, sort_keys=True, separators=(",", ":"))
    except Exception:
        canonical_args = "{}"
    sig = _SIG_BY_NAME_AND_ARGS.get((name, canonical_args))
    if sig:
        return sig
    return _SIG_BY_NAME.get(name)


def _extract_sig_from_tool_call_id(tool_call_id: Optional[str]) -> Optional[str]:
    if isinstance(tool_call_id, str) and "__sig_" in tool_call_id:
        sig = tool_call_id.split("__sig_", 1)[1]
        return sig or None
    return None


def _coerce(node: Any) -> None:
    """Recursively convert string-encoded int64 schema constraints to ints, in place."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _INT_SCHEMA_KEYS and isinstance(value, str):
                try:
                    node[key] = int(value)
                except (TypeError, ValueError):
                    pass  # leave non-numeric strings untouched
            else:
                _coerce(value)
    elif isinstance(node, list):
        for item in node:
            _coerce(item)


def _coerce_optional_params(optional_params: Any) -> None:
    if not isinstance(optional_params, dict):
        return
    tools = optional_params.get("tools")
    if isinstance(tools, list):
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            fn = tool.get("function")
            if isinstance(fn, dict) and isinstance(fn.get("parameters"), dict):
                _coerce(fn["parameters"])
            if isinstance(tool.get("parameters"), dict):
                _coerce(tool["parameters"])
    response_format = optional_params.get("response_format")
    if isinstance(response_format, dict):
        _coerce(response_format)


def _normalize_tool_call_arguments_str(raw_args: Any) -> str:
    """Ensure tool_call.function.arguments is always a JSON-encoded object string."""
    if raw_args is None:
        return "{}"
    if isinstance(raw_args, dict):
        return json.dumps(raw_args)
    if not isinstance(raw_args, str):
        return "{}"
    stripped = raw_args.strip()
    if not stripped:
        return "{}"
    try:
        parsed = json.loads(stripped)
    except Exception:
        return "{}"
    if isinstance(parsed, dict):
        return stripped
    if isinstance(parsed, str) and parsed.strip():
        try:
            inner = json.loads(parsed)
            if isinstance(inner, dict):
                return json.dumps(inner)
        except Exception:
            pass
    return "{}"


def _normalize_messages_tool_calls(messages: Any) -> None:
    """Coerce empty or non-dict assistant tool_call arguments to '{}' in place."""
    if not isinstance(messages, list):
        return
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        tool_calls = msg.get("tool_calls")
        if not isinstance(tool_calls, list):
            continue
        for tc in tool_calls:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function")
            if isinstance(fn, dict) and "arguments" in fn:
                fn["arguments"] = _normalize_tool_call_arguments_str(fn.get("arguments"))


def _normalize_claude_thinking(model: str, optional_params: Dict[str, Any]) -> None:
    """Normalize and clamp thinking / reasoning_effort config for SAP AI Core models."""
    if not model.startswith("anthropic"):
        # Non-Anthropic models on SAP Orchestration (e.g. gpt-*) reject `thinking`
        optional_params.pop("thinking", None)
        return

    # On Claude models (especially Haiku 4.5), SAP Orchestration translates
    # `reasoning_effort` into `thinking.budget_tokens` behind the scenes, which
    # fails with 400 if `max_tokens <= budget_tokens`. Ensure max_tokens headroom.
    effort = optional_params.get("reasoning_effort")
    if isinstance(effort, str) and effort.lower() in _REASONING_EFFORT_IMPLIED_BUDGET:
        implied_budget = _REASONING_EFFORT_IMPLIED_BUDGET[effort.lower()]
        max_tokens = optional_params.get("max_tokens") or optional_params.get("max_completion_tokens")
        if isinstance(max_tokens, int) and max_tokens <= implied_budget:
            optional_params["max_tokens"] = implied_budget + _DEFAULT_THINKING_HEADROOM_TOKENS

    thinking = optional_params.get("thinking")
    if not isinstance(thinking, dict):
        return

    thinking_type = thinking.get("type")
    if thinking_type == "disabled":
        optional_params.pop("thinking", None)
        optional_params.pop("output_config", None)
        return

    if thinking_type == "enabled":
        budget = thinking.get("budget_tokens")
        try:
            budget_int = int(budget) if budget is not None else _MIN_THINKING_BUDGET_TOKENS
        except (TypeError, ValueError):
            budget_int = _MIN_THINKING_BUDGET_TOKENS
        if budget_int < _MIN_THINKING_BUDGET_TOKENS:
            budget_int = _MIN_THINKING_BUDGET_TOKENS
        thinking = {**thinking, "budget_tokens": budget_int}
        optional_params["thinking"] = thinking

        # SAP Bedrock Sonnet/Haiku require max_tokens > thinking.budget_tokens
        max_tokens = optional_params.get("max_tokens") or optional_params.get("max_completion_tokens")
        if isinstance(max_tokens, int) and max_tokens <= budget_int:
            optional_params["max_tokens"] = budget_int + _DEFAULT_THINKING_HEADROOM_TOKENS


def _normalize_tool_choice_for_sap(tool_choice: Any) -> Any:
    """Normalize Anthropic/Responses tool_choice shapes into OpenAI format for SAP."""
    if isinstance(tool_choice, str):
        return tool_choice
    if isinstance(tool_choice, dict):
        tc_type = tool_choice.get("type")
        if tc_type in ("auto", "none", "required"):
            return tc_type
        if tc_type == "any":
            return "required"
        if tc_type == "tool" and tool_choice.get("name"):
            return {"type": "function", "function": {"name": tool_choice["name"]}}
        if tc_type == "function":
            if isinstance(tool_choice.get("function"), dict) and tool_choice["function"].get("name"):
                return {"type": "function", "function": {"name": tool_choice["function"]["name"]}}
            if tool_choice.get("name"):
                return {"type": "function", "function": {"name": tool_choice["name"]}}
    return tool_choice


def _extract_input_function_call_sigs(contents: Any) -> List[Optional[str]]:
    """Walk raw Gemini `contents` using only standard Python types to extract per-call thoughtSignatures."""
    sigs: List[Optional[str]] = []
    items = [contents] if isinstance(contents, Mapping) else (contents if isinstance(contents, Sequence) else ())
    for content in items:
        if not isinstance(content, Mapping) or content.get("role") != "model":
            continue
        raw_parts = content.get("parts")
        parts = [raw_parts] if isinstance(raw_parts, Mapping) else (raw_parts if isinstance(raw_parts, Sequence) else ())
        for part in parts:
            if not isinstance(part, Mapping):
                continue
            fn_call = part.get("functionCall") or part.get("function_call")
            if not isinstance(fn_call, Mapping):
                continue
            fn_name = str(fn_call.get("name") or "")
            args_obj = fn_call.get("args") if isinstance(fn_call.get("args"), Mapping) else {}
            sig = (
                part.get("thoughtSignature")
                or part.get("thought_signature")
                or fn_call.get("thoughtSignature")
                or fn_call.get("thought_signature")
                or _lookup_thought_signature(fn_name, args_obj)
            )
            if isinstance(sig, str) and sig:
                _remember_thought_signature(fn_name, args_obj, sig)
                sigs.append(sig)
            else:
                sigs.append(None)
    return sigs


def _install_google_genai_adapter_patches() -> None:
    """Patch GoogleGenAIAdapter via thin post-processing wrappers (no private LiteLLM helpers)."""
    from litellm.google_genai.adapters.transformation import (
        GoogleGenAIAdapter,
        GoogleGenAIStreamWrapper,
    )

    # 1. Non-streaming response: attach `thoughtSignature` when tool_call.id carries `__sig_`
    original_msg_to_parts = GoogleGenAIAdapter._transform_openai_message_to_google_genai_parts

    def patched_msg_to_parts(self: Any, message: Any, *args: Any, **kwargs: Any) -> Sequence[Any]:
        parts = list(original_msg_to_parts(self, message, *args, **kwargs))
        tool_calls = getattr(message, "tool_calls", None) or []
        if not tool_calls:
            return parts

        fn_part_idx = 0
        for tc in tool_calls:
            while fn_part_idx < len(parts) and "functionCall" not in parts[fn_part_idx]:
                fn_part_idx += 1
            if fn_part_idx >= len(parts):
                break
            tc_id = getattr(tc, "id", None) or (tc.get("id") if isinstance(tc, Mapping) else None)
            sig = _extract_sig_from_tool_call_id(tc_id)
            if sig:
                fn_call = parts[fn_part_idx].get("functionCall") or {}
                _remember_thought_signature(fn_call.get("name", ""), fn_call.get("args"), sig)
                parts[fn_part_idx] = {**parts[fn_part_idx], "thoughtSignature": sig}
            fn_part_idx += 1
        return parts

    GoogleGenAIAdapter._transform_openai_message_to_google_genai_parts = patched_msg_to_parts

    # 2. Streaming response: track `id` (with `__sig_`) on wrapper and attach `thoughtSignature`
    original_delta_to_parts = (
        GoogleGenAIAdapter._transform_openai_delta_to_google_genai_parts_with_accumulation
    )

    def patched_delta_to_parts(self: Any, delta: Any, wrapper: Any, *args: Any, **kwargs: Any) -> Sequence[Any]:
        if not hasattr(wrapper, "_tool_call_ids_by_index"):
            wrapper._tool_call_ids_by_index = {}
        for tc in getattr(delta, "tool_calls", None) or []:
            idx = getattr(tc, "index", None)
            tc_id = getattr(tc, "id", None)
            if idx is not None and tc_id:
                wrapper._tool_call_ids_by_index[idx] = tc_id

        parts = list(original_delta_to_parts(self, delta, wrapper, *args, **kwargs))
        for i, part in enumerate(parts):
            fn_call = part.get("functionCall") if isinstance(part, Mapping) else None
            if not isinstance(fn_call, Mapping):
                continue
            sig = None
            for idx, tc_id in list(getattr(wrapper, "_tool_call_ids_by_index", {}).items()):
                if idx not in getattr(wrapper, "accumulated_tool_calls", {}):
                    sig = _extract_sig_from_tool_call_id(tc_id)
                    if sig:
                        break
            if sig:
                _remember_thought_signature(fn_call.get("name", ""), fn_call.get("args"), sig)
                parts[i] = {**part, "thoughtSignature": sig}
        return parts

    GoogleGenAIAdapter._transform_openai_delta_to_google_genai_parts_with_accumulation = (
        patched_delta_to_parts
    )

    original_stream_anext = GoogleGenAIStreamWrapper.__anext__

    async def patched_stream_anext(self: Any) -> Any:
        chunk = await original_stream_anext(self)
        if isinstance(chunk, Mapping) and isinstance(chunk.get("candidates"), list):
            for cand in chunk["candidates"]:
                content = cand.get("content") if isinstance(cand, Mapping) else None
                parts = content.get("parts") if isinstance(content, Mapping) else None
                if not isinstance(parts, list):
                    continue
                for i, part in enumerate(parts):
                    if not isinstance(part, Mapping) or "functionCall" not in part or "thoughtSignature" in part:
                        continue
                    fn_call = part["functionCall"]
                    sig = None
                    for tc_id in getattr(self, "_tool_call_ids_by_index", {}).values():
                        sig = _extract_sig_from_tool_call_id(tc_id)
                        if sig:
                            break
                    if sig and isinstance(fn_call, Mapping):
                        _remember_thought_signature(fn_call.get("name", ""), fn_call.get("args"), sig)
                        parts[i] = {**part, "thoughtSignature": sig}
        return chunk

    GoogleGenAIStreamWrapper.__anext__ = patched_stream_anext

    # 3. Inbound request: thin post-processor around `_transform_contents_to_messages`
    #    Calls upstream implementation first, then enriches `tool_call.id` with `__sig_<sig>`
    #    and pairs `tool` messages in FIFO order. Uses zero private LiteLLM helpers.
    original_transform_contents = GoogleGenAIAdapter._transform_contents_to_messages

    def patched_transform_contents_to_messages(
        self: Any,
        contents: object,
        *args: Any,
        **kwargs: Any,
    ) -> List[Any]:
        messages = list(original_transform_contents(self, contents, *args, **kwargs))
        try:
            sigs = _extract_input_function_call_sigs(contents)
            sig_iter = iter(sigs)
            pending_ids_by_name: Dict[str, List[str]] = defaultdict(list)
            call_counter = 0

            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                role = msg.get("role")
                if role == "assistant" and isinstance(msg.get("tool_calls"), list):
                    for tc in msg["tool_calls"]:
                        if not isinstance(tc, dict):
                            continue
                        call_counter += 1
                        fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
                        fn_name = str(fn.get("name") or "unknown")
                        sig = next(sig_iter, None)
                        if not sig:
                            try:
                                args_obj = json.loads(fn.get("arguments") or "{}")
                            except Exception:
                                args_obj = {}
                            sig = _lookup_thought_signature(fn_name, args_obj)
                        tc_id = (
                            f"vertex_tool_{call_counter}_{fn_name}__sig_{sig}"
                            if sig
                            else f"call_{call_counter}_{fn_name}"
                        )
                        tc["id"] = tc_id
                        pending_ids_by_name[fn_name].append(tc_id)
                elif role == "tool":
                    raw_tc_id = str(msg.get("tool_call_id") or "")
                    fn_name = raw_tc_id.removeprefix("call_") or "unknown"
                    queue = pending_ids_by_name.get(fn_name)
                    if queue:
                        msg["tool_call_id"] = queue.pop(0)
        except Exception:
            # Never break message translation if upstream message structure changes
            pass
        return messages

    GoogleGenAIAdapter._transform_contents_to_messages = patched_transform_contents_to_messages

    # 4. Map Gemini generationConfig.thinkingConfig -> reasoning_effort when translating to completion
    original_translate_gen_to_comp = GoogleGenAIAdapter.translate_generate_content_to_completion

    def patched_translate_gen_to_comp(
        self: Any,
        model: str,
        contents: object,
        config: Optional[Mapping[str, object]] = None,
        litellm_params: Any = None,
        **kwargs: Any,
    ) -> Any:
        result = original_translate_gen_to_comp(
            self, model=model, contents=contents, config=config, litellm_params=litellm_params, **kwargs
        )
        if isinstance(config, Mapping) and isinstance(result, dict) and "reasoning_effort" not in result:
            thinking_cfg = config.get("thinkingConfig") or config.get("thinking_config")
            if isinstance(thinking_cfg, Mapping):
                level = thinking_cfg.get("thinkingLevel") or thinking_cfg.get("thinking_level")
                budget = (
                    thinking_cfg.get("thinkingBudget")
                    if "thinkingBudget" in thinking_cfg
                    else thinking_cfg.get("thinking_budget")
                )
                if isinstance(level, str) and level:
                    level_map = {
                        "MINIMAL": "low",
                        "LOW": "low",
                        "MEDIUM": "medium",
                        "HIGH": "high",
                    }
                    mapped = level_map.get(level.upper())
                    if mapped:
                        result["reasoning_effort"] = mapped
                elif isinstance(budget, (int, str)):
                    try:
                        b_int = int(budget)
                        # Pitfall #12: thinkingBudget == 0 is rejected by AI Core; treat <= 0 as dynamic
                        if b_int > 0:
                            result["reasoning_effort"] = (
                                "low" if b_int < 8000 else ("medium" if b_int <= 24000 else "high")
                            )
                    except (TypeError, ValueError):
                        pass
        return result

    GoogleGenAIAdapter.translate_generate_content_to_completion = patched_translate_gen_to_comp


def _safe_patch(step: str, apply_fn: Any) -> None:
    """Apply one monkeypatch step defensively.

    If an upstream LiteLLM symbol was renamed/removed (so ``apply_fn`` raises),
    log a warning and skip just that step rather than aborting the whole install.
    This keeps unrelated fixes — notably the #11 schema coercion in
    ``sap.transform_request`` — working across LiteLLM upgrades.
    """
    try:
        apply_fn()
    except Exception as exc:  # defensive: never let one patch break proxy startup
        _logger.warning(
            "litellm_sap_schema_coercion: skipped patch '%s' (%s: %s)",
            step,
            type(exc).__name__,
            exc,
        )


def install() -> None:
    """Monkeypatch SAP Orchestration and Google GenAI adapters.

    Each patch runs through ``_safe_patch``: if an upstream LiteLLM symbol was
    renamed or removed, that one step logs a warning and is skipped instead of
    aborting the whole install (so unrelated fixes — notably the #11 schema
    coercion — still apply).
    """
    global _INSTALLED
    if _INSTALLED:
        return

    from litellm.llms.sap.chat.transformation import GenAIHubOrchestrationConfig

    # 1. Extend supported OpenAI params for SAP Orchestration models
    def _patch_supported_params() -> None:
        original_get_supported = GenAIHubOrchestrationConfig.get_supported_openai_params

        def patched_get_supported_openai_params(self: Any, model: str) -> list:
            params = list(original_get_supported(self, model))
            if model.startswith("gemini") and "tool_choice" not in params:
                params.append("tool_choice")
            if (
                model.startswith("gpt")
                or model.startswith("anthropic")
                or model.startswith("gemini")
            ) and "reasoning_effort" not in params:
                params.append("reasoning_effort")
            if model.startswith("anthropic") and "thinking" not in params:
                params.append("thinking")
            return params

        GenAIHubOrchestrationConfig.get_supported_openai_params = patched_get_supported_openai_params

    # 2. Coerce schemas, strip client_metadata, normalize tool_calls/thinking, and preserve tool_choice
    def _patch_transform_request() -> None:
        original_transform_request = GenAIHubOrchestrationConfig.transform_request

        def patched_transform_request(self: Any, *args: Any, **kwargs: Any) -> Any:
            model = kwargs.get("model") if "model" in kwargs else (args[0] if len(args) >= 1 else "")
            messages = kwargs.get("messages") if "messages" in kwargs else (args[1] if len(args) >= 2 else None)
            optional_params = (
                kwargs.get("optional_params") if "optional_params" in kwargs else (args[2] if len(args) >= 3 else None)
            )

            _normalize_messages_tool_calls(messages)
            _coerce_optional_params(optional_params)

            saved_tool_choice = None
            if isinstance(optional_params, dict):
                for unsupported_key in _SAP_UNSUPPORTED_PARAMS:
                    optional_params.pop(unsupported_key, None)
                _normalize_claude_thinking(str(model or ""), optional_params)
                if optional_params.get("tools") and optional_params.get("tool_choice") is not None:
                    saved_tool_choice = _normalize_tool_choice_for_sap(optional_params.get("tool_choice"))

            body = original_transform_request(self, *args, **kwargs)

            # Restore tool_choice into prompt_templating.model.params (upstream transform_request pops and discards it)
            if saved_tool_choice is not None and isinstance(body, dict):
                modules = body.get("config", {}).get("modules")
                target_modules = modules if isinstance(modules, list) else ([modules] if isinstance(modules, dict) else [])
                for mod in target_modules:
                    if not isinstance(mod, dict):
                        continue
                    pt = mod.get("prompt_templating")
                    if isinstance(pt, dict) and isinstance(pt.get("model"), dict):
                        model_cfg = pt["model"]
                        if not isinstance(model_cfg.get("params"), dict):
                            model_cfg["params"] = {}
                        model_cfg["params"]["tool_choice"] = saved_tool_choice

            return body

        GenAIHubOrchestrationConfig.transform_request = patched_transform_request

    _safe_patch("sap.get_supported_openai_params", _patch_supported_params)
    _safe_patch("sap.transform_request", _patch_transform_request)
    _safe_patch("google_genai.adapters", _install_google_genai_adapter_patches)
    _INSTALLED = True
