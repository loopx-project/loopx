"""Fail-closed normalization for repeated GitHub status-check attempts."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any


_SHARD_NAME = re.compile(
    r"(?P<job>.+) \((?P<shard>[1-9][0-9]*|\$\{\{\s*matrix\.[A-Za-z_][A-Za-z0-9_-]*\s*\}\})"
    r"/(?P<total>[1-9][0-9]*)\)"
)
_ACTIONS_JOB_URL = re.compile(
    r"https://github\.com/(?P<repository>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
    r"/actions/runs/(?P<run>[1-9][0-9]*)/job/[1-9][0-9]*(?:\?[^#]*)?"
)


def _matrix_name(item: Mapping[str, Any]) -> re.Match[str] | None:
    if item.get("__typename") != "CheckRun":
        return None
    return _SHARD_NAME.fullmatch(str(item.get("name") or "").strip())


def actions_matrix_run(item: Mapping[str, Any]) -> tuple[str, str] | None:
    """Extract a repository and run ID from an Actions matrix check."""
    if not _matrix_name(item):
        return None
    run = _ACTIONS_JOB_URL.fullmatch(str(item.get("detailsUrl") or "").strip())
    if run is None:
        return None
    return run["repository"].casefold(), run["run"]


def _attempt_timestamp(item: Mapping[str, Any]) -> float:
    for field in ("startedAt", "createdAt"):
        value = str(item.get(field) or "").strip()
        if not value:
            continue
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
    return 0.0


def _attempt_identity(
    item: Mapping[str, Any],
    matrix: tuple[tuple[str, int, str, int], str, int | None] | None,
) -> tuple[str, ...] | None:
    if _matrix_name(item):
        if matrix is None or matrix[2] is None:
            # The display name alone cannot fold an Actions matrix check.
            return None
        (repository, workflow_id, job, total), _, shard = matrix
        return ("actions-matrix", repository, str(workflow_id), job, str(total), str(shard))
    name = str(
        item.get("name")
        or item.get("context")
        or item.get("workflowName")
        or ""
    ).strip().casefold()
    workflow = str(item.get("workflowName") or "").strip().casefold()
    typename = str(item.get("__typename") or "check").strip().casefold()
    if name and workflow:
        return (typename, workflow, name)

    context = str(item.get("context") or "").strip().casefold()
    app = item.get("app")
    app = app if isinstance(app, Mapping) else {}
    app_identity = str(app.get("slug") or app.get("name") or "").strip().casefold()
    if context and app_identity:
        return (typename, app_identity, context)
    return None


def _matrix_check_identity(
    item: Mapping[str, Any],
    workflow_ids: Mapping[str, int],
) -> tuple[tuple[str, int, str, int], str, int | None] | None:
    name = _matrix_name(item)
    run = actions_matrix_run(item)
    if not name or not run:
        return None
    repository, run_id = run
    workflow_id = workflow_ids.get(f"{repository}/{run_id}")
    if type(workflow_id) is not int or workflow_id <= 0:
        return None
    try:
        total = int(name["total"])
        shard = int(name["shard"]) if name["shard"].isdecimal() else None
    except ValueError:
        return None
    if shard is not None and shard > total:
        return None
    family = (repository, workflow_id, name["job"], total)
    return family, run_id, shard


def _remove_superseded_matrix_placeholders(
    items: list[dict[str, Any]],
    workflow_ids: Mapping[str, int],
) -> list[dict[str, Any]]:
    """Recognize a cancelled Actions job name that never expanded into shards."""

    runs: dict[tuple[str, int, str, int], dict[str, list[tuple[int | None, float, bool]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    cancelled: list[tuple[int, tuple[str, int, str, int], str, float]] = []
    for index, item in enumerate(items):
        identity = _matrix_check_identity(item, workflow_ids)
        started_at = _attempt_timestamp(item) if identity else 0.0
        if identity is None:
            continue
        family, run, shard = identity
        completed = str(item.get("status") or "").upper() == "COMPLETED"
        conclusion = str(item.get("conclusion") or "").upper()
        runs[family][run].append((shard, started_at, completed and conclusion == "SUCCESS"))
        if shard is None and started_at and completed and conclusion == "CANCELLED":
            cancelled.append((index, family, run, started_at))

    superseded: set[int] = set()
    for index, family, cancelled_run, cancelled_at in cancelled:
        total = family[3]
        family_runs = runs[family]
        if len(family_runs[cancelled_run]) != 1:
            continue
        for run, jobs in family_runs.items():
            if (
                run != cancelled_run
                and len(jobs) == len({shard for shard, _, _ in jobs}) == total
                and all(shard is not None and success and started_at > cancelled_at
                        for shard, started_at, success in jobs)
            ):
                superseded.add(index)
                break
    return [item for index, item in enumerate(items) if index not in superseded]


def latest_check_attempts(
    items: Sequence[dict[str, Any]],
    workflow_ids: Mapping[str, int],
) -> tuple[list[dict[str, Any]], int]:
    """Drop provably superseded attempts while retaining ambiguous rows."""

    original_count = len(items)
    # Inspect the entire run before ordinary name-based retry folding.
    items = _remove_superseded_matrix_placeholders(list(items), workflow_ids)
    matrix_identities = [_matrix_check_identity(item, workflow_ids) for item in items]
    occurrences = Counter(identity for identity in matrix_identities if identity is not None)
    identities = [_attempt_identity(item, matrix) for item, matrix in zip(items, matrix_identities, strict=True)]
    latest_by_identity: dict[tuple[str, ...], float] = {}
    for item, matrix_identity, identity in zip(items, matrix_identities, identities, strict=True):
        if matrix_identity is not None and occurrences[matrix_identity] > 1:
            continue
        timestamp = _attempt_timestamp(item)
        if identity is not None and timestamp:
            latest_by_identity[identity] = max(
                latest_by_identity.get(identity, 0.0), timestamp
            )

    effective: list[dict[str, Any]] = []
    for item, matrix_identity, identity in zip(items, matrix_identities, identities, strict=True):
        timestamp = _attempt_timestamp(item)
        if (
            (matrix_identity is not None and occurrences[matrix_identity] > 1)
            or identity is None
            or not timestamp
            or timestamp >= latest_by_identity.get(identity, timestamp)
        ):
            effective.append(item)
    return effective, original_count - len(effective)
