import os


if os.environ.get("LITELLM_ENABLE_SAP_SCHEMA_COERCION", "1") == "1":
    from litellm_sap_schema_coercion import install as _install_schema_coercion

    _install_schema_coercion()


if os.environ.get("LITELLM_ENABLE_CODEX_CUSTOM_TOOL_BRIDGE") == "1":
    from litellm_codex_custom_tool_bridge import install as _install

    _install()

    if os.environ.get("LITELLM_SAP_PREWARM", "1") == "1":
        from litellm_codex_custom_tool_bridge import prewarm as _prewarm

        _prewarm()
