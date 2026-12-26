from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from ...file_lock import exclusive_run_index_lock
from .run_artifacts import run_file_stem
from .run_index_duplicates import classify_index_duplicate_records, index_identity
from .runtime_regular_file_io import (
    open_exclusive_regular_write,
    open_regular_binary_read,
    read_regular_bytes,
    read_regular_text,
    reject_unsafe_write_target,
)


COLLISION_REBUILD_PLAN_SCHEMA = "artifact_identity_collision_rebuild_plan_v0"
COLLISION_RECOVERY_ARTIFACT_SCHEMA = "artifact_identity_collision_recovery_v0"
_MAX_INDEX_TEXT_BYTES = 64 * 1024 * 1024
_MAX_RECOVERY_ARTIFACT_BYTES = 16 * 1024 * 1024


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _event_identity(record: dict[str, Any]) -> dict[str, Any]:
    return {
        key: record.get(key)
        for key in (
            "classification",
            "todo_id",
            "target_key",
            "agent_id",
            "material_change",
        )
        if record.get(key) is not None
    }


def split_index_lines(text: str) -> list[str]:
    """Return the physical records of a run-index file.

    Records are separated by LF. A JSON string value may contain U+0085,
    U+2028 or U+2029 (the writer uses ``ensure_ascii=False``), and those
    characters are data, not record boundaries.

    A trailing LF terminates the last record instead of opening an empty one,
    so the physical line count, and therefore every line number and every
    byte the rewrite consumers serialize back, matches what the writer
    produced. A record that is genuinely empty keeps its place.
    """

    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _iter_physical_index_lines_from_handle(
    handle: BinaryIO,
) -> Iterator[tuple[int, int, int, bytes]]:
    offset = 0
    line_number = 0
    for raw in handle:
        line_number += 1
        line_bytes = raw[:-1] if raw.endswith(b"\n") else raw
        yield line_number, offset, len(line_bytes), line_bytes
        offset += len(raw)


def iter_physical_index_lines_with_offsets(
    index_path: Path,
) -> Iterator[tuple[int, int, int, bytes]]:
    """Stream physical LF-delimited records with exact byte offsets and lengths.

    Matches ``split_index_lines`` record framing without reading the full file
    into memory: records are split strictly on LF (0x0A), so U+0085, U+2028
    and U+2029 stay verbatim inside JSON values, and a trailing LF terminates
    the last record without synthesizing a trailing blank line.
    """

    with open_regular_binary_read(index_path) as handle:
        yield from _iter_physical_index_lines_from_handle(handle)


def stream_duplicate_index_groups(
    index_path: Path,
) -> tuple[int, dict[tuple[str, str, str], list[tuple[int, dict[str, Any]]]]]:
    """Stream a run-index file and materialize only duplicate identity groups.

    Pass 1 tracks only ``(line_number, byte_offset, byte_length)`` per identity
    so single-occurrence records are freed immediately. Pass 2 seeks back on
    the same open file handle (preserving snapshot consistency across atomic
    replacements) and parses duplicate identities in first-seen line order.
    """

    raw_count = 0
    first_seen: dict[tuple[str, str, str], tuple[int, int, int]] = {}
    duplicate_locations: dict[tuple[str, str, str], list[tuple[int, int, int]]] = {}
    with open_regular_binary_read(index_path) as handle:
        for (
            line_number,
            offset,
            length,
            line_bytes,
        ) in _iter_physical_index_lines_from_handle(handle):
            if not line_bytes:
                continue
            line = line_bytes.decode("utf-8")
            if not line.strip():
                continue
            raw_count += 1
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            key = index_identity(item)
            location = (line_number, offset, length)
            if key in duplicate_locations:
                duplicate_locations[key].append(location)
            elif key in first_seen:
                duplicate_locations[key] = [first_seen[key], location]
            else:
                first_seen[key] = location

        if not duplicate_locations:
            return raw_count, {}

        grouped: dict[tuple[str, str, str], list[tuple[int, dict[str, Any]]]] = {}
        for key, locations in sorted(
            duplicate_locations.items(), key=lambda item: item[1][0][0]
        ):
            records: list[tuple[int, dict[str, Any]]] = []
            for line_number, offset, length in locations:
                handle.seek(offset)
                raw_record = handle.read(length).decode("utf-8")
                item = json.loads(raw_record)
                if isinstance(item, dict):
                    records.append((line_number, item))
            if len(records) > 1:
                grouped[key] = records
    return raw_count, grouped


def read_index_rows(index_path: Path) -> tuple[list[str], list[tuple[int, dict[str, Any]]]]:
    raw_lines = split_index_lines(
        read_regular_text(index_path, max_bytes=_MAX_INDEX_TEXT_BYTES)
    )
    rows: list[tuple[int, dict[str, Any]]] = []
    for line_number, line in enumerate(raw_lines, start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append((line_number, item))
    return raw_lines, rows


def collision_review_groups(index_path: Path, goal_id: str) -> list[dict[str, Any]]:
    _, grouped = stream_duplicate_index_groups(index_path)

    groups: list[dict[str, Any]] = []
    for identity, records in grouped.items():
        if len(records) <= 1:
            continue
        classification = classify_index_duplicate_records(
            [record for _, record in records]
        )
        if classification.get("action") != "blocked_artifact_identity_collision":
            continue
        generated_at, json_path, markdown_path = identity
        groups.append(
            {
                "goal_id": goal_id,
                "index_path": str(index_path),
                "source_identity": {
                    "generated_at": generated_at,
                    "json_path": json_path,
                    "markdown_path": markdown_path,
                },
                "line_numbers": [line_number for line_number, _ in records],
                "rows": [
                    {
                        "line_number": line_number,
                        "row_sha256": _sha256(record),
                        "event_identity": _event_identity(record),
                    }
                    for line_number, record in records
                ],
                "rebuild_contract": "preserve_every_row_with_a_distinct_recovery_artifact",
            }
        )
    return groups


def build_collision_rebuild_plan(
    groups: list[dict[str, Any]],
    *,
    goal_filter: str | None,
    total_collision_group_count: int,
    truncated: bool,
) -> dict[str, Any]:
    plan_body = {
        "schema_version": COLLISION_REBUILD_PLAN_SCHEMA,
        "goal_filter": goal_filter,
        "groups": groups,
        "total_collision_group_count": total_collision_group_count,
        "truncated": truncated,
        "destructive_row_deletion": False,
    }
    return {**plan_body, "plan_sha256": _sha256(plan_body)}


def validate_reviewed_collision_plan(
    reviewed_plan: dict[str, Any],
    current_plan: dict[str, Any],
) -> str:
    if reviewed_plan.get("schema_version") != COLLISION_REBUILD_PLAN_SCHEMA:
        raise ValueError(
            f"review plan must have schema_version={COLLISION_REBUILD_PLAN_SCHEMA}"
        )
    reviewed_body = {
        key: reviewed_plan.get(key)
        for key in (
            "schema_version",
            "goal_filter",
            "groups",
            "total_collision_group_count",
            "truncated",
            "destructive_row_deletion",
        )
    }
    reviewed_digest = _sha256(reviewed_body)
    if reviewed_plan.get("plan_sha256") != reviewed_digest:
        raise ValueError("review plan digest does not match its contents")
    if reviewed_digest != current_plan.get("plan_sha256"):
        raise ValueError(
            "review plan is stale or does not match the current collision groups; regenerate and review it"
        )
    if reviewed_plan.get("destructive_row_deletion") is not False:
        raise ValueError("review plan must explicitly keep destructive_row_deletion=false")
    if reviewed_plan.get("truncated") is not False:
        raise ValueError(
            "review plan is truncated; increase --limit until truncated=false before execution"
        )
    return reviewed_digest


@dataclass(frozen=True)
class _StreamedIndexBackup:
    index_path: Path


def _write_new_or_verify(path: Path, content: str | _StreamedIndexBackup) -> None:
    if isinstance(content, _StreamedIndexBackup):
        _write_new_or_verify_streamed_backup(content.index_path, path)
        return
    encoded = content.encode("utf-8")
    try:
        stream = open_exclusive_regular_write(path, mode=0o644)
    except FileExistsError:
        existing = read_regular_bytes(
            path,
            max_bytes=max(len(encoded), _MAX_RECOVERY_ARTIFACT_BYTES),
            require_single_link=True,
        )
        if existing != encoded:
            raise ValueError(f"rebuild artifact already exists with different content: {path}")
        return
    with stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def _recovery_markdown(record: dict[str, Any]) -> str:
    recovery = record["artifact_rebuild"]
    event_identity = recovery.get("event_identity") or {}
    lines = [
        "# LoopX Recovered Run Index Event",
        "",
        f"- schema_version: `{COLLISION_RECOVERY_ARTIFACT_SCHEMA}`",
        f"- goal_id: `{record.get('goal_id')}`",
        f"- generated_at: `{record.get('generated_at')}`",
        f"- classification: `{record.get('classification')}`",
        f"- source_line_number: `{recovery.get('source_line_number')}`",
        f"- review_plan_sha256: `{recovery.get('review_plan_sha256')}`",
        "- recovery: `compact index event preserved; ambiguous legacy artifact not claimed`",
    ]
    for key in ("todo_id", "target_key", "agent_id", "material_change"):
        if key in event_identity:
            lines.append(f"- {key}: `{event_identity[key]}`")
    return "\n".join(lines) + "\n"


def _write_new_or_verify_streamed_backup(index_path: Path, backup_path: Path) -> None:
    try:
        stream = open_exclusive_regular_write(backup_path, mode=0o644)
    except FileExistsError:
        with open_regular_binary_read(backup_path, require_single_link=True) as existing:
            for _, _, _, line_bytes in iter_physical_index_lines_with_offsets(index_path):
                expected_line = line_bytes + b"\n"
                if existing.read(len(expected_line)) != expected_line:
                    raise ValueError(
                        f"rebuild artifact already exists with different content: {backup_path}"
                    )
            if existing.read(1):
                raise ValueError(
                    f"rebuild artifact already exists with different content: {backup_path}"
                )
        return
    with stream:
        for _, _, _, line_bytes in iter_physical_index_lines_with_offsets(index_path):
            stream.write(line_bytes)
            stream.write(b"\n")
        stream.flush()
        os.fsync(stream.fileno())


def apply_reviewed_collision_rebuild(
    current_plan: dict[str, Any],
    *,
    plan_sha256: str,
) -> list[dict[str, Any]]:
    groups_by_index: dict[str, list[dict[str, Any]]] = {}
    for group in current_plan.get("groups") or []:
        groups_by_index.setdefault(str(group.get("index_path") or ""), []).append(group)

    rebuilt_indexes: list[dict[str, Any]] = []
    digest_prefix = plan_sha256[:16]
    for raw_index_path, groups in groups_by_index.items():
        index_path = Path(raw_index_path)
        with exclusive_run_index_lock(
            index_path,
            operation="history_index_collision_rebuild",
        ):
            target_lines = {
                int(row_spec["line_number"])
                for group in groups
                for row_spec in (group.get("rows") or [])
            }
            rows_by_line: dict[int, dict[str, Any]] = {}
            if target_lines:
                for line_number, _, _, line_bytes in iter_physical_index_lines_with_offsets(
                    index_path
                ):
                    if line_number not in target_lines:
                        continue
                    line = line_bytes.decode("utf-8")
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(item, dict):
                        rows_by_line[line_number] = item
            replacements: dict[int, dict[str, Any]] = {}
            recovery_paths: list[str] = []

            for group in groups:
                source_identity = group.get("source_identity") or {}
                generated_at = str(source_identity.get("generated_at") or "")
                stem = run_file_stem(generated_at)
                group_token = _sha256(source_identity)[:8]
                for ordinal, row_spec in enumerate(group.get("rows") or [], start=1):
                    line_number = int(row_spec["line_number"])
                    source_record = rows_by_line.get(line_number)
                    if source_record is None or _sha256(source_record) != row_spec.get(
                        "row_sha256"
                    ):
                        raise ValueError(
                            f"reviewed collision row changed before rebuild: {index_path}:{line_number}"
                        )
                    recovery_stem = f"{stem}-collision-rebuild-{digest_prefix}-{group_token}-{ordinal}"
                    json_path = index_path.parent / f"{recovery_stem}.json"
                    markdown_path = index_path.parent / f"{recovery_stem}.md"
                    rebuilt_record = dict(source_record)
                    rebuilt_record["json_path"] = str(json_path)
                    rebuilt_record["markdown_path"] = str(markdown_path)
                    rebuilt_record["artifact_rebuild"] = {
                        "schema_version": COLLISION_RECOVERY_ARTIFACT_SCHEMA,
                        "review_plan_sha256": plan_sha256,
                        "source_identity": source_identity,
                        "source_line_number": line_number,
                        "event_identity": row_spec.get("event_identity") or {},
                        "ambiguous_legacy_artifact_claimed": False,
                    }
                    recovery_payload = {
                        "schema_version": COLLISION_RECOVERY_ARTIFACT_SCHEMA,
                        "artifact_rebuild": rebuilt_record["artifact_rebuild"],
                        "index_record": source_record,
                    }
                    _write_new_or_verify(
                        json_path,
                        json.dumps(recovery_payload, ensure_ascii=False, indent=2)
                        + "\n",
                    )
                    _write_new_or_verify(
                        markdown_path, _recovery_markdown(rebuilt_record)
                    )
                    replacements[line_number] = rebuilt_record
                    recovery_paths.extend((str(json_path), str(markdown_path)))

            backup_path = index_path.with_name(
                f"index.pre-collision-rebuild-{digest_prefix}.jsonl"
            )
            reject_unsafe_write_target(
                index_path,
                allow_missing=False,
                require_single_link=True,
            )
            _write_new_or_verify(backup_path, _StreamedIndexBackup(index_path))
            tmp_path = index_path.with_name(
                f".index.collision-rebuild-{digest_prefix}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
            )
            try:
                with open_exclusive_regular_write(tmp_path, mode=0o644) as out_stream:
                    for line_number, _, _, line_bytes in iter_physical_index_lines_with_offsets(
                        index_path
                    ):
                        if line_number in replacements:
                            out_stream.write(
                                json.dumps(
                                    replacements[line_number], ensure_ascii=False
                                ).encode("utf-8")
                            )
                        else:
                            out_stream.write(line_bytes)
                        out_stream.write(b"\n")
                    out_stream.flush()
                    os.fsync(out_stream.fileno())
                reject_unsafe_write_target(
                    index_path,
                    allow_missing=False,
                    require_single_link=True,
                )
                os.replace(tmp_path, index_path)
            finally:
                try:
                    os.unlink(tmp_path)
                except FileNotFoundError:
                    pass
            rebuilt_indexes.append(
                {
                    "index_path": str(index_path),
                    "backup_path": str(backup_path),
                    "preserved_row_count": len(replacements),
                    "recovery_paths": recovery_paths,
                }
            )
    return rebuilt_indexes
