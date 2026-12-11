from __future__ import annotations

from collections.abc import Mapping, Sequence
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, cast

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result


ATTENTION_OVERRIDE_FIELDS = (
    "waiting_on",
    "attention_status",
    "operator_question",
    "recommended_action",
    "next_handoff_condition",
)

ROUTE_FIELDS = ("source_registry", "repo", "state_file")

_HEALTH_EFFECT = "goal.global_registry_health.evaluate"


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


def _json_value(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_value(v) for k, v in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return [_json_value(item) for item in value]
    return value


def _collect_resolved_sources(*collections: Sequence[object]) -> dict[str, str]:
    resolved: dict[str, str] = {}
    for items in collections:
        for item in items:
            if isinstance(item, Mapping):
                source = item.get("source_registry")
                if source is not None:
                    text = str(source)
                    if text not in resolved:
                        resolved[text] = _resolve_source_text(source)
    return resolved


def _eval_policy(action: str, **payload: object) -> dict[str, Any]:
    try:
        return cast(
            dict[str, Any],
            effect_runtime_projection_result(_HEALTH_EFFECT, {"action": action, **payload}),
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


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
    result = _eval_policy(
        "route_collision",
        existing=_json_value(existing),
        incoming=_json_value(incoming),
        resolved_sources=_collect_resolved_sources((existing, incoming)),
    )
    collision = result.get("collision")
    return cast(dict[str, object], collision) if isinstance(collision, dict) else None


def collision_message(collision: Mapping[str, object]) -> str:
    result = _eval_policy("collision_message", collision=_json_value(collision))
    return str(result["message"])


def preserve_attention_override(
    existing: Mapping[str, object], incoming: Mapping[str, object]
) -> dict[str, object]:
    result = _eval_policy(
        "preserve_attention_override",
        existing=_json_value(existing),
        incoming=_json_value(incoming),
        resolved_sources=_collect_resolved_sources((existing, incoming)),
    )
    return cast(dict[str, object], result["merged"])


def merge_goal_entries(
    existing: Sequence[object],
    incoming: Sequence[Mapping[str, object]],
    *,
    allow_route_replacement: bool = False,
    unchanged_siblings: Sequence[Mapping[str, object]] | None = None,
) -> tuple[list[object], list[str], list[str], list[dict[str, object]]]:
    siblings = list(unchanged_siblings or ())
    result = _eval_policy(
        "merge_goal_entries",
        existing=_json_value(list(existing)),
        incoming=_json_value(list(incoming)),
        allow_route_replacement=allow_route_replacement,
        unchanged_siblings=_json_value(siblings),
        resolved_sources=_collect_resolved_sources(existing, incoming, siblings),
    )
    return (
        cast(list[object], result["merged"]),
        cast(list[str], result["actions"]),
        cast(list[str], result["synced_ids"]),
        cast(list[dict[str, object]], result["collisions"]),
    )


def merge_project_entries(
    existing: Sequence[object],
    incoming: Sequence[Mapping[str, object]],
) -> list[object]:
    _project_entries_by_id(incoming, source="source registry")
    _project_entries_by_id(existing, source="global registry")
    result = _eval_policy(
        "merge_project_entries",
        existing=_json_value(list(existing)),
        incoming=_json_value(list(incoming)),
    )
    return cast(list[object], result["merged"])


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
    result = _eval_policy("render_retirement_markdown", payload=_json_value(payload))
    return str(result["markdown"])


def render_global_sync_markdown(payload: Mapping[str, object]) -> str:
    result = _eval_policy("render_sync_markdown", payload=_json_value(payload))
    return str(result["markdown"])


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
    candidates = [row for row in source_goals if str(row.get("id") or "") == goal_id]
    if len(candidates) != 1 or candidates[0].get("source_registry"):
        return False
    try:
        resolved_source = source_path.expanduser().resolve()
        expected = preserve_attention_override(
            {}, sanitize_goal_for_global(candidates[0], source_registry=resolved_source, synced_at="")
        )
        observed = preserve_attention_override(
            {}, {**goal, "source_registry": str(resolved_source), "synced_at": ""}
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
    current_state_rows: list[tuple[str, Path, bool]] = []
    for goal in current_goals:
        state_path = resolve_goal_local_path(
            goal.get("state_file"), goal, fallback_base=registry_path.parent
        )
        if state_path is not None:
            current_state_rows.append(
                (str(goal.get("id") or "unknown-goal"), state_path, state_path.exists())
            )

    read_status = "ok"
    current_is_global = False
    global_goal_probes: list[dict[str, Any]] = []
    global_missing_states: list[tuple[str, Path]] = []

    if not global_path.exists():
        read_status = "missing"
    else:
        try:
            global_registry = load_registry(global_path)
        except (OSError, ValueError):
            read_status = "unreadable"
        else:
            current_is_global = same_path(registry_path, global_path)
            source_goals_cache: dict[str, list[dict[str, Any]] | None] = {}
            for goal in registry_goals(global_registry):
                raw_id = str(goal.get("id")) if goal.get("id") else None
                goal_id = raw_id or "unknown-goal"
                source_path = resolve_goal_local_path(
                    goal.get("source_registry"), goal, fallback_base=global_path.parent
                )
                state_path = resolve_goal_local_path(
                    goal.get("state_file"), goal, fallback_base=global_path.parent
                )
                source_exists = bool(source_path and source_path.exists())
                state_exists = bool(state_path and state_path.exists())
                if state_path is not None and not state_exists:
                    global_missing_states.append((goal_id, state_path))
                stale_source = False
                if source_path is not None and source_exists:
                    synced_at = parse_timestamp(goal.get("synced_at"))
                    if synced_at:
                        source_mtime = datetime.fromtimestamp(
                            source_path.stat().st_mtime, tz=timezone.utc
                        )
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
                            stale_source = True
                global_goal_probes.append(
                    {
                        "raw_id": raw_id,
                        "goal_id": goal_id,
                        "source_path": str(source_path) if source_path is not None else None,
                        "source_exists": source_exists,
                        "state_path": str(state_path) if state_path is not None else None,
                        "state_exists": state_exists,
                        "stale_source": stale_source,
                    }
                )

    current_state_probes = [
        {
            "goal_id": goal_id,
            "state_path": str(state_path),
            "state_exists": state_exists,
            "covered_by_global_missing": (
                not state_exists
                and any(
                    global_goal_id == goal_id and same_path(global_state_path, state_path)
                    for global_goal_id, global_state_path in global_missing_states
                )
            ),
        }
        for goal_id, state_path, state_exists in current_state_rows
    ]
    return _eval_policy(
        "evaluate_health_report",
        read_status=read_status,
        global_path=str(global_path),
        registry_path=str(registry_path),
        current_is_global=current_is_global,
        include_member_ids=include_member_ids,
        current_goal_count=len(current_goals),
        current_ids=sorted({str(goal.get("id")) for goal in current_goals if goal.get("id")}),
        current_state_probes=current_state_probes,
        global_goal_probes=global_goal_probes,
    )
