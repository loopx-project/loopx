"""Protect Turn storage and receipt publication from archive and deletion."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import get_ident
from typing import TYPE_CHECKING, NamedTuple, TypeVar

from ...file_lock import LockAcquireTimeoutError, cross_runtime_lock_witness, exclusive_mutation_file_lock
from ...file_lock import exclusive_cross_runtime_file_lock, try_execution_file_lock, try_exclusive_file_lock, try_shared_file_lock
from ..coordination.shadow_management import runtime_artifact_lock_target, shadow_maintenance_lock_target
from ..effect_runtime import CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
from ..projects.registry_codec import load_project_registry, require_runtime_compatible_project_registry
from .activation import GoalActivationState, goal_activation_state, goal_authority_generation
from .source_session_registry_state import guard_path, turn_settlement_directory

if TYPE_CHECKING:
    from .first_party_host_admission import FirstPartyHostGoalAdmission


_Proof = TypeVar("_Proof")


@contextmanager
def runtime_artifact_publication(
    root: Path, goal_id: str, operation: str, *,
    wait_seconds: float | None = CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS,
    admit: Callable[[], AbstractContextManager[_Proof]] | None = None,
) -> Iterator[_Proof | None]:
    """Fence archive throughout. Never sleep on maintenance with index/source held."""
    deadline = None if wait_seconds is None else time.monotonic() + wait_seconds
    maintenance = shadow_maintenance_lock_target(root, goal_id)
    commit = f"{operation}_runtime_artifact_commit"
    with exclusive_cross_runtime_file_lock(
        runtime_artifact_lock_target(root, goal_id),
        operation=f"{operation}_runtime_artifact_guard", deadline=deadline,
    ):
        if admit is None:
            with exclusive_cross_runtime_file_lock(maintenance, operation=commit, deadline=deadline):
                yield None
            return

        with ExitStack() as admission:
            proof = admission.enter_context(admit())
            yield acquire_admitted_maintenance(
                admission, maintenance, commit, proof, admit, deadline=deadline,
            )


def acquire_admitted_maintenance(
    admission: ExitStack, maintenance: Path, operation: str,
    proof: _Proof, admit: Callable[[], AbstractContextManager[_Proof]], *,
    deadline: float | None = None,
) -> _Proof:
    """The stack holds only renewable admission locks. Never retry a dispatched body."""
    if admission.enter_context(try_execution_file_lock(maintenance, operation=operation)) is not None:
        return proof
    admission.close()
    with exclusive_cross_runtime_file_lock(maintenance, operation=operation, deadline=deadline):
        pass
    proof = admission.enter_context(admit())
    admission.enter_context(exclusive_cross_runtime_file_lock(maintenance, operation=operation, timeout_seconds=0))
    return proof


def _target(registry: Path, goal_id: str) -> Path:
    return turn_settlement_directory(registry.resolve(), goal_id) / "legacy-publication"


@contextmanager
def deletion_barrier(registry: Path, goal_id: str) -> Iterator[None]:
    """Take before maintenance and registry locks, including deletion recovery."""
    with try_exclusive_file_lock(_target(registry, goal_id), preserve_holder=True) as held:
        if held is None:
            raise ValueError("Goal settlement is in flight; retry deletion after publication")
        with _publication_marker(registry, goal_id):
            yield


@contextmanager
def _publication_marker(registry: Path, goal_id: str) -> Iterator[None]:
    # Registry mutations must not wait for a debit that needs the registry.
    target = guard_path(registry.resolve(), goal_id)
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive_mutation_file_lock(
                target, operation="goal_publication", timeout_seconds=0,
            ))
        except LockAcquireTimeoutError as exc:
            raise ValueError("Goal settlement is in flight; retry after publication") from exc
        yield


def _invalidates_debit(old: dict[str, object], new: dict[str, object]) -> bool:
    from ...agent_registry import registered_agent_ids_for_goal
    from .activation import goal_owner_resume_id, requires_activation_upgrade

    # Only the upgrade writer admits retired storage. Serialize that change
    # without interpreting a legacy alias as a live activation decision.
    if requires_activation_upgrade(old):
        return True

    if old.get("quota") != new.get("quota") or old.get("compute_quota") != new.get("compute_quota"):
        return True
    # Stop permits the already admitted step. Resuming starts new work,
    # including an explicit owner resume while the Goal is already active.
    if goal_activation_state(new) is GoalActivationState.ACTIVE and (
        goal_activation_state(old) is GoalActivationState.STOPPED
        or goal_owner_resume_id(old) != goal_owner_resume_id(new)
    ):
        return True
    # Match the Host's two membership checks. A legacy alias cannot hide
    # removal from coordination. Additions alone do not revoke a grant.
    for left, right in (
        (old, new),
        ({"coordination": old.get("coordination")}, {"coordination": new.get("coordination")}),
    ):
        if set(registered_agent_ids_for_goal(left)).difference(registered_agent_ids_for_goal(right)):
            return True
    return False


def guard_debit_changes(
    guards: ExitStack, registry: Path, before: dict[str, object], after: dict[str, object],
) -> None:
    """Serialize legacy changes with native debit publication through compensation."""
    def goals(payload: dict[str, object]) -> dict[str, dict[str, object]]:
        rows = payload.get("goals")
        if not isinstance(rows, list):
            return {}
        return {row["id"]: row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)}

    old, new = goals(before), goals(after)
    # Registry writers must never wait on a debit that can need the registry.
    for key in sorted(old.keys() & new.keys()):
        if old[key] != new[key] and _invalidates_debit(old[key], new[key]):
            guards.enter_context(_publication_marker(registry, key))


# Bind to the admitted source even for a mirrored registry. The index owner
# still validates the generation under this guard before native dispatch.
_publication_source: ContextVar[Path | None] = ContextVar("publication_source", default=None)


@contextmanager
def legacy_spend_guard(goal_id: str) -> Iterator[dict[str, object] | None]:
    """Pass a single-use source lock to the native writer before validating a debit."""
    source = _publication_source.get()
    if source is None:
        yield None
        return
    # No index, registry or maintenance lock yet. A cooperating writer
    # can finish before we read the current authority and hand off its guard.
    target = guard_path(source, goal_id)
    with exclusive_mutation_file_lock(target, operation="quota_spend_commit"):
        yield {"registry_path": str(source), "role": "source_guard", **cross_runtime_lock_witness(target)}


@contextmanager
def spend_receipt_pin(registry: Path, goal_id: str) -> Iterator[None]:
    from .first_party_host_admission import FirstPartyHostRuntimeRejected

    with try_shared_file_lock(_target(registry, goal_id)) as held:
        if held is None:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
        yield


# This binding can only restrict writes. The executor and the synchronous
# storage adapter share it without adding a caller-supplied permission flag.
class _Publisher(NamedTuple):
    binding: object
    pid: int
    thread: int
    check: Callable[[str, ExitStack | None], Mapping[str, object] | None]


_check: ContextVar[_Publisher | None] = ContextVar("turn_publisher", default=None)


def publication_constraints() -> dict[str, object]:
    """Propagate a restriction across local calls, never a durable permission."""
    current = _check.get()
    return {} if current is None else {"_publication_binding": current.binding}


def require_publication_binding(expected: object | None) -> None:
    if expected is None:
        return
    current = _check.get()
    if (current is None or current.binding is not expected
            or current.pid != os.getpid() or current.thread != get_ident()):
        from .first_party_host_admission import FirstPartyHostRuntimeRejected

        raise FirstPartyHostRuntimeRejected("stale_goal_authority")


def check_turn_publication(goal_id: str, *, commit: ExitStack | None = None) -> Mapping[str, object] | None:
    current = _check.get()
    if current is not None:
        require_publication_binding(current.binding)
        return current.check(goal_id, commit)
    return None


def standalone_spend_admission(
    registry: Path | None, goal_id: str, agent_id: str | None, goal_ref: Mapping[str, object] | None,
) -> FirstPartyHostGoalAdmission | None:
    """Only standalone alias spends need a new legacy admission."""
    if registry is None or goal_ref is not None or _check.get() is not None:
        return None  # Keep exact-source and running Turn authority with their existing owners.
    from .first_party_host_admission import FirstPartyHostGoalAdmission

    return FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id=goal_id, agent_id=agent_id, planned_goal_ref=None,
        standalone_spend=True,
    )


@contextmanager
def turn_publication_scope(
    admission: FirstPartyHostGoalAdmission | None, *, recovering: bool, revalidate_spend: bool = False,
    pin_receipt: bool = False,
) -> Iterator[None]:
    """Keep storage and receipt publication in one source lifetime.

    Recovery can repair a receipt without calling a business writer. For a
    fresh attempt acquire lazily, after preparation, at the storage boundary.
    """
    if admission is None or admission.enabled:
        yield
        return
    from .first_party_host_admission import FirstPartyHostRuntimeRejected

    owner = admission.legacy_source_admission or admission
    registry = owner.registry_path
    with ExitStack() as stack:
        stack.callback(_publication_source.reset, _publication_source.set(registry.resolve()))
        # Share the receipt pin with the writer. Windows readers take an exclusive lock.
        pinned = pin_receipt
        if pinned:
            stack.enter_context(spend_receipt_pin(registry, owner.goal_id))
        closed = False

        def check(goal_id: str, commit: ExitStack | None = None) -> Mapping[str, object] | None:
            nonlocal pinned
            if closed or owner.goal_id != goal_id:
                raise FirstPartyHostRuntimeRejected("stale_goal_authority")
            if not pinned:
                stack.enter_context(spend_receipt_pin(registry, goal_id))
                pinned = True
            # Read after taking the barrier, never from a cached provider preview.
            if commit is not None:
                from ..projects.registry_codec import host_registry_snapshot

                # The debit owns the index. Serialize the final policy read through
                # append, releasing the registry before any receipt work.
                current, _ = commit.enter_context(host_registry_snapshot(registry, operation="quota_spend_commit"))
            else:
                current = load_project_registry(registry)
            require_runtime_compatible_project_registry(current, operation="legacy Turn publication")
            rows = [row for row in current["goals"] if row.get("id") == goal_id]
            if len(rows) != 1:
                raise FirstPartyHostRuntimeRejected("goal_not_registered")
            generation = goal_authority_generation(current, goal_id)
            stopped = goal_activation_state(rows[0]) is GoalActivationState.STOPPED
            owner.require_publication_generation(current, generation, stopped=stopped)

            if revalidate_spend:
                if stopped:
                    owner.require_continuation_snapshot(current)
                else:
                    owner.require_running_snapshot(current)
            # Only the debit scope can reuse this transaction, through append.
            return current if commit is not None else None

        if recovering:
            check(owner.goal_id)
        token = _check.set(_Publisher(object(), os.getpid(), get_ident(), check))
        try:
            yield
        finally:
            closed = True
            _check.reset(token)
