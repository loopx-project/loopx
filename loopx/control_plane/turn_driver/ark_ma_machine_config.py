"""Machine configuration namespace for per-agent Ark Managed Agent bindings.

Allows a single LoopX Core daemon (and ``loopx turn --host ark-managed-agent``)
to bind multiple distinct managed agents under one Goal to different upstream
Ark Managed Agent IDs, environments, vaults, and read-only tool boundaries,
while preserving backward compatibility with global ``LOOPX_ARK_MA_*`` env vars.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
from typing import Any

from ...capabilities.machine_configuration.contract import MachineConfigurationNamespace

ARK_MANAGED_AGENT_NAMESPACE = "ark_managed_agent"
ARK_MANAGED_AGENT_SCHEMA = "ark_managed_agent_machine_configuration_v0"
DEFAULT_ARK_MA_AGENT_BINDINGS_ENV = "LOOPX_ARK_MA_AGENT_BINDINGS"

_DEFAULT_AGENT_ID_ENV = "LOOPX_ARK_MA_AGENT_ID"
_DEFAULT_ENVIRONMENT_ID_ENV = "LOOPX_ARK_MA_ENVIRONMENT_ID"
_DEFAULT_VAULT_IDS_ENV = "LOOPX_ARK_MA_VAULT_IDS"

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_MAX_BINDINGS = 64
_MAX_VAULTS = 32
_MAX_READ_ONLY_BASH_PREFIXES = 32
_MAX_READ_ONLY_BASH_PREFIX_CHARS = 256
_FORBIDDEN_PREFIX_SUBSTRINGS = (
    "\n",
    "\r",
    "\x00",
    ";",
    "&&",
    "||",
    "|",
    "`",
    "$(",
    "${",
    ">",
    "<",
    "&",
)


@dataclass(frozen=True)
class ArkMaAgentBinding:
    """Resolved upstream Ark Managed Agent binding for one managed agent or default."""

    ark_agent_id: str | None
    environment_id: str | None = None
    vault_ids: tuple[str, ...] = ()
    read_only_tools: bool = False
    read_only_bash_prefixes: tuple[str, ...] = ()
    use_model_auth: bool | None = None
    source: str = "unset"


def default_ark_managed_agent_configuration() -> dict[str, Any]:
    """Return the empty default machine configuration for Ark Managed Agent bindings."""
    return {
        "schema_version": ARK_MANAGED_AGENT_SCHEMA,
        "agent_bindings": {},
    }


def _normalize_single_binding(agent_key: str, raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"ark_managed_agent.agent_bindings.{agent_key} must be an object")
    allowed = {
        "ark_agent_id",
        "environment_id",
        "vault_ids",
        "read_only_tools",
        "read_only_bash_prefixes",
        "use_model_auth",
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(
            f"ark_managed_agent.agent_bindings.{agent_key} contains unsupported fields: "
            + ", ".join(unknown)
        )
    ark_agent_id = str(raw.get("ark_agent_id") or "").strip()
    if not ark_agent_id or not _SAFE_ID_RE.fullmatch(ark_agent_id):
        raise ValueError(
            f"ark_managed_agent.agent_bindings.{agent_key}.ark_agent_id must be a safe non-empty identifier"
        )
    env_raw = raw.get("environment_id")
    environment_id: str | None = None
    if env_raw is not None:
        environment_id = str(env_raw).strip() or None
        if environment_id is not None and not _SAFE_ID_RE.fullmatch(environment_id):
            raise ValueError(
                f"ark_managed_agent.agent_bindings.{agent_key}.environment_id must be a safe identifier"
            )
    vaults_raw = raw.get("vault_ids")
    vault_ids: list[str] = []
    if vaults_raw is not None:
        if not isinstance(vaults_raw, Sequence) or isinstance(vaults_raw, (str, bytes)):
            raise ValueError(
                f"ark_managed_agent.agent_bindings.{agent_key}.vault_ids must be a list of identifiers"
            )
        seen: set[str] = set()
        for item in vaults_raw:
            token = str(item or "").strip()
            if not token or not _SAFE_ID_RE.fullmatch(token):
                raise ValueError(
                    f"ark_managed_agent.agent_bindings.{agent_key}.vault_ids entries must be safe identifiers"
                )
            if token not in seen:
                seen.add(token)
                vault_ids.append(token)
        if len(vault_ids) > _MAX_VAULTS:
            raise ValueError(
                f"ark_managed_agent.agent_bindings.{agent_key}.vault_ids exceeds max {_MAX_VAULTS}"
            )
    read_only_raw = raw.get("read_only_tools", False)
    if type(read_only_raw) is not bool:
        raise ValueError(
            f"ark_managed_agent.agent_bindings.{agent_key}.read_only_tools must be a boolean"
        )
    prefixes_raw = raw.get("read_only_bash_prefixes")
    read_only_bash_prefixes: list[str] = []
    if prefixes_raw is not None:
        if not isinstance(prefixes_raw, Sequence) or isinstance(prefixes_raw, (str, bytes)):
            raise ValueError(
                f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes must be a list of command prefixes"
            )
        seen_prefixes: set[str] = set()
        for item in prefixes_raw:
            if not isinstance(item, str):
                raise ValueError(
                    f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes entries must be strings"
                )
            prefix_text = item.strip()
            if not prefix_text or len(prefix_text) > _MAX_READ_ONLY_BASH_PREFIX_CHARS:
                raise ValueError(
                    f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes entries must be non-empty strings up to {_MAX_READ_ONLY_BASH_PREFIX_CHARS} chars"
                )
            if any(bad in prefix_text for bad in _FORBIDDEN_PREFIX_SUBSTRINGS):
                raise ValueError(
                    f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes entries must not contain shell operators"
                )
            try:
                prefix_tokens = shlex.split(prefix_text)
            except ValueError as exc:
                raise ValueError(
                    f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes entry has invalid syntax: {exc}"
                ) from exc
            if not prefix_tokens:
                raise ValueError(
                    f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes entries must contain at least one token"
                )
            canonical = " ".join(prefix_tokens)
            if canonical not in seen_prefixes:
                seen_prefixes.add(canonical)
                read_only_bash_prefixes.append(canonical)
        if len(read_only_bash_prefixes) > _MAX_READ_ONLY_BASH_PREFIXES:
            raise ValueError(
                f"ark_managed_agent.agent_bindings.{agent_key}.read_only_bash_prefixes exceeds max {_MAX_READ_ONLY_BASH_PREFIXES}"
            )
    use_model_auth_raw = raw.get("use_model_auth", None)
    if use_model_auth_raw is not None and type(use_model_auth_raw) is not bool:
        raise ValueError(
            f"ark_managed_agent.agent_bindings.{agent_key}.use_model_auth must be a boolean"
        )
    normalized: dict[str, Any] = {
        "ark_agent_id": ark_agent_id,
        "read_only_tools": read_only_raw,
    }
    if read_only_bash_prefixes:
        normalized["read_only_bash_prefixes"] = read_only_bash_prefixes
    if use_model_auth_raw is not None:
        normalized["use_model_auth"] = use_model_auth_raw
    if environment_id is not None:
        normalized["environment_id"] = environment_id
    if vault_ids:
        normalized["vault_ids"] = vault_ids
    return normalized


def normalize_ark_managed_agent_configuration(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize machine-level Ark Managed Agent per-agent bindings."""
    allowed = {"schema_version", "agent_bindings"}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(
            "ark_managed_agent contains unsupported fields: " + ", ".join(unknown)
        )
    if raw.get("schema_version") != ARK_MANAGED_AGENT_SCHEMA:
        raise ValueError(f"ark_managed_agent must use {ARK_MANAGED_AGENT_SCHEMA}")
    raw_bindings = raw.get("agent_bindings", {})
    if not isinstance(raw_bindings, Mapping):
        raise ValueError("ark_managed_agent.agent_bindings must be an object")
    if len(raw_bindings) > _MAX_BINDINGS:
        raise ValueError(f"ark_managed_agent.agent_bindings exceeds max {_MAX_BINDINGS} entries")
    bindings: dict[str, dict[str, Any]] = {}
    for raw_key, raw_entry in raw_bindings.items():
        agent_key = str(raw_key or "").strip()
        if not agent_key or not _SAFE_ID_RE.fullmatch(agent_key):
            raise ValueError("ark_managed_agent.agent_bindings keys must be safe identifiers")
        bindings[agent_key] = _normalize_single_binding(agent_key, raw_entry)
    return {
        "schema_version": ARK_MANAGED_AGENT_SCHEMA,
        "agent_bindings": bindings,
    }


def ark_managed_agent_machine_configuration_namespace() -> MachineConfigurationNamespace:
    """Describe the ark_managed_agent machine configuration owner."""
    return MachineConfigurationNamespace(
        namespace=ARK_MANAGED_AGENT_NAMESPACE,
        schema_versions=frozenset({ARK_MANAGED_AGENT_SCHEMA}),
        normalize=normalize_ark_managed_agent_configuration,
        project_public=lambda value: dict(value),
        apply_public_update=lambda _current, update: dict(update),
        title="Ark Managed Agent bindings",
        description=(
            "Per-managed-agent upstream Ark Managed Agent ID, environment, vault, "
            "and read-only self-hosted tool bindings."
        ),
        default_configuration=default_ark_managed_agent_configuration(),
    )


def load_effective_ark_managed_agent_bindings(runtime_root: Path | None) -> dict[str, dict[str, Any]]:
    """Read normalized per-agent Ark Managed Agent bindings from machine configuration."""
    if runtime_root is None:
        return {}
    from ...capabilities.machine_configuration.builtins import (
        build_builtin_machine_configuration_registry,
    )
    from ...capabilities.machine_configuration.store import read_machine_configuration

    try:
        config = read_machine_configuration(
            runtime_root,
            registry=build_builtin_machine_configuration_registry(),
            namespace_ids=(ARK_MANAGED_AGENT_NAMESPACE,),
        )
    except Exception:
        return {}
    if not isinstance(config, Mapping):
        return {}
    namespaces = config.get("namespaces")
    if not isinstance(namespaces, Mapping):
        return {}
    raw = namespaces.get(ARK_MANAGED_AGENT_NAMESPACE)
    if not isinstance(raw, Mapping):
        return {}
    bindings = raw.get("agent_bindings")
    return dict(bindings) if isinstance(bindings, Mapping) else {}


def _parse_env_bindings(environ: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    raw_text = str(environ.get(DEFAULT_ARK_MA_AGENT_BINDINGS_ENV) or "").strip()
    if not raw_text:
        return {}
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    normalized: dict[str, dict[str, Any]] = {}
    for key, val in parsed.items():
        agent_key = str(key or "").strip()
        if not agent_key or not _SAFE_ID_RE.fullmatch(agent_key):
            continue
        if isinstance(val, str):
            val = {"ark_agent_id": val}
        try:
            normalized[agent_key] = _normalize_single_binding(agent_key, val)
        except ValueError:
            continue
    return normalized


def _parse_vault_ids_env(raw: str | None) -> tuple[str, ...]:
    if not raw or not raw.strip():
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def has_configured_ark_ma_agent_bindings(
    runtime_root: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Return True when at least one per-agent binding exists in machine config or env."""
    source = environ if environ is not None else os.environ
    if _parse_env_bindings(source):
        return True
    return bool(load_effective_ark_managed_agent_bindings(runtime_root))


def resolve_ark_ma_agent_binding(
    runtime_root: Path | None = None,
    *,
    managed_agent_id: str | None = None,
    ark_agent_id: str | None = None,
    environment_id: str | None = None,
    vault_ids: Sequence[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> ArkMaAgentBinding:
    """Resolve upstream Ark MA binding for a managed agent with safe fallback to globals."""
    source = environ if environ is not None else os.environ
    agent_key = str(managed_agent_id or "").strip()

    entry: dict[str, Any] | None = None
    entry_source = "unset"
    if agent_key:
        machine_bindings = load_effective_ark_managed_agent_bindings(runtime_root)
        if agent_key in machine_bindings:
            entry = machine_bindings[agent_key]
            entry_source = "machine_configuration"
        else:
            env_bindings = _parse_env_bindings(source)
            if agent_key in env_bindings:
                entry = env_bindings[agent_key]
                entry_source = "env_bindings"

    explicit_agent = str(ark_agent_id or "").strip() or None
    global_agent = str(source.get(_DEFAULT_AGENT_ID_ENV) or "").strip() or None
    resolved_agent = explicit_agent or (entry["ark_agent_id"] if entry else None) or global_agent
    if explicit_agent:
        resolved_source = "explicit"
    elif entry is not None:
        resolved_source = entry_source
    elif global_agent:
        resolved_source = "env_global"
    else:
        resolved_source = "unset"

    explicit_env = str(environment_id).strip() or None if environment_id is not None else None
    entry_env = str(entry.get("environment_id") or "").strip() or None if entry else None
    global_env = str(source.get(_DEFAULT_ENVIRONMENT_ID_ENV) or "").strip() or None
    resolved_env = explicit_env if environment_id is not None else (entry_env or global_env)

    if vault_ids is not None:
        resolved_vaults = tuple(str(v).strip() for v in vault_ids if isinstance(v, str) and v.strip())
    elif entry and entry.get("vault_ids"):
        resolved_vaults = tuple(str(v).strip() for v in entry["vault_ids"] if str(v).strip())
    else:
        resolved_vaults = _parse_vault_ids_env(source.get(_DEFAULT_VAULT_IDS_ENV))

    return ArkMaAgentBinding(
        ark_agent_id=resolved_agent,
        environment_id=resolved_env,
        vault_ids=resolved_vaults,
        read_only_tools=bool(entry.get("read_only_tools", False)) if entry else False,
        read_only_bash_prefixes=(
            tuple(str(item).strip() for item in entry.get("read_only_bash_prefixes", ()) if str(item).strip())
            if entry
            else ()
        ),
        use_model_auth=entry.get("use_model_auth") if entry and "use_model_auth" in entry else None,
        source=resolved_source,
    )
