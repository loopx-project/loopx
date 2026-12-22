"""Resolve a named peer to one observed host task without granting delivery.

The thread-binding owner decides identity. A host observer can only establish
that its local record for that exact task is currently readable; sending work
and receiver adoption remain separate effects with their own receipts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ...control_plane.agents.host_thread_activity import (
        HostThreadActivity,
        HostThreadObserver,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_for_goal": ("loopx.agent_registry", "registered_agent_ids_for_goal"),
    "codex_thread_observers": ("loopx.codex_app_thread_activity", "codex_thread_observers"),
    "observe_codex_thread_execution_identity": (
        "loopx.codex_app_thread_activity",
        "observe_codex_thread_execution_identity",
    ),
    "HostThreadActivity": ("loopx.control_plane.agents.host_thread_activity", "HostThreadActivity"),
    "HostThreadObserver": ("loopx.control_plane.agents.host_thread_activity", "HostThreadObserver"),
    "HostThreadState": ("loopx.control_plane.agents.host_thread_activity", "HostThreadState"),
    "HostThreadUnknownReason": ("loopx.control_plane.agents.host_thread_activity", "HostThreadUnknownReason"),
    "MAX_OBSERVED_THREADS_PER_GOAL": (
        "loopx.control_plane.agents.host_thread_activity",
        "MAX_OBSERVED_THREADS_PER_GOAL",
    ),
    "validate_public_safe_value": ("loopx.control_plane.runtime.public_safety", "validate_public_safe_value"),
    "antigravity_thread_observers": ("loopx.hosts.agy.thread_activity", "antigravity_thread_observers"),
    "observe_antigravity_thread_execution_identity": (
        "loopx.hosts.agy.thread_activity",
        "observe_antigravity_thread_execution_identity",
    ),
    "find_registry_goal": ("loopx.registry", "find_registry_goal"),
    "ANTIGRAVITY_THREAD_HOST_SURFACES": ("loopx.thread_agent_binding", "ANTIGRAVITY_THREAD_HOST_SURFACES"),
    "CODEX_THREAD_HOST_SURFACES": ("loopx.thread_agent_binding", "CODEX_THREAD_HOST_SURFACES"),
    "MANAGED_RUNTIME_THREAD_HOST_SURFACES": (
        "loopx.thread_agent_binding",
        "MANAGED_RUNTIME_THREAD_HOST_SURFACES",
    ),
    "host_thread_deep_link_locator": ("loopx.thread_agent_binding", "host_thread_deep_link_locator"),
    "resolve_registry_thread_agent_binding": (
        "loopx.thread_agent_binding",
        "resolve_registry_thread_agent_binding",
    ),
    "summarize_agent_binding_routes": ("loopx.thread_agent_binding", "summarize_agent_binding_routes"),
    "effect_runtime_result": ("loopx.control_plane.effect_runtime", "effect_runtime_result"),
    "decode_registry_snapshot": ("loopx.control_plane.projects.registry_codec", "decode_registry_snapshot"),
    "MANAGED_RUNTIME_HOST_SURFACE": (
        "loopx.control_plane.collaboration.managed_peer_sessions",
        "MANAGED_RUNTIME_HOST_SURFACE",
    ),
    "managed_runtime_thread_observers": (
        "loopx.control_plane.collaboration.managed_peer_sessions",
        "managed_runtime_thread_observers",
    ),
    "observe_managed_peer_sessions": (
        "loopx.control_plane.collaboration.managed_peer_sessions",
        "observe_managed_peer_sessions",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


PEER_HOST_ROUTE_SCHEMA_VERSION = "loopx_peer_host_route_v0"
MAX_PUBLISHED_CANDIDATES = 3


def _read_route_registry(path: Path) -> dict[str, Any]:
    """A route requires a complete source, never a synthetic empty registry."""
    registry = _resolve("decode_registry_snapshot")(path, path.expanduser().read_bytes())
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
    link_surfaces: frozenset[str] | None = None,
) -> list[dict[str, str]]:
    resolved_surfaces = _resolve("CODEX_THREAD_HOST_SURFACES") if link_surfaces is None else link_surfaces
    return [
        item for item in candidates
        if (host_surface is None or item["host_surface"] == host_surface)
        and (thread_id is None or (
            item["thread_id"] == thread_id and item["host_surface"] in resolved_surfaces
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
    unknown_reason = _resolve("HostThreadUnknownReason")
    thread_state = _resolve("HostThreadState")
    for candidate in matching:
        surface, thread = candidate["host_surface"], candidate["thread_id"]
        item = observed.get(surface, {}).get(thread)
        activity.append(item)
        if candidate not in visible:
            reason = "route_candidate_withheld"
        elif surface in failures:
            reason = failures[surface]
        elif item is None:
            reason = unknown_reason.THREAD_NOT_FOUND.value
        elif item.state is thread_state.UNKNOWN:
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
        return None, _resolve("CODEX_THREAD_HOST_SURFACES")
    locator = _resolve("host_thread_deep_link_locator")(thread_link)
    host_family = locator["host_family"]
    link_surfaces = (
        _resolve("ANTIGRAVITY_THREAD_HOST_SURFACES")
        if host_family == "antigravity"
        else _resolve("MANAGED_RUNTIME_THREAD_HOST_SURFACES")
        if host_family == "managed_runtime"
        else _resolve("CODEX_THREAD_HOST_SURFACES")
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
        or link_surfaces != _resolve("MANAGED_RUNTIME_THREAD_HOST_SURFACES")
        or (host_surface is not None and host_surface != _resolve("MANAGED_RUNTIME_HOST_SURFACE"))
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
    latest_goal = _resolve("find_registry_goal")(latest_registry, goal_id)
    if latest_goal is None or agent_id not in _resolve("registered_agent_ids_for_goal")(latest_goal):
        return "not_authorized", "peer_not_registered", {}
    latest_managed = _resolve("observe_managed_peer_sessions")(
        goals=[latest_goal],
        registry_path=registry_path,
        registry_snapshot=latest_registry,
        runtime_root=runtime_root,
        chat_runtime_roots=chat_runtime_roots,
    )
    latest = _matching_bindings(
        _resolve("summarize_agent_binding_routes")(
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
    exact = _resolve("resolve_registry_thread_agent_binding")(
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
    goal = _resolve("find_registry_goal")(registry, goal_id)
    if goal is None or agent_id not in _resolve("registered_agent_ids_for_goal")(goal):
        result.update(status="not_authorized", reason="peer_not_registered")
        return result

    managed_snapshot = _resolve("observe_managed_peer_sessions")(
        goals=[goal],
        registry_path=registry_path,
        registry_snapshot=registry,
        runtime_root=runtime_root,
        chat_runtime_roots=chat_runtime_roots,
    )
    candidates = _resolve("summarize_agent_binding_routes")(
        [goal],
        agent_id=agent_id,
        managed_bindings=managed_snapshot.active_bindings,
    )["candidates"]
    visible: list[dict[str, str]] = []
    withheld = 0
    validate_safe = _resolve("validate_public_safe_value")
    for candidate in candidates:
        try:
            validate_safe(candidate, path="peer_host_route.candidate")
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
            validate_safe(archived_match, path="peer_host_route.candidate")
        except ValueError:
            pass
        else:
            visible = [*visible, archived_match]

    if not matching:
        return result
    if len(matching) > _resolve("MAX_OBSERVED_THREADS_PER_GOAL"):
        result.update(status="ambiguous", reason="multiple_binding_candidates")
        return result
    if len(matching) == 1 and matching[0] not in visible:
        result["reason"] = "route_candidate_withheld"
        return result
    managed_observers = _resolve("managed_runtime_thread_observers")(managed_snapshot)
    available_observers = (
        {**_resolve("antigravity_thread_observers")(), **_resolve("codex_thread_observers")(), **managed_observers}
        if observers is None
        else {**managed_observers, **observers}
    )
    facts, activity = _observe_bindings(matching, visible, available_observers)
    if len(activity) == 1 and activity[0] is not None:
        result["host_observation"] = activity[0].to_payload()
    selection = _resolve("effect_runtime_result")("collaboration.peer_host_route.select", {"observations": facts})
    if selection["status"] != "resolved":
        result.update(status=selection["status"], reason=selection["reason"])
        return result
    index = selection["selected_index"]
    selected = matching[index]
    execution_identity = None
    if observers is None:
        if selected["host_surface"] in _resolve("CODEX_THREAD_HOST_SURFACES"):
            execution_identity = _resolve("observe_codex_thread_execution_identity")(
                selected["thread_id"]
            )
        elif selected["host_surface"] in _resolve("ANTIGRAVITY_THREAD_HOST_SURFACES"):
            execution_identity = _resolve("observe_antigravity_thread_execution_identity")(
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
    if selected["host_surface"] == _resolve("MANAGED_RUNTIME_HOST_SURFACE"):
        detail = runtime_details.get(selected["thread_id"])
        if detail is not None:
            result["managed_runtime"] = dict(detail)
    result.update(status="resolved", reason=None, selected_route=selected)
    return result
