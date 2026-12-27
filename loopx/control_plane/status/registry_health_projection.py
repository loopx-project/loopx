"""Registry health status projections inside the `status` bounded context."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "load_registry": ("loopx.history", "load_registry"),
    "global_registry_path": ("loopx.paths", "global_registry_path"),
    "registry_goals": ("loopx.registry", "registry_goals"),
    "_collect_global_registry_health": (
        "loopx.control_plane.goals.global_registry_health",
        "collect_global_registry_health",
    ),
    "attach_global_registry_shadow_finding": (
        "loopx.control_plane.goals.global_registry_shadow",
        "attach_global_registry_shadow_finding",
    ),
    "resolve_goal_local_path": ("loopx.control_plane.goals.path_resolution", "resolve_goal_local_path"),
    "same_path": ("loopx.control_plane.goals.path_resolution", "same_path"),
    "parse_timestamp": ("loopx.control_plane.runtime.time", "parse_timestamp"),
    "attention_item": ("loopx.control_plane.work_items.attention_item", "attention_item"),
    "_merge_global_registry_findings": (
        "loopx.control_plane.work_items.attention_queue",
        "merge_global_registry_findings",
    ),
    "compact_dreaming_lane_badge": (
        "loopx.control_plane.status.dreaming_projection",
        "compact_dreaming_lane_badge",
    ),
    "build_project_asset": (
        "loopx.control_plane.status.monitor_display_projection",
        "build_project_asset",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


SOURCE_REGISTRY_SHADOW_FINDINGS = {
    "source_registry_missing",
    "stale_source_registry",
}


def merge_global_registry_attention_findings(
    *,
    health_items: list[dict[str, Any]],
    history_items: list[dict[str, Any]],
    findings: list[Any],
    goal_id_filter: str | None,
) -> None:
    def _registry_attention_item(**kwargs: Any) -> dict[str, Any]:
        return _resolve("attention_item")(
            **kwargs,
            build_project_asset=_resolve("build_project_asset"),
            compact_dreaming_lane_badge=_resolve("compact_dreaming_lane_badge"),
        )

    _resolve("_merge_global_registry_findings")(
        health_items=health_items,
        history_items=history_items,
        findings=findings,
        goal_id_filter=goal_id_filter,
        source_registry_shadow_findings=SOURCE_REGISTRY_SHADOW_FINDINGS,
        attention_item=_registry_attention_item,
        attach_global_registry_shadow_finding=_resolve("attach_global_registry_shadow_finding"),
    )


def collect_global_registry_health(
    *,
    registry_path: Path,
    runtime_root: Path,
    current_registry: dict[str, object],
    include_member_ids: bool = False,
) -> dict[str, object]:
    return _resolve("_collect_global_registry_health")(
        registry_path=registry_path,
        runtime_root=runtime_root,
        current_registry=current_registry,
        include_member_ids=include_member_ids,
        global_registry_path=_resolve("global_registry_path"),
        load_registry=_resolve("load_registry"),
        registry_goals=_resolve("registry_goals"),
        same_path=_resolve("same_path"),
        resolve_goal_local_path=_resolve("resolve_goal_local_path"),
        parse_timestamp=_resolve("parse_timestamp"),
    )
