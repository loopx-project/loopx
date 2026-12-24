"""Bounded recovery and operator escalation for operator-inbox material review pages."""
from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from typing import Any

from ...control_plane.runtime.time import timestamp_age_at_least
from ...control_plane.turn_driver.host_failure import (
    build_host_failure_record,
    host_failure_retry_available,
    normalize_host_failure_record,
)
from ..turn_start import has_proven_turn_start_hook_state_write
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
    if not isinstance(effects, dict) or effects.get("quota_spent") is not False:
        return False
    state_written = effects.get("state_written")
    if state_written is False:
        return True
    return (
        state_written is True
        and effects.get("host_invoked") is False
        and effects.get("scheduler_acknowledged") is False
        and has_proven_turn_start_hook_state_write(native)
    )


def _extract_journal_verified_zero_write_host_failure(turn: Any) -> dict[str, Any] | None:
    """Return normalized host_failure when journal proves zero writes for a host_failure turn."""
    if not isinstance(turn, dict) or turn.get("status") != "completed":
        return None
    response = turn.get("response")
    if not isinstance(response, dict):
        return None
    native = response.get("native_loopx")
    if not isinstance(native, dict) or native.get("status") != "failed":
        return None
    if native.get("result_kind") != "host_failure":
        return None
    effects = native.get("effects")
    if not isinstance(effects, Mapping) or effects.get("quota_spent") is not False:
        return None
    state_written = effects.get("state_written")
    if state_written is not None and not (
        state_written is True and has_proven_turn_start_hook_state_write(native)
    ):
        return None
    observation = native.get("journal_observation")
    if (
        not isinstance(observation, Mapping)
        or observation.get("journal_consistent") is not True
        or observation.get("journal_status") != "failed"
        or observation.get("completed_phases") != []
    ):
        return None
    recorded = observation.get("recorded_effects")
    if not (
        isinstance(recorded, Mapping)
        and recorded.get("state_written") is False
        and recorded.get("quota_spent") is False
    ):
        return None
    try:
        return normalize_host_failure_record(native.get("host_failure"))
    except (ValueError, TypeError, RuntimeError):
        return None


def _is_journal_verified_zero_write_host_failure(turn: Any) -> bool:
    """True when journal proves zero writes and host retry policy allows automatic retry."""
    failure = _extract_journal_verified_zero_write_host_failure(turn)
    if failure is None:
        return False
    try:
        return host_failure_retry_available(failure)
    except (ValueError, TypeError, RuntimeError):
        return False


def _material_review_page_has_zero_side_effects(
    service: Any,
    actor: Mapping[str, Any],
    *,
    page_ref: str,
    drain_limit: int = 20,
    goal_source_fn: Callable[[Any, str], tuple[Any, Any]] = native_goal_source,
) -> bool:
    """Fail-closed check that the bound material-review page is unchanged with zero unacked receipts."""
    goal_id = str(actor.get("goal_id") or "").strip()
    agent_id = str(actor.get("agent_id") or "").strip()
    controller = getattr(service, "controller", None)
    if controller is None or getattr(controller, "registry_path", None) is None or not goal_id:
        return False
    bounded_limit = max(1, min(int(drain_limit), 100))
    try:
        from ...cli_commands.lark_inbox import capture_material_review_work_lane

        registry_path, _ = goal_source_fn(controller, goal_id)
        captured = capture_material_review_work_lane(
            registry_path=registry_path,
            goal_id=goal_id,
            agent_id=agent_id,
            page_ref=page_ref,
            limit=bounded_limit,
        )
    except (OSError, ValueError):
        return False
    if not isinstance(captured, dict) or "error" in captured:
        return False
    page = captured.get("page")
    if not isinstance(page, dict) or page.get("material_review_page_ref") != page_ref:
        return False
    unacked = captured.get("unacked")
    return isinstance(unacked, list) and len(unacked) == 0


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
    backoff_seconds: int | None = None,
) -> bool:
    if backoff_seconds is not None:
        return timestamp_age_at_least(turn.get("completed_at"), backoff_seconds, now=now)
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
    zero_inbox_effects_fn: Callable[[], bool] | None = None,
) -> str | None:
    base_op = "material-review." + hashlib.sha256(page_ref.encode()).hexdigest()[:40]
    first = store.turn_for_client(session, "managed." + base_op)
    if first is None:
        return base_op
    inbox_clean: bool | None = None

    def _check_inbox_clean() -> bool:
        nonlocal inbox_clean
        if zero_inbox_effects_fn is None:
            return False
        if inbox_clean is None:
            inbox_clean = bool(zero_inbox_effects_fn())
        return inbox_clean

    def _evaluate_host_failure(
        turn: Any,
        *,
        prior_host_attempts: int,
    ) -> tuple[str, dict[str, Any] | None]:
        failure = _extract_journal_verified_zero_write_host_failure(turn)
        if failure is None:
            return "none", None
        if failure.get("retryable") is not True:
            return "non_retryable", failure
        total_attempts = prior_host_attempts + int(failure["attempt"])
        try:
            effective = build_host_failure_record(str(failure["kind"]), attempt=total_attempts)
            allowed = host_failure_retry_available(effective)
        except (ValueError, TypeError, RuntimeError):
            return "none", None
        if not allowed:
            return "exhausted", effective
        return "retryable", effective

    latest = first
    cumulative_host_attempts = 0
    for attempt in range(1, MAX_MATERIAL_REVIEW_RECOVERY_ATTEMPTS + 1):
        host_backoff: int | None = None
        if _is_zero_write_material_review_failure(latest):
            recoverable = True
        else:
            host_state, effective_failure = _evaluate_host_failure(
                latest,
                prior_host_attempts=cumulative_host_attempts,
            )
            if host_state == "retryable" and effective_failure is not None:
                if not _check_inbox_clean():
                    _raise_unknown_effects_blocked(page_ref)
                recoverable = True
                retry_policy = effective_failure.get("retry")
                if isinstance(retry_policy, Mapping) and isinstance(retry_policy.get("backoff_seconds"), int):
                    host_backoff = int(retry_policy["backoff_seconds"])
                cumulative_host_attempts = int(effective_failure["attempt"])
            elif host_state == "exhausted":
                if not _check_inbox_clean():
                    _raise_unknown_effects_blocked(page_ref)
                raise MaterialReviewRecoveryExhaustedError(
                    "operator inbox material review page exhausted bounded recovery attempts without settlement; "
                    "inspect existing inbox receipts and complete ACK manually",
                    page_ref=page_ref,
                    error_code=MATERIAL_REVIEW_RECOVERY_EXHAUSTED_ERROR_CODE,
                )
            else:
                recoverable = False
        if not recoverable:
            if _is_non_retryable_material_review_failure(latest):
                _raise_unknown_effects_blocked(page_ref)
            return None
        recovery_op = f"{base_op}.recovery" if attempt == 1 else f"{base_op}.recovery.{attempt}"
        recorded = store.turn_for_client(session, "managed." + recovery_op)
        if recorded is None:
            if cooldown_fn is _past_material_review_recovery_cooldown:
                ready = cooldown_fn(latest, attempt=attempt, now=now, backoff_seconds=host_backoff)
            else:
                ready = cooldown_fn(latest, attempt=attempt, now=now)
            if not ready:
                return None
            return recovery_op
        latest = recorded
    if not _is_zero_write_material_review_failure(latest):
        host_state, _ = _evaluate_host_failure(
            latest,
            prior_host_attempts=cumulative_host_attempts,
        )
        if not (host_state in ("retryable", "exhausted") and _check_inbox_clean()):
            if _is_non_retryable_material_review_failure(latest):
                _raise_unknown_effects_blocked(page_ref)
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
