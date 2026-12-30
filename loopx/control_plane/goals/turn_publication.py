"""Exclude legacy Goal deletion from local Turn storage and receipt publication."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import get_ident
from typing import TYPE_CHECKING, NamedTuple

from ...file_lock import LockAcquireTimeoutError, cross_runtime_lock_witness, exclusive_mutation_file_lock
from ...file_lock import try_exclusive_file_lock, try_shared_file_lock
from ..projects.registry_codec import load_project_registry, require_runtime_compatible_project_registry
from .activation import GoalActivationState, goal_activation_state, goal_authority_generation
from .source_session_registry_state import guard_path, turn_settlement_directory

if TYPE_CHECKING:
    from .first_party_host_admission import FirstPartyHostGoalAdmission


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
def _publication_marker(registry: Path, goal_id: str, *, debit: bool = False) -> Iterator[Path]:
    # Deletion takes this before maintenance. Spend already holds maintenance.
    # Neither may wait here, and a native claim survives loss of the caller.
    target = guard_path(registry.resolve(), goal_id)
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive_mutation_file_lock(
                target, operation="quota_spend_commit" if debit else "goal_publication", timeout_seconds=0,
            ))
        except LockAcquireTimeoutError as exc:
            if debit:  # Turn can recheck the original effect before retrying this pre-dispatch refusal.
                raise
            raise ValueError("Goal settlement is in flight; retry after publication") from exc
        yield target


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
    with _publication_marker(source, goal_id, debit=True) as target:
        yield {"registry_path": str(source), "role": "source_guard", **cross_runtime_lock_witness(target)}


# This binding can only restrict writes. The executor and the synchronous
# storage adapter share it without adding a caller-supplied permission flag.
class _Publisher(NamedTuple):
    binding: object
    pid: int
    thread: int
    check: Callable[[str], None]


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


def check_turn_publication(goal_id: str) -> None:
    current = _check.get()
    if current is not None:
        require_publication_binding(current.binding)
        current.check(goal_id)


@contextmanager
def turn_publication_scope(
    admission: FirstPartyHostGoalAdmission | None, *, recovering: bool,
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
        pinned = False
        closed = False

        def check(goal_id: str) -> None:
            nonlocal pinned
            if closed or owner.goal_id != goal_id:
                raise FirstPartyHostRuntimeRejected("stale_goal_authority")
            if not pinned:
                held = stack.enter_context(try_shared_file_lock(_target(registry, goal_id)))
                if held is None:
                    raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
                pinned = True
            # Read after taking the barrier, never from a cached provider preview.
            current = load_project_registry(registry)
            require_runtime_compatible_project_registry(current, operation="legacy Turn publication")
            rows = [row for row in current["goals"] if row.get("id") == goal_id]
            if len(rows) != 1:
                raise FirstPartyHostRuntimeRejected("goal_not_registered")
            generation = goal_authority_generation(current, goal_id)
            # Stop advances once. Only the already admitted step may finish
            # while stopped. Delete requires stop and cannot overlap this pin.
            stopped = goal_activation_state(rows[0]) is GoalActivationState.STOPPED
            if generation != owner.legacy_generation + int(stopped):
                raise FirstPartyHostRuntimeRejected("stale_goal_authority")

        if recovering:
            check(owner.goal_id)
        token = _check.set(_Publisher(object(), os.getpid(), get_ident(), check))
        try:
            yield
        finally:
            closed = True
            _check.reset(token)
