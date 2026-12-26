"""Bounded recent-evidence reader for Explore result logs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .explore_regular_file_io import open_regular_binary_read


def read_recent_explore_findings(path: Path, *, goal_id: str) -> tuple[list[dict[str, Any]], bool]:
    """Read a bounded window of immutable evidence for the first viewport.

    Return whether the window omits older records. A partial window must not
    establish all-time leadership, reconstruct receipt history or prove absence.
    """
    from .measurements import normalize_persisted_measurement_groups
    from .result_log import EVENT_KIND_FINDING, validate_explore_result_event

    byte_limit = 256 * 1024
    record_limit = 48
    try:
        with open_regular_binary_read(path) as handle:
            size = handle.seek(0, 2)
            start = max(0, size - byte_limit)
            handle.seek(max(0, start - 1))
            data = handle.read(size - max(0, start - 1))
    except FileNotFoundError:
        return [], False

    if start:
        data = data.partition(b"\n")[2]
    lines = [line for line in data.split(b"\n") if line.strip()]
    rows: list[dict[str, Any]] = []
    measurement_groups: dict[int, object] = {}
    for line in lines[-record_limit:]:
        payload = json.loads(line)
        if not isinstance(payload, dict):
            raise ValueError("recent Explore evidence row is not an object")
        if payload.get("event_kind") == EVENT_KIND_FINDING and payload.get("measurements") is not None:
            measurement_groups[len(rows)] = payload["measurements"]
        rows.append(payload)

    normalized = dict(zip(
        measurement_groups, normalize_persisted_measurement_groups(list(measurement_groups.values())), strict=True,
    ))
    findings: list[dict[str, Any]] = []
    fields = (
        "schema_version", "event_id", "goal_id", "event_kind", "result_id",
        "recorded_at", "node_id", "title", "status", "measurements", "evidence_refs",
        "execution_observation",
    )
    for index, payload in enumerate(rows):
        event = validate_explore_result_event(
            payload, expected_goal_id=goal_id, _normalized_measurements=normalized.get(index),
        )
        if event["event_kind"] == EVENT_KIND_FINDING:
            findings.append({key: event[key] for key in fields if key in event})
    return findings, bool(start or len(lines) > record_limit)
