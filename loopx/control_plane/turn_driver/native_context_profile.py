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


# Native adapter activation reuses scheduler-owned host declarations. These
# settings are presentation opt-ins, never host authentication or authority.
CONTEXT_DELIVERY_SETTINGS = ("off", "on", "auto")
DELTA_DELIVERY_SETTINGS = ("off", "auto")
# Only these hosts can run the ordinary claim from a lifecycle hook.
# A benchmark heartbeat still reads context and claims via its CLI.
CODEX_APP_PREPARATION_SCENARIOS = ("codex_app_heartbeat", "codex_app_ssh_goal")
CONTEXT_DELIVERY_SCENARIOS = ("codex_benchmark_heartbeat", *CODEX_APP_PREPARATION_SCENARIOS)


def context_delivery_for_arguments(args: Any, *, codex_machine_preference: bool = False) -> dict[str, Any]:
    """One declaration adapter for explicit CLI and inherited machine opt-ins."""
    fields = {key: getattr(args, key, None) for key in ("host_surface", "scheduler_owner", "execution_mode")}
    profiles = [value for value in (getattr(args, "runtime_profile", None),
        "codex_app_heartbeat" if getattr(args, "codex_app", False) else None,
        "trae_app" if getattr(args, "trae_app", False) else None,
        "antigravity_app" if getattr(args, "antigravity_app", False) else None) if value is not None]
    setting = getattr(args, "context_delivery", None)
    setting = ("off" if os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off" else "auto") if setting is None else setting
    delta = getattr(args, "delta_delivery", None)
    if len(profiles) > 1:
        return context_delivery_activation(setting, delta_delivery=delta)
    return context_delivery_activation(setting, runtime_profile=profiles[0] if profiles else None,
        scheduler_execution_context=fields if any(fields.values()) else None,
        benchmark_mode=os.environ.get("LOOPX_EXECUTION_MODE")
            if os.environ.get("LOOPX_CONTEXT_DELIVERY") == "on" else None,
        codex_machine_preference=codex_machine_preference, delta_delivery=delta)


def context_delivery_activation(setting: str, *, runtime_profile: str | None = None,
                                scheduler_execution_context: dict[str, Any] | None = None,
                                benchmark_mode: str | None = None,
                                codex_machine_preference: bool = False,
                                delta_delivery: str | None = None) -> dict[str, Any]:
    from ..scheduler.execution_context import (
        ExecutionMode, HostSurface, SchedulerOwner, resolve_scheduler_execution_context,
        scheduler_execution_context_for_runtime_profile,
    )

    if setting not in CONTEXT_DELIVERY_SETTINGS:
        raise ValueError("context-delivery must be off, on or auto")
    if delta_delivery is not None and delta_delivery not in DELTA_DELIVERY_SETTINGS:
        raise ValueError("delta-delivery must be off or auto")
    scenario = None
    captured_file_host = None
    # A lone legacy off is raw. An explicit pair can qualify Delta on the
    # full document without opting into progressive presentation.
    if delta_delivery == "auto" or (delta_delivery is None and setting != "off"):
        # Conflicting declarations cannot activate transport. The scheduler
        # owner still validates execution; this adapter does not repair it.
        if runtime_profile is not None and scheduler_execution_context is not None:
            resolution = resolve_scheduler_execution_context(None)
        elif runtime_profile is not None:
            resolution = scheduler_execution_context_for_runtime_profile(runtime_profile)
        else:
            resolution = resolve_scheduler_execution_context(scheduler_execution_context)
        context = resolution.context if resolution.ok else None
        if context is not None:
            if (context.host_surface is HostSurface.CODEX_APP
                    and context.scheduler_owner is SchedulerOwner.HOST_AUTOMATION
                    and context.execution_mode is ExecutionMode.HOSTED_AUTOMATION):
                scenario = "codex_app_heartbeat"
            elif (context.host_surface is HostSurface.CODEX_APP_SSH
                    and context.scheduler_owner is SchedulerOwner.AGENT_CLI_LOOP
                    and context.execution_mode is ExecutionMode.INTERACTIVE):
                scenario = "codex_app_ssh_goal"
            elif (context.host_surface is HostSurface.GENERIC_CLI
                    and context.scheduler_owner is SchedulerOwner.AGENT_CLI_LOOP
                    and context.execution_mode is ExecutionMode.INTERACTIVE
                    and benchmark_mode == "heartbeat"):
                scenario = "codex_benchmark_heartbeat"
            elif (not codex_machine_preference and context.scheduler_owner is SchedulerOwner.HOST_AUTOMATION
                    and context.execution_mode is ExecutionMode.HOSTED_AUTOMATION and setting == "on"):
                # File continuity requires explicit opt-in and all three built-in
                # capabilities. An inherited Codex preference never qualifies it.
                from ...hosts.capabilities import builtin_captured_file_host

                captured_file_host = builtin_captured_file_host(context.host_surface.value)
                if captured_file_host is not None:
                    scenario = context.host_surface.value
        if scenario is None and setting == "on":
            raise ValueError(
                "--context-delivery on requires a supported declared run mode: "
                "Codex App heartbeat (--codex-app or --runtime-profile codex_app_heartbeat), "
                "Codex App SSH Goal (--runtime-profile codex_app_ssh_goal), "
                "the Codex benchmark heartbeat worker, or Antigravity App (--antigravity_app). "
                "Missing, contradictory or unsupported "
                "declarations are rejected; use --context-delivery off for ordinary full delivery."
            )
    return {"requested": setting, "enabled": scenario is not None, "scenario": scenario,
        "progressive_enabled": setting != "off", "delta_delivery": "auto" if scenario else "off",
        "reason": "supported_declared_run_mode" if scenario else "progressive_only" if setting != "off" else "disabled",
        "supported_scenarios": list(CONTEXT_DELIVERY_SCENARIOS) + ([scenario] if captured_file_host else []),
        **({"captured_file_host": captured_file_host} if captured_file_host is not None else {})}
