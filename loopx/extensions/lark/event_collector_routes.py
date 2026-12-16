"""Additive, owner-local route reconciliation for a Lark event collector."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from ...control_plane.operator_inbox_binding import (
    local_private_config_digest,
    operator_inbox_binding,
)
from ...control_plane.projects.registry_codec import (
    load_project_registry,
    project_registry_transaction,
    require_runtime_compatible_project_registry,
)
from ...file_lock import exclusive_file_lock
from .event_collector import (
    CONFIG_SCHEMA_VERSION,
    MAX_ROUTE_COUNT,
    _project_config_path,
    _relative_project_path,
    load_lark_event_collector_config,
)
from .event_inbox import (
    ROUTE_KEY_PATTERN,
    load_lark_event_inbox_config,
)
from .identity_shapes import LARK_CHAT_ID_PATTERN

ROUTE_RECONCILE_SCHEMA_VERSION = "lark_event_collector_route_reconcile_v0"


def _route_reconcile_candidate(
    config: Mapping[str, Any],
    *,
    route_key: str,
    chat_id: str,
    event_inbox_config: str,
) -> tuple[dict[str, str], Path]:
    if config["schema_version"] != CONFIG_SCHEMA_VERSION:
        raise ValueError("collector route reconcile requires a v1 collector config")
    if not ROUTE_KEY_PATTERN.fullmatch(route_key):
        raise ValueError("route_key must be a lowercase public-safe token")
    if not LARK_CHAT_ID_PATTERN.fullmatch(chat_id):
        raise ValueError("chat_id must be a Lark oc_ chat id")
    root = Path(config["project"])
    inbox_ref, inbox_config_path = _relative_project_path(
        root,
        event_inbox_config,
        "event_inbox_config",
    )
    inbox = load_lark_event_inbox_config(
        project=root,
        config_path=inbox_config_path,
    )
    if config["enabled"] and not inbox["enabled"]:
        raise ValueError("enabled collector requires an enabled event inbox")
    if config["enabled"] and not inbox["thread_complete"]:
        raise ValueError(
            "collector lifecycle currently requires configured_chat_all capture"
        )
    reply = inbox["reply"]
    if reply.get("enabled") is True:
        if str(reply.get("chat_id") or "").strip() != chat_id:
            raise ValueError("collector route chat_id must match inbox reply chat_id")
        reply_profile = str(reply.get("sender_profile") or "").strip()
        if config.get("profile") and reply_profile != config["profile"]:
            raise ValueError(
                "collector route reply profile must match the collector profile"
            )
    return (
        {
            "route_key": route_key,
            "chat_id": chat_id,
            "event_inbox_config": inbox_ref,
        },
        inbox["inbox_path"],
    )


def _collector_config_payload(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("lark collector config must be readable JSON") from exc
    if not isinstance(payload, dict):
        raise TypeError("lark collector config must be a JSON object")
    return payload


def _collector_config_digest(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()[:16]


def _atomic_write_collector_config(path: Path, payload: Mapping[str, Any]) -> None:
    _atomic_write_bytes(
        path,
        (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )


def _atomic_write_bytes(path: Path, content: bytes) -> None:
    mode = path.stat().st_mode & 0o777
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        os.chmod(temporary, mode)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def _resolve_relative_config_path(project: Path, config_path: str) -> Path | None:
    relative = PurePosixPath(str(config_path or "").strip().replace("\\", "/"))
    if not relative.parts or relative.is_absolute() or ".." in relative.parts:
        return None
    resolved_project = project.expanduser().resolve()
    candidate = (resolved_project / Path(*relative.parts)).resolve()
    try:
        candidate.relative_to(resolved_project)
    except ValueError:
        return None
    return candidate


def _paths_refer_to_same_file(candidate: Path | None, target: Path) -> bool:
    """Match canonical collector paths including filesystem aliases such as case-insensitive spellings."""
    if candidate is None:
        return False
    if candidate == target:
        return True
    try:
        return os.path.samefile(candidate, target)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise ValueError(
            f"unable to verify collector file identity for registry binding: {exc}"
        ) from exc


def _assert_no_hardlinked_alias_bindings(
    matches: list[tuple[dict[str, Any], Path, str]],
    *,
    target_collector_path: Path,
) -> None:
    """Fail closed before replacing a file referenced through a distinct hardlinked path alias."""
    resolved_target = target_collector_path.expanduser().resolve()
    has_distinct_path_alias = any(
        (resolved_ref := _resolve_relative_config_path(repo_root, config_ref)) is not None
        and resolved_ref != resolved_target
        for _, repo_root, config_ref in matches
    )
    if not has_distinct_path_alias:
        return
    try:
        link_count = resolved_target.stat().st_nlink
    except OSError as exc:
        raise ValueError(
            f"unable to verify collector link count for aliased registry binding: {exc}"
        ) from exc
    if link_count <= 1:
        return
    raise ValueError(
        "collector config is referenced by a hardlinked path alias that atomic replacement cannot update safely"
    )


def _matching_registry_inbox_bindings(
    registry_payload: Mapping[str, Any],
    *,
    target_collector_path: Path,
    goal_id: str | None = None,
) -> tuple[list[tuple[dict[str, Any], Path, str]], list[tuple[dict[str, Any], Path, str]]]:
    """Collect in-scope and out-of-scope registry inbox bindings pointing to the exact collector file."""

    resolved_target = target_collector_path.expanduser().resolve()
    if goal_id is not None:
        normalized_goal_id = str(goal_id).strip()
        if not normalized_goal_id:
            raise ValueError("--goal-id must be a non-empty goal id when provided")
    else:
        normalized_goal_id = ""
    goals = registry_payload.get("goals")
    if not isinstance(goals, list):
        raise ValueError("registry file is missing a valid goals list")
    matched_goal = False
    in_scope: list[tuple[dict[str, Any], Path, str]] = []
    out_of_scope: list[tuple[dict[str, Any], Path, str]] = []
    for goal in goals:
        if not isinstance(goal, Mapping):
            continue
        current_goal_id = str(goal.get("id") or "").strip()
        is_in_scope = not normalized_goal_id or current_goal_id == normalized_goal_id
        if is_in_scope:
            matched_goal = True
        repo_raw = str(goal.get("repo") or "").strip()
        if not repo_raw:
            continue
        repo_root = Path(repo_raw).expanduser().resolve()
        control_plane = goal.get("control_plane")
        if not isinstance(control_plane, Mapping):
            continue
        agent_inboxes = control_plane.get("lark_event_inboxes")
        if not isinstance(agent_inboxes, Mapping):
            continue
        for binding in agent_inboxes.values():
            if not isinstance(binding, dict) or binding.get("enabled") is not True:
                continue
            config_ref = str(binding.get("config_path") or "").strip()
            if not config_ref:
                continue
            resolved_ref = _resolve_relative_config_path(repo_root, config_ref)
            if not _paths_refer_to_same_file(resolved_ref, resolved_target):
                continue
            if not str(binding.get("config_digest") or "").strip():
                continue
            entry = (binding, repo_root, config_ref)
            if is_in_scope:
                in_scope.append(entry)
            else:
                out_of_scope.append(entry)
    if normalized_goal_id and not matched_goal:
        raise ValueError("registry goal_id was not found for binding sync")
    return in_scope, out_of_scope


def _assert_no_out_of_scope_shared_bindings(
    out_of_scope: list[tuple[dict[str, Any], Path, str]],
) -> None:
    """Fail closed before mutating a collector file shared by bindings outside --goal-id."""

    if out_of_scope:
        raise ValueError(
            "collector config is shared by registry inbox bindings outside the requested goal_id; "
            "omit --goal-id to sync all matching bindings"
        )


def _assert_pre_sync_chain_of_custody(
    matches: list[tuple[dict[str, Any], Path, str]],
) -> None:
    """Fail closed if any matching registry inbox binding is already drifted."""

    for binding, repo_root, config_ref in matches:
        status = operator_inbox_binding(
            project=repo_root,
            config_path=config_ref,
            expected_digest=binding.get("config_digest"),
        )
        if status["binding_verified"] is not True:
            raise ValueError(
                "existing registry inbox binding is already drifted; reconcile via configure-goal before syncing"
            )


def _registry_sync_summary(
    *,
    requested: bool,
    status: str,
    matched_binding_count: int = 0,
    updated_binding_count: int = 0,
    verified: bool = False,
) -> dict[str, Any]:
    return {
        "requested": requested,
        "status": status,
        "matched_binding_count": matched_binding_count,
        "updated_binding_count": updated_binding_count,
        "verified": verified,
    }


def _prepare_route_reconcile(
    *,
    project: str | Path,
    config_path: str | Path,
    route_key: str,
    chat_id: str,
    event_inbox_config: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str], bool]:
    config = load_lark_event_collector_config(
        project=project,
        config_path=config_path,
    )
    raw = _collector_config_payload(Path(config["config_path"]))
    candidate, candidate_inbox_path = _route_reconcile_candidate(
        config,
        route_key=route_key,
        chat_id=chat_id,
        event_inbox_config=event_inbox_config,
    )
    exact_present = False
    for route in config["routes"]:
        if route["route_key"] == route_key:
            if (
                route["chat_id"] != chat_id
                or route["event_inbox_config_ref"] != candidate["event_inbox_config"]
            ):
                raise ValueError("collector route_key is already bound differently")
            exact_present = True
        elif route["chat_id"] == chat_id:
            raise ValueError("collector chat_id is already bound to another route")
        elif route["event_inbox_config_ref"] == candidate["event_inbox_config"]:
            raise ValueError(
                "collector event_inbox_config is already bound to another route"
            )
    if not exact_present:
        if len(config["routes"]) >= MAX_ROUTE_COUNT:
            raise ValueError(f"collector routes cannot exceed {MAX_ROUTE_COUNT}")
        existing_inbox_paths = {
            route["inbox"]["inbox_path"]
            for route in config["routes"]
            if route["inbox"]["inbox_path"] is not None
        }
        if candidate_inbox_path in existing_inbox_paths:
            raise ValueError("collector routes must use independent event inbox paths")
    return config, raw, candidate, exact_present


def _route_reconcile_receipt(
    *,
    status: str,
    route_key: str,
    route_count_before: int,
    route_count_after: int,
    config_digest_before: str,
    config_digest_after: str,
    write_performed: bool,
    readback_verified: bool,
    route_state: str,
    registry_binding_sync: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    receipt = {
        "ok": True,
        "schema_version": ROUTE_RECONCILE_SCHEMA_VERSION,
        "status": status,
        "route_key": route_key,
        "route_count_before": route_count_before,
        "route_count_after": route_count_after,
        "config_digest_before": config_digest_before,
        "config_digest_after": config_digest_after,
        "write_performed": write_performed,
        "runtime_reload_required": True,
        "runtime_reload_performed": False,
        "runtime_readback_verified": False,
        "chat_id_returned": False,
        "event_inbox_config_returned": False,
        "local_path_returned": False,
        "readback": {"verified": readback_verified, "route_state": route_state},
    }
    if registry_binding_sync is not None:
        receipt["registry_binding_sync"] = dict(registry_binding_sync)
    return receipt


def _restore_collector_config(
    path: Path,
    payload: Mapping[str, Any],
    *,
    expected_digest: str,
    original_bytes: bytes | None = None,
) -> None:
    if original_bytes is not None:
        _atomic_write_bytes(path, original_bytes)
        if path.read_bytes() != original_bytes:
            raise ValueError("collector route rollback byte readback mismatch")
        return
    _atomic_write_collector_config(path, payload)
    restored = _collector_config_payload(path)
    if _collector_config_digest(restored) != expected_digest:
        raise ValueError("collector route rollback readback mismatch")


def _reconcile_lark_event_collector_route_once(
    *,
    project: str | Path,
    config_path: str | Path,
    route_key: str,
    chat_id: str,
    event_inbox_config: str,
    execute: bool = False,
    registry_path: str | Path | None = None,
    sync_registry_binding: bool = False,
    goal_id: str | None = None,
) -> dict[str, Any]:
    config, raw, candidate, exact_present = _prepare_route_reconcile(
        project=project,
        config_path=config_path,
        route_key=route_key,
        chat_id=chat_id,
        event_inbox_config=event_inbox_config,
    )
    before_digest = _collector_config_digest(raw)
    path = Path(config["config_path"])
    resolved_registry: Path | None = None
    preview_sync: dict[str, Any] | None = None
    if sync_registry_binding:
        if registry_path is None:
            raise ValueError("registry file is required for registry binding sync")
        resolved_registry = Path(registry_path).expanduser()
        if not resolved_registry.is_file():
            raise ValueError("registry file does not exist for registry binding sync")
        registry_payload = load_project_registry(resolved_registry)
        require_runtime_compatible_project_registry(
            registry_payload,
            operation="Collector route registry binding sync",
        )
        pre_matches, pre_out_of_scope = _matching_registry_inbox_bindings(
            registry_payload,
            target_collector_path=path,
            goal_id=goal_id,
        )
        _assert_pre_sync_chain_of_custody(pre_matches)
        if not exact_present:
            _assert_no_out_of_scope_shared_bindings(pre_out_of_scope)
            _assert_no_hardlinked_alias_bindings(pre_matches, target_collector_path=path)
        if exact_present:
            preview_sync = _registry_sync_summary(
                requested=True,
                status="unchanged" if pre_matches else "no_matching_bindings",
                matched_binding_count=len(pre_matches),
                updated_binding_count=0,
                verified=True,
            )
        else:
            preview_sync = _registry_sync_summary(
                requested=True,
                status="preview_ready" if pre_matches else "no_matching_bindings",
                matched_binding_count=len(pre_matches),
                updated_binding_count=0,
                verified=False,
            )
    if exact_present:
        return _route_reconcile_receipt(
            status="already_applied",
            route_key=route_key,
            route_count_before=len(config["routes"]),
            route_count_after=len(config["routes"]),
            config_digest_before=before_digest,
            config_digest_after=before_digest,
            write_performed=False,
            readback_verified=True,
            route_state="present",
            registry_binding_sync=preview_sync,
        )
    proposed = {**raw, "routes": [*raw["routes"], candidate]}
    after_digest = _collector_config_digest(proposed)
    if not execute:
        return _route_reconcile_receipt(
            status="preview_ready",
            route_key=route_key,
            route_count_before=len(config["routes"]),
            route_count_after=len(config["routes"]) + 1,
            config_digest_before=before_digest,
            config_digest_after=after_digest,
            write_performed=False,
            readback_verified=False,
            route_state="planned",
            registry_binding_sync=preview_sync,
        )
    original_bytes = path.read_bytes()
    if sync_registry_binding and resolved_registry is not None:
        return _apply_route_reconcile_with_registry_sync(
            project=project,
            path=path,
            config=config,
            raw=raw,
            original_bytes=original_bytes,
            proposed=proposed,
            candidate=candidate,
            route_key=route_key,
            chat_id=chat_id,
            before_digest=before_digest,
            after_digest=after_digest,
            registry_path=resolved_registry,
            goal_id=goal_id,
        )
    readback = _apply_collector_route_write(
        project=project,
        path=path,
        raw=raw,
        original_bytes=original_bytes,
        proposed=proposed,
        candidate=candidate,
        route_key=route_key,
        chat_id=chat_id,
        before_digest=before_digest,
        after_digest=after_digest,
    )
    return _route_reconcile_receipt(
        status="applied",
        route_key=route_key,
        route_count_before=len(config["routes"]),
        route_count_after=len(readback["routes"]),
        config_digest_before=before_digest,
        config_digest_after=after_digest,
        write_performed=True,
        readback_verified=True,
        route_state="present",
    )


def _apply_collector_route_write(
    *,
    project: str | Path,
    path: Path,
    raw: Mapping[str, Any],
    original_bytes: bytes,
    proposed: Mapping[str, Any],
    candidate: Mapping[str, str],
    route_key: str,
    chat_id: str,
    before_digest: str,
    after_digest: str,
) -> dict[str, Any]:
    _atomic_write_collector_config(path, proposed)
    try:
        readback = load_lark_event_collector_config(
            project=project,
            config_path=path,
        )
        matches = [
            route
            for route in readback["routes"]
            if route["route_key"] == route_key
            and route["chat_id"] == chat_id
            and route["event_inbox_config_ref"] == candidate["event_inbox_config"]
        ]
        readback_raw = _collector_config_payload(path)
        if len(matches) != 1 or _collector_config_digest(readback_raw) != after_digest:
            raise ValueError("collector route readback mismatch")
    except (OSError, TypeError, ValueError) as readback_error:
        try:
            _restore_collector_config(
                path,
                raw,
                expected_digest=before_digest,
                original_bytes=original_bytes,
            )
        except (OSError, TypeError, ValueError) as rollback_error:
            raise ValueError(
                "collector route apply failed readback and rollback was not verified"
            ) from rollback_error
        raise ValueError(
            "collector route apply failed readback and was rolled back"
        ) from readback_error
    return readback


def _apply_route_reconcile_with_registry_sync(
    *,
    project: str | Path,
    path: Path,
    config: Mapping[str, Any],
    raw: Mapping[str, Any],
    original_bytes: bytes,
    proposed: Mapping[str, Any],
    candidate: Mapping[str, str],
    route_key: str,
    chat_id: str,
    before_digest: str,
    after_digest: str,
    registry_path: Path,
    goal_id: str | None,
) -> dict[str, Any]:
    with project_registry_transaction(
        registry_path,
        operation="lark_collector_route_reconcile_binding_sync",
    ) as transaction:
        tx_payload = transaction.payload_copy()
        require_runtime_compatible_project_registry(
            tx_payload,
            operation="Collector route registry binding sync",
        )
        tx_matches, tx_out_of_scope = _matching_registry_inbox_bindings(
            tx_payload,
            target_collector_path=path,
            goal_id=goal_id,
        )
        _assert_pre_sync_chain_of_custody(tx_matches)
        _assert_no_out_of_scope_shared_bindings(tx_out_of_scope)
        _assert_no_hardlinked_alias_bindings(tx_matches, target_collector_path=path)
        readback = _apply_collector_route_write(
            project=project,
            path=path,
            raw=raw,
            original_bytes=original_bytes,
            proposed=proposed,
            candidate=candidate,
            route_key=route_key,
            chat_id=chat_id,
            before_digest=before_digest,
            after_digest=after_digest,
        )
        if not tx_matches:
            return _route_reconcile_receipt(
                status="applied",
                route_key=route_key,
                route_count_before=len(config["routes"]),
                route_count_after=len(readback["routes"]),
                config_digest_before=before_digest,
                config_digest_after=after_digest,
                write_performed=True,
                readback_verified=True,
                route_state="present",
                registry_binding_sync=_registry_sync_summary(
                    requested=True,
                    status="no_matching_bindings",
                    matched_binding_count=0,
                    updated_binding_count=0,
                    verified=True,
                ),
            )
        original_registry_bytes: bytes | None = None
        registry_committed = False
        try:
            original_registry_bytes = registry_path.read_bytes()
            for binding, repo_root, config_ref in tx_matches:
                post_digest = local_private_config_digest(
                    project=repo_root,
                    config_path=config_ref,
                )
                if not post_digest:
                    raise ValueError("collector config digest unavailable after write")
                binding["config_digest"] = post_digest
            tx_payload["updated_at"] = (
                datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            )
            transaction.commit(tx_payload)
            registry_committed = True
            readback_registry = load_project_registry(registry_path)
            verified_matches, _ = _matching_registry_inbox_bindings(
                readback_registry,
                target_collector_path=path,
                goal_id=goal_id,
            )
            if len(verified_matches) != len(tx_matches):
                raise ValueError("registry binding sync readback count mismatch")
            _assert_pre_sync_chain_of_custody(verified_matches)
        except (OSError, TypeError, ValueError, RuntimeError) as sync_error:
            try:
                _restore_collector_config(
                    path,
                    raw,
                    expected_digest=before_digest,
                    original_bytes=original_bytes,
                )
                if registry_committed and original_registry_bytes is not None:
                    _atomic_write_bytes(registry_path, original_registry_bytes)
                    if registry_path.read_bytes() != original_registry_bytes:
                        raise ValueError("registry rollback byte readback mismatch")
            except (OSError, TypeError, ValueError) as rollback_error:
                raise ValueError(
                    "collector route registry binding sync failed and rollback was not verified"
                ) from rollback_error
            raise ValueError(
                "collector route registry binding sync failed and collector config was rolled back"
            ) from sync_error
    return _route_reconcile_receipt(
        status="applied",
        route_key=route_key,
        route_count_before=len(config["routes"]),
        route_count_after=len(readback["routes"]),
        config_digest_before=before_digest,
        config_digest_after=after_digest,
        write_performed=True,
        readback_verified=True,
        route_state="present",
        registry_binding_sync=_registry_sync_summary(
            requested=True,
            status="synced",
            matched_binding_count=len(tx_matches),
            updated_binding_count=len(tx_matches),
            verified=True,
        ),
    )


def reconcile_lark_event_collector_route(
    *,
    project: str | Path,
    config_path: str | Path,
    route_key: str,
    chat_id: str,
    event_inbox_config: str,
    execute: bool = False,
    registry_path: str | Path | None = None,
    sync_registry_binding: bool = False,
    goal_id: str | None = None,
) -> dict[str, Any]:
    """Plan or atomically apply one redacted, idempotent collector route."""

    if not execute:
        return _reconcile_lark_event_collector_route_once(
            project=project,
            config_path=config_path,
            route_key=route_key,
            chat_id=chat_id,
            event_inbox_config=event_inbox_config,
            execute=False,
            registry_path=registry_path,
            sync_registry_binding=sync_registry_binding,
            goal_id=goal_id,
        )
    path = _project_config_path(project, config_path)
    with exclusive_file_lock(path, operation="lark_collector_route_reconcile"):
        return _reconcile_lark_event_collector_route_once(
            project=project,
            config_path=path,
            route_key=route_key,
            chat_id=chat_id,
            event_inbox_config=event_inbox_config,
            execute=True,
            registry_path=registry_path,
            sync_registry_binding=sync_registry_binding,
            goal_id=goal_id,
        )
