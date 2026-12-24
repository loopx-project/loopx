"""Zero-dependency settlement replay/monitor phase enums shared by cold control-plane paths."""

from __future__ import annotations

from enum import StrEnum


class ReceiptBoundMonitorPhase(StrEnum):
    POLL_DUE = "poll_due"
    SETTLEMENT_PENDING = "settlement_pending"
    SETTLED = "settled"


class ReceiptBoundReplayPhase(StrEnum):
    OPEN = "open"
    SETTLEMENT_PENDING = "settlement_pending"
    SETTLED = "settled"


# Compatibility alias for callers that predate ordinary-completion replay.
ReceiptBoundTerminalPhase = ReceiptBoundReplayPhase
