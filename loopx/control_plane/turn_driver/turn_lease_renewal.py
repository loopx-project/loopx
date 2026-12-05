"""Same-generation hard task-lease maintenance for long-running Turn hosts."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..coordination.local_authority import LocalCoordinationAuthorityRejection
from ..effect_runtime import EffectRuntimeRemoteError, EffectRuntimeStartupError
from ..work_items.task_lease import TaskLeaseError, inspect_task_lease, renew_task_lease


DEFAULT_LEASE_CHECK_INTERVAL_SECONDS = 30.0


def _is_valid_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _parse_utc_timestamp(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


class TurnTaskLeaseMaintainer:
    """Keep one bound hard task-lease alive via same-generation renewals."""

    def __init__(
        self,
        *,
        registry_path: Path,
        runtime_root: Path,
        goal_id: str,
        todo_id: str,
        agent_id: str,
        initial_lease_epoch: int,
        lease_proof: Mapping[str, Any],
        on_renewed: Callable[[int], None] | None = None,
        check_interval_seconds: float = DEFAULT_LEASE_CHECK_INTERVAL_SECONDS,
        monotonic_clock: Callable[[], float] | None = None,
        utc_now: Callable[[], datetime] | None = None,
    ) -> None:
        self.registry_path = registry_path
        self.runtime_root = runtime_root
        self.goal_id = goal_id
        self.todo_id = todo_id
        self.agent_id = agent_id
        self.initial_lease_epoch = initial_lease_epoch
        self.lease_proof = dict(lease_proof)
        self.on_renewed = on_renewed
        self.check_interval_seconds = max(0.0, float(check_interval_seconds))
        self._monotonic_clock = monotonic_clock or time.monotonic
        self._utc_now = utc_now or (lambda: datetime.now(timezone.utc))
        self._next_check_at: float | None = None
        self._lock = threading.Lock()

    def _schedule_next_check(self, delay_seconds: float, now_mono: float) -> None:
        capped = min(self.check_interval_seconds, max(0.1, delay_seconds))
        self._next_check_at = now_mono + capped

    def maintain(self, *, force: bool = False) -> bool:
        """Inspect the active lease and renew same-generation within its final third."""

        with self._lock:
            now_mono = self._monotonic_clock()
            if (
                not force
                and self._next_check_at is not None
                and now_mono < self._next_check_at
            ):
                return False
            self._schedule_next_check(1.0, now_mono)
            current_key = self.lease_proof.get("idempotency_key")
            expected_version = self.lease_proof.get("expected_version")
            if not isinstance(current_key, str) or not current_key or not _is_valid_positive_int(expected_version):
                return False
            try:
                inspected = inspect_task_lease(
                    registry_path=self.registry_path,
                    runtime_root=self.runtime_root,
                    goal_id=self.goal_id,
                    todo_id=self.todo_id,
                )
            except (TaskLeaseError, LocalCoordinationAuthorityRejection, EffectRuntimeRemoteError, EffectRuntimeStartupError, OSError, ValueError):
                return False
            if inspected.get("ok") is not True or inspected.get("active") is not True:
                return False
            lease = inspected.get("lease")
            if not isinstance(lease, Mapping):
                return False
            if (
                lease.get("owner") != self.agent_id
                or lease.get("idempotency_key") != current_key
                or lease.get("lease_epoch") != self.initial_lease_epoch
            ):
                return False
            acquire_ttl = lease.get("acquire_ttl_seconds")
            expires_at = _parse_utc_timestamp(lease.get("expires_at"))
            if not _is_valid_positive_int(acquire_ttl) or expires_at is None:
                return False
            remaining_seconds = (expires_at - self._utc_now()).total_seconds()
            threshold_seconds = acquire_ttl / 3.0
            if remaining_seconds > threshold_seconds:
                self._schedule_next_check(
                    min(
                        max(0.1, remaining_seconds - threshold_seconds + 0.05),
                        max(0.1, remaining_seconds * 0.5),
                    ),
                    now_mono,
                )
                return False
            lease_version = lease.get("version")
            renew_version = lease_version if _is_valid_positive_int(lease_version) else expected_version
            try:
                renewed = renew_task_lease(
                    registry_path=self.registry_path,
                    runtime_root=self.runtime_root,
                    goal_id=self.goal_id,
                    todo_id=self.todo_id,
                    owner=self.agent_id,
                    idempotency_key=current_key,
                    ttl_seconds=acquire_ttl,
                    expected_version=renew_version,
                )
            except (TaskLeaseError, LocalCoordinationAuthorityRejection, EffectRuntimeRemoteError, EffectRuntimeStartupError, OSError, ValueError):
                self._schedule_next_check(min(1.0, max(0.1, remaining_seconds) / 3.0), now_mono)
                return False
            if renewed.get("ok") is not True:
                self._schedule_next_check(min(1.0, max(0.1, remaining_seconds) / 3.0), now_mono)
                return False
            updated_lease = renewed.get("lease")
            if not isinstance(updated_lease, Mapping):
                self._schedule_next_check(min(1.0, max(0.1, remaining_seconds) / 3.0), now_mono)
                return False
            new_version = updated_lease.get("version")
            if not _is_valid_positive_int(new_version):
                self._schedule_next_check(min(1.0, max(0.1, remaining_seconds) / 3.0), now_mono)
                return False
            renewed_ttl = updated_lease.get("acquire_ttl_seconds")
            effective_ttl = float(renewed_ttl if _is_valid_positive_int(renewed_ttl) else acquire_ttl)
            self._schedule_next_check(
                min(effective_ttl * (2.0 / 3.0) + 0.05, effective_ttl * 0.5),
                now_mono,
            )
            self.lease_proof["expected_version"] = new_version
            if self.on_renewed is not None:
                self.on_renewed(new_version)
            return True


def build_turn_lease_maintainer(
    *,
    execute: bool,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    todo_id: object,
    agent_id: str,
    lease_epoch: object,
    lease_proof: object,
    on_renewed: Callable[[int], None] | None = None,
    check_interval_seconds: float | None = None,
) -> TurnTaskLeaseMaintainer | None:
    """Construct a lease maintainer only for executing Todo-bound leased Turns."""

    if not execute or not isinstance(todo_id, str) or not todo_id.strip():
        return None
    if not isinstance(lease_proof, Mapping):
        return None
    key = lease_proof.get("idempotency_key")
    expected_version = lease_proof.get("expected_version")
    if (
        not isinstance(key, str)
        or not key.strip()
        or not _is_valid_positive_int(expected_version)
        or not _is_valid_positive_int(lease_epoch)
    ):
        return None
    interval = DEFAULT_LEASE_CHECK_INTERVAL_SECONDS if check_interval_seconds is None else check_interval_seconds
    return TurnTaskLeaseMaintainer(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        todo_id=todo_id.strip(),
        agent_id=agent_id,
        initial_lease_epoch=lease_epoch,
        lease_proof=lease_proof,
        on_renewed=on_renewed,
        check_interval_seconds=interval,
    )
