"""Dispatch managed DSH operations to the explicitly selected transport."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...hosts.dsh.native_operation import DSH_OPERATION_TRANSPORT, NativeDshOperationHost
from .oar_operation_host import run_oar_operation_host

__all__ = [
    "DSH_OPERATION_TRANSPORT",
    "OwnedDshOperationHost",
    "run_dsh_operation_host",
]


class OwnedDshOperationHost(NativeDshOperationHost):
    """Keep the native connection across Turns when a module is selected."""

    def _run(self, request: Mapping[str, Any], **options: Any) -> dict[str, Any]:
        if options.get("operation_module") is not None:
            return super()._run(request, **options)
        if self.connection is not None:
            raise ValueError("an owned DSH connection cannot switch transport")
        options.pop("operation_module", None)
        if options.pop("cordis", None) is not None or options.pop("on_notification", None) is not None:
            raise ValueError("custom Cordis patches and SDK callbacks require a native DSH operation module")
        return run_oar_operation_host(
            request, host="dsh", runtime_id=options.pop("runtime_id", "dsh"), **options,
        )


def run_dsh_operation_host(
    request: Mapping[str, Any], *, operation_module: Path | None = None, **options: Any,
) -> dict[str, Any]:
    """Run one admitted Turn on the selected DSH transport."""
    with OwnedDshOperationHost() as host:
        return host.run(request, operation_module=operation_module, **options)
