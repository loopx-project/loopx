"""In-process same-generation task-lease keepalive for long-running Turn host execution.

Renewal timing policy lives in TypeScript (``task_lease.renewal_schedule.evaluate``)
and lease mutations flow exclusively through canonical ``renew_task_lease``.
This adapter never acquires a new lease generation, never fights external
release/transfer/expiry, and stays inactive when an outer ``delegated_lease``
supervisor already owns renewal for this process.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..effect_runtime import effect_runtime_result
from ..work_items.local_lease_record import TaskLeaseError
from ..work_items.task_lease import (
    DEFAULT_TASK_LEASE_TTL_SECONDS,
    inspect_task_lease,
    now_utc,
    renew_task_lease,
    _DEFAULT_NOW_UTC,
)
from .host_process_transport import HOST_LEASE_SUPERVISED_ENV, HOST_PROCESS_PARENT_ENV

TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA = (
    "loopx_task_lease_renewal_schedule_request_v0"
)
TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION = "task_lease_renewal_schedule_v0"


def lease_externally_supervised() -> bool:
    """Return True when an outer TS leased supervisor already owns renewal."""
    return (
        os.environ.get(HOST_LEASE_SUPERVISED_ENV) == "1"
        or os.environ.get(HOST_PROCESS_PARENT_ENV) == "leased"
    )


def evaluate_task_lease_renewal_schedule(
    lease: Mapping[str, Any] | None,
    *,
    ttl_override_seconds: int | None = None,
) -> dict[str, Any]:
    """Query the TS single-authority renewal schedule for one observed lease."""
    request: dict[str, Any] = {
        "schema_version": TASK_LEASE_RENEWAL_SCHEDULE_REQUEST_SCHEMA,
        "lease": dict(lease) if isinstance(lease, Mapping) else None,
    }
    if ttl_override_seconds is not None:
        request["ttl_override_seconds"] = int(ttl_override_seconds)
    if now_utc is not _DEFAULT_NOW_UTC:
        request["now"] = now_utc().isoformat().replace("+00:00", "Z")
    result = effect_runtime_result("task_lease.renewal_schedule.evaluate", request)
    if (
        not isinstance(result, Mapping)
        or result.get("schema_version") != TASK_LEASE_RENEWAL_SCHEDULE_SCHEMA_VERSION
    ):
        raise ValueError("typed task lease renewal schedule returned an invalid result")
    return dict(result)


def renew_expiring_task_lease_before_turn(
    decision: Mapping[str, Any],
    *,
    registry_path: Path,
    runtime_root: Path,
    agent_id: str | None,
) -> bool:
    """Renew an active same-generation hard lease already in its latter half before planning.

    Running before ``build_loopx_turn_plan`` and ``host_launch_guard`` keeps the
    admitted Turn's ``execution_preparation``, ``heartbeat_receipt``, and launch
    recheck bound to the freshly renewed lease version with zero extra writes
    while the lease remains in its first half.
    """
    if lease_externally_supervised() or not agent_id:
        return False
    preparation = decision.get("execution_preparation")
    selected = decision.get("selected_todo")
    if (
        not isinstance(preparation, Mapping)
        or not isinstance(selected, Mapping)
        or preparation.get("handoff_mode") != "hard_lease"
        or preparation.get("state") != "ready"
        or preparation.get("delivery_allowed") is not True
        or preparation.get("agent_id") != agent_id
    ):
        return False
    goal_id = str(decision.get("goal_id") or "").strip()
    todo_id = str(preparation.get("todo_id") or "").strip()
    proof = preparation.get("lease_proof")
    lease_epoch = preparation.get("lease_epoch")
    if (
        not goal_id
        or not todo_id
        or str(selected.get("todo_id") or "").strip() != todo_id
        or not isinstance(proof, Mapping)
        or not isinstance(proof.get("idempotency_key"), str)
        or not isinstance(proof.get("expected_version"), int)
        or isinstance(proof.get("expected_version"), bool)
        or not isinstance(lease_epoch, int)
        or isinstance(lease_epoch, bool)
    ):
        return False
    try:
        inspection = inspect_task_lease(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
        )
        if not isinstance(inspection, Mapping) or inspection.get("ok") is not True:
            return False
        if inspection.get("active") is not True:
            return False
        lease = inspection.get("lease")
        if (
            not isinstance(lease, Mapping)
            or lease.get("owner") != agent_id
            or lease.get("idempotency_key") != proof["idempotency_key"]
            or lease.get("lease_epoch") != lease_epoch
            or lease.get("version") != proof["expected_version"]
        ):
            return False
        raw_ttl = lease.get("acquire_ttl_seconds")
        ttl = (
            raw_ttl
            if isinstance(raw_ttl, int) and not isinstance(raw_ttl, bool) and raw_ttl > 0
            else DEFAULT_TASK_LEASE_TTL_SECONDS
        )
        schedule = evaluate_task_lease_renewal_schedule(lease, ttl_override_seconds=ttl)
        if schedule.get("status") != "renew_now":
            return False
        renewed = renew_task_lease(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
            owner=agent_id,
            idempotency_key=str(proof["idempotency_key"]),
            expected_version=int(proof["expected_version"]),
            ttl_seconds=ttl,
        )
        renewed_lease = renewed.get("lease") if isinstance(renewed, Mapping) else None
        return bool(
            isinstance(renewed, Mapping)
            and renewed.get("ok") is True
            and isinstance(renewed_lease, Mapping)
            and isinstance(renewed_lease.get("version"), int)
            and renewed_lease["version"] > int(proof["expected_version"])
        )
    except (TaskLeaseError, OSError, RuntimeError, TypeError, ValueError):
        return False


class ActiveTaskLeaseKeepalive:
    """Renew an active same-generation hard lease while host execution runs."""

    def __init__(
        self,
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
        todo_id: str,
        agent_id: str,
        lease_proof: Mapping[str, Any],
        lease_epoch: int,
        join_timeout_seconds: float = 5.0,
    ) -> None:
        self._registry_path = registry_path
        self._runtime_root = runtime_root
        self._goal_id = goal_id
        self._todo_id = todo_id
        self._agent_id = agent_id
        self._idempotency_key = str(lease_proof["idempotency_key"])
        self._initial_version = int(lease_proof["expected_version"])
        self._lease_epoch = int(lease_epoch)
        self._join_timeout_seconds = join_timeout_seconds
        self._lock = threading.Lock()
        self._renewal_op_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._current_version = self._initial_version
        self._ttl_seconds = DEFAULT_TASK_LEASE_TTL_SECONDS
        self._renewal_count = 0

    @property
    def renewal_count(self) -> int:
        with self._lock:
            return self._renewal_count

    def renewed_lease_proof(self) -> dict[str, Any] | None:
        """Return the updated proof only when this keepalive renewed the lease."""
        with self._lock:
            if self._renewal_count <= 0:
                return None
            return {
                "idempotency_key": self._idempotency_key,
                "expected_version": self._current_version,
            }

    def _matches_admitted_generation(self, lease: Mapping[str, Any] | None) -> bool:
        if not isinstance(lease, Mapping):
            return False
        version = lease.get("version")
        epoch = lease.get("lease_epoch")
        return (
            lease.get("owner") == self._agent_id
            and lease.get("idempotency_key") == self._idempotency_key
            and isinstance(epoch, int)
            and not isinstance(epoch, bool)
            and epoch == self._lease_epoch
            and isinstance(version, int)
            and not isinstance(version, bool)
            and version >= self._initial_version
        )

    @contextmanager
    def synchronize_renewal(self) -> Iterator[None]:
        """Serialize callers verifying the live lease version against in-flight renewals."""
        with self._renewal_op_lock:
            yield

    def _renew_once(self) -> Mapping[str, Any] | None:
        with self._renewal_op_lock:
            if self._stop_event.is_set():
                return None
            with self._lock:
                expected_version = self._current_version
                ttl_seconds = self._ttl_seconds
            renewed = renew_task_lease(
                registry_path=self._registry_path,
                runtime_root=self._runtime_root,
                goal_id=self._goal_id,
                todo_id=self._todo_id,
                owner=self._agent_id,
                idempotency_key=self._idempotency_key,
                expected_version=expected_version,
                ttl_seconds=ttl_seconds,
            )
            if not isinstance(renewed, Mapping) or renewed.get("ok") is not True:
                return None
            lease = renewed.get("lease")
            if not self._matches_admitted_generation(lease):
                return None
            assert isinstance(lease, Mapping)
            new_version = int(lease["version"])
            if new_version <= expected_version:
                return None
            with self._lock:
                self._current_version = new_version
                self._renewal_count += 1
            return lease

    def _run_loop(self, initial_wait_seconds: float) -> None:
        wait_seconds = initial_wait_seconds
        while not self._stop_event.wait(timeout=max(0.05, wait_seconds)):
            try:
                renewed_lease = self._renew_once()
                if renewed_lease is None:
                    return
                schedule = evaluate_task_lease_renewal_schedule(
                    renewed_lease,
                    ttl_override_seconds=self._ttl_seconds,
                )
                if schedule.get("status") == "not_active":
                    return
                renew_in_ms = schedule.get("renew_in_ms")
                if not isinstance(renew_in_ms, (int, float)) or renew_in_ms <= 0:
                    wait_seconds = max(0.05, self._ttl_seconds / 2.0)
                else:
                    wait_seconds = float(renew_in_ms) / 1000.0
            except (TaskLeaseError, OSError, RuntimeError, TypeError, ValueError):
                # Never fight external release, transfer, expiry, or goal stop.
                return

    def __enter__(self) -> ActiveTaskLeaseKeepalive:
        if lease_externally_supervised():
            return self
        try:
            inspection = inspect_task_lease(
                registry_path=self._registry_path,
                runtime_root=self._runtime_root,
                goal_id=self._goal_id,
                todo_id=self._todo_id,
            )
            if not isinstance(inspection, Mapping) or inspection.get("ok") is not True:
                return self
            if inspection.get("active") is not True:
                return self
            lease = inspection.get("lease")
            if not self._matches_admitted_generation(lease):
                return self
            assert isinstance(lease, Mapping)
            raw_ttl = lease.get("acquire_ttl_seconds")
            ttl = (
                raw_ttl
                if isinstance(raw_ttl, int) and not isinstance(raw_ttl, bool) and raw_ttl > 0
                else DEFAULT_TASK_LEASE_TTL_SECONDS
            )
            with self._lock:
                self._current_version = int(lease["version"])
                self._ttl_seconds = ttl
            schedule = evaluate_task_lease_renewal_schedule(lease, ttl_override_seconds=ttl)
            status = schedule.get("status")
            if status == "not_active":
                return self
            if status == "renew_now":
                renewed_lease = self._renew_once()
                if renewed_lease is None:
                    return self
                schedule = evaluate_task_lease_renewal_schedule(
                    renewed_lease, ttl_override_seconds=ttl,
                )
                if schedule.get("status") == "not_active":
                    return self
            renew_in_ms = schedule.get("renew_in_ms")
            if isinstance(renew_in_ms, (int, float)) and renew_in_ms > 0:
                self._thread = threading.Thread(
                    target=self._run_loop,
                    args=(float(renew_in_ms) / 1000.0,),
                    name="loopx-task-lease-keepalive",
                    daemon=True,
                )
                self._thread.start()
        except (TaskLeaseError, OSError, RuntimeError, TypeError, ValueError):
            # Fail closed without weakening writeback/settlement lease guards.
            return self
        return self

    def __exit__(self, _exc_type: object, _exc: object, _tb: object) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=self._join_timeout_seconds)
        self._thread = None
