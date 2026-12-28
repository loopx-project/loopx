from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from collections.abc import Callable


ATTENTION_OVERRIDE_FIELDS = (
    "waiting_on",
    "attention_status",
    "operator_question",
    "recommended_action",
    "next_handoff_condition",
)

ROUTE_FIELDS = ("source_registry", "repo", "state_file")


def _list_items(value: object) -> list[object]:
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return list(value)
    return []


def _str_items(value: object) -> list[str]:
    return [str(item) for item in _list_items(value)]


def _dict_items(value: object) -> list[dict[str, object]]:
    return [item for item in _list_items(value) if isinstance(item, dict)]


def _equal_except_key(
    left: Mapping[str, object], right: Mapping[str, object], excluded: str
) -> bool:
    return {k: v for k, v in left.items() if k != excluded} == {
        k: v for k, v in right.items() if k != excluded
    }


def _resolve_source_text(value: object) -> str:
    text = str(value)
    try:
        return str(Path(text).expanduser().resolve())
    except OSError:
        return text


def _registry_projects(registry: Mapping[str, object], *, source: str) -> list[object]:
    projects = registry.get("projects")
    if projects is None:
        return []
    if not isinstance(projects, list):
        raise ValueError(f"{source} projects must be a list")
    return projects


def _goals_by_id(entries: Sequence[object]) -> dict[str, Mapping[str, object]]:
    return {
        str(item.get("id")): item
        for item in entries
        if isinstance(item, Mapping) and item.get("id")
    }


def sanitize_goal_for_global(
    goal: Mapping[str, object], *, source_registry: Path, synced_at: str
) -> dict[str, object]:
    from ...authority import compact_authority_registry

    copied = dict(copy.deepcopy(goal))
    authority_sources = copied.pop("authority_sources", [])
    repo = Path(str(copied.get("repo"))).expanduser() if copied.get("repo") else None
    authority_registry = compact_authority_registry(copied, project=repo)
    authority_registry.pop("default_entries", None)
    copied.pop("authority_registry", None)
    copied["source_registry"] = str(source_registry.expanduser().resolve())
    copied["synced_at"] = synced_at
    copied["authority_source_count"] = (
        len(authority_sources) if isinstance(authority_sources, list) else 0
    )
    copied["authority_registry"] = authority_registry
    return copied


def same_source_registry(
    existing: Mapping[str, object], incoming: Mapping[str, object]
) -> bool:
    existing_source = existing.get("source_registry")
    incoming_source = incoming.get("source_registry")
    return bool(existing_source and incoming_source) and (
        _resolve_source_text(existing_source) == _resolve_source_text(incoming_source)
    )


def _resolved_route_value(goal: Mapping[str, object], field: str) -> str | None:
    value = goal.get(field)
    if value is None:
        return None
    return _resolve_source_text(value) if field == "source_registry" else str(value)


def route_snapshot(goal: Mapping[str, object] | None) -> dict[str, str | None]:
    if not isinstance(goal, Mapping):
        return {field: None for field in ROUTE_FIELDS}
    return {field: _resolved_route_value(goal, field) for field in ROUTE_FIELDS}


def route_collision(
    existing: Mapping[str, object], incoming: Mapping[str, object]
) -> dict[str, object] | None:
    existing_route, incoming_route = route_snapshot(existing), route_snapshot(incoming)
    changed = [
        field
        for field in ROUTE_FIELDS
        if existing_route.get(field)
        and incoming_route.get(field)
        and existing_route.get(field) != incoming_route.get(field)
    ]
    if not changed:
        return None
    return {
        "goal_id": str(incoming.get("id") or existing.get("id") or ""),
        "changed_fields": changed,
        "existing_route": existing_route,
        "incoming_route": incoming_route,
    }


def collision_message(collision: Mapping[str, object]) -> str:
    goal_id = collision.get("goal_id") or "<unknown>"
    fields = ", ".join(_str_items(collision.get("changed_fields")))
    return (
        f"global route collision for goal_id {goal_id}: {fields} would change. "
        "Use the existing source_registry to register agents, choose a new --fork-goal id, "
        "or rerun with --replace-state to write a global registry backup and replace the route."
    )


def preserve_attention_override(
    existing: Mapping[str, object], incoming: Mapping[str, object]
) -> dict[str, object]:
    merged = {
        key: value for key, value in incoming.items() if key != "clear_attention_override"
    }
    if incoming.get("clear_attention_override") or same_source_registry(existing, incoming):
        return merged

    preserved = False
    for field in ATTENTION_OVERRIDE_FIELDS:
        if merged.get(field) or not existing.get(field):
            continue
        merged[field] = existing[field]
        preserved = True
    if preserved and existing.get("attention_override_synced_from"):
        merged["attention_override_synced_from"] = existing.get(
            "attention_override_synced_from"
        )
    return merged


def merge_goal_entries(
    existing: Sequence[object],
    incoming: Sequence[Mapping[str, object]],
    *,
    allow_route_replacement: bool = False,
    unchanged_siblings: Sequence[Mapping[str, object]] | None = None,
) -> tuple[list[object], list[str], list[str], list[dict[str, object]]]:
    merged: list[object] = []
    seen_incoming = {str(goal.get("id")) for goal in incoming if goal.get("id")}
    sibling_by_id = _goals_by_id(unchanged_siblings or ())
    existing_by_id = _goals_by_id(existing)
    actions: list[str] = []
    synced_ids: list[str] = []
    collisions: list[dict[str, object]] = []
    resolved_incoming: dict[str, dict[str, object]] = {}
    added_goals: list[dict[str, object]] = []
    incoming_changed = False

    for goal in incoming:
        goal_id = str(goal.get("id") or "")
        if not goal_id:
            continue
        existing_goal = existing_by_id.get(goal_id)
        action = "updated" if existing_goal else "added"
        if existing_goal:
            collision = route_collision(existing_goal, goal)
            if collision:
                collisions.append(collision)
                if not allow_route_replacement:
                    raise ValueError(collision_message(collision))
                action = "replaced-route"
            merged_goal = preserve_attention_override(existing_goal, goal)
            if "synced_at" in existing_goal and _equal_except_key(
                existing_goal, merged_goal, "synced_at"
            ):
                merged_goal["synced_at"] = existing_goal["synced_at"]
            else:
                incoming_changed = True
            resolved_incoming[goal_id] = merged_goal
        else:
            incoming_changed = True
            added_goals.append(goal if isinstance(goal, dict) else dict(goal))
        actions.append(f"{goal_id}:{action}")
        synced_ids.append(goal_id)

    for item in existing:
        if isinstance(item, dict):
            goal_id = str(item.get("id") or "")
            if str(item.get("id")) in seen_incoming:
                if goal_id in resolved_incoming:
                    merged.append(resolved_incoming.pop(goal_id))
                continue
            sibling = sibling_by_id.get(goal_id)
            if (
                sibling is not None
                and (incoming_changed or not item.get("synced_at"))
                and same_source_registry(item, sibling)
                and preserve_attention_override({}, {**item, "synced_at": ""})
                == preserve_attention_override(item, {**sibling, "synced_at": ""})
            ):
                item = {**item, "synced_at": sibling["synced_at"]}
        merged.append(item)

    merged.extend(added_goals)
    return merged, actions, synced_ids, collisions


def merge_project_entries(
    existing: Sequence[object],
    incoming: Sequence[Mapping[str, object]],
) -> list[object]:
    incoming_by_id = _project_entries_by_id(incoming, source="source registry")
    existing_by_id = _project_entries_by_id(existing, source="global registry")
    for project_id, project in incoming_by_id.items():
        existing_project = existing_by_id.get(project_id)
        if existing_project is not None and existing_project != project:
            raise ValueError(
                f"global ProjectRecord conflicts with source registry: {project_id}"
            )
    merged: list[object] = []
    seen_existing: set[str] = set()
    for item in existing:
        if isinstance(item, dict):
            project_id = str(item.get("project_id") or "")
            if project_id in incoming_by_id:
                merged.append(incoming_by_id[project_id])
                seen_existing.add(project_id)
                continue
        merged.append(item)
    merged.extend(
        project
        for project_id, project in incoming_by_id.items()
        if project_id not in seen_existing
    )
    return merged


def _project_entries_by_id(
    entries: Sequence[object], *, source: str
) -> dict[str, dict[str, object]]:
    from ..projects.contract import validate_project_record_bindings

    projects: dict[str, dict[str, object]] = {}
    for item in entries:
        if not isinstance(item, dict):
            raise ValueError(f"{source} projects entries must be JSON objects")
        project_id = str(item.get("project_id") or "").strip()
        if not project_id:
            raise ValueError(f"{source} ProjectRecord is missing project_id")
        if project_id in projects:
            raise ValueError(f"{source} has duplicate project_id: {project_id}")
        validate_project_record_bindings(item, source=source)
        projects[project_id] = item
    return projects


def render_global_goal_retirement_markdown(payload: Mapping[str, object]) -> str:
    lines = [
        "# LoopX Global Goal Retirement",
        "",
        *[
            f"- {key}: `{payload.get(key)}`"
            for key in ("ok", "dry_run", "global_registry", "wrote", "backup_path")
        ],
    ]
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
        return "\n".join(lines)
    if planned := _str_items(payload.get("planned_retired_goal_ids")):
        lines.extend(["", "## Explicit Goals", *(f"- `{goal_id}`" for goal_id in planned)])
    return "\n".join(lines)


def render_global_sync_markdown(payload: Mapping[str, object]) -> str:
    lines = [
        "# LoopX Global Registry Sync",
        "",
        *[
            f"- {key}: `{payload.get(key)}`"
            for key in (
                "ok", "dry_run", "skipped", "registry", "global_registry",
                "runtime_root", "source_goal_count", "global_goal_count",
            )
        ],
    ]
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
        if payload.get("write_denied"):
            lines.extend(
                f"- {key}: `{payload.get(key)}`"
                for key in ("error_kind", "fallback_registry", "project_registry_usable")
            )
            if payload.get("recommended_action"):
                lines.append(f"- recommended_action: {payload.get('recommended_action')}")
        return "\n".join(lines)
    if payload.get("reason"):
        lines.append(f"- reason: {payload.get('reason')}")
    if payload.get("backup_path"):
        lines.append(f"- backup_path: `{payload.get('backup_path')}`")
    if collisions := _dict_items(payload.get("route_collisions")):
        lines.extend(["", "## Route Replacements", *(f"- {collision_message(c)}" for c in collisions)])
    if synced := _str_items(payload.get("synced_goal_ids")):
        lines.extend(["", "## Synced Goals", *(f"- `{goal_id}`" for goal_id in synced)])
    if actions := _str_items(payload.get("actions")):
        lines.extend(["", "## Actions", *(f"- {action}" for action in actions)])
    return "\n".join(lines)


def global_registry_finding(
    *,
    kind: str,
    severity: str,
    message: str,
    recommended_action: str,
    goal_id: str | None = None,
    path: Path | None = None,
    goal_ids: list[str] | None = None,
) -> dict[str, Any]:
    finding: dict[str, Any] = {
        "kind": kind,
        "severity": severity,
        "message": message,
        "recommended_action": recommended_action,
    }
    if goal_id:
        finding["goal_id"] = goal_id
    if path:
        finding["path"] = str(path)
    if goal_ids:
        finding["goal_ids"] = goal_ids
    return finding


def _multi_goal_source_entry_unchanged(
    goal: dict[str, Any],
    *,
    goal_id: str,
    source_path: Path,
    source_goals_cache: dict[str, list[dict[str, Any]] | None],
    load_registry: Callable[[Path], dict[str, Any]],
    registry_goals: Callable[[dict[str, Any]], list[dict[str, Any]]],
) -> bool:
    cache_key = str(source_path)
    if cache_key not in source_goals_cache:
        try:
            source_goals_cache[cache_key] = registry_goals(load_registry(source_path))
        except Exception:  # noqa: BLE001
            source_goals_cache[cache_key] = None
    source_goals = source_goals_cache[cache_key]
    if not source_goals:
        return False
    candidates = [
        row for row in source_goals if str(row.get("id") or "") == goal_id
    ]
    if len(candidates) != 1:
        return False
    source_goal = candidates[0]
    if source_goal.get("source_registry"):
        return False
    try:
        resolved_source = source_path.expanduser().resolve()
        expected = preserve_attention_override(
            {},
            sanitize_goal_for_global(
                source_goal, source_registry=resolved_source, synced_at=""
            ),
        )
        observed = preserve_attention_override(
            {},
            {
                **goal,
                "source_registry": str(resolved_source),
                "synced_at": "",
            },
        )
        return observed == expected
    except Exception:  # noqa: BLE001
        return False


def collect_global_registry_health(
    *,
    registry_path: Path,
    runtime_root: Path,
    current_registry: dict[str, Any],
    include_member_ids: bool = False,
    global_registry_path: Callable[[Path], Path],
    load_registry: Callable[[Path], dict[str, Any]],
    registry_goals: Callable[[dict[str, Any]], list[dict[str, Any]]],
    same_path: Callable[[Path, Path], bool],
    resolve_goal_local_path: Callable[..., Path | None],
    parse_timestamp: Callable[[Any], datetime | None],
) -> dict[str, Any]:
    global_path = global_registry_path(runtime_root)
    current_goals = registry_goals(current_registry)
    current_state_findings: list[dict[str, Any]] = []
    declared_state_count = 0
    for goal in current_goals:
        state_path = resolve_goal_local_path(
            goal.get("state_file"), goal, fallback_base=registry_path.parent,
        )
        if state_path is None:
            # Initial setup without a declared state has no missing-state fact.
            continue
        declared_state_count += 1
        if not state_path.exists():
            goal_id = str(goal.get("id") or "unknown-goal")
            current_state_findings.append(global_registry_finding(
                kind="state_file_missing", severity="action", goal_id=goal_id,
                path=state_path, message=f"`{goal_id}` active state file is missing",
                recommended_action=f"repair `{goal_id}` state_file or reconnect the project",
            ))
    current_checks = (
        [f"current registry active state files checked: {declared_state_count}"]
        if declared_state_count else []
    )
    if not global_path.exists():
        return {
            "available": False,
            "read_status": "missing",
            "ok": True,
            "registry": str(global_path),
            "current_registry": str(registry_path),
            "current_registry_is_global": False,
            "summary": {"high": 0, "action": len(current_state_findings), "info": 0,
                        "checks": len(current_checks), "findings": len(current_state_findings)},
            "findings": current_state_findings,
            "checks": current_checks,
        }

    try:
        global_registry = load_registry(global_path)
    except (OSError, ValueError):
        return {
            "available": False,
            "read_status": "unreadable",
            "ok": False,
            "registry": str(global_path),
            "current_registry": str(registry_path),
            "current_registry_is_global": False,
            "summary": {"high": 1, "action": len(current_state_findings), "info": 0,
                        "checks": len(current_checks) + 1, "findings": len(current_state_findings) + 1},
            "findings": [global_registry_finding(
                kind="global_registry_unreadable", severity="high",
                message="global membership could not be read",
                recommended_action="repair the global registry source and retry the projection",
            ), *current_state_findings],
            "checks": ["global registry readability", *current_checks],
        }
    global_goals = registry_goals(global_registry)
    current_ids = {str(goal.get("id")) for goal in current_goals if goal.get("id")}
    global_ids = [str(goal.get("id")) for goal in global_goals if goal.get("id")]
    global_id_set = set(global_ids)
    source_registries: set[str] = set()
    source_goals_cache: dict[str, list[dict[str, Any]] | None] = {}
    findings: list[dict[str, Any]] = []
    checks: list[str] = list(current_checks)

    current_is_global = same_path(registry_path, global_path)
    id_counts = Counter(global_ids)
    for goal_id, count in sorted(id_counts.items()):
        if count <= 1:
            continue
        findings.append(
            global_registry_finding(
                kind="duplicate_goal_id",
                severity="high",
                goal_id=goal_id,
                message=f"global registry contains {count} entries for `{goal_id}`",
                recommended_action="deduplicate the global registry before trusting multi-project routing",
            )
        )

    for goal in global_goals:
        goal_id = str(goal.get("id") or "unknown-goal")
        source_path = resolve_goal_local_path(
            goal.get("source_registry"),
            goal,
            fallback_base=global_path.parent,
        )
        state_path = resolve_goal_local_path(
            goal.get("state_file"),
            goal,
            fallback_base=global_path.parent,
        )
        source_missing = source_path is None or not source_path.exists()
        state_missing = state_path is None or not state_path.exists()
        orphan_retirement_action = (
            f"preview `loopx retire-global-goal --goal-id {goal_id}`; execute only "
            "after confirming both the source registry and active state are obsolete"
        )
        if source_path:
            source_registries.add(str(source_path))
            if not source_path.exists():
                findings.append(
                    global_registry_finding(
                        kind="source_registry_missing",
                        severity="action",
                        goal_id=goal_id,
                        path=source_path,
                        message=f"`{goal_id}` source registry is missing",
                        recommended_action=(
                            orphan_retirement_action
                            if state_missing
                            else f"reconnect `{goal_id}` from its project"
                        ),
                    )
                )
            else:
                synced_at = parse_timestamp(goal.get("synced_at"))
                if synced_at:
                    source_mtime = datetime.fromtimestamp(source_path.stat().st_mtime, tz=timezone.utc)
                    if (
                        source_mtime > synced_at.astimezone(timezone.utc) + timedelta(seconds=5)
                        and not _multi_goal_source_entry_unchanged(
                            goal,
                            goal_id=goal_id,
                            source_path=source_path,
                            source_goals_cache=source_goals_cache,
                            load_registry=load_registry,
                            registry_goals=registry_goals,
                        )
                    ):
                        findings.append(
                            global_registry_finding(
                                kind="stale_source_registry",
                                severity="action",
                                goal_id=goal_id,
                                path=source_path,
                                message=f"`{goal_id}` source registry changed after its last global sync",
                                recommended_action=(
                                    f"run `loopx sync-global --goal-id {goal_id}` from the source project"
                                ),
                            )
                        )
        if state_path and not state_path.exists():
            findings.append(
                global_registry_finding(
                    kind="state_file_missing",
                    severity="action",
                    goal_id=goal_id,
                    path=state_path,
                    message=f"`{goal_id}` active state file is missing",
                    recommended_action=(
                        orphan_retirement_action
                        if source_missing
                        else f"repair `{goal_id}` state_file or reconnect the project"
                    ),
                )
            )
        if not state_path:
            findings.append(
                global_registry_finding(
                    kind="state_file_not_declared",
                    severity="action",
                    goal_id=goal_id,
                    message=f"`{goal_id}` does not declare a state_file",
                    recommended_action=f"reconnect `{goal_id}` with a durable active goal state file",
                )
            )

    # Keep global diagnostics (including orphan guidance) when the same state
    # is represented in both views. A current-only or changed path is still a
    # local health fact, independent of global membership or sync freshness.
    for finding in current_state_findings:
        if not any(
            existing.get("kind") == "state_file_missing"
            and existing.get("goal_id") == finding["goal_id"]
            and same_path(Path(existing["path"]), Path(finding["path"]))
            for existing in findings
        ):
            findings.append(finding)

    missing_from_current = sorted(global_id_set - current_ids)
    if not current_is_global and missing_from_current:
        shown = missing_from_current[:8]
        findings.append(
            global_registry_finding(
                kind="current_registry_scope_excludes_global_goals",
                severity="info",
                message=f"current registry excludes {len(missing_from_current)} global goal(s)",
                recommended_action=(
                    "for multi-project dashboard/controller status, run `loopx status` "
                    "without `--registry`, pass the global registry, or start `serve-status --global-registry`"
                ),
                goal_ids=shown,
            )
        )

    checks.append(f"global registry goals checked: {len(global_goals)}")
    checks.append(f"global source registries checked: {len(source_registries)}")
    severity_counts = Counter(str(finding.get("severity") or "info") for finding in findings)
    return {
        "available": True,
        "ok": severity_counts.get("high", 0) == 0,
        "registry": str(global_path),
        "current_registry": str(registry_path),
        "current_registry_is_global": current_is_global,
        "global_goal_count": len(global_goals),
        # Opt-in only: the cross-Goal lifecycle board binds its rows to this
        # complete membership, while ordinary status keeps its bounded output.
        **({"global_goal_ids": sorted(global_id_set)} if include_member_ids else {}),
        "current_goal_count": len(current_goals),
        "current_registry_excluded_goal_count": 0 if current_is_global else len(missing_from_current),
        "current_registry_excluded_goal_ids": [] if current_is_global else missing_from_current[:8],
        "source_registry_count": len(source_registries),
        "summary": {
            "high": severity_counts.get("high", 0),
            "action": severity_counts.get("action", 0),
            "info": severity_counts.get("info", 0),
            "checks": len(checks),
            "findings": len(findings),
        },
        "findings": findings,
        "checks": checks,
    }
