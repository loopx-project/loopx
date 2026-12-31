from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..effect_runtime import effect_runtime_projection_result
from .runtime_projection_writer import write_compact_runtime_projection


SHARED_RUNTIME_PROJECTION_SCHEMA_VERSION = "shared_runtime_refresh_projection_v0"
ISO_LIKE_TIMESTAMP_RE = re.compile(r"[0-9TZ:+.\-]{10,64}")

_SHARED_REFRESH_PROJECTION_METHOD = "runtime.shared_refresh_projection.project"
_SHARED_REFRESH_PROJECTION_REQUEST_SCHEMA = (
    "runtime_shared_refresh_projection_request_v0"
)
_WIRE_PASSTHROUGH_FIELDS = (
    "generated_at",
    "goal_id",
    "classification",
    "agent_vision",
    "delivery_batch_scale",
    "delivery_outcome",
    "progress_scope",
    "agent_id",
    "agent_lane",
    "vision_checkpoint",
)
_WIRE_ACK_FIELDS = ("schema_version", "recorded", "source", "requested")
_WIRE_ACK_DELTA_FIELDS = (
    "schema_version",
    "required",
    "delta_present",
    "delta_kinds",
    "accepted_without_delta",
)


def _wire_refresh_record(record: dict[str, Any]) -> dict[str, Any]:
    """Extract only projection-relevant inputs before IPC to avoid shipping excluded blobs."""
    wire: dict[str, Any] = {}
    for field in _WIRE_PASSTHROUGH_FIELDS:
        if field in record:
            wire[field] = record[field]

    state = record.get("state")
    if isinstance(state, dict):
        wire_state: dict[str, Any] = {}
        if "sha256_16" in state:
            wire_state["sha256_16"] = state["sha256_16"]
        frontmatter = state.get("frontmatter")
        if isinstance(frontmatter, dict) and "updated_at" in frontmatter:
            wire_state["frontmatter"] = {"updated_at": frontmatter["updated_at"]}
        wire["state"] = wire_state

    route_marker = record.get("runtime_projection_route")
    if isinstance(route_marker, dict) and "route_id" in route_marker:
        wire["runtime_projection_route"] = {"route_id": route_marker["route_id"]}

    ack = record.get("autonomous_replan_ack")
    if isinstance(ack, dict) and ack:
        wire_ack: dict[str, Any] = {
            field: ack[field] for field in _WIRE_ACK_FIELDS if field in ack
        }
        delta = ack.get("delta_contract")
        if isinstance(delta, dict) and delta:
            wire_delta: dict[str, Any] = {
                field: delta[field]
                for field in _WIRE_ACK_DELTA_FIELDS
                if field in delta
            }
            wire_ack["delta_contract"] = wire_delta or {"_non_empty": True}
        wire["autonomous_replan_ack"] = wire_ack or {"_non_empty": True}

    return wire


def _wire_markdown_record(record: dict[str, Any]) -> dict[str, Any]:
    marker = record.get("shared_runtime_projection")
    wire_marker: dict[str, Any] = {}
    if isinstance(marker, dict):
        for field in (
            "raw_artifacts_copied",
            "recommended_action_copied",
            "runtime_projection_route_id",
        ):
            if field in marker:
                wire_marker[field] = marker[field]
    return {
        "goal_id": record.get("goal_id"),
        "classification": record.get("classification"),
        "generated_at": record.get("generated_at"),
        "agent_id": record.get("agent_id"),
        "shared_runtime_projection": wire_marker,
    }


def build_shared_runtime_projection(
    *,
    record: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build the compact allowlisted record consumed by shared status/quota."""

    response = effect_runtime_projection_result(
        _SHARED_REFRESH_PROJECTION_METHOD,
        {
            "schema_version": _SHARED_REFRESH_PROJECTION_REQUEST_SCHEMA,
            "operation": "build_projection",
            "record": _wire_refresh_record(record),
        },
    )
    projection = response.get("projection")
    projected_index = response.get("projected_index")
    if not isinstance(projection, dict) or not isinstance(projected_index, dict):
        raise RuntimeError(
            "runtime.shared_refresh_projection.project(build_projection) "
            "returned invalid projection payload"
        )
    return projection, projected_index


def _render_projection_markdown(record: dict[str, Any]) -> str:
    response = effect_runtime_projection_result(
        _SHARED_REFRESH_PROJECTION_METHOD,
        {
            "schema_version": _SHARED_REFRESH_PROJECTION_REQUEST_SCHEMA,
            "operation": "render_markdown",
            "record": _wire_markdown_record(record),
        },
    )
    markdown = response.get("markdown")
    if not isinstance(markdown, str):
        raise RuntimeError(
            "runtime.shared_refresh_projection.project(render_markdown) "
            "returned non-string markdown"
        )
    return markdown


def write_shared_runtime_projection(
    *,
    shared_runtime_root: Path,
    goal_id: str,
    record: dict[str, Any],
    index_record: dict[str, Any],
    dry_run: bool,
) -> dict[str, Any]:
    marker = record["shared_runtime_projection"]
    result = write_compact_runtime_projection(
        target_runtime_root=shared_runtime_root,
        goal_id=goal_id,
        record=record,
        index_record=index_record,
        marker_field="shared_runtime_projection",
        identity_fields=("source_generated_at", "source_projection_sha256_16"),
        markdown_renderer=_render_projection_markdown,
        dry_run=dry_run,
    )
    result["shared_runtime_root"] = str(shared_runtime_root)
    result["raw_artifacts_copied"] = False
    result["recommended_action_copied"] = False
    result["source_generated_at"] = marker.get("source_generated_at")
    return result
