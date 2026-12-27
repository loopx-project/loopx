"""Resolve a named peer to one observed host task without granting delivery.

The thread-binding owner decides identity. A host observer can only establish
that its local record for that exact task is currently readable; sending work
and receiver adoption remain separate effects with their own receipts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ...agent_registry import registered_agent_ids_for_goal
from ...codex_app_thread_activity import (
    codex_thread_observers,
    observe_codex_thread_execution_identity,
)
from ...control_plane.agents.host_thread_activity import (
    HostThreadActivity,
    HostThreadObserver,
    HostThreadState,
    HostThreadUnknownReason,
    MAX_OBSERVED_THREADS_PER_GOAL,
)
from ...control_plane.runtime.public_safety import validate_public_safe_value
from ...hosts.agy.thread_activity import (
    antigravity_thread_observers,
    observe_antigravity_thread_execution_identity,
)
from ...registry import find_registry_goal
from ...thread_agent_binding import (
    ANTIGRAVITY_THREAD_HOST_SURFACES,
    CODEX_THREAD_HOST_SURFACES,
    MANAGED_RUNTIME_THREAD_HOST_SURFACES,
    host_thread_deep_link_locator,
    resolve_registry_thread_agent_binding,
    summarize_agent_binding_routes,
)
from ..effect_runtime import effect_runtime_result
from ..projects.registry_codec import decode_registry_snapshot
from .collaboration_regular_file_io import (
    DEFAULT_COLLABORATION_MAX_BYTES,
    read_regular_file_bytes,
)
from .managed_peer_sessions import (
    MANAGED_RUNTIME_HOST_SURFACE,
    managed_runtime_thread_observers,
    observe_managed_peer_sessions,
)


PEER_HOST_ROUTE_SCHEMA_VERSION = "loopx_peer_host_route_v0"
MAX_PUBLISHED_CANDIDATES = 3


def _read_route_registry(path: Path) -> dict[str, Any]:
    """A route requires a complete source, never a synthetic empty registry."""
    raw_bytes = read_regular_file_bytes(
        path.expanduser(),
        max_bytes=DEFAULT_COLLABORATION_MAX_BYTES,
        label="route registry",
    )
    registry = decode_registry_snapshot(path, raw_bytes)
    goals = registry.get("goals")
    if not isinstance(goals, list) or any(
        not isinstance(goal, dict) or not isinstance(goal.get("id"), str)
        for goal in goals
    ) or len({goal["id"] for goal in goals}) != len(goals):
        raise ValueError("invalid registry inventory")
    return registry


def _unavailable_registry(result: dict[str, Any]) -> dict[str, Any]:
    result.pop("host_observation", None)
    result.pop("withheld_candidate_count", None)
    result.update(ok=False, status="unavailable", reason="agent_inventory_unavailable",
                  unknown=True, candidate_count=None, candidates=[], selected_route=None,
                  next_action="Restore the registered source before concluding that no Agent exists.")
    return result


def _matching_bindings(
    candidates: list[dict[str, str]],
    *,
    thread_id: str | None,
    host_surface: str | None,
    link_surfaces: frozenset[str] = CODEX_THREAD_HOST_SURFACES,
) -> list[dict[str, str]]:
    return [
        item for item in candidates
        if (host_surface is None or item["host_surface"] == host_surface)
        and (thread_id is None or (
            item["thread_id"] == thread_id and item["host_surface"] in link_surfaces
        ))
    ]


def _observe_bindings(
    matching: list[dict[str, str]], visible: list[dict[str, str]],
    available_observers: Mapping[str, HostThreadObserver],
) -> tuple[list[dict[str, str]], list[HostThreadActivity | None]]:
    # Read each host once, including every accepted alternative. A publication
    # cap or an unreadable host must not turn an unknown binding into history.
    requested: dict[str, set[str]] = {}
    for candidate in matching:
        if candidate in visible:
            requested.setdefault(candidate["host_surface"], set()).add(candidate["thread_id"])
    observed: dict[str, Mapping[str, HostThreadActivity]] = {}
    failures: dict[str, str] = {}
    for surface, ids in requested.items():
        observer = available_observers.get(surface)
        if observer is None:
            failures[surface] = "host_observer_unavailable"
            continue
        try:
            observed[surface] = observer(sorted(ids))
        except Exception:  # noqa: BLE001 - host failure remains an unknown alternative.
            failures[surface] = "host_observation_failed"
    facts: list[dict[str, str]] = []
    activity: list[HostThreadActivity | None] = []
    for candidate in matching:
        surface, thread = candidate["host_surface"], candidate["thread_id"]
        item = observed.get(surface, {}).get(thread)
        activity.append(item)
        if candidate not in visible:
            reason = "route_candidate_withheld"
        elif surface in failures:
            reason = failures[surface]
        elif item is None:
            reason = HostThreadUnknownReason.THREAD_NOT_FOUND.value
        elif item.state is HostThreadState.UNKNOWN:
            assert item.reason is not None  # HostThreadActivity's constructor invariant.
            reason = item.reason.value
        else:
            facts.append({"state": item.state.value})
            continue
        facts.append({"state": "unavailable", "reason": reason})
    return facts, activity


def _resolve_thread_link_filter(
    thread_link: str | None,
) -> tuple[str | None, frozenset[str]]:
    if thread_link is None:
        return None, CODEX_THREAD_HOST_SURFACES
    locator = host_thread_deep_link_locator(thread_link)
    host_family = locator["host_family"]
    link_surfaces = (
        ANTIGRAVITY_THREAD_HOST_SURFACES
        if host_family == "antigravity"
        else MANAGED_RUNTIME_THREAD_HOST_SURFACES
        if host_family == "managed_runtime"
        else CODEX_THREAD_HOST_SURFACES
    )
    return locator["thread_id"], link_surfaces


def _archived_managed_link_match(
    archived_bindings: Sequence[dict[str, str]],
    *,
    goal_id: str,
    agent_id: str,
    thread_id: str | None,
    host_surface: str | None,
    link_surfaces: frozenset[str],
) -> dict[str, str] | None:
    if (
        thread_id is None
        or link_surfaces != MANAGED_RUNTIME_THREAD_HOST_SURFACES
        or (host_surface is not None and host_surface != MANAGED_RUNTIME_HOST_SURFACE)
    ):
        return None
    return next(
        (
            {"thread_id": row["thread_id"], "host_surface": row["host_surface"]}
            for row in archived_bindings
            if row["goal_id"] == goal_id
            and row["agent_id"] == agent_id
            and row["thread_id"] == thread_id
        ),
        None,
    )


def _confirm_selected_route_identity(
    registry_path: Path,
    *,
    goal_id: str,
    agent_id: str,
    selected: dict[str, str],
    matching: list[dict[str, str]],
    thread_id: str | None,
    host_surface: str | None,
    link_surfaces: frozenset[str],
    runtime_root: Path | str | None,
    chat_runtime_roots: Sequence[Path | str] | None,
) -> tuple[str | None, str | None, Mapping[str, dict[str, Any]]]:
    latest_registry = _read_route_registry(registry_path)
    latest_goal = find_registry_goal(latest_registry, goal_id)
    if latest_goal is None or agent_id not in registered_agent_ids_for_goal(latest_goal):
        return "not_authorized", "peer_not_registered", {}
    latest_managed = observe_managed_peer_sessions(
        goals=[latest_goal],
        registry_path=registry_path,
        registry_snapshot=latest_registry,
        runtime_root=runtime_root,
        chat_runtime_roots=chat_runtime_roots,
    )
    latest = _matching_bindings(
        summarize_agent_binding_routes(
            [latest_goal],
            agent_id=agent_id,
            managed_bindings=latest_managed.active_bindings,
        )["candidates"],
        thread_id=thread_id,
        host_surface=host_surface,
        link_surfaces=link_surfaces,
    )
    if {(item["host_surface"], item["thread_id"]) for item in latest} != {
        (item["host_surface"], item["thread_id"]) for item in matching
    }:
        return "ambiguous", "binding_identity_conflict", {}
    exact = resolve_registry_thread_agent_binding(
        registry_path=registry_path,
        registry_snapshot=latest_registry,
        host_surface=selected["host_surface"],
        thread_id=selected["thread_id"],
        runtime_root=runtime_root,
        chat_runtime_roots=chat_runtime_roots,
    )
    if exact["status"] != "bound" or (exact["goal_id"], exact["agent_id"]) != (
        goal_id,
        agent_id,
    ):
        return "ambiguous", "binding_identity_conflict", {}
    return None, None, latest_managed.runtime_details


def resolve_peer_host_route(
    registry_path: Path,
    *,
    goal_id: str,
    agent_id: str,
    thread_link: str | None = None,
    host_surface: str | None = None,
    observers: Mapping[str, HostThreadObserver] | None = None,
    runtime_root: Path | str | None = None,
    chat_runtime_roots: Sequence[Path | str] | None = None,
) -> dict[str, Any]:
    """Preview an exact same-Goal peer route, failing closed on ambiguity.

    A `resolved` route means registry/managed-runtime identity and a local host
    record agree. It does not attest that the host accepted a new message, that
    the receiver read it, or that this caller has permission to submit to that host.
    """

    result: dict[str, Any] = {
        "ok": True,
        "schema_version": PEER_HOST_ROUTE_SCHEMA_VERSION,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "status": "unavailable",
        "reason": "no_binding",
        "candidate_count": 0,
        "candidates": [],
        "selected_route": None,
        "host_delivery": "not_attempted",
        "authority": "locator_only",
    }
    try:
        registry = _read_route_registry(registry_path)
    except (OSError, ValueError, TypeError):
        return _unavailable_registry(result)
    goal = find_registry_goal(registry, goal_id)
    if goal is None or agent_id not in registered_agent_ids_for_goal(goal):
        result.update(status="not_authorized", reason="peer_not_registered")
        return result

    managed_snapshot = observe_managed_peer_sessions(
        goals=[goal],
        registry_path=registry_path,
        registry_snapshot=registry,
        runtime_root=runtime_root,
        chat_runtime_roots=chat_runtime_roots,
    )
    candidates = summarize_agent_binding_routes(
        [goal],
        agent_id=agent_id,
        managed_bindings=managed_snapshot.active_bindings,
    )["candidates"]
    visible: list[dict[str, str]] = []
    withheld = 0
    for candidate in candidates:
        try:
            validate_public_safe_value(candidate, path="peer_host_route.candidate")
        except ValueError:
            withheld += 1
        else:
            visible.append(candidate)
    result["candidate_count"] = len(candidates)
    result["candidates"] = visible[:MAX_PUBLISHED_CANDIDATES]
    if withheld:
        result["withheld_candidate_count"] = withheld

    try:
        thread_id, link_surfaces = _resolve_thread_link_filter(thread_link)
    except ValueError:
        result["reason"] = "invalid_thread_link"
        return result
    matching = _matching_bindings(
        candidates,
        thread_id=thread_id,
        host_surface=host_surface,
        link_surfaces=link_surfaces,
    )
    if thread_link is not None and not matching:
        archived_match = _archived_managed_link_match(
            managed_snapshot.archived_bindings,
            goal_id=goal_id,
            agent_id=agent_id,
            thread_id=thread_id,
            host_surface=host_surface,
            link_surfaces=link_surfaces,
        )
        if archived_match is None:
            result.update(status="not_authorized", reason="thread_not_bound_to_peer")
            return result
        matching = [archived_match]
        try:
            validate_public_safe_value(archived_match, path="peer_host_route.candidate")
        except ValueError:
            pass
        else:
            visible = [*visible, archived_match]

    if not matching:
        return result
    if len(matching) > MAX_OBSERVED_THREADS_PER_GOAL:
        result.update(status="ambiguous", reason="multiple_binding_candidates")
        return result
    if len(matching) == 1 and matching[0] not in visible:
        result["reason"] = "route_candidate_withheld"
        return result
    managed_observers = managed_runtime_thread_observers(managed_snapshot)
    available_observers = (
        {**antigravity_thread_observers(), **codex_thread_observers(), **managed_observers}
        if observers is None
        else {**managed_observers, **observers}
    )
    facts, activity = _observe_bindings(matching, visible, available_observers)
    if len(activity) == 1 and activity[0] is not None:
        result["host_observation"] = activity[0].to_payload()
    selection = effect_runtime_result("collaboration.peer_host_route.select", {"observations": facts})
    if selection["status"] != "resolved":
        result.update(status=selection["status"], reason=selection["reason"])
        return result
    index = selection["selected_index"]
    selected = matching[index]
    execution_identity = None
    if observers is None:
        if selected["host_surface"] in CODEX_THREAD_HOST_SURFACES:
            execution_identity = observe_codex_thread_execution_identity(
                selected["thread_id"]
            )
        elif selected["host_surface"] in ANTIGRAVITY_THREAD_HOST_SURFACES:
            execution_identity = observe_antigravity_thread_execution_identity(
                selected["thread_id"], activity=activity[index]
            )
    try:
        err_status, err_reason, runtime_details = _confirm_selected_route_identity(
            registry_path,
            goal_id=goal_id,
            agent_id=agent_id,
            selected=selected,
            matching=matching,
            thread_id=thread_id,
            host_surface=host_surface,
            link_surfaces=link_surfaces,
            runtime_root=runtime_root,
            chat_runtime_roots=chat_runtime_roots,
        )
    except (OSError, ValueError, TypeError):
        return _unavailable_registry(result)
    if err_status is not None:
        result.update(status=err_status, reason=err_reason)
        return result

    selected_activity = activity[index]
    assert selected_activity is not None  # The typed selector requires a readable observation.
    result["host_observation"] = selected_activity.to_payload()
    if execution_identity is not None:
        result["execution_identity"] = execution_identity
    if selected["host_surface"] == MANAGED_RUNTIME_HOST_SURFACE:
        detail = runtime_details.get(selected["thread_id"])
        if detail is not None:
            result["managed_runtime"] = dict(detail)
    result.update(status="resolved", reason=None, selected_route=selected)
    return result
