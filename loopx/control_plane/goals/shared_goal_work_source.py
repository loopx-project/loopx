"""One read-only Todo/lease source per alignment or amendment decision.

Read both collections at one provider revision; never consult or repair display.
This is an adapter over the canonical summary.
"""
import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...registry import resolve_state_file
from ..coordination.local_authority import canonical_todo_summary_fields, read_canonical_todos_if_promoted
from ..runtime.read_scope_cache import (
    active_portfolio_read_cache,
    shared_work_source_cache_key,
)
from ..todos.contract import normalize_todo_excluded_agents
from ..todos.todo_semantics import todo_priority_parts


def _canonical_lane_priority(source: dict[str, Any]) -> str | None:
    raw = str(source.get("priority") or "").strip().upper()
    if raw in {"P0", "P1", "P2", "P3", "P4"}:
        return raw
    parsed, _ = todo_priority_parts(str(source.get("text") or ""))
    token = str(parsed or "").strip().upper()[:2]
    return token if token in {"P0", "P1", "P2", "P3", "P4"} else None


@dataclass(frozen=True)
class SharedGoalWorkSource:
    goal_id: str
    state_path: Path
    state_text: str
    items: list[dict[str, Any]]
    canonical_basis: dict[str, Any]
    observed_at: str


def read_shared_goal_work_source(*, goal: dict[str, Any], project: Path,
    runtime_root: Path | None) -> SharedGoalWorkSource:
    goal_id = str(goal["id"])
    state_path = resolve_state_file(project, goal.get("state_file"))
    if state_path is None:
        raise ValueError(f"goal state file is missing for {goal_id}")
    if runtime_root is None:
        raise ValueError("canonical work reads require a runtime root")
    scope_cache = active_portfolio_read_cache()
    scope_key = (
        shared_work_source_cache_key(
            goal_id=goal_id,
            state_path=state_path,
            runtime_root=runtime_root,
        )
        if scope_cache is not None
        else None
    )
    if scope_cache is not None and scope_key is not None:
        cached = scope_cache.get_shared_work_source(scope_key)
        if isinstance(cached, SharedGoalWorkSource):
            return SharedGoalWorkSource(
                cached.goal_id,
                cached.state_path,
                cached.state_text,
                copy.deepcopy(cached.items),
                copy.deepcopy(cached.canonical_basis),
                cached.observed_at,
            )
    canonical = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id=goal_id,
        include_leases=True)
    state_text = ""
    fields = canonical_todo_summary_fields(canonical["todos"])
    basis = {"source_authority": canonical["source_authority"],
        "provider_revision": canonical["provider_revision"],
        "records_sha256": canonical["todo_read_model"]["records_sha256"]}
    leases = {lease["todo_id"]: lease for lease in canonical["leases"]}
    summary = fields.get("agent_todos") or {}
    items = []
    for source in summary.get("items") or []:
        item = {key: source.get(key) for key in ("todo_id", "status", "done", "task_class",
            "archive_state", "claimed_by", "bound_agent", "resume_when", "resume_ready",
            "action_kind", "task_domain", "task_repository", "target_key",
            "required_write_scopes", "completion_validation_required")}
        item["priority"] = _canonical_lane_priority(source)
        item["excluded_agents"] = normalize_todo_excluded_agents(source.get("excluded_agents"))
        item["lease"] = None
        todo_id = item["todo_id"]
        if todo_id and source.get("claimed_by"):
            item["lease"] = leases.get(todo_id)
        items.append(item)
    observed_at = datetime.now(timezone.utc).isoformat()
    result = SharedGoalWorkSource(
        goal_id, state_path, state_text, items, basis, observed_at
    )
    if scope_cache is not None and scope_key is not None:
        scope_cache.put_shared_work_source(
            scope_key,
            SharedGoalWorkSource(
                goal_id,
                state_path,
                state_text,
                copy.deepcopy(items),
                copy.deepcopy(basis),
                observed_at,
            ),
        )
    return result
