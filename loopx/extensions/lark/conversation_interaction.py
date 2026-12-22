"""Shared Lark conversation interaction product layer.

Provides one reusable interaction contract for both LoopX 管家 (private / Goal
Topic conversations) and managed group steering:

- fail-open, idempotent reaction lifecycle (`Get` -> `OnIt` -> cleanup);
- canonical Chinese steering outcome feedback copy;
- Markdown reply repair + presentation + verified `post` delivery and in-place
  progress updates;
- verified post-delivery Inbox acknowledgement;
- re-export of managed continuation reply-route normalization.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..managed_delivery import authorized_continuation_reply_routes as authorized_continuation_reply_routes
from .event_inbox import acknowledge_lark_event_inbox
from .inbox_reactions import (
    complete_lark_event_inbox_reactions,
    mark_lark_event_inbox_processing,
    mark_lark_event_inbox_received,
)
from . import inbox_reply as _inbox_reply
from .inbox_reply import (
    CommandRunner,
    SourceAuthorityVerifier,
    reply_lark_event_inbox,
    update_lark_inbox_reply,
)
from .manager_reply_format import repair_manager_reply_text
from .outbound import present_lark_conversation_text

_STEERING_ERROR_FEEDBACK: dict[str, str] = {
    "queue_steering_attachments_unavailable": "本轮调整仅支持文字。原消息和附件保留在 Lark。",
    "live_steering_turn_mismatch": "接收时的回合已结束或切换。原消息保留在 Lark。",
    "live_steering_turn_not_started": "接收时的回合尚未就绪。原消息保留在 Lark。",
    "live_steering_requires_active_turn": "接收消息时没有活动回合。原消息保留在 Lark。",
}
_STEERING_DEFAULT_FEEDBACK = "当前会话无法调整本轮。原消息保留在 Lark。"


def emit_received_feedback(
    *,
    project: str | Path,
    config_path: str | Path,
    event: Mapping[str, Any],
    runner: CommandRunner | None = None,
    fail_open: bool = True,
) -> dict[str, Any]:
    """Emit the configured received (`Get`) reaction for a captured message."""
    effective_runner = runner if runner is not None else _inbox_reply._default_runner
    try:
        return mark_lark_event_inbox_received(
            project=project,
            config_path=config_path,
            event=event,
            runner=effective_runner,
        )
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        if not fail_open:
            raise
        return {
            "operation": "received",
            "status": "feedback_error",
            "ok": False,
            "error": str(exc),
        }


def emit_processing_feedback(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    runner: CommandRunner | None = None,
    fail_open: bool = True,
) -> dict[str, Any]:
    """Transition a captured message reaction to processing (`OnIt`)."""
    effective_runner = runner if runner is not None else _inbox_reply._default_runner
    try:
        return mark_lark_event_inbox_processing(
            project=project,
            config_path=config_path,
            message_id=message_id,
            execute=True,
            runner=effective_runner,
        )
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        if not fail_open:
            raise
        return {
            "operation": "processing",
            "status": "feedback_error",
            "ok": False,
            "error": str(exc),
        }


def finalize_feedback(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    runner: CommandRunner | None = None,
    fail_open: bool = True,
) -> dict[str, Any]:
    """Clear the active processing (`OnIt`) reaction once work settles."""
    effective_runner = runner if runner is not None else _inbox_reply._default_runner
    try:
        return complete_lark_event_inbox_reactions(
            project=project,
            config_path=config_path,
            message_id=message_id,
            execute=True,
            runner=effective_runner,
        )
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        if not fail_open:
            raise
        return {
            "operation": "complete",
            "status": "feedback_error",
            "ok": False,
            "error": str(exc),
        }


def format_steering_feedback_text(
    *,
    action: str,
    error_code: str | None = None,
) -> str:
    """Return canonical Chinese steering status copy shared across Lark surfaces."""
    if action == "delivered":
        return "已送达当前回合。"
    if action == "queued":
        return "已加入当前会话队列，当前回合完成后将自动处理。"
    if action == "unresolved":
        return "送达状态待核实。原消息保留在 Lark。"
    return _STEERING_ERROR_FEEDBACK.get(
        str(error_code or ""),
        _STEERING_DEFAULT_FEEDBACK,
    )


def steering_feedback_finalizes_reactions(*, action: str) -> bool:
    """Keep `OnIt` active for accepted steering; clear it on terminal rejection."""
    return action not in {"delivered", "queued"}


def format_lark_markdown_reply(text: str) -> tuple[str, list[dict[str, object]]]:
    """Repair escaped rich-text artifacts and normalize Markdown for Lark `post`."""
    repaired, repairs = repair_manager_reply_text(text)
    presented = present_lark_conversation_text(repaired)
    return presented, [dict(item) for item in repairs]


def deliver_lark_markdown_reply(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    text: str,
    finalize_reactions: bool = True,
    acknowledge: bool = False,
    record_event_receipt: bool = True,
    delivery_id: str | None = None,
    reply_placement: str | None = None,
    runner: CommandRunner | None = None,
    source_membership_verifier: Callable[[], bool] | None = None,
    source_authority_verifier: SourceAuthorityVerifier | None = None,
    before_send: Callable[[str], Mapping[str, Any]] | None = None,
    delivery_attempt_recorder: Callable[[Mapping[str, str | None]], None] | None = None,
    prior_attempt: Mapping[str, Any] | None = None,
    resume_parts: bool = False,
    fail_open: bool = False,
) -> dict[str, Any]:
    """Format and deliver a Markdown `post` reply, optionally ACKing after verification."""
    effective_runner = runner if runner is not None else _inbox_reply._default_runner
    try:
        formatted_text, repairs = format_lark_markdown_reply(text)
        if prior_attempt is not None:
            result = _inbox_reply.verify_lark_inbox_reply(
                project=project, config_path=config_path, message_id=message_id,
                text=formatted_text, attempt=prior_attempt, delivery_id=delivery_id,
                resume_parts=resume_parts, before_send=before_send,
                reply_placement=reply_placement, runner=effective_runner,
                source_membership_verifier=source_membership_verifier,
                source_authority_verifier=source_authority_verifier,
                finalize_reactions=finalize_reactions, record_event_receipt=record_event_receipt,
            )
        else:
            result = reply_lark_event_inbox(
                project=project,
                config_path=config_path,
                message_id=message_id,
                text=formatted_text,
                content_format="markdown",
                reply_placement=reply_placement,
                delivery_id=delivery_id,
                execute=True,
                runner=effective_runner,
                source_membership_verifier=source_membership_verifier,
                source_authority_verifier=source_authority_verifier,
                before_send=before_send,
                delivery_attempt_recorder=delivery_attempt_recorder,
                short_message_limit=None,
                finalize_reactions=finalize_reactions,
                record_event_receipt=record_event_receipt,
            )
        if repairs:
            result["rich_text_repairs"] = repairs
        reply_verified = bool(result.get("reply_verified") is True)
        if reply_verified and acknowledge:
            if result.get("receipt_persisted") is False:
                return {**result, "source_acknowledged": False}
            try:
                ack = acknowledge_lark_event_inbox(
                    project=project,
                    config_path=config_path,
                    message_ids=[message_id],
                    execute=True,
                )
                result["source_acknowledged"] = bool(
                    ack.get("ok") is True
                    and (
                        int(ack.get("new_count") or 0) >= 1
                        or int(ack.get("already_acknowledged_count") or 0) >= 1
                    )
                )
                result["acknowledge_receipt"] = ack
            except (OSError, RuntimeError, ValueError, KeyError, TypeError):
                if not fail_open:
                    raise
                result["source_acknowledged"] = False
            # Provider verification survives a local ACK failure. A second
            # delivery would repeat the answer rather than repair the ACK.
            if not result["source_acknowledged"]:
                return {**result, "ok": False, "status": "sent_verified_cleanup_pending",
                        "blocker": "lark_inbox_acknowledgement_pending"}
            if finalize_reactions and not result.get("reaction_cleanup_verified"):
                cleanup = finalize_feedback(
                    project=project,
                    config_path=config_path,
                    message_id=message_id,
                    runner=effective_runner,
                    fail_open=True,
                )
                cleanup_ok = bool(cleanup.get("ok") is True)
                result["reaction_cleanup_verified"] = cleanup_ok
                if cleanup_ok and result.get("receipt_persisted") is not False:
                    result["ok"] = True
                    result["status"] = "sent_verified"
                    result["blocker"] = None
        else:
            result.setdefault("source_acknowledged", False)
        return result
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        if not fail_open:
            raise
        return {
            "ok": False,
            "status": "delivery_error",
            "error": str(exc),
            "reply_verified": False,
            "source_acknowledged": False,
        }


def update_lark_progress_reply(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    text: str,
    previous_text: str,
    attempt: Mapping[str, Any],
    before_send: Callable[[str], Any],
    delivery_attempt_recorder: Callable[[Any], None],
    reply_placement: str | None = None,
    finalize_reactions: bool = False,
    require_previous_text_match: bool = False,
    source_membership_verifier: Callable[[], bool] | None = None,
    source_authority_verifier: SourceAuthorityVerifier | None = None,
    runner: CommandRunner | None = None,
    fail_open: bool = False,
) -> dict[str, Any]:
    """Update an existing Markdown `post` progress reply in place."""
    effective_runner = runner if runner is not None else _inbox_reply._default_runner
    try:
        formatted_text, repairs = format_lark_markdown_reply(text)
        result = update_lark_inbox_reply(
            project=project,
            config_path=config_path,
            message_id=message_id,
            text=formatted_text,
            previous_text=previous_text,
            attempt=attempt,
            reply_placement=reply_placement,
            runner=effective_runner,
            source_membership_verifier=source_membership_verifier,
            source_authority_verifier=source_authority_verifier,
            before_send=before_send,
            delivery_attempt_recorder=delivery_attempt_recorder,
            finalize_reactions=finalize_reactions,
            require_previous_text_match=require_previous_text_match,
        )
        if repairs:
            result["rich_text_repairs"] = repairs
        return result
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        if not fail_open:
            raise
        return {
            "ok": False,
            "status": "update_error",
            "error": str(exc),
            "reply_verified": False,
        }
