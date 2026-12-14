"""Native context transport defaults, independent of capture and quota IO."""
from __future__ import annotations

import os
from typing import Any


# Use the bulk profile when no narrower host or caller budget applies.
NATIVE_CONTEXT_PAGE_BYTES = 64000
NATIVE_CONTEXT_PAGE_OUTPUT_BYTES = 64000
# The Antigravity CLI's command results can truncate a bulk JSON page before
# it reaches inference. This default includes the JSON framing and cursor.
ANTIGRAVITY_CONTEXT_PAGE_OUTPUT_BYTES = 10000
# Native openings cross a tool boundary, whether attached or linked. When
# that tool's cap is unknown, leave room for its wrapper in retained history.
NATIVE_CONTEXT_FIRST_READ_FALLBACK_BYTES = 10000
# A Markdown Inbox capture must remain readable in shells that do not
# declare the larger native profile, including with multilingual briefs.
NATIVE_INBOX_MARKDOWN_OUTPUT_BYTES = 5000
# Keep the configuration declaration usable by older installed readers too.
NATIVE_CONTEXT_LARGE_OUTPUT_BYTES = 64000
NATIVE_CONTEXT_HISTORY_TOKENS = 20000
NATIVE_CONTEXT_OUTPUT_ENV = "LOOPX_CONTEXT_PAGE_OUTPUT_BYTES"
NATIVE_CONTEXT_TRANSPORT_ENV = "LOOPX_EFFECT_RUNTIME_TRANSPORT"
NATIVE_CONTEXT_STDIO_CONFIG_KEY = f"shell_environment_policy.set.{NATIVE_CONTEXT_TRANSPORT_ENV}"


# Both persistent setup and post-compaction recovery must describe the nested
# output budgets. The hook may be the only instruction retained after loss.
NATIVE_CONTEXT_OUTPUT_GUIDANCE = (
    "For 64000-byte pages request reader max_output_tokens=22000 and code-mode exec pragma max_output_tokens=24000. "
)


def private_capture_supported() -> bool:
    """Whether this host has the POSIX identity needed for private capture IO."""
    return os.name == "posix" and callable(getattr(os, "getuid", None))


def managed_reader_profile(effective: dict[str, Any], overrides: dict[str, Any]) -> bool:
    """Qualify the same local reader budget as native Quota without raising a smaller cap."""
    if not private_capture_supported():
        return False
    key = "tool_output_token_limit"
    limit = overrides.get(key, effective.get(key))
    if limit is None:
        overrides[key] = NATIVE_CONTEXT_HISTORY_TOKENS
        return True
    return type(limit) is int and limit >= NATIVE_CONTEXT_HISTORY_TOKENS


def native_context_stdio_config(config: dict[str, Any] | None) -> dict[str, Any] | None:
    """Add the original reader transport without replacing the tool shell policy."""
    if not private_capture_supported():
        return config
    result = dict(config or {})
    environment = dict(result.get("shell_environment_policy", {}))
    environment["set"] = {**environment.get("set", {}), NATIVE_CONTEXT_TRANSPORT_ENV: "stdio"}
    if "include_only" in environment and NATIVE_CONTEXT_TRANSPORT_ENV not in environment["include_only"]:
        environment["include_only"] = [*environment["include_only"], NATIVE_CONTEXT_TRANSPORT_ENV]
    result["shell_environment_policy"] = environment
    return result


def native_context_page_budget(max_page_output_bytes: int | None = None) -> tuple[int, int]:
    output_bytes = NATIVE_CONTEXT_PAGE_OUTPUT_BYTES
    if max_page_output_bytes is not None:
        output_bytes = min(output_bytes, max_page_output_bytes)
    return min(NATIVE_CONTEXT_PAGE_BYTES, output_bytes), output_bytes
