"""Machine-private VerifyTree pack configuration and Turn admission.

Local filesystem paths live exclusively inside ``~/.loopx/machine/configuration.json``
and are never projected into public inspections, Dashboard updates, Turn context
sources, ``doctor`` summaries, or ``canary premerge`` advisories.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .builtins import build_builtin_machine_configuration_registry
from .contract import MachineConfigurationNamespace
from .store import machine_configuration_store_path, read_machine_configuration

VERIFY_TREE_PACKS_NAMESPACE = "verify_tree_packs"
VERIFY_TREE_PACKS_MACHINE_SCHEMA = "verify_tree_packs_machine_configuration_v0"
VERIFY_TREE_PACKS_TURN_CONTEXT_SCHEMA = "external_verify_tree_packs_context_v0"
VERIFY_TREE_PACKS_HOOK_ID = "verify_tree_packs.turn_context"
VERIFY_TREE_PACKS_CAPABILITY_ID = "verify-tree-packs"
VERIFY_TREE_PACKS_CONTEXT_KIND = "external_verify_tree_packs"

VERIFY_TREE_PACK_ACCESS_MODES: tuple[str, ...] = ("read_only", "read_write_pr")
VERIFY_TREE_PACK_TIERS: tuple[str, ...] = ("L2_private_deep", "L3_held_out")

_MAX_PACKS = 32
_PACK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _normalize_pack_id(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].pack_id must be a string")
    pack_id = value.strip()
    if not pack_id or pack_id in {".", ".."} or not _PACK_ID_RE.fullmatch(pack_id):
        raise ValueError(
            "verify_tree_packs.packs[].pack_id must be a safe identifier without path separators"
        )
    return pack_id


def _normalize_repository_slug(value: object) -> str:
    from ..issue_fix.github_public import _REPO_PATTERN

    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].repository must be a string")
    repo = value.strip()
    if not _REPO_PATTERN.fullmatch(repo):
        raise ValueError(
            "verify_tree_packs.packs[].repository must be an owner/repo slug"
        )
    owner, name = repo.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise ValueError(
            "verify_tree_packs.packs[].repository must be an owner/repo slug"
        )
    return repo


def _normalize_local_path(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].local_path must be a string")
    raw = value.strip()
    if not raw or any(ch in raw for ch in ("\x00", "\n", "\r")):
        raise ValueError(
            "verify_tree_packs.packs[].local_path must be a non-empty single-line path"
        )
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise ValueError(
            "verify_tree_packs.packs[].local_path must be an absolute non-root path"
        )
    normalized = os.path.normpath(raw)
    resolved_check = Path(normalized)
    if resolved_check.parent == resolved_check:
        raise ValueError(
            "verify_tree_packs.packs[].local_path must be an absolute non-root path"
        )
    return normalized


def _normalize_access_mode(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].access_mode must be a string")
    mode = value.strip()
    if mode not in VERIFY_TREE_PACK_ACCESS_MODES:
        raise ValueError(
            "verify_tree_packs.packs[].access_mode must be read_only or read_write_pr"
        )
    return mode


def _normalize_tiers(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise TypeError("verify_tree_packs.packs[].tiers must be a list of tier names")
    tiers: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise TypeError("verify_tree_packs.packs[].tiers entries must be strings")
        tier = item.strip()
        if tier not in VERIFY_TREE_PACK_TIERS:
            raise ValueError(
                "verify_tree_packs.packs[].tiers must be a subset of "
                + ", ".join(VERIFY_TREE_PACK_TIERS)
            )
        if tier in seen:
            raise ValueError(f"verify_tree_packs.packs[].tiers contains duplicate tier: {tier}")
        seen.add(tier)
        tiers.append(tier)
    if not tiers:
        raise ValueError("verify_tree_packs.packs[].tiers must not be empty")
    return tiers


def normalize_verify_tree_packs_machine_configuration(
    raw: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and normalize the local ``verify_tree_packs`` namespace."""

    unknown = sorted(set(raw) - {"schema_version", "packs"})
    if unknown:
        raise ValueError(
            "verify_tree_packs contains unsupported fields: " + ", ".join(unknown)
        )
    schema_version = str(raw.get("schema_version") or "").strip()
    if schema_version != VERIFY_TREE_PACKS_MACHINE_SCHEMA:
        raise ValueError(
            f"verify_tree_packs must use {VERIFY_TREE_PACKS_MACHINE_SCHEMA}"
        )
    raw_packs = raw.get("packs")
    if not isinstance(raw_packs, (list, tuple)):
        raise TypeError("verify_tree_packs.packs must be a list")
    if len(raw_packs) > _MAX_PACKS:
        raise ValueError(f"verify_tree_packs.packs supports at most {_MAX_PACKS} packs")
    normalized_packs: list[dict[str, Any]] = []
    seen_pack_ids: set[str] = set()
    allowed_pack_fields = {"pack_id", "repository", "local_path", "access_mode", "tiers"}
    for entry in raw_packs:
        if not isinstance(entry, Mapping):
            raise TypeError("verify_tree_packs.packs entries must be JSON objects")
        unknown_pack = sorted(set(entry) - allowed_pack_fields)
        if unknown_pack:
            raise ValueError(
                "verify_tree_packs.packs entry contains unsupported fields: "
                + ", ".join(unknown_pack)
            )
        missing_pack = sorted(allowed_pack_fields - set(entry))
        if missing_pack:
            raise ValueError(
                "verify_tree_packs.packs entry is missing required fields: "
                + ", ".join(missing_pack)
            )
        pack_id = _normalize_pack_id(entry.get("pack_id"))
        if pack_id in seen_pack_ids:
            raise ValueError(f"verify_tree_packs.packs contains duplicate pack_id: {pack_id}")
        seen_pack_ids.add(pack_id)
        normalized_packs.append(
            {
                "pack_id": pack_id,
                "repository": _normalize_repository_slug(entry.get("repository")),
                "local_path": _normalize_local_path(entry.get("local_path")),
                "access_mode": _normalize_access_mode(entry.get("access_mode")),
                "tiers": _normalize_tiers(entry.get("tiers")),
            }
        )
    return {
        "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
        "packs": normalized_packs,
    }


def project_verify_tree_packs_public(value: Mapping[str, Any]) -> dict[str, Any]:
    """Return a public-safe view of ``verify_tree_packs`` with ``local_path`` stripped."""

    normalized = normalize_verify_tree_packs_machine_configuration(value)
    return {
        "schema_version": normalized["schema_version"],
        "packs": [
            {
                "pack_id": pack["pack_id"],
                "repository": pack["repository"],
                "local_path_configured": True,
                "access_mode": pack["access_mode"],
                "tiers": list(pack["tiers"]),
            }
            for pack in normalized["packs"]
        ],
    }


def _apply_verify_tree_packs_public_update(
    current: Mapping[str, Any] | None,
    update: Mapping[str, Any],
) -> dict[str, Any]:
    """Reject Dashboard writes to machine-private pack locators."""

    unknown = sorted(set(update) - {"schema_version"})
    if unknown:
        raise ValueError(
            "verify_tree_packs public update cannot write local-only fields: "
            + ", ".join(unknown)
        )
    if current is not None:
        return normalize_verify_tree_packs_machine_configuration(current)
    schema_version = str(update.get("schema_version") or "").strip()
    if schema_version != VERIFY_TREE_PACKS_MACHINE_SCHEMA:
        raise ValueError(
            f"verify_tree_packs must use {VERIFY_TREE_PACKS_MACHINE_SCHEMA}"
        )
    return {"schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA, "packs": []}


def _apply_verify_tree_packs_local_update(
    current: Mapping[str, Any] | None,
    update: Mapping[str, Any],
) -> dict[str, Any]:
    """Allow the local operator CLI to configure ``verify_tree_packs``."""

    base = (
        normalize_verify_tree_packs_machine_configuration(current)
        if current is not None
        else {"schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA, "packs": []}
    )
    unknown = sorted(set(update) - {"schema_version", "packs"})
    if unknown:
        raise ValueError(
            "verify_tree_packs update contains unsupported fields: " + ", ".join(unknown)
        )
    return normalize_verify_tree_packs_machine_configuration({**base, **dict(update)})


def verify_tree_packs_machine_configuration_namespace() -> MachineConfigurationNamespace:
    """Return the built-in ``verify_tree_packs`` machine-configuration contract."""

    return MachineConfigurationNamespace(
        namespace=VERIFY_TREE_PACKS_NAMESPACE,
        schema_versions=frozenset({VERIFY_TREE_PACKS_MACHINE_SCHEMA}),
        normalize=normalize_verify_tree_packs_machine_configuration,
        project_public=project_verify_tree_packs_public,
        apply_public_update=_apply_verify_tree_packs_public_update,
        local_only_fields=frozenset({"packs"}),
        apply_local_update=_apply_verify_tree_packs_local_update,
        title="External VerifyTree packs",
        description=(
            "Optional local checkouts of external VerifyTree packs for maintainers. "
            "Local filesystem paths stay machine-private inside configuration.json; "
            "public projections and Turn admissions expose only pack status, tiers, "
            "revisions, and contribution rules."
        ),
        documentation={"path": "docs/architecture/rfcs/verify-tree-v0.md"},
        default_configuration={
            "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
            "packs": [],
        },
    )


def read_configured_verify_tree_packs(runtime_root: Path) -> list[dict[str, Any]] | None:
    """Read normalized ``verify_tree_packs`` entries without probing unrelated owners."""

    store_path = machine_configuration_store_path(runtime_root)
    if not store_path.is_file() and not store_path.is_symlink():
        return None
    configuration = read_machine_configuration(
        runtime_root,
        registry=build_builtin_machine_configuration_registry(),
        namespace_ids=(VERIFY_TREE_PACKS_NAMESPACE,),
    )
    if configuration is None:
        return None
    raw = configuration.get("namespaces", {}).get(VERIFY_TREE_PACKS_NAMESPACE)
    if raw is None:
        return None
    return [dict(item) for item in raw["packs"]]


def extend_turn_start_dispatch(
    dispatch: dict[str, Any],
    *,
    runtime_root: Path,
    registry_path: Path,
    goal_id: str,
    agent_id: str | None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Attach ``external_verify_tree_packs`` Turn context only when packs are configured."""

    if not agent_id:
        return dispatch
    try:
        configured = read_configured_verify_tree_packs(runtime_root)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        config_error = True
    else:
        config_error = False
        if not configured:
            return dispatch

    from ...command_invocation import loopx_cli_argv
    from ...control_plane.capability_hooks import (
        TURN_START_HOOK_RESULT_SCHEMA_VERSION,
        TurnStartHookRegistration,
        dispatch_turn_start_hooks,
        merge_turn_start_dispatch,
    )

    snapshot: dict[str, Any] | None = None

    def produce() -> dict[str, Any]:
        nonlocal snapshot
        if config_error:
            return {
                "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
                "hook_id": VERIFY_TREE_PACKS_HOOK_ID,
                "capability_id": VERIFY_TREE_PACKS_CAPABILITY_ID,
                "phase": "turn_start",
                "status": "unavailable",
                "observation_count": 0,
                "agent_read_required": False,
                "external_reads_performed": False,
                "external_writes_performed": False,
                "local_private_state_mutated": False,
                "private_content_returned": False,
                "provider_payload_returned": False,
                "error_code": "verify_tree_packs_configuration_invalid",
            }
        from .verify_tree_packs import read_external_verify_tree_packs_turn_context

        try:
            snapshot = read_external_verify_tree_packs_turn_context(
                runtime_root=runtime_root,
                registry_path=registry_path,
                goal_id=goal_id,
                agent_id=agent_id,
                repo_root=repo_root,
            )
        except (OSError, TypeError, ValueError):
            return {
                "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
                "hook_id": VERIFY_TREE_PACKS_HOOK_ID,
                "capability_id": VERIFY_TREE_PACKS_CAPABILITY_ID,
                "phase": "turn_start",
                "status": "unavailable",
                "observation_count": 0,
                "agent_read_required": False,
                "external_reads_performed": False,
                "external_writes_performed": False,
                "local_private_state_mutated": False,
                "private_content_returned": False,
                "provider_payload_returned": False,
                "error_code": "verify_tree_packs_unavailable",
            }
        packs = snapshot.get("packs") or []
        return {
            "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
            "hook_id": VERIFY_TREE_PACKS_HOOK_ID,
            "capability_id": VERIFY_TREE_PACKS_CAPABILITY_ID,
            "phase": "turn_start",
            "status": "observed" if packs else "empty",
            "observation_count": len(packs),
            "agent_read_required": bool(packs),
            "external_reads_performed": False,
            "external_writes_performed": False,
            "local_private_state_mutated": False,
            "private_content_returned": False,
            "provider_payload_returned": False,
            "error_code": None,
        }

    command = shlex.join(
        [
            *loopx_cli_argv(),
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "machine-config",
            "inspect",
            "--format",
            "json",
        ]
    )
    hook = TurnStartHookRegistration(
        hook_id=VERIFY_TREE_PACKS_HOOK_ID,
        capability_id=VERIFY_TREE_PACKS_CAPABILITY_ID,
        requested_read_scope=("machine_configuration",),
        requested_write_scope=(),
        producer=produce,
        context_reader=lambda: (
            dict(snapshot)
            if snapshot is not None
            else {"ok": False, "error": "verify_tree_packs_snapshot_missing"}
        ),
        required_read={
            "kind": VERIFY_TREE_PACKS_CONTEXT_KIND,
            "command": command,
            "reason": (
                "Inspect mounted external VerifyTree pack status and contribution policy "
                "before work. Local paths stay private; packs grant no Goal or merge authority."
            ),
            "ordering": "before_work",
        },
    )
    extra = dispatch_turn_start_hooks((hook,))
    return merge_turn_start_dispatch(dispatch, extra, include_contexts=True)
