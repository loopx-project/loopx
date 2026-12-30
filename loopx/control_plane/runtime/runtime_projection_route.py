from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import queue
import threading
from typing import Any
from collections.abc import Callable, Iterable

from .run_index_source import RunIndexSourceRevision, matches_run_index_source, read_run_index_snapshot
from ..goals.activation import (
    GoalActivationState,
    goal_activation_state,
    normalize_goal_activation_state,
)
from ..hook_runtime.request_scope import (
    current_hook_request_scope,
    load_scoped_registry,
)
from ..projects.registry_codec import load_registry
from ... import paths
from ...paths import global_registry_path, resolve_runtime_root
from ...registry import registry_goals


RUNTIME_PROJECTION_ROUTE_SCHEMA_VERSION = "runtime_projection_route_v0"
RUNTIME_PROJECTION_ROUTE_DIAGNOSTICS_SCHEMA_VERSION = (
    "runtime_projection_route_diagnostics_v0"
)
GOAL_SOURCE_RUNTIME_ROUTE_SCHEMA_VERSION = "goal_source_runtime_route_v0"
SOURCE_REGISTRY_READ_TIMEOUT_SECONDS = 1.0


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.expanduser().resolve() == right.expanduser().resolve()
    except OSError:
        return str(left.expanduser()) == str(right.expanduser())


def _path_digest(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        value = str(path.expanduser().resolve())
    except OSError:
        value = str(path.expanduser())
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _resolved_source_registry(goal: dict[str, Any], *, registry_path: Path) -> Path | None:
    value = str(goal.get("source_registry") or "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = registry_path.parent / path
    return path.resolve()


def _default_global_runtime_root(registry_path: Path) -> Path | None:
    for root in (paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT):
        if _same_path(registry_path, global_registry_path(root)):
            return root.expanduser().resolve()
    return None


def _registry_is_global(
    registry: dict[str, Any],
    *,
    registry_path: Path,
    runtime_root: Path,
) -> bool:
    return (
        registry.get("registry_role") == "global-local"
        or _default_global_runtime_root(registry_path) is not None
        or _same_path(registry_path, global_registry_path(runtime_root))
    )


def _registry_runtime_root(
    registry: dict[str, Any],
    *,
    registry_path: Path,
    undeclared_runtime_root: Path | None = None,
) -> Path:
    fallback = (
        str(undeclared_runtime_root)
        if undeclared_runtime_root is not None and not registry.get("common_runtime_root")
        else None
    )
    return resolve_runtime_root(
        registry, fallback, registry_path=registry_path,
    ).expanduser().resolve()


def _goal_source_route_packet(
    *,
    status: str,
    declaration_source: str,
    goal_id: str,
    invoked_registry: Path,
    source_registry: Path,
    invoked_runtime: Path,
    source_runtime: Path,
) -> dict[str, Any]:
    return {
        "schema_version": GOAL_SOURCE_RUNTIME_ROUTE_SCHEMA_VERSION,
        "status": status,
        "declaration_source": declaration_source,
        "goal_id": goal_id,
        "invoked_registry": str(invoked_registry),
        "source_registry": str(source_registry),
        "invoked_runtime_root": str(invoked_runtime),
        "source_runtime_root": str(source_runtime),
        "routed_to_source_registry": not _same_path(
            source_registry,
            invoked_registry,
        ),
    }


def resolve_goal_source_runtime_route(
    *,
    registry_path: Path,
    goal_id: str,
    runtime_root_override: str | None = None,
    undeclared_runtime_root: Path | None = None,
    registry: dict[str, Any] | None = None,
    source_snapshots: dict[Path, bytes | None] | None = None,
) -> dict[str, Any]:
    """Resolve goal-scoped writes and reads to the canonical source runtime.

    A global registry is a shared read model. When its goal declares a
    ``source_registry``, goal-scoped capabilities must use that registry's
    runtime rather than treating the shared projection as the source of truth.
    An explicit runtime override remains authoritative for diagnostics and
    recovery commands. It also supplies the invoked runtime for an unbound
    registry. Read models that already selected a runtime can supply it as a
    fallback for an undeclared invoked or linked registry. A declared source
    runtime always wins over this fallback.
    """

    invoked_registry = registry_path.expanduser().resolve()
    scope = current_hook_request_scope() if source_snapshots is None else None
    active_snapshots = (
        source_snapshots
        if source_snapshots is not None
        else (scope.registry_snapshots if scope is not None else None)
    )
    registry_payload = (
        registry
        if registry is not None
        else (
            load_scoped_registry(invoked_registry, loader=load_registry)
            if scope is not None
            else load_registry(invoked_registry, source_snapshots=active_snapshots)
        )
    )
    if runtime_root_override:
        runtime_root = Path(runtime_root_override).expanduser().resolve()
        invoked_runtime = (
            _registry_runtime_root(registry_payload, registry_path=invoked_registry)
            if registry_payload.get("common_runtime_root")
            else runtime_root
        )
        return _goal_source_route_packet(
            status="explicit_override",
            declaration_source="cli.runtime_root_override",
            goal_id=goal_id,
            invoked_registry=invoked_registry,
            source_registry=invoked_registry,
            invoked_runtime=invoked_runtime,
            source_runtime=runtime_root,
        )

    default_global_root = _default_global_runtime_root(invoked_registry)
    if (
        undeclared_runtime_root is not None
        and default_global_root is not None
        and not registry_payload.get("common_runtime_root")
    ):
        invoked_runtime = default_global_root
    else:
        invoked_runtime = _registry_runtime_root(
            registry_payload,
            registry_path=invoked_registry,
            undeclared_runtime_root=undeclared_runtime_root,
        )
    registry_is_global = _registry_is_global(
        registry_payload,
        registry_path=invoked_registry,
        runtime_root=invoked_runtime,
    )
    if not registry_is_global:
        return _goal_source_route_packet(
            status="project_registry",
            declaration_source="invoked_registry.common_runtime_root",
            goal_id=goal_id,
            invoked_registry=invoked_registry,
            source_registry=invoked_registry,
            invoked_runtime=invoked_runtime,
            source_runtime=invoked_runtime,
        )

    goal = next(
        (
            item
            for item in registry_goals(registry_payload)
            if str(item.get("id") or "") == goal_id
        ),
        None,
    )
    if goal is None:
        raise ValueError(
            f"goal-scoped runtime route requires registered goal {goal_id!r} in the global registry"
        )
    source_registry = _resolved_source_registry(goal, registry_path=invoked_registry)
    if source_registry is None or _same_path(source_registry, invoked_registry):
        return _goal_source_route_packet(
            status="global_runtime",
            declaration_source="global_registry.common_runtime_root",
            goal_id=goal_id,
            invoked_registry=invoked_registry,
            source_registry=invoked_registry,
            invoked_runtime=invoked_runtime,
            source_runtime=invoked_runtime,
        )
    if not source_registry.exists():
        raise ValueError(
            f"goal {goal_id!r} source_registry is missing; refusing to use the shared runtime as source"
        )
    try:
        source_payload = (
            load_scoped_registry(source_registry, loader=load_registry)
            if scope is not None
            else load_registry(source_registry, source_snapshots=active_snapshots)
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"goal {goal_id!r} source_registry is unreadable; refusing to use the shared runtime as source"
        ) from exc
    if not any(str(item.get("id") or "") == goal_id for item in registry_goals(source_payload)):
        raise ValueError(
            f"goal {goal_id!r} is absent from source_registry; refusing to use the shared runtime as source"
        )
    source_runtime = _registry_runtime_root(
        source_payload,
        registry_path=source_registry,
        undeclared_runtime_root=undeclared_runtime_root,
    )
    return _goal_source_route_packet(
        status="source_registry",
        declaration_source="global_registry.goal.source_registry",
        goal_id=goal_id,
        invoked_registry=invoked_registry,
        source_registry=source_registry,
        invoked_runtime=invoked_runtime,
        source_runtime=source_runtime,
    )


def resolve_goal_command_source(
    registry_path: Path, runtime_root_override: str | None, goal_id: str | None,
    *, registry: dict[str, Any] | None = None, bind_matching_source: bool = False,
) -> tuple[Path, str | None]:
    """Keep an explicit storage target, optionally binding its declared source policy."""
    if not goal_id or (runtime_root_override and not bind_matching_source):
        return registry_path, runtime_root_override
    from ...agent_registry import load_goal_from_registry

    try:
        goal = (
            load_goal_from_registry(registry_path, goal_id)
            if registry is None
            else next((row for row in registry_goals(registry) if str(row.get("id")) == goal_id), None)
        )
        if not goal or not goal.get("source_registry"):
            return registry_path, runtime_root_override
        route = resolve_goal_source_runtime_route(registry_path=registry_path, goal_id=goal_id, registry=registry)
        if runtime_root_override and route["routed_to_source_registry"]:
            # Resolve a relative override against the invoked registry before switching registries.
            target = resolve_runtime_root(registry or {}, runtime_root_override, registry_path=registry_path)
            if not _same_path(target, Path(str(route["source_runtime_root"]))):
                return registry_path, runtime_root_override
    except (OSError, RuntimeError, ValueError) as exc:
        raise ValueError(
            "Goal source_registry is unavailable. Repair the registry route before retrying."
        ) from exc
    if route["routed_to_source_registry"]:
        return Path(str(route["source_registry"])), str(route["source_runtime_root"])
    return registry_path, runtime_root_override


def compact_goal_source_runtime_route(route: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": GOAL_SOURCE_RUNTIME_ROUTE_SCHEMA_VERSION,
        "status": route.get("status"),
        "declaration_source": route.get("declaration_source"),
        "routed_to_source_registry": bool(route.get("routed_to_source_registry")),
        "invoked_registry_sha256_16": _path_digest(
            Path(str(route.get("invoked_registry") or ""))
        ),
        "source_registry_sha256_16": _path_digest(
            Path(str(route.get("source_registry") or ""))
        ),
        "invoked_runtime_sha256_16": _path_digest(
            Path(str(route.get("invoked_runtime_root") or ""))
        ),
        "source_runtime_sha256_16": _path_digest(
            Path(str(route.get("source_runtime_root") or ""))
        ),
    }


def runtime_projection_candidate_roots(
    *,
    source_runtime_root: Path,
    candidate_roots: Iterable[Path] | None = None,
) -> list[Path]:
    roots: list[Path] = []
    if candidate_roots is None:
        configured = str(os.environ.get("LOOPX_RUNTIME_ROOT") or "").strip()
        if configured:
            roots.append(Path(configured).expanduser())
        # Discovery inspects candidates; it does not select an implicit write
        # authority. An explicitly routed command must remain usable while the
        # two machine roots coexist. Duplicate declarations are classified by
        # resolve_runtime_projection_route rather than hidden by choosing one.
        roots.extend((paths.DEFAULT_RUNTIME_ROOT, paths.LEGACY_RUNTIME_ROOT))
    else:
        roots.extend(Path(root).expanduser() for root in candidate_roots)
    roots.append(source_runtime_root.expanduser())

    resolved: list[Path] = []
    for root in roots:
        candidate = root.resolve()
        if any(_same_path(candidate, existing) for existing in resolved):
            continue
        resolved.append(candidate)
    return resolved


def _route_id(
    *,
    registry_path: Path,
    goal_id: str,
    source_runtime_root: Path,
    target_runtime_roots: list[Path],
) -> str:
    payload = {
        "goal_id": goal_id,
        "source_registry": str(registry_path.resolve()),
        "source_runtime_root": str(source_runtime_root.resolve()),
        "target_runtime_roots": sorted(str(root.resolve()) for root in target_runtime_roots),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]


def resolve_runtime_projection_route(
    *,
    registry_path: Path,
    goal_id: str,
    source_runtime_root: Path,
    candidate_roots: Iterable[Path] | None = None,
) -> dict[str, Any]:
    """Resolve the registry-declared route from one source runtime to its read model."""

    source_registry = registry_path.expanduser().resolve()
    source_runtime = source_runtime_root.expanduser().resolve()
    provided_roots = (
        [Path(root).expanduser() for root in candidate_roots]
        if candidate_roots is not None
        else None
    )
    roots = runtime_projection_candidate_roots(
        source_runtime_root=source_runtime,
        candidate_roots=provided_roots,
    )
    configured_root_text = str(os.environ.get("LOOPX_RUNTIME_ROOT") or "").strip()
    explicit_roots = (
        provided_roots
        if provided_roots is not None
        else ([Path(configured_root_text).expanduser()] if configured_root_text else [])
    )
    matches: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    available_targets: list[Path] = []
    unreadable_target_count = 0
    for root in roots:
        candidate_registry = global_registry_path(root)
        if not candidate_registry.exists():
            continue
        available_targets.append(root)
        try:
            candidate_payload = load_registry(candidate_registry)
        except (OSError, ValueError, json.JSONDecodeError):
            unreadable_target_count += 1
            continue
        for goal in registry_goals(candidate_payload):
            if str(goal.get("id") or "") != goal_id:
                continue
            declared_source = _resolved_source_registry(
                goal,
                registry_path=candidate_registry,
            )
            candidate = {
                "target_runtime_root": root,
                "target_registry": candidate_registry.resolve(),
                "declared_source_registry": declared_source,
            }
            if declared_source and _same_path(declared_source, source_registry):
                matches.append(candidate)
            else:
                conflicts.append(candidate)

    unique_matches: list[dict[str, Any]] = []
    for match in matches:
        if any(
            _same_path(match["target_runtime_root"], item["target_runtime_root"])
            for item in unique_matches
        ):
            continue
        unique_matches.append(match)

    external_matches = [
        item
        for item in unique_matches
        if not _same_path(item["target_runtime_root"], source_runtime)
    ]
    source_mirror_match_count = len(unique_matches) - len(external_matches)
    effective_matches = external_matches or unique_matches
    target_roots = [item["target_runtime_root"] for item in effective_matches]
    source_is_global = _same_path(
        source_registry,
        global_registry_path(source_runtime),
    )
    if len(effective_matches) > 1:
        status = "ambiguous"
        target_runtime = None
        target_registry = None
        projection_required = True
        declaration_source = "multiple_target_registries.goal.source_registry"
    elif effective_matches:
        match = effective_matches[0]
        target_runtime = match["target_runtime_root"]
        target_registry = match["target_registry"]
        projection_required = not _same_path(target_runtime, source_runtime)
        status = "resolved" if projection_required else "single_runtime"
        declaration_source = "target_registry.goal.source_registry"
    elif source_is_global:
        status = "single_runtime"
        target_runtime = source_runtime
        target_registry = global_registry_path(source_runtime)
        projection_required = False
        declaration_source = "source_registry_is_global_registry"
        target_roots = [source_runtime]
    else:
        external_targets = [
            root for root in available_targets if not _same_path(root, source_runtime)
        ]
        explicit_external_targets = [
            root
            for root in external_targets
            if any(_same_path(root, explicit) for explicit in explicit_roots)
        ]
        conflict_targets = [
            item["target_runtime_root"]
            for item in conflicts
            if not _same_path(item["target_runtime_root"], source_runtime)
        ]
        missing_targets = explicit_external_targets or conflict_targets
        if missing_targets:
            status = "missing"
            target_runtime = missing_targets[0] if len(missing_targets) == 1 else None
            target_registry = (
                global_registry_path(target_runtime) if target_runtime is not None else None
            )
            projection_required = True
            declaration_source = "target_registry_route_missing"
            target_roots = missing_targets
        else:
            status = "single_runtime"
            target_runtime = source_runtime
            target_registry = global_registry_path(source_runtime)
            projection_required = False
            declaration_source = "source_runtime_fallback"
            target_roots = [source_runtime]

    route_id = _route_id(
        registry_path=source_registry,
        goal_id=goal_id,
        source_runtime_root=source_runtime,
        target_runtime_roots=target_roots,
    )
    return {
        "schema_version": RUNTIME_PROJECTION_ROUTE_SCHEMA_VERSION,
        "route_id": route_id,
        "goal_id": goal_id,
        "status": status,
        "projection_required": projection_required,
        "declaration_source": declaration_source,
        "source_registry": str(source_registry),
        "source_runtime_root": str(source_runtime),
        "target_runtime_root": str(target_runtime) if target_runtime is not None else None,
        "target_registry": str(target_registry) if target_registry is not None else None,
        "candidate_count": len(roots),
        "match_count": len(effective_matches),
        "source_mirror_match_count": source_mirror_match_count,
        "conflict_count": len(conflicts),
        "unreadable_target_count": unreadable_target_count,
        "target_runtime_digests": [_path_digest(root) for root in target_roots],
    }


def compact_runtime_projection_route(route: dict[str, Any]) -> dict[str, Any]:
    source_registry = str(route.get("source_registry") or "").strip()
    source_runtime = str(route.get("source_runtime_root") or "").strip()
    target_runtime = str(route.get("target_runtime_root") or "").strip()
    return {
        "schema_version": RUNTIME_PROJECTION_ROUTE_SCHEMA_VERSION,
        "route_id": route.get("route_id"),
        "status": route.get("status"),
        "projection_required": bool(route.get("projection_required")),
        "declaration_source": route.get("declaration_source"),
        "match_count": int(route.get("match_count") or 0),
        "source_mirror_match_count": int(
            route.get("source_mirror_match_count") or 0
        ),
        "conflict_count": int(route.get("conflict_count") or 0),
        "unreadable_target_count": int(route.get("unreadable_target_count") or 0),
        "source_registry_sha256_16": _path_digest(Path(source_registry))
        if source_registry
        else None,
        "source_runtime_sha256_16": _path_digest(Path(source_runtime))
        if source_runtime
        else None,
        "target_runtime_sha256_16": _path_digest(Path(target_runtime))
        if target_runtime
        else None,
    }


class _RouteObservation:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.revision: RunIndexSourceRevision | None = None
        self.digest: str | None = None
        self.row: dict[str, Any] | None = None


@lru_cache(maxsize=8)
def _route_observation(path: Path, route_id: str) -> _RouteObservation:
    return _RouteObservation()


def _latest_route_source_row(
    *,
    runtime_root: Path,
    goal_id: str,
    route_id: str,
) -> dict[str, Any] | None:
    path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    saved = _route_observation(path, route_id)
    # Concurrent status polls share the decode, never the currency check.
    # Target artifacts and registry membership are still observed by the caller.
    with saved.lock:
        if matches_run_index_source(path, saved.revision, saved.digest):
            return deepcopy(saved.row)
        snapshot = read_run_index_snapshot(
            path, tolerate_undecodable=False, skip_invalid_encoding=False, observe_source_revision=True,
            retain_fields=("generated_at", "json_path", "markdown_path", "runtime_projection_route"),
        )
        selected = None
        for row in reversed(snapshot.records):
            marker = row.get("runtime_projection_route")
            if (
                isinstance(marker, dict)
                and marker.get("route_id") == route_id
                and marker.get("projection_enabled") is not False
            ):
                selected = row
                break
        saved.revision, saved.digest, saved.row = snapshot.source_revision, snapshot.digest, selected
        return deepcopy(selected)


def _route_projection_is_current(
    *,
    target_runtime_root: Path,
    goal_id: str,
    route_id: str,
    source_generated_at: Any,
    marker_field: str,
) -> bool:
    from .runtime_projection_writer import has_complete_runtime_projection

    runs_dir = target_runtime_root / "goals" / goal_id / "runs"
    return has_complete_runtime_projection(
        runs_dir / "index.jsonl",
        runs_dir=runs_dir,
        goal_id=goal_id,
        marker_field=marker_field,
        identity_fields=("runtime_projection_route_id", "source_generated_at"),
        identity=(route_id, source_generated_at),
    )


def _source_routes_for_registry(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str | None,
    activation_state_filter: GoalActivationState | str | None = None,
    source_registry_read_timeout_seconds: float = SOURCE_REGISTRY_READ_TIMEOUT_SECONDS,
    registry: dict[str, Any] | None = None,
    source_goal_observer: Callable[[str, dict[str, Any] | None], None] | None = None,
) -> list[tuple[Path, Path, str, str | None]]:
    if registry is None:
        registry = load_registry(registry_path)
    is_global = _registry_is_global(
        registry,
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    routes: list[tuple[Path, Path, str, str | None]] = []
    source_reads: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
    for goal in registry_goals(registry):
        current_goal_id = str(goal.get("id") or "")
        if not current_goal_id or (goal_id and current_goal_id != goal_id):
            continue
        if (
            activation_state_filter is not None
            and goal_activation_state(goal)
            is not normalize_goal_activation_state(activation_state_filter)
        ):
            continue
        source_registry = (
            _resolved_source_registry(goal, registry_path=registry_path)
            if is_global
            else registry_path.resolve()
        )
        if source_registry is None:
            if source_goal_observer is not None:
                matches = [item for item in registry_goals(registry)
                           if str(item.get("id") or "") == current_goal_id]
                source_goal_observer(current_goal_id, matches[0] if len(matches) == 1 else None)
            continue
        source_key = str(source_registry)
        if source_key not in source_reads:
            source_reads[source_key] = _read_source_registry_with_deadline(
                source_registry,
                timeout_seconds=source_registry_read_timeout_seconds,
            )
        source_payload, source_error = source_reads[source_key]
        if source_goal_observer is not None:
            matches = [item for item in registry_goals(source_payload)
                       if str(item.get("id") or "") == current_goal_id] if source_payload is not None else []
            source_goal_observer(current_goal_id, matches[0] if len(matches) == 1 else None)
        if source_payload is None or (not is_global and not source_payload.get("common_runtime_root")):
            source_runtime = runtime_root
        else:
            source_runtime = resolve_runtime_root(
                source_payload,
                None,
                registry_path=source_registry,
            )
        item = (source_registry, source_runtime, current_goal_id, source_error)
        if item not in routes:
            routes.append(item)
    return routes


def _read_source_registry_with_deadline(
    path: Path,
    *,
    timeout_seconds: float,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read one diagnostic source without letting its file provider stall callers.

    The worker is intentionally daemonized: diagnostic reads are read-only and a
    provider-level ``open`` cannot be cancelled safely from the parent thread.
    A timed-out worker therefore cannot hold CLI process shutdown or mutate the
    registry binding. Every later diagnostic call starts a fresh read, so a
    hydrated provider recovers without registry repair.
    """

    result: queue.Queue[
        tuple[dict[str, Any] | None, str | None, Exception | None]
    ] = queue.Queue(maxsize=1)

    def read() -> None:
        try:
            if not path.exists():
                result.put((None, "source_registry_missing", None))
                return
            payload = load_registry(path)
        except Exception as exc:  # Propagate the existing loader contract.
            result.put((None, None, exc))
        else:
            result.put((payload, None, None))

    threading.Thread(
        target=read,
        name="loopx-source-registry-read",
        daemon=True,
    ).start()
    try:
        payload, status, error = result.get(timeout=max(0.0, timeout_seconds))
    except queue.Empty:
        return None, "source_registry_timeout"
    if status is not None:
        return None, status
    if error is not None:
        if isinstance(error, (OSError, ValueError, json.JSONDecodeError)):
            return None, "source_registry_unreadable"
        raise error
    assert payload is not None
    return payload, None


def collect_runtime_projection_route_diagnostics(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str | None = None,
    activation_state_filter: GoalActivationState | str | None = None,
    source_registry_read_timeout_seconds: float = SOURCE_REGISTRY_READ_TIMEOUT_SECONDS,
    registry: dict[str, Any] | None = None,
    source_goal_observer: Callable[[str, dict[str, Any] | None], None] | None = None,
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    source_routes = _source_routes_for_registry(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        activation_state_filter=activation_state_filter,
        source_registry_read_timeout_seconds=source_registry_read_timeout_seconds,
        registry=registry,
        source_goal_observer=source_goal_observer,
    )
    if registry is None:
        registry = load_registry(registry_path)
    registry_is_global = _registry_is_global(
        registry,
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    for source_registry, source_runtime, current_goal_id, source_error in source_routes:
        if source_error:
            items.append(
                {
                    "goal_id": current_goal_id,
                    "status": (
                        "unavailable"
                        if source_error == "source_registry_timeout"
                        else "missing"
                    ),
                    "reason": source_error,
                }
            )
            continue
        route = resolve_runtime_projection_route(
            registry_path=source_registry,
            goal_id=current_goal_id,
            source_runtime_root=source_runtime,
            candidate_roots=(
                [
                    runtime_root,
                    *runtime_projection_candidate_roots(
                        source_runtime_root=source_runtime,
                    ),
                ]
                if registry_is_global
                else None
            ),
        )
        compact = compact_runtime_projection_route(route)
        route_status = str(route.get("status") or "missing")
        diagnostic_status = route_status
        source_row = (
            _latest_route_source_row(
                runtime_root=source_runtime,
                goal_id=current_goal_id,
                route_id=str(route.get("route_id") or ""),
            )
            if route_status == "resolved"
            else None
        )
        if source_row:
            target_text = str(route.get("target_runtime_root") or "").strip()
            source_route = source_row.get("runtime_projection_route")
            marker_field = (
                str(source_route.get("projection_marker_field") or "").strip()
                if isinstance(source_route, dict)
                else ""
            ) or "shared_runtime_projection"
            current = bool(target_text) and _route_projection_is_current(
                target_runtime_root=Path(target_text),
                goal_id=current_goal_id,
                route_id=str(route.get("route_id") or ""),
                source_generated_at=source_row.get("generated_at"),
                marker_field=marker_field,
            )
            diagnostic_status = "healthy" if current else "lagging"
        elif route_status == "resolved":
            diagnostic_status = "ready"
        items.append(
            {
                "goal_id": current_goal_id,
                "status": diagnostic_status,
                "route": compact,
                "source_projection_observed": source_row is not None,
            }
        )

    counts = {
        status: sum(1 for item in items if item.get("status") == status)
        for status in (
            "healthy",
            "ready",
            "single_runtime",
            "missing",
            "unavailable",
            "ambiguous",
            "lagging",
        )
    }
    return {
        "schema_version": RUNTIME_PROJECTION_ROUTE_DIAGNOSTICS_SCHEMA_VERSION,
        "registry": str(registry_path.resolve()),
        "runtime_root": str(runtime_root.resolve()),
        "goal_filter": goal_id,
        "activation_state_filter": (
            normalize_goal_activation_state(activation_state_filter).value
            if activation_state_filter is not None else None
        ),
        "available": bool(items),
        "goal_count": len(items),
        "healthy": not any(
            item.get("status") in {"missing", "unavailable", "ambiguous", "lagging"}
            for item in items
        ),
        "source_registry_read_timeout_seconds": source_registry_read_timeout_seconds,
        "counts": counts,
        "items": items,
    }
