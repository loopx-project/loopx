"""Zero-dependency recovery type definitions shared by cold turn-driver paths."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

CLI_START_REPLAY_GUIDANCE = "Use --resume-turn-instance-id to inspect or recover the original Turn."

TaskValidator = Callable[
    [Mapping[str, Any], Mapping[str, Any]],
    Mapping[str, Any],
]

SessionBindingResolver = Callable[
    [Mapping[str, Any]],
    Mapping[str, Any] | None,
]


@dataclass(frozen=True)
class CliStartReplay:
    turn_key: str
    identity: Mapping[str, object]
    start_sha256: str

    def require_plan(self, plan: object) -> None:
        from ..quota.error_codes import HeartbeatReceiptIdentityConflictError

        if not isinstance(plan, Mapping) or not plan.get("cli_start_sha256"):
            raise ValueError(f"The original CLI start cannot be verified. {CLI_START_REPLAY_GUIDANCE}")
        transaction = plan.get("transaction")
        if not isinstance(transaction, Mapping) or transaction.get("turn_key") != self.turn_key:
            raise HeartbeatReceiptIdentityConflictError("Host dispatch key and Turn journal disagree")
        settlement = transaction.get("settlement_plan")
        if not isinstance(settlement, Mapping) or settlement.get("identity") != self.identity:
            raise HeartbeatReceiptIdentityConflictError("Host dispatch journal and Turn receipt disagree")
        if plan["cli_start_sha256"] != self.start_sha256:
            raise HeartbeatReceiptIdentityConflictError(
                f"This Turn instance belongs to a different CLI invocation. {CLI_START_REPLAY_GUIDANCE}"
            )


@dataclass(frozen=True)
class TurnRecoveryAssessment:
    """One typed decision plus the request and provider check it consumed."""

    inspection: dict[str, object]
    decision: dict[str, Any]
    request: dict[str, Any]
    error: ValueError | None
