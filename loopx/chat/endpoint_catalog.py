"""The built-in chat endpoint rows every LoopX Chat channel ships.

``ChatRuntimeController.capabilities()`` reports two kinds of rows: the hosts
LoopX ships as built-ins, and the rows an owner registered through the endpoint
registry. Keeping the built-in rows here keeps each host's availability probe,
trust scope and transport kind in one place, so the controller's read model
stays a join over the catalog and the registry instead of a large literal.

Availability is a live probe, never a cached verdict: an uninstalled host must
render as *needs configuration* rather than as a session-open failure.
"""

from __future__ import annotations

from collections.abc import Mapping
import os
import shutil
from pathlib import Path
from typing import Any

from .dsh import STEWARD_SEGMENT_ENV, managed_dsh_chat_binding
from ..control_plane.operator_provider import operator_provider_environ
from ..control_plane.turn_driver.host_binding import MANAGED_TURN_HOST
from ..hosts.kiro_cli import (
    KIRO_CLI_CHAT_ADAPTER_KIND,
    KIRO_CLI_CHAT_AGENT_ID,
    KIRO_CLI_CHAT_DISPLAY_NAME,
)

OAR_CHAT_ADAPTER_KIND = "oar_runtime"

# Additional built-in OAR CLI runtimes not already surfaced by the dedicated
# built-in rows (codex, antigravity desktop LS, claude-code, dsh).
OAR_CHAT_RUNTIME_SPECS: tuple[dict[str, str], ...] = (
    {"agent_id": "opencode", "runtime_id": "opencode", "display_name": "OpenCode", "executable": "opencode"},
    {"agent_id": "pi", "runtime_id": "pi", "display_name": "Pi", "executable": "pi"},
    {"agent_id": "kimi", "runtime_id": "kimi", "display_name": "Kimi Code", "executable": "kimi"},
    {"agent_id": "qwen", "runtime_id": "qwen", "display_name": "Qwen Code", "executable": "qwen"},
    {"agent_id": "devin", "runtime_id": "devin", "display_name": "Devin", "executable": "devin"},
    {"agent_id": "factory", "runtime_id": "factory", "display_name": "Factory Droid", "executable": "droid"},
    {"agent_id": "grok", "runtime_id": "grok", "display_name": "Grok Build", "executable": "grok"},
    {"agent_id": "codebuddy", "runtime_id": "codebuddy", "display_name": "CodeBuddy Code", "executable": "codebuddy"},
    {"agent_id": "qoder", "runtime_id": "qoder", "display_name": "Qoder", "executable": "qodercli"},
    {"agent_id": "agy-cli", "runtime_id": "antigravity", "display_name": "Antigravity CLI", "executable": "agy"},
)

OAR_CHAT_RUNTIME_BY_AGENT_ID: dict[str, dict[str, str]] = {
    spec["agent_id"]: spec for spec in OAR_CHAT_RUNTIME_SPECS
}

# Built-in OAR CLI endpoints explicitly authorized for managed Goal sessions
# running with disclosed `unrestricted_explicit` permissions. Ordinary read-only
# chats remain fail-closed with `oar_read_only_unavailable`.
OAR_MANAGED_UNRESTRICTED_AGENT_IDS: frozenset[str] = frozenset({"agy-cli", "pi", "opencode"})
MANAGED_OAR_RUNTIME_BY_AGENT_ID: dict[str, dict[str, str]] = {
    **OAR_CHAT_RUNTIME_BY_AGENT_ID,
    "claude-code": {
        "agent_id": "claude-code",
        "runtime_id": "claude",
        "display_name": "Claude Code",
        "executable": "claude",
    },
}
MANAGED_UNRESTRICTED_OAR_AGENT_IDS: frozenset[str] = OAR_MANAGED_UNRESTRICTED_AGENT_IDS | {"claude-code"}
OAR_MANAGED_UNRESTRICTED_RUNTIME_IDS: frozenset[str] = frozenset(
    MANAGED_OAR_RUNTIME_BY_AGENT_ID[agent_id]["runtime_id"]
    for agent_id in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
)

# A Steward is an owner-scoped channel, so it may explicitly use a native
# unrestricted CLI only when its effective manager profile is trusted_owner.
# This does not admit ordinary Goal/project Chat or other OAR runtimes.
OAR_TRUSTED_OWNER_STEWARD_AGENT_IDS: frozenset[str] = frozenset({"agy-cli"})
TRUSTED_OWNER_STEWARD_AGENT_IDS = frozenset({"codex", "antigravity"}) | OAR_TRUSTED_OWNER_STEWARD_AGENT_IDS


def trusted_owner_oar(agent_id: str, runtime: Mapping[str, Any] | None) -> bool:
    return (agent_id in OAR_TRUSTED_OWNER_STEWARD_AGENT_IDS
            and isinstance(runtime, Mapping) and runtime.get("runtime_profile") == "trusted_owner")


def steward_oar_available(row: Mapping[str, Any], runtime: Mapping[str, Any] | None) -> bool:
    """Read the underlying endpoint facts, never a previously projected permission."""
    return (trusted_owner_oar(str(row.get("agent_id")), runtime)
            and row.get("source") == "builtin_oar" and row.get("adapter_kind") == "oar_runtime"
            and row.get("executable_installed") is True
            and row.get("unavailable_reason") == "oar_read_only_unavailable")


def project_steward_endpoint_capabilities(
    rows: list[dict[str, Any]], runtime_profile: object,
) -> list[dict[str, Any]]:
    runtime = {"runtime_profile": runtime_profile}
    return [
        {
            **row,
            "trusted_owner_steward_supported": row.get("agent_id") in TRUSTED_OWNER_STEWARD_AGENT_IDS,
            **({"steward_available": steward_oar_available(row, runtime)}
               if row.get("source") == "builtin_oar" else {}),
        }
        for row in rows
    ]


def _handoff_access(minimum: str, *additional: str) -> dict[str, Any]:
    """The minimum and supported modes of the managed transport, not a grant to a Task."""
    return {"managed_handoff_supported": True, "managed_handoff_permission": minimum,
            "managed_handoff_permissions": [minimum, *additional], "supports_turn_precondition": True}


def oar_chat_endpoints(*, include_unavailable: bool = False) -> list[dict[str, Any]]:
    """Live PATH-probed capability rows for additional built-in OAR CLI runtimes."""
    rows: list[dict[str, Any]] = []
    for spec in OAR_CHAT_RUNTIME_SPECS:
        readiness = _executable_readiness(spec["executable"])
        executable_installed = readiness.get("available") is True
        if not include_unavailable and not executable_installed:
            continue
        # Core Chat opens these runtimes read-only. Their native tools currently
        # have no verified read-only mode, even when the executable is installed.
        if executable_installed:
            readiness.update(available=False, unavailable_reason="oar_read_only_unavailable")
        rows.append(
            {
                "agent_id": spec["agent_id"],
                "display_name": spec["display_name"],
                "adapter_kind": OAR_CHAT_ADAPTER_KIND,
                "oar_runtime_id": spec["runtime_id"],
                **readiness,
                "executable_installed": executable_installed,
                **(_handoff_access("unrestricted_explicit") if spec["agent_id"] in OAR_MANAGED_UNRESTRICTED_AGENT_IDS else {}),
                "managed_unrestricted_available": bool(
                    executable_installed and spec["agent_id"] in OAR_MANAGED_UNRESTRICTED_AGENT_IDS
                ),
                "trusted_owner_steward_supported": (
                    spec["agent_id"] in OAR_TRUSTED_OWNER_STEWARD_AGENT_IDS
                ),
                "steward_available": False,
                "streaming": True,
                "resume": True,
                "interrupt": True,
                "steering": True,
                "tool_calls": True,
                # These OAR CLI runtimes refuse per-session native permission
                # overrides and cannot enforce a read-only native tool sandbox.
                "trust_scope": "unrestricted_native",
                "read_only_enforced": False,
                "source": "builtin_oar",
            }
        )
    return rows


def managed_host_capability(runtime_root: Path | None = None, *, verify_installation: bool = False) -> dict[str, Any]:
    """Project the managed host as a chat endpoint with its own verdict.

    A machine-store credential and the selected DSH engine are the same inputs
    the channel uses when it opens a conversation.
    """
    environ = operator_provider_environ(runtime_root)
    binding = managed_dsh_chat_binding(environ, verify_installation=verify_installation)
    profile = binding.get("execution_profile") or {}
    return {
        "agent_id": MANAGED_TURN_HOST,
        "display_name": "DeepSeek Harness (managed)",
        "adapter_kind": "deepseek_harness_segment",
        "available": binding.get("available") is True,
        "unavailable_reason": binding.get("unavailable_reason"),
        "streaming": True,
        "resume": True,
        "interrupt": True,
        "tool_calls": False,
        "trust_scope": "read_only",
        # The channel pins this for its own segments; naming it here keeps the
        # frontend's execution chip honest about the boundary.
        "sandbox_mode": STEWARD_SEGMENT_ENV["DSH_PERMISSION_MODE"],
        "execution_profile": profile,
        "output_token_budget": binding.get("output_token_budget"),
        "source": "builtin",
    }


def _executable_readiness(executable: str) -> dict[str, Any]:
    """Live PATH probe for a CLI-backed endpoint, naming the missing command."""

    if shutil.which(executable):
        return {"available": True, "executable": executable}
    return {"available": False, "executable": executable,
            "unavailable_reason": "executable_not_found"}


def _environment_readiness(variable: str) -> dict[str, Any]:
    """Presence probe for an API-key endpoint, naming the unset variable."""

    if os.environ.get(variable, "").strip():
        return {"available": True, "environment_variable": variable}
    return {"available": False, "environment_variable": variable,
            "unavailable_reason": "api_key_not_set"}


def _antigravity_readiness() -> dict[str, Any]:
    """Live local probe for Antigravity's LanguageServerService."""

    from ..capabilities.native_chat.antigravity_adapter import probe_antigravity_endpoint

    available, executable, detail = probe_antigravity_endpoint()
    if available:
        return {"available": True, "executable": executable, "detail": detail}
    return {
        "available": False,
        "executable": executable,
        "unavailable_reason": "antigravity_unavailable",
        "detail": detail,
    }


def builtin_chat_endpoints(
    *,
    codex_bin: str,
    claude_bin: str,
    kiro_cli_bin: str,
    runtime_root: Path | None = None,
    include_unavailable_oar: bool = False,
) -> list[dict[str, Any]]:
    """Return the built-in endpoints, managed host included.

    An unavailable built-in row names what is missing so the owner can repair
    it in place: ``unavailable_reason`` is ``executable_not_found`` with the
    probed ``executable``, or ``api_key_not_set`` with the ``environment_variable``.
    Availability itself stays a live probe; nothing is installed or granted.
    """

    from ..capabilities.native_chat.machine_defaults import MANAGED_CODEX_MODES

    return [
        {
            "agent_id": "codex",
            "display_name": "Codex",
            "adapter_kind": "codex_app_server",
            **_handoff_access(*MANAGED_CODEX_MODES),
            **_executable_readiness(codex_bin),
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "steering": True,
            "tool_calls": True,
            "trust_scope": "read_only",
            "source": "builtin",
        },
        {
            "agent_id": "antigravity",
            "display_name": "Antigravity (Gemini 4 Argon)",
            "adapter_kind": "antigravity_ls",
            **_antigravity_readiness(),
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "steering": True,
            "tool_calls": True,
            "trust_scope": "read_only",
            "source": "builtin",
        },
        {
            "agent_id": "claude-code",
            "display_name": "Claude Code",
            "adapter_kind": "claude_code_cli",
            "oar_runtime_id": "claude",
            **_handoff_access("unrestricted_explicit"),
            **(claude_readiness := _executable_readiness(claude_bin)),
            "managed_unrestricted_available": bool(claude_readiness.get("available") is True),
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "tool_calls": True,
            "trust_scope": "read_only",
            "source": "builtin",
        },
        {
            # Kiro CLI ships an ACP stdio agent (`kiro-cli acp`), so it is
            # reachable through the existing ACP adapter without a new
            # transport. It is a built-in row rather than something the owner
            # must hand-register, because LoopX already owns the host's facts;
            # `available` stays a live PATH probe so an uninstalled host renders
            # as needing configuration instead of failing at session open.
            "agent_id": KIRO_CLI_CHAT_AGENT_ID,
            "display_name": KIRO_CLI_CHAT_DISPLAY_NAME,
            "adapter_kind": KIRO_CLI_CHAT_ADAPTER_KIND,
            **_executable_readiness(kiro_cli_bin),
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "tool_calls": True,
            # Kiro owns its persistent permission rules. LoopX cancels
            # interactive ACP permission requests, but cannot turn an existing
            # host-level `allow` rule into a read-only sandbox.
            "trust_scope": "workspace_write",
            "source": "builtin",
        },
        {
            "agent_id": "anthropic-api",
            "display_name": "Claude API",
            "adapter_kind": "anthropic_messages_api",
            **_environment_readiness("ANTHROPIC_API_KEY"),
            "streaming": False,
            "resume": True,
            "interrupt": False,
            "tool_calls": True,
            "trust_scope": "read_only",
            "source": "builtin",
        },
        {
            "agent_id": "openai-api",
            "display_name": "OpenAI API",
            "adapter_kind": "openai_messages_api",
            **_environment_readiness("OPENAI_API_KEY"),
            "streaming": False,
            "resume": True,
            "interrupt": False,
            "tool_calls": True,
            "trust_scope": "read_only",
            "source": "builtin",
        },
        managed_host_capability(runtime_root),
        *oar_chat_endpoints(include_unavailable=include_unavailable_oar),
    ]
