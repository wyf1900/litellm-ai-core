"""SAP AI Core connection caching and startup pre-warm for LiteLLM Proxy.

Historically this module also monkeypatched ``LiteLLMCompletionResponsesConfig``
to bridge OpenAI Responses API ``type: "custom"`` tools (such as Codex CLI's
``apply_patch``) into Chat Completions ``function`` tools. As of
``litellm>=1.113.5``, upstream LiteLLM natively implements full bidirectional
``custom`` tool bridging in
``litellm.responses.litellm_completion_transformation.custom_tools`` (including
streaming & non-streaming ``custom_tool_call`` argument unwrapping). Keeping the
old ``input``-parameter monkeypatch conflicted with upstream's ``content``
parameter unwrapping and left ``custom_tool_call.input`` wrapped in raw JSON.

What remains necessary here is:
1. Process-level caching of the SAP OAuth token creator and orchestration
   ``deployment_url`` across per-request ``GenAIHubOrchestrationConfig``
   instances so synchronous management-API discovery calls (`/lm/deployments` +
   `/lm/configurations/{id}`) happen only once instead of blocking the asyncio
   event loop.
2. Startup ``prewarm()`` so the initial OAuth token fetch and deployment-URL
   discovery complete before user-facing Codex / Claude Code / Antigravity
   requests arrive.
"""
from typing import Callable, Optional


_INSTALLED = False

_shared_sap_token_creator: Optional[Callable[[], str]] = None
_shared_sap_base_url: Optional[str] = None
_shared_sap_resource_group: Optional[str] = None
_cached_sap_deployment_url: Optional[str] = None


def install() -> None:
    global _INSTALLED
    if _INSTALLED:
        return

    from litellm.llms.sap.chat.transformation import GenAIHubOrchestrationConfig

    # Share a single token-creator closure across all per-request instances so
    # credentials are resolved once and the OAuth token is refreshed only on expiry.
    _original_run_env_setup = GenAIHubOrchestrationConfig.run_env_setup

    def _patched_run_env_setup(self, service_key=None):
        global _shared_sap_token_creator, _shared_sap_base_url, _shared_sap_resource_group
        if service_key is not None:
            return _original_run_env_setup(self, service_key)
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

    # Cache the orchestration deployment URL at module level so management-API
    # discovery calls happen only once per process.
    def _patched_get_complete_url(self, *args, **kwargs):
        global _cached_sap_deployment_url
        if _cached_sap_deployment_url is None:
            _cached_sap_deployment_url = self.deployment_url
        return f"{_cached_sap_deployment_url.rstrip('/')}/v2/completion"

    GenAIHubOrchestrationConfig.get_complete_url = _patched_get_complete_url
    _INSTALLED = True


def prewarm() -> None:
    """Pre-warm the SAP AI Core connection at proxy startup.

    Triggers the OAuth token fetch and deployment-URL discovery synchronously
    before the proxy starts accepting requests. Errors are swallowed so that a
    transient SAP issue does not prevent the proxy from starting.
    """
    import logging
    import os

    _logger = logging.getLogger(__name__)

    model = os.environ.get("SAP_CODEX_MODEL", "gpt-6.1-sol")
    sap_model = model if model.startswith("sap/") else f"sap/{model}"

    try:
        import litellm

        litellm.completion(
            model=sap_model,
            messages=[{"role": "user", "content": "OK"}],
            max_tokens=5,
        )
        _logger.info("SAP AI Core pre-warm completed (model=%s)", sap_model)
    except Exception as exc:
        _logger.warning("SAP AI Core pre-warm failed (model=%s): %s", sap_model, exc)
