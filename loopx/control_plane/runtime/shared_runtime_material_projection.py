"""Python IO facade for TypeScript-owned shared-runtime material projections.

Route resolution, registry synchronization, and atomic projection file writes
stay owned here; allowlisted compaction (composing `run_compaction_policy.ts`
in-process), deterministic SHA-256 marker generation, and Markdown rendering
are delegated to the single TypeScript owner
(`runtime/shared_runtime_material_projection_policy.ts`) under
`runtime.shared_material_projection.project`.
"""

from __future__ import annotations

from collections.abc import Mapping
import copy
from enum import Enum
import hashlib
import json
from pathlib import Path
from typing import Any, cast

from ...global_registry import sync_project_registry_to_global
from ..effect_runtime import effect_runtime_projection_result
from .runtime_projection_route import (
    compact_runtime_projection_route,
    resolve_runtime_projection_route,
)
from .runtime_projection_writer import write_compact_runtime_projection

SHARED_RUNTIME_MATERIAL_PROJECTION_SCHEMA_VERSION = (
    "shared_runtime_material_projection_v0"
)
SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER = "shared_runtime_material_projection"
MATERIAL_PROJECTION_KINDS = {
    "dreaming_decision",
    "operator_gate_decision",
    "read_only_project_map",
}

SHARED_MATERIAL_PROJECTION_METHOD = "runtime.shared_material_projection.project"
SHARED_MATERIAL_PROJECTION_REQUEST_SCHEMA = (
    "shared_runtime_material_projection_policy_request_v0"
)
SHARED_MATERIAL_PROJECTION_RESULT_SCHEMA = (
    "shared_runtime_material_projection_policy_result_v0"
)


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_projection_result(
        SHARED_MATERIAL_PROJECTION_METHOD,
        {
            "schema_version": SHARED_MATERIAL_PROJECTION_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != SHARED_MATERIAL_PROJECTION_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript runtime.shared_material_projection.project returned an invalid response"
        )
    return response.get("result")


def prepare_material_projection_route(
    *,
    registry_path: Path,
    goal_id: str,
    source_runtime_root: Path,
    sync_global: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve and compact the route before the source event is appended."""

    route = resolve_runtime_projection_route(
        registry_path=registry_path,
        goal_id=goal_id,
        source_runtime_root=source_runtime_root,
    )
    compact = compact_runtime_projection_route(route)
    compact["projection_enabled"] = bool(sync_global)
    compact["projection_marker_field"] = SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER
    return route, compact


def _compact_dreaming_decision(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result = _call_policy("compact_dreaming_decision", {"value": _wire_value(value)})
    return cast(dict[str, Any], result) if isinstance(result, dict) else None


def _compact_source_dreaming_proposal(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    result = _call_policy("compact_source_dreaming_proposal", {"value": _wire_value(value)})
    return cast(dict[str, Any], result) if isinstance(result, dict) else None


def build_shared_runtime_material_projection(
    *,
    source_row: dict[str, Any],
    projection_kind: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build one compact, allowlisted shared-runtime event projection."""

    if projection_kind not in MATERIAL_PROJECTION_KINDS:
        raise ValueError(
            "projection_kind must be one of: "
            + ", ".join(sorted(MATERIAL_PROJECTION_KINDS))
        )
    result = _call_policy(
        "build_material_projection",
        {
            "source_row": _wire_value(source_row),
            "projection_kind": projection_kind,
        },
    )
    record = cast(dict[str, Any], result["record"])
    index_record = cast(dict[str, Any], result["index_record"])
    if projection_kind == "read_only_project_map" and isinstance(
        source_row.get("project_map"), dict
    ):
        preserved_map = copy.deepcopy(source_row["project_map"])
        record["project_map"] = preserved_map
        index_record["project_map"] = copy.deepcopy(preserved_map)
    marker = record.get(SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER)
    if isinstance(marker, dict):
        marker.pop("source_projection_sha256_16", None)
        digest = hashlib.sha256(
            json.dumps(record, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        marker["source_projection_sha256_16"] = digest
        index_marker = index_record.get(SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER)
        if isinstance(index_marker, dict):
            index_marker["source_projection_sha256_16"] = digest
    return record, index_record


def _render_projection_markdown(record: dict[str, Any]) -> str:
    return cast(
        str,
        _call_policy("render_projection_markdown", {"record": _wire_value(record)}),
    )


def write_shared_runtime_material_projection(
    *,
    shared_runtime_root: Path,
    goal_id: str,
    record: dict[str, Any],
    index_record: dict[str, Any],
    dry_run: bool,
) -> dict[str, Any]:
    result = write_compact_runtime_projection(
        target_runtime_root=shared_runtime_root,
        goal_id=goal_id,
        record=record,
        index_record=index_record,
        marker_field=SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER,
        identity_fields=(
            "source_generated_at",
            "source_projection_sha256_16",
        ),
        markdown_renderer=_render_projection_markdown,
        dry_run=dry_run,
    )
    marker = record[SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER]
    result.update(
        {
            "shared_runtime_root": str(shared_runtime_root),
            "projection_kind": marker.get("projection_kind"),
            "raw_artifacts_copied": False,
            "recommended_action_copied": False,
            "source_generated_at": marker.get("source_generated_at"),
        }
    )
    return result


def finalize_material_projection(
    *,
    registry_path: Path,
    source_runtime_root: Path,
    goal_id: str,
    source_row: dict[str, Any],
    projection_kind: str,
    route: dict[str, Any],
    sync_global: bool,
    dry_run: bool,
) -> dict[str, Any]:
    """Sync the registry and project a source-first material event."""

    disabled_sync = {
        "enabled": False,
        "global_registry": str(source_runtime_root / "registry.global.json"),
        "synced_goal_ids": [],
        "wrote": False,
    }
    projection_base = {
        "dry_run": dry_run,
        "projection_kind": projection_kind,
        "raw_artifacts_copied": False,
        "recommended_action_copied": False,
    }
    if not sync_global:
        return {
            "ok": True,
            "partial_write": False,
            "global_sync": disabled_sync,
            "shared_runtime_material_projection": {
                **projection_base,
                "ok": True,
                "status": "disabled",
            },
        }

    route_status = str(route.get("status") or "missing")
    if route_status in {"missing", "ambiguous"}:
        return {
            "ok": False,
            "partial_write": not dry_run,
            "global_sync": {
                "ok": False,
                "enabled": False,
                "wrote": False,
                "reason": f"runtime projection route is {route_status}",
                "route_status": route_status,
            },
            "shared_runtime_material_projection": {
                **projection_base,
                "ok": False,
                "status": f"route_{route_status}",
            },
        }

    target_text = str(route.get("target_runtime_root") or "").strip()
    target_runtime = Path(target_text) if target_text else source_runtime_root
    global_sync = sync_project_registry_to_global(
        registry_path=registry_path,
        runtime_root_override=str(target_runtime),
        goal_id=goal_id,
        dry_run=dry_run,
    )
    if route_status == "single_runtime":
        return {
            "ok": bool(global_sync.get("ok")),
            "partial_write": bool(not dry_run and not global_sync.get("ok")),
            "global_sync": global_sync,
            "shared_runtime_material_projection": {
                **projection_base,
                "ok": bool(global_sync.get("ok")),
                "status": (
                    "not_required" if global_sync.get("ok") else "blocked_by_global_sync"
                ),
            },
        }

    if not global_sync.get("ok"):
        return {
            "ok": False,
            "partial_write": not dry_run,
            "global_sync": global_sync,
            "shared_runtime_material_projection": {
                **projection_base,
                "ok": False,
                "status": "blocked_by_global_sync",
                "shared_runtime_root": str(target_runtime),
            },
        }

    record, index_record = build_shared_runtime_material_projection(
        source_row=source_row,
        projection_kind=projection_kind,
    )
    try:
        projection = write_shared_runtime_material_projection(
            shared_runtime_root=target_runtime,
            goal_id=goal_id,
            record=record,
            index_record=index_record,
            dry_run=dry_run,
        )
    except OSError as exc:
        projection = {
            **projection_base,
            "ok": False,
            "status": "write_failed",
            "shared_runtime_root": str(target_runtime),
            "error": str(exc),
        }
    return {
        "ok": bool(projection.get("ok")),
        "partial_write": bool(not dry_run and not projection.get("ok")),
        "global_sync": global_sync,
        "shared_runtime_material_projection": projection,
    }
