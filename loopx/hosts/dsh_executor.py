"""SDK availability and the output limit for the built-in DSH executor."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from typing import Any

# This module is the lightweight DSH owner. Inspecting launchability never
# imports the SDK, and the adapter uses the same per-request limit at launch.
DSH_RUNTIME_MODULE = "deepseek_harness"
DSH_RUNTIME_UNAVAILABLE = "dsh_runtime_unavailable"
REMEDY_CONFIGURE_DSH_RUNTIME = "configure_dsh_runtime"
DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION = "dsh_output_token_budget_v0"
DEFAULT_DSH_OUTPUT_TOKEN_LIMIT = 16_384
MAX_DSH_OPERATION_OUTPUT_TOKENS = 32_768
OUTPUT_TOKEN_LIMIT_SCOPE = "per_model_request"
INVALID_OUTPUT_TOKEN_LIMIT = "invalid_output_token_limit"


def dsh_runtime_importable(
    module_probe: Callable[[str], bool] | None = None,
) -> bool:
    """Whether the DeepSeek Harness runtime the built-in dsh host launches exists."""

    if module_probe is not None:
        return bool(module_probe(DSH_RUNTIME_MODULE))
    try:
        return importlib.util.find_spec(DSH_RUNTIME_MODULE) is not None
    except (ImportError, ValueError):
        return False


def valid_dsh_operation_token_limit(limit: int) -> bool:
    return type(limit) is int and 1 <= limit <= MAX_DSH_OPERATION_OUTPUT_TOKENS


def dsh_output_token_budget(max_tokens: int | None = None, *, operation: bool = False) -> dict[str, Any]:
    """Resolve the per-request limit shared by execution and its readback."""
    limit = DEFAULT_DSH_OUTPUT_TOKEN_LIMIT if max_tokens is None else max_tokens
    if operation:
        valid = valid_dsh_operation_token_limit(limit)
    else:
        valid = isinstance(limit, int) and not isinstance(limit, bool) and limit > 0
    return {
        "schema_version": DSH_OUTPUT_TOKEN_BUDGET_SCHEMA_VERSION,
        "scope": OUTPUT_TOKEN_LIMIT_SCOPE,
        "max_tokens": limit if valid else None,
        "valid": valid,
        "source": "product_default" if max_tokens is None else "explicit_argument",
        # DeepSeek Harness 0.1.5rc1 exposes neither of these controls.
        "final_response_reserve_supported": False,
        "hard_tool_budget_supported": False,
    }
