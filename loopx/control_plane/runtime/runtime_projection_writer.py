from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from ...file_lock import exclusive_run_index_lock
from ...history import (
    _observe_run_artifacts,
    append_run_index_record,
    reserve_unique_run_paths,
)
from .run_artifacts import create_exclusive_markdown
from .run_index_duplicates import index_identity
from .time import now_local_iso


def _matches_projection_identity(
    item: dict[str, Any],
    *,
    marker_field: str,
    identity_fields: tuple[str, ...],
    identity: tuple[Any, ...],
) -> bool:
    marker = item.get(marker_field)
    return (
        isinstance(marker, dict)
        and tuple(marker.get(field) for field in identity_fields) == identity
    )


def _matches_complete_projection(
    item: dict[str, Any],
    *,
    marker_field: str,
    identity_fields: tuple[str, ...],
    identity: tuple[Any, ...],
) -> bool:
    return (
        _matches_projection_identity(
            item,
            marker_field=marker_field,
            identity_fields=identity_fields,
            identity=identity,
        )
        and item.get("json_exists") is True
        and item.get("markdown_exists") is True
    )


def has_complete_runtime_projection(
    index_path: Path,
    *,
    runs_dir: Path,
    goal_id: str,
    marker_field: str,
    identity_fields: tuple[str, ...],
    identity: tuple[Any, ...],
) -> bool:
    """Stream ``index.jsonl`` and stat artifacts only for matching projection rows."""
    try:
        stream = index_path.open("rb")
    except FileNotFoundError:
        return False

    candidates: dict[tuple[str, str, str], dict[str, object]] = {}
    tracked_generated_at: set[str] = set()
    tracks_empty_generated_at = False

    with stream:
        for encoded_line in stream:
            line = encoded_line.decode("utf-8")
            if not line.strip():
                continue
            needs_parse = (
                marker_field in line
                or "\\u" in line
                or (
                    bool(candidates)
                    and (
                        tracks_empty_generated_at
                        or any(ts in line for ts in tracked_generated_at)
                    )
                )
            )
            if not needs_parse:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            item.pop("json_exists", None)
            item.pop("markdown_exists", None)
            key = index_identity(item)
            if key in candidates:
                candidates[key].update(item)
            elif _matches_projection_identity(
                item,
                marker_field=marker_field,
                identity_fields=identity_fields,
                identity=identity,
            ):
                candidates[key] = item
                if key[0]:
                    tracked_generated_at.add(key[0])
                else:
                    tracks_empty_generated_at = True

    matching = [
        item
        for item in candidates.values()
        if _matches_projection_identity(
            item,
            marker_field=marker_field,
            identity_fields=identity_fields,
            identity=identity,
        )
    ]
    if not matching:
        return False
    _observe_run_artifacts(
        matching,
        artifact_root=None,
        runs_dir=runs_dir,
        goal_id=goal_id,
    )
    return any(
        item.get("json_exists") is True and item.get("markdown_exists") is True
        for item in matching
    )


def write_compact_runtime_projection(
    *,
    target_runtime_root: Path,
    goal_id: str,
    record: dict[str, Any],
    index_record: dict[str, Any],
    marker_field: str,
    identity_fields: tuple[str, ...],
    markdown_renderer: Callable[[dict[str, Any]], str],
    dry_run: bool,
) -> dict[str, Any]:
    """Idempotently append one compact projection and verify shared readback."""

    marker = record.get(marker_field)
    if not isinstance(marker, dict):
        raise ValueError(f"projection record must include object marker {marker_field!r}")
    identity = tuple(marker.get(field) for field in identity_fields)
    if not all(identity):
        raise ValueError(
            f"projection marker {marker_field!r} is missing identity fields: "
            + ", ".join(identity_fields)
        )

    result: dict[str, Any] = {
        "ok": True,
        "status": "would_project" if dry_run else "projected",
        "dry_run": dry_run,
        "target_runtime_root": str(target_runtime_root),
        "readback_verified": False if dry_run else None,
    }
    if dry_run:
        return result

    runs_dir = target_runtime_root / "goals" / goal_id / "runs"
    index_path = runs_dir / "index.jsonl"
    with exclusive_run_index_lock(index_path, operation="runtime_projection_append"):
        if has_complete_runtime_projection(
            index_path,
            runs_dir=runs_dir,
            goal_id=goal_id,
            marker_field=marker_field,
            identity_fields=identity_fields,
            identity=identity,
        ):
            result.update(
                {
                    "status": "already_current",
                    "index_path": str(index_path),
                    "readback_verified": True,
                }
            )
            return result

        json_path, markdown_path = reserve_unique_run_paths(
            runs_dir,
            str(record.get("generated_at") or now_local_iso()),
        )
        index_record["json_path"] = str(json_path)
        index_record["markdown_path"] = str(markdown_path)
        json_path.write_text(
            json.dumps(record, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        create_exclusive_markdown(markdown_path, markdown_renderer(record) + "\n")
        append_run_index_record(index_path, index_record)

        readback_verified = has_complete_runtime_projection(
            index_path,
            runs_dir=runs_dir,
            goal_id=goal_id,
            marker_field=marker_field,
            identity_fields=identity_fields,
            identity=identity,
        )
        if not readback_verified:
            raise OSError("runtime projection append did not pass index readback")

    result.update(
        {
            "json_path": str(json_path),
            "markdown_path": str(markdown_path),
            "index_path": str(index_path),
            "readback_verified": True,
        }
    )
    return result
