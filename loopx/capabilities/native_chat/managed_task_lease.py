"""Compatibility shim; canonical owner lives in `loopx.managed_runtime.task_lease`."""

from __future__ import annotations

from ...managed_runtime.task_lease import (
    task_execution_lease as task_execution_lease,
    task_lease_proof as task_lease_proof,
)

__all__ = [
    "task_execution_lease",
    "task_lease_proof",
]
