"""Standalone task execution lease proof and lifecycle guard for native managed runs.

Extracted from StewardTurnHost so managed progress recovery and managed session
runners can hold/release task execution leases without instantiating Steward
bindings or host adapters.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from ..capabilities.native_chat.steward_turn_common import as_dict, as_mapping, as_optional_dict


def task_lease_proof(
    controller: Any,
    request: Mapping[str, object],
    lease: Mapping[str, object] | None,
    *,
    allow_settled_self_release: bool = False,
) -> dict[str, object]:
    from ..capabilities.native_chat.steward_commands import native_command

    actor = as_mapping(request["actor"])
    goal_id = str(actor["goal_id"])
    todo_id = str(request["todo_id"])
    observed = as_optional_dict(
        as_mapping(
            native_command(
                controller,
                ["task-lease", "inspect", "--goal-id", goal_id, "--todo-id", todo_id],
            )
        ).get("lease")
    )
    if (
        not lease
        or not observed
        or any(observed.get(key) != lease.get(key) for key in ("owner", "idempotency_key", "lease_epoch", "version"))
    ):
        raise ValueError("the original task execution lease changed")
    status = observed.get("status")
    if status != "active":
        if not (allow_settled_self_release and status == "released"):
            raise ValueError("the original task execution lease changed")
        todo_lookup = as_mapping(
            native_command(
                controller,
                ["todo", "list", "--goal-id", goal_id, "--todo-id", todo_id],
            )
        )
        todo_row = as_optional_dict(todo_lookup.get("todo"))
        if todo_row is None:
            rows = todo_lookup.get("todos")
            if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
                todo_row = dict(rows[0])
        todo_status = str((todo_row or {}).get("status") or "").strip().lower()
        if todo_status not in {"blocked", "done", "superseded", "deferred"}:
            raise ValueError("the original task execution lease changed")
    return {
        "task_lease_idempotency_key": observed["idempotency_key"],
        "task_lease_expected_version": observed["version"],
    }


@contextmanager
def task_execution_lease(
    controller: Any,
    request: Mapping[str, object],
    turn_id: str,
    *,
    recovery: bool = False,
    admission_retry: bool = False,
    claim_args: list[str] | None = None,
    recovery_binding: tuple[Mapping[str, object], str] | None = None,
    retain_for_retry: Callable[[], bool] | None = None,
) -> Iterator[dict[str, object]]:
    """Both generation and cached validation use the original Todo owner."""
    from ..capabilities.native_chat.steward_commands import acquire_steward_task_lease, native_command

    actor = as_mapping(request["actor"])
    goal_id = str(actor["goal_id"])
    lease = as_dict(
        acquire_steward_task_lease(
            controller,
            request,
            turn_id,
            recovery=recovery,
            admission_retry=admission_retry,
            claim_args=claim_args,
            **({"recovery_binding": recovery_binding} if recovery_binding is not None else {}),
        )
    )
    try:
        yield lease
    finally:
        if retain_for_retry is None or not retain_for_retry():
            try:
                retained = as_optional_dict(
                    as_mapping(
                        native_command(
                            controller,
                            ["task-lease", "inspect", "--goal-id", goal_id, "--todo-id", str(request["todo_id"])],
                        )
                    ).get("lease")
                )
                if retained and retained.get("status") == "active":
                    proof = task_lease_proof(controller, request, lease)
                    native_command(
                        controller,
                        [
                            "task-lease", "release", "--goal-id", goal_id, "--todo-id", str(request["todo_id"]),
                            "--owner", str(actor["agent_id"]),
                            "--idempotency-key", str(proof["task_lease_idempotency_key"]),
                            "--expected-version", str(proof["task_lease_expected_version"]),
                        ],
                    )
            except (OSError, ValueError, RuntimeError):
                controller.store.append_event(
                    str(actor["session_id"]),
                    turn_id,
                    kind="native_loopx.task_lease_release_unconfirmed",
                    payload={"todo_id": request["todo_id"], "lease_epoch": lease["lease_epoch"]},
                )
