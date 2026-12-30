"""The one managed execution profile: provider, model and reasoning effort.

The managed Turn host is *selected* separately (see :mod:`.host_binding`); this
module owns the profile that runs on it. LoopX ships one product default per
field and the operator may override each field with at most one environment
variable, so the resolved profile is always a decided value rather than an
inference. A configured operator credential authenticates this profile; it never
chooses it.

The resolution is a pure function of an environment mapping so a caller can read
back what a governed Turn *would* use, with the source of every field, before
anything launches. The steward channel resolves its own model and effort from
this same profile, so the interactive channel and the bounded Turn cannot drift
onto two different managed models.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ...reasoning_effort import REASONING_EFFORTS
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from ..operator_credential import env_text as env_text

MANAGED_EXECUTION_PROFILE_SCHEMA_VERSION = "managed_execution_profile_v0"
CODEX_CLI_SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
DEFAULT_CODEX_TURN_SANDBOX = "workspace-write"

# Lightweight runtime ID list shared by CLI registration and OAR Turn host so
# importing ``loopx.cli_commands.turn`` never eagerly loads OAR host modules.
OAR_TURN_RUNTIME_CHOICES: tuple[str, ...] = (
    "codex",
    "claude",
    "dsh",
    "pi",
    "pi-durable",
    "opencode",
    "antigravity",
    "kimi",
    "qwen",
    "devin",
    "factory",
    "grok",
    "codebuddy",
    "qoder",
    "bottega",
    "cursor",
)

# Shipped product defaults for the managed executor. These are a product
# decision recorded once; the environment can override a field, but nothing is
# discovered and no credential participates in the choice.
MANAGED_PROVIDER_DEFAULT = "deepseek-official"
# The canonical id of DeepSeek-V4.1-Flash. The retired ``deepseek-v4-flash``
# spelling is still accepted by the vendor endpoint and remains available as an
# explicit override, but no shipped surface may name a retired id by default.
MANAGED_MODEL_DEFAULT = "deepseek-flash"
MANAGED_REASONING_EFFORT_DEFAULT = "high"

PROVIDER_ENV_VAR = "LOOPX_TURN_PROVIDER"
MODEL_ENV_VAR = "LOOPX_TURN_MODEL"
REASONING_EFFORT_ENV_VAR = "LOOPX_TURN_REASONING_EFFORT"
# The dsh adapter resolved these two names into the same fields before the
# profile was named. They keep working as the adapter's own compatibility
# spelling, at lower precedence than the canonical LoopX variable, and the
# readback names whichever variable actually applied.
LEGACY_PROVIDER_ENV_VAR = "DSH_PROVIDER"
LEGACY_MODEL_ENV_VAR = "DSH_MODEL"

PROFILE_SOURCE_PRODUCT_DEFAULT = "product_default"
PROFILE_SOURCE_ENV_OVERRIDE = "env_override"
# One caller-supplied value (a CLI flag on the invoking command) outranks the
# environment for that field only.
PROFILE_SOURCE_EXPLICIT_ARGUMENT = "explicit_argument"

# One typed reason for a profile LoopX cannot launch: the provider rejects an
# effort outside its vocabulary, so refusing here beats spending a Turn on a
# request the endpoint is known to reject.
INVALID_REASONING_EFFORT = "invalid_reasoning_effort"

_EXECUTION_PROFILE_METHOD = "turn_driver.execution_profile.resolve"
_EXECUTION_PROFILE_REQUEST_SCHEMA = "turn_driver_execution_profile_request_v0"
_PROFILE_ENV_VARS = (
    PROVIDER_ENV_VAR,
    LEGACY_PROVIDER_ENV_VAR,
    MODEL_ENV_VAR,
    LEGACY_MODEL_ENV_VAR,
    REASONING_EFFORT_ENV_VAR,
)


def _compact_profile_env(environ: Mapping[str, str] | None) -> dict[str, str | None]:
    source: Mapping[str, str] = os.environ if environ is None else environ
    out: dict[str, str | None] = {}
    for name in _PROFILE_ENV_VARS:
        raw = source.get(name)
        out[name] = None if raw is None else str(raw)
    return out


def managed_execution_profile(
    environ: Mapping[str, str] | None = None,
    *,
    provider: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """Return the resolved managed execution profile and every field's source."""

    response = effect_runtime_projection_result(
        _EXECUTION_PROFILE_METHOD,
        {
            "schema_version": _EXECUTION_PROFILE_REQUEST_SCHEMA,
            "operation": "resolve_profile",
            "env": _compact_profile_env(environ),
            "provider": provider,
            "model": model,
            "reasoning_effort": reasoning_effort,
            "supported_efforts": list(REASONING_EFFORTS),
        },
    )
    profile = response.get("profile")
    if not isinstance(profile, dict):
        raise RuntimeError(
            "turn_driver.execution_profile.resolve(resolve_profile) returned non-object profile"
        )
    return profile


def managed_profile_unavailable_reason(profile: Mapping[str, Any]) -> str | None:
    """Return the typed reason a resolved profile cannot launch, if any."""

    supported = profile.get("reasoning_effort_supported")
    if supported is not False:
        return None
    response = effect_runtime_projection_result(
        _EXECUTION_PROFILE_METHOD,
        {
            "schema_version": _EXECUTION_PROFILE_REQUEST_SCHEMA,
            "operation": "unavailable_reason",
            "reasoning_effort_supported": supported,
        },
    )
    reason = response.get("reason")
    return reason if isinstance(reason, str) else None


def managed_execution_profile_line(profile: Mapping[str, Any]) -> str:
    """Return the one-line profile an agent-facing payload carries."""

    response = effect_runtime_projection_result(
        _EXECUTION_PROFILE_METHOD,
        {
            "schema_version": _EXECUTION_PROFILE_REQUEST_SCHEMA,
            "operation": "format_profile_line",
            "provider": str(profile.get("provider") or ""),
            "model": str(profile.get("model") or ""),
            "reasoning_effort": str(profile.get("reasoning_effort") or ""),
        },
    )
    line = response.get("line")
    if not isinstance(line, str):
        raise RuntimeError(
            "turn_driver.execution_profile.resolve(format_profile_line) returned non-string line"
        )
    return line


def require_supported_reasoning_effort(effort: str) -> str:
    """Return the effort when the provider vocabulary accepts it."""

    try:
        response = effect_runtime_projection_result(
            _EXECUTION_PROFILE_METHOD,
            {
                "schema_version": _EXECUTION_PROFILE_REQUEST_SCHEMA,
                "operation": "validate_reasoning_effort",
                "effort": effort,
                "supported_efforts": list(REASONING_EFFORTS),
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    resolved = response.get("effort")
    if not isinstance(resolved, str):
        raise RuntimeError(
            "turn_driver.execution_profile.resolve(validate_reasoning_effort) returned non-string effort"
        )
    return resolved
