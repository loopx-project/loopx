from __future__ import annotations

import hashlib
import heapq
import json
import os
import re
import stat
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from time import time_ns
from typing import Any, Literal, NotRequired, TypedDict

from ...control_plane.work_items.operator_inbox import (
    CAPTURE_SCOPES,
    OperatorInboxSourceContract,
    operator_inbox_attention_kind,
    project_operator_inbox_urgency,
)
from ...file_lock import exclusive_file_lock
from ..external_connector_runtime import (
    EFFECT_RECEIPT_SCHEMA_VERSION,
    ExternalEffectKind,
    ExternalResponsePolicy,
    decide_external_event_ack,
    external_event_ref,
)
from .goal_channel_transport import (
    APP_ID_PATTERN,
    OPEN_ID_PATTERN,
    lark_provider_mention_identities,
)
from .identity_shapes import (  # noqa: F401
    LARK_CHAT_ID_PATTERN as CHAT_ID_PATTERN,
    LARK_MESSAGE_ID_PATTERN as MESSAGE_ID_PATTERN,
)
from .private_json import write_private_json_atomic

EVENT_SCHEMA_VERSION = "lark_event_inbox_event_v0"
CONFIG_SCHEMA_VERSION = "lark_event_inbox_config_v0"
PROCESSED_SCHEMA_VERSION = "lark_event_inbox_processed_v0"
MATERIAL_REVIEW_LEDGER_SCHEMA_VERSION = "lark_material_review_ledger_v0"
EVENT_ID_PATTERN = re.compile(r"[A-Za-z0-9:_-]{1,200}")
SAFE_PROFILE_PATTERN = re.compile(r"[A-Za-z0-9._-]{1,100}")
REACTION_EMOJI_PATTERN = re.compile(r"[A-Za-z0-9_]{1,64}")
REPLY_PLACEMENT_POLICIES = {"source_thread", "source_context"}
REPLY_EDITORIAL_STYLES = {"concise", "bullet_points_preferred"}
ROUTE_KEY_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,79}")
SENDER_TYPE_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,31}")
ADDRESSING_SOURCES = {"provider_mention", "verified_reply", "legacy_text"}
LARK_OPERATOR_INBOX_SOURCE_CONTRACT = OperatorInboxSourceContract(
    config_schema_version=CONFIG_SCHEMA_VERSION,
    event_schema_version=EVENT_SCHEMA_VERSION,
    processed_schema_version=PROCESSED_SCHEMA_VERSION,
    message_id_pattern=MESSAGE_ID_PATTERN,
    event_id_pattern=EVENT_ID_PATTERN,
    sender_profile_pattern=SAFE_PROFILE_PATTERN,
    required_sender_identity="bot",
    reply_flag_field="reply_to_bot",
    operator_display_name_field="bot_display_name",
    destination_field="chat_id",
    destination_pattern=CHAT_ID_PATTERN,
    attachment_count_field="attachment_count",
    addressed_flag_field="addressed_to_bot",
)


def _safe_inbox_path(project: str | Path, raw_path: str) -> Path:
    relative = PurePosixPath(str(raw_path or "").strip().replace("\\", "/"))
    if (
        not relative.parts
        or relative.is_absolute()
        or ".." in relative.parts
        or relative.parts[:2] != (".loopx", "inbox")
    ):
        raise ValueError("lark inbox path must stay under .loopx/inbox")
    root = Path(project).expanduser().resolve()
    resolved = (root / Path(*relative.parts)).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ValueError("lark inbox path escapes the project") from exc
    return resolved


def load_lark_event_inbox_config(
    *, project: str | Path, config_path: str | Path
) -> dict[str, Any]:
    root = Path(project).expanduser().resolve()
    path = Path(config_path).expanduser()
    path = path if path.is_absolute() else root / path
    path = path.resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError("lark inbox config must stay inside the project") from exc
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != CONFIG_SCHEMA_VERSION
    ):
        raise ValueError("lark inbox config schema is invalid")
    enabled = payload.get("enabled") is True
    inbox_dir = str(payload.get("inbox_dir") or "").strip()
    if enabled and not inbox_dir:
        raise ValueError("enabled lark event inbox requires inbox_dir")
    capture_scope = str(payload.get("capture_scope") or "addressed_only").strip()
    if capture_scope not in CAPTURE_SCOPES:
        raise ValueError(
            "lark inbox capture_scope must be addressed_only or configured_chat_all"
        )
    topic_root_message_id = str(
        payload.get("topic_root_message_id") or ""
    ).strip()
    if topic_root_message_id and not MESSAGE_ID_PATTERN.fullmatch(
        topic_root_message_id
    ):
        raise ValueError("lark inbox topic_root_message_id is invalid")
    reply_payload = payload.get("reply")
    if reply_payload is not None and not isinstance(reply_payload, Mapping):
        raise ValueError("lark inbox reply config must be an object")
    reply_payload = reply_payload if isinstance(reply_payload, Mapping) else {}
    reply_enabled = reply_payload.get("enabled") is True
    sender_profile = str(reply_payload.get("sender_profile") or "").strip()
    sender_identity = str(reply_payload.get("sender_identity") or "").strip()
    bot_display_name = " ".join(
        str(reply_payload.get("bot_display_name") or "").split()
    )[:100]
    bot_app_id = str(reply_payload.get("bot_app_id") or "").strip()
    bot_open_id = str(reply_payload.get("bot_open_id") or "").strip()
    chat_id = str(reply_payload.get("chat_id") or "").strip()
    placement_policy = str(
        reply_payload.get("placement_policy") or "source_thread"
    ).strip()
    editorial_style = str(reply_payload.get("editorial_style") or "concise").strip()
    if placement_policy not in REPLY_PLACEMENT_POLICIES:
        raise ValueError(
            "lark inbox placement_policy must be source_thread or source_context"
        )
    if editorial_style not in REPLY_EDITORIAL_STYLES:
        raise ValueError(
            "lark inbox editorial_style must be concise or bullet_points_preferred"
        )
    # A reply-capable Inbox acknowledges Agent consumption by default.  Keep
    # the missing field distinct from an explicit empty value so operators can
    # disable the provider write without inventing a second config switch.
    if "received_reaction_emoji" in reply_payload:
        received_reaction_emoji = str(
            reply_payload.get("received_reaction_emoji") or ""
        ).strip()
    else:
        received_reaction_emoji = "Get" if reply_enabled else ""
    received_reaction_policy = reply_payload.get("received_reaction_policy", "transient")
    if received_reaction_policy not in ("transient", "retain"):
        raise ValueError("lark inbox received_reaction_policy must be transient or retain")
    processing_reaction_emoji = str(
        reply_payload.get("processing_reaction_emoji") or ""
    ).strip()
    for field, emoji_type in (
        ("received_reaction_emoji", received_reaction_emoji),
        ("processing_reaction_emoji", processing_reaction_emoji),
    ):
        if emoji_type and not REACTION_EMOJI_PATTERN.fullmatch(emoji_type):
            raise ValueError(f"lark inbox {field} must be a valid emoji type")
        if emoji_type and not reply_enabled:
            raise ValueError(f"lark inbox {field} requires enabled reply")
    if processing_reaction_emoji and not received_reaction_emoji:
        raise ValueError(
            "lark inbox processing_reaction_emoji requires received_reaction_emoji"
        )
    if (
        processing_reaction_emoji
        and processing_reaction_emoji == received_reaction_emoji
    ):
        raise ValueError(
            "lark inbox processing_reaction_emoji must differ from "
            "received_reaction_emoji"
        )
    if reply_enabled and (
        not SAFE_PROFILE_PATTERN.fullmatch(sender_profile)
        or sender_profile.lower() == "default"
        or sender_identity != "bot"
        or not bot_display_name
        or not CHAT_ID_PATTERN.fullmatch(chat_id)
    ):
        raise ValueError(
            "enabled lark inbox reply requires an explicit non-default "
            "sender_profile, bot identity, bot_display_name, and chat_id"
        )
    if bot_app_id and not APP_ID_PATTERN.fullmatch(bot_app_id):
        raise ValueError("lark inbox bot_app_id is invalid")
    if bot_open_id and not OPEN_ID_PATTERN.fullmatch(bot_open_id):
        raise ValueError("lark inbox bot_open_id is invalid")
    material_review_payload = payload.get("material_review")
    if material_review_payload is not None and not isinstance(
        material_review_payload, Mapping
    ):
        raise ValueError("lark inbox material_review config must be an object")
    material_review_payload = (
        material_review_payload if isinstance(material_review_payload, Mapping) else {}
    )
    material_review_enabled = material_review_payload.get("enabled") is True
    material_review_drain_limit = material_review_payload.get("drain_limit", 20)
    if (
        isinstance(material_review_drain_limit, bool)
        or not isinstance(material_review_drain_limit, int)
        or not 1 <= material_review_drain_limit <= 100
    ):
        raise ValueError("lark inbox material_review drain_limit is invalid")
    if material_review_enabled and capture_scope != "configured_chat_all":
        raise ValueError(
            "lark inbox material_review requires configured_chat_all capture"
        )
    return {
        "enabled": enabled,
        "configured": True,
        "inbox_path": _safe_inbox_path(root, inbox_dir) if enabled else None,
        "capture_scope": capture_scope,
        "thread_complete": capture_scope == "configured_chat_all",
        "topic_root_message_id": topic_root_message_id,
        "reply": {
            "enabled": reply_enabled,
            "sender_profile": sender_profile,
            "sender_identity": sender_identity,
            "bot_display_name": bot_display_name,
            "bot_app_id": bot_app_id,
            "bot_open_id": bot_open_id,
            "chat_id": chat_id,
            "placement_policy": placement_policy,
            "editorial_style": editorial_style,
            "received_reaction_emoji": received_reaction_emoji,
            "received_reaction_policy": received_reaction_policy,
            "processing_reaction_emoji": processing_reaction_emoji,
        },
        "material_review": {
            "enabled": material_review_enabled,
            "drain_limit": material_review_drain_limit,
        },
    }


def _load_processed(path: Path, *, strict: bool = False) -> set[str]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema_version") != PROCESSED_SCHEMA_VERSION
    ):
        raise ValueError("lark inbox processed-state schema is invalid")
    values = payload.get("message_ids") if isinstance(payload, Mapping) else []
    if strict and not (
        isinstance(values, list)
        and all(isinstance(value, str) and MESSAGE_ID_PATTERN.fullmatch(value) for value in values)
    ):
        raise ValueError("lark inbox processed-state message IDs are invalid")
    return {
        str(value)
        for value in (values if isinstance(values, list) else [])
        if MESSAGE_ID_PATTERN.fullmatch(str(value))
    }


BOT_LOOP_GUARD_REASONS = frozenset({"bot_loop_hop_limit", "bot_loop_cooldown", "historical_context_only"})
_BOT_LOOP_RECIPIENT_PATTERN = re.compile(r"r_[0-9a-f]{16}")


def _event_from_payload(
    payload: object,
    *,
    bot_display_name: str | None = None,
    bot_app_id: str | None = None,
    bot_open_id: str | None = None,
    allow_text_addressing: bool = False,
) -> dict[str, Any] | None:
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema_version") != EVENT_SCHEMA_VERSION
    ):
        return None
    message_id = str(payload.get("message_id") or "").strip()
    event_id = str(payload.get("event_id") or message_id).strip()
    if not MESSAGE_ID_PATTERN.fullmatch(message_id) or not EVENT_ID_PATTERN.fullmatch(
        event_id
    ):
        return None
    content = " ".join(str(payload.get("content") or "").split())[:1200]
    raw_attachment_count = payload.get("attachment_count", 0)
    if (
        isinstance(raw_attachment_count, bool)
        or not isinstance(raw_attachment_count, int)
        or not 0 <= raw_attachment_count <= 50
    ):
        return None
    if not content and raw_attachment_count == 0:
        return None
    event = {
        "event_id": event_id,
        "message_id": message_id,
        "create_time": str(payload.get("create_time") or "")[:40],
        "content": content,
        "attachment_count": raw_attachment_count,
    }
    raw_create_time_tz = payload.get("create_time_tz")
    if isinstance(raw_create_time_tz, str) and _CREATE_TIME_TZ_PATTERN.fullmatch(
        raw_create_time_tz.strip()
    ):
        event["create_time_tz"] = raw_create_time_tz.strip()
    sender_type = str(payload.get("sender_type") or "").strip().lower()
    if sender_type:
        if not SENDER_TYPE_PATTERN.fullmatch(sender_type):
            return None
        event["sender_type"] = sender_type
    sender_id = payload.get("sender_id")
    if sender_id not in (None, ""):
        # Opaque provider provenance, not an owner or execution grant. Keep the
        # exact bounded identity through persistence and later private reads.
        if not isinstance(sender_id, str) or not EVENT_ID_PATTERN.fullmatch(sender_id):
            return None
        event["sender_id"] = sender_id
    if "route_key" in payload:
        route_key = str(payload.get("route_key") or "").strip()
        if not ROUTE_KEY_PATTERN.fullmatch(route_key):
            return None
        event["route_key"] = route_key
    parent_id = str(payload.get("parent_id") or "").strip()
    root_id = str(payload.get("root_id") or "").strip()
    if MESSAGE_ID_PATTERN.fullmatch(parent_id):
        event["parent_id"] = parent_id
    if MESSAGE_ID_PATTERN.fullmatch(root_id):
        event["root_id"] = root_id
    if isinstance(payload.get("thread_id"), str):
        event["thread_id"] = payload["thread_id"][:200]
    for field_name in ("chat_type", "chat_mode"):
        raw_field = payload.get(field_name)
        if isinstance(raw_field, str) and raw_field.strip():
            event[field_name] = raw_field.strip()[:40].lower()
    thread_context = payload.get("thread_context")
    if isinstance(thread_context, Mapping):
        # Provider adapter bounds the observation; shared TS validates lineage
        # and selects the visible excerpt. Keep it immutable on ingress replay.
        messages = thread_context.get("messages")
        if isinstance(messages, list) and len(messages) <= 64:
            rows = []
            for raw in messages:
                if not isinstance(raw, Mapping):
                    continue
                text = raw.get("content")
                text = text if isinstance(text, str) else ""
                sender = raw.get("sender")
                sender = sender if isinstance(sender, Mapping) else {}
                rows.append({
                    **{key: raw.get(key, "")[:200] if isinstance(raw.get(key), str) else ""
                       for key in ("message_id", "conversation_id", "thread_id")},
                    "position": raw.get("position"), "content": text[:16000],
                    "content_truncated": len(text) > 16000 or raw.get("content_truncated") is True,
                    "sender": {key: sender.get(key, "")[:200] if isinstance(sender.get(key), str) else ""
                               for key in ("id", "kind")},
                    "created_at": raw.get("created_at", "")[:80] if isinstance(raw.get("created_at"), str) else "",
                })
            event["thread_context"] = {
                **{key: thread_context.get(key, "")[:200] if isinstance(thread_context.get(key), str) else ""
                   for key in ("root_message_id", "conversation_id", "thread_id")},
                "messages": rows, "truncated": thread_context.get("truncated") is True,
            }
    reply_context_verified = payload.get("reply_context_verified") is True
    event["reply_context_verified"] = reply_context_verified
    event["reply_to_bot"] = bool(
        reply_context_verified
        and "parent_id" in event
        and payload.get("reply_to_bot") is True
    )
    # Transport only bounded provider text and its source identifiers. The TS
    # conversation owner checks the parent/conversation join before model use.
    reply_context = payload.get("reply_context")
    if isinstance(reply_context, Mapping):
        reply_content = reply_context.get("content")
        reply_content = reply_content if isinstance(reply_content, str) else ""
        event["reply_context"] = {
            "message_id": str(reply_context.get("message_id") or "")[:200],
            "conversation_id": str(reply_context.get("conversation_id") or "")[:200],
            "content": reply_content[:16000],
            "content_truncated": len(reply_content) > 16000
            or reply_context.get("content_truncated") is True,
        }
    addressed_to_bot = bool(
        event["reply_to_bot"]
        or (
            bot_display_name is not None
            and lark_event_mentions_bot(
                payload,
                bot_display_name=bot_display_name,
                bot_app_id=bot_app_id,
                bot_open_id=bot_open_id,
                allow_text_fallback=allow_text_addressing,
            )
        )
        or (bot_display_name is None and payload.get("addressed_to_bot") is True)
    )
    event["addressed_to_bot"] = addressed_to_bot
    historical_context_only = payload.get("historical_context_only") is True
    if historical_context_only:
        # History catch-up is evidence recovery, never delayed Turn authority.
        # Preserve this provenance so a later authorized manager Turn may use
        # the item as context even when the old message contained a real Bot
        # mention.  Live delivery still owns all execution authority.
        event["historical_context_only"] = True

    mentions = payload.get("mentions")
    provider_mention_count = 0
    target_mention_count = 0
    if isinstance(mentions, list):
        provider_mentions = [item for item in mentions if isinstance(item, Mapping)]
        provider_mention_count = len(provider_mentions)
        expected_identities = {
            value
            for value in (
                str(bot_app_id or "").strip(),
                str(bot_open_id or "").strip(),
            )
            if value
        }
        expected_name = _normalized_mention_name(bot_display_name)
        if expected_identities:
            target_mention_count = sum(
                bool(
                    lark_provider_mention_identities(item).intersection(
                        expected_identities
                    )
                )
                for item in provider_mentions
            )
        elif expected_name:
            target_mention_count = sum(
                _normalized_mention_name(item.get("name")) == expected_name
                for item in provider_mentions
            )
        elif payload.get("mentioned") is True and provider_mention_count == 1:
            # Provider history may identify the current Bot with a typed
            # `mentioned` flag while an inbox route intentionally has no
            # reply/display-name configuration. Preserve the exact single-
            # mention proof without persisting the provider identity.
            target_mention_count = 1
    else:
        raw_provider_count = payload.get("provider_mention_count")
        raw_target_count = payload.get("target_mention_count")
        if (
            type(raw_provider_count) is int
            and type(raw_target_count) is int
            and 0 <= raw_target_count <= raw_provider_count <= 50
        ):
            provider_mention_count = raw_provider_count
            target_mention_count = raw_target_count
    event["provider_mention_count"] = provider_mention_count
    event["target_mention_count"] = target_mention_count

    stored_addressing_source = str(payload.get("addressing_source") or "").strip()
    if stored_addressing_source and stored_addressing_source not in ADDRESSING_SOURCES:
        return None
    if event["reply_to_bot"]:
        addressing_source = "verified_reply"
    elif target_mention_count:
        addressing_source = "provider_mention"
    elif addressed_to_bot:
        addressing_source = stored_addressing_source or "legacy_text"
    else:
        addressing_source = ""
    if historical_context_only:
        # Preserve what the provider observed without allowing a recovered
        # historical mention/reply to re-enter the live attention or reply
        # authority lanes.  Both the generic urgency projector and the Lark
        # settlement adapter consume the normalized flags below.
        event["historical_was_addressed_to_bot"] = addressed_to_bot
        event["historical_was_reply_to_bot"] = event["reply_to_bot"]
        if addressing_source:
            event["historical_addressing_source"] = addressing_source
        event["addressed_to_bot"] = False
        event["reply_to_bot"] = False
        event["reply_context_verified"] = False
    elif addressing_source:
        event["addressing_source"] = addressing_source
    if payload.get("worker_co_addressed") is True:
        # Keep the provider mention counts, but this manager item is context
        # unless recovery promotes it before any completion receipt exists.
        event["worker_co_addressed"] = True
        event["addressed_to_bot"] = False
    if payload.get("bot_loop_guarded") is True:
        # Keep provider mention counts for provenance, while recording that the
        # cross-bot loop guard downgraded this manager item to non-authoritative
        # context so subsequent authorized Turns can read it without reply urgency.
        event["bot_loop_guarded"] = True
        guard_reason = str(payload.get("bot_loop_guard_reason") or "").strip()
        if guard_reason in BOT_LOOP_GUARD_REASONS:
            event["bot_loop_guard_reason"] = guard_reason
        event["addressed_to_bot"] = False
        event["reply_to_bot"] = False
        event["reply_context_verified"] = False
    elif not historical_context_only and payload.get("bot_loop_admitted") is True:
        # Durable per-binding receipt proving this inbox item passed the cross-bot
        # loop guard before queuing (as opposed to raw collector/backfill ingest).
        event["bot_loop_admitted"] = True
        admitted_recipient = str(payload.get("bot_loop_admitted_recipient") or "").strip()
        if _BOT_LOOP_RECIPIENT_PATTERN.fullmatch(admitted_recipient):
            event["bot_loop_admitted_recipient"] = admitted_recipient
    return event


def _event_from_file(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    event = _event_from_payload(payload)
    if event and type(stamp := payload.get("live_mention_received_at_ms")) is int and stamp > 0:
        event["live_mention_received_at_ms"] = stamp
    return event


def _pending_events(config: Mapping[str, Any]) -> tuple[list[dict[str, Any]], int, int]:
    inbox = config["inbox_path"]
    processed = _load_processed(inbox / "processed.json")
    events: dict[str, dict[str, Any]] = {}
    invalid_count = 0
    for path in sorted(inbox.glob("*.json")) if inbox.is_dir() else []:
        if path.name == "processed.json":
            continue
        event = _event_from_file(path)
        if event is None:
            invalid_count += 1
            continue
        events.setdefault(event["message_id"], event)
    pending = [event for key, event in events.items() if key not in processed]
    pending.sort(key=lambda item: (item["create_time"], item["message_id"]))
    return pending, len(events), invalid_count


def project_lark_event_inbox_urgency(
    *,
    project: str | Path,
    config_path: str | Path,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Bind the generic urgency projector to the extension-owned Lark contract."""

    load_lark_event_inbox_config(project=project, config_path=config_path)
    urgency = project_operator_inbox_urgency(
        project=project,
        config_path=config_path,
        source_contract=LARK_OPERATOR_INBOX_SOURCE_CONTRACT,
        now=now,
    )
    urgency["schema_version"] = "lark_event_inbox_urgency_v0"
    urgency["reply_to_bot_count"] = urgency.pop("reply_to_operator_count")
    return urgency


def _event_attention_kind(
    event: Mapping[str, Any],
    *,
    bot_display_name: str,
    capture_scope: str,
) -> str | None:
    if (
        event.get("historical_context_only") is True
        or event.get("worker_co_addressed") is True
        or event.get("bot_loop_guarded") is True
    ):
        return None
    normalized = dict(event)
    normalized["addressed_to_operator"] = bool(
        event.get("addressed_to_bot") is True
        or lark_event_mentions_bot(event, bot_display_name=bot_display_name)
    )
    normalized["reply_to_operator"] = bool(
        event.get("reply_context_verified") is True
        and event.get("reply_to_bot") is True
    )
    kind = operator_inbox_attention_kind(
        normalized,
        operator_display_name=bot_display_name,
        capture_scope=capture_scope,
    )
    return "reply_to_bot" if kind == "reply_to_operator" else kind


def _normalized_mention_name(value: Any) -> str:
    return " ".join(str(value or "").strip().lstrip("@").split()).casefold()


def lark_event_mentions_bot(
    event: Mapping[str, Any],
    *,
    bot_display_name: str,
    bot_app_id: str | None = None,
    bot_open_id: str | None = None,
    allow_text_fallback: bool = True,
) -> bool:
    """Recognize one provider-native or exact legacy Bot mention."""

    mentions = event.get("mentions")
    expected_identities = {
        value
        for value in (
            str(bot_app_id or "").strip(),
            str(bot_open_id or "").strip(),
        )
        if value
    }
    expected_name = _normalized_mention_name(bot_display_name)
    if isinstance(mentions, list):
        provider_mentions = [
            mention for mention in mentions if isinstance(mention, Mapping)
        ]
        if expected_identities:
            return any(
                lark_provider_mention_identities(mention).intersection(
                    expected_identities
                )
                for mention in provider_mentions
            )
        if expected_name:
            return any(
                _normalized_mention_name(mention.get("name")) == expected_name
                for mention in provider_mentions
            )
        return event.get("mentioned") is True and len(provider_mentions) == 1
    if event.get("mentioned") is True:
        return True
    # A provider-supplied structured negative is authoritative.  In
    # particular, do not reinterpret an @mention of somebody else because the
    # surrounding message also discusses LoopX.
    if "mentions" in event or "mentioned" in event:
        return False
    if not expected_name or not allow_text_fallback:
        return False
    content = str(event.get("content") or "")
    escaped = re.escape(" ".join(str(bot_display_name).strip().lstrip("@").split()))
    return bool(
        escaped
        and re.search(
            rf"(?:^|[\s,，!！?？;；:：])@{escaped}(?:$|[\s,，!！?？;；:：])",
            content,
            re.IGNORECASE,
        )
    )



class LarkTopicInput(TypedDict):
    order: int
    provider_ref: str
    route_ref: str
    lane: tuple[str, ...]
    event: dict[str, object]
    mention_capture: dict[str, object] | None
    live_turn_capture: NotRequired[dict[str, object]]
    started: bool


class LarkTopicInboxIntake:
    """Private live input in the same Topic Inbox, before reply dispatch.

    This keeps the exact provider envelope separate from the compact context
    projection. The existing App listener lease owns capture, and its existing
    source lane owns dispatch. An ambiguous attempt stays retained for readback.
    """

    def __init__(self, *, project: Path, config_path: Path, provider_ref: str) -> None:
        config = load_lark_event_inbox_config(project=project, config_path=config_path)
        if not config["enabled"]:
            raise ValueError("Lark Topic intake requires an enabled Inbox")
        self._inbox: Path = config["inbox_path"]
        self._provider_ref = provider_ref
        reply = config["reply"]
        configured_provider = str(reply["bot_app_id"] or reply["sender_profile"])
        configured_ref = hashlib.sha256(configured_provider.encode("utf-8")).hexdigest()[:32]
        self._source_matches = configured_ref == provider_ref
        self._directory = self._inbox / ".state" / "topic-intake"
        self._last_order = 0
        if self._source_matches:
            self._last_order = max(
                (packet["order"] for _, packet in self._inputs()), default=0
            )

    @property
    def has_retained_input(self) -> bool:
        return self._last_order > 0

    @staticmethod
    def _read(path: Path) -> LarkTopicInput | None:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(row, dict):
            raise ValueError("invalid Lark Topic intake record")
        order = row.get("order")
        event = row.get("event")
        provider_ref = row.get("provider_ref")
        route_ref = row.get("route_ref")
        lane = row.get("lane")
        mention = row.get("mention_capture")
        live_turn = row.get("live_turn_capture")
        started = row.get("started")
        if (
            type(order) is not int or order <= 0
            or not isinstance(event, dict) or event.get("message_id") != path.stem
            or not isinstance(provider_ref, str) or not re.fullmatch(r"[a-f0-9]{32}", provider_ref)
            or not isinstance(route_ref, str) or not re.fullmatch(r"[a-f0-9]{32}", route_ref)
            or not isinstance(lane, list) or not 1 <= len(lane) <= 2
            or not all(isinstance(key, str) and 0 < len(key) <= 256 for key in lane)
            or (mention is not None and not isinstance(mention, dict))
            or (live_turn is not None and not isinstance(live_turn, dict))
            or type(started) is not bool
        ):
            raise ValueError("invalid Lark Topic intake record")
        packet: LarkTopicInput = {
            "order": order, "event": event, "provider_ref": provider_ref,
            "route_ref": route_ref, "lane": tuple(lane),
            "mention_capture": mention, "started": started,
        }
        if live_turn is not None:
            packet["live_turn_capture"] = live_turn
        return packet

    def _inputs(self) -> Iterator[tuple[Path, LarkTopicInput]]:
        for path in self._directory.glob("*.json"):
            if not MESSAGE_ID_PATTERN.fullmatch(path.stem):
                continue
            packet = self._read(path)
            if packet is not None and packet["provider_ref"] == self._provider_ref:
                yield path, packet

    def retains(self, message_id: str) -> bool:
        if not MESSAGE_ID_PATTERN.fullmatch(message_id):
            return False
        packet = self._read(self._directory / f"{message_id}.json")
        return packet is not None and packet["provider_ref"] == self._provider_ref

    def capture(
        self, *, event: Mapping[str, object], route_ref: str, lane: tuple[str, ...],
        mention_capture: dict[str, object] | None,
        live_turn_capture: dict[str, object] | None = None,
    ) -> bool:
        if not self._source_matches:
            raise ValueError("Lark Topic intake belongs to a different provider")
        message_id = str(event.get("message_id") or "")
        if not MESSAGE_ID_PATTERN.fullmatch(message_id):
            raise ValueError("invalid Lark Topic input message id")
        path = self._directory / f"{message_id}.json"
        if path.is_file():
            # Provider redelivery cannot overwrite the original body, route or
            # pending/ambiguous attempt. The caller still wakes the same lane.
            return False
        self._last_order = max(self._last_order + 1, time_ns())
        packet: LarkTopicInput = {
            "order": self._last_order, "provider_ref": self._provider_ref,
            "route_ref": route_ref, "lane": lane, "event": dict(event),
            "mention_capture": mention_capture, "started": False,
        }
        if live_turn_capture is not None:
            packet["live_turn_capture"] = live_turn_capture
        self._directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_private_json_atomic(path, packet)
        return True

    def pending(
        self, lane: tuple[str, ...] | None = None, *, limit: int | None = None,
    ) -> list[Path]:
        # Keep only references in memory while a reply waits on a Turn.
        pending = (
            (packet["order"], path)
            for path, packet in self._inputs()
            if not packet["started"] and (lane is None or packet["lane"] == lane)
        )
        ordered = sorted(pending) if limit is None else heapq.nsmallest(limit, pending)
        return [path for _, path in ordered]

    def read(self, path: Path) -> LarkTopicInput | None:
        packet = self._read(path)
        return packet if packet is not None and packet["provider_ref"] == self._provider_ref else None

    def begin(self, path: Path, packet: LarkTopicInput) -> None:
        # Persist the attempt fence before any Chat/model/provider effect.
        write_private_json_atomic(path, {**packet, "started": True})

    def finish(self, path: Path) -> None:
        # The existing processed receipt is authoritative even after cleanup.
        # If reply/ACK was ambiguous, retain the exact source instead of replay.
        if path.stem in _load_processed(self._inbox / "processed.json"):
            path.unlink(missing_ok=True)


_FORMATTED_CREATE_TIME_PATTERN = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"[T ](?P<hour>\d{2}):(?P<minute>\d{2})"
    r"(?::(?P<second>\d{2})(?:\.(?P<fraction>\d{1,6}))?)?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?$"
)
_TIME_PRECISION_RANK = {"minute": 0, "second": 1, "millisecond": 2}
_CreateTimePrecision = Literal["minute", "second", "millisecond"]


def _parse_create_time(value: object) -> tuple[datetime, _CreateTimePrecision] | None:
    """Parse provider epoch or formatted timestamps together with their comparison precision."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        raw = str(value)
    elif isinstance(value, str):
        raw = value.strip()
    else:
        return None
    if not raw:
        return None
    if raw.isascii() and raw.isdigit():
        if len(raw) <= 10:
            seconds, ms = int(raw), 0
            precision: _CreateTimePrecision = "second"
        elif len(raw) <= 14:
            seconds, ms = divmod(int(raw), 1000)
            precision = "millisecond"
        else:
            return None
        try:
            parsed = datetime.fromtimestamp(seconds, tz=UTC) + timedelta(milliseconds=ms)
        except (OverflowError, OSError, ValueError):
            return None
        return parsed, precision

    match = _FORMATTED_CREATE_TIME_PATTERN.fullmatch(raw)
    if match is None:
        return None
    tz_raw = match.group("tz")
    tzinfo: timezone | None = None
    if tz_raw == "Z":
        tzinfo = UTC
    elif tz_raw:
        sign = 1 if tz_raw[0] == "+" else -1
        digits = tz_raw[1:].replace(":", "")
        hours, mins = int(digits[:2]), int(digits[2:4])
        if hours > 23 or mins > 59:
            return None
        tzinfo = timezone(sign * timedelta(hours=hours, minutes=mins))
    fraction = match.group("fraction")
    microsecond = int(fraction.ljust(6, "0")) if fraction else 0
    second = int(match.group("second")) if match.group("second") is not None else 0
    try:
        dt = datetime(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            second,
            microsecond,
            tzinfo=tzinfo,
        )
        if tzinfo is not None:
            dt = dt.astimezone(UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if fraction:
        return dt, "millisecond"
    if match.group("second") is not None:
        return dt, "second"
    return dt, "minute"


def _truncate_create_time(dt: datetime, precision: _CreateTimePrecision) -> datetime:
    if precision == "minute":
        return dt.replace(second=0, microsecond=0)
    if precision == "second":
        return dt.replace(microsecond=0)
    return dt.replace(microsecond=(dt.microsecond // 1000) * 1000)


_MIN_UTC_OFFSET_SECONDS = -12 * 3600
_MAX_UTC_OFFSET_SECONDS = 14 * 3600
_TZ_OFFSET_STEP_SECONDS = 15 * 60
_CREATE_TIME_TZ_PATTERN = re.compile(
    r"^[+-](?:[01]\d|2[0-3]):[0-5]\d(?:/[+-](?:[01]\d|2[0-3]):[0-5]\d)?$"
)


def _format_utc_offset(delta: timedelta | None) -> str | None:
    if delta is None:
        return None
    total_seconds = int(delta.total_seconds())
    if (
        total_seconds % 60 != 0
        or not _MIN_UTC_OFFSET_SECONDS <= total_seconds <= _MAX_UTC_OFFSET_SECONDS
    ):
        return None
    sign = "+" if total_seconds >= 0 else "-"
    minutes = abs(total_seconds) // 60
    hours, mins = divmod(minutes, 60)
    return f"{sign}{hours:02d}:{mins:02d}"


def local_capture_create_time_tz(value: object) -> str | None:
    """Return the capturing host's local UTC offset token(s) for an offset-free timestamp."""
    parsed = _parse_create_time(value)
    if parsed is None:
        return None
    dt, _prec = parsed
    if dt.tzinfo is not None:
        return None
    offsets: set[str] = set()
    for fold in (0, 1):
        try:
            formatted = _format_utc_offset(dt.replace(fold=fold).astimezone().utcoffset())
        except (OverflowError, OSError, ValueError):
            return None
        if formatted is None:
            return None
        offsets.add(formatted)
    return "/".join(sorted(offsets)) if offsets else None


def _parse_tz_hint_offsets(tz_hint: object) -> tuple[timezone, ...] | None:
    if not isinstance(tz_hint, str):
        return None
    cleaned = tz_hint.strip()
    if not _CREATE_TIME_TZ_PATTERN.fullmatch(cleaned):
        return None
    zones: list[timezone] = []
    for token in cleaned.split("/"):
        sign = 1 if token[0] == "+" else -1
        hours, mins = int(token[1:3]), int(token[4:6])
        offset_sec = sign * (hours * 3600 + mins * 60)
        if not _MIN_UTC_OFFSET_SECONDS <= offset_sec <= _MAX_UTC_OFFSET_SECONDS:
            return None
        zones.append(timezone(timedelta(seconds=offset_sec)))
    return tuple(zones)


def _parse_create_time_instants(
    value: object, tz_hint: object = None
) -> tuple[tuple[datetime, ...], _CreateTimePrecision, bool] | None:
    parsed = _parse_create_time(value)
    if parsed is None:
        return None
    dt, prec = parsed
    if dt.tzinfo is not None:
        return (dt,), prec, True
    zones = _parse_tz_hint_offsets(tz_hint)
    if zones is not None:
        instants = tuple(dt.replace(tzinfo=zone).astimezone(UTC) for zone in zones)
        return instants, prec, True
    return (dt,), prec, False


def equivalent_create_time(
    saved_value: object,
    event_value: object,
    *,
    saved_tz: object = None,
    event_tz: object = None,
    allow_local_clock_fallback: bool = True,
) -> bool:
    """Compare timestamps at their shared precision using authoritative clock provenance."""
    if allow_local_clock_fallback and saved_value == event_value and saved_tz == event_tz:
        return True
    parsed_saved = _parse_create_time_instants(saved_value, saved_tz)
    parsed_event = _parse_create_time_instants(event_value, event_tz)
    if parsed_saved is None or parsed_event is None:
        return False
    saved_dts, prec_saved, saved_proven = parsed_saved
    event_dts, prec_event, event_proven = parsed_event
    if not allow_local_clock_fallback and not (saved_proven and event_proven):
        return False
    shared_precision = min(prec_saved, prec_event, key=_TIME_PRECISION_RANK.__getitem__)
    if saved_proven and event_proven:
        saved_trunc = {_truncate_create_time(dt, shared_precision) for dt in saved_dts}
        event_trunc = {_truncate_create_time(dt, shared_precision) for dt in event_dts}
        return bool(saved_trunc & event_trunc)
    if not saved_proven and not event_proven:
        return _truncate_create_time(saved_dts[0], shared_precision) == _truncate_create_time(
            event_dts[0], shared_precision
        )
    # Within a known single-host capture context, project an explicit instant
    # into the active local clock so repeated DST minutes on this host match.
    utc_dts, naive_dt = (
        (saved_dts, _truncate_create_time(event_dts[0], shared_precision))
        if saved_proven
        else (event_dts, _truncate_create_time(saved_dts[0], shared_precision))
    )
    return any(
        _truncate_create_time(dt.astimezone().replace(tzinfo=None), shared_precision) == naive_dt
        for dt in utc_dts
    )


def is_unverified_legacy_create_time(
    saved_value: object,
    event_value: object,
    *,
    saved_tz: object = None,
    event_tz: object = None,
    allow_local_clock_fallback: bool = False,
) -> bool:
    """Return True when a retained offset-free timestamp lacks source-clock provenance."""
    if equivalent_create_time(
        saved_value,
        event_value,
        saved_tz=saved_tz,
        event_tz=event_tz,
        allow_local_clock_fallback=allow_local_clock_fallback,
    ):
        return False
    parsed_saved = _parse_create_time_instants(saved_value, saved_tz)
    parsed_event = _parse_create_time_instants(event_value, event_tz)
    if parsed_saved is None or parsed_event is None:
        return False
    saved_dts, prec_saved, saved_proven = parsed_saved
    event_dts, prec_event, event_proven = parsed_event
    if saved_proven or prec_saved != "minute":
        return False
    shared_precision = min(prec_saved, prec_event, key=_TIME_PRECISION_RANK.__getitem__)
    if shared_precision != "minute":
        return False
    saved_minute = _truncate_create_time(saved_dts[0], "minute")
    candidate_saved_utc = {
        saved_minute.replace(tzinfo=timezone(timedelta(seconds=offset))).astimezone(UTC)
        for offset in range(
            _MIN_UTC_OFFSET_SECONDS,
            _MAX_UTC_OFFSET_SECONDS + _TZ_OFFSET_STEP_SECONDS,
            _TZ_OFFSET_STEP_SECONDS,
        )
    }
    if event_proven:
        event_utc = {_truncate_create_time(dt, "minute") for dt in event_dts}
    else:
        event_minute = _truncate_create_time(event_dts[0], "minute")
        event_utc = {
            event_minute.replace(tzinfo=timezone(timedelta(seconds=offset))).astimezone(UTC)
            for offset in range(
                _MIN_UTC_OFFSET_SECONDS,
                _MAX_UTC_OFFSET_SECONDS + _TZ_OFFSET_STEP_SECONDS,
                _TZ_OFFSET_STEP_SECONDS,
            )
        }
    return bool(candidate_saved_utc & event_utc)


_equivalent_create_time = equivalent_create_time


def _recover_history_parent(
    path: Path,
    event: Mapping[str, Any],
    *,
    allow_content_drift: bool = False,
    prior_verified_time: str | None = None,
) -> bool:
    """Fill a missing parent only on a matching route-bound historical capture."""
    if not path.is_file():
        return False
    saved = json.loads(path.read_bytes())
    exact_keys = ("message_id", "route_key") if allow_content_drift else ("message_id", "route_key", "content")
    saved_time = saved.get("create_time") if isinstance(saved, dict) else None
    saved_tz = saved.get("create_time_tz") if isinstance(saved, dict) else None
    if (
        saved_time
        and saved_tz is None
        and prior_verified_time
        and (_parse_create_time_instants(prior_verified_time) or ((), "minute", False))[2]
        and is_unverified_legacy_create_time(
            saved_time, prior_verified_time, allow_local_clock_fallback=False
        )
    ):
        saved_time = prior_verified_time
    # The direct parent belongs to this message. A sender's Open ID is
    # app-scoped and the first capture's attribution stays exactly as stored.
    if (not isinstance(saved, dict) or "parent_id" in saved or saved.get("reply_to_bot")
            or not event.get("route_key")
            or saved.get("schema_version") != EVENT_SCHEMA_VERSION
            or any(saved.get(key) != event.get(key) for key in exact_keys)
            or any(saved.get(key) and event.get(key) and saved[key] != event[key]
                   for key in ("root_id", "thread_id", "sender_type"))
            or (saved_time and event.get("create_time")
                and not _equivalent_create_time(
                    saved_time,
                    event["create_time"],
                    saved_tz=saved_tz,
                    event_tz=event.get("create_time_tz"),
                    allow_local_clock_fallback=False,
                ))):
        return False
    write_private_json_atomic(path, {**saved, "parent_id": event["parent_id"]})
    return True


_RECONCILE_KEYS = (
    "message_id",
    "route_key",
    "content",
    "parent_id",
    "root_id",
    "thread_id",
    "sender_type",
    "create_time",
    "create_time_tz",
)


def _compact_reconcile_view(event: Mapping[str, Any]) -> dict[str, Any]:
    return {key: event[key] for key in _RECONCILE_KEYS if key in event}


def _create_time_evidence_rank(
    parsed: tuple[datetime, _CreateTimePrecision], tz_hint: object = None
) -> tuple[int, bool]:
    instant, precision = parsed
    has_provenance = instant.tzinfo is not None or _parse_tz_hint_offsets(tz_hint) is not None
    return _TIME_PRECISION_RANK[precision], has_provenance


def _qualified_verified_create_time(value: object, tz_hint: object = None) -> str:
    raw = str(value or "").strip()
    parsed = _parse_create_time(raw)
    if parsed is not None and parsed[0].tzinfo is None and isinstance(tz_hint, str):
        cleaned_tz = tz_hint.strip()
        if "/" not in cleaned_tz and _CREATE_TIME_TZ_PATTERN.fullmatch(cleaned_tz):
            return f"{raw}{cleaned_tz}"
    return raw


def _is_only_unverified_legacy_timestamp(
    existing: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    allow_content_drift: bool = False,
) -> bool:
    exact_keys = ("message_id", "route_key") if allow_content_drift else ("message_id", "route_key", "content")
    if any(existing.get(key) != candidate.get(key) for key in exact_keys):
        return False
    if any(
        existing.get(key) and candidate.get(key) and existing[key] != candidate[key]
        for key in ("parent_id", "root_id", "thread_id", "sender_type")
    ):
        return False
    return bool(
        existing.get("create_time")
        and candidate.get("create_time")
        and is_unverified_legacy_create_time(
            existing["create_time"],
            candidate["create_time"],
            saved_tz=existing.get("create_time_tz"),
            event_tz=candidate.get("create_time_tz"),
            allow_local_clock_fallback=False,
        )
    )


def _reconcile_same_batch_event(
    existing: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    allow_content_drift: bool = False,
    allow_local_clock_fallback: bool = True,
) -> dict[str, Any] | None:
    """Merge compatible duplicate observations from one page; return None on conflict."""
    exact_keys = ("message_id", "route_key") if allow_content_drift else ("message_id", "route_key", "content")
    if any(existing.get(key) != candidate.get(key) for key in exact_keys):
        return None
    if any(
        existing.get(key) and candidate.get(key) and existing[key] != candidate[key]
        for key in ("parent_id", "root_id", "thread_id", "sender_type")
    ):
        return None
    if (
        existing.get("create_time")
        and candidate.get("create_time")
        and not equivalent_create_time(
            existing["create_time"],
            candidate["create_time"],
            saved_tz=existing.get("create_time_tz"),
            event_tz=candidate.get("create_time_tz"),
            allow_local_clock_fallback=allow_local_clock_fallback,
        )
    ):
        return None
    merged = dict(existing)
    if not merged.get("create_time") and candidate.get("create_time"):
        merged["create_time"] = candidate["create_time"]
        if candidate.get("create_time_tz"):
            merged["create_time_tz"] = candidate["create_time_tz"]
    for key in ("parent_id", "root_id", "thread_id", "sender_type", "sender_id"):
        if not merged.get(key) and candidate.get(key):
            merged[key] = candidate[key]
    if existing.get("create_time") and candidate.get("create_time"):
        parsed_merged = _parse_create_time(merged.get("create_time"))
        parsed_candidate = _parse_create_time(candidate["create_time"])
        if (
            parsed_merged is not None
            and parsed_candidate is not None
            and _create_time_evidence_rank(parsed_candidate, candidate.get("create_time_tz"))
            > _create_time_evidence_rank(parsed_merged, merged.get("create_time_tz"))
        ):
            merged["create_time"] = candidate["create_time"]
            if candidate.get("create_time_tz"):
                merged["create_time_tz"] = candidate["create_time_tz"]
            else:
                merged.pop("create_time_tz", None)
    return merged


def _reconcile_disk_view_with_prior(
    disk_view: dict[str, Any],
    prior_verified: Mapping[str, str],
    prior_identities: Mapping[str, Mapping[str, str]],
) -> dict[str, Any] | None:
    mid = disk_view["message_id"]
    prior_time = prior_verified.get(mid)
    prior_id_fields = prior_identities.get(mid) or {}
    effective_disk = dict(disk_view)
    if (
        prior_time
        and effective_disk.get("create_time")
        and not effective_disk.get("create_time_tz")
        and not (_parse_create_time_instants(effective_disk["create_time"]) or ((), "minute", False))[2]
        and (_parse_create_time_instants(prior_time) or ((), "minute", False))[2]
        and is_unverified_legacy_create_time(
            effective_disk["create_time"],
            prior_time,
            allow_local_clock_fallback=False,
        )
    ):
        effective_disk["create_time"] = prior_time
    seeded_candidate: dict[str, Any] = {
        "message_id": effective_disk["message_id"],
        "content": effective_disk["content"],
        **({"route_key": effective_disk["route_key"]} if "route_key" in effective_disk else {}),
        **({"create_time": prior_time} if prior_time else {}),
        **{
            key: str(prior_id_fields[key])
            for key in ("root_id", "thread_id")
            if prior_id_fields.get(key)
        },
    }
    if len(seeded_candidate) <= (3 if "route_key" in effective_disk else 2):
        return effective_disk
    return _reconcile_same_batch_event(
        effective_disk, seeded_candidate, allow_local_clock_fallback=False
    )


def ingest_lark_event_inbox(
    *,
    project: str | Path,
    config_path: str | Path,
    events: Sequence[object],
    live_received_at_ms: int | None = None,
    execute: bool = False,
    recover_history_parent: bool = False,
    verified_create_times: Mapping[str, str] | None = None,
    verified_identities: Mapping[str, Mapping[str, str]] | None = None,
    provider_mutable_content_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Persist canonical compact events supplied by a host collector or backfill."""

    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        raise ValueError("lark event inbox is not enabled")
    inbox = config["inbox_path"]
    bot_display_name = str(config["reply"].get("bot_display_name") or "")
    bot_app_id = str(config["reply"].get("bot_app_id") or "")
    bot_open_id = str(config["reply"].get("bot_open_id") or "")
    allow_text_addressing = config["capture_scope"] == "addressed_only"

    accepted: dict[str, dict[str, Any]] = {}
    parent_candidates: dict[str, dict[str, Any]] = {}
    invalid_count = 0
    duplicate_count = 0
    verified_times_out: dict[str, str] = {}
    verified_identities_out: dict[str, dict[str, str]] = {}
    raw_disk_events: dict[str, dict[str, Any]] = {}
    conflicting_message_ids: set[str] = set()
    unverified_timestamp_refs: list[str] = []
    seen_in_batch: dict[str, dict[str, Any]] = {}
    prior_verified = verified_create_times or {}
    prior_identities = verified_identities or {}
    mutable_content_ids = frozenset(provider_mutable_content_ids or ())
    batch_observations: dict[str, dict[str, Any]] = {}

    if not recover_history_parent:
        # Ordinary ingest only needs existing message IDs in memory so large
        # inboxes never retain historical bodies across thousands of files.
        existing_message_ids = {
            event["message_id"]
            for path in sorted(inbox.glob("*.json"))
            if inbox.is_dir()
            if path.name != "processed.json"
            if (event := _event_from_file(path)) is not None
        }
        for payload in events:
            event = _event_from_payload(
                payload,
                bot_display_name=bot_display_name,
                bot_app_id=bot_app_id,
                bot_open_id=bot_open_id,
                allow_text_addressing=allow_text_addressing,
            )
            if event is None:
                invalid_count += 1
                continue
            if "create_time_tz" not in event and (
                captured_tz := local_capture_create_time_tz(event.get("create_time"))
            ) is not None:
                event["create_time_tz"] = captured_tz
            # Only the live receiver stamps an exact provider Bot mention or
            # verified reply-to-bot. Public ingest and history import cannot
            # supply freshness through event JSON.
            live_bot_mention = (
                event.get("target_mention_count") == 1
                and isinstance(payload, Mapping)
                and isinstance(payload.get("mentions"), list)
                and (bot_app_id or bot_open_id)
            )
            live_verified_reply = (
                event.get("reply_context_verified") is True
                and event.get("reply_to_bot") is True
            )
            if (
                type(live_received_at_ms) is int
                and live_received_at_ms > 0
                and not event.get("historical_context_only")
                and event.get("sender_type") == "user"
                and (live_bot_mention or live_verified_reply)
            ):
                event["live_mention_received_at_ms"] = live_received_at_ms
            message_id = event["message_id"]
            if message_id in existing_message_ids or message_id in accepted:
                duplicate_count += 1
                continue
            accepted[message_id] = event
    else:
        parsed_events = [
            _event_from_payload(
                payload,
                bot_display_name=bot_display_name,
                bot_app_id=bot_app_id,
                bot_open_id=bot_open_id,
                allow_text_addressing=allow_text_addressing,
            )
            for payload in events
        ]
        incoming_ids = {
            event["message_id"] for event in parsed_events if event is not None
        }
        existing_events: dict[str, dict[str, Any]] = {}
        if inbox.is_dir() and incoming_ids:
            for path in inbox.glob("*.json"):
                if path.name == "processed.json":
                    continue
                existing = _event_from_file(path)
                if existing is not None and existing["message_id"] in incoming_ids:
                    existing_events.setdefault(
                        existing["message_id"], _compact_reconcile_view(existing)
                    )
        raw_disk_events = dict(existing_events)
        for mid, existing in list(existing_events.items()):
            seeded = _reconcile_disk_view_with_prior(
                existing, prior_verified, prior_identities
            )
            if seeded is None:
                conflicting_message_ids.add(mid)
            else:
                existing_events[mid] = seeded

        for raw_payload, event in zip(events, parsed_events):
            if event is None:
                invalid_count += 1
                continue
            if "create_time_tz" not in event and (
                captured_tz := local_capture_create_time_tz(event.get("create_time"))
            ) is not None:
                event["create_time_tz"] = captured_tz
            # Only the live receiver stamps an exact provider Bot mention or
            # verified reply-to-bot. Public ingest and history import cannot
            # supply freshness through event JSON.
            live_bot_mention = (
                event.get("target_mention_count") == 1
                and isinstance(raw_payload, Mapping)
                and isinstance(raw_payload.get("mentions"), list)
                and (bot_app_id or bot_open_id)
            )
            live_verified_reply = (
                event.get("reply_context_verified") is True
                and event.get("reply_to_bot") is True
            )
            if (
                type(live_received_at_ms) is int
                and live_received_at_ms > 0
                and not event.get("historical_context_only")
                and event.get("sender_type") == "user"
                and (live_bot_mention or live_verified_reply)
            ):
                event["live_mention_received_at_ms"] = live_received_at_ms
            message_id = event["message_id"]
            if message_id in conflicting_message_ids:
                invalid_count += 1
                continue
            existing_on_disk = existing_events.get(message_id)
            prev_in_batch = batch_observations.get(message_id)
            if prev_in_batch is not None:
                # Observations within the same provider page must agree strictly.
                batch_merged = _reconcile_same_batch_event(prev_in_batch, event)
                if batch_merged is None:
                    conflicting_message_ids.add(message_id)
                    accepted.pop(message_id, None)
                    parent_candidates.pop(message_id, None)
                    invalid_count += 1
                    continue
                batch_observations[message_id] = batch_merged
                if existing_on_disk is not None:
                    allow_drift = message_id in mutable_content_ids
                    merged = _reconcile_same_batch_event(
                        existing_on_disk,
                        batch_merged,
                        allow_content_drift=allow_drift,
                        allow_local_clock_fallback=False,
                    )
                    if merged is None:
                        if _is_only_unverified_legacy_timestamp(
                            existing_on_disk,
                            batch_merged,
                            allow_content_drift=allow_drift,
                        ):
                            ref = external_event_ref(message_id)
                            if ref not in unverified_timestamp_refs:
                                unverified_timestamp_refs.append(ref)
                        conflicting_message_ids.add(message_id)
                        accepted.pop(message_id, None)
                        parent_candidates.pop(message_id, None)
                        invalid_count += 1
                        continue
                else:
                    merged = batch_merged
                seen_in_batch[message_id] = merged
                if message_id in accepted:
                    accepted[message_id] = merged
                if merged.get("parent_id") and (
                    existing_on_disk is None or "parent_id" not in existing_on_disk
                ):
                    parent_candidates[message_id] = merged
                duplicate_count += 1
                continue
            batch_observations[message_id] = event
            if existing_on_disk is not None:
                allow_drift = message_id in mutable_content_ids
                merged = _reconcile_same_batch_event(
                    existing_on_disk,
                    event,
                    allow_content_drift=allow_drift,
                    allow_local_clock_fallback=False,
                )
                if merged is None:
                    if _is_only_unverified_legacy_timestamp(
                        existing_on_disk,
                        event,
                        allow_content_drift=allow_drift,
                    ):
                        ref = external_event_ref(message_id)
                        if ref not in unverified_timestamp_refs:
                            unverified_timestamp_refs.append(ref)
                    conflicting_message_ids.add(message_id)
                    accepted.pop(message_id, None)
                    parent_candidates.pop(message_id, None)
                    invalid_count += 1
                    continue
                seen_in_batch[message_id] = merged
                if merged.get("parent_id") and "parent_id" not in existing_on_disk:
                    parent_candidates[message_id] = merged
                duplicate_count += 1
                continue
            seen_in_batch[message_id] = event
            if event.get("parent_id"):
                parent_candidates[message_id] = event
            accepted[message_id] = event

    recovered = False
    if execute and (accepted or parent_candidates):
        inbox.mkdir(parents=True, exist_ok=True)
        os.chmod(inbox, 0o700)
        settlement_lock = inbox / ".state" / "settlement"
        if not recover_history_parent:
            for message_id, event in list(accepted.items()):
                path = inbox / f"{message_id}.json"
                with exclusive_file_lock(settlement_lock, operation="ingest_lark_event_inbox"):
                    if _event_from_file(path) is not None:
                        del accepted[message_id]
                        duplicate_count += 1
                        continue
                    write_private_json_atomic(path, {"schema_version": EVENT_SCHEMA_VERSION, **event})
        else:
            # Reconcile with the actual capture under the same lock used by
            # realtime delivery and settlement. Release it between messages.
            for message_id in dict.fromkeys([*accepted, *parent_candidates]):
                path = inbox / f"{message_id}.json"
                with exclusive_file_lock(settlement_lock, operation="capture_lark_event_inbox"):
                    event = accepted.get(message_id)
                    on_disk = _event_from_file(path)
                    if event is not None and on_disk is None:
                        write_private_json_atomic(path, {"schema_version": EVENT_SCHEMA_VERSION, **event})
                        continue
                    if event is not None:
                        del accepted[message_id]
                        duplicate_count += 1
                    if on_disk is None:
                        invalid_count += 1
                        continue
                    disk_view = _compact_reconcile_view(on_disk)
                    raw_disk_events[message_id] = disk_view
                    seeded = _reconcile_disk_view_with_prior(disk_view, prior_verified, prior_identities)
                    allow_drift = message_id in mutable_content_ids
                    merged = None if seeded is None else _reconcile_same_batch_event(
                        seeded,
                        batch_observations[message_id],
                        allow_content_drift=allow_drift,
                        allow_local_clock_fallback=False,
                    )
                    if merged is None:
                        if seeded is not None and _is_only_unverified_legacy_timestamp(
                            seeded,
                            batch_observations[message_id],
                            allow_content_drift=allow_drift,
                        ):
                            ref = external_event_ref(message_id)
                            if ref not in unverified_timestamp_refs:
                                unverified_timestamp_refs.append(ref)
                        conflicting_message_ids.add(message_id)
                        invalid_count += 1
                        continue
                    seen_in_batch[message_id] = merged
                    if merged.get("parent_id") and "parent_id" not in disk_view:
                        recovered |= _recover_history_parent(
                            path,
                            merged,
                            allow_content_drift=allow_drift,
                            prior_verified_time=prior_verified.get(message_id),
                        )

    if recover_history_parent:
        for mid, item in seen_in_batch.items():
            if mid in conflicting_message_ids or mid in accepted:
                continue
            disk_item = raw_disk_events.get(mid)
            if disk_item is None:
                continue
            item_time = item.get("create_time")
            if item_time:
                disk_time = disk_item.get("create_time")
                qualified_item_time = _qualified_verified_create_time(
                    item_time, item.get("create_time_tz")
                )
                if not disk_time:
                    verified_times_out[mid] = qualified_item_time
                else:
                    parsed_item = _parse_create_time(item_time)
                    parsed_disk = _parse_create_time(disk_time)
                    if (
                        parsed_item is not None
                        and parsed_disk is not None
                        and _create_time_evidence_rank(
                            parsed_item, item.get("create_time_tz")
                        )
                        > _create_time_evidence_rank(
                            parsed_disk, disk_item.get("create_time_tz")
                        )
                    ):
                        verified_times_out[mid] = qualified_item_time
            id_fields = {
                key: str(item[key])
                for key in ("root_id", "thread_id")
                if isinstance(item.get(key), str)
                and item[key]
                and not disk_item.get(key)
            }
            if id_fields:
                verified_identities_out[mid] = id_fields
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_ingest_v0",
        "execute": execute,
        "requested_count": len(events),
        "accepted_count": len(accepted),
        "invalid_count": invalid_count,
        "duplicate_count": duplicate_count,
        "write_performed": bool(execute and (accepted or recovered)),
        **(
            {
                "verified_create_times": verified_times_out,
                "verified_identities": verified_identities_out,
                **(
                    {"unverified_timestamp_refs": unverified_timestamp_refs}
                    if unverified_timestamp_refs
                    else {}
                ),
            }
            if recover_history_parent
            else {}
        ),
        "local_private_content_returned": False,
        "external_reads_performed": False,
        "external_writes_performed": False,
    }


def promote_lark_event_inbox_co_addressed_item(
    *, project: str | Path, config_path: str | Path, message_id: str,
    observed_event: Mapping[str, object] | None = None,
) -> bool:
    """Restore direct manager addressing when a deferred item recovers uncompleted."""

    if not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return False
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        return False
    path = Path(config["inbox_path"]) / f"{message_id}.json"
    if not path.is_file() or (observed_event is not None and observed_event.get("message_id") != message_id):
        return False
    with exclusive_file_lock(
        path.parent / ".state" / "settlement", operation="promote_lark_event_inbox_co_addressed_item",
    ):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(payload, dict) or payload.get("worker_co_addressed") is not True:
            return False
        updated = dict(payload)
        # Stored events keep mention counts only. Re-evaluate the provider's
        # audience evidence from this delivery against the current bot.
        if observed_event is not None and isinstance(observed_event.get("mentions"), list):
            updated["mentions"] = observed_event["mentions"]
        updated.pop("worker_co_addressed", None)
        updated.pop("addressed_to_bot", None)
        normalized = _event_from_payload(
            updated,
            bot_display_name=str(config["reply"].get("bot_display_name") or ""),
            bot_app_id=str(config["reply"].get("bot_app_id") or ""),
            bot_open_id=str(config["reply"].get("bot_open_id") or ""),
            allow_text_addressing=config["capture_scope"] == "addressed_only",
        )
        if normalized is None:
            return False
        write_private_json_atomic(
            path, {"schema_version": EVENT_SCHEMA_VERSION, **normalized}
        )
        return True


def mark_lark_event_inbox_bot_loop_guarded(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    reason: str,
) -> bool:
    """Persist loop-guard downgrade metadata onto an already-captured inbox item."""

    if not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return False
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        return False
    inbox = Path(config["inbox_path"])
    path = inbox / f"{message_id}.json"
    if not path.is_file():
        return False
    with exclusive_file_lock(
        inbox / ".state" / "settlement",
        operation="mark_lark_event_inbox_bot_loop_guarded",
    ):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(payload, dict):
            return False
        guard_reason = (
            reason
            if reason in BOT_LOOP_GUARD_REASONS
            else "bot_loop_cooldown"
        )
        if (
            payload.get("bot_loop_guarded") is True
            and payload.get("bot_loop_guard_reason") == guard_reason
            and payload.get("addressed_to_bot") is False
            and "bot_loop_admitted" not in payload
            and "bot_loop_admitted_recipient" not in payload
        ):
            return False
        updated = dict(payload)
        updated.pop("bot_loop_admitted", None)
        updated.pop("bot_loop_admitted_recipient", None)
        updated["bot_loop_guarded"] = True
        updated["bot_loop_guard_reason"] = guard_reason
        normalized = _event_from_payload(
            updated,
            bot_display_name=str(config["reply"].get("bot_display_name") or ""),
            bot_app_id=str(config["reply"].get("bot_app_id") or ""),
            bot_open_id=str(config["reply"].get("bot_open_id") or ""),
            allow_text_addressing=config["capture_scope"] == "addressed_only",
        )
        if normalized is None:
            return False
        write_private_json_atomic(
            path, {"schema_version": EVENT_SCHEMA_VERSION, **normalized}
        )
        return True


def mark_lark_event_inbox_bot_loop_admitted(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    recipient_key: str | None = None,
) -> bool:
    """Persist a durable per-binding loop-guard admission receipt onto a captured inbox item."""

    if not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return False
    normalized_recipient = (
        recipient_key.strip()
        if isinstance(recipient_key, str) and _BOT_LOOP_RECIPIENT_PATTERN.fullmatch(recipient_key.strip())
        else None
    )
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        return False
    inbox = Path(config["inbox_path"])
    path = inbox / f"{message_id}.json"
    if not path.is_file():
        return False
    with exclusive_file_lock(
        inbox / ".state" / "settlement",
        operation="mark_lark_event_inbox_bot_loop_admitted",
    ):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if not isinstance(payload, dict):
            return False
        if (
            payload.get("bot_loop_guarded") is True
            or payload.get("historical_context_only") is True
        ):
            return False
        if (
            payload.get("bot_loop_admitted") is True
            and payload.get("bot_loop_admitted_recipient") == normalized_recipient
        ):
            return False
        updated = dict(payload)
        updated["bot_loop_admitted"] = True
        if normalized_recipient is not None:
            updated["bot_loop_admitted_recipient"] = normalized_recipient
        else:
            updated.pop("bot_loop_admitted_recipient", None)
        normalized = _event_from_payload(
            updated,
            bot_display_name=str(config["reply"].get("bot_display_name") or ""),
            bot_app_id=str(config["reply"].get("bot_app_id") or ""),
            bot_open_id=str(config["reply"].get("bot_open_id") or ""),
            allow_text_addressing=config["capture_scope"] == "addressed_only",
        )
        if normalized is None:
            return False
        write_private_json_atomic(
            path, {"schema_version": EVENT_SCHEMA_VERSION, **normalized}
        )
        return True


def inspect_lark_event_inbox(
    *, project: str | Path, config_path: str | Path, limit: int = 20, material_only: bool = False
) -> dict[str, Any]:
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        return {
            "ok": True,
            "schema_version": "lark_event_inbox_projection_v0",
            "enabled": False,
            "configured": config["configured"],
            "capture_scope": config["capture_scope"],
            "thread_complete": config["thread_complete"],
            "pending_count": 0,
            "items": [],
            "local_private_content_returned": False,
            "external_reads_performed": False,
        }
    inbox = config["inbox_path"]
    processed = _load_processed(inbox / "processed.json")
    pending, captured_count, invalid_count = _pending_events(config)
    pending_count = len(pending)
    if material_only:
        pending = [
            event for event in pending
            if config["material_review"]["enabled"] and _event_attention_kind(
                event,
                bot_display_name=str(config["reply"].get("bot_display_name") or ""),
                capture_scope=config["capture_scope"],
            ) is None
        ]
    requested_limit = int(limit)
    # Internal retention/retry callers use zero to read the complete pending
    # projection. Public callers retain the historical 1..100 bound.
    bounded = (
        pending
        if requested_limit <= 0
        else pending[: max(1, min(requested_limit, 100))]
    )
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_projection_v0",
        "enabled": True,
        "configured": True,
        "capture_scope": config["capture_scope"],
        "thread_complete": config["thread_complete"],
        "reply_guidance": {
            "placement_policy": config["reply"]["placement_policy"],
            "editorial_style": config["reply"]["editorial_style"],
        },
        "coverage_warning": (
            None
            if config["thread_complete"]
            else "addressed_only capture does not include unaddressed thread replies"
        ),
        "pending_count": pending_count,
        "captured_count": captured_count,
        "returned_count": len(bounded),
        "processed_count": len(processed),
        "invalid_count": invalid_count,
        "items": bounded,
        "local_private_content_returned": bool(bounded),
        "external_reads_performed": False,
        "instruction": (
            "For an actionable item, first run `loopx lark-inbox processing` for "
            "its message_id, then translate it into a todo, vision correction, PR "
            "update, or no-follow-up rationale. Send and verify any required reply "
            "before acknowledging the message_id. Follow reply_guidance for "
            "placement and editorial style. If no reply is required, run "
            "`loopx lark-inbox material-review` with a committed effect receipt "
            "or an explicit no-follow-up rationale; the command settles the "
            "message idempotently without sending a reply."
        ),
    }


def _material_review_ledger(inbox: Path) -> tuple[Path, dict[str, Any]]:
    path = inbox / "material-review" / "receipts.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return path, {
            "schema_version": MATERIAL_REVIEW_LEDGER_SCHEMA_VERSION,
            "receipts": {},
        }
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != MATERIAL_REVIEW_LEDGER_SCHEMA_VERSION
        or not isinstance(payload.get("receipts"), dict)
    ):
        raise ValueError("lark material-review receipt ledger is invalid")
    return path, payload


def _inspect_state_path(
    path: Path,
    *,
    directory: bool = False,
) -> Literal["readable", "missing", "unavailable"]:
    """Inspect a local inbox state file or directory without following symlinks."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    if directory:
        return "readable" if stat.S_ISDIR(st.st_mode) else "unavailable"
    if not stat.S_ISREG(st.st_mode):
        return "unavailable"
    try:
        with path.open("rb"):
            pass
    except OSError:
        return "unavailable"
    return "readable"


def inspect_material_review_capture_path(
    path: Path,
) -> Literal["readable", "missing", "unavailable"]:
    """Inspect a captured Lark event path without following symlinks."""
    return _inspect_state_path(path, directory=False)


def read_captured_material_review_event(
    path: Path, message_id: str
) -> tuple[Literal["readable", "missing", "unavailable"], dict[str, Any] | None]:
    """Read and verify one captured Lark event JSON file without following symlinks."""
    state = inspect_material_review_capture_path(path)
    if state != "readable":
        return state, None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        event = _event_from_payload(raw)
        if event is None or event["message_id"] != message_id:
            return "unavailable", None
        return "readable", event
    except (OSError, ValueError, TypeError):
        return "unavailable", None


def read_material_review(
    config: Mapping[str, Any], message: str, *, reviewed_event: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Observe the event-bound decision; ledger commit and inbox ACK are separate facts."""
    if not MESSAGE_ID_PATTERN.fullmatch(message):
        raise ValueError("material review requires a valid Lark message id")
    result = {
        "ok": True,
        "schema_version": "lark_material_review_readback_v0",
        "write_performed": False,
    }
    if not config["enabled"]:
        return {**result, "ok": False, "status": "inbox_unavailable"}
    inbox = config["inbox_path"]
    capture_file = inbox / f"{message}.json"
    capture_state, event = read_captured_material_review_event(capture_file, message)
    if capture_state == "missing":
        return {**result, "status": "not_captured"}
    if capture_state == "unavailable" or event is None:
        return {**result, "ok": False, "status": "readback_unavailable"}
    if reviewed_event is not None and event != reviewed_event:
        return {**result, "ok": False, "status": "source_changed"}
    try:
        # The writer saves the decision before the ACK. Read the ACK first to avoid
        # treating a concurrent successful settlement as an ACK without a receipt.
        processed_path = inbox / "processed.json"
        processed_state = _inspect_state_path(processed_path)
        if processed_state == "unavailable":
            return {**result, "ok": False, "status": "readback_unavailable"}
        processed = (
            False
            if processed_state == "missing"
            else message in _load_processed(processed_path, strict=True)
        )
        ledger_path = inbox / "material-review" / "receipts.json"
        ledger_dir_state = _inspect_state_path(ledger_path.parent, directory=True)
        if ledger_dir_state == "unavailable":
            return {**result, "ok": False, "status": "readback_unavailable"}
        ledger_state = (
            "missing"
            if ledger_dir_state == "missing"
            else _inspect_state_path(ledger_path)
        )
        if ledger_state == "unavailable":
            return {**result, "ok": False, "status": "readback_unavailable"}
        ledger: dict[str, Any] = (
            {"schema_version": MATERIAL_REVIEW_LEDGER_SCHEMA_VERSION, "receipts": {}}
            if ledger_state == "missing"
            else _material_review_ledger(inbox)[1]
        )
        if message in ledger["receipts"]:
            receipt = ledger["receipts"][message]
            if not isinstance(receipt, dict):
                raise ValueError("invalid disposition")
            event_ref = external_event_ref(event["event_id"])
            effect_ref = receipt.get("effect_ref")
            if (receipt.get("event_ref") != event_ref or receipt.get("status") != "committed"
                    or not isinstance(effect_ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{24}", effect_ref)):
                raise ValueError("invalid disposition reference")
            effect = ExternalEffectKind(receipt.get("effect_kind"))
            return {**result, "status": "committed", "acknowledged": processed, "receipt": {
                "event_ref": event_ref, "effect_ref": effect_ref, "effect_kind": effect.value,
            }}
        addressed = _event_attention_kind(
            event,
            bot_display_name=str(config["reply"].get("bot_display_name") or ""),
            capture_scope=str(config["capture_scope"]),
        )
        if addressed is not None or not config["material_review"]["enabled"]:
            return {**result, "status": "not_material_review"}
        if processed:
            return {**result, "status": "processed_without_receipt"}
        return {**result, "status": "pending"}
    except (OSError, ValueError, TypeError):
        return {**result, "ok": False, "status": "readback_unavailable"}


def _write_material_review_ledger(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    write_private_json_atomic(path, payload)


def _acknowledge_lark_event_inbox_state(
    *,
    inbox: Path,
    message_ids: Sequence[str],
    execute: bool,
) -> dict[str, Any]:
    processed_path = inbox / "processed.json"
    existing = _load_processed(processed_path)
    added = [value for value in message_ids if value not in existing]
    if execute and added:
        inbox.mkdir(parents=True, exist_ok=True)
        os.chmod(inbox, 0o700)
        merged = sorted(existing | set(added))
        payload = {
            "schema_version": PROCESSED_SCHEMA_VERSION,
            "message_ids": merged,
            "last_processed_at": datetime.now(UTC).isoformat(),
        }
        write_private_json_atomic(processed_path, payload)
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_ack_v0",
        "execute": execute,
        "requested_count": len(message_ids),
        "new_count": len(added),
        "already_acknowledged_count": len(message_ids) - len(added),
        "write_performed": bool(execute and added),
        "message_ids": list(message_ids),
        "local_private_content_captured": False,
        "external_writes_performed": False,
    }


def settle_lark_event_inbox_material_review(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    effect_receipt: Mapping[str, Any] | None = None,
    no_follow_up_reason: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Settle one unaddressed material only after an event-bound durable decision."""

    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"] or not config["material_review"]["enabled"]:
        raise ValueError("lark inbox material_review is not enabled")
    message = str(message_id or "").strip()
    if not MESSAGE_ID_PATTERN.fullmatch(message):
        raise ValueError("material review requires a valid Lark message id")
    inbox = config["inbox_path"]
    event = _event_from_file(inbox / f"{message}.json")
    if event is None:
        raise ValueError("material review message is not captured")
    kind = _event_attention_kind(
        event,
        bot_display_name=str(config["reply"].get("bot_display_name") or ""),
        capture_scope=str(config["capture_scope"]),
    )
    if kind is not None:
        raise ValueError("addressed Lark events must use the reply_due settlement path")

    normalized_reason = " ".join(str(no_follow_up_reason or "").split())
    if effect_receipt is not None and normalized_reason:
        raise ValueError(
            "material review accepts either effect_receipt or no_follow_up_reason"
        )
    if effect_receipt is None and not normalized_reason:
        raise ValueError(
            "material review requires effect_receipt or no_follow_up_reason"
        )
    if len(normalized_reason) > 400:
        raise ValueError("material review no_follow_up_reason is too long")
    receipt: Mapping[str, Any]
    if effect_receipt is not None:
        receipt = effect_receipt
    else:
        rationale_digest = hashlib.sha256(
            f"{event['event_id']}\0{normalized_reason}".encode()
        ).hexdigest()[:24]
        receipt = {
            "schema_version": EFFECT_RECEIPT_SCHEMA_VERSION,
            "event_id": str(event["event_id"]),
            "effect_id": f"no-follow-up-{rationale_digest}",
            "effect_kind": ExternalEffectKind.NO_FOLLOW_UP.value,
            "status": "committed",
        }
    decision = decide_external_event_ack(
        event_id=str(event["event_id"]),
        effect_receipt=receipt,
        response_policy=ExternalResponsePolicy.NO_RESPONSE.value,
    )
    if not decision["ack_allowed"]:
        return {
            "ok": False,
            "schema_version": "lark_event_inbox_material_review_settlement_v0",
            "status": str(decision["reason"]),
            "execute": execute,
            "event_ref": external_event_ref(str(event["event_id"])),
            "ack_decision": decision,
            "write_performed": False,
            "local_private_content_returned": False,
        }
    event_ref = external_event_ref(str(event["event_id"]))
    effect_ref = external_event_ref(str(receipt.get("effect_id") or ""))
    compact_receipt = {
        "event_ref": event_ref,
        "effect_ref": effect_ref,
        "effect_kind": str(receipt.get("effect_kind") or ""),
        "status": "committed",
    }
    lock = (
        exclusive_file_lock(
            inbox / ".state" / "settlement",
            operation="settle_lark_event_inbox_material_review",
        )
        if execute
        else nullcontext()
    )
    with lock:
        # A concurrent delivery can promote material to reply_due while the
        # effect is being checked. Commit only against the event we reviewed.
        if execute and _event_from_file(inbox / f"{message}.json") != event:
            raise ValueError("material review source changed; read a fresh quota decision")
        ledger_path, ledger = _material_review_ledger(inbox)
        receipts = dict(ledger["receipts"])
        existing_receipt = receipts.get(message)
        if existing_receipt is not None and existing_receipt != compact_receipt:
            return {
                "ok": False,
                "schema_version": "lark_event_inbox_material_review_settlement_v0",
                "status": "material_review_receipt_conflict",
                "execute": execute,
                "event_ref": event_ref,
                "write_performed": False,
                "local_private_content_returned": False,
            }
        processed = _load_processed(inbox / "processed.json")
        if message in processed and existing_receipt is None:
            return {
                "ok": False,
                "schema_version": "lark_event_inbox_material_review_settlement_v0",
                "status": "material_review_receipt_missing_for_processed_event",
                "execute": execute,
                "event_ref": event_ref,
                "write_performed": False,
                "local_private_content_returned": False,
            }
        ledger_written = False
        if execute and existing_receipt is None:
            receipts[message] = compact_receipt
            _write_material_review_ledger(
                ledger_path,
                {
                    "schema_version": MATERIAL_REVIEW_LEDGER_SCHEMA_VERSION,
                    "receipts": receipts,
                    "updated_at": datetime.now(UTC).isoformat(),
                },
            )
            ledger_written = True
        acknowledged = _acknowledge_lark_event_inbox_state(
            inbox=inbox,
            message_ids=[message],
            execute=execute,
        )
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_material_review_settlement_v0",
        "status": (
            "preview_ready"
            if not execute and int(acknowledged.get("new_count") or 0) > 0
            else "settled"
            if int(acknowledged.get("new_count") or 0) > 0
            else "already_settled"
        ),
        "execute": execute,
        "event_ref": event_ref,
        "effect_kind": str(receipt.get("effect_kind") or ""),
        "effect_ref": effect_ref,
        "receipt_recorded": existing_receipt is not None or ledger_written,
        "write_performed": bool(
            ledger_written or acknowledged.get("write_performed") is True
        ),
        "local_private_content_returned": False,
    }


def lark_event_inbox_contains_text(
    *, project: str | Path, config_path: str | Path, text: str
) -> bool:
    """Return content-free exact evidence from persisted configured-chat history."""

    needle = " ".join(str(text or "").split())
    if not needle:
        raise ValueError("lark inbox history lookup requires non-empty text")
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"] or not config["thread_complete"]:
        return False
    inbox = config["inbox_path"]
    return any(
        needle in str(event.get("content") or "")
        for path in (inbox.glob("*.json") if inbox.is_dir() else [])
        if path.name != "processed.json"
        if (event := _event_from_file(path)) is not None
    )


def is_lark_event_inbox_processed(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
) -> bool:
    """Return True when ``message_id`` already has a processed ACK receipt."""

    if not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return False
    try:
        config = load_lark_event_inbox_config(project=project, config_path=config_path)
    except (OSError, ValueError):
        return False
    inbox = config.get("inbox_path")
    if config.get("enabled") is not True or not isinstance(inbox, Path):
        return False
    return message_id in _load_processed(inbox / "processed.json")


def is_lark_event_inbox_bot_loop_admitted(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    recipient_key: str | None = None,
) -> bool:
    """Return True when ``message_id`` carries a durable per-binding loop-guard admission receipt."""

    if not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return False
    try:
        config = load_lark_event_inbox_config(project=project, config_path=config_path)
    except (OSError, ValueError):
        return False
    inbox = config.get("inbox_path")
    if config.get("enabled") is not True or not isinstance(inbox, Path):
        return False
    event = _event_from_file(inbox / f"{message_id}.json")
    if (
        event is None
        or event.get("bot_loop_guarded") is True
        or event.get("bot_loop_admitted") is not True
    ):
        return False
    if recipient_key is not None:
        return event.get("bot_loop_admitted_recipient") == recipient_key.strip()
    return True


def existing_lark_event_inbox_bot_loop_guard(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
) -> str | None:
    """Return the persisted loop-guard reason if ``message_id`` was already downgraded in this inbox."""

    if not MESSAGE_ID_PATTERN.fullmatch(message_id):
        return None
    try:
        config = load_lark_event_inbox_config(project=project, config_path=config_path)
    except (OSError, ValueError):
        return None
    inbox = config.get("inbox_path")
    if config.get("enabled") is not True or not isinstance(inbox, Path):
        return None
    event = _event_from_file(inbox / f"{message_id}.json")
    if event is None or event.get("bot_loop_guarded") is not True:
        return None
    reason = str(event.get("bot_loop_guard_reason") or "").strip()
    return reason if reason in BOT_LOOP_GUARD_REASONS else "bot_loop_cooldown"


def acknowledge_lark_event_inbox(
    *,
    project: str | Path,
    config_path: str | Path,
    message_ids: Sequence[str],
    execute: bool = False,
) -> dict[str, Any]:
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        raise ValueError("lark event inbox is not enabled")
    normalized = list(
        dict.fromkeys(
            str(value).strip()
            for value in message_ids
            if MESSAGE_ID_PATTERN.fullmatch(str(value).strip())
        )
    )
    if not normalized or len(normalized) != len(message_ids):
        raise ValueError("ack requires valid Lark message ids")
    inbox = config["inbox_path"]
    lock = (
        exclusive_file_lock(
            inbox / ".state" / "settlement",
            operation="acknowledge_lark_event_inbox",
        )
        if execute
        else nullcontext()
    )
    with lock:
        return _acknowledge_lark_event_inbox_state(
            inbox=inbox,
            message_ids=normalized,
            execute=execute,
        )
