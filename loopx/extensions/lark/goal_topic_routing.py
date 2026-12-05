"""Shared structural routing rules for Lark Goal Topic events."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import Enum
from typing import Any

from ..external_connector_runtime import project_external_connector_status
from .goal_channel_contracts import LarkTopicEventDecisionReason, bindings_for_goal
from .goal_channel_targets import goal_channel_target_for_name
from .goal_channel_transport import (
    CHAT_ID_PATTERN,
    MESSAGE_ID_PATTERN,
    lark_provider_mention_identities,
)


class CaptureScope(str, Enum):
    ADDRESSED_ONLY = "addressed_only"
    CONFIGURED_CHAT_ALL = "configured_chat_all"


class IngressMode(str, Enum):
    LIVE_STEERING = "live_steering"
    SESSION_QUEUE = "session_queue"
    # Read compatibility for bindings created by the first Goal Topic slice.
    DIRECT_SESSION = "direct_session"
    ASYNC_INBOX = "async_inbox"


class ReplyMode(str, Enum):
    TOPIC_REPLY = "topic_reply"


def _routing_value(
    enum_type: type[CaptureScope | IngressMode | ReplyMode],
    value: Any,
    *,
    default: str,
    field: str,
) -> str:
    normalized = str(value or default).strip().lower()
    try:
        return enum_type(normalized).value
    except ValueError as exc:
        allowed = ", ".join(item.value for item in enum_type)
        raise ValueError(f"{field} must be one of: {allowed}") from exc


def _connection_routing_modes(
    routing: Mapping[str, Any],
) -> tuple[str, str, str]:
    """Normalize persisted modes for both connection readback and event routing."""

    capture_scope = _routing_value(
        CaptureScope,
        routing.get("capture_scope")
        or (
            "configured_chat_all"
            if routing.get("incoming_mode") == "all"
            else "addressed_only"
        ),
        default=CaptureScope.ADDRESSED_ONLY.value,
        field="capture_scope",
    )
    ingress_mode = _routing_value(
        IngressMode,
        routing.get("ingress_mode"),
        default=IngressMode.DIRECT_SESSION.value,
        field="ingress_mode",
    )
    reply_mode = _routing_value(
        ReplyMode,
        routing.get("reply_mode"),
        default=ReplyMode.TOPIC_REPLY.value,
        field="reply_mode",
    )
    return capture_scope, ingress_mode, reply_mode


def _normalize_mention_name(name: str) -> str:
    cleaned = str(name or "").strip()
    if cleaned.startswith("@"):
        cleaned = cleaned[1:].strip()
    return " ".join(cleaned.split()).casefold()


def _match_content_mention(content: str, name: str) -> bool:
    if not content or not name:
        return False
    escaped = re.escape(name.lstrip("@"))
    pattern = rf"(?:^|\s|[,，!！?？;；:：])@{escaped}(?:\b|[\s,，!！?？;；:：]|$)"
    return bool(re.search(pattern, content, re.IGNORECASE))


def is_event_addressed_to_bot(
    event: Mapping[str, Any],
    identity: Mapping[str, Any],
) -> bool:
    if (
        event.get("reply_to_bot") is True
        and event.get("reply_context_verified") is True
    ):
        return True
    bot_app_id = str(identity.get("bot_app_id") or "").strip()
    bot_open_id = str(identity.get("bot_open_id") or "").strip()
    bot_display_name = str(
        identity.get("bot_display_name") or identity.get("bot_name") or ""
    ).strip()
    sender_profile = str(identity.get("sender_profile") or "").strip()
    if not (bot_app_id or bot_open_id or bot_display_name or sender_profile):
        return False

    normalized_display_name = _normalize_mention_name(bot_display_name)
    normalized_sender_profile = _normalize_mention_name(sender_profile)

    if "mentions" in event:
        mentions = event.get("mentions")
        if isinstance(mentions, list):
            expected_ids = {value for value in (bot_app_id, bot_open_id) if value}
            for item in mentions:
                if not isinstance(item, Mapping):
                    continue
                candidate_ids = lark_provider_mention_identities(item)
                if expected_ids and candidate_ids.intersection(expected_ids):
                    return True
                if expected_ids:
                    continue
                normalized_item_name = _normalize_mention_name(
                    str(item.get("name") or "")
                )
                if (
                    normalized_display_name
                    and normalized_item_name == normalized_display_name
                ):
                    return True
                if (
                    normalized_sender_profile
                    and normalized_item_name == normalized_sender_profile
                ):
                    return True
            return False

    content = str(event.get("content") or "").strip()
    if content:
        if bot_display_name and _match_content_mention(content, bot_display_name):
            return True
        if sender_profile and _match_content_mention(content, sender_profile):
            return True

    return False


def decide_lark_topic_route_event(
    *,
    event: Mapping[str, Any],
    chat_id: str,
    topic_root_message_id: str,
    capture_scope: str,
    identity: Mapping[str, Any],
) -> LarkTopicEventDecisionReason:
    """Apply the shared structural authority for one resolved Goal Topic route."""

    event_chat_id = str(event.get("chat_id") or "")
    root_id = str(event.get("root_id") or "")
    message_id = str(event.get("message_id") or "")
    if not (
        CHAT_ID_PATTERN.fullmatch(event_chat_id)
        and MESSAGE_ID_PATTERN.fullmatch(root_id)
        and MESSAGE_ID_PATTERN.fullmatch(message_id)
    ):
        return LarkTopicEventDecisionReason.INVALID_EVENT
    try:
        normalized_capture_scope = CaptureScope(capture_scope)
    except ValueError:
        return LarkTopicEventDecisionReason.INVALID_ROUTING_STATE
    if event_chat_id != chat_id:
        return LarkTopicEventDecisionReason.CHAT_MISMATCH
    if (
        root_id != topic_root_message_id
        and normalized_capture_scope is not CaptureScope.CONFIGURED_CHAT_ALL
    ):
        return LarkTopicEventDecisionReason.TOPIC_MISMATCH
    sender_id = str(event.get("sender_id") or "")
    if sender_id and sender_id in {
        str(identity.get("bot_app_id") or ""),
        str(identity.get("bot_open_id") or ""),
    }:
        return LarkTopicEventDecisionReason.SELF_MESSAGE
    if (
        normalized_capture_scope is not CaptureScope.CONFIGURED_CHAT_ALL
        and not is_event_addressed_to_bot(event, identity)
    ):
        return LarkTopicEventDecisionReason.NOT_ADDRESSED
    return LarkTopicEventDecisionReason.MATCHED


def topic_roots_for_target(
    binding_payloads: Mapping[str, object],
    *,
    target_ref: str,
) -> list[str]:
    """Collect valid bound Topic root message ids for one target."""

    roots: list[str] = []
    for goal_id, payload in binding_payloads.items():
        if not isinstance(payload, Mapping):
            continue
        for binding in bindings_for_goal(payload, str(goal_id)):
            if binding.get("enabled") is not True or str(binding.get("target_ref") or "") != target_ref:
                continue
            raw_topic = binding.get("topic")
            topic = raw_topic if isinstance(raw_topic, Mapping) else {}
            raw_channel = binding.get("channel")
            channel = raw_channel if isinstance(raw_channel, Mapping) else {}
            root_id = str(
                topic.get("root_message_id")
                or channel.get("pinned_message_id")
                or ""
            )
            if MESSAGE_ID_PATTERN.fullmatch(root_id):
                roots.append(root_id)
    return roots


def decide_worker_topic_event(
    *,
    target_payload: Mapping[str, Any],
    binding_payloads: Mapping[str, Mapping[str, Any]],
    event: Mapping[str, Any],
    require_enabled_target: bool = False,
) -> dict[str, Any]:
    """Evaluate non-manager Goal Topic bindings against one provider event."""

    chat_id = str(event.get("chat_id") or "")
    root_id = str(event.get("root_id") or "")
    message_id = str(event.get("message_id") or "")
    if not (
        CHAT_ID_PATTERN.fullmatch(chat_id)
        and MESSAGE_ID_PATTERN.fullmatch(root_id)
        and MESSAGE_ID_PATTERN.fullmatch(message_id)
    ):
        return {
            "matched": False,
            "reason": LarkTopicEventDecisionReason.INVALID_EVENT.value,
            "route": None,
        }
    has_binding = False
    matched_chat = False
    candidates: list[dict[str, Any]] = []
    for goal_id, payload in binding_payloads.items():
        for binding in bindings_for_goal(payload, goal_id):
            if binding.get("enabled") is not True:
                continue
            raw_routing = binding.get("routing")
            routing = raw_routing if isinstance(raw_routing, Mapping) else {}
            if routing.get("conversation_kind") == "manager":
                continue
            has_binding = True
            target_ref = str(binding.get("target_ref") or "")
            target = goal_channel_target_for_name(target_payload, target_ref)
            if target is None or (require_enabled_target and target.get("enabled") is not True):
                continue
            channel = (
                target.get("channel")
                if isinstance(target.get("channel"), Mapping)
                else {}
            )
            if str(channel.get("chat_id") or "") != chat_id:
                continue
            matched_chat = True
            identity = (
                target.get("identity")
                if isinstance(target.get("identity"), Mapping)
                else {}
            )
            raw_topic = binding.get("topic")
            topic = raw_topic if isinstance(raw_topic, Mapping) else {}
            raw_binding_channel = binding.get("channel")
            binding_channel = (
                raw_binding_channel if isinstance(raw_binding_channel, Mapping) else {}
            )
            topic_root = str(
                topic.get("root_message_id")
                or binding_channel.get("pinned_message_id")
                or ""
            )
            try:
                capture_scope, ingress_mode, reply_mode = _connection_routing_modes(
                    routing
                )
                connector = binding.get("connector")
                if connector is not None:
                    if not isinstance(connector, Mapping):
                        raise ValueError("connector binding must be an object")
                    connector_status = project_external_connector_status(connector)
                    if (
                        connector_status["goal_ref"] != goal_id
                        or connector_status["agent_ref"]
                        != str(binding.get("agent_id") or "")
                        or connector_status["ingress_policy"] != ingress_mode
                    ):
                        raise ValueError(
                            "connector binding does not match the Lark route"
                        )
            except ValueError:
                return {
                    "matched": False,
                    "reason": LarkTopicEventDecisionReason.INVALID_ROUTING_STATE.value,
                    "route": None,
                }
            candidates.append(
                {
                    "goal_id": goal_id,
                    "connection_id": str(binding.get("connection_id") or ""),
                    "binding": binding,
                    "identity": identity,
                    "target_ref": target_ref,
                    "topic_root": topic_root,
                    "capture_scope": capture_scope,
                    "ingress_mode": ingress_mode,
                    "reply_mode": reply_mode,
                    "routing": routing,
                    "connector": connector,
                }
            )

    exact_topic_candidates = [
        candidate for candidate in candidates if candidate["topic_root"] == root_id
    ]
    eligible = exact_topic_candidates or [
        candidate
        for candidate in candidates
        if candidate["capture_scope"] == CaptureScope.CONFIGURED_CHAT_ALL.value
    ]
    if len(eligible) > 1:
        return {
            "matched": False,
            "reason": LarkTopicEventDecisionReason.ROUTE_AMBIGUOUS.value,
            "route": None,
        }
    if not eligible:
        reason = (
            LarkTopicEventDecisionReason.BINDING_UNAVAILABLE
            if not has_binding
            else LarkTopicEventDecisionReason.CHAT_MISMATCH
            if not matched_chat
            else LarkTopicEventDecisionReason.TOPIC_MISMATCH
        )
        return {"matched": False, "reason": reason.value, "route": None}

    selected = eligible[0]
    identity = selected["identity"]
    capture_scope = str(selected["capture_scope"])
    route_decision = decide_lark_topic_route_event(
        event=event,
        chat_id=chat_id,
        topic_root_message_id=str(selected["topic_root"]),
        capture_scope=capture_scope,
        identity=identity,
    )
    if route_decision is not LarkTopicEventDecisionReason.MATCHED:
        return {
            "matched": False,
            "reason": route_decision.value,
            "route": None,
        }
    binding = selected["binding"]
    ingress_mode = str(selected["ingress_mode"])
    routing = selected["routing"]
    connector = selected["connector"]
    route: dict[str, Any] = {
        "app_ref": str(identity.get("sender_profile") or "default"),
        "goal_id": str(selected["goal_id"]),
        "connection_id": str(selected["connection_id"]),
        "message_id": message_id,
        "reply_mode": str(selected["reply_mode"]),
        "target_ref": str(selected["target_ref"]),
        "topic_root_message_id": str(selected["topic_root"]),
    }
    if ingress_mode != IngressMode.DIRECT_SESSION.value or binding.get("agent_id"):
        route.update(
            {
                "agent_id": str(binding.get("agent_id") or ""),
                "session_id": str(binding.get("session_id") or ""),
                "capture_scope": capture_scope,
                "ingress_mode": ingress_mode,
                "inbox_config_ref": str(routing.get("inbox_config_ref") or ""),
                **(
                    {"connector": dict(connector)}
                    if isinstance(connector, Mapping)
                    else {}
                ),
                **(
                    {"event_id": str(event.get("event_id") or message_id)}
                    if isinstance(connector, Mapping)
                    else {}
                ),
            }
        )
    return {
        "matched": True,
        "reason": LarkTopicEventDecisionReason.MATCHED.value,
        "route": route,
    }
