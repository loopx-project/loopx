from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
import copy
from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
from typing import TypedDict

from .control_plane.coordination.shadow_management import shadow_maintenance_lock_target
from .control_plane.effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
from .control_plane.goals.global_registry_health import (
    ATTENTION_OVERRIDE_FIELDS as ATTENTION_OVERRIDE_FIELDS,
    ROUTE_FIELDS as ROUTE_FIELDS,
    _dict_items as _dict_items,
    _equal_except_key as _equal_except_key,
    _goals_by_id as _goals_by_id,
    _list_items as _list_items,
    _project_entries_by_id as _project_entries_by_id,
    _registry_projects as _registry_projects,
    _resolve_source_text as _resolve_source_text,
    _resolved_route_value as _resolved_route_value,
    _str_items as _str_items,
    collision_message as collision_message,
    merge_goal_entries as merge_goal_entries,
    merge_project_entries as merge_project_entries,
    preserve_attention_override as preserve_attention_override,
    render_global_goal_retirement_markdown as render_global_goal_retirement_markdown,
    render_global_sync_markdown as render_global_sync_markdown,
    route_collision as route_collision,
    route_snapshot as route_snapshot,
    same_source_registry as same_source_registry,
    sanitize_goal_for_global as sanitize_goal_for_global,
)
from .control_plane.projects.registry_codec import load_registry
from .control_plane.runtime.time import now_local_iso
from .file_lock import exclusive_cross_runtime_file_lock
from .paths import (
    global_registry_path as global_registry_path,
    resolve_runtime_root,
    select_default_runtime_root,
    validate_goal_id_path_segment,
)
from .registry import read_json, registry_goals
from .registry_writability import (
    global_write_denied_payload as global_write_denied_payload,
    is_write_denied_error,
    probe_registry_write_path,
)


class GlobalRegistryMutation(TypedDict):
    before: dict[str, object]
    after: dict[str, object]
    receipt: dict[str, object]
    backup_path: str | None
    wrote: bool


@dataclass(frozen=True, slots=True)
class GlobalRegistryReduction:
    payload: dict[str, object]
    receipt: dict[str, object]
    backup_label: str | None = None


def now_local() -> str:
    return now_local_iso()


def write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temp_path.replace(path)


def _load_global_registry(path: Path) -> dict[str, object]:
    return read_json(path) if path.exists() else {}


def _global_registry_backup_path(global_path: Path, label: str) -> Path:
    timestamp = now_local().replace(":", "").replace("-", "")
    return global_path.with_name(f"{global_path.name}.{label}-{timestamp}.bak")


def _mutate_global_registry_locked(
    global_path: Path,
    reducer: Callable[[dict[str, object]], GlobalRegistryReduction],
) -> GlobalRegistryMutation:
    current = _load_global_registry(global_path)
    reduction = reducer(copy.deepcopy(current))
    if not isinstance(reduction, GlobalRegistryReduction):
        raise TypeError("global registry reducer must return GlobalRegistryReduction")
    if not isinstance(reduction.payload, dict):
        raise TypeError("global registry reducer payload must be a JSON object")

    wrote = reduction.payload != current
    backup_path: str | None = None
    if wrote and reduction.backup_label and global_path.exists():
        backup = _global_registry_backup_path(global_path, reduction.backup_label)
        write_json(backup, current)
        backup_path = str(backup)
    if wrote:
        write_json(global_path, reduction.payload)

    return {
        "before": current,
        "after": reduction.payload,
        "receipt": reduction.receipt,
        "backup_path": backup_path,
        "wrote": wrote,
    }


def mutate_global_registry(
    global_path: Path,
    operation: str,
    reducer: Callable[[dict[str, object]], GlobalRegistryReduction],
) -> GlobalRegistryMutation:
    """Apply one authoritative global-registry read-modify-write transaction."""

    with exclusive_cross_runtime_file_lock(global_path, operation=operation):
        return _mutate_global_registry_locked(global_path, reducer)


def _sync_global_registry_reduction(
    current: Mapping[str, object],
    incoming: Sequence[Mapping[str, object]],
    incoming_projects: Sequence[Mapping[str, object]],
    *,
    allow_route_replacement: bool,
    schema_version_fallback: str,
    runtime_root: Path,
    synced_at: str,
    unchanged_siblings: Sequence[Mapping[str, object]] | None = None,
) -> GlobalRegistryReduction:
    """Reduce one global-registry snapshot with sanitized incoming goals."""

    existing_goals = current.get("goals")
    merged_goals, actions, synced_ids, collisions = merge_goal_entries(
        existing_goals if isinstance(existing_goals, list) else [],
        incoming,
        allow_route_replacement=allow_route_replacement,
        unchanged_siblings=unchanged_siblings,
    )
    merged_projects = merge_project_entries(
        _registry_projects(current, source="global registry"), incoming_projects
    )
    payload = dict(current)
    payload["schema_version"] = str(
        payload.get("schema_version") or schema_version_fallback or "0.1"
    )
    payload["updated_at"] = synced_at
    payload["common_runtime_root"] = str(runtime_root or select_default_runtime_root())
    payload["registry_role"] = "global-local"
    if merged_projects:
        payload["projects"] = merged_projects
    payload["goals"] = merged_goals
    if "updated_at" in current and _equal_except_key(payload, current, "updated_at"):
        payload["updated_at"] = current["updated_at"]
    return GlobalRegistryReduction(
        payload=payload,
        receipt={
            "merged_goals": merged_goals,
            "actions": actions,
            "synced_ids": synced_ids,
            "collisions": collisions,
        },
        backup_label=(
            "route-collision-backup" if collisions and allow_route_replacement else None
        ),
    )


def _global_goal_path(
    goal: Mapping[str, object], field: str, *, global_path: Path
) -> Path | None:
    value = goal.get(field)
    if not value:
        return None
    try:
        path = Path(str(value)).expanduser()
    except (OSError, RuntimeError):
        # An alias that no longer expands cannot name a live path; the record
        # keeps the raw value so a later reader sees what was declared.
        return None
    if path.is_absolute():
        return path
    repo = goal.get("repo")
    return (Path(str(repo)).expanduser() if repo else global_path.parent) / path


def _retire_closeout_payload(
    *,
    runtime_root: Path,
    retired_goal: Mapping[str, object],
    global_path: Path,
) -> dict[str, object]:
    """Run the retire hook after the committed removal, best effort only.

    The Goal is already gone from the registry, so nothing here may raise past
    the retirement receipt. With no command configured the record's declared
    path is never resolved, and one unusable record cannot stop the others.
    """

    from .lifecycle.goal_closeout import (
        GOAL_CLOSEOUT_LEDGER_SCHEMA_VERSION,
        goal_closeout_configuration,
        run_goal_closeout,
    )

    goal_id = str(retired_goal.get("id") or "").strip()
    unconfigured = {
        "schema_version": GOAL_CLOSEOUT_LEDGER_SCHEMA_VERSION,
        "goal_id": goal_id,
        "trigger": "retire-global-goal",
        "terminal_reason": "retired",
        "status": "not_configured",
        "ledger_recorded": False,
    }
    try:
        try:
            validate_goal_id_path_segment(goal_id)
        except ValueError:
            # Let the shared executor report the invalid id as it always has.
            return run_goal_closeout(
                runtime_root=runtime_root,
                goal_id=goal_id,
                repo=None,
                state_file=None,
                terminal_reason="retired",
                trigger="retire-global-goal",
            )
        configuration, configuration_error = goal_closeout_configuration(runtime_root)
        if configuration_error is None and not (configuration or {}).get("command"):
            return unconfigured
        state_file = _global_goal_path(
            retired_goal,
            "state_file",
            global_path=global_path,
        )
        if state_file is None:
            state_file = runtime_root / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
        goal_runtime_dir = runtime_root / "goals" / goal_id
        repo = retired_goal.get("repo")
        return run_goal_closeout(
            runtime_root=runtime_root,
            goal_id=goal_id,
            repo=str(repo) if repo else None,
            state_file=str(state_file),
            terminal_reason="retired",
            trigger="retire-global-goal",
            ledger_dir=(
                goal_runtime_dir
                if goal_runtime_dir.is_dir()
                else runtime_root / "closeout" / goal_id
            ),
        )
    except Exception as exc:  # the terminal command already finished
        return {
            **unconfigured,
            "status": "preparation_error",
            "error": f"{type(exc).__name__}: {exc}",
        }


def _retire_global_registry_reduction(
    current: Mapping[str, object],
    *,
    requested_ids: Sequence[str],
    global_path: Path,
    updated_at: str,
) -> GlobalRegistryReduction:
    raw_goals = current.get("goals")
    current_goals = raw_goals if isinstance(raw_goals, list) else []
    matches_by_id: dict[str, list[dict[str, object]]] = {
        goal_id: [
            goal
            for goal in current_goals
            if isinstance(goal, dict) and str(goal.get("id") or "") == goal_id
        ]
        for goal_id in requested_ids
    }
    missing_ids = [gid for gid, matches in matches_by_id.items() if not matches]
    duplicate_ids = [gid for gid, matches in matches_by_id.items() if len(matches) > 1]
    if missing_ids:
        raise ValueError(f"goal_id not found in global registry: {', '.join(missing_ids)}")
    if duplicate_ids:
        raise ValueError(
            "global registry contains duplicate goal ids; deduplicate before retirement: "
            + ", ".join(duplicate_ids)
        )

    inspections: list[dict[str, object]] = []
    blocked_ids: list[str] = []
    for goal_id in requested_ids:
        goal = matches_by_id[goal_id][0]
        source_path = _global_goal_path(goal, "source_registry", global_path=global_path)
        state_path = _global_goal_path(goal, "state_file", global_path=global_path)
        source_missing = source_path is None or not source_path.exists()
        state_missing = state_path is None or not state_path.exists()
        eligible = source_missing and state_missing
        if not eligible:
            blocked_ids.append(goal_id)
        inspections.append(
            {
                "goal_id": goal_id,
                "eligible": eligible,
                "source_registry_missing": source_missing,
                "state_file_missing": state_missing,
            }
        )
    if blocked_ids:
        raise ValueError(
            "refusing to retire goal(s) with a live source_registry or state_file: "
            + ", ".join(blocked_ids)
        )

    retired = set(requested_ids)
    retained_goals = [
        goal
        for goal in current_goals
        if not (isinstance(goal, dict) and str(goal.get("id") or "") in retired)
    ]
    updated = dict(current)
    updated["updated_at"] = updated_at
    updated["goals"] = retained_goals
    return GlobalRegistryReduction(
        payload=updated,
        receipt={
            "inspections": inspections,
            "global_goal_count_before": len(current_goals),
            "global_goal_count_after": len(retained_goals),
            "retired_goals": [
                dict(matches_by_id[goal_id][0]) for goal_id in requested_ids
            ],
        },
        backup_label="retire-goal-backup",
    )


def retire_global_registry_goals(
    *,
    runtime_root_override: str | None,
    goal_ids: Sequence[str],
    execute: bool,
) -> dict[str, object]:
    requested_ids = list(
        dict.fromkeys(goal_id.strip() for goal_id in goal_ids if goal_id.strip())
    )
    if not requested_ids:
        raise ValueError("at least one explicit --goal-id is required")

    runtime_root = (
        Path(runtime_root_override).expanduser()
        if runtime_root_override
        else select_default_runtime_root()
    )
    global_path = global_registry_path(runtime_root)
    if not global_path.exists():
        raise FileNotFoundError(f"global registry does not exist: {global_path}")

    updated_at = now_local()

    def reduce_retire(current: Mapping[str, object]) -> GlobalRegistryReduction:
        return _retire_global_registry_reduction(
            current, requested_ids=requested_ids, global_path=global_path, updated_at=updated_at
        )

    receipt = reduce_retire(_load_global_registry(global_path)).receipt
    backup_path: str | None = str(
        _global_registry_backup_path(global_path, "retire-goal-backup")
    )
    writability: dict[str, object] = {}

    def result_payload(ok: bool, **extra: object) -> dict[str, object]:
        return {
            "ok": ok,
            "schema_version": "loopx_global_goal_retirement_v0",
            "dry_run": False if not ok else not execute,
            "execute": execute,
            "global_registry": str(global_path),
            "runtime_root": str(runtime_root),
            "requested_goal_ids": requested_ids,
            "retired_goal_ids": requested_ids if (ok and execute) else [],
            "inspections": receipt["inspections"],
            "backup_path": backup_path if ok else None,
            "backup_written": bool(backup_path) if (ok and execute) else False,
            "wrote": execute if ok else False,
            "global_registry_writability": writability,
            **extra,
        }

    if execute:
        writability = probe_registry_write_path(global_path, create_parent=True)
        if not writability.get("ok"):
            return result_payload(
                False,
                error=str(writability.get("error") or "global registry is not writable"),
                recommended_action=writability.get("recommended_action"),
            )

        canonical_runtime_root = global_path.expanduser().resolve().parent
        with ExitStack() as stack:
            for goal_id in sorted(requested_ids):
                stack.enter_context(
                    exclusive_cross_runtime_file_lock(
                        shadow_maintenance_lock_target(canonical_runtime_root, goal_id),
                        operation="retire_global_registry_goal_canonical",
                        timeout_seconds=CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
                    )
                )
            mutation = mutate_global_registry(
                global_path, "retire_global_registry_goals", reduce_retire
            )
        receipt = mutation["receipt"]
        backup_path = mutation["backup_path"]

    closeouts: list[dict[str, object]] = []
    if execute:
        for retired_goal in _dict_items(receipt.get("retired_goals")):
            if not str(retired_goal.get("id") or "").strip():
                continue
            # The removal is committed. Each record prepares its own inputs, so
            # one unusable path stays a per-record diagnostic.
            closeouts.append(
                _retire_closeout_payload(
                    runtime_root=runtime_root,
                    retired_goal=retired_goal,
                    global_path=global_path,
                )
            )

    return result_payload(
        True,
        planned_retired_goal_ids=requested_ids,
        global_goal_count_before=receipt["global_goal_count_before"],
        global_goal_count_after=receipt["global_goal_count_after"],
        updated_at=updated_at,
        closeouts=closeouts,
    )


def _load_sync_route(
    registry_path: Path, runtime_root_override: str | None
) -> tuple[Path, dict[str, object], Path, Path]:
    source = registry_path.expanduser()
    if not source.exists():
        raise FileNotFoundError(f"registry file does not exist: {source}")
    payload = load_registry(source)
    runtime_root = resolve_runtime_root(
        payload,
        runtime_root_override,
        registry_path=source,
    )
    return source, payload, runtime_root, global_registry_path(runtime_root)


def _unpack_sync_receipt(
    receipt: Mapping[str, object],
) -> tuple[list[object], list[str], list[str], list[dict[str, object]]]:
    return (
        _list_items(receipt.get("merged_goals")),
        _str_items(receipt.get("actions")),
        _str_items(receipt.get("synced_ids")),
        _dict_items(receipt.get("collisions")),
    )


def _sync_project_registry_to_global_once(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: str | None = None,
    dry_run: bool = False,
    allow_route_replacement: bool = False,
    expected_runtime_root: str | None = None,
    expected_project: Path | None = None,
    _global_registry_lock_held: bool = False,
    _expected_global_registry: Path | None = None,
    _lock_write_denied: OSError | None = None,
) -> dict[str, object]:
    registry_path, project_registry, runtime_root, global_path = _load_sync_route(
        registry_path, runtime_root_override
    )
    if expected_runtime_root is not None:
        # Validate the exact snapshot this sync will merge. The publication
        # transaction has already ended by the time the global lock is taken,
        # so checking only its earlier payload leaves a runtime-switch window.
        expected_runtime = Path(expected_runtime_root).expanduser().resolve()
        source_runtime = resolve_runtime_root(
            project_registry, None, registry_path=registry_path
        ).resolve()
        if source_runtime != expected_runtime:
            raise ValueError(
                f"{goal_id or 'Goal route'}: project registry now routes its Goals to "
                f"{source_runtime}, not {expected_runtime}"
            )
        if expected_project is not None and goal_id:
            source_goal = next(
                (goal for goal in registry_goals(project_registry) if str(goal.get("id")) == goal_id),
                None,
            )
            source_repo = str((source_goal or {}).get("repo") or "")
            if not source_repo or Path(source_repo).expanduser().resolve() != expected_project.expanduser().resolve():
                raise ValueError(
                    f"{goal_id}: project registry no longer keeps this Goal in {expected_project}"
                )
    if (
        _expected_global_registry is not None
        and global_path.absolute() != _expected_global_registry.absolute()
    ):
        raise ValueError(
            "global registry route changed while waiting for the write lock; retry"
        )
    if registry_path.resolve() == global_path.resolve():
        return {
            "ok": True,
            "dry_run": dry_run,
            "skipped": True,
            "reason": "source registry is already the global registry",
            "registry": str(registry_path),
            "global_registry": str(global_path),
            "runtime_root": str(runtime_root),
            "synced_goal_ids": [],
            "actions": [],
        }

    all_source_goals = registry_goals(project_registry)
    goals = (
        [goal for goal in all_source_goals if str(goal.get("id")) == goal_id]
        if goal_id
        else all_source_goals
    )
    if goal_id and not goals:
        raise ValueError(f"goal id not found in source registry: {goal_id}")

    synced_at = now_local()
    incoming = [
        sanitize_goal_for_global(goal, source_registry=registry_path, synced_at=synced_at)
        for goal in goals
    ]
    unchanged_siblings = (
        [
            sanitize_goal_for_global(
                sibling, source_registry=registry_path, synced_at=synced_at
            )
            for sibling in all_source_goals
            if str(sibling.get("id")) != goal_id
        ]
        if goal_id
        else []
    )
    project_ids = {
        str(goal.get("project_id"))
        for goal in goals
        if str(goal.get("project_id") or "").strip()
    }
    projects_by_id = _project_entries_by_id(
        _registry_projects(project_registry, source="source registry"),
        source="source registry",
    )
    missing_project_ids = sorted(project_ids - projects_by_id.keys())
    if missing_project_ids:
        raise ValueError(
            "goal references a missing ProjectRecord: " + ", ".join(missing_project_ids)
        )
    incoming_projects = [projects_by_id[project_id] for project_id in sorted(project_ids)]
    schema_version_fallback = str(project_registry.get("schema_version") or "0.1")

    def reduce_current(current: Mapping[str, object]) -> GlobalRegistryReduction:
        return _sync_global_registry_reduction(
            current,
            incoming,
            incoming_projects,
            allow_route_replacement=allow_route_replacement,
            schema_version_fallback=schema_version_fallback,
            runtime_root=runtime_root,
            synced_at=synced_at,
            unchanged_siblings=unchanged_siblings,
        )

    merged_goals, actions, synced_ids, collisions = _unpack_sync_receipt(
        reduce_current(_load_global_registry(global_path)).receipt
    )
    backup_path: str | None = None
    writability: dict[str, object] | None = None

    def write_denied(exc: BaseException) -> dict[str, object]:
        return global_write_denied_payload(
            registry_path=registry_path,
            global_path=global_path,
            runtime_root=runtime_root,
            dry_run=dry_run,
            goals=goals,
            merged_goals=merged_goals,
            actions=actions,
            attempted_goal_ids=synced_ids,
            route_collisions=collisions,
            allow_route_replacement=allow_route_replacement,
            backup_path=backup_path,
            synced_at=synced_at,
            exc=exc,
            writability=writability,
        )

    if not dry_run:
        writability = probe_registry_write_path(global_path, create_parent=True)
        if _lock_write_denied is not None or not writability.get("ok"):
            raw_errno = writability.get("errno")
            exc = _lock_write_denied or PermissionError(
                raw_errno if isinstance(raw_errno, int) else errno.EPERM,
                str(writability.get("error") or "global registry is not writable"),
                str(global_path),
            )
            return write_denied(exc)

    try:
        if not dry_run:
            mutation = (
                _mutate_global_registry_locked(global_path, reduce_current)
                if _global_registry_lock_held
                else mutate_global_registry(
                    global_path, "sync_global_registry", reduce_current
                )
            )
            merged_goals, actions, synced_ids, collisions = _unpack_sync_receipt(
                mutation["receipt"]
            )
            backup_path = mutation["backup_path"]
        elif collisions and allow_route_replacement:
            backup_path = str(_global_registry_backup_path(global_path, "route-collision-backup"))
    except OSError as exc:
        if not is_write_denied_error(exc):
            raise
        return write_denied(exc)

    return {
        "ok": True,
        "dry_run": dry_run,
        "skipped": False,
        "registry": str(registry_path),
        "global_registry": str(global_path),
        "runtime_root": str(runtime_root),
        "source_goal_count": len(goals),
        "global_goal_count": len(merged_goals),
        "synced_goal_ids": synced_ids,
        "actions": actions,
        "route_collisions": collisions,
        "route_replacement_allowed": allow_route_replacement,
        "backup_path": backup_path,
        "updated_at": synced_at,
        # Unchanged Goals retain the timestamp from their committed projection.
        **({"goal_synced_at": _goals_by_id(merged_goals)[goal_id].get("synced_at")} if goal_id else {}),
        "wrote": not dry_run,
        "global_registry_writability": writability or {},
    }


def sync_project_registry_to_global(
    *,
    registry_path: Path,
    runtime_root_override: str | None,
    goal_id: str | None = None,
    dry_run: bool = False,
    allow_route_replacement: bool = False,
    expected_runtime_root: str | None = None,
    expected_project: Path | None = None,
    _global_registry_lock_held: bool = False,
) -> dict[str, object]:
    """Sync a fresh source snapshot while holding the target registry lock."""

    if dry_run or _global_registry_lock_held:
        return _sync_project_registry_to_global_once(
            registry_path=registry_path,
            runtime_root_override=runtime_root_override,
            goal_id=goal_id,
            dry_run=dry_run,
            allow_route_replacement=allow_route_replacement,
            expected_runtime_root=expected_runtime_root,
            expected_project=expected_project,
            _global_registry_lock_held=_global_registry_lock_held,
        )

    source_registry, _, _, target_registry = _load_sync_route(
        registry_path, runtime_root_override
    )
    if source_registry.resolve() == target_registry.resolve():
        # This route's global registry is the source registry itself, which a
        # caller such as configure-goal already owns through the source
        # transaction lock. Acquiring the cross-runtime lock here would wait
        # on this process while holding the source lock, so a single-runtime
        # route would write the source and then fail to report it. The
        # single-shot reducer already treats this route as an owned no-op.
        return _sync_project_registry_to_global_once(
            registry_path=source_registry,
            runtime_root_override=runtime_root_override,
            goal_id=goal_id,
            dry_run=False,
            allow_route_replacement=allow_route_replacement,
            expected_runtime_root=expected_runtime_root,
            expected_project=expected_project,
            _global_registry_lock_held=False,
        )
    with ExitStack() as lock:
        lock_write_denied: OSError | None = None
        try:
            lock.enter_context(
                exclusive_cross_runtime_file_lock(
                    target_registry, operation="sync_global_registry"
                )
            )
        except OSError as exc:
            if not is_write_denied_error(exc):
                raise
            # A later writable probe cannot authorize an unlocked retry.
            lock_write_denied = exc
        return _sync_project_registry_to_global_once(
            registry_path=source_registry,
            runtime_root_override=runtime_root_override,
            goal_id=goal_id,
            dry_run=False,
            allow_route_replacement=allow_route_replacement,
            expected_runtime_root=expected_runtime_root,
            expected_project=expected_project,
            _global_registry_lock_held=lock_write_denied is None,
            _expected_global_registry=target_registry,
            _lock_write_denied=lock_write_denied,
        )
