import logging
import os

_logger = logging.getLogger("litellm_sap_startup")


if os.environ.get("LITELLM_ENABLE_SAP_SCHEMA_COERCION", "1") == "1":
    try:
        from litellm_sap_schema_coercion import install as _install_schema_coercion

        _install_schema_coercion()
    except Exception as exc:  # never let patch loading crash proxy startup
        _logger.warning("SAP schema coercion not installed (%s: %s)", type(exc).__name__, exc)


if os.environ.get("LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE") == "1":
    try:
        from litellm_codex_custom_tool_bridge import install as _install

        _install()
    except Exception as exc:
        _logger.warning("SAP connection caching not installed (%s: %s)", type(exc).__name__, exc)

    if os.environ.get("LITELLM_SAP_PREWARM", "1") == "1":
        try:
            from litellm_codex_custom_tool_bridge import prewarm as _prewarm

            _prewarm()
        except Exception as exc:
            _logger.warning("SAP pre-warm failed (%s: %s)", type(exc).__name__, exc)
