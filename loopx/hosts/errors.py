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
        oar_code: str | None = None,
        resume_cwd_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.gate = gate
        self.error_code = error_code
        self.failure_kind = failure_kind
        self.oar_code = oar_code
        self.resume_cwd_reason = resume_cwd_reason
        self.native_error_info: dict[str, Any] | str | None = None
        self.native_routing_timeout = False


# The executor refused the session's model: an account that cannot serve it, or
# a client too old for it. A configuration to repair, not a transient fault, so
# it is not a transport-retry candidate and its reply names the repair.
UNSUPPORTED_MODEL_ERROR_CODE = "unsupported_model"
UNSUPPORTED_MODEL_SUMMARY = "执行器当前不支持会话所选的模型，本轮未完成。"
UNSUPPORTED_MODEL_NEXT_ACTION = "为该执行器换一个当前账户可用的模型，或修正它的默认模型后再继续；本次请求不会自动重放。"
