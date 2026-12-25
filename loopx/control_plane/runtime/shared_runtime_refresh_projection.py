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
            "record": record,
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
            "record": record,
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
