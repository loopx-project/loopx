from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ...control_plane.collaboration.action_store import (
    AUTHENTICATED_LARK_CARD_CALLBACK,
    HUMAN_ACTOR_CLASS,
    ActionConflictError,
    ChatActionStore,
)
from ...control_plane.effect_runtime import effect_runtime_result
from ...file_lock import exclusive_file_lock
from ...extensions.runtime import (
    default_extension_state_file,
    execute_extension_runtime_binding,
    resolve_extension_binding,
)
from .card_callback import (
    callback_card_content_matches,
    callback_timestamp,
    operator_membership_verified,
    patch_result_card,
    read_callback_card_content,
    update_callback_card,
)
from ...control_plane.collaboration.operation_delivery_journal import OperationDeliveryJournal
from .goal_channel_contracts import operation_packet
from .goal_channel_delivery_contract import (
    goal_channel_binding_digest,
    goal_channel_delivery_route,
)
from .goal_channel_message_delivery import (
    GoalChannelDeliveryStageError,
    GoalChannelMessageDeliverySession,
    resolve_bound_goal_channel,
)
from .identity_shapes import LARK_MESSAGE_ID_SEARCH, require_card_callback_identity
from .cli_transport import CommandRunner, default_subprocess_runner


OPERATION_CARD_ACTION_SCHEMA_VERSION = "loopx_operation_card_action_v0"
OPERATION_CALLBACK_RECEIPT_SCHEMA_VERSION = "lark_operation_callback_receipt_v0"
OPERATION_EXECUTOR_CAPABILITY_ID = "human-confirmed-operation-executor"


def _digest(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


# One scan decides every entity, so no escape rule can consume another rule's
# output: the previous sequential form re-escaped the ``#`` inside entities it
# had just produced (``*`` -> ``&&#35;42;``) and inside ``html.escape``'s
# ``&#x27;``. Named entities keep the ``html.escape(quote=True)`` spelling;
# Lark markdown metacharacters use single-pass numeric references. Output for
# the reachable identifier charset (no metacharacter except ``_``) stays
# byte-identical to the sequential form (#9108).
_CARD_TEXT_ENTITIES = {
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#x27;",
    "*": "&#42;",
    "~": "&#126;",
    "[": "&#91;",
    "]": "&#93;",
    "(": "&#40;",
    ")": "&#41;",
    "#": "&#35;",
    "_": "&#95;",
}
_CARD_TEXT_ESCAPE_PATTERN = re.compile(r"[&<>\"'*~\[\]()#_]")


def _card_text(value: object) -> str:
    text = str(value or "").strip()
    return _CARD_TEXT_ESCAPE_PATTERN.sub(
        lambda match: _CARD_TEXT_ENTITIES[match.group()], text
    )


def _proposal_operation(
    proposal: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    parameters = proposal.get("normalized_parameters")
    operation = proposal.get("operation")
    if (
        proposal.get("action_kind") != "operation.execute"
        or not isinstance(parameters, dict)
        or not isinstance(operation, dict)
    ):
        raise ValueError("typed operation proposal is unavailable")
    return parameters, operation


def _field_markdown(fields: list[Mapping[str, Any]]) -> str:
    return "\n".join(
        f"**{_card_text(field.get('label'))}**\n{_card_text(field.get('value'))}"
        for field in fields
    )


def _operation_review_frame(
    proposal: Mapping[str, Any], *, now_ms: int | None = None
) -> dict[str, Any]:
    """Read provider-neutral operation presentation semantics from TypeScript."""

    plan = effect_runtime_result(
        "presentation.action_review_plan.compile",
        {"proposal": proposal, **({"now_ms": now_ms} if now_ms is not None else {})},
    )
    if not isinstance(plan, Mapping):
        raise ValueError("operation review plan is unavailable")
    frame = plan.get("operationFrame")
    if (
        not isinstance(frame, Mapping)
        or frame.get("schemaVersion") != "operation_review_frame_v0"
        or frame.get("operationId") != proposal.get("proposal_id")
    ):
        raise ValueError("operation review frame is unavailable")
    return dict(frame)


def _result_delivery_stage(proposal: Mapping[str, Any]) -> dict[str, str]:
    parameters, operation = _proposal_operation(proposal)
    if (parameters.get("executor") or {}).get("kind") not in {
        "agent_session",
        "managed_turn",
    }:
        return {}
    return {
        "outcome_stage": "reconciled"
        if operation.get("reconciliation") is not None
        else "initial"
    }


def _result_delivery_current(proposal: Mapping[str, Any]) -> bool:
    _parameters, operation = _proposal_operation(proposal)
    delivery = operation.get("result_delivery")
    return isinstance(delivery, Mapping) and all(
        delivery.get(key) == value
        for key, value in _result_delivery_stage(proposal).items()
    )


def build_goal_channel_operation_card(
    proposal: Mapping[str, Any],
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    frame = _operation_review_frame(proposal, now_ms=now_ms)
    if frame.get("kind") != "confirmation":
        raise ActionConflictError("operation is not awaiting confirmation")
    projection = frame.get("content")
    if not isinstance(projection, Mapping):
        raise ValueError("operation projection is unavailable")
    fields = projection.get("fields")
    if not isinstance(fields, list) or not all(
        isinstance(item, Mapping) for item in fields
    ):
        raise ValueError("operation projection fields are unavailable")
    action_base = {
        "schema_version": OPERATION_CARD_ACTION_SCHEMA_VERSION,
        "operation_id": frame["operationId"],
        "confirmation_digest": frame["confirmationDigest"],
    }
    simulated = frame.get("simulated") is True
    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "default",
            "enable_forward": False,
            "summary": {"content": str(projection["title"])},
        },
        "header": {
            "title": {"tag": "plain_text", "content": str(projection["title"])},
            "subtitle": {
                "tag": "plain_text",
                "content": str(projection["subtitle"]),
            },
            "template": "orange",
            "icon": {"tag": "standard_icon", "token": "approval_colorful"},
            "text_tag_list": [
                {
                    "tag": "text_tag",
                    "text": {
                        "tag": "plain_text",
                        "content": "SIMULATION" if simulated else "待确认",
                    },
                    "color": "yellow" if simulated else "orange",
                }
            ],
        },
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 20px 12px",
            "vertical_spacing": "12px",
            "elements": [
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "background_style": "orange-50",
                            "padding": "12px",
                            "vertical_spacing": "2px",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": (
                                        "**请求摘要**\n"
                                        f"{_card_text(projection['focus'])}"
                                    ),
                                }
                            ],
                        }
                    ],
                },
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "background_style": "grey-50",
                            "padding": "12px",
                            "vertical_spacing": "4px",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": _field_markdown(fields),
                                }
                            ],
                        }
                    ],
                },
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "background_style": "red-50",
                            "padding": "12px",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": (
                                        "**确认边界**\n"
                                        f"{_card_text(projection['warning'])}"
                                    ),
                                }
                            ],
                        }
                    ],
                },
                {
                    "tag": "column_set",
                    "flex_mode": "bisect",
                    "horizontal_spacing": "12px",
                    "columns": [
                        {
                            "tag": "column",
                            "elements": [
                                {
                                    "tag": "button",
                                    "text": {
                                        "tag": "plain_text",
                                        "content": "确认模拟执行"
                                        if simulated
                                        else "继续并二次确认",
                                    },
                                    "type": "primary_filled",
                                    "width": "fill",
                                    "behaviors": [
                                        {
                                            "type": "callback",
                                            "value": {
                                                **action_base,
                                                "decision": "confirm",
                                            },
                                        }
                                    ],
                                    **(
                                        {}
                                        if simulated
                                        else {
                                            "confirm": {
                                                "title": {
                                                    "tag": "plain_text",
                                                    "content": "确认这个精确请求？",
                                                },
                                                "text": {
                                                    "tag": "plain_text",
                                                    "content": (
                                                        "这是第二步确认；提交后修改任何条款"
                                                        "都需要创建新请求。"
                                                    ),
                                                },
                                            }
                                        }
                                    ),
                                }
                            ],
                        },
                        {
                            "tag": "column",
                            "elements": [
                                {
                                    "tag": "button",
                                    "text": {"tag": "plain_text", "content": "拒绝"},
                                    "type": "danger",
                                    "width": "fill",
                                    "behaviors": [
                                        {
                                            "type": "callback",
                                            "value": {
                                                **action_base,
                                                "decision": "reject",
                                            },
                                        }
                                    ],
                                }
                            ],
                        },
                    ],
                },
            ],
        },
    }


def _submitted_confirmation_card(proposal: Mapping[str, Any]) -> dict[str, Any]:
    """Rebuild the immutable submitted card after the operation has advanced."""

    operation = proposal.get("operation")
    if not isinstance(operation, Mapping):
        raise ValueError("typed operation envelope is unavailable")
    if operation.get("lifecycle_state") == "awaiting_confirmation":
        return build_goal_channel_operation_card(proposal)
    replay = deepcopy(dict(proposal))
    replay_operation = replay.get("operation")
    if not isinstance(replay_operation, dict):
        raise ValueError("typed operation envelope is unavailable")
    replay_operation["lifecycle_state"] = "awaiting_confirmation"
    return build_goal_channel_operation_card(replay)


def build_goal_channel_operation_result_card(
    proposal: Mapping[str, Any],
) -> dict[str, Any]:
    frame = _operation_review_frame(proposal)
    if frame.get("kind") not in {"result", "pending"}:
        raise ActionConflictError("operation outcome is not available")
    projection = frame.get("content")
    if not isinstance(projection, Mapping):
        raise ValueError("operation result projection is unavailable")
    result_kind = frame.get("resultKind")
    pending = frame.get("kind") == "pending"
    unknown = result_kind == "unknown"
    not_executed = result_kind == "not_executed"
    cancelled = result_kind == "cancelled"
    rejected = result_kind == "rejected"
    simulated = result_kind == "simulation_completed"
    template = (
        "orange"
        if pending or unknown or not_executed or cancelled
        else "red"
        if rejected
        else "green"
    )
    result_label = (
        "已确认，原宿主身份认证尚未接通"
        if pending
        else "结果未知，须核对原操作，不可重复提交"
        if unknown
        else "已结束，未执行"
        if not_executed
        else "确认请求已取消，未执行"
        if cancelled
        else "已拒绝"
        if rejected
        else "模拟完成"
        if simulated
        else "已完成"
    )
    if pending and frame.get("executionState") == "consumed_outcome_pending":
        result_label = "执行授权已消费，等待真实结果"
    elif pending and frame.get("executionState") == "managed_turn_pending":
        result_label = "已确认，等待绑定的受管回合；尚未执行"
    elif pending and frame.get("executionState") == "managed_turn_started":
        result_label = "原生续接已接受；授权仍待消费，尚无执行结果"
    summary = str(frame.get("summary") or result_label)
    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "default",
            "enable_forward": False,
            "summary": {"content": f"{projection['title']} · {result_label}"},
        },
        "header": {
            "title": {"tag": "plain_text", "content": str(projection["title"])},
            "subtitle": {
                "tag": "plain_text",
                "content": str(projection["subtitle"]),
            },
            "template": template,
            "icon": {"tag": "standard_icon", "token": "approval_colorful"},
            "text_tag_list": [
                {
                    "tag": "text_tag",
                    "text": {"tag": "plain_text", "content": result_label},
                    "color": "orange"
                    if pending or unknown or not_executed or cancelled
                    else "red"
                    if rejected
                    else "green",
                }
            ],
        },
        "body": {
            "direction": "vertical",
            "padding": "12px 12px 20px 12px",
            "vertical_spacing": "12px",
            "elements": [
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "background_style": f"{template}-50",
                            "padding": "12px",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": f"**{result_label}**\n{_card_text(summary)}",
                                }
                            ],
                        }
                    ],
                },
                {
                    "tag": "column_set",
                    "flex_mode": "none",
                    "columns": [
                        {
                            "tag": "column",
                            "width": "weighted",
                            "weight": 1,
                            "background_style": "grey-50",
                            "padding": "12px",
                            "elements": [
                                {
                                    "tag": "markdown",
                                    "content": (
                                        f"**Operation**\n{frame['operationId']}\n"
                                        f"**Digest**\n{frame['confirmationDigest'][:16]}…"
                                    ),
                                    "text_size": "notation",
                                }
                            ],
                        }
                    ],
                },
            ],
        },
    }


def deliver_goal_channel_operation_card(
    *,
    proposal_id: str,
    action_store_root: Path,
    runtime_root: Path,
    binding_path: Path,
    target_path: Path,
    expected_goal_id: str | None = None,
    execute: bool = False,
    runner: CommandRunner = default_subprocess_runner,
    executor_binding_resolver: (
        Callable[[Mapping[str, Any], Path], Mapping[str, Any]] | None
    ) = None,
) -> dict[str, Any]:
    delivery_journal = OperationDeliveryJournal(runtime_root)
    store = ChatActionStore(action_store_root, operation_delivery_journal=delivery_journal)
    proposal = store.load(proposal_id)
    if proposal is None:
        raise ValueError("typed operation proposal was not found")
    parameters, operation = _proposal_operation(proposal)
    if operation.get("lifecycle_state") != "awaiting_confirmation":
        raise ActionConflictError("operation is not awaiting confirmation")
    goal_id = str(parameters["goal_id"])
    if expected_goal_id is not None and goal_id != expected_goal_id:
        raise ActionConflictError("operation proposal belongs to another goal")
    confirmed_operation_executor(parameters, runtime_root, executor_binding_resolver)
    agent_id = str(parameters["agent_id"])
    binding = resolve_bound_goal_channel(
        binding_path=binding_path,
        target_path=target_path,
        goal_id=goal_id,
        agent_id=agent_id,
    )
    route = goal_channel_delivery_route(goal_id, lambda _goal_id: binding)
    card = build_goal_channel_operation_card(
        proposal, now_ms=int(datetime.now(timezone.utc).timestamp() * 1000)
    )
    card_digest = _digest(card)
    key = str(operation["confirmation_digest"])
    delivery_binding = {
        "provider": "lark",
        "chat_id": route["chat_id"],
        "app_id": route["bot_app_id"],
        "binding_digest": goal_channel_binding_digest(binding),
        "card_digest": card_digest,
    }
    prior_delivery = operation.get("delivery")
    dispatch = store.operation_delivery_dispatch(proposal)
    delivery_evidence = prior_delivery if prior_delivery is not None else dispatch
    prior_message_id = None
    if delivery_evidence is not None:
        prior_message_id = delivery_evidence.get("message_id") if isinstance(delivery_evidence, Mapping) else None
        if (
            not isinstance(delivery_evidence, Mapping)
            or prior_delivery is not None and prior_message_id is None
            or prior_message_id is not None and (
                not isinstance(prior_message_id, str) or not LARK_MESSAGE_ID_SEARCH.fullmatch(prior_message_id)
            )
            or any(delivery_evidence.get(field) != value for field, value in delivery_binding.items())
        ):
            raise GoalChannelDeliveryStageError(
                "The recorded operation card belongs to a different delivery binding",
                blocker="delivery_receipt_conflict",
                failure_stage="prepare_delivery_transaction",
            )
    if not execute:
        return operation_packet(
            ok=True,
            goal_id=goal_id,
            operation="deliver_operation_card",
            execute=False,
            status="pending_execution",
            public_summary="validated one exact operation card for Goal Channel delivery",
            idempotency_key=key,
            receipt_id=proposal_id,
            details={
                "operation_id": proposal_id,
                "confirmation_digest": key,
                "card_digest": card_digest,
                "simulation": parameters["projection"]["simulated"] is True,
                "executor_preflight_verified": True,
            },
        )

    def resolve_current() -> Mapping[str, Any]:
        return resolve_bound_goal_channel(
            binding_path=binding_path,
            target_path=target_path,
            goal_id=goal_id,
            agent_id=agent_id,
        )

    attempt_id: str | None = None

    def reserve_dispatch() -> None:
        nonlocal attempt_id
        try:
            attempt_id = store.start_operation_delivery(proposal_id, confirmation_digest=key, binding=delivery_binding)
        except ActionConflictError as exc:
            raise GoalChannelDeliveryStageError(
                "Goal Channel operation delivery requires reconciliation before sending",
                blocker="delivery_outcome_unknown",
                failure_stage="prepare_delivery_transaction",
                external_write_performed=None,
            ) from exc

    session = GoalChannelMessageDeliverySession(
        goal_id=goal_id,
        binding=binding,
        binding_lock_path=binding_path,
        target_lock_path=target_path,
        history_start_at=str(proposal["created_at"]),
        resolve_current_binding=resolve_current,
        runner=runner,
        before_send=reserve_dispatch,
    )
    if session.verify(route) is not True:
        raise GoalChannelDeliveryStageError(
            "Goal Channel sender identity could not be verified",
            blocker="sender_identity_unverified",
            failure_stage="verify_sender_identity",
        )
    # Identity verification can cross the deadline. Fresh delivery uses the
    # shared TS expiry guard; historical callback reconstruction stays timeless.
    build_goal_channel_operation_card(
        proposal, now_ms=int(datetime.now(timezone.utc).timestamp() * 1000)
    )
    try:
        sent = dict(session.send(card, key, route, receipt_message_id=prior_message_id))
    except GoalChannelDeliveryStageError as exc:
        if attempt_id is not None and exc.no_write_evidence is not None:
            try:
                delivery_journal.record_rejection(proposal, attempt_id, exc.no_write_evidence)
            except (ActionConflictError, OSError, ValueError) as record_error:
                raise GoalChannelDeliveryStageError(
                    "Goal Channel could not preserve the send rejection",
                    blocker="delivery_receipt_write_failed",
                    failure_stage="record_delivery_rejection",
                    external_write_performed=None,
                ) from record_error
        raise
    message_id = str(sent.get("message_id") or "")
    if sent.get("external_write_performed") is True:
        try:
            delivery_journal.record_locator(proposal, message_id, attempt_id=attempt_id)
        except (ActionConflictError, KeyError, OSError, ValueError) as exc:
            raise GoalChannelDeliveryStageError(
                "Goal Channel accepted the operation card but its locator could not be saved",
                blocker="delivery_receipt_write_failed",
                failure_stage="record_delivery_locator",
                external_write_performed=True,
            ) from exc
    try:
        observed = dict(session.readback(message_id))
    except Exception as exc:
        raise GoalChannelDeliveryStageError(
            "operation card delivery outcome is unknown after the provider write",
            blocker="delivery_outcome_unknown",
            failure_stage="read_operation_card",
            external_write_performed=None,
        ) from exc
    if not (
        observed.get("verified") is True
        and observed.get("message_id") == message_id
        and observed.get("chat_id") == route["chat_id"]
        and observed.get("sender_app_id") == route["bot_app_id"]
    ):
        return operation_packet(
            ok=False,
            goal_id=goal_id,
            operation="deliver_operation_card",
            execute=True,
            status="readback_unverified",
            public_summary="operation card delivery lacked exact native readback",
            external_write_performed=sent.get("external_write_performed") is True,
            readback_verified=False,
            idempotency_key=key,
            receipt_id=proposal_id,
            blocker="readback_unverified",
        )
    try:
        store.record_operation_delivery(
            proposal_id,
            delivery={
                **delivery_binding,
                "message_id": message_id,
                "delivered_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        store.record_operation_delivery_snapshot(
            proposal_id,
            submitted_card=card,
        )
    except Exception as exc:
        raise GoalChannelDeliveryStageError(
            "operation card was delivered but its receipt could not be recorded",
            blocker="delivery_receipt_write_failed",
            failure_stage="record_delivery_receipt",
            external_write_performed=None,
        ) from exc
    return operation_packet(
        ok=True,
        goal_id=goal_id,
        operation="deliver_operation_card",
        execute=True,
        status="awaiting_confirmation",
        public_summary="delivered one exact operation card with native readback",
        external_write_performed=sent.get("external_write_performed") is True,
        readback_verified=True,
        idempotency_key=key,
        receipt_id=proposal_id,
        details={
            "operation_id": proposal_id,
            "confirmation_digest": key,
            "card_digest": card_digest,
            "semantic_dedupe_status": sent.get("semantic_dedupe_status"),
            "executor_preflight_verified": True,
        },
    )


def _callback_action(event: Mapping[str, Any]) -> dict[str, str]:
    if event.get("type") != "card.action.trigger":
        raise ValueError("operation callback event type is unsupported")
    if event.get("action_tag") != "button":
        raise ValueError("operation callback must come from a button")
    raw = event.get("action_value")
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError as exc:
        raise ValueError("operation callback action_value is invalid") from exc
    if not isinstance(value, Mapping) or set(value) != {
        "schema_version",
        "operation_id",
        "confirmation_digest",
        "decision",
    }:
        raise ValueError("operation callback action is incomplete")
    if value.get("schema_version") != OPERATION_CARD_ACTION_SCHEMA_VERSION:
        raise ValueError("operation callback action schema is unsupported")
    decision = str(value.get("decision") or "")
    if decision not in {"confirm", "reject"}:
        raise ValueError("operation callback decision is unsupported")
    return {key: str(value[key]) for key in value}


def _callback_timestamp(value: object) -> str:
    return callback_timestamp(value, subject="operation")


_callback_card_content_matches = callback_card_content_matches
_read_callback_card_content = read_callback_card_content


def _callback_replays_confirmation(
    *,
    confirmation: object,
    action: Mapping[str, str],
    event: Mapping[str, Any],
    operator_principal: str,
    profile_app_id: str,
) -> bool:
    if not isinstance(confirmation, Mapping):
        return False
    expected = {
        "event_id": str(event["event_id"]),
        "principal": operator_principal,
        "message_id": str(event["message_id"]),
        "chat_id": str(event["chat_id"]),
        "app_id": profile_app_id,
        "confirmation_digest": action["confirmation_digest"],
        "decision": action["decision"],
    }
    return all(confirmation.get(key) == value for key, value in expected.items())


_operator_membership_verified = operator_membership_verified


def _resolve_operation_executor_binding(
    parameters: Mapping[str, Any], *, runtime_root: Path
) -> dict[str, Any]:
    executor = parameters.get("executor")
    if isinstance(executor, Mapping) and executor.get("kind") in {
        "agent_session",
        "managed_turn",
    }:
        return dict(
            effect_runtime_result(
                "operation.agent_executor.normalize", {"executor": dict(executor)}
            )
        )
    if not isinstance(executor, Mapping):
        raise ValueError("operation executor binding is unavailable")
    return dict(
        resolve_extension_binding(
            str(executor["extension_id"]),
            state_file=default_extension_state_file(runtime_root),
            capability_id=OPERATION_EXECUTOR_CAPABILITY_ID,
            protocol=str(executor["protocol"]),
            permission=str(executor["permission"]),
        )
    )


class OperationExecutorDriftError(ActionConflictError):
    """The requested executor revision does not match the active binding.

    Raised before any durable proposal is written and again at delivery, so
    a stale proposal can never reach the provider. `details` carries only
    opaque revision identifiers.
    """

    def __init__(
        self,
        summary: str,
        *,
        failure_stage: str,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(summary)
        self.blocker = "executor_revision_drift"
        self.failure_stage = failure_stage
        self.details = dict(details or {})
        self.external_write_performed = False


def confirmed_operation_executor(
    parameters: Mapping[str, Any],
    runtime_root: Path,
    executor_binding_resolver: (
        Callable[[Mapping[str, Any], Path], Mapping[str, Any]] | None
    ),
) -> dict[str, Any]:
    """Resolve the declared executor binding against the active revision.

    Shared by prepare (before any durable write) and deliver, so a proposal
    whose executor revision no longer matches the installed extension is
    rejected with a typed blocker instead of surfacing later as an
    unreachable gated proposal. Resolution failures never leak the private
    resolver text. ``executor_binding_resolver`` is a test seam with the same
    shape as the delivery runner: production callers leave it unset and get the
    extension binding resolver, so it is not a supported configuration entry.
    """

    executor = parameters.get("executor")
    requested_revision = (
        executor.get("revision") if isinstance(executor, Mapping) else None
    )
    try:
        resolved = dict(
            executor_binding_resolver(parameters, runtime_root)
            if executor_binding_resolver is not None
            else _resolve_operation_executor_binding(
                parameters, runtime_root=runtime_root
            )
        )
    except ValueError as exc:
        raise GoalChannelDeliveryStageError(
            "operation executor binding is unavailable",
            blocker="executor_unavailable",
            failure_stage="resolve_executor_binding",
        ) from exc
    if resolved.get("revision") != requested_revision:
        raise OperationExecutorDriftError(
            "operation executor revision is not ready",
            failure_stage="resolve_executor_binding",
            details={
                "requested_executor_revision": requested_revision,
                "active_executor_revision": resolved.get("revision"),
            },
        )
    return resolved


def _execute_claimed_operation(
    proposal: Mapping[str, Any], *, runtime_root: Path
) -> dict[str, Any]:
    parameters, operation = _proposal_operation(proposal)
    claim = operation.get("claim")
    executor = parameters.get("executor")
    if not isinstance(claim, Mapping) or not isinstance(executor, Mapping):
        raise ValueError("claimed operation executor binding is unavailable")
    binding = _resolve_operation_executor_binding(
        parameters,
        runtime_root=runtime_root,
    )
    if binding.get("revision") != executor.get("revision"):
        raise ActionConflictError(
            "operation executor revision changed after confirmation"
        )
    result = execute_extension_runtime_binding(
        binding,
        request={
            "schema_version": "finance_operation_execute_request_v0",
            "protocol": executor["protocol"],
            "permission": executor["permission"],
            "operation_id": operation["operation_id"],
            "operation_kind": parameters["operation_kind"],
            "operation_schema": parameters["operation_schema"],
            "payload": parameters["payload"],
            "payload_digest": operation["payload_digest"],
            "confirmation_digest": operation["confirmation_digest"],
            "claim_id": claim["claim_id"],
            "executor_revision": executor["revision"],
            "destination_account_ref": operation["destination_account_ref"],
        },
    )
    if (
        result.get("schema_version") != "loopx_operation_outcome_v0"
        or result.get("operation_id") != operation["operation_id"]
        or result.get("payload_digest") != operation["payload_digest"]
        or result.get("claim_id") != claim["claim_id"]
        or result.get("executor_revision") != executor["revision"]
        or result.get("simulation") is not True
        or result.get("external_write_performed") is not False
    ):
        raise ValueError("operation executor outcome does not match the consumed claim")
    return result


_update_callback_card = update_callback_card
_patch_operation_result_card = patch_result_card


def recover_goal_channel_operation_results(
    *,
    action_store_root: Path,
    profile_app_id: str,
    allowed_chat_ids: set[str],
    cli_bin: str,
    profile: str,
    runner: CommandRunner = default_subprocess_runner,
    limit: int = 20,
) -> dict[str, int]:
    """Retry only result-card delivery; never repeat a domain execution."""

    store = ChatActionStore(action_store_root)
    attempted = 0
    delivered = 0
    failed = 0
    for proposal in store.list():
        if attempted >= max(1, min(limit, 100)):
            break
        if proposal.get("action_kind") != "operation.execute":
            continue
        _parameters, operation = _proposal_operation(proposal)
        delivery = operation.get("delivery")
        if (
            operation.get("lifecycle_state") != "outcome_observed"
            or _result_delivery_current(proposal)
            or not isinstance(delivery, Mapping)
            or delivery.get("provider") != "lark"
            or delivery.get("app_id") != profile_app_id
            or delivery.get("chat_id") not in allowed_chat_ids
        ):
            continue
        attempted += 1
        result_lock = store.root / f"{proposal['proposal_id']}.result-delivery.lock"
        with exclusive_file_lock(
            result_lock,
            agent_id="loopx-lark-operation",
            operation="recover_operation_result_delivery",
        ):
            current = store.load(str(proposal["proposal_id"]))
            if current is None:
                failed += 1
                continue
            _current_parameters, current_operation = _proposal_operation(current)
            if _result_delivery_current(current):
                continue
            current_delivery = current_operation.get("delivery")
            if not isinstance(current_delivery, Mapping):
                failed += 1
                continue
            result_card = build_goal_channel_operation_result_card(current)
            result = _patch_operation_result_card(
                runner=runner,
                cli_bin=cli_bin,
                profile=profile,
                card=result_card,
                message_id=str(current_delivery["message_id"]),
                chat_id=str(current_delivery["chat_id"]),
                app_id=str(current_delivery["app_id"]),
            )
            if result["readback_verified"] is not True:
                failed += 1
                continue
            store.record_operation_result_delivery(
                str(proposal["proposal_id"]),
                delivery={
                    "provider": "lark",
                    "message_id": str(current_delivery["message_id"]),
                    "chat_id": str(current_delivery["chat_id"]),
                    "app_id": str(current_delivery["app_id"]),
                    "card_digest": _digest(result_card),
                    "transport": "message_patch",
                    "delivered_at": datetime.now(timezone.utc).isoformat(),
                    **_result_delivery_stage(current),
                },
            )
            delivered += 1
    return {"attempted": attempted, "delivered": delivered, "failed": failed}


def recover_goal_channel_simulation_claims(
    *,
    action_store_root: Path,
    runtime_root: Path,
    limit: int = 20,
) -> dict[str, int]:
    """Resume only explicitly non-effectful M1 simulation claims after restart."""

    store = ChatActionStore(action_store_root)
    attempted = 0
    observed = 0
    failed = 0
    for proposal in store.list(status="applying"):
        if attempted >= max(1, min(limit, 100)):
            break
        if proposal.get("action_kind") != "operation.execute":
            continue
        parameters, operation = _proposal_operation(proposal)
        executor = parameters.get("executor")
        if (
            operation.get("lifecycle_state") != "claimed"
            or not isinstance(executor, Mapping)
            or executor.get("permission") != "finance.operation.simulate"
            or parameters.get("operation_kind") != "finance.order.simulate"
            or operation.get("destination_account_ref") != "account:simulation"
        ):
            continue
        attempted += 1
        dispatch_lock = store.root / f"{proposal['proposal_id']}.dispatch.lock"
        with exclusive_file_lock(
            dispatch_lock,
            agent_id="loopx-lark-operation",
            operation="recover_claimed_simulation",
        ):
            current = store.load(str(proposal["proposal_id"]))
            if current is None:
                failed += 1
                continue
            _current_parameters, current_operation = _proposal_operation(current)
            if current_operation.get("lifecycle_state") != "claimed":
                continue
            try:
                outcome = _execute_claimed_operation(
                    current,
                    runtime_root=runtime_root,
                )
                store.observe_operation_outcome(
                    str(proposal["proposal_id"]), outcome=outcome
                )
            except (ActionConflictError, OSError, RuntimeError, ValueError):
                failed += 1
                continue
            observed += 1
    return {"attempted": attempted, "observed": observed, "failed": failed}


def handle_goal_channel_operation_callback(
    event: Mapping[str, Any],
    *,
    runtime_root: Path,
    action_store_root: Path,
    profile_app_id: str,
    cli_bin: str,
    profile: str,
    runner: CommandRunner = default_subprocess_runner,
    executor: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    managed_turn_wake: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    action = _callback_action(event)
    callback_token = str(event.get("token") or "").strip()
    if (
        not callback_token
        or len(callback_token) > 2048
        or any(ord(character) < 32 for character in callback_token)
    ):
        raise ValueError("operation callback update token is invalid")
    require_card_callback_identity(event, error_prefix="operation callback")
    if str(event.get("host") or "") != "im_message":
        raise ValueError("operation callback host is unsupported")
    store = ChatActionStore(action_store_root)
    proposal = store.load(action["operation_id"])
    if proposal is None:
        raise ValueError("operation callback proposal was not found")
    parameters, operation = _proposal_operation(proposal)
    delivery = operation.get("delivery")
    if not isinstance(delivery, Mapping):
        raise ActionConflictError("operation card delivery was not recorded")
    if action["confirmation_digest"] != operation.get("confirmation_digest"):
        raise ActionConflictError("operation callback digest drifted")
    if profile_app_id != delivery.get("app_id"):
        raise ActionConflictError("operation callback app identity drifted")
    operator_id = str(event["operator_id"])
    operator_principal = f"lark:{operator_id}"
    chat_id = str(event["chat_id"])
    if operator_principal not in set(parameters.get("authorized_principals") or []):
        raise ActionConflictError("principal is not authorized for this operation")
    if not _callback_replays_confirmation(
        confirmation=operation.get("confirmation"),
        action=action,
        event=event,
        operator_principal=operator_principal,
        profile_app_id=profile_app_id,
    ):
        submitted_card = delivery.get("submitted_card")
        expected_card = (
            dict(submitted_card)
            if isinstance(submitted_card, Mapping)
            else _submitted_confirmation_card(proposal)
        )
        if _digest(expected_card) != delivery.get("card_digest"):
            raise ActionConflictError("recorded operation card digest drifted")
        card_content = event.get("card_content")
        if card_content is None or card_content == "":
            card_content = _read_callback_card_content(
                runner=runner,
                cli_bin=cli_bin,
                profile=profile,
                message_id=str(event["message_id"]),
                chat_id=chat_id,
                app_id=profile_app_id,
            )
        if card_content is None or card_content == "":
            raise ValueError("operation callback card content is unavailable")
        if not _callback_card_content_matches(card_content, expected_card):
            raise ActionConflictError("operation callback card content drifted")
    if not _operator_membership_verified(
        runner=runner,
        cli_bin=cli_bin,
        profile=profile,
        chat_id=chat_id,
        operator_id=operator_id,
    ):
        raise ActionConflictError("operation callback tenant membership is unverified")
    decided = store.decide_operation(
        action["operation_id"],
        decision=action["decision"],
        confirmation={
            "provider": "lark",
            "event_id": str(event["event_id"]),
            "principal": operator_principal,
            "message_id": str(event["message_id"]),
            "chat_id": chat_id,
            "app_id": profile_app_id,
            "surface_kind": "group_message_card",
            "interaction_kind": "button_callback",
            "confirmation_digest": action["confirmation_digest"],
            "card_digest": str(delivery["card_digest"]),
            "confirmed_at": _callback_timestamp(event.get("timestamp")),
            "actor_class": HUMAN_ACTOR_CLASS,
            "verification_kind": AUTHENTICATED_LARK_CARD_CALLBACK,
        },
    )
    dispatch_lock = store.root / f"{action['operation_id']}.dispatch.lock"
    wake_receipt = None
    with exclusive_file_lock(
        dispatch_lock,
        agent_id="loopx-lark-operation",
        operation="dispatch_claimed_operation",
    ):
        current = store.load(action["operation_id"])
        if current is None:
            raise ValueError("claimed operation disappeared before dispatch")
        _parameters, current_operation = _proposal_operation(current)
        if current_operation.get("lifecycle_state") == "claimed" and (
            _parameters.get("executor") or {}
        ).get("kind") in {"agent_session", "managed_turn"}:
            # Confirmation exposes an exact canonical continuation in the
            # existing Inbox. No simulator, host resume or financial effect is
            # run in the callback process, and no outcome is manufactured.
            store._agent_operation_plan(current, action="project")
            from ...control_plane.collaboration.operation_wake import dispatch_confirmed_operation_wake

            wake_receipt = dispatch_confirmed_operation_wake(
                current, runtime_root=runtime_root, configuration=managed_turn_wake
            )
        elif current_operation.get("lifecycle_state") == "claimed":
            outcome = dict(
                executor(current)
                if executor is not None
                else _execute_claimed_operation(current, runtime_root=runtime_root)
            )
            current = store.observe_operation_outcome(
                action["operation_id"], outcome=outcome
            )
        decided = current
    result_lock = store.root / f"{action['operation_id']}.result-delivery.lock"
    with exclusive_file_lock(
        result_lock,
        agent_id="loopx-lark-operation",
        operation="deliver_operation_callback_result",
    ):
        current = store.load(action["operation_id"])
        if current is None:
            raise ValueError("operation disappeared before result delivery")
        decided = current
        _, decided_operation = _proposal_operation(decided)
        result_card = build_goal_channel_operation_result_card(decided)
        if _result_delivery_current(decided):
            update = {"external_write_performed": False, "readback_verified": True}
        else:
            update = _update_callback_card(
                runner=runner,
                cli_bin=cli_bin,
                profile=profile,
                token=callback_token,
                card=result_card,
                message_id=str(delivery["message_id"]),
                chat_id=str(delivery["chat_id"]),
                app_id=str(delivery["app_id"]),
            )
            if (
                update["readback_verified"] is True
                and decided_operation.get("lifecycle_state") == "outcome_observed"
            ):
                decided = store.record_operation_result_delivery(
                    action["operation_id"],
                    delivery={
                        "provider": "lark",
                        "message_id": str(delivery["message_id"]),
                        "chat_id": str(delivery["chat_id"]),
                        "app_id": str(delivery["app_id"]),
                        "card_digest": _digest(result_card),
                        "transport": "callback_update",
                        "delivered_at": datetime.now(timezone.utc).isoformat(),
                        **_result_delivery_stage(decided),
                    },
                )
                _, decided_operation = _proposal_operation(decided)
    update_verified = update["readback_verified"]
    observed_outcome = (
        decided_operation.get("reconciliation")
        or decided_operation.get("outcome")
        or {}
    )
    return {
        "ok": update_verified,
        "schema_version": OPERATION_CALLBACK_RECEIPT_SCHEMA_VERSION,
        "operation_id": action["operation_id"],
        "decision": action["decision"],
        "lifecycle_state": decided_operation["lifecycle_state"],
        "outcome": observed_outcome.get("outcome"),
        "claim_id": (
            decided_operation["claim"]["claim_id"]
            if isinstance(decided_operation.get("claim"), Mapping)
            else None
        ),
        "callback_ack_is_execution_receipt": False,
        "managed_turn_wake": wake_receipt,
        "card_update_verified": update_verified,
        "status": (
            "authorization_pending"
            if decided_operation["lifecycle_state"] == "claimed"
            else "submission_unknown"
            if observed_outcome.get("outcome") == "submission_unknown"
            else "outcome_observed"
        )
        if update_verified
        else "result_delivery_pending",
        "needs_reconciliation": observed_outcome.get("outcome") == "submission_unknown",
        "domain_external_write_performed": bool(
            observed_outcome.get("external_write_performed") is True
        ),
        "external_write_performed": update["external_write_performed"],
    }


__all__ = [
    "build_goal_channel_operation_card",
    "build_goal_channel_operation_result_card",
    "deliver_goal_channel_operation_card",
    "handle_goal_channel_operation_callback",
    "recover_goal_channel_operation_results",
    "recover_goal_channel_simulation_claims",
]
