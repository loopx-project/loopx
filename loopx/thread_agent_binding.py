"""Validated, project-local bindings between host threads and agent lanes."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


def mutate_project_registry(*args: Any, **kwargs: Any) -> Any:
    from .control_plane.projects.registry_codec import (
        mutate_project_registry as _mutate_project_registry,
    )

    return _mutate_project_registry(*args, **kwargs)


def normalize_todo_claimed_by(*args: Any, **kwargs: Any) -> Any:
    from .control_plane.todos.contract import (
        normalize_todo_claimed_by as _normalize_todo_claimed_by,
    )

    return _normalize_todo_claimed_by(*args, **kwargs)


def load_registry(*args: Any, **kwargs: Any) -> Any:
    from .history import load_registry as _load_registry

    return _load_registry(*args, **kwargs)


def find_registry_goal(*args: Any, **kwargs: Any) -> Any:
    from .registry import find_registry_goal as _find_registry_goal

    return _find_registry_goal(*args, **kwargs)


def registry_goals(*args: Any, **kwargs: Any) -> Any:
    from .registry import registry_goals as _registry_goals

    return _registry_goals(*args, **kwargs)


HOST_THREAD_ID_ENV: dict[str, str] = {
    "codex-app": "CODEX_THREAD_ID",
    "codex-app-ssh": "CODEX_THREAD_ID",
    "codex-ide-plugin": "CODEX_THREAD_ID",
    "codex-cli-tui": "CODEX_THREAD_ID",
    "trae_app": "TRAECLI_THREAD_ID",
    "traex-cli": "TRAECLI_THREAD_ID",
    "antigravity-app": "ANTIGRAVITY_CONVERSATION_ID",
    "agy": "ANTIGRAVITY_CONVERSATION_ID",
    "kiro-cli": "KIRO_SESSION_ID",
}


def ambient_host_thread_id(host_surface: str) -> str | None:
    """Read the host-provided local context, never a caller's route override."""
    variable = HOST_THREAD_ID_ENV.get(host_surface)
    return (os.environ.get(variable) or None) if variable else None

THREAD_ID_MAX_LENGTH = 128
THREAD_BINDING_SCHEMA_VERSION = "loopx_thread_agent_binding_v0"
THREAD_BINDING_RESOLUTION_SCHEMA_VERSION = "loopx_thread_agent_binding_resolution_v0"
HOST_SESSION_LOCATOR_SCHEMA_VERSION = "loopx_host_session_locator_v0"
CODEX_THREAD_HOST_SURFACES = frozenset(
    {
        "codex-app",
        "codex-app-ssh",
        "codex-ide-plugin",
        "codex-cli-tui",
    }
)
ANTIGRAVITY_THREAD_HOST_SURFACES = frozenset({"agy", "antigravity-app"})
MANAGED_RUNTIME_THREAD_HOST_SURFACES = frozenset({"managed_runtime"})
_CODEX_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

AGENT_BINDING_ROUTE_SCHEMA_VERSION = "loopx_agent_binding_route_v0"
ROUTE_SINGLE_CANDIDATE = "single_candidate"
ROUTE_MULTIPLE_CANDIDATES = "multiple_candidates"
ROUTE_NO_CANDIDATE = "no_candidate"


class ThreadBindingRequestError(ValueError):
    """The caller supplied an invalid host-thread identity."""


class AgentNotRegisteredError(ValueError):
    error_kind = "agent_not_registered"


@dataclass(frozen=True)
class _RegistryThreadBindingRequest:
    host_surface: str | None
    thread_id: str
    session_locator: dict[str, str] | None
    candidate_surfaces: tuple[str, ...]


def normalize_thread_id(value: Any) -> str | None:
    """Return a bounded opaque host token, or None for an omitted token."""

    if value is None:
        return None
    token = str(value).strip()
    if not token:
        return None
    if len(token) > THREAD_ID_MAX_LENGTH:
        raise ValueError(f"thread_id must be at most {THREAD_ID_MAX_LENGTH} characters")
    if any(char.isspace() or ord(char) < 32 for char in token):
        raise ValueError(
            "thread_id must be a public-safe opaque token without whitespace"
        )
    if any(char in token for char in ("/", "\\", '"', "'")):
        raise ValueError("thread_id must not contain path or quoting characters")
    return token


def codex_thread_deep_link_locator(value: Any) -> dict[str, str]:
    """Parse one canonical Codex task link without treating it as authority."""

    raw_link = str(value or "").strip()
    try:
        parsed = urlsplit(raw_link)
    except ValueError as exc:
        raise ValueError("thread_link must be a canonical Codex task deep link") from exc
    if (
        parsed.scheme.lower() != "codex"
        or parsed.netloc.lower() != "threads"
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("thread_link must use codex://threads/<thread-id>")
    path_parts = parsed.path.split("/")
    if len(path_parts) != 2 or path_parts[0] or not path_parts[1] or "%" in path_parts[1]:
        raise ValueError("thread_link must address exactly one Codex thread")
    if path_parts[1].lower() == "new":
        raise ValueError("thread_link must address an existing Codex thread")
    thread_id = normalize_thread_id(path_parts[1])
    if thread_id is None or _CODEX_THREAD_ID_RE.fullmatch(thread_id) is None:
        raise ValueError("thread_link must include a Codex thread id")
    return {
        "schema_version": HOST_SESSION_LOCATOR_SCHEMA_VERSION,
        "kind": "codex_deep_link",
        "status": "parsed",
        "host_family": "codex",
        "thread_id": thread_id,
        "deep_link": f"codex://threads/{thread_id}",
        "context_scope_ref": f"host-session:codex:{thread_id}",
        "authority": "locator_only",
    }


def antigravity_conversation_deep_link_locator(value: Any) -> dict[str, str]:
    """Parse one canonical Antigravity conversation deep link without treating it as authority."""

    raw_link = str(value or "").strip()
    try:
        parsed = urlsplit(raw_link)
    except ValueError as exc:
        raise ValueError(
            "thread_link must be a canonical Antigravity conversation deep link"
        ) from exc
    if (
        parsed.scheme.lower() != "conversation"
        or not parsed.netloc
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
        or "%" in parsed.netloc
    ):
        raise ValueError("thread_link must use conversation://<conversation-id>")
    if parsed.netloc.lower() == "new":
        raise ValueError("thread_link must address an existing Antigravity conversation")
    thread_id = normalize_thread_id(parsed.netloc)
    if thread_id is None or _CODEX_THREAD_ID_RE.fullmatch(thread_id) is None:
        raise ValueError("thread_link must include an Antigravity conversation id")
    return {
        "schema_version": HOST_SESSION_LOCATOR_SCHEMA_VERSION,
        "kind": "antigravity_deep_link",
        "status": "parsed",
        "host_family": "antigravity",
        "thread_id": thread_id,
        "deep_link": f"conversation://{thread_id}",
        "context_scope_ref": f"host-session:antigravity:{thread_id}",
        "authority": "locator_only",
    }


def managed_runtime_session_deep_link_locator(value: Any) -> dict[str, str]:
    """Parse one canonical LoopX managed-runtime session deep link without granting authority."""

    raw_link = str(value or "").strip()
    try:
        parsed = urlsplit(raw_link)
    except ValueError as exc:
        raise ValueError(
            "thread_link must be a canonical LoopX managed session deep link"
        ) from exc
    if (
        parsed.scheme.lower() != "loopx"
        or parsed.netloc.lower() != "sessions"
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("thread_link must use loopx://sessions/<session-id>")
    path_parts = parsed.path.split("/")
    if len(path_parts) != 2 or path_parts[0] or not path_parts[1] or "%" in path_parts[1]:
        raise ValueError("thread_link must address exactly one LoopX managed session")
    if path_parts[1].lower() == "new":
        raise ValueError("thread_link must address an existing LoopX managed session")
    thread_id = normalize_thread_id(path_parts[1])
    if thread_id is None or _CODEX_THREAD_ID_RE.fullmatch(thread_id) is None:
        raise ValueError("thread_link must include a LoopX managed session id")
    return {
        "schema_version": HOST_SESSION_LOCATOR_SCHEMA_VERSION,
        "kind": "managed_runtime_deep_link",
        "status": "parsed",
        "host_family": "managed_runtime",
        "thread_id": thread_id,
        "deep_link": f"loopx://sessions/{thread_id}",
        "context_scope_ref": f"host-session:managed_runtime:{thread_id}",
        "authority": "locator_only",
    }


def host_thread_deep_link_locator(value: Any) -> dict[str, str]:
    """Parse one canonical Codex, Antigravity, or LoopX managed session deep link without granting authority."""

    raw_link = str(value or "").strip()
    lowered = raw_link.lower()
    if lowered.startswith("conversation://"):
        return antigravity_conversation_deep_link_locator(raw_link)
    if lowered.startswith("loopx://"):
        return managed_runtime_session_deep_link_locator(raw_link)
    return codex_thread_deep_link_locator(raw_link)


def _normalized_host_surface(value: Any) -> str:
    surface = str(value or "").strip()
    if not surface:
        raise ValueError("host_surface is required for a thread binding")
    if len(surface) > 64 or any(char.isspace() for char in surface):
        raise ValueError("host_surface must be a compact public-safe token")
    return surface


def _bindings_for_goal(goal: dict[str, Any]) -> list[dict[str, str]]:
    coordination = goal.get("coordination")
    if not isinstance(coordination, dict):
        return []
    raw = coordination.get("thread_agent_bindings")
    if not isinstance(raw, list):
        return []
    result: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            thread_id = normalize_thread_id(item.get("thread_id"))
            host_surface = _normalized_host_surface(item.get("host_surface"))
            agent_id = normalize_todo_claimed_by(item.get("agent_id"))
        except ValueError:
            continue
        if thread_id and agent_id:
            result.append(
                {
                    "thread_id": thread_id,
                    "host_surface": host_surface,
                    "agent_id": agent_id,
                }
            )
    return result


def goal_thread_bindings(goal: dict[str, Any]) -> list[dict[str, str]]:
    """Every thread binding the owner accepts on one Goal, in registry order."""

    return _bindings_for_goal(goal)


def list_attached_session_bindings(goals: Iterable[Any]) -> list[dict[str, Any]]:
    """Read-only listing of every external-session binding, one row per binding.

    Each row names the host surface, the host's session id, the Goal (id and
    title) and the registered Agent. Nothing here selects a route, opens a
    session or changes the registry.
    """

    rows: list[dict[str, Any]] = []
    for goal in goals:
        if not isinstance(goal, dict) or not goal.get("id"):
            continue
        title = goal.get("display_name") or goal.get("title") or goal.get("name")
        for binding in _bindings_for_goal(goal):
            rows.append(
                {
                    "host_surface": binding["host_surface"],
                    "session_id": binding["thread_id"],
                    "goal_id": str(goal["id"]),
                    "goal_title": str(title) if title else None,
                    "agent_id": binding["agent_id"],
                }
            )
    return rows


def resolve_thread_agent_binding(
    goal: dict[str, Any] | None,
    *,
    host_surface: str,
    thread_id: str | None,
    exact_surface: bool = False,
) -> dict[str, Any]:
    """Resolve a thread binding without guessing from registry order."""

    normalized_thread_id = normalize_thread_id(thread_id)
    normalized_surface = _normalized_host_surface(host_surface)
    base: dict[str, Any] = {
        "schema_version": THREAD_BINDING_SCHEMA_VERSION,
        "host_surface": normalized_surface,
        "thread_id": normalized_thread_id,
        "status": "unavailable" if not normalized_thread_id else "missing",
        "agent_id": None,
        "matches": [],
    }
    if not normalized_thread_id:
        return base
    allowed_surfaces = (
        ANTIGRAVITY_THREAD_HOST_SURFACES
        if not exact_surface and normalized_surface in ANTIGRAVITY_THREAD_HOST_SURFACES
        else frozenset({normalized_surface})
    )
    matches = [
        item
        for item in _bindings_for_goal(goal or {})
        if item["host_surface"] in allowed_surfaces
        and item["thread_id"] == normalized_thread_id
    ]
    base["matches"] = matches
    agent_ids = sorted({item["agent_id"] for item in matches})
    if len(agent_ids) == 1:
        base["status"] = "bound"
        base["agent_id"] = agent_ids[0]
    elif len(agent_ids) > 1:
        base["status"] = "conflict"
        base["reason"] = "one thread is bound to multiple agent lanes"
    return base


def collect_accepted_bindings(
    goals: Iterable[Any],
    *,
    managed_bindings: Iterable[Mapping[str, Any]] | None = None,
) -> list[dict[str, str]]:
    """Return every thread binding the owner accepts, deduplicated, first seen first.

    `_bindings_for_goal` normalises project-registry host bindings; optional
    `managed_bindings` merges Core `managed_runtime` sessions already classified
    by the TypeScript peer-route owner for the supplied Goals.
    """

    goal_list = [raw_goal for raw_goal in goals if isinstance(raw_goal, dict)]
    goal_ids = {
        str(raw_goal["id"]).strip()
        for raw_goal in goal_list
        if isinstance(raw_goal.get("id"), str) and str(raw_goal["id"]).strip()
    }
    accepted: list[dict[str, str]] = []
    for raw_goal in goal_list:
        for binding in _bindings_for_goal(raw_goal):
            candidate = {
                "thread_id": binding["thread_id"],
                "host_surface": binding["host_surface"],
                "agent_id": binding["agent_id"],
            }
            if candidate not in accepted:
                accepted.append(candidate)
    if managed_bindings is not None:
        for item in managed_bindings:
            if not isinstance(item, Mapping):
                continue
            item_goal_id = str(item.get("goal_id") or "").strip()
            if goal_ids and item_goal_id and item_goal_id not in goal_ids:
                continue
            try:
                thread_id = normalize_thread_id(item.get("thread_id"))
                host_surface = _normalized_host_surface(item.get("host_surface"))
                bound_agent = normalize_todo_claimed_by(item.get("agent_id"))
            except ValueError:
                continue
            if thread_id and bound_agent:
                candidate = {
                    "thread_id": thread_id,
                    "host_surface": host_surface,
                    "agent_id": bound_agent,
                }
                if candidate not in accepted:
                    accepted.append(candidate)
    return accepted


def summarize_agent_binding_routes(
    goals: Iterable[Any],
    *,
    agent_id: Any,
    managed_bindings: Iterable[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Classify which published bindings address one Agent, keeping full identity.

    This is the reverse of `resolve_thread_agent_binding`: that resolver answers
    "which Agent does this exact link belong to", while a coordinator holding a
    peer name and no link needs to know how many addresses the bindings on record
    offer for that peer. The vocabulary says only what this walk can prove. The
    bindings were read from the goals supplied, so `scope` records that; a
    `single_candidate` result is not a project-level uniqueness claim, and
    `address_shared` reports the one cross-identity fact that *is* visible here —
    the same host thread also addresses a different Agent, which the forward
    resolver would answer `conflict`.

    Nothing selects a route, opens a session or transfers claim, lease or
    capability. Candidates keep their full accepted identity because this is the
    internal view: the projection that publishes them owns visibility and size.
    """

    wanted = normalize_todo_claimed_by(agent_id)
    accepted = collect_accepted_bindings(goals, managed_bindings=managed_bindings)
    candidates = [
        {"thread_id": item["thread_id"], "host_surface": item["host_surface"]}
        for item in accepted
        if wanted and item["agent_id"] == wanted
    ]
    other_addresses = {
        (item["host_surface"], item["thread_id"])
        for item in accepted
        if item["agent_id"] != wanted
    }
    address_shared = any(
        (item["host_surface"], item["thread_id"]) in other_addresses
        for item in candidates
    )
    if not candidates:
        outcome = ROUTE_NO_CANDIDATE
    elif len(candidates) == 1:
        outcome = ROUTE_SINGLE_CANDIDATE
    else:
        outcome = ROUTE_MULTIPLE_CANDIDATES
    provenance = (
        "run_history.goals[].coordination.thread_agent_bindings"
        if managed_bindings is None
        else "run_history.goals[].coordination.thread_agent_bindings+chat.sessions.managed_runtime"
    )
    return {
        "schema_version": AGENT_BINDING_ROUTE_SCHEMA_VERSION,
        "agent_id": wanted or "",
        "outcome": outcome,
        "address_shared": address_shared,
        "candidate_count": len(candidates),
        "candidates": candidates,
        "scope": "goals_supplied",
        "provenance": provenance,
    }


def _registry_thread_binding_request(
    *,
    host_surface: str | None,
    thread_id: str | None,
    thread_link: str | None,
) -> _RegistryThreadBindingRequest:
    if bool(thread_id) == bool(thread_link):
        raise ValueError("provide exactly one thread reference")
    normalized_surface = (
        _normalized_host_surface(host_surface)
        if host_surface is not None
        else None
    )
    session_locator = None
    normalized_thread_id: str | None
    if thread_link:
        session_locator = host_thread_deep_link_locator(thread_link)
        host_family = session_locator["host_family"]
        link_surfaces = (
            ANTIGRAVITY_THREAD_HOST_SURFACES
            if host_family == "antigravity"
            else MANAGED_RUNTIME_THREAD_HOST_SURFACES
            if host_family == "managed_runtime"
            else CODEX_THREAD_HOST_SURFACES
        )
        if normalized_surface is not None and normalized_surface not in link_surfaces:
            if host_family == "antigravity":
                raise ValueError(
                    "Antigravity conversation deep links require an Antigravity host surface"
                )
            if host_family == "managed_runtime":
                raise ValueError(
                    "LoopX managed session deep links require the managed_runtime host surface"
                )
            raise ValueError("Codex task deep links require a Codex host surface")
        normalized_thread_id = session_locator["thread_id"]
    else:
        if normalized_surface is None:
            raise ValueError("host_surface is required for a thread id")
        normalized_thread_id = normalize_thread_id(thread_id)
    if normalized_thread_id is None:
        raise ValueError("thread_id is required")
    candidate_surfaces = (
        tuple(sorted(ANTIGRAVITY_THREAD_HOST_SURFACES))
        if normalized_surface in ANTIGRAVITY_THREAD_HOST_SURFACES
        else (normalized_surface,)
        if normalized_surface is not None
        else tuple(
            sorted(
                ANTIGRAVITY_THREAD_HOST_SURFACES
                if session_locator is not None
                and session_locator["host_family"] == "antigravity"
                else MANAGED_RUNTIME_THREAD_HOST_SURFACES
                if session_locator is not None
                and session_locator["host_family"] == "managed_runtime"
                else CODEX_THREAD_HOST_SURFACES
            )
        )
    )
    return _RegistryThreadBindingRequest(
        host_surface=normalized_surface,
        thread_id=normalized_thread_id,
        session_locator=session_locator,
        candidate_surfaces=candidate_surfaces,
    )


def _goal_registry_binding_matches(
    goal: dict[str, Any],
    *,
    thread_id: str,
    candidate_surfaces: tuple[str, ...],
) -> list[dict[str, str]]:
    raw_goal_id = goal.get("id")
    if (
        not isinstance(raw_goal_id, str)
        or not raw_goal_id
        or raw_goal_id.strip() != raw_goal_id
    ):
        return []
    matches: list[dict[str, str]] = []
    for candidate_surface in candidate_surfaces:
        binding = resolve_thread_agent_binding(
            goal,
            host_surface=candidate_surface,
            thread_id=thread_id,
            exact_surface=True,
        )
        if binding["status"] == "conflict":
            agent_ids = [item["agent_id"] for item in binding["matches"]]
        elif binding["status"] == "bound":
            agent_ids = [binding["agent_id"]]
        else:
            agent_ids = []
        matches.extend(
            {
                "goal_id": raw_goal_id,
                "agent_id": agent_id,
                "host_surface": candidate_surface,
            }
            for agent_id in agent_ids
        )
    return matches


def _registry_binding_resolution(
    request: _RegistryThreadBindingRequest,
    raw_matches: list[dict[str, str]],
) -> dict[str, Any]:
    unique_matches = sorted(
        {
            (item["goal_id"], item["agent_id"], item["host_surface"])
            for item in raw_matches
        }
    )
    matches = [
        {
            "goal_id": goal_id,
            "agent_id": agent_id,
            **(
                {"host_surface": matched_surface}
                if request.session_locator is not None
                else {}
            ),
        }
        for goal_id, agent_id, matched_surface in unique_matches
    ]
    identities = sorted({(item["goal_id"], item["agent_id"]) for item in matches})
    result: dict[str, Any] = {
        "ok": True,
        "schema_version": THREAD_BINDING_RESOLUTION_SCHEMA_VERSION,
        "host_surface": request.host_surface,
        "thread_id": request.thread_id,
        "status": "missing",
        "goal_id": None,
        "agent_id": None,
        "matches": matches,
    }
    if request.session_locator is not None:
        result["session_locator"] = request.session_locator
        result["host_family"] = request.session_locator["host_family"]
    if len(identities) == 1:
        goal_id, agent_id = identities[0]
        result.update(
            {
                "status": "bound",
                "goal_id": goal_id,
                "agent_id": agent_id,
            }
        )
        if request.session_locator is not None:
            result["matched_host_surfaces"] = sorted(
                item["host_surface"]
                for item in matches
                if item["goal_id"] == goal_id and item["agent_id"] == agent_id
            )
    elif len(identities) > 1:
        result.update(
            {
                "ok": False,
                "status": "ambiguous",
                "error_kind": "thread_agent_binding_ambiguous",
                "error": "host thread is bound to more than one Goal or Agent",
            }
        )
    return result


def resolve_registry_thread_agent_binding(
    *,
    registry_path: Path,
    registry_snapshot: dict[str, Any] | None = None,
    host_surface: str | None = None,
    thread_id: str | None = None,
    thread_link: str | None = None,
    runtime_root: Path | str | None = None,
    chat_runtime_roots: Sequence[Path | str] | None = None,
) -> dict[str, Any]:
    """Resolve one exact host thread across every Goal in a project registry."""

    try:
        request = _registry_thread_binding_request(
            host_surface=host_surface,
            thread_id=thread_id,
            thread_link=thread_link,
        )
    except ValueError as exc:
        raise ThreadBindingRequestError("thread binding request is invalid") from exc
    payload = load_registry(registry_path) if registry_snapshot is None else registry_snapshot
    goals = list(registry_goals(payload))
    raw_matches = [
        match
        for goal in goals
        for match in _goal_registry_binding_matches(
            goal,
            thread_id=request.thread_id,
            candidate_surfaces=request.candidate_surfaces,
        )
    ]
    if "managed_runtime" in request.candidate_surfaces:
        from .control_plane.collaboration.managed_peer_sessions import (
            observe_managed_peer_sessions,
        )

        managed = observe_managed_peer_sessions(
            goals=goals,
            registry_path=registry_path,
            registry_snapshot=payload,
            runtime_root=runtime_root,
            chat_runtime_roots=chat_runtime_roots,
        )
        for row in managed.active_bindings:
            if row["thread_id"] == request.thread_id:
                raw_matches.append(
                    {
                        "goal_id": row["goal_id"],
                        "agent_id": row["agent_id"],
                        "host_surface": row["host_surface"],
                    }
                )
    return _registry_binding_resolution(request, raw_matches)


def _merge_thread_binding_entries(
    current: list[dict[str, str]], entry: dict[str, str]
) -> list[dict[str, str]]:
    merged = [
        item
        for item in current
        if not (
            item["thread_id"] == entry["thread_id"]
            and item["host_surface"] == entry["host_surface"]
        )
    ]
    merged.append(entry)
    merged.sort(
        key=lambda item: (item["host_surface"], item["thread_id"], item["agent_id"])
    )
    return merged


def _binding_context(
    payload: dict[str, Any],
    *,
    goal_id: str,
    host_surface: str,
    thread_id: str,
    agent_id: str,
    exact_surface: bool = False,
) -> tuple[dict[str, Any], list[dict[str, str]], dict[str, Any]]:
    goal = find_registry_goal(payload, goal_id)
    if goal is None:
        raise ValueError(f"goal_id not found in registry: {goal_id}")
    coordination = goal.get("coordination")
    coordination = coordination if isinstance(coordination, dict) else {}
    registered = coordination.get("registered_agents")
    registered_ids = {
        normalize_todo_claimed_by(item)
        for item in (registered if isinstance(registered, list) else [])
    }
    if agent_id not in registered_ids:
        raise AgentNotRegisteredError(
            f"agent_id={agent_id!r} is not registered for goal {goal_id!r}"
        )
    current = _bindings_for_goal(goal)
    existing = resolve_thread_agent_binding(
        goal,
        host_surface=host_surface,
        thread_id=thread_id,
        exact_surface=exact_surface,
    )
    return goal, current, existing


def _prepare_binding(
    payload: dict[str, Any],
    *,
    goal_id: str,
    host_surface: str,
    thread_id: str,
    agent_id: str,
    execute: bool,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, str]]]:
    goal, current, existing = _binding_context(
        payload,
        goal_id=goal_id,
        host_surface=host_surface,
        thread_id=thread_id,
        agent_id=agent_id,
    )
    if existing["status"] == "conflict":
        return (
            {
                "ok": False,
                "changed": False,
                "written": False,
                "error_kind": "thread_agent_binding_conflict",
                "binding": existing,
            },
            goal,
            current,
        )
    if existing["status"] == "bound" and existing["agent_id"] != agent_id:
        return (
            {
                "ok": False,
                "changed": False,
                "written": False,
                "error_kind": "thread_agent_binding_conflict",
                "error": "thread is already bound to a different agent; explicit unbind is required",
                "binding": existing,
            },
            goal,
            current,
        )

    entry = {"thread_id": thread_id, "host_surface": host_surface, "agent_id": agent_id}
    merged = _merge_thread_binding_entries(current, entry)
    result: dict[str, Any] = {
        "ok": True,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "registry": "",
        "thread_id": thread_id,
        "host_surface": host_surface,
        "agent_id": agent_id,
        "changed": merged != current,
        "written": False,
        "binding": {
            "schema_version": THREAD_BINDING_SCHEMA_VERSION,
            **entry,
            "status": "bound",
        },
    }
    return result, goal, merged


def _prepare_unbinding(
    payload: dict[str, Any],
    *,
    goal_id: str,
    host_surface: str,
    thread_id: str,
    agent_id: str,
    execute: bool,
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, str]]]:
    goal, current, existing = _binding_context(
        payload,
        goal_id=goal_id,
        host_surface=host_surface,
        thread_id=thread_id,
        agent_id=agent_id,
        exact_surface=True,
    )
    result: dict[str, Any] = {
        "ok": True,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "registry": "",
        "thread_id": thread_id,
        "host_surface": host_surface,
        "agent_id": agent_id,
        "changed": False,
        "written": False,
        "binding": {
            "schema_version": THREAD_BINDING_SCHEMA_VERSION,
            "thread_id": thread_id,
            "host_surface": host_surface,
            "agent_id": None,
            "status": "missing",
        },
    }
    if existing["status"] == "conflict":
        result.update(
            {
                "ok": False,
                "error_kind": "thread_agent_binding_conflict",
                "binding": existing,
            }
        )
        return result, goal, current
    if existing["status"] == "missing":
        return result, goal, current
    if existing["agent_id"] != agent_id:
        result.update(
            {
                "ok": False,
                "error_kind": "thread_agent_binding_agent_mismatch",
                "error": (
                    "thread binding does not match expected agent: "
                    f"{existing['agent_id']} != {agent_id}"
                ),
                "binding": existing,
            }
        )
        return result, goal, current

    remaining = [
        item
        for item in current
        if not (
            item["thread_id"] == thread_id
            and item["host_surface"] == host_surface
        )
    ]
    result["changed"] = remaining != current
    return result, goal, remaining


def bind_thread_agent_in_registry(
    *,
    registry_path: Path,
    goal_id: str,
    host_surface: str,
    thread_id: str,
    agent_id: str,
    execute: bool,
) -> dict[str, Any]:
    """Preview or atomically bind an already registered agent to a host thread."""

    normalized_thread_id = normalize_thread_id(thread_id)
    if normalized_thread_id is None:
        raise ValueError("thread_id is required")
    normalized_surface = _normalized_host_surface(host_surface)
    normalized_agent = normalize_todo_claimed_by(agent_id)
    if not normalized_agent:
        raise ValueError("agent_id must be a public-safe registered agent id")

    if execute:
        def reduce(latest: dict[str, Any]) -> dict[str, Any]:
            result, latest_goal, merged = _prepare_binding(
                latest,
                goal_id=goal_id,
                host_surface=normalized_surface,
                thread_id=normalized_thread_id,
                agent_id=normalized_agent,
                execute=True,
            )
            result["registry"] = str(registry_path)
            if not result["ok"] or not result["changed"]:
                return result
            coordination = latest_goal.get("coordination")
            coordination = coordination if isinstance(coordination, dict) else {}
            coordination["thread_agent_bindings"] = merged
            latest_goal["coordination"] = coordination
            result["written"] = True
            return result

        return mutate_project_registry(
            registry_path,
            agent_id=normalized_agent,
            operation="bind_agent_thread",
            reducer=reduce,
        )

    payload = load_registry(registry_path)
    result, _goal, _merged = _prepare_binding(
        payload,
        goal_id=goal_id,
        host_surface=normalized_surface,
        thread_id=normalized_thread_id,
        agent_id=normalized_agent,
        execute=False,
    )
    result["registry"] = str(registry_path)
    return result


def unbind_thread_agent_in_registry(
    *,
    registry_path: Path,
    goal_id: str,
    host_surface: str,
    thread_id: str,
    agent_id: str,
    execute: bool,
) -> dict[str, Any]:
    """Preview or atomically remove one exact thread-to-agent binding."""

    normalized_thread_id = normalize_thread_id(thread_id)
    if normalized_thread_id is None:
        raise ValueError("thread_id is required")
    normalized_surface = _normalized_host_surface(host_surface)
    normalized_agent = normalize_todo_claimed_by(agent_id)
    if not normalized_agent:
        raise ValueError("agent_id must be a public-safe registered agent id")

    if execute:
        def reduce(latest: dict[str, Any]) -> dict[str, Any]:
            result, latest_goal, remaining = _prepare_unbinding(
                latest,
                goal_id=goal_id,
                host_surface=normalized_surface,
                thread_id=normalized_thread_id,
                agent_id=normalized_agent,
                execute=True,
            )
            result["registry"] = str(registry_path)
            if not result["ok"] or not result["changed"]:
                return result
            coordination = latest_goal.get("coordination")
            coordination = coordination if isinstance(coordination, dict) else {}
            coordination["thread_agent_bindings"] = remaining
            latest_goal["coordination"] = coordination
            result["written"] = True
            return result

        return mutate_project_registry(
            registry_path,
            agent_id=normalized_agent,
            operation="unbind_agent_thread",
            reducer=reduce,
        )

    payload = load_registry(registry_path)
    result, _goal, _remaining = _prepare_unbinding(
        payload,
        goal_id=goal_id,
        host_surface=normalized_surface,
        thread_id=normalized_thread_id,
        agent_id=normalized_agent,
        execute=False,
    )
    result["registry"] = str(registry_path)
    return result
