"""Rich-post continuation through the existing Lark part-delivery journal.

The composite locator names private provider IO receipts, not a remote message
or a second Goal/work authority. Each concrete part keeps its own exact receipt.
"""

from __future__ import annotations

from collections.abc import Mapping
import json
import hashlib
import re
from pathlib import Path
from typing import Any

from ...file_lock import exclusive_file_lock
from .event_inbox import load_lark_event_inbox_config
from .manager_reply_delivery import write_delivery
from .outbound import split_lark_markdown_posts

POST_PARTS_LOCATOR = re.compile(r"^lark-parts:([a-f0-9]{64})$")


def _part_identity(arguments, index):
    identity = arguments.get("delivery_id")
    return ({"delivery_id": hashlib.sha256(f"{identity}:part:{index}".encode()).hexdigest()}
            if identity is not None else {})


def _path(project, config_path, intent_digest):
    config = load_lark_event_inbox_config(project=project, config_path=config_path)
    return (
        Path(config["inbox_path"])
        / "manager-delivery"
        / "parts"
        / f"{intent_digest.removeprefix('sha256:')}.json"
    )


def _batch_attempt(receipt: str, intent_digest: str) -> dict[str, Any]:
    return {
        "schema_version": "manager_return_delivery_attempt_v0",
        "provider": "lark",
        "message_ref": "lark-parts:" + intent_digest.removeprefix("sha256:"),
        "intent_digest": intent_digest,
        "provider_receipt": receipt,
    }


def _result(state, receipt, verified=False, blocker=None):
    return {
        "ok": verified,
        "status": "sent_verified" if verified else "sent_unverified",
        "idempotency_key": receipt,
        "content_format": "markdown",
        "format_degraded": False,
        "delivery_part_count": len(state["delivery_parts"]),
        "delivery_parts_sent": state.get("delivery_parts_sent", 0),
        "delivery_notice_sent": state.get("delivery_part_stall_notice") is True,
        "external_write_performed": bool(
            state.get("delivery_part_attempts") or state.get("delivery_write_attempted")
        ),
        "verification_performed": verified,
        "reply_verified": verified,
        **({"blocker": blocker} if blocker else {}),
    }


def deliver_post_parts(*, receipt, intent_digest, template, parts, arguments, resume_from=None):
    from .manager_reply_parts import deliver_manager_reply_parts, deliver_stall_notice

    path = _path(arguments["project"], arguments["config_path"], intent_digest)
    with exclusive_file_lock(
        path.with_suffix(".lock"), agent_id="lark", operation="reply_parts"
    ):
        if path.is_file():
            state = json.loads(path.read_text(encoding="utf-8"))
            if (
                state.get("intent_digest") != intent_digest
                or state.get("provider_receipt") != receipt
            ):
                raise ValueError("rich reply delivery intent changed")
            # A matching split alone cannot prove that the prefix we read
            # back is still present. Retry from a fresh read on any race.
            if resume_from is not None and state != resume_from:
                return {"ok": False, "verification_performed": True, "reply_verified": False,
                        "blocker": "provider_delivery_intent_conflict"}
            if state["request_template"] != template:
                parts = split_lark_markdown_posts(arguments["text"], state["request_template"])
            if state["delivery_parts"] != parts:
                raise ValueError("rich reply part plan changed")
        elif resume_from is not None:
            return {"ok": False, "verification_performed": False, "reply_verified": False,
                    "blocker": "provider_verification_unavailable"}
        else:
            state = {
                "intent_digest": intent_digest,
                "provider_receipt": receipt,
                "delivery_parts": parts,
                "request_template": dict(template),
                "content_format": "markdown",
            }
            write_delivery(path, state)
        if state.get("delivery_parts_complete"):
            if arguments.get("delivery_attempt_recorder") is not None:
                arguments["delivery_attempt_recorder"](
                    _batch_attempt(receipt, intent_digest)
                )
            return verify_post_parts(
                receipt=receipt,
                intent_digest=intent_digest,
                attempt=_batch_attempt(receipt, intent_digest),
                arguments=arguments,
            )
        recorder = arguments.get("delivery_attempt_recorder")
        outer_hook = arguments.get("before_send")
        if outer_hook and (bind := getattr(outer_hook, "for_destination", None)):
            config = load_lark_event_inbox_config(
                project=arguments["project"], config_path=arguments["config_path"]
            )
            outer_hook = bind(str(config["reply"]["chat_id"]))

        def record(path, value):
            write_delivery(path, value)
            if (
                value.get("delivery_part_attempts")
                or value.get("delivery_write_attempted")
            ) and recorder is not None:
                recorder(_batch_attempt(receipt, intent_digest))

        def options(index):
            final = index == len(state["delivery_parts"]) - 1
            return {
                "source_membership_verifier": arguments.get(
                    "source_membership_verifier"
                ),
                "source_authority_verifier": arguments.get("source_authority_verifier"),
                **({"reply_placement": arguments["reply_placement"]}
                   if arguments.get("reply_placement") is not None else {}),
                **_part_identity(arguments, index),
                "before_send": (lambda _part_intent: outer_hook(intent_digest))
                if outer_hook
                else None,
                "finalize_reactions": False,
                "record_event_receipt": False,
                "attachment_keys": arguments.get("attachment_keys", ())
                if final
                else (),
                "attachment_names": arguments.get("attachment_names", ())
                if final
                else (),
                "image_keys": arguments.get("image_keys", ()) if final else (),
            }

        result = deliver_manager_reply_parts(
            parts=state["delivery_parts"],
            delivery_state=state,
            delivery_path=path,
            write_delivery=record,
            reply_runner=arguments["runner"],
            root=Path(arguments["project"]),
            config_path=Path(arguments["config_path"]),
            message_id=arguments.get("message_id"),
            content_format="markdown",
            reply_options=options,
        )
        if result is None or result.get("reply_verified") is not True:
            state["delivery_part_stall_count"] = (
                int(state.get("delivery_part_stall_count") or 0) + 1
            )
            notice_options = options(0)
            notice_options.update(attachment_keys=(), attachment_names=(), image_keys=())
            notice = deliver_stall_notice(
                delivery_state=state,
                delivery_path=path,
                write_delivery=record,
                reply_runner=arguments["runner"],
                root=Path(arguments["project"]),
                config_path=Path(arguments["config_path"]),
                message_id=arguments.get("message_id"),
                reply_options=notice_options,
            )
            if notice and notice.get("reply_verified") is True:
                state["delivery_part_stall_notice"] = True
            record(path, state)
            return _result(state, receipt, blocker="lark_inbox_reply_not_verified")
        complete = _complete_verified_post_batch(
            project=arguments["project"],
            config_path=arguments["config_path"],
            message_id=arguments.get("message_id"),
            runner=arguments["runner"],
            finalize_reactions=bool(arguments.get("message_id"))
            and arguments.get("finalize_reactions", True),
            receipt=receipt,
            state=state,
        )
        return _merge_post_batch_completion(state, receipt, complete)


def verify_post_parts(*, receipt, intent_digest, attempt, arguments, resume=False):
    from .inbox_reply import verify_lark_inbox_reply
    from .manager_reply_parts_state import PART_ATTEMPT_KEY, recorded_part_attempt

    if dict(attempt) != _batch_attempt(receipt, intent_digest):
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_intent_conflict",
        }
    path = _path(arguments["project"], arguments["config_path"], intent_digest)
    if not path.is_file():
        return {
            "ok": False,
            "verification_performed": False,
            "reply_verified": False,
            "blocker": "provider_verification_unavailable",
        }
    state = json.loads(path.read_text(encoding="utf-8"))
    if (
        state.get("intent_digest") != intent_digest
        or state.get("provider_receipt") != receipt
    ):
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_intent_conflict",
        }
    parts = split_lark_markdown_posts(arguments["text"], state["request_template"])
    if state["delivery_parts"] != parts:
        return {
            "ok": False,
            "verification_performed": True,
            "reply_verified": False,
            "blocker": "provider_delivery_intent_conflict",
        }

    attempts = state.get("delivery_part_attempts", {})
    if not isinstance(attempts, dict) or not all(isinstance(value, dict) for value in attempts.values()):
        return {"ok": False, "verification_performed": True, "reply_verified": False,
                "blocker": "provider_delivery_intent_conflict"}

    def resume_delivery(verified):
        # Only a contiguous, verified prefix can authorize an unsent tail.
        # The final locator may still be waiting for its count to advance.
        sent = state.get("delivery_parts_sent")
        if (
            not verified or set(attempts) != {str(i) for i in range(verified)}
            or state.get("delivery_part_count") != len(parts)
            or type(sent) is not int or sent not in (verified - 1, verified)
            or (sent < verified and (
                state.get("delivery_part_started") != sent
                or recorded_part_attempt(state, sent) != attempts[str(sent)]
            ))
            or (sent == verified and (PART_ATTEMPT_KEY in state or "delivery_part_started" in state))
        ):
            return {"ok": False, "verification_performed": True, "reply_verified": False,
                    "blocker": "provider_delivery_intent_conflict"}
        return deliver_post_parts(
            receipt=receipt, intent_digest=intent_digest, template=state["request_template"],
            parts=parts, arguments=arguments, resume_from=state,
        )

    for index, part in enumerate(parts):
        prior = attempts.get(str(index))
        if prior is None:
            if state.get("delivery_part_started") == index:
                return {
                    "ok": False,
                    "verification_performed": True,
                    "reply_verified": False,
                    "blocker": "provider_message_missing",
                }
            if resume:
                return resume_delivery(index)
            return _result(state, receipt, blocker="provider_verification_unavailable")
        final = index == len(parts) - 1
        result = verify_lark_inbox_reply(
            project=arguments["project"],
            config_path=arguments["config_path"],
            message_id=arguments.get("message_id"),
            text=part,
            attempt=prior,
            runner=arguments["runner"],
            source_membership_verifier=arguments.get("source_membership_verifier"),
            source_authority_verifier=arguments.get("source_authority_verifier"),
            **({"reply_placement": arguments["reply_placement"]}
               if arguments.get("reply_placement") is not None else {}),
            **_part_identity(arguments, index),
            finalize_reactions=False,
            record_event_receipt=False,
            attachment_keys=arguments.get("attachment_keys", ()) if final else (),
            attachment_names=arguments.get("attachment_names", ()) if final else (),
            image_keys=arguments.get("image_keys", ()) if final else (),
        )
        if not result.get("reply_verified"):
            return result
    if resume and state.get("delivery_parts_sent") != len(parts):
        return resume_delivery(len(parts))
    complete = _complete_verified_post_batch(
        project=arguments["project"],
        config_path=arguments["config_path"],
        message_id=arguments.get("message_id"),
        runner=arguments["runner"],
        finalize_reactions=bool(arguments.get("message_id"))
        and arguments.get("finalize_reactions", True),
        receipt=receipt,
        state=state,
    )
    return _merge_post_batch_completion(state, receipt, complete)


def _complete_verified_post_batch(
    *, project, config_path, message_id, runner, finalize_reactions, receipt, state,
):
    from .inbox_reply import (
        _captured_source_event,
        _verified_reply_result,
        material_review_event_receipt_enabled,
    )

    source_message_id = str(message_id or "").strip()
    config = None
    source_event = None
    reply_message_id = None
    should_record_receipt = False
    if source_message_id:
        config = load_lark_event_inbox_config(project=project, config_path=config_path)
        if material_review_event_receipt_enabled(config):
            source_event = _captured_source_event(config, source_message_id)
            attempts = state.get("delivery_part_attempts")
            parts = state.get("delivery_parts") or []
            if isinstance(attempts, Mapping) and parts:
                last_attempt = attempts.get(str(len(parts) - 1))
                if isinstance(last_attempt, Mapping):
                    reply_message_id = str(last_attempt.get("message_ref") or "").strip() or None
            should_record_receipt = bool(source_event and reply_message_id)
    return _verified_reply_result(
        project=project,
        config_path=config_path,
        message_id=source_message_id or None,
        runner=runner,
        finalize_reactions=finalize_reactions,
        config=config,
        source_event=source_event,
        provider_receipt=str(receipt or "").strip() or None,
        reply_message_id=reply_message_id,
        record_event_receipt=should_record_receipt,
        consume_one_shot_grant=bool(source_message_id),
    )


def _merge_post_batch_completion(state, receipt, complete):
    merged = {**_result(state, receipt, True), **complete}
    if complete.get("receipt_persisted") is False:
        merged["status"] = "sent_verified_receipt_unrecorded"
        merged["error_code"] = "reply_receipt_persistence_failed"
    return merged


def attachment_reply(*, project, config_path, attempt, text):
    """Resources belong to the last concrete post, never the composite locator."""
    match = POST_PARTS_LOCATOR.fullmatch(str(attempt.get("message_ref") or ""))
    if not match:
        return text, attempt
    state = json.loads(
        _path(project, config_path, "sha256:" + match[1]).read_text(encoding="utf-8")
    )
    if not isinstance(state, Mapping):
        raise ValueError("rich reply attachment parts unavailable")
    if state.get("intent_digest") != attempt.get("intent_digest") or state.get(
        "provider_receipt"
    ) != attempt.get("provider_receipt"):
        raise ValueError("rich reply attachment intent changed")
    parts = state.get("delivery_parts")
    attempts = state.get("delivery_part_attempts")
    if not isinstance(parts, list) or not parts or not isinstance(attempts, Mapping):
        raise ValueError("rich reply attachment parts unavailable")
    index = len(parts) - 1
    part_attempt = attempts.get(str(index))
    if not isinstance(part_attempt, Mapping):
        raise ValueError("rich reply attachment attempt unavailable")
    return parts[index], part_attempt
