"""Transport the typed dependency poll plan into existing public lifecycle facts.

It does not consult an open PR
queue: dependencies are selected from the complete current canonical Todo head.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any

from ...agent_registry import registered_agent_ids_from_registry
from ...control_plane.effect_runtime import effect_runtime_result
from ...control_plane.runtime.time import now_utc_iso
from ...control_plane.todos.resume_condition import compact_todo_resume_items
from ...control_plane.projects.registry_codec import load_registry
from ...file_lock import exclusive_file_lock, LockAcquisitionPolicy, LockAcquireTimeoutError
from ...paths import resolve_runtime_root
from ...rollout_event_log import (
    append_rollout_event, build_rollout_event, rollout_event_log_path,
)
from ...control_plane.todos.list_readback import list_goal_todos
from .pr_lifecycle_rollout import append_pr_merge_rollout_event


def reconcile_pr_wait_dependencies(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str,
    agent_id: str, fetch_timeout_seconds: int = 10,
    shared_agent_todos_loader: Callable[[], Sequence[Mapping[str, Any]] | None] | None = None,
) -> dict[str, Any]:
    if agent_id not in registered_agent_ids_from_registry(registry_path, goal_id):
        raise ValueError("PR dependency observation requires a registered agent")
    runtime = (Path(runtime_root_arg).expanduser() if runtime_root_arg
               else resolve_runtime_root(load_registry(registry_path), None))
    log = rollout_event_log_path(runtime, goal_id)
    # All entrypoints share this Goal-local single flight and the existing
    # durable cadence. The lock is coordination, never a second fact ledger.
    try:
        with exclusive_file_lock(log.with_name(log.name + ".pr-observation"),
                                 policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
                                 agent_id=agent_id, operation="pr_wait_observation"):
            return _reconcile_locked(registry_path=registry_path, runtime_root_arg=str(runtime),
                goal_id=goal_id, agent_id=agent_id, fetch_timeout_seconds=fetch_timeout_seconds,
                shared_agent_todos_loader=shared_agent_todos_loader)
    except LockAcquireTimeoutError:
        return {"ok": True, "degraded": False, "failure_count": 0, "external_read_count": 0,
                "observation_in_progress": True, "merged_count": 0,
                "fingerprint_changed_count": 0, "wake_recommended_count": 0,
                "changed_pr_refs": [], "results": [],
                "todo_write_performed": False}


def _reconcile_locked(
    *, registry_path: Path, runtime_root_arg: str | None, goal_id: str,
    agent_id: str, fetch_timeout_seconds: int,
    shared_agent_todos_loader: Callable[[], Sequence[Mapping[str, Any]] | None] | None = None,
) -> dict[str, Any]:
    runtime = (Path(runtime_root_arg).expanduser() if runtime_root_arg
               else resolve_runtime_root(load_registry(registry_path), None))
    # Deliberately omit list --agent-id and display limits. The typed owner must
    # see archived/deferred/claimed facts before choosing this actor's subjects.
    prefetched = shared_agent_todos_loader() if shared_agent_todos_loader is not None else None
    todos = (
        [dict(item) for item in prefetched]
        if prefetched is not None
        else list_goal_todos(
            registry_path=registry_path,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            role="agent",
            include_acceptance=False,
        )["todos"]
    )
    compact = compact_todo_resume_items(todos)
    for row, original in zip(compact, todos, strict=True):
        if "excluded_agents" in original:
            row["excluded_agents"] = original["excluded_agents"]
    log = rollout_event_log_path(runtime, goal_id)
    plan = effect_runtime_result("todo.pr_wait_observation.plan", {
        "schema_version": "todo_pr_wait_observation_request_v0", "agent_id": agent_id,
        "generated_at": now_utc_iso(), "items": compact,
        "rollout_events": [],
        "rollout_event_source": {"runtime_root": str(runtime), "goal_id": goal_id},
    })
    results: list[dict[str, Any]] = []
    for target in plan["targets"]:
        from . import pr_lifecycle

        reference = {"repo": target["repo"], "number": target["number"]}
        result: dict[str, Any] = {
            "pr_ref": target["pr_ref"], "todo_ids": target["todo_ids"],
            "state": "FAILED", "merge_event_recorded": False,
            "external_state_fingerprint": None,
            "previous_fingerprint": target.get("last_observed_fingerprint"),
            "fingerprint_changed": False, "wake_recommended": False,
            "wake_reason": "unchanged",
        }
        event_details: dict[str, Any] | None = None
        try:
            metadata = pr_lifecycle.fetch_github_pr_lifecycle_payload(reference,
                timeout_seconds=fetch_timeout_seconds, compact=True)
            # A verified GitHub rename may preserve this dependency through an
            # alias; a malformed response or unrelated same-number PR may not.
            pr_lifecycle.validate_github_pr_provider_identity(reference, metadata)
            state = str(metadata.get("state") or "").upper()
            if state not in {"OPEN", "CLOSED", "MERGED"}:
                raise ValueError("PR dependency provider state unavailable")
            if state == "MERGED" and not metadata.get("mergedAt"):
                raise ValueError("Merged PR observation lacks its terminal timestamp")
            fp_eval = effect_runtime_result("todo.pr_wait_observation.fingerprint", {
                "schema_version": "todo_pr_external_state_fingerprint_request_v0",
                "state": state,
                "is_draft": bool(metadata.get("isDraft") is True),
                "review_decision": metadata.get("reviewDecision"),
                "merge_state_status": metadata.get("mergeStateStatus"),
                "head_ref_oid": metadata.get("headRefOid"),
                "merged_at": metadata.get("mergedAt"),
                "closed_at": metadata.get("closedAt"),
                "previous_fingerprint": target.get("last_observed_fingerprint"),
            })
            result.update({
                "external_state_fingerprint": fp_eval["external_state_fingerprint"],
                "previous_fingerprint": fp_eval["previous_fingerprint"],
                "fingerprint_changed": bool(fp_eval["fingerprint_changed"]),
                "wake_recommended": bool(fp_eval["wake_recommended"]),
                "wake_reason": str(fp_eval["wake_reason"]),
                "review_decision": fp_eval.get("review_decision"),
                "merge_state_status": fp_eval.get("merge_state_status"),
            })
            event_details = {
                "external_state_fingerprint": fp_eval["external_state_fingerprint"],
                "fingerprint_changed": bool(fp_eval["fingerprint_changed"]),
                "wake_recommended": bool(fp_eval["wake_recommended"]),
                "wake_reason": str(fp_eval["wake_reason"]),
            }
            if fp_eval.get("review_decision"):
                event_details["review_decision"] = fp_eval["review_decision"]
            if fp_eval.get("merge_state_status"):
                event_details["merge_state_status"] = fp_eval["merge_state_status"]
            if state == "MERGED":
                lifecycle = pr_lifecycle.build_issue_fix_pr_lifecycle_monitor_packet(
                    repo=target["repo"], pr_ref=target["pr_ref"], url=target["url"],
                    provider_payload=metadata)
                result["merge_event_recorded"] = append_pr_merge_rollout_event(payload=lifecycle,
                    goal_id=goal_id, registry_path=registry_path, runtime_root_arg=str(runtime))["recorded"]
            result["state"] = state
        except (ValueError, RuntimeError, OSError, TimeoutExpired) as error:
            result["error_category"] = type(error).__name__
        # Persist failed attempts too: restarts and repeated heartbeats respect
        # the same cadence. This validation is not delivery/settlement evidence.
        append_rollout_event(log, build_rollout_event(goal_id=goal_id,
            event_kind="validation", agent_id=agent_id, pr_ref=target["pr_ref"],
            classification=plan["observation_classification"], status=result["state"],
            details=event_details,
            recorded_at=now_utc_iso(), summary="Observed exact PR wait dependency; no Todo transition."))
        results.append(result)
    failures = sum(row["state"] == "FAILED" for row in results)
    observed = {row["pr_ref"]: row["state"] for row in results}
    retained_failures = sum(observed.get(row["pr_ref"], row["last_observed_state"]) == "FAILED"
                            for row in plan["waiting_targets"])
    changed_refs = [row["pr_ref"] for row in results if row.get("fingerprint_changed")]
    wake_count = sum(1 for row in results if row.get("wake_recommended"))
    return {"ok": True, "degraded": retained_failures > 0 or bool(plan["unresolved"]),
        "failure_count": failures, "external_read_count": len(results),
        "unavailable_dependency_count": retained_failures,
        "merged_count": sum(row["merge_event_recorded"] for row in results),
        "closed_without_merge_count": sum(row["state"] == "CLOSED" for row in results),
        "fingerprint_changed_count": len(changed_refs),
        "wake_recommended_count": wake_count,
        "changed_pr_refs": changed_refs,
        "results": results, "plan": plan, "todo_write_performed": False}
