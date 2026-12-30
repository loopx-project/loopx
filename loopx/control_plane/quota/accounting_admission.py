from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from ...file_lock import (
    cross_runtime_lock_witness,
    exclusive_cross_runtime_file_lock,
    exclusive_file_lock,
    exclusive_run_index_lock,
)
from ..projects.registry_codec import SOURCE_SESSION_PROFILE_ID


QUOTA_SOURCE_ADMISSION_SCHEMA = "loopx_quota_source_admission_v0"


# Carries only the caller's lookup terms through status and settlement reads.
# The native transaction owner validates them against the current Goal.
spend_retry: ContextVar[dict[str, Any] | None] = ContextVar("spend_retry", default=None)


def spend_retry_fields(goal_id: str) -> dict[str, Any]:
    retry = spend_retry.get()
    return {"spend_retry": retry} if retry and retry["goal_id"] == goal_id else {}


def _planned_goal_ref(
    value: Mapping[str, Any] | None,
    *,
    goal_id: str,
) -> dict[str, str] | None:
    if value is None:
        return None
    from ..goals.source_session_registry_state import exact_goal_ref

    planned = exact_goal_ref(
        str(value.get("goal_id") or ""),
        str(value.get("goal_instance_id") or ""),
    )
    if planned["goal_id"] != goal_id:
        raise ValueError("quota GoalRef does not match goal_id")
    return planned


def _uses_source_profile(
    registry_path: Path | None,
    goal_id: str,
) -> bool:
    if registry_path is None or not registry_path.is_file():
        return False
    from ..goals.first_party_host_admission import source_goal_authority

    return source_goal_authority(registry_path, goal_id).get("kind") in {
        "present",
        "absent",
    }


@contextmanager
def quota_accounting_admission(
    *,
    runtime_root: Path,
    registry_path: Path | None,
    goal_id: str,
    goal_ref: Mapping[str, Any] | None,
    operation: str,
    lock_legacy_index: bool = True,
    handoff_legacy_index: bool = False,
    check_writeback_wait: Callable[[], None] | None = None,
) -> Iterator[dict[str, Any] | None]:
    """Hold quota's index/source locks until the TypeScript owner adopts them."""

    root = runtime_root.expanduser().resolve()
    registry = registry_path.expanduser().resolve() if registry_path else None
    planned = _planned_goal_ref(goal_ref, goal_id=goal_id)
    source_profile = _uses_source_profile(registry, goal_id)
    if source_profile:
        if planned is None or registry is None:
            raise ValueError("source-session quota commit requires an exact GoalRef")
    elif planned is not None:
        raise ValueError("quota GoalRef requires a source-session registry")
    elif not lock_legacy_index:
        yield None
        return

    waited = False

    def check_wait(*, acquired: bool = False) -> bool:
        from ..goals.activation import goal_is_stopped
        from ..work_items.recommendation_source_io import load_recommendation_source_goal

        nonlocal waited
        if registry is None:
            return False
        _, goal = load_recommendation_source_goal(registry, goal_id)
        if goal is None or goal_is_stopped(goal):
            raise ValueError("Goal stopped or unavailable while waiting for Turn writeback.")
        waited = True
        # A source-session receipt read needs this same index. Once acquired,
        # normal settlement admission handles replay and execution authority.
        if not acquired and not source_profile and check_writeback_wait is not None:
            check_writeback_wait()
        return True

    index_path = root / "goals" / goal_id / "runs" / "index.jsonl"
    lock = (
        exclusive_run_index_lock(index_path, operation=operation, pending_write=check_wait if check_writeback_wait else None)
        if source_profile or handoff_legacy_index
        else exclusive_file_lock(index_path, operation=operation)
    )
    with lock:
        if waited:
            # A stop can arrive between the last slow probe and acquisition.
            check_wait(acquired=True)
        if not source_profile:
            from ..goals.turn_publication import check_turn_publication

            check_turn_publication(goal_id)
            yield None
            return

        from ..goals.first_party_host_admission import source_goal_authority
        from ..goals.source_session_registry_state import guard_path

        assert registry is not None
        source_target = guard_path(registry, goal_id)
        with exclusive_cross_runtime_file_lock(source_target, operation=operation):
            yield {
                "schema_version": QUOTA_SOURCE_ADMISSION_SCHEMA,
                "profile_id": SOURCE_SESSION_PROFILE_ID,
                "registry_path": str(registry),
                "planned_goal_ref": planned,
                "authority": source_goal_authority(registry, goal_id),
                "locks": [
                    {
                        "role": "run_index",
                        **cross_runtime_lock_witness(index_path),
                    },
                    {
                        "role": "source_guard",
                        **cross_runtime_lock_witness(source_target),
                    },
                ],
            }
