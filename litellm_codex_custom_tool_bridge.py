import json
from typing import Any, Callable, Dict, List, Optional


_INSTALLED = False

# Module-level caches so SAP OAuth token and deployment URL are computed once
# per proxy process instead of once per request.  Without this every request
# creates a new GenAIHubOrchestrationConfig instance, triggering a synchronous
# OAuth token fetch (~500 ms) plus 2+ synchronous management-API round-trips
# to discover the deployment URL (~1-5 s), all of which block the asyncio
# event loop and cause the first few Codex streaming requests to arrive at SAP
# before its model is warm, returning an empty stream and therefore never
# emitting the required `response.completed` event.
_shared_sap_token_creator: Optional[Callable[[], str]] = None
_shared_sap_base_url: Optional[str] = None
_shared_sap_resource_group: Optional[str] = None
_cached_sap_deployment_url: Optional[str] = None


def _to_dict(value: Any) -> Dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)

    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        dumped = model_dump(exclude_none=True, by_alias=True)
        if isinstance(dumped, dict):
            return dumped

    if hasattr(value, "__dict__"):
        return {
            key: val
            for key, val in vars(value).items()
            if not key.startswith("_")
        }

    return {}


def _format_hint(custom_format: Dict[str, Any]) -> str:
    format_type = custom_format.get("type")
    if format_type == "grammar":
        syntax = custom_format.get("syntax") or "grammar"
        definition = str(custom_format.get("definition") or "").strip()
        if definition:
            return (
                "The input string must satisfy this {} definition:\n{}".format(
                    syntax, definition
                )
            )
    if format_type == "text":
        return "The input must be a single raw string."
    return ""


def _build_function_description(tool: Dict[str, Any]) -> str:
    parts: List[str] = []

    description = str(tool.get("description") or "").strip()
    if description:
        parts.append(description)

    parts.append(
        "Codex custom tool bridge: put the entire tool payload into the single string parameter `input`."
    )

    format_hint = _format_hint(_to_dict(tool.get("format")))
    if format_hint:
        parts.append(format_hint)

    return "\n\n".join(parts)


def _convert_custom_tool(tool: Dict[str, Any]) -> Dict[str, Any]:
    name = str(tool.get("name") or "")
    return {
        "type": "function",
        "name": name,
        "description": _build_function_description(tool),
        "parameters": {
            "type": "object",
            "properties": {
                "input": {
                    "type": "string",
                    "description": "Raw input for the custom tool.",
                }
            },
            "required": ["input"],
            "additionalProperties": False,
        },
        "strict": False,
    }


def _convert_responses_tools(tools: Any) -> Any:
    if not isinstance(tools, list):
        return tools

    converted: List[Any] = []
    for raw_tool in tools:
        tool = _to_dict(raw_tool)
        if tool.get("type") == "custom":
            converted.append(_convert_custom_tool(tool))
        else:
            converted.append(raw_tool)
    return converted


def _convert_tool_choice(tool_choice: Any) -> Any:
    tool_choice_dict = _to_dict(tool_choice)
    if not tool_choice_dict:
        return tool_choice

    if tool_choice_dict.get("type") != "custom":
        return tool_choice

    name = tool_choice_dict.get("name")
    custom = tool_choice_dict.get("custom")
    if not name and isinstance(custom, dict):
        name = custom.get("name")

    if name:
        return {"type": "function", "function": {"name": name}}

    return "required"


_SAP_UNSUPPORTED_PARAMS = frozenset({"client_metadata"})


def install() -> None:
    global _INSTALLED
    if _INSTALLED:
        return

    from litellm.llms.sap.chat.transformation import GenAIHubOrchestrationConfig

    _original_sap_transform = GenAIHubOrchestrationConfig.transform_request

    def _patched_sap_transform(self, model, messages, optional_params, litellm_params, headers):
        cleaned = {k: v for k, v in optional_params.items() if k not in _SAP_UNSUPPORTED_PARAMS}
        return _original_sap_transform(self, model, messages, cleaned, litellm_params, headers)

    GenAIHubOrchestrationConfig.transform_request = _patched_sap_transform

    # --- SAP credential + deployment-URL caching ---
    # Share a single token-creator closure across all per-request instances so
    # the OAuth token is fetched at most once (and refreshed only on expiry).
    _original_run_env_setup = GenAIHubOrchestrationConfig.run_env_setup

    def _patched_run_env_setup(self, service_key=None):
        global _shared_sap_token_creator, _shared_sap_base_url, _shared_sap_resource_group
        if _shared_sap_token_creator is None:
            _original_run_env_setup(self, service_key)
            _shared_sap_token_creator = self.token_creator
            _shared_sap_base_url = self._base_url
            _shared_sap_resource_group = self._resource_group
        else:
            self.token_creator = _shared_sap_token_creator
            self._base_url = _shared_sap_base_url
            self._resource_group = _shared_sap_resource_group

    GenAIHubOrchestrationConfig.run_env_setup = _patched_run_env_setup

    # Cache the deployment URL so the management-API discovery calls (2+ sync
    # HTTP round-trips that block the event loop) happen only once per process.

    def _patched_get_complete_url(self, **kwargs):
        global _cached_sap_deployment_url
        if _cached_sap_deployment_url is None:
            _cached_sap_deployment_url = self.deployment_url
        return f"{_cached_sap_deployment_url}/v2/completion"

    GenAIHubOrchestrationConfig.get_complete_url = _patched_get_complete_url

    from litellm.responses.litellm_completion_transformation.transformation import (
        LiteLLMCompletionResponsesConfig,
    )

    original_transform_request = (
        LiteLLMCompletionResponsesConfig.transform_responses_api_request_to_chat_completion_request
    )
    original_is_tool_output = (
        LiteLLMCompletionResponsesConfig._is_input_item_tool_call_output
    )
    original_is_function_call = (
        LiteLLMCompletionResponsesConfig._is_input_item_function_call
    )
    original_transform_function_call = (
        LiteLLMCompletionResponsesConfig._transform_responses_api_function_call_to_chat_completion_message
    )
    original_transform_response = (
        LiteLLMCompletionResponsesConfig.transform_chat_completion_response_to_responses_api_response
    )

    def patched_transform_request(
        model: str,
        input: Any,
        responses_api_request: Dict[str, Any],
        custom_llm_provider: Optional[str] = None,
        stream: Optional[bool] = None,
        extra_headers: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> dict:
        adapted_request = dict(responses_api_request)

        if "tools" in adapted_request:
            adapted_request["tools"] = _convert_responses_tools(
                adapted_request.get("tools")
            )

        if "tool_choice" in adapted_request:
            adapted_request["tool_choice"] = _convert_tool_choice(
                adapted_request.get("tool_choice")
            )

        return original_transform_request(
            model=model,
            input=input,
            responses_api_request=adapted_request,
            custom_llm_provider=custom_llm_provider,
            stream=stream,
            extra_headers=extra_headers,
            **kwargs,
        )

    def patched_is_tool_output(input_item: Any, *args: Any, **kwargs: Any) -> bool:
        return original_is_tool_output(input_item, *args, **kwargs) or (
            _to_dict(input_item).get("type") == "custom_tool_call_output"
        )

    def patched_is_function_call(input_item: Any, *args: Any, **kwargs: Any) -> bool:
        return original_is_function_call(input_item, *args, **kwargs) or (
            _to_dict(input_item).get("type") == "custom_tool_call"
        )

    def patched_transform_function_call(
        function_call: Dict[str, Any], *args: Any, **kwargs: Any
    ) -> list:
        function_call_dict = _to_dict(function_call)
        if function_call_dict.get("type") == "custom_tool_call":
            bridged_function_call = dict(function_call_dict)
            bridged_function_call["arguments"] = json.dumps(
                {"input": bridged_function_call.get("input") or ""},
                ensure_ascii=True,
            )
            return original_transform_function_call(bridged_function_call, *args, **kwargs)

        return original_transform_function_call(function_call, *args, **kwargs)

    def patched_transform_response(
        request_input: Any,
        responses_api_request: Dict[str, Any],
        chat_completion_response: Any,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        response = original_transform_response(
            request_input,
            responses_api_request,
            chat_completion_response,
            *args,
            **kwargs,
        )

        if "tools" in responses_api_request:
            response.tools = responses_api_request.get("tools") or []
        if "tool_choice" in responses_api_request:
            response.tool_choice = responses_api_request.get("tool_choice")

        return response

    LiteLLMCompletionResponsesConfig.transform_responses_api_request_to_chat_completion_request = staticmethod(
        patched_transform_request
    )
    LiteLLMCompletionResponsesConfig._is_input_item_tool_call_output = staticmethod(
        patched_is_tool_output
    )
    LiteLLMCompletionResponsesConfig._is_input_item_function_call = staticmethod(
        patched_is_function_call
    )
    LiteLLMCompletionResponsesConfig._transform_responses_api_function_call_to_chat_completion_message = staticmethod(
        patched_transform_function_call
    )
    LiteLLMCompletionResponsesConfig.transform_chat_completion_response_to_responses_api_response = staticmethod(
        patched_transform_response
    )

    _INSTALLED = True


def prewarm() -> None:
    """
    Pre-warm the SAP AI Core connection at proxy startup.

    Triggers the OAuth token fetch and deployment-URL discovery synchronously
    before the proxy starts accepting Codex requests.  This moves the one-time
    blocking overhead out of the first user-facing request so that all Codex
    requests see a warm connection and a warm SAP model.

    Errors are swallowed so that a transient SAP issue does not prevent the
    proxy from starting.
    """
    import os
    import logging

    _logger = logging.getLogger(__name__)

    model = os.environ.get("SAP_CODEX_MODEL", "gpt-5.4")
    sap_model = f"sap/{model}"

    try:
        import litellm

        litellm.completion(
            model=sap_model,
            messages=[{"role": "user", "content": "OK"}],
            max_tokens=1,
        )
        _logger.info("SAP AI Core pre-warm completed (model=%s)", sap_model)
    except Exception as exc:
        _logger.warning("SAP AI Core pre-warm failed (model=%s): %s", sap_model, exc)
