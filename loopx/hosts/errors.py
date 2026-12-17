"""Host execution errors shared by Core and Workspace."""

from __future__ import annotations

from typing import Any


class CodexChatAgentError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        gate: dict[str, str] | None,
        error_code: str = "host_gate",
        failure_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.gate = gate
        self.error_code = error_code
        self.failure_kind = failure_kind
        self.native_error_info: dict[str, Any] | str | None = None
        self.native_routing_timeout = False
