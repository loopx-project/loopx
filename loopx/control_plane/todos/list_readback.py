"""Fresh Todo readback; transport and presentation, not lifecycle mutation.

The compatibility facade re-exports this exact function. Decision consumers
read the full provider snapshot; filtering and limits remain explicit views.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Literal, NoReturn

from ..hook_runtime.request_scope import (
    current_hook_registry_snapshots,
    load_scoped_registry,
)
from ..projects.registry_codec import load_registry
from ..runtime.runtime_projection_route import resolve_goal_source_runtime_route
from ..goals.state_resolution import resolve_goal_state
from .contract import normalize_todo_claimed_by, normalize_todo_id, normalize_todo_status
from .resume_condition import TodoResumeRolloutEvents




def resolve_todo_read_source(
    *, registry_path: Path, goal_id: str, runtime_root_arg: str | None = None,
    project: Path | None = None, state_file: Path | None = None,
) -> tuple[dict[str, Any], Path | None, Path, Path, Path]:
    """Resolve the Python-owned registry and source paths before native reads."""
    scoped_snapshots = current_hook_registry_snapshots()
    source_snapshots: dict[Path, bytes | None] | None = (
        None if scoped_snapshots is not None else {}
    )
    registry = (
        load_scoped_registry(registry_path, loader=load_registry)
        if scoped_snapshots is not None
        else load_registry(registry_path, source_snapshots=source_snapshots)
    )
    route = resolve_goal_source_runtime_route(
        registry_path=registry_path, goal_id=goal_id,
        runtime_root_override=runtime_root_arg, registry=registry,
        source_snapshots=source_snapshots,
    )
    source_registry = Path(route["source_registry"])
    if route["routed_to_source_registry"]:
        registry = (
            load_scoped_registry(source_registry, loader=load_registry)
            if scoped_snapshots is not None
            else load_registry(source_registry, source_snapshots=source_snapshots)
        )
    goal, resolved_project, resolved_state_file = resolve_goal_state(
        registry=registry,
        goal_id=goal_id,
        project_override=project,
        state_file_override=state_file,
    )
    if goal is None:
        raise ValueError(f"goal {goal_id!r} is not present in the registry")

    runtime_root = Path(route["source_runtime_root"])
    return goal, resolved_project, resolved_state_file, runtime_root, source_registry


def raise_todo_read_unavailable(failure: dict[str, Any], *, goal_id: str) -> NoReturn:
    from ..coordination.local_authority import CanonicalAuthorityRequired, LocalCoordinationAuthorityUnavailable

    code = str(failure.get("reason_code") or "local_authority_todo_list_unavailable")
    if code == "canonical_authority_required":
        raise CanonicalAuthorityRequired(goal_id=goal_id, operation="todo_read", payload=failure)
    payload = {"source_authority": "unknown_fail_closed"} if code == "local_authority_mode_read_failed" else failure
    raise LocalCoordinationAuthorityUnavailable(str(failure.get("reason") or "canonical Todo authority is unavailable"),
        code=code, payload=payload)


def list_goal_todos(
    *,
    registry_path: Path,
    goal_id: str,
    role: str | None = None,
    status: str | None = None,
    todo_id: str | None = None,
    agent_id: str | None = None,
    project: Path | None = None,
    state_file: Path | None = None,
    runtime_root_arg: str | None = None,
    limit: int | None = None,
    thin: bool = False,
    full_text: bool = False,
    summary: bool = False,
    include_archived: bool = False,
    read_scope: Literal["active", "completed_history"] = "active",
    json_references: bool = False,
    include_acceptance: bool = True,
    include_rollout_events: bool = True,
    execution_holds: set[str] | None = None,
    continuation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not isinstance(include_acceptance, bool):
        raise ValueError("Todo include_acceptance must be a boolean")
    if not isinstance(include_rollout_events, bool):
        raise ValueError("Todo include_rollout_events must be a boolean")
    if full_text and (thin or json_references or summary):
        raise ValueError("Full Todo body reads cannot use compact presentation")
    if read_scope not in {"active", "completed_history"}:
        raise ValueError("Todo read_scope must be active or completed_history")
    if read_scope == "completed_history" and (role != "agent" or status != "done"):
        raise ValueError("Completed history requires role=agent and status=done")
    normalized_todo_id = normalize_todo_id(todo_id) if todo_id else None
    if todo_id and not normalized_todo_id:
        raise ValueError("todo_id must use the public token shape todo_<letters-digits-underscore-hyphen>")
    if normalized_todo_id and thin:
        raise ValueError("Exact Todo reads return full requirements; remove --thin or omit --todo-id for a bounded list")
    if summary and thin:
        raise ValueError("todo list accepts either --summary or --thin")
    if normalized_todo_id and summary:
        raise ValueError("Exact Todo reads return full requirements; remove --summary or omit --todo-id for a queue overview")
    normalized_agent_id = normalize_todo_claimed_by(agent_id) if agent_id else None
    if agent_id and not normalized_agent_id:
        raise ValueError("agent_id must be a public-safe agent token such as codex-main-control")
    if limit is not None and limit < 1:
        raise ValueError("todo list --limit must be at least 1")
    goal, resolved_project, resolved_state_file, runtime_root, source_registry = resolve_todo_read_source(
        registry_path=registry_path, goal_id=goal_id, runtime_root_arg=runtime_root_arg,
        project=project, state_file=state_file,
    )
    rollout_events = (
        TodoResumeRolloutEvents([], runtime_root=runtime_root, goal_id=goal_id)
        if include_rollout_events
        else None
    )

    from .goal_todo_projection import project_todo_read
    from ..runtime.time import now_utc

    now = now_utc()
    params: dict[str, Any] = {"kind": "query",
        "source": {"runtime_root": str(runtime_root.expanduser().resolve(strict=False)), "goal_id": goal_id},
        "rollout_events": list(rollout_events) if rollout_events is not None else [],
        **({"rollout_event_source": rollout_events.source} if rollout_events is not None else {}),
        "observed_at": now.timestamp(), "evaluated_at": now.isoformat(),
        "query": {"goal_id": goal_id, "role": role, "status": normalize_todo_status(status),
            "todo_id": normalized_todo_id, "agent_id": normalized_agent_id, "limit": limit,
            "read_scope": read_scope, "json_references": json_references, "thin": thin,
            **({"full_text": True} if full_text else {}),
            **({"include_archived": True} if include_archived else {}),
            "state_file": str(resolved_state_file), "project": str(resolved_project) if resolved_project else None}}
    if summary:
        params["query"]["summary"] = True
    if not include_acceptance:
        params["query"]["include_acceptance"] = False
    if execution_holds is not None:
        params["include_execution_holds"] = True
    if continuation is not None:
        params["continuation"] = continuation
    result = project_todo_read(params)
    if "payload" not in result:
        raise_todo_read_unavailable(result["canonical"], goal_id=goal_id)
    payload: dict[str, Any] = result["payload"]
    if full_text and payload.get("full_text") is not True:
        raise ValueError("Complete Todo body delivery is unsupported by this runtime")
    if include_acceptance and "canonical_acceptance" in result:
        from .goal_todo_projection import observe_todo_acceptance
        payload = observe_todo_acceptance(payload, result["canonical_acceptance"],
            registry_path=source_registry, goal_id=goal_id)
    item = payload.get("todo")
    if normalized_todo_id and isinstance(item, dict) and item.get("role") == "agent":
        from ..work_items.replan_context_codec import read_todo_stride_meta_goal

        instance = goal.get("goal_instance_id")
        try:
            meta_goal = read_todo_stride_meta_goal(
                runtime_root=runtime_root, goal_id=goal_id, todo_id=normalized_todo_id,
                agent_id=normalized_agent_id, include_evidence=True,
                goal_ref={"goal_id": goal_id, "goal_instance_id": instance} if instance else None,
            )
        except (ValueError, OSError, RuntimeError):
            meta_goal = {"unavailable": True}
        if meta_goal is not None:
            payload["todo"] = {**item, "stride_meta_goal": meta_goal}
    if execution_holds is not None:
        holds = result.get("execution_holds")
        if not isinstance(holds, list) or not all(isinstance(t, str) and t for t in holds):
            raise ValueError("canonical Todo execution holds unavailable")
        execution_holds.update(holds)
    return payload
