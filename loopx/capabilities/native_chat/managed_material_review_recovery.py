"""Bounded recovery and operator escalation for operator-inbox material review pages."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from typing import Any

from ...control_plane.runtime.time import timestamp_age_at_least
from .steward_commands import native_goal_source
from .steward_monitor_turns import (
    ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS,
    _past_precommit_cooldown,
)

MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS = 3
MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE = "material_review_recovery_exhausted"
MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE = "material_review_unknown_effects_blocked"


class MaterialReviewRecoveryExhaustedError(RuntimeError):
    """Raised when material-review recovery cannot safely continue without operator action."""

    def __init__(
        self,
        message: str,
        *,
        page_ref: str,
        recovery_message_id: str | None = None,
        error_code: str = MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.page_ref = page_ref
        self.recovery_message_id = recovery_message_id


def _is_zero_write_material_review_failure(turn: Any) -> bool:
    if not isinstance(turn, dict) or turn.get("status") != "completed":
        return False
    response = turn.get("response")
    if not isinstance(response, dict):
        return False
    native = response.get("native_loopx")
    if not isinstance(native, dict) or native.get("status") != "failed":
        return False
    effects = native.get("effects")
    return (
        isinstance(effects, dict)
        and effects.get("state_written") is False
        and effects.get("quota_spent") is False
    )


def _is_non_retryable_material_review_failure(turn: Any) -> bool:
    if not isinstance(turn, dict) or _is_zero_write_material_review_failure(turn):
        return False
    status = turn.get("status")
    if status == "failed":
        return True
    if status != "completed":
        return False
    response = turn.get("response")
    if not isinstance(response, dict):
        return False
    native = response.get("native_loopx")
    return isinstance(native, dict) and native.get("status") == "failed"


def _raise_unknown_effects_blocked(page_ref: str) -> None:
    raise MaterialReviewRecoveryExhaustedError(
        "operator inbox material review failed with unknown or non-zero effects; "
        "automatic retry stopped to prevent duplicate replies; inspect existing "
        "inbox receipts and complete review/ACK manually",
        page_ref=page_ref,
        error_code=MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE,
    )


def _past_material_review_recovery_cooldown(
    turn: Any,
    *,
    attempt: int,
    now: float | None = None,
) -> bool:
    if attempt <= 1:
        return _past_precommit_cooldown(turn, now)
    cooldown = ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS * (2 ** (attempt - 1))
    return timestamp_age_at_least(turn.get("completed_at"), cooldown, now=now)


def _resolve_material_review_operation_id(
    store: Any,
    session: str,
    page_ref: str,
    *,
    now: float | None = None,
    cooldown_fn: Callable[..., bool] = _past_material_review_recovery_cooldown,
) -> str | None:
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    first = store.turn_for_client(session, "managed." + base_op)
    if first is None:
        return base_op
    latest = first
    for attempt in range(1, MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS + 1):
        if _is_non_retryable_material_review_failure(latest):
            _raise_unknown_effects_blocked(page_ref)
        if not _is_zero_write_material_review_failure(latest):
            return None
        recovery_op = f"{base_op}.recovery" if attempt == 1 else f"{base_op}.recovery.{attempt}"
        recorded = store.turn_for_client(session, "managed." + recovery_op)
        if recorded is None:
            if not cooldown_fn(latest, attempt=attempt, now=now):
                return None
            return recovery_op
        latest = recorded
    if _is_non_retryable_material_review_failure(latest):
        _raise_unknown_effects_blocked(page_ref)
    if not _is_zero_write_material_review_failure(latest):
        return None
    if not cooldown_fn(
        latest, attempt=MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS + 1, now=now
    ):
        return None
    raise MaterialReviewRecoveryExhaustedError(
        "operator inbox material review page exhausted bounded recovery attempts without settlement; "
        "inspect existing inbox receipts and complete ACK manually",
        page_ref=page_ref,
        error_code=MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE,
    )


def _material_review_recovery_notice_id(page_ref: str) -> str:
    return "material_review_recovery_exhausted." + hashlib.sha256(page_ref.encode()).hexdigest()[:24]


def _record_material_review_recovery_exhausted_notice(
    service: Any,
    actor: dict[str, Any],
    *,
    session: str,
    page_ref: str,
    drain_limit: int = 20,
    error_code: str = MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE,
    goal_source_fn: Callable[..., tuple[Any, Any]] = native_goal_source,
) -> str | None:
    """Project an idempotent, operator-readable ACK recovery notice into session history."""
    store = getattr(service, "store", None)
    if store is None or not callable(getattr(store, "append_message", None)):
        return None
    notice_id = _material_review_recovery_notice_id(page_ref)
    messages_fn = getattr(store, "messages", None)
    if callable(messages_fn):
        try:
            for existing in messages_fn(session):
                if isinstance(existing, dict) and existing.get("message_id") == notice_id:
                    return notice_id
        except (OSError, ValueError):
            pass
    goal_id = str(actor.get("goal_id") or "").strip()
    agent_id = str(actor.get("agent_id") or "").strip()
    bounded_limit = max(1, min(int(drain_limit), 100))
    receipt_rows: list[str] = []
    verified_unacked_ids: list[str] = []
    pending_ids: list[str] = []
    controller = getattr(service, "controller", None)
    if controller is not None and getattr(controller, "registry_path", None) is not None and goal_id:
        try:
            from ...cli_commands.lark_inbox import capture_material_review_work_lane

            registry_path, _ = goal_source_fn(controller, goal_id)
            captured = capture_material_review_work_lane(
                registry_path=registry_path, goal_id=goal_id, agent_id=agent_id,
                page_ref=page_ref, limit=bounded_limit,
            )
            page = captured.get("page") if isinstance(captured.get("page"), dict) else {}
            pending_ids = [
                str(item["message_id"]) for item in (page.get("items") or [])
                if isinstance(item, dict) and item.get("message_id")
            ]
            for row in captured.get("unacked") or []:
                if isinstance(row, Mapping) and row.get("message_id"):
                    mid = str(row["message_id"])
                    verified_unacked_ids.append(mid)
                    receipt_rows.append(f"{mid} ({row.get('receipt_kind') or 'verified'})")
        except (OSError, ValueError):
            pass
    verified_set = set(verified_unacked_ids)
    unreviewed_ids = [mid for mid in pending_ids if mid not in verified_set]
    if error_code == MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE:
        header = (
            f"Blocked (`{MATERIAL_REVIEW_UNKNOWN_EFFECTS_ERROR_CODE}`): operator-inbox material review "
            "failed with unknown or non-zero effects; automatic retry stopped to prevent duplicate replies."
        )
    else:
        header = (
            f"Blocked (`{MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE}`): bounded operator-inbox material review "
            f"recovery exhausted ({MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS} retries) without ACK settlement."
        )
    lines = [
        header,
        f"- Original page ref: `{page_ref}`",
    ]
    if receipt_rows:
        lines.append(
            "- Existing verified receipts awaiting ACK only (do NOT re-send duplicate replies): "
            + ", ".join(receipt_rows)
        )
    if unreviewed_ids:
        lines.append(
            "- Remaining unreviewed message IDs on original page (review before ACK): "
            + ", ".join(unreviewed_ids)
        )
    elif not receipt_rows and pending_ids:
        lines.append("- Pending message IDs on original page: " + ", ".join(pending_ids))
    if goal_id and agent_id:
        lines.append(
            f"- Authorized readback: `loopx lark-inbox drain --goal-id {goal_id} --agent-id {agent_id} "
            f"--limit {bounded_limit} --expect-material-page {page_ref}`"
        )
        if verified_unacked_ids:
            ack_flags = " ".join(f"--message-id {mid}" for mid in verified_unacked_ids)
            lines.append(
                f"- Authorized ACK for verified receipts only (no duplicate reply): "
                f"`loopx lark-inbox ack --goal-id {goal_id} --agent-id {agent_id} {ack_flags} --execute`"
            )
    store.append_message(
        session,
        role="agent",
        text="\n".join(lines),
        origin="native_loopx",
        message_id=notice_id,
    )
    return notice_id
