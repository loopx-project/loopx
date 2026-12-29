"""Exclude legacy Goal deletion from local Turn storage and receipt publication."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from pathlib import Path
from threading import get_ident
from typing import TYPE_CHECKING, NamedTuple

from ...file_lock import try_exclusive_file_lock, try_shared_file_lock
from ..projects.registry_codec import load_project_registry, require_runtime_compatible_project_registry
from .activation import GoalActivationState, goal_activation_state, goal_authority_generation
from .source_session_registry_state import turn_settlement_directory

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
        yield


@contextmanager
def _publication_pin(registry: Path, goal_id: str) -> Iterator[None]:
    from .first_party_host_admission import FirstPartyHostRuntimeRejected

    with try_shared_file_lock(_target(registry, goal_id)) as held:
        if held is None:
            raise FirstPartyHostRuntimeRejected("goal_authority_unavailable")
        yield


@contextmanager
def spend_receipt_pin(registry: Path, goal_id: str) -> Iterator[None]:
    """Exclude deletion only. The debit still needs independent admission."""
    from .first_party_host_admission import _legacy_source_registry

    path = registry.expanduser().resolve()
    source = _legacy_source_registry(load_project_registry(path), goal_id, path) or path
    with _publication_pin(source, goal_id):
        yield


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
        pinned = False
        closed = False

        def check(goal_id: str) -> None:
            nonlocal pinned
            if closed or owner.goal_id != goal_id:
                raise FirstPartyHostRuntimeRejected("stale_goal_authority")
            if not pinned:
                stack.enter_context(_publication_pin(registry, goal_id))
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
