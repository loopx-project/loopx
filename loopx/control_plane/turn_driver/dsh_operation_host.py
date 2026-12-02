"""OAR-backed DSH managed-operation host facade.

Delegates to :mod:`loopx.control_plane.turn_driver.oar_operation_host`, which
serves ``loopx_operation`` natively over OAR's authenticated ``serveMcpTools``
HTTP MCP server instead of the retired ``deepseek-harness-sdk`` 0.1.5rc1
AF_UNIX ``DshOperationConnection`` bridge.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import threading
from typing import Any

from .oar_operation_host import (
    OAR_DSH_OPERATION_TRANSPORT as DSH_OPERATION_TRANSPORT,
    run_oar_operation_host,
)

__all__ = [
    "DSH_OPERATION_TRANSPORT",
    "OwnedDshOperationHost",
    "run_dsh_operation_host",
]


class OwnedDshOperationHost:
    """Context-managed wrapper retaining the public DSH operation host facade."""

    def __init__(self) -> None:
        self._entered = False
        self._lock = threading.Lock()

    def __enter__(self) -> OwnedDshOperationHost:
        if self._entered:
            raise ValueError("owned DSH host cannot be reopened")
        self._entered = True
        return self

    def run(self, request: Mapping[str, Any], **options: Any) -> dict[str, Any]:
        if not self._entered or not self._lock.acquire(blocking=False):
            raise ValueError("owned DSH host is closed or already running")
        try:
            options.pop("operation_module", None)
            options.pop("cordis", None)
            options.pop("on_notification", None)
            return run_oar_operation_host(
                request,
                host="dsh",
                runtime_id=str(options.pop("runtime_id", "dsh")),
                **options,
            )
        finally:
            self._lock.release()

    def close(self) -> None:
        self._entered = False

    def __exit__(self, *_args: object) -> None:
        self.close()


def run_dsh_operation_host(
    request: Mapping[str, Any],
    *,
    operation_module: Path | None = None,
    **options: Any,
) -> dict[str, Any]:
    """Run one admitted DSH managed-operation Turn via OAR + ``serveMcpTools``."""
    del operation_module
    with OwnedDshOperationHost() as host:
        return host.run(request, **options)
