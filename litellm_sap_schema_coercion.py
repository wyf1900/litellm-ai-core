"""Coerce proto3-JSON string-encoded integer JSON Schema constraints to numbers
before a request reaches SAP AI Core.

Clients such as the Antigravity CLI (`agy`) send tool function-declaration schemas
whose integer constraints are encoded as JSON *strings* — the proto3-JSON
representation of int64 (e.g. ``{"minLength": "1"}``). SAP AI Core's LLM Module
rejects these:

    400 - LLM Module: value at properties.<field>.minLength must be a number

LiteLLM forwards the schema verbatim, so we coerce the known int64 keywords inside
the SAP provider's ``transform_request`` — the single choke point every client shape
(``/v1/messages``, ``/v1/responses``, ``/v1/chat/completions``,
``/v1beta/.../generateContent``) funnels through before hitting SAP.

Scoped to the schema-bearing subtrees (tool ``parameters`` and ``response_format``) so
it never rewrites arbitrary client data under messages/contents.

Enabled by default; disable with ``LITELLM_ENABLE_SAP_SCHEMA_COERCION=0``.
"""
from __future__ import annotations

from typing import Any

_INSTALLED = False

# proto3-JSON encodes exactly these int64 JSON Schema keywords as strings.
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


def install() -> None:
    """Monkeypatch GenAIHubOrchestrationConfig.transform_request to coerce first."""
    global _INSTALLED
    if _INSTALLED:
        return

    from litellm.llms.sap.chat.transformation import GenAIHubOrchestrationConfig

    original = GenAIHubOrchestrationConfig.transform_request

    def patched_transform_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        optional_params = kwargs.get("optional_params")
        if optional_params is None and len(args) >= 3:
            optional_params = args[2]
        _coerce_optional_params(optional_params)
        return original(self, *args, **kwargs)

    GenAIHubOrchestrationConfig.transform_request = patched_transform_request
    _INSTALLED = True
