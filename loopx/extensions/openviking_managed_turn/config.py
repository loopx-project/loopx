"""Machine configuration defaults and private credential loader for OpenViking turn memory."""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from ...capabilities.context_providers.openviking_scope import OPENVIKING_IDENTITY_RE
from ...capabilities.machine_configuration.contract import MachineConfigurationNamespace

OPENVIKING_MANAGED_TURN_NAMESPACE = "openviking_managed_turn"
OPENVIKING_MANAGED_TURN_SCHEMA = "openviking_managed_turn_plugin_v0"
_DEFAULT_TURN_MEMORY_USER_SPACE = "managed_turn"
_DEFAULT_TURN_RECALL_TIMEOUT_SECONDS = 3
_DEFAULT_TURN_SYNC_TIMEOUT_SECONDS = 5
_DEFAULT_TURN_DEDUP_TURNS = 8
_DEFAULT_TURN_RECALL_MAX_TOKENS = 800
_DEFAULT_TURN_SCORE_THRESHOLD_PERCENT = 45


def default_openviking_managed_turn_configuration() -> dict[str, Any]:
    """Return the default-off machine configuration for OpenViking turn memory."""
    return {
        "schema_version": OPENVIKING_MANAGED_TURN_SCHEMA,
        "enabled": False,
        "user_space": _DEFAULT_TURN_MEMORY_USER_SPACE,
        "auto_recall": True,
        "auto_sync": True,
        "commit_on_compaction": True,
        "goal_shared_memory": False,
        "recall_timeout_seconds": _DEFAULT_TURN_RECALL_TIMEOUT_SECONDS,
        "sync_timeout_seconds": _DEFAULT_TURN_SYNC_TIMEOUT_SECONDS,
        "dedup_turns": _DEFAULT_TURN_DEDUP_TURNS,
        "recall_max_tokens": _DEFAULT_TURN_RECALL_MAX_TOKENS,
        "score_threshold_percent": _DEFAULT_TURN_SCORE_THRESHOLD_PERCENT,
    }


def normalize_openviking_managed_turn_configuration(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize machine-level OpenViking turn-memory settings."""
    defaults = default_openviking_managed_turn_configuration()
    allowed = set(defaults)
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(
            "openviking_managed_turn contains unsupported fields: " + ", ".join(unknown)
        )
    if raw.get("schema_version") != OPENVIKING_MANAGED_TURN_SCHEMA:
        raise ValueError(f"openviking_managed_turn must use {OPENVIKING_MANAGED_TURN_SCHEMA}")
    for bool_key in ("enabled", "auto_recall", "auto_sync", "commit_on_compaction", "goal_shared_memory"):
        val = raw.get(bool_key, defaults[bool_key])
        if type(val) is not bool:
            raise ValueError(f"openviking_managed_turn.{bool_key} must be a boolean")
    user_space = str(raw.get("user_space", defaults["user_space"]) or "").strip()
    if not OPENVIKING_IDENTITY_RE.fullmatch(user_space):
        raise ValueError("openviking_managed_turn.user_space must use a safe identifier")
    recall_timeout = raw.get("recall_timeout_seconds", defaults["recall_timeout_seconds"])
    if type(recall_timeout) is not int or not 1 <= recall_timeout <= 15:
        raise ValueError(
            "openviking_managed_turn.recall_timeout_seconds must be an integer between 1 and 15"
        )
    sync_timeout = raw.get("sync_timeout_seconds", defaults["sync_timeout_seconds"])
    if type(sync_timeout) is not int or not 1 <= sync_timeout <= 30:
        raise ValueError(
            "openviking_managed_turn.sync_timeout_seconds must be an integer between 1 and 30"
        )
    dedup_turns = raw.get("dedup_turns", defaults["dedup_turns"])
    if type(dedup_turns) is not int or not 0 <= dedup_turns <= 50:
        raise ValueError(
            "openviking_managed_turn.dedup_turns must be an integer between 0 and 50"
        )
    recall_max_tokens = raw.get("recall_max_tokens", defaults["recall_max_tokens"])
    if type(recall_max_tokens) is not int or not 100 <= recall_max_tokens <= 4000:
        raise ValueError(
            "openviking_managed_turn.recall_max_tokens must be an integer between 100 and 4000"
        )
    score_threshold_percent = raw.get(
        "score_threshold_percent", defaults["score_threshold_percent"]
    )
    if type(score_threshold_percent) is not int or not 0 <= score_threshold_percent <= 100:
        raise ValueError(
            "openviking_managed_turn.score_threshold_percent must be an integer between 0 and 100"
        )
    return {
        "schema_version": OPENVIKING_MANAGED_TURN_SCHEMA,
        "enabled": bool(raw.get("enabled", defaults["enabled"])),
        "user_space": user_space,
        "auto_recall": bool(raw.get("auto_recall", defaults["auto_recall"])),
        "auto_sync": bool(raw.get("auto_sync", defaults["auto_sync"])),
        "commit_on_compaction": bool(
            raw.get("commit_on_compaction", defaults["commit_on_compaction"])
        ),
        "goal_shared_memory": bool(
            raw.get("goal_shared_memory", defaults["goal_shared_memory"])
        ),
        "recall_timeout_seconds": recall_timeout,
        "sync_timeout_seconds": sync_timeout,
        "dedup_turns": dedup_turns,
        "recall_max_tokens": recall_max_tokens,
        "score_threshold_percent": score_threshold_percent,
    }


def openviking_managed_turn_machine_configuration_namespace() -> MachineConfigurationNamespace:
    """Describe the opt-in openviking_managed_turn machine configuration owner."""
    return MachineConfigurationNamespace(
        namespace=OPENVIKING_MANAGED_TURN_NAMESPACE,
        schema_versions=frozenset({OPENVIKING_MANAGED_TURN_SCHEMA}),
        normalize=normalize_openviking_managed_turn_configuration,
        project_public=lambda value: dict(value),
        apply_public_update=lambda _current, update: dict(update),
        title="OpenViking turn memory",
        description=(
            "Opt-in host-owned OpenViking advisory context recall and epoch-scoped "
            "session sync for LoopX managed and quota turns."
        ),
        default_configuration=default_openviking_managed_turn_configuration(),
    )


def load_effective_openviking_managed_turn_setting(runtime_root: Path) -> dict[str, Any]:
    """Read normalized openviking_managed_turn configuration or return default-off."""
    from ...capabilities.machine_configuration.builtins import (
        build_builtin_machine_configuration_registry,
    )
    from ...capabilities.machine_configuration.store import read_machine_configuration

    registry = build_builtin_machine_configuration_registry()
    configuration = read_machine_configuration(
        runtime_root,
        registry=registry,
        namespace_ids=(OPENVIKING_MANAGED_TURN_NAMESPACE,),
    )
    stored = (configuration or {}).get("namespaces", {}).get(OPENVIKING_MANAGED_TURN_NAMESPACE)
    if isinstance(stored, Mapping):
        return normalize_openviking_managed_turn_configuration(stored)
    return default_openviking_managed_turn_configuration()


def load_openviking_managed_turn_credentials(runtime_root: Path) -> dict[str, Any] | None:
    """Load private OpenViking HTTP credentials from machine-local credential storage."""
    candidates = (
        runtime_root / "machine" / "credentials" / "openviking-managed-turn.json",
        runtime_root / "machine" / "credentials" / "steward-openviking.json",
    )
    for path in candidates:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(raw, Mapping):
            continue
        service_url = str(raw.get("service_url") or raw.get("url") or "").strip().rstrip("/")
        if not (service_url.startswith("http://") or service_url.startswith("https://")):
            continue
        creds: dict[str, Any] = {"service_url": service_url}
        api_key = str(raw.get("api_key") or "").strip()
        if api_key:
            creds["api_key"] = api_key
        account_id = str(raw.get("account_id") or "").strip()
        if account_id:
            creds["account_id"] = account_id
        user_id = str(raw.get("user_id") or "").strip()
        if user_id:
            creds["user_id"] = user_id
        raw_agent_users = raw.get("agent_user_ids")
        if isinstance(raw_agent_users, Mapping):
            agent_user_ids: dict[str, str] = {}
            for raw_aid, raw_uid in raw_agent_users.items():
                aid = str(raw_aid or "").strip()
                uid = str(raw_uid or "").strip()
                if aid and uid and OPENVIKING_IDENTITY_RE.fullmatch(uid):
                    agent_user_ids[aid] = uid
            if agent_user_ids:
                creds["agent_user_ids"] = agent_user_ids
        return creds
    return None
