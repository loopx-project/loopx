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
    r"https://(?P<repository>[A-Za-z0-9.-]+/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)"
    r"/actions/runs/(?P<run>[1-9][0-9]*)/job/[1-9][0-9]*(?:\?[^#]*)?"
)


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


def _attempt_identity(item: Mapping[str, Any]) -> tuple[str, ...] | None:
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
) -> tuple[tuple[str, str, str, int], str, int | None] | None:
    workflow = str(item.get("workflowName") or "").strip().casefold()
    if item.get("__typename") != "CheckRun" or not workflow:
        return None
    name = _SHARD_NAME.fullmatch(str(item.get("name") or "").strip())
    run = _ACTIONS_JOB_URL.fullmatch(str(item.get("detailsUrl") or "").strip())
    if not name or not run:
        return None
    try:
        total = int(name["total"])
        shard = int(name["shard"]) if name["shard"].isdecimal() else None
    except ValueError:
        return None
    if shard is not None and shard > total:
        return None
    family = (run["repository"].casefold(), workflow, name["job"].casefold(), total)
    return family, run["run"], shard


def _remove_superseded_matrix_placeholders(
    items: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Recognize a cancelled Actions job name that never expanded into shards."""

    runs: dict[tuple[str, str, str, int], dict[str, list[tuple[int, float, bool]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    cancelled: list[tuple[int, tuple[str, str, str, int], str, float]] = []
    for index, item in enumerate(items):
        identity = _matrix_check_identity(item)
        started_at = _attempt_timestamp(item) if identity else 0.0
        if identity is None:
            continue
        family, run, shard = identity
        completed = str(item.get("status") or "").upper() == "COMPLETED"
        conclusion = str(item.get("conclusion") or "").upper()
        if shard is not None:
            runs[family][run].append((shard, started_at, completed and conclusion == "SUCCESS"))
        elif started_at and completed and conclusion == "CANCELLED":
            cancelled.append((index, family, run, started_at))

    superseded: set[int] = set()
    for index, family, cancelled_run, cancelled_at in cancelled:
        total = family[3]
        for run, jobs in runs.get(family, {}).items():
            if (
                run != cancelled_run
                and len(jobs) == len({shard for shard, _, _ in jobs}) == total
                and all(success and started_at > cancelled_at for _, started_at, success in jobs)
            ):
                superseded.add(index)
                break
    return [item for index, item in enumerate(items) if index not in superseded]


def latest_check_attempts(
    items: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Drop provably superseded attempts while retaining ambiguous rows."""

    original_count = len(items)
    # Inspect the entire run before ordinary name-based retry folding.
    items = _remove_superseded_matrix_placeholders(list(items))
    matrix_identities = [_matrix_check_identity(item) for item in items]
    occurrences = Counter(identity for identity in matrix_identities if identity is not None)
    latest_by_identity: dict[tuple[str, ...], float] = {}
    for item in items:
        identity = _attempt_identity(item)
        timestamp = _attempt_timestamp(item)
        if identity is not None and timestamp:
            latest_by_identity[identity] = max(
                latest_by_identity.get(identity, 0.0), timestamp
            )

    effective: list[dict[str, Any]] = []
    for item, matrix_identity in zip(items, matrix_identities, strict=True):
        identity = _attempt_identity(item)
        timestamp = _attempt_timestamp(item)
        if (
            (matrix_identity is not None and occurrences[matrix_identity] > 1)
            or identity is None
            or not timestamp
            or timestamp >= latest_by_identity[identity]
        ):
            effective.append(item)
    return effective, original_count - len(effective)
