from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from enum import Enum, auto
from pathlib import Path
from time import monotonic, time
from typing import Any

from ...file_lock import exclusive_file_lock
from ..external_connector_runtime import external_event_ref
from .event_inbox import (
    MESSAGE_ID_PATTERN,
    _event_from_file,
    _inspect_state_path,
    _load_processed,
    load_lark_event_inbox_config,
    read_captured_material_review_event,
)
from .private_json import write_private_json_atomic
from .identity_shapes import LARK_APP_ID_PATTERN, LARK_OPEN_ID_PATTERN, reply_parent_observations
from .inbox_reactions import complete_lark_event_inbox_reactions
from .joined_chat_speak_policy import (
    consume_dynamic_joined_inbox_one_shot_grant,
    is_dynamic_joined_inbox_outbound_allowed,
)
from .ts_bridge import (
    lark_markdown_post_content,
    lark_markdown_preview_matches,
    lark_markdown_readback_matches,
)

from .outbound import (
    LarkOutboundTextError,
    DEFAULT_LARK_TEXT_LIMIT,
    LARK_POST_REQUEST_MAX_BYTES,
    expected_lark_mention_identities,
    lark_member_identities,
    lark_provider_preview_matches_outbound,
    lark_readback_matches_outbound,
    normalize_lark_outbound_text,
    validate_lark_text_request_size,
)

CommandRunner = Callable[[Sequence[str]], Mapping[str, Any]]
PublisherAttemptRecorder = Callable[[Mapping[str, str | None], Mapping[str, str]], None]
# Internal transport callback: return the freshly Core-verified App name and
# exact source verdict separately. A changed source is not an identity mismatch.
# Neither observation is reused by a later operation.
SourceAuthorityVerifier = Callable[[str, str, str], tuple[str | None, bool]]
BOT_IDENTITY_VERIFY_ATTEMPTS = 3
REPLY_RECEIPT_LEDGER_SCHEMA_VERSION = "lark_event_inbox_reply_receipt_ledger_v0"
REPLY_RECEIPT_PURPOSE_FINAL_ANSWER = "final_answer"
_PROVIDER_RECEIPT_PATTERN = re.compile(r"^sha256:[0-9a-f]{16,64}$")


def _reply_receipt_ledger(inbox: Path) -> tuple[Path, dict[str, Any]]:
    path = inbox / "replies" / "receipts.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return path, {
            "schema_version": REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
            "receipts": {},
        }
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != REPLY_RECEIPT_LEDGER_SCHEMA_VERSION
        or not isinstance(payload.get("receipts"), dict)
    ):
        raise ValueError("lark reply receipt ledger is invalid")
    return path, payload


def material_review_event_receipt_enabled(config: Mapping[str, Any] | None) -> bool:
    """Return True only when the route explicitly enables material_review."""
    if not isinstance(config, Mapping):
        return False
    material_review = config.get("material_review")
    return isinstance(material_review, Mapping) and material_review.get("enabled") is True


def record_verified_reply_receipt(
    config: Mapping[str, Any],
    message_id: str,
    *,
    event_id: str,
    provider_receipt: str,
    reply_message_id: str | None,
    receipt_purpose: str = REPLY_RECEIPT_PURPOSE_FINAL_ANSWER,
) -> bool:
    """Persist an event-bound, content-free receipt for a verified inbox reply."""
    message = str(message_id or "").strip()
    if not config.get("enabled") or not MESSAGE_ID_PATTERN.fullmatch(message):
        return False
    if not event_id or not _PROVIDER_RECEIPT_PATTERN.fullmatch(str(provider_receipt or "")):
        return False
    inbox = config.get("inbox_path")
    if not isinstance(inbox, Path) or not inbox.is_dir():
        return False
    event_ref = external_event_ref(event_id)
    normalized_purpose = (
        str(receipt_purpose).strip()
        if isinstance(receipt_purpose, str) and str(receipt_purpose).strip()
        else ""
    )
    entry: dict[str, Any] = {
        "event_ref": event_ref,
        "provider_receipt": str(provider_receipt),
        "status": "sent_verified",
        **({"message_ref": str(reply_message_id)} if isinstance(reply_message_id, str) and reply_message_id else {}),
        **({"receipt_purpose": normalized_purpose} if normalized_purpose else {}),
    }
    with exclusive_file_lock(inbox / ".state" / "settlement", operation="record_verified_reply_receipt"):
        ledger_path, ledger = _reply_receipt_ledger(inbox)
        receipts = dict(ledger["receipts"])
        existing = receipts.get(message)
        if (
            isinstance(existing, dict)
            and existing.get("event_ref") == event_ref
            and existing.get("status") == "sent_verified"
            and (
                not normalized_purpose
                or existing.get("receipt_purpose") == normalized_purpose
            )
        ):
            return False
        receipts[message] = entry
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(ledger_path.parent, 0o700)
        write_private_json_atomic(
            ledger_path,
            {
                "schema_version": REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
                "receipts": receipts,
                "updated_at": datetime.now(UTC).isoformat(),
            },
        )
    return True


def read_verified_reply_receipt(
    config: Mapping[str, Any],
    message: str,
    *,
    reviewed_event: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Observe a verified event-bound reply receipt; ledger commit and ACK are separate facts."""
    if not MESSAGE_ID_PATTERN.fullmatch(message):
        raise ValueError("reply receipt readback requires a valid Lark message id")
    result = {
        "ok": True,
        "schema_version": "lark_reply_receipt_readback_v0",
        "write_performed": False,
    }
    if not config.get("enabled"):
        return {**result, "ok": False, "status": "inbox_unavailable"}
    inbox = config["inbox_path"]
    capture_state, event = read_captured_material_review_event(inbox / f"{message}.json", message)
    if capture_state == "missing":
        return {**result, "status": "not_captured"}
    if capture_state == "unavailable" or event is None:
        return {**result, "ok": False, "status": "readback_unavailable"}
    if reviewed_event is not None and event != reviewed_event:
        return {**result, "ok": False, "status": "source_changed"}
    try:
        processed_path = inbox / "processed.json"
        processed_state = _inspect_state_path(processed_path)
        if processed_state == "unavailable":
            return {**result, "ok": False, "status": "readback_unavailable"}
        processed = (
            False
            if processed_state == "missing"
            else message in _load_processed(processed_path, strict=True)
        )
        ledger_path = inbox / "replies" / "receipts.json"
        ledger_dir_state = _inspect_state_path(ledger_path.parent, directory=True)
        if ledger_dir_state == "unavailable":
            return {**result, "ok": False, "status": "readback_unavailable"}
        ledger_state = "missing" if ledger_dir_state == "missing" else _inspect_state_path(ledger_path)
        if ledger_state == "unavailable":
            return {**result, "ok": False, "status": "readback_unavailable"}
        if ledger_state == "missing":
            return {**result, "status": "pending", "acknowledged": processed}
        _, ledger = _reply_receipt_ledger(inbox)
        receipt = ledger["receipts"].get(message)
        if receipt is None:
            return {**result, "status": "pending", "acknowledged": processed}
        if not isinstance(receipt, dict):
            raise ValueError("invalid reply receipt")
        event_ref = external_event_ref(event["event_id"])
        provider_receipt = receipt.get("provider_receipt")
        if (
            receipt.get("event_ref") != event_ref
            or receipt.get("status") != "sent_verified"
            or not isinstance(provider_receipt, str)
            or not _PROVIDER_RECEIPT_PATTERN.fullmatch(provider_receipt)
        ):
            raise ValueError("invalid reply receipt reference")
        return {
            **result,
            "status": "sent_verified",
            "acknowledged": processed,
            "receipt": {
                "event_ref": event_ref,
                "provider_receipt": provider_receipt,
                **(
                    {"message_ref": str(receipt["message_ref"])}
                    if isinstance(receipt.get("message_ref"), str) and receipt["message_ref"]
                    else {}
                ),
                **(
                    {"receipt_purpose": str(receipt["receipt_purpose"])}
                    if isinstance(receipt.get("receipt_purpose"), str) and receipt["receipt_purpose"]
                    else {}
                ),
            },
        }
    except (OSError, ValueError, TypeError):
        return {**result, "ok": False, "status": "readback_unavailable"}


class BotIdentityVerification(str, Enum):
    VERIFIED = "verified"
    RETRYABLE_VERIFY_FAILED = "retryable_verify_failed"
    REJECTED = "rejected"


def _default_runner(args: Sequence[str], *, cwd: Path | None = None) -> Mapping[str, Any]:
    result = subprocess.run(
        list(args),
        text=True, encoding="utf-8", errors="replace",
        capture_output=True,
        timeout=30,
        check=False,
        cwd=cwd,
    )
    return {
        "returncode": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }


def _call(runner: CommandRunner, args: Sequence[str]) -> Mapping[str, Any]:
    try:
        return runner(args)
    except (FileNotFoundError, PermissionError):
        return {"returncode": 1, "spawn_failed": True}
    except (OSError, subprocess.SubprocessError):
        return {"returncode": 1}


class _WorkerSendFailure(Enum):
    REJECTED = auto()
    RESPONSE_LOST = auto()
    UNVERIFIED = auto()


def _worker_send_failure(result: Mapping[str, Any]) -> _WorkerSendFailure:
    if result.get("spawn_failed") is True:
        return _WorkerSendFailure.REJECTED
    if result.get("timed_out") is True:
        return _WorkerSendFailure.RESPONSE_LOST
    for stream in ("stdout", "stderr"):
        error = _json_object(result.get(stream)).get("error")
        if not isinstance(error, Mapping):
            continue
        category, subtype = error.get("type"), error.get("subtype")
        if category in ("validation", "authentication", "authorization", "config", "confirmation"):
            return _WorkerSendFailure.REJECTED
        if category == "api" and (
            subtype in ("rate_limit", "invalid_parameters", "not_found", "quota_exceeded",
                        "cross_tenant", "cross_brand", "ownership_mismatch", "feature_not_available")
            or error.get("code") in (429, 230020, 99991400)
        ):
            return _WorkerSendFailure.REJECTED
        if category == "network" or (category == "internal" and subtype == "invalid_response"):
            return _WorkerSendFailure.RESPONSE_LOST
        # A policy may suppress output after publication. Keep the original
        # request unverified without replaying a policy or unclassified error.
        return _WorkerSendFailure.UNVERIFIED
    return _WorkerSendFailure.RESPONSE_LOST

def _json_object(value: Any) -> Mapping[str, Any]:
    try:
        payload = json.loads(str(value or ""))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, Mapping) else {}


def _message_id(value: Any) -> str | None:
    if isinstance(value, Mapping):
        candidate = value.get("message_id")
        if isinstance(candidate, str) and MESSAGE_ID_PATTERN.fullmatch(candidate):
            return candidate
        return next(
            (found for child in value.values() if (found := _message_id(child))),
            None,
        )
    if isinstance(value, list):
        return next(
            (found for child in value if (found := _message_id(child))),
            None,
        )
    return None


def _message(value: Any, message_id: str) -> Mapping[str, Any] | None:
    if isinstance(value, Mapping):
        if str(value.get("message_id") or "") == message_id:
            return value
        return next(
            (
                found
                for child in value.values()
                if (found := _message(child, message_id))
            ),
            None,
        )
    if isinstance(value, list):
        return next(
            (found for child in value if (found := _message(child, message_id))),
            None,
        )
    return None


def _intent_digest(profile: str, chat_id: str, receipt: str) -> str:
    return "sha256:" + hashlib.sha256(
        json.dumps([profile, chat_id, receipt]).encode("utf-8")
    ).hexdigest()


def _verified_mention_aliases(
    *,
    runner: CommandRunner,
    base: Sequence[str],
    chat_id: str,
    reply_text: str,
) -> tuple[dict[str, str] | None, str | None]:
    expected_mentions = expected_lark_mention_identities(reply_text)
    if not expected_mentions:
        return {}, None
    member_identity_sets: dict[str, set[str]] = {}
    bot_alias_candidates: dict[str, set[str]] = {}
    for identity_kind in sorted(set(expected_mentions.values())):
        expected_identities = {
            identity
            for identity, declared_kind in expected_mentions.items()
            if declared_kind == identity_kind
        }
        members = _call(
            runner,
            [
                *base,
                "im",
                "+chat-members-list",
                "--chat-id",
                chat_id,
                "--member-types",
                "user,bot",
                "--member-id-type",
                identity_kind,
                "--page-all",
                "--as",
                "bot",
                "--format",
                "json",
            ],
        )
        if members.get("returncode") != 0:
            return None, "lark_inbox_reply_mention_identity_unresolved"
        member_payload = _json_object(members.get("stdout"))
        member_identity_sets[identity_kind] = lark_member_identities(member_payload)
        member_data = member_payload.get("data", member_payload)
        bots = member_data.get("bots", []) if isinstance(member_data, Mapping) else []
        for member in bots if isinstance(bots, list) else []:
            if not isinstance(member, Mapping):
                continue
            app_id, member_id = member.get("app_id"), member.get("member_id")
            if (
                isinstance(app_id, str)
                and app_id
                and isinstance(member_id, str)
                and member_id in expected_identities
            ):
                bot_alias_candidates.setdefault(app_id, set()).add(member_id)
    if any(
        identity not in member_identity_sets.get(identity_kind, set())
        for identity, identity_kind in expected_mentions.items()
    ):
        return None, "lark_inbox_reply_mention_identity_unresolved"
    return {
        app_id: next(iter(identities))
        for app_id, identities in bot_alias_candidates.items()
        if len(identities) == 1 and next(iter(identities)) in expected_mentions
    }, None


def _bot_identity_verification(
    *,
    runner: CommandRunner,
    base: Sequence[str],
    expected_name: str,
    observe_publisher: Callable[[dict[str, str]], None] | None = None,
) -> BotIdentityVerification:
    auth = _call(runner, [*base, "auth", "status", "--verify", "--json"])
    if auth.get("returncode") != 0:
        return BotIdentityVerification.REJECTED
    payload = _json_object(auth.get("stdout"))
    identities = payload.get("identities")
    identity = identities.get("bot") if isinstance(identities, Mapping) else None
    if not isinstance(identity, Mapping):
        return BotIdentityVerification.REJECTED
    if identity.get("available") is True and identity.get("verified") is True:
        if str(identity.get("appName") or "") != expected_name:
            return BotIdentityVerification.REJECTED
        app_id = payload.get("appId")
        if observe_publisher is not None and isinstance(app_id, str) and LARK_APP_ID_PATTERN.fullmatch(app_id):
            publisher = {"app_id": app_id}
            open_id = identity.get("openId")
            if isinstance(open_id, str) and LARK_OPEN_ID_PATTERN.fullmatch(open_id):
                publisher["bot_open_id"] = open_id
            observe_publisher(publisher)
        return BotIdentityVerification.VERIFIED
    if str(identity.get("status") or "") == "verify_failed":
        return BotIdentityVerification.RETRYABLE_VERIFY_FAILED
    return BotIdentityVerification.REJECTED


def _bot_identity_verified(
    *,
    runner: CommandRunner,
    base: Sequence[str],
    expected_name: str,
    observe_publisher: Callable[[dict[str, str]], None] | None = None,
) -> bool:
    """Retry only the provider's explicit transient verification state."""

    for _attempt in range(BOT_IDENTITY_VERIFY_ATTEMPTS):
        result = _bot_identity_verification(
            runner=runner,
            base=base,
            expected_name=expected_name,
            observe_publisher=observe_publisher,
        )
        if result is BotIdentityVerification.VERIFIED:
            return True
        if result is BotIdentityVerification.REJECTED:
            return False
    return False


def _verified_sender_and_source(
    *, runner: CommandRunner, base: Sequence[str], profile: str, chat_id: str,
    message_id: str, expected_name: str,
    source_membership_verifier: Callable[[], bool] | None,
    source_authority_verifier: SourceAuthorityVerifier | None,
    observe_publisher: Callable[[dict[str, str]], None] | None = None,
) -> tuple[bool, bool]:
    if source_authority_verifier is not None:
        if source_membership_verifier is not None or not message_id:
            raise ValueError("one source-bound verification owner is required")
        observation = source_authority_verifier(profile, chat_id, message_id)
        if not isinstance(observation, tuple) or len(observation) != 2:
            return False, False
        name, source_verified = observation
        verified = isinstance(name, str) and bool(name)
        return verified and name == expected_name, source_verified is True
    identity = _bot_identity_verified(runner=runner, base=base, expected_name=expected_name,
                                      observe_publisher=observe_publisher)
    if not identity:
        return False, False
    membership = ({"returncode": 0 if source_membership_verifier() else 1}
                  if source_membership_verifier is not None else _call(runner,
                      [*base, "im", "chats", "get", "--chat-id", chat_id, "--as", "bot", "--format", "json"]))
    return True, membership.get("returncode") == 0


def _readback_publisher_matches(message: Mapping[str, Any], publisher: Mapping[str, object]) -> bool | None:
    sender = message.get("sender")
    deleted = message.get("deleted", False)
    if deleted is True:
        return False
    if deleted is not False or not publisher.get("app_id") or not isinstance(sender, Mapping):
        return None
    if sender.get("sender_type") != "app":
        return False if sender.get("sender_type") == "user" else None
    identifier, kind = sender.get("id"), sender.get("id_type")
    if not isinstance(identifier, str):
        return None
    if kind in (None, "app_id") and LARK_APP_ID_PATTERN.fullmatch(identifier):
        return identifier == publisher["app_id"]
    if kind in (None, "open_id") and LARK_OPEN_ID_PATTERN.fullmatch(identifier) and publisher.get("bot_open_id"):
        return identifier == publisher["bot_open_id"]
    return None


def _result(
    *,
    status: str,
    ok: bool,
    execute: bool,
    receipt: str | None,
    identity_verified: bool = False,
    membership_verified: bool = False,
    write_performed: bool | None = False,
    readback_performed: bool = False,
    reply_verified: bool = False,
    reaction_cleanup_verified: bool = False,
    placement: str | None = None,
    blocker: str | None = None,
    format_preflight_passed: bool = False,
    provider_preview_performed: bool = False,
    provider_preview_verified: bool = False,
) -> dict[str, Any]:
    packet: dict[str, Any] = {
        "ok": ok,
        "schema_version": "lark_event_inbox_reply_v0",
        "status": status,
        "execute": execute,
        "idempotency_key": receipt,
        "external_write_authority_asserted": execute,
        "external_write_performed": write_performed,
        "verification_performed": readback_performed,
        "reply_verified": reply_verified,
        "reaction_cleanup_verified": reaction_cleanup_verified,
        "sender_identity_verified": identity_verified,
        "sender_chat_membership_verified": membership_verified,
        "format_preflight_passed": format_preflight_passed,
        "provider_preview_performed": provider_preview_performed,
        "provider_preview_verified": provider_preview_verified,
        "private_sender_profile_captured": False,
        "private_chat_id_captured": False,
        "private_message_id_captured": False,
        "private_reply_content_captured": False,
        "raw_provider_payload_captured": False,
    }
    if blocker:
        packet["blocker"] = blocker
    if placement:
        packet["placement"] = placement
    return packet


def _private_root_readback_matches(message: Mapping[str, Any], chat_id: str) -> bool | None:
    """A new result must be visible in its authorized main chat."""
    if not message.get("chat_id"):
        return None
    parents = reply_parent_observations(message)
    if message.get("chat_id") != chat_id or parents or message.get("root_id") not in (None, "", message.get("message_id")):
        return False
    if parents is None:
        return None
    raw_pos = message.get("thread_message_position")
    position = "" if raw_pos is None else str(raw_pos).strip()
    if position == "-1":
        return True
    if re.fullmatch(r"[0-9]+", position):
        return False
    return None if position or message.get("thread_id") not in (None, "") else True


def _captured_source_event(config: Mapping[str, Any], source_message_id: str) -> Mapping[str, Any] | None:
    if not source_message_id:
        return None
    inbox = config["inbox_path"]
    if not isinstance(inbox, Path) or not inbox.is_dir():
        return None
    direct_name: str | None = None
    if MESSAGE_ID_PATTERN.fullmatch(source_message_id):
        direct_name = f"{source_message_id}.json"
        direct = inbox / direct_name
        if direct.is_file():
            event = _event_from_file(direct)
            if event is not None and event.get("message_id") == source_message_id:
                return event
    for path in inbox.glob("*.json"):
        if path.name == "processed.json" or path.name == direct_name:
            continue
        event = _event_from_file(path)
        if event is not None and event.get("message_id") == source_message_id:
            return event
    return None


def _read_placement_message(
    message: Mapping[str, Any], reply_placement: str | None, runner: CommandRunner, base: Sequence[str],
) -> Mapping[str, Any] | None:
    if reply_placement != "source_thread":
        return message
    locator = message.get("message_id")
    if not isinstance(locator, str) or not MESSAGE_ID_PATTERN.fullmatch(locator):
        return None
    # For threaded replies the formatted CLI view can omit the direct parent.
    readback = _call(runner, [*base, "api", "GET", f"/open-apis/im/v1/messages/{locator}", "--as", "bot"])
    if readback.get("returncode") != 0:
        return None
    data = _json_object(readback.get("stdout")).get("data")
    items = data.get("items") if isinstance(data, Mapping) else None
    if not isinstance(items, list) or len(items) != 1:
        return None
    original = items[0]
    return original if isinstance(original, Mapping) and original.get("message_id") == locator else None


def _source_thread_readback_matches(
    message: Mapping[str, Any],
    *,
    chat_id: str,
    source_message_id: str,
    source_event: Mapping[str, Any] | None,
) -> bool | None:
    source = source_event or {}
    expected_thread = source.get("thread_id")
    expected_root = source.get("root_id")
    if not expected_root and not expected_thread and not source.get("parent_id"):
        # A reply can promote a top-level source into a thread.
        expected_root = source_message_id
    if (not source_message_id or message.get("chat_id") != chat_id
            or message.get("message_id") in (source_message_id, expected_root)
            or (expected_root and message.get("root_id") not in (None, "", expected_root))):
        return False
    if expected_thread and message.get("thread_id") not in (None, "", expected_thread):
        return False
    raw_position = message.get("thread_message_position")
    position = "" if raw_position is None else str(raw_position).strip()
    if position == "-1":
        return False
    parents = reply_parent_observations(message)
    if parents and any(parent != source_message_id for parent in parents):
        return False
    if not parents or (position and re.fullmatch(r"[0-9]{1,12}", position) is None):
        return None
    if not expected_root and (not expected_thread or message.get("thread_id") != expected_thread):
        return None
    return True


def _verify_explicit_placement_readback(
    message: Mapping[str, Any] | None,
    *,
    chat_id: str,
    reply_placement: str | None,
    source_message_id: str,
    source_event: Mapping[str, Any] | None,
) -> bool | None:
    if message is None or not message.get("chat_id"):
        return None
    if reply_placement is None:
        if message.get("chat_id") != chat_id:
            return False
        parents = reply_parent_observations(message)
        if parents is None:
            return None
        return not any(parent != source_message_id for parent in parents)
    if reply_placement == "chat_root":
        locator = message.get("message_id")
        if not isinstance(locator, str) or not MESSAGE_ID_PATTERN.fullmatch(locator):
            return None
        source = source_event or {}
        if locator in (source_message_id, source.get("root_id"), source.get("parent_id")):
            return False
        return _private_root_readback_matches(message, chat_id)
    if reply_placement == "source_thread":
        return _source_thread_readback_matches(
            message,
            chat_id=chat_id,
            source_message_id=source_message_id,
            source_event=source_event,
        )
    return False


def _explicit_placement_readback_matches(
    message: Mapping[str, Any],
    *,
    chat_id: str,
    reply_placement: str | None,
    source_message_id: str,
    source_event: Mapping[str, Any] | None,
) -> bool:
    return bool(
        _verify_explicit_placement_readback(
            message,
            chat_id=chat_id,
            reply_placement=reply_placement,
            source_message_id=source_message_id,
            source_event=source_event,
        )
    )


def _default_reply_placement(
    policy: object,
    source_event: Mapping[str, Any] | None,
    topic_root_message_id: str = "",
) -> str:
    if source_event is None:
        return "chat_root"
    chat_type = str(source_event.get("chat_type") or "").strip().lower()
    chat_mode = str(source_event.get("chat_mode") or "").strip().lower()
    thread_id = str(source_event.get("thread_id") or "").strip()
    if chat_type == "group":
        # Ordinary Feishu groups default to flat main-group replies; only an
        # explicit thread_id, native topic-group mode, or pinned Goal Topic
        # thread enters reply-in-thread.
        source_is_threaded = bool(
            chat_mode == "topic"
            or thread_id
            or (
                topic_root_message_id
                and str(source_event.get("root_id") or "").strip()
                == topic_root_message_id
            )
        )
    else:
        source_is_threaded = bool(
            source_event.get("parent_id")
            or source_event.get("root_id")
            or source_event.get("thread_id")
        )
    if policy == "source_context" and not source_is_threaded:
        return "chat_root"
    return "source_thread"


def _deliver_lark_inbox_outbound(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str | None,
    text: str,
    content_format: str = "text",
    reply_placement: str | None = None,
    delivery_id: str | None = None,
    execute: bool = False,
    provider_preflight: bool = False,
    runner: CommandRunner = _default_runner,
    source_membership_verifier: Callable[[], bool] | None = None,
    source_authority_verifier: SourceAuthorityVerifier | None = None,
    overlap_source_preflight: bool = False,
    recover_ambiguous_send: bool = False,
    before_provider_send: Callable[[], None] | None = None,
    before_send: Callable[[str], Mapping[str, Any]] | None = None,
    delivery_attempt_recorder: Callable[[Mapping[str, str | None]], None] | None = None,
    publisher_attempt_recorder: PublisherAttemptRecorder | None = None,
    short_message_limit: int | None = DEFAULT_LARK_TEXT_LIMIT,
    finalize_reactions: bool = True,
    record_event_receipt: bool = True,
    attachment_keys: tuple[str, ...] = (),
    attachment_names: tuple[str, ...] = (),
    image_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Deliver through one inbox-configured bot with exact provider readback.

    ``short_message_limit`` owns the compact, self-imposed length a delivery
    keeps when it has no source message to answer. Only the chat-root
    notification caller relies on it: 1200 is not a provider bound, so a
    delivery that answers a captured source message is bounded by the provider's
    own request limit instead of being cut by our own guess.
    """

    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    if not config["enabled"]:
        raise ValueError("lark event inbox is not enabled")
    source_message_id = str(message_id or "").strip()
    if source_message_id and not MESSAGE_ID_PATTERN.fullmatch(source_message_id):
        raise ValueError("lark inbox reply requires a valid message id")
    source_event = _captured_source_event(config, source_message_id)
    if source_message_id and source_event is None:
        raise ValueError(
            "lark inbox reply source message is not captured by this inbox"
        )
    if reply_placement is not None and (
        reply_placement not in {"chat_root", "source_thread"} or source_event is None
    ):
        raise ValueError("a new result requires its captured authorization source")
    if content_format not in {"text", "markdown"}:
        raise ValueError("unsupported Lark reply content format")
    # Structured mentions retain the existing identity-verified text transport.
    markdown = content_format == "markdown" and not expected_lark_mention_identities(text)
    if attachment_keys and (not markdown or len(attachment_keys) > 4
                            or any(not re.fullmatch(r"file_[A-Za-z0-9_-]{1,240}", key) for key in attachment_keys)):
        raise ValueError("result files require bounded post attachment keys")
    if image_keys and (not markdown or len(image_keys) > 4
                       or any(not re.fullmatch(r"img_[A-Za-z0-9_-]{1,240}", key) for key in image_keys)):
        raise ValueError("App images require bounded post image keys")
    reply_text = normalize_lark_outbound_text(
        text,
        limit=None if source_event is not None else short_message_limit,
        preserve_format=markdown,
    )
    # Reject an oversized content lower bound before building a CLI argument.
    # The full rendered request body is checked again after provider preview.
    if not markdown:
        validate_lark_text_request_size({"content": json.dumps({"text": reply_text}, ensure_ascii=False, separators=(",", ":"))})
    if not reply_text:
        raise ValueError("lark inbox reply requires non-empty text")

    reply_config = config["reply"]
    if reply_config.get("enabled") is not True:
        return _result(
            status="gate_required",
            ok=False,
            execute=execute,
            receipt=None,
            blocker="lark_inbox_reply_sender_unconfigured",
        )

    profile = str(reply_config["sender_profile"])
    chat_id = str(reply_config["chat_id"])
    if not is_dynamic_joined_inbox_outbound_allowed(
        config, source_event=source_event, source_message_id=source_message_id
    ):
        return _result(
            status="gate_required",
            ok=False,
            execute=execute,
            receipt=None,
            blocker="lark_inbox_reply_speak_grant_required",
        )
    placement = reply_placement or _default_reply_placement(
        reply_config["placement_policy"],
        source_event,
        str(config.get("topic_root_message_id") or "").strip(),
    )
    if delivery_id is not None and (not isinstance(delivery_id, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,159}", delivery_id)):
        raise ValueError("invalid native delivery identity")
    digest = hashlib.sha256(
        json.dumps(
            {
                "message_id": source_message_id,
                "placement": placement,
                "text": reply_text,
                **({"delivery_id": delivery_id} if delivery_id is not None else {}),
                **({"content_format": "markdown"} if markdown else {}),
                **({"attachment_keys": attachment_keys} if attachment_keys else {}),
                **({"image_keys": image_keys} if image_keys else {}),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    receipt = f"sha256:{digest}"
    if not execute and not provider_preflight:
        return _result(
            status="preview_ready",
            ok=True,
            execute=False,
            receipt=receipt,
            placement=placement,
            format_preflight_passed=True,
        )

    base = ["lark-cli", "--profile", profile]
    content_args = (
        ["--msg-type", "post", "--content", lark_markdown_post_content(reply_text, image_keys=image_keys)]
        if markdown else ["--text", reply_text]
    )
    if attachment_keys:
        content_args.extend(arg for key in attachment_keys for arg in ("--attachment", key))
    destination = (
        [
            "im",
            "+messages-send",
            "--chat-id",
            chat_id,
            *content_args,
        ]
        if placement == "chat_root"
        else [
            "im",
            "+messages-reply",
            "--message-id",
            source_message_id,
            *content_args,
            "--reply-in-thread",
        ]
    )
    provider_args = (
        base
        + destination
        + [
            "--idempotency-key",
            f"loopx-{digest[:32]}",
            "--as",
            "bot",
            "--format",
            "json",
        ]
    )
    publisher: dict[str, str] = {}

    def verify_source() -> tuple[bool, bool]:
        publisher.clear()
        return _verified_sender_and_source(
            runner=runner, base=base, profile=profile, chat_id=chat_id,
            message_id=source_message_id, expected_name=str(reply_config["bot_display_name"]),
            source_membership_verifier=source_membership_verifier,
            source_authority_verifier=source_authority_verifier,
            observe_publisher=publisher.update if publisher_attempt_recorder is not None else None,
        )

    preview = None
    if overlap_source_preflight and source_authority_verifier is not None and not expected_lark_mention_identities(reply_text):
        # Only the native completed, target-frozen stop opts into scheduling.
        # A dry-run is not authority: join both reads before any intent/write.
        # Keep the authority callback on its caller's thread and discard the
        # preview (including its errors) if fresh source verification denies.
        with ThreadPoolExecutor(max_workers=1) as reads:
            pending_preview = reads.submit(_call, runner, provider_args + ["--dry-run"])
            identity_verified, membership_verified = verify_source()
            if identity_verified and membership_verified:
                preview = pending_preview.result()
    else:
        identity_verified, membership_verified = verify_source()
    if not identity_verified:
        return _result(
            status="gate_required",
            ok=False,
            execute=execute,
            receipt=receipt,
            blocker="lark_inbox_reply_sender_identity_mismatch",
            format_preflight_passed=True,
        )

    if not membership_verified:
        return _result(
            status="gate_required",
            ok=False,
            execute=execute,
            receipt=receipt,
            identity_verified=True,
            blocker="lark_inbox_reply_sender_not_in_configured_chat",
            format_preflight_passed=True,
        )

    bot_aliases, mention_error = _verified_mention_aliases(
        runner=runner, base=base, chat_id=chat_id, reply_text=reply_text
    )
    if mention_error:
        return _result(
            status="gate_required",
            ok=False,
            execute=execute,
            receipt=receipt,
            identity_verified=True,
            membership_verified=True,
            placement=placement,
            blocker=mention_error,
            format_preflight_passed=True,
        )

    if preview is None:
        preview = _call(runner, provider_args + ["--dry-run"])
    provider_preview_verified = bool(
        preview.get("returncode") == 0
        and (
            lark_markdown_preview_matches(text=reply_text, payload=_json_object(preview.get("stdout")), attachment_keys=attachment_keys, image_keys=image_keys)
            if markdown else lark_provider_preview_matches_outbound(
                outbound_text=reply_text, payload=_json_object(preview.get("stdout")),
            )
        )
    )
    if not provider_preview_verified:
        return _result(
            status="gate_required",
            ok=False,
            execute=execute,
            receipt=receipt,
            identity_verified=True,
            membership_verified=True,
            placement=placement,
            blocker="lark_inbox_reply_provider_preview_mismatch",
            format_preflight_passed=True,
            provider_preview_performed=True,
        )
    preview_payload = _json_object(preview.get("stdout"))
    preview_data = preview_payload.get("data")
    api_calls = preview_payload.get("api")
    if not isinstance(api_calls, list) and isinstance(preview_data, Mapping):
        api_calls = preview_data.get("api")
    for call in api_calls if isinstance(api_calls, list) else []:
        if isinstance(call, Mapping) and isinstance(call.get("body"), Mapping):
            if not markdown:
                validate_lark_text_request_size(call["body"])
            body_bytes = len(json.dumps(call["body"], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            if markdown and body_bytes > LARK_POST_REQUEST_MAX_BYTES:
                from .post_delivery import deliver_post_parts
                from .ts_bridge import split_lark_markdown_posts

                parts = split_lark_markdown_posts(reply_text, call["body"])
                if len(parts) < 2:
                    raise LarkOutboundTextError("provider post serialization cannot fit the rich part plan")
                if not execute:
                    return {**_result(status="preview_ready", ok=True, execute=False,
                        receipt=receipt, placement=placement, format_preflight_passed=True,
                        provider_preview_performed=True, provider_preview_verified=True),
                        "content_format": "markdown", "delivery_part_count": len(parts)}
                # The batch can publish a part or a stall notice before it returns a locator.
                if before_provider_send is not None:
                    before_provider_send()
                return deliver_post_parts(receipt=receipt,
                    intent_digest=_intent_digest(profile, chat_id, receipt),
                    template=call["body"], reply_text=reply_text, arguments={
                        "project": project, "config_path": config_path, "message_id": message_id,
                        "runner": runner, "before_send": before_send,
                        "delivery_attempt_recorder": delivery_attempt_recorder,
                        "source_membership_verifier": source_membership_verifier,
                        "source_authority_verifier": source_authority_verifier,
                        **({"reply_placement": reply_placement} if reply_placement is not None else {}),
                        **({"delivery_id": delivery_id} if delivery_id is not None else {}),
                        "finalize_reactions": finalize_reactions,
                        "attachment_keys": attachment_keys, "attachment_names": attachment_names, "image_keys": image_keys})
    original_publisher = publisher.copy()
    configured_app = reply_config.get("bot_app_id")
    if publisher_attempt_recorder is not None and (
        not publisher or configured_app and configured_app != publisher["app_id"]
    ):
        return _result(status="gate_required", ok=False, execute=execute, receipt=receipt,
                       placement=placement, blocker="lark_inbox_reply_sender_identity_mismatch",
                       format_preflight_passed=True)
    guidance = None
    if before_send is not None:
        # Bind review to destination/profile as well as content and placement.
        # The optional binder hashes the verified destination before retrieval.
        intent_digest = _intent_digest(profile, chat_id, receipt)
        bind_destination = getattr(before_send, "for_destination", None)
        scoped_hook = bind_destination(chat_id) if bind_destination else before_send
        guidance = scoped_hook(intent_digest)
        if guidance.get("continue_delivery") is not True or not execute:
            return _result(
                status="agent_review_required"
                if guidance.get("agent_review_required")
                else "preview_ready",
                ok=True,
                execute=execute,
                receipt=receipt,
                identity_verified=True,
                membership_verified=True,
                placement=placement,
                format_preflight_passed=True,
                provider_preview_performed=True,
                provider_preview_verified=True,
            ) | {"outbound_guidance": dict(guidance)}
    if not execute:
        return _result(
            status="preview_ready",
            ok=True,
            execute=False,
            receipt=receipt,
            identity_verified=True,
            membership_verified=True,
            placement=placement,
            format_preflight_passed=True,
            provider_preview_performed=True,
            provider_preview_verified=True,
        )

    if before_provider_send is not None:
        before_provider_send()
    started = (time(), monotonic()) if recover_ambiguous_send else None
    send = _call(runner, provider_args)
    failure = _worker_send_failure(send) if started is not None and send.get("returncode") != 0 else None
    if failure is _WorkerSendFailure.RESPONSE_LOST and started is not None and before_send is not None:
        # Replay the frozen UUID once while this process still has its start
        # time and can recheck the original source and grant. Leave a full
        # CLI timeout before the provider's one-hour deduplication limit.
        try:
            authorized = (all(verify_source()) and publisher == original_publisher
                          and scoped_hook(intent_digest).get("continue_delivery") is True)
            if authorized and before_provider_send is not None:
                before_provider_send()
        except (OSError, ValueError, KeyError, RuntimeError):
            authorized = False
        elapsed = (time() - started[0], monotonic() - started[1])
        if authorized and all(0 <= seconds < 3600 - 30 for seconds in elapsed):
            send = _call(runner, provider_args)
    if send.get("returncode") != 0:
        return {**_result(
            status="gate_required",
            ok=False,
            execute=True,
            receipt=receipt,
            identity_verified=True,
            membership_verified=True,
            placement=placement,
            write_performed=None if failure in (_WorkerSendFailure.RESPONSE_LOST, _WorkerSendFailure.UNVERIFIED) else False,
            blocker="lark_inbox_reply_provider_failed",
            format_preflight_passed=True,
            provider_preview_performed=True,
            provider_preview_verified=True,
        ), "provider_write_attempted": True}

    intent_digest = _intent_digest(profile, chat_id, receipt)
    reply_message_id = _message_id(_json_object(send.get("stdout")))
    if not reply_message_id:
        # The provider accepted the write and reported no message id, so there is
        # nothing a later readback could key on. Recording the attempt with an
        # empty locator is what keeps a retry from posting the same text again:
        # the durable record proves a write happened even though it cannot be
        # located, and a locator nothing can verify must not be re-sent blindly.
        if delivery_attempt_recorder is not None:
            try:
                delivery_attempt_recorder(
                    {
                        "schema_version": "manager_return_delivery_attempt_v0",
                        "provider": "lark",
                        "message_ref": None,
                        "intent_digest": intent_digest,
                        "provider_receipt": receipt,
                    }
                )
            except (OSError, TypeError, ValueError):
                return _result(
                    status="sent_unverified",
                    ok=False,
                    execute=True,
                    receipt=receipt,
                    identity_verified=True,
                    membership_verified=True,
                    write_performed=True,
                    placement=placement,
                    blocker="lark_inbox_reply_delivery_attempt_not_persisted",
                    format_preflight_passed=True,
                    provider_preview_performed=True,
                    provider_preview_verified=True,
                )
        return _result(
            status="sent_unverified",
            ok=False,
            execute=True,
            receipt=receipt,
            identity_verified=True,
            membership_verified=True,
            write_performed=True,
            placement=placement,
            blocker="lark_inbox_reply_not_verified",
            format_preflight_passed=True,
            provider_preview_performed=True,
            provider_preview_verified=True,
        )
    if delivery_attempt_recorder is not None or publisher_attempt_recorder is not None:
        try:
            attempt = {
                "schema_version": "manager_return_delivery_attempt_v0",
                "provider": "lark",
                "message_ref": reply_message_id,
                "intent_digest": intent_digest,
                "provider_receipt": receipt,
            }
            if publisher_attempt_recorder is not None:
                publisher_attempt_recorder(attempt, original_publisher)
            elif delivery_attempt_recorder is not None:
                delivery_attempt_recorder(attempt)
        except (OSError, TypeError, ValueError):
            return _result(
                status="sent_unverified",
                ok=False,
                execute=True,
                receipt=receipt,
                identity_verified=True,
                membership_verified=True,
                write_performed=True,
                placement=placement,
                blocker="lark_inbox_reply_delivery_attempt_not_persisted",
                format_preflight_passed=True,
                provider_preview_performed=True,
                provider_preview_verified=True,
            )
    readback = _call(
        runner,
        base
        + [
            "im",
            "+messages-mget",
            "--message-ids",
            reply_message_id,
            "--as",
            "bot",
            "--no-reactions",
            "--format",
            "json",
        ],
    )
    readback_payload = _json_object(readback.get("stdout"))
    readback_message = _message(readback_payload, reply_message_id)
    placement_ok = (
        _verify_explicit_placement_readback(
            _read_placement_message(readback_message, reply_placement, runner, base),
            chat_id=chat_id,
            reply_placement=reply_placement,
            source_message_id=source_message_id,
            source_event=source_event,
        )
        if readback.get("returncode") == 0 and readback_message is not None
        else False
    )
    verified = bool(
        readback.get("returncode") == 0
        and readback_message is not None
        and placement_ok is True
        and (publisher_attempt_recorder is None or _readback_publisher_matches(readback_message, original_publisher) is True)
        and (lark_markdown_readback_matches(text=reply_text, message=readback_message, attachment_keys=attachment_keys,
                                          attachment_names=attachment_names, image_keys=image_keys)
             if markdown else lark_readback_matches_outbound(
            outbound_text=reply_text,
            message=readback_message,
            # mget may report a bot's app_id instead of its member_id. Only
            # accept an unambiguous mapping verified for the mention's declared kind.
            verified_bot_aliases=bot_aliases or {},
        ))
    )
    receipt_persisted: bool | None = None
    receipt_persist_error: str | None = None
    if (
        verified
        and record_event_receipt
        and material_review_event_receipt_enabled(config)
        and source_message_id
        and isinstance(source_event, Mapping)
        and isinstance(source_event.get("event_id"), str)
        and source_event["event_id"]
    ):
        try:
            record_verified_reply_receipt(
                config,
                source_message_id,
                event_id=source_event["event_id"],
                provider_receipt=receipt,
                reply_message_id=reply_message_id,
            )
            receipt_persisted = True
        except (OSError, ValueError) as exc:
            receipt_persisted = False
            receipt_persist_error = str(exc) or exc.__class__.__name__
    if verified and record_event_receipt and receipt_persisted is not False and source_message_id:
        consume_dynamic_joined_inbox_one_shot_grant(
            config,
            source_message_id=source_message_id,
        )
    reaction_cleanup = (
        complete_lark_event_inbox_reactions(
            project=project,
            config_path=config_path,
            message_id=source_message_id,
            execute=True,
            runner=runner,
        )
        if verified and source_message_id and finalize_reactions
        else {"ok": True}
        if verified
        else None
    )
    reaction_cleanup_verified = bool(finalize_reactions and
        reaction_cleanup is not None and reaction_cleanup.get("ok") is True
    )
    completed = bool(
        verified
        and receipt_persisted is not False
        and (not finalize_reactions or reaction_cleanup_verified)
    )
    result = _result(
        status=(
            "sent_verified"
            if completed
            else "sent_verified_receipt_unrecorded"
            if verified and receipt_persisted is False
            else "sent_verified_cleanup_pending"
            if verified
            else "sent_unverified"
        ),
        ok=completed,
        execute=True,
        receipt=receipt,
        identity_verified=True,
        membership_verified=True,
        write_performed=True,
        readback_performed=True,
        reply_verified=verified,
        reaction_cleanup_verified=reaction_cleanup_verified,
        placement=placement,
        blocker=(
            None
            if completed
            else "lark_inbox_reply_receipt_persistence_failed"
            if verified and receipt_persisted is False
            else "lark_inbox_reply_reaction_cleanup_pending"
            if verified
            else "lark_inbox_reply_not_verified"
        ),
        format_preflight_passed=True,
        provider_preview_performed=True,
        provider_preview_verified=True,
    )
    if receipt_persisted is not None:
        result["receipt_persisted"] = receipt_persisted
    if verified and receipt_persisted is False:
        result["error_code"] = "reply_receipt_persistence_failed"
        result["error"] = (
            f"provider reply verified ({reply_message_id or 'ok'}) but local reply receipt persistence failed "
            f"({receipt_persist_error}); do NOT resend — persist/readback local receipt before ACK"
        )
    if guidance is not None:
        result["outbound_guidance"] = dict(guidance)
    result["reaction_cleanup_deferred"] = not finalize_reactions
    return result


def reply_lark_event_inbox(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    text: str,
    content_format: str = "text",
    reply_placement: str | None = None,
    delivery_id: str | None = None,
    execute: bool = False,
    provider_preflight: bool = False,
    runner: CommandRunner = _default_runner,
    source_membership_verifier: Callable[[], bool] | None = None,
    source_authority_verifier: SourceAuthorityVerifier | None = None,
    overlap_source_preflight: bool = False,
    recover_ambiguous_send: bool = False,
    before_provider_send: Callable[[], None] | None = None,
    before_send: Callable[[str], Mapping[str, Any]] | None = None,
    delivery_attempt_recorder: Callable[[Mapping[str, str | None]], None] | None = None,
    publisher_attempt_recorder: PublisherAttemptRecorder | None = None,
    short_message_limit: int | None = DEFAULT_LARK_TEXT_LIMIT,
    finalize_reactions: bool = True,
    record_event_receipt: bool = True,
    attachment_keys: tuple[str, ...] = (),
    attachment_names: tuple[str, ...] = (),
    image_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Reply with the explicit inbox-configured bot and placement policy.

    Worker returns can replay one ambiguous send with the original provider key
    and fresh source authorization. A second lost response exposes an unknown
    write outcome to the durable return owner.

    An answer delivery passes ``short_message_limit=None`` to declare that it is
    bounded by the provider's request limit rather than by the compact
    notification length.

    Intermediate admission/progress replies pass ``finalize_reactions=False``;
    their verified delivery does not settle the source's processing lifecycle.

    Native Core callers may supply ``source_authority_verifier`` instead of
    the legacy membership callback. It must freshly verify the exact supplied
    profile/chat/message and Core grants, returning the observed Bot name and
    source verification result separately.
    The sender consumes that result once; retries invoke the callback again.
    Ordinary/legacy callers retain independent identity and membership checks.
    ``overlap_source_preflight`` schedules a readonly preview for a native
    completed stop; it supplies no authority and both checks must join.
    A host-owned proactive private result may request ``reply_placement=chat_root``.
    The captured source still proves authority, but does not make an unrelated
    historical question the result's parent. The private-conversation owner
    admits this request from the original private source, never a group.
    """

    result = _deliver_lark_inbox_outbound(
        project=project,
        config_path=config_path,
        message_id=message_id,
        text=text,
        content_format=content_format,
        reply_placement=reply_placement,
        delivery_id=delivery_id,
        execute=execute,
        provider_preflight=provider_preflight,
        runner=runner,
        source_membership_verifier=source_membership_verifier,
        source_authority_verifier=source_authority_verifier,
        overlap_source_preflight=overlap_source_preflight,
        recover_ambiguous_send=recover_ambiguous_send,
        before_provider_send=before_provider_send,
        before_send=before_send,
        delivery_attempt_recorder=delivery_attempt_recorder,
        publisher_attempt_recorder=publisher_attempt_recorder,
        short_message_limit=short_message_limit,
        finalize_reactions=finalize_reactions,
        record_event_receipt=record_event_receipt,
        attachment_keys=attachment_keys,
        attachment_names=attachment_names,
        image_keys=image_keys,
    )

    result.setdefault("content_format", "markdown" if content_format == "markdown"
                      and not expected_lark_mention_identities(text) else "text")
    return result


def verify_lark_inbox_reply(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    reply_placement: str | None = None,
    delivery_id: str | None = None,
    text: str,
    attempt: Mapping[str, Any],
    original_publisher: Mapping[str, object] | None = None,
    runner: CommandRunner = _default_runner,
    source_membership_verifier: Callable[[], bool] | None = None,
    source_authority_verifier: SourceAuthorityVerifier | None = None,
    finalize_reactions: bool = True,
    record_event_receipt: bool = True,
    attachment_keys: tuple[str, ...] = (),
    attachment_names: tuple[str, ...] = (),
    image_keys: tuple[str, ...] = (),
    resume_parts: bool = False,
    before_send: Callable[[str], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify prior writes; optionally resume never-sent rich parts.

    Readback is the default. Only the original delivery owner opts into tail
    continuation, retaining its source checks and outbound review hook.
    """

    from .post_delivery import POST_PARTS_LOCATOR, verify_post_parts
    batch = POST_PARTS_LOCATOR.fullmatch(str(attempt.get("message_ref") or ""))
    if (
        set(attempt) != {
            "schema_version",
            "provider",
            "message_ref",
            "intent_digest",
            "provider_receipt",
        }
        or attempt.get("schema_version") != "manager_return_delivery_attempt_v0"
        or attempt.get("provider") != "lark"
        or (not batch and not MESSAGE_ID_PATTERN.fullmatch(str(attempt.get("message_ref") or "")))
    ):
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_intent_conflict",
        }
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    reply_config = config["reply"]
    profile = str(reply_config.get("sender_profile") or "")
    chat_id = str(reply_config.get("chat_id") or "")
    if batch:
        original = reply_lark_event_inbox(project=project, config_path=config_path,
            message_id=message_id, text=text, content_format="markdown", attachment_keys=attachment_keys, image_keys=image_keys,
            reply_placement=reply_placement, delivery_id=delivery_id)
        receipt = original["idempotency_key"]
        return verify_post_parts(receipt=receipt, intent_digest=_intent_digest(profile, chat_id, receipt),
            attempt=attempt, resume=resume_parts, arguments={"project": project,
                "config_path": config_path, "message_id": message_id, "runner": runner,
                "source_membership_verifier": source_membership_verifier,
                "source_authority_verifier": source_authority_verifier,
                **({"reply_placement": reply_placement} if reply_placement is not None else {}),
                **({"delivery_id": delivery_id} if delivery_id is not None else {}),
                "before_send": before_send, "finalize_reactions": finalize_reactions,
                "text": normalize_lark_outbound_text(text, limit=None, preserve_format=True),
                "attachment_keys": attachment_keys, "attachment_names": attachment_names, "image_keys": image_keys})
    preview = None
    candidates = [(text, "markdown")]
    if not attachment_keys and not image_keys:
        # Historical text receipts are read-only compatibility, never a new
        # downgrade from an oversized Markdown reply.
        candidates.append((text, "text"))
    for candidate_text, content_format in candidates:
        candidate = reply_lark_event_inbox(
            project=project,
            config_path=config_path,
            message_id=message_id,
            text=candidate_text,
            content_format=content_format,
            reply_placement=reply_placement,
            delivery_id=delivery_id,
            execute=False,
            runner=runner,
            attachment_keys=attachment_keys,
            image_keys=image_keys,
        )
        receipt = str(candidate.get("idempotency_key") or "")
        if (
            attempt.get("provider_receipt") == receipt
            and attempt.get("intent_digest")
            == _intent_digest(profile, chat_id, receipt)
        ):
            preview = candidate
            expected_text = candidate_text
            break
    if preview is None:
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_intent_conflict",
        }
    base = ["lark-cli", "--profile", profile]
    publisher: dict[str, str] = {}
    identity, membership = _verified_sender_and_source(
        runner=runner, base=base, profile=profile, chat_id=chat_id, message_id=message_id,
        expected_name=str(reply_config.get("bot_display_name") or ""),
        source_membership_verifier=source_membership_verifier,
        source_authority_verifier=source_authority_verifier,
        observe_publisher=publisher.update if original_publisher is not None else None,
    )
    publisher_authorized = original_publisher is None or (
        bool(original_publisher.get("app_id"))
        and all(publisher.get(key) == identifier for key, identifier in original_publisher.items())
    )
    if not identity or not membership or not publisher_authorized:
        return {
            "ok": False,
            "verification_performed": False,
            "reply_verified": False,
            "blocker": "provider_verification_unavailable",
        }
    markdown = preview.get("content_format") == "markdown"
    reply_text = normalize_lark_outbound_text(expected_text, limit=None, preserve_format=markdown)
    bot_aliases, mention_error = _verified_mention_aliases(
        runner=runner, base=base, chat_id=chat_id, reply_text=reply_text
    )
    if mention_error:
        return {
            "ok": False,
            "verification_performed": False,
            "reply_verified": False,
            "blocker": "provider_verification_unavailable",
        }
    provider_message_id = str(attempt["message_ref"])
    readback = _call(
        runner,
        [
            *base,
            "im",
            "+messages-mget",
            "--message-ids",
            provider_message_id,
            "--as",
            "bot",
            "--no-reactions",
            "--format",
            "json",
        ],
    )
    if readback.get("returncode") != 0:
        return {
            "ok": False,
            "verification_performed": False,
            "reply_verified": False,
            "blocker": "provider_verification_unavailable",
        }
    message = _message(_json_object(readback.get("stdout")), provider_message_id)
    if message is None:
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_message_missing",
        }
    verified = (
        lark_markdown_readback_matches(text=reply_text, message=message, attachment_keys=attachment_keys,
                                      attachment_names=attachment_names, image_keys=image_keys)
        if markdown
        else lark_readback_matches_outbound(
            outbound_text=reply_text,
            message=message,
            verified_bot_aliases=bot_aliases or {},
        )
    )
    if not verified:
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_mismatch",
        }
    source_message_id = str(message_id or "").strip()
    source_event = _captured_source_event(config, source_message_id) if source_message_id else None
    placement_ok = _verify_explicit_placement_readback(
        _read_placement_message(message, reply_placement, runner, base),
        chat_id=chat_id,
        reply_placement=reply_placement,
        source_message_id=source_message_id,
        source_event=source_event,
    )
    publisher_ok = True if original_publisher is None else _readback_publisher_matches(message, original_publisher)
    if placement_ok is False or publisher_ok is False:
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_mismatch",
        }
    if placement_ok is None or publisher_ok is None:
        return {
            "ok": False,
            "verification_performed": False,
            "reply_verified": False,
            "blocker": "provider_verification_unavailable",
        }
    return _verified_reply_result(
        project=project, config_path=config_path, config=config,
        message_id=source_message_id, source_event=source_event,
        provider_receipt=str(attempt.get("idempotency_key") or preview.get("idempotency_key") or provider_message_id),
        reply_message_id=provider_message_id, runner=runner, finalize_reactions=finalize_reactions,
        record_event_receipt=record_event_receipt,
    )


def _verified_reply_result(*, project: str | Path, config_path: str | Path,
                           message_id: str | None, runner: CommandRunner, finalize_reactions: bool,
                           config: Mapping[str, Any] | None = None,
                           source_event: Mapping[str, Any] | None = None,
                           provider_receipt: str | None = None,
                           reply_message_id: str | None = None,
                           record_event_receipt: bool = False,
                           consume_one_shot_grant: bool | None = None) -> dict[str, Any]:
    """Completion still waits for the existing reaction-cleanup owner."""
    receipt_persisted: bool | None = None
    if (
        record_event_receipt
        and config is not None
        and material_review_event_receipt_enabled(config)
        and message_id
        and isinstance(source_event, Mapping)
        and isinstance(source_event.get("event_id"), str)
        and source_event["event_id"]
        and provider_receipt
        and reply_message_id
    ):
        try:
            record_verified_reply_receipt(
                config, message_id, event_id=source_event["event_id"],
                provider_receipt=provider_receipt, reply_message_id=reply_message_id,
            )
            receipt_persisted = True
        except (OSError, ValueError):
            receipt_persisted = False
    should_consume = record_event_receipt if consume_one_shot_grant is None else consume_one_shot_grant
    if should_consume and receipt_persisted is not False and message_id:
        resolved_config = (
            config
            if config is not None
            else load_lark_event_inbox_config(project=project, config_path=config_path)
        )
        consume_dynamic_joined_inbox_one_shot_grant(
            resolved_config,
            source_message_id=message_id,
        )
    cleanup = complete_lark_event_inbox_reactions(
        project=project,
        config_path=config_path,
        message_id=message_id,
        execute=True,
        runner=runner,
    ) if finalize_reactions else {"ok": True}
    ok = cleanup.get("ok") is True and receipt_persisted is not False
    return {
        "ok": ok,
        "verification_performed": True,
        "reply_verified": True,
        **({"receipt_persisted": receipt_persisted} if receipt_persisted is not None else {}),
        **({"blocker": "reply_receipt_persistence_failed"} if receipt_persisted is False else {}),
        "reaction_cleanup_verified": finalize_reactions and cleanup.get("ok") is True,
        "reaction_cleanup_deferred": not finalize_reactions,
    }


def update_lark_inbox_reply(
    *, project: str | Path, config_path: str | Path, message_id: str,
    text: str, previous_text: str, attempt: Mapping[str, Any],
    reply_placement: str | None = None,
    runner: CommandRunner = _default_runner,
    source_membership_verifier: Callable[[], bool] | None = None,
    source_authority_verifier: SourceAuthorityVerifier | None = None,
    before_send: Callable[[str], Any],
    delivery_attempt_recorder: Callable[[Any], None],
    finalize_reactions: bool = False,
    require_previous_text_match: bool = False,
) -> dict[str, Any]:
    """Replace one known Bot reply, verifying source and exact provider readback.

    Replacing the same message is idempotent: a lost update acknowledgement is
    recovered by reading the requested body before another edit. The original
    creation receipt binds the target to this App and source; it is not a new
    message or a completion receipt until readback and cleanup succeed. The
    required callback verifies the current native Core App identity, grants and
    exact source audience, not only group membership. Reuse that one fresh
    verification throughout this bounded provider operation.
    """
    from .post_delivery import POST_PARTS_LOCATOR

    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    reply = config["reply"]
    profile, chat_id = str(reply["sender_profile"]), str(reply["chat_id"])
    base = ["lark-cli", "--profile", profile]
    prior = reply_lark_event_inbox(project=project, config_path=config_path,
        message_id=message_id, text=previous_text, content_format="markdown",
        reply_placement=reply_placement, execute=False)
    prior_receipt = str(prior.get("idempotency_key") or "")
    if (set(attempt) != {"schema_version", "provider", "message_ref", "intent_digest", "provider_receipt"}
            or attempt.get("schema_version") != "manager_return_delivery_attempt_v0"
            or attempt.get("provider") != "lark"
            or not (MESSAGE_ID_PATTERN.fullmatch(str(attempt.get("message_ref") or ""))
                    or POST_PARTS_LOCATOR.fullmatch(str(attempt.get("message_ref") or "")))
            or attempt.get("provider_receipt") != prior_receipt
            or attempt.get("intent_digest") != _intent_digest(profile, chat_id, prior_receipt)):
        return {"ok": False, "reply_verified": False, "blocker": "provider_delivery_intent_conflict"}
    if POST_PARTS_LOCATOR.fullmatch(str(attempt["message_ref"])):
        # A sequence has no single remote message to replace. The caller may
        # verify and retire that sequence before creating a separate final.
        return {"ok": False, "reply_verified": False, "blocker": "provider_update_format_unsupported"}
    desired = reply_lark_event_inbox(project=project, config_path=config_path,
        message_id=message_id, text=text, content_format="markdown",
        reply_placement=reply_placement, execute=False)
    # Rich mentions use the existing identity-verified text sender instead.
    if desired.get("content_format") != "markdown":
        return {"ok": False, "reply_verified": False, "blocker": "provider_update_format_unsupported"}
    text = normalize_lark_outbound_text(text, limit=None, preserve_format=True)
    content = lark_markdown_post_content(text)
    body = {"msg_type": "post", "content": content}
    if len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > LARK_POST_REQUEST_MAX_BYTES:
        return {"ok": False, "reply_verified": False, "blocker": "provider_update_too_large"}
    if source_authority_verifier is not None:
        identity, membership = _verified_sender_and_source(
            runner=runner, base=base, profile=profile, chat_id=chat_id, message_id=message_id,
            expected_name=str(reply.get("bot_display_name") or ""),
            source_membership_verifier=source_membership_verifier,
            source_authority_verifier=source_authority_verifier)
        source_verified = identity and membership
    else:
        source_verified = source_membership_verifier is not None and source_membership_verifier()
    if not source_verified:
        return {"ok": False, "reply_verified": False, "blocker": "provider_verification_unavailable"}
    ref = str(attempt["message_ref"])
    read_args = [*base, "im", "+messages-mget", "--message-ids", ref, "--as", "bot", "--no-reactions", "--format", "json"]
    readback = _call(runner, read_args)
    message = _message(_json_object(readback.get("stdout")), ref)
    if readback.get("returncode") != 0 or message is None:
        return {"ok": False, "reply_verified": False, "blocker": "provider_verification_unavailable"}
    source_message_id = str(message_id or "").strip()
    source_event = _captured_source_event(config, source_message_id) if reply_placement is not None else None
    if message.get("chat_id") != chat_id:
        return {"ok": False, "reply_verified": False, "blocker": "provider_delivery_intent_conflict"}
    placement_ok = _verify_explicit_placement_readback(
        _read_placement_message(message, reply_placement, runner, base),
        chat_id=chat_id,
        reply_placement=reply_placement,
        source_message_id=source_message_id,
        source_event=source_event,
    )
    if placement_ok is None:
        return {"ok": False, "reply_verified": False, "blocker": "provider_verification_unavailable"}
    if (placement_ok is not True
            or not isinstance(message.get("sender"), Mapping)
            or message["sender"].get("sender_type") != "app"):
        return {"ok": False, "reply_verified": False, "blocker": "provider_delivery_intent_conflict"}
    receipt = str(desired["idempotency_key"])
    updated_attempt = {**attempt, "provider_receipt": receipt,
                       "intent_digest": _intent_digest(profile, chat_id, receipt)}
    edit_limit_reached = False
    if not lark_markdown_readback_matches(text=text, message=message):
        if require_previous_text_match and not lark_markdown_readback_matches(text=previous_text, message=message):
            return {"ok": False, "reply_verified": False, "blocker": "provider_delivery_mismatch"}
        edit_args = [*base, "im", "+messages-edit", "--message-id", ref,
                     "--msg-type", "post", "--content", content, "--as", "bot", "--format", "json"]
        preview = _call(runner, [*edit_args, "--dry-run"])
        if preview.get("returncode") != 0 or not lark_markdown_preview_matches(text=text, payload=_json_object(preview.get("stdout"))):
            return {"ok": False, "reply_verified": False, "blocker": "provider_update_preview_mismatch"}
        if before_send(receipt).get("continue_delivery") is not True:
            return {"ok": False, "reply_verified": False, "blocker": "provider_update_deferred"}
        edited = _call(runner, edit_args)
        # The CLI reports API failures as JSON on stderr. Only this definite
        # rejection permits falling back to a separate final message; unknown
        # failures and lost acknowledgements still require exact readback.
        edit_limit_reached = edited.get("returncode") != 0 and any(
            isinstance(error := _json_object(edited.get(channel)).get("error"), Mapping)
            and error.get("type") == "api" and error.get("code") == 230072
            for channel in ("stdout", "stderr")
        )
        # An error or timeout may follow an applied edit. Readback, not the
        # command return code, decides whether this exact body reached Lark.
        readback = _call(runner, read_args)
        message = _message(_json_object(readback.get("stdout")), ref)
    delivery_attempt_recorder(updated_attempt)
    if readback.get("returncode") != 0 or message is None:
        return {"ok": False, "reply_verified": False, "blocker": "provider_verification_unavailable"}
    if not lark_markdown_readback_matches(text=text, message=message):
        if edit_limit_reached:
            return {"ok": False, "reply_verified": False, "blocker": "provider_update_edit_limit"}
        return {"ok": False, "reply_verified": False, "blocker": "provider_delivery_mismatch"}
    return _verified_reply_result(project=project, config_path=config_path, message_id=message_id,
                                  runner=runner, finalize_reactions=finalize_reactions)


def send_lark_inbox_message(
    *,
    project: str | Path,
    config_path: str | Path,
    text: str,
    content_format: str = "text",
    delivery_id: str | None = None,
    execute: bool = False,
    provider_preflight: bool = False,
    runner: CommandRunner = _default_runner,
    before_send: Callable[[str], Mapping[str, Any]] | None = None,
    short_message_limit: int | None = DEFAULT_LARK_TEXT_LIMIT,
) -> dict[str, Any]:
    """Send one verified chat-root message through the configured inbox bot.

    A chat-root notification keeps the compact self-imposed length: it is a
    notice on the channel, not an answer, and the reader expects it to stay
    short. Structured full-body callers (such as periodic reports) may pass
    ``short_message_limit=None`` and ``content_format="markdown"`` to reuse
    provider-bounded multi-part Markdown post delivery.
    """

    result = _deliver_lark_inbox_outbound(
        project=project,
        config_path=config_path,
        message_id=None,
        text=text,
        content_format=content_format,
        delivery_id=delivery_id,
        execute=execute,
        provider_preflight=provider_preflight,
        runner=runner,
        before_send=before_send,
        short_message_limit=short_message_limit,
    )
    result["schema_version"] = "lark_outbound_message_v0"
    result.setdefault(
        "content_format",
        "markdown" if content_format == "markdown" and not expected_lark_mention_identities(text) else "text",
    )
    blocker = result.get("blocker")
    if isinstance(blocker, str):
        result["blocker"] = blocker.replace(
            "lark_inbox_reply_", "lark_outbound_message_"
        )
    return result
