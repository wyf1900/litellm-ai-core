import os

import litellm

os.environ.setdefault("LITELLM_LOG", "DEBUG")

individual_vars = [
    "AICORE_AUTH_URL",
    "AICORE_CLIENT_ID",
    "AICORE_CLIENT_SECRET",
    "AICORE_BASE_URL",
    "AICORE_RESOURCE_GROUP",
]

tests = [
    ("OpenAI-compatible", "sap/gpt-4.1"),
    ("Anthropic-compatible", "sap/anthropic--claude-4.6-sonnet"),
]

print("=== SAP Gen AI Hub Setup Verification ===\n")

if os.environ.get("AICORE_SERVICE_KEY"):
    print("✓ Using AICORE_SERVICE_KEY authentication (includes resource group)")
else:
    missing = [var for var in individual_vars if not os.environ.get(var)]
    if missing:
        print(f"✗ Missing environment variables: {missing}")
        raise SystemExit(1)
    print("✓ Using individual variable authentication")
    print(f"✓ Resource group: {os.environ.get('AICORE_RESOURCE_GROUP')}")

print("\n=== Testing API Connection ===\n")

failed = False
for label, model in tests:
    try:
        response = litellm.completion(
            model=model,
            messages=[{"role": "user", "content": "Reply with exactly OK"}],
            max_tokens=20,
        )
        print(f"✓ {label}: {model} -> {response.choices[0].message.content!r}")
    except Exception as exc:
        failed = True
        print(f"✗ {label}: {model} -> {exc}")

if failed:
    print("\nTroubleshooting tips:")
    print("  1. Verify your SAP AI Core credentials and resource group")
    print("  2. Confirm the target models are deployed in the orchestration deployment")
    print("  3. Check outbound network access from this machine to the SAP endpoints")
    raise SystemExit(1)

print("\nSetup complete! SAP AI Core is reachable through LiteLLM.")
