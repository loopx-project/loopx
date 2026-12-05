"""Fail-closed normalization for repeated GitHub status-check attempts."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any


_NUMERIC_MATRIX_CHECK = re.compile(
    r".+ \((?:[1-9][0-9]*|\$\{\{\s*matrix\.[A-Za-z_][A-Za-z0-9_-]*\s*\}\})/[1-9][0-9]*\)"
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
    ).strip()
    workflow = str(item.get("workflowName") or "").strip().casefold()
    typename = str(item.get("__typename") or "check").strip().casefold()
    if typename == "checkrun" and _NUMERIC_MATRIX_CHECK.fullmatch(name):
        # The rollup label does not identify the declared matrix job.
        return None
    if name and workflow:
        return (typename, workflow, name.casefold())

    context = str(item.get("context") or "").strip().casefold()
    app = item.get("app")
    app = app if isinstance(app, Mapping) else {}
    app_identity = str(app.get("slug") or app.get("name") or "").strip().casefold()
    if context and app_identity:
        return (typename, app_identity, context)
    return None


def latest_check_attempts(
    items: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Drop provably superseded attempts while retaining ambiguous rows."""

    latest_by_identity: dict[tuple[str, ...], float] = {}
    for item in items:
        identity = _attempt_identity(item)
        timestamp = _attempt_timestamp(item)
        if identity is not None and timestamp:
            latest_by_identity[identity] = max(
                latest_by_identity.get(identity, 0.0), timestamp
            )

    effective: list[dict[str, Any]] = []
    for item in items:
        identity = _attempt_identity(item)
        timestamp = _attempt_timestamp(item)
        if (
            identity is None
            or not timestamp
            or timestamp >= latest_by_identity[identity]
        ):
            effective.append(item)
    return effective, len(items) - len(effective)


def _complete_nodes(connection: object) -> list[Mapping[str, Any]] | None:
    if not isinstance(connection, Mapping):
        return None
    page = connection.get("pageInfo")
    nodes = connection.get("nodes")
    if not isinstance(page, Mapping) or page.get("hasNextPage") is not False:
        return None
    if not isinstance(nodes, list) or any(not isinstance(node, Mapping) for node in nodes):
        return None
    return nodes


def _completed_check_key(item: Mapping[str, Any]) -> tuple[str, str, str] | None:
    url, name, conclusion = item.get("detailsUrl"), item.get("name"), item.get("conclusion")
    if (
        item.get("__typename") == "CheckRun"
        and item.get("status") == "COMPLETED"
        and conclusion in ("CANCELLED", "SUCCESS")
        and isinstance(url, str) and url
        and isinstance(name, str) and name
    ):
        return url, name, conclusion
    return None


def superseded_cancelled_github_urls(
    items: Sequence[Mapping[str, Any]], commit: Mapping[str, Any]
) -> set[str]:
    """Prove which cancelled checks belong to older, replaced Actions suites."""
    suites = _complete_nodes(commit.get("checkSuites"))
    rollup = commit.get("statusCheckRollup")
    contexts = _complete_nodes(rollup.get("contexts")) if isinstance(rollup, Mapping) else None
    if suites is None or contexts is None:
        return set()

    observed: dict[tuple[str, str, str], int] = {}
    for row in contexts:
        key = _completed_check_key(row)
        check_suite = row.get("checkSuite")
        suite_id = check_suite.get("databaseId") if isinstance(check_suite, Mapping) else None
        if key is not None and type(suite_id) is int:
            if key in observed:
                return set()
            observed[key] = suite_id
    matches = {
        key: observed[key] for item in items
        if (key := _completed_check_key(item)) is not None and key in observed
    }
    successful_suites = {matched for key, matched in matches.items() if key[2] == "SUCCESS"}

    attempts: dict[tuple[int, str], list[tuple[float, int, str]]] = defaultdict(list)
    seen_suites: set[int] = set()
    for suite in suites:
        app = suite.get("app")
        if not isinstance(app, Mapping):
            return set()
        if app.get("slug") != "github-actions":
            continue
        run = suite.get("workflowRun")
        if not isinstance(run, Mapping):
            return set()
        workflow = run.get("workflow")
        workflow_id = workflow.get("databaseId") if isinstance(workflow, Mapping) else None
        suite_id, event = suite.get("databaseId"), run.get("event")
        created_at = _attempt_timestamp({"createdAt": run.get("createdAt")})
        if (
            type(workflow_id) is not int or type(suite_id) is not int
            or not isinstance(event, str) or not event or not created_at
            or suite_id in seen_suites
        ):
            return set()
        seen_suites.add(suite_id)
        conclusion = str(suite.get("conclusion") or "") if suite.get("status") == "COMPLETED" else ""
        attempts[(workflow_id, event)].append((created_at, suite_id, conclusion))

    replaced_suites: set[int] = set()
    for workflow_attempts in attempts.values():
        if len(workflow_attempts) < 2:
            continue
        workflow_attempts.sort()
        latest_at, latest_suite, latest_conclusion = workflow_attempts[-1]
        if (
            latest_conclusion == "SUCCESS"
            and latest_suite in successful_suites
            and workflow_attempts[-2][0] < latest_at
        ):
            replaced_suites.update(
                suite_id for _, suite_id, conclusion in workflow_attempts[:-1]
                if conclusion == "CANCELLED"
            )
    return {
        key[0] for key, matched in matches.items()
        if key[2] == "CANCELLED" and matched in replaced_suites
    }
