"""A delegated request stays open until its receiver returns a conclusion.

The existing inbox owns request/decision truth; this module owns only return
routing, receiver-authored replies, and publication receipts. No model polling.
"""

from __future__ import annotations

import logging
import json
import re
from fnmatch import fnmatch
from hashlib import sha256
import threading
from itertools import islice
from os import scandir
from pathlib import Path
from contextlib import contextmanager, ExitStack, nullcontext
from copy import deepcopy
from urllib.parse import quote
from datetime import datetime, timezone

from ...extensions.background_runtime import HostedWorker

from . import _root, _read, _write, _hash, authority, target_authority
from .tracking import _entry, _now
from ...file_lock import (
    LockAcquisitionPolicy,
    LockAcquireTimeoutError,
    exclusive_file_lock,
    write_bytes_atomic,
)
from ...control_plane.collaboration import conversation_scope
from ...control_plane.collaboration.goal_instance_scope import (
    collaboration_goal_scope,
    decide_collaboration_lifecycle,
)
from ...control_plane.collaboration.source_grant_observation import registered_context_recipients
from ...control_plane.collaboration.source_policy_fence import source_policy_fence
from ...control_plane.projects.registry_codec import (
    SOURCE_SESSION_PROFILE_ID,
    load_project_registry,
)
from ...presentation.public_safety import scan_public_boundary_text
from ...control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_request_scope, effect_runtime_result

from ...control_plane.collaboration.inbox import (
    _read_file,
    _read_peer_return_route,
    _registered_chat_route,
    _request_lock,
    return_witness_directory,
    iter_result_paths,
    DELIVERY_STATUSES as DELIVERY_STATUSES,
    DELIVERY_ERRORS as DELIVERY_ERRORS,
    reply_status as reply_status,
)
from ...control_plane.collaboration.source_chat_observation import (
    original_delivery_facts,
    original_return_message_anchor,
    trusted_source_chat_root,
)
from ...control_plane.content_digest import BARE_SHA256_PATTERN
from ...control_plane.runtime.file_paths import windows_extended_path
from ..native_chat.file_discovery import file_change_fingerprint
from ..native_chat.session_archive_read import live_legacy_return_anchor, original_return_turn

class ReturnResolutionBlocked(ValueError, RuntimeError):
    """A return cannot be resolved; ``reason`` is the provider-neutral code.

    Inheriting ``ValueError`` keeps existing adapter call sites and their
    handling unchanged while the typed reason is what the state machine reads.
    """

    def __init__(self, reason, message):
        decision = _verification_decision({
            "verification_performed": False, "reply_verified": False, "blocker": reason,
        })
        if decision["status"] != "explicit_unverified":
            raise ValueError("unsupported return resolution reason")
        self.reason = reason
        super().__init__(message)


class ReturnTransportUnavailable(RuntimeError):
    """The adapter lacks a compatible transport for this delivery."""


def _verification_decision(outcome):
    return dict(
        effect_runtime_result(
            "manager.return_delivery.classify_verification", {"outcome": outcome}
        )
    )


def _register_unlocked(root, row, session, turn, *, source_store=None, new_request=False):
    value = {
        key: row[key]
        for key in ("request_id", "goal_id", "agent_id", "source_id", "goal_ref")
        if key in row
    }
    value.update(
        session_id=session["session_id"],
        client_turn_id=turn["client_turn_id"],
        channel_id=session["channel_id"],
    )
    path = _root(root) / "roundtrips" / (row["request_id"] + ".json")
    source_root = None
    turn_id = turn.get("turn_id")
    if source_store is not None:
        source_route = value | ({"turn_id": turn_id} if turn_id else {})
        source_root = trusted_source_chat_root(source_store, source_route)
        if source_root != str(root.resolve()):
            value["source_chat_runtime_root"] = source_root
    if path.exists():
        old = _read(path)
        if (any(old.get(key) != item for key, item in value.items()
                if key != "source_chat_runtime_root")
                or ("turn_id" in old and old["turn_id"] != turn_id)
                or (source_root is not None and old.get("source_chat_runtime_root")
                    not in (None, source_root))):
            raise ValueError("context return route conflict")
        if "source_chat_runtime_root" in value and "source_chat_runtime_root" not in old:
            _write(path, old | {"source_chat_runtime_root": source_root})
    else:
        if new_request and turn_id:
            value["turn_id"] = turn_id
            anchor = original_return_message_anchor(root, value)
            if anchor is not None:
                value["source_message_id"] = anchor
        _write(path, value | {"registered_at": _now()})
    saved = _read(path)
    if any(saved.get(key) != value for key, value in value.items()):
        raise ValueError("context return route readback failed")


def register(root, row, session, turn, *, scope=None, source_store=None, new_request=False):
    """Called by trusted Chat delivery, never with model-authored routing."""
    path = _root(root) / "roundtrips" / (row["request_id"] + ".json")
    with _request_lock(
        root,
        row["request_id"],
        scope,
        path.with_suffix(".lock"),
    ):
        _register_unlocked(root, row, session, turn, source_store=source_store, new_request=new_request)


def _route(root, row, *, scope=None):
    path = _root(root) / "roundtrips" / (row["request_id"] + ".json")
    try:
        value = (_read_peer_return_route(path, require_local=True) if row.get("source_kind") == "peer" and "recipient" not in row
                 else _read(path))
    except FileNotFoundError:
        if scope is not None and scope.exact:
            raise ValueError("exact context return route unavailable")
        # Legacy opt-in only when the receiver actually publishes a reply. Recover
        # exact trusted Chat receipts, never infer a destination from Goal alone.
        from ...chat.store import ChatSessionStore

        store = ChatSessionStore(root)
        matches = []
        for session in store.list_sessions():
            for p in (store.root / "sessions" / session["session_id"] / "turns").glob(
                "*.json"
            ):
                try:
                    turn = _read(p)
                except (OSError, ValueError):
                    # An unrelated damaged/oversized historical turn cannot
                    # prevent recovery of this exact request's return receipt.
                    continue
                response = turn.get("response") or {}
                receipts = response.get("context_handoff_receipts")
                if receipts is None:
                    receipts = [response.get("context_handoff_receipt") or {}]
                if isinstance(receipts, list) and sum(
                    isinstance(receipt, dict) and receipt.get("request_id") == row["request_id"]
                    for receipt in receipts
                ) == 1:
                    matches.append((session, turn))
        if len(matches) != 1:
            raise ReturnResolutionBlocked(
                "original_route_unavailable", "original Chat return route unavailable or ambiguous"
            )
        register(root, row, *matches[0])
        value = _read(path)
    if value.get("kind") == "peer" and (row.get("source_kind") != "peer" or value.get("source_agent_id") != row.get("source_agent_id")):
        raise ReturnResolutionBlocked("original_route_unavailable", "peer return route identity mismatch")
    if any(
        value.get(k) != row.get(k)
        for k in ("request_id", "goal_id", "agent_id", "source_id", "goal_ref")
        if k in row
    ):
        raise ReturnResolutionBlocked("original_route_unavailable", "context return route identity mismatch")
    return value


def _check_private_return(root, route, row):
    """Scope a host-mediated reply to the original owner or the registered peer."""
    if route.get("kind") == "peer":
        return
    from ...control_plane.collaboration.source_chat_observation import observe_source_chat
    from ...control_plane.collaboration.source_grant_observation import source_context_target_authority

    session, turn = observe_source_chat(root, route)
    scope = conversation_scope(session, origin=turn.get("origin", "unknown"))
    if not (scope.get("private_conversation") or scope.get("bound_steward")):
        raise ValueError("managed return requires a private requester")
    target = {key: row[key] for key in ("goal_id", "agent_id")}
    grant = source_context_target_authority(root, session, turn, target)
    if grant.get("source_id") != row["source_id"] or target not in grant.get("targets", []):
        raise ValueError("original requester no longer authorizes this recipient")


def _public_repository_read(lookup):
    """Bounded, anonymous GitHub observation. Never follow redirects or send local credentials."""
    from http.client import HTTPException, HTTPSConnection

    repo, pr = lookup["repository"], lookup.get("pr")
    suffix = f"pulls/{pr}" if pr is not None else "commits/main"
    connection = HTTPSConnection("api.github.com", timeout=5)
    try:
        connection.request("GET", f"/repos/{repo}/{suffix}", headers={"User-Agent": "LoopX"})
        response = connection.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read(2**20))
        if not isinstance(data, dict):
            return None
        if pr is None:
            return {"url": data.get("html_url"), "head": data.get("sha"), "ref": "main"}
        return {"url": data.get("html_url"), "head": data["head"]["sha"], "ref": data["base"]["ref"],
                "pr": data["number"], "state": data["state"], "draft": data["draft"], "merged": data["merged"]}
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return None
    finally:
        connection.close()


def report(
    root,
    goal_id,
    agent_id,
    request_id,
    phase,
    text,
    *,
    registry=None,
    caller_goal_ref=None,
    scope=None,
    update_id=None,
    attachment_refs=None,
    checked_output=None,
    workspace=None,
    request_revision=None,
    remaining_work=None,
    repository_delivery=None,
    private_return_only=False,
    expected_previous_result_key=None,
):
    """Chat audience adapter; the shared Inbox owns result validation/persistence."""
    if scope is None and registry is not None:
        from ...control_plane.collaboration.goal_instance_scope import (
            collaboration_goal_scope,
        )

        with collaboration_goal_scope(
            registry,
            goal_id=goal_id,
            agents=(),
            caller_goal_ref=caller_goal_ref,
        ) as goal_scope:
            return report(
                root,
                goal_id,
                agent_id,
                request_id,
                phase,
                text,
                scope=goal_scope,
                update_id=update_id,
                attachment_refs=attachment_refs,
                checked_output=checked_output,
                workspace=workspace,
                request_revision=request_revision,
                remaining_work=remaining_work,
                repository_delivery=repository_delivery,
                private_return_only=private_return_only,
                expected_previous_result_key=expected_previous_result_key,
            )
    original_route = _registered_chat_route(root, request_id)
    row = _entry(root, goal_id, agent_id, request_id, scope=scope, include_peer=original_route is None)
    route = _route(root, row, scope=scope)
    if original_route is not None and route != original_route:
        raise ValueError("context return route changed during publication")
    if private_return_only:
        _check_private_return(root, route, row)
    if checked_output is not None and (route.get("kind") != "peer" or attachment_refs):
        raise ValueError("checked output requires a peer report without attachments")
    if route.get("kind") == "peer" and phase != "conclusion":
        raise ValueError("peer replies require a conclusion; report a concrete result or blocker")
    audience_text = text + ("\n" + json.dumps(remaining_work, ensure_ascii=False) if remaining_work is not None else "")
    if repository_delivery is not None:
        audience_text += "\n" + json.dumps(repository_delivery, ensure_ascii=False)
        if (isinstance(repository_delivery, dict) and "patch_sha256" in repository_delivery
                and route["channel_id"] != "peer" and not conversation_scope(route)["private_conversation"]):
            raise ValueError("blocked patch details require a private return")
    if (route["channel_id"] != "peer" and not conversation_scope(route)["private_conversation"]
            and not scan_public_boundary_text(audience_text)["ok"]):
        raise ValueError("reply contains private boundary material; write an audience-safe conclusion")
    from ...control_plane.collaboration.inbox import record_result
    attachments = None
    if attachment_refs:
        # Only the independently verified bound-owner App is qualified here.
        # Group and local-Web file disclosure need their own qualified surface.
        if scope is None or not str(route.get("channel_id", "")).startswith("manager.external.native."):
            raise ValueError("result attachments require a registered Goal and bound-owner App return")
        from ...control_plane.collaboration.result_files import snapshot_result_files

        decide_collaboration_lifecycle(scope, operation="result_publish", record=row, route=route)
        attachments = snapshot_result_files(root, scope, attachment_refs, workspace=workspace)
    return {
        **record_result(
            root,
            row,
            phase,
            text,
            scope=scope,
            route=route,
            update_id=update_id,
            attachments=attachments,
            checked_output=checked_output,
            request_revision=request_revision,
            remaining_work=remaining_work,
            expected_previous_result_key=expected_previous_result_key,
            repository_delivery=repository_delivery,
            repository_reader=_public_repository_read,
            include_replay=private_return_only,
        ),
        "status": (
            "queued_for_requester"
            if route.get("kind") == "peer"
            else "queued_for_original_conversation"
        ),
    }


def _chat_return_files(root, route, path, reply, message, store, registry):
    """Read the published result, never its mutable workspace source or sender."""
    if not reply.get("attachments") or store is None:
        return []
    session = store.load_session(route["session_id"])
    turn = original_return_turn(store, route, turn_id=message["turn_id"]) if message.get("turn_id") else None
    if (not session or not turn or message.get("role") not in {"agent", "assistant"}
            or session.get("channel_id") != route.get("channel_id")
            or turn.get("client_turn_id") != route.get("client_turn_id")
            or turn.get("session_id") != session["session_id"]):
        return []
    if route.get("goal_ref") and registry is None:
        return []
    with (collaboration_goal_scope(registry, goal_id=route["goal_id"], agents=(),
            caller_goal_ref=route.get("goal_ref")) if route.get("goal_ref") else nullcontext(None)) as scope:
        row = _entry(root, route["goal_id"], route["agent_id"], route["request_id"], scope=scope, include_peer=False)
        if any(row.get(key) != route.get(key) for key in ("request_id", "goal_id", "agent_id", "source_id", "goal_ref")):
            return []
        from ...control_plane.collaboration.inbox import inspect_result_identity
        inspected = inspect_result_identity(reply, row, path, include_peer=False)
        if inspected is None:
            return []
        attachments = inspected["value"].get("attachments") or []
    base = f"/api/chat/sessions/{quote(session['session_id'], safe='')}/messages/{quote(message['message_id'], safe='')}/files/"
    return [{"id": f"result-file.{item['sha256']}.{index}", "name": item["name"], "size": item["size"],
             "mime_type": "application/octet-stream", "data_url": base + f"{item['sha256']}.{index}"}
            for index, item in enumerate(attachments)]


def read_chat_return_file(root, store, session_id, message_id, file_id, *, registry):
    """Resolve one file through its original saved message, then verify bytes."""
    match = re.fullmatch(r"([a-f0-9]{64})\.([0-3])", file_id)
    if not match:
        raise KeyError("returned file unavailable")
    digest = match[1]
    message = next((item for item in store.messages(session_id, strict=True)
                    if item.get("message_id") == message_id and item.get("origin") == "manager_followup"), None)
    if message is None:
        raise KeyError("returned file unavailable")
    # Only files independently resolved from the immutable result can authorize
    # a download; persisted input attachments are not file-store locators.
    projected = project_chat_return_deliveries(root, session_id, [{**message, "attachments": []}],
        source_store=store, registry=registry)[0]
    attachment = next((item for item in projected.get("attachments", [])
                       if item["id"] == "result-file." + file_id), None)
    if attachment is None:
        raise KeyError("returned file unavailable")
    from ...control_plane.collaboration.result_files import read_result_file
    return attachment, read_result_file(root, {"sha256": digest, "size": attachment["size"]})


def _return_message_id(request_id, result_key):
    return "handoff." + _hash([request_id, result_key])


def project_chat_return_deliveries(root, session_id, messages, *, source_store=None, registry=None):
    """Attach public-safe delivery readback to returned Chat transcript rows."""

    from ...control_plane.collaboration.source_chat_observation import is_source_chat_host

    pending_message_ids = {
        message_id
        for message in messages
        if message.get("origin") == "manager_followup"
        and isinstance((message_id := message.get("message_id")), str)
        and message_id.startswith("handoff.")
    }
    if not pending_message_ids:
        return list(messages)
    statuses, files = {}, {}
    visible = {message.get("message_id"): message for message in messages}
    routes = _root(root) / "roundtrips"

    def candidate_paths():
        # The original Turn normally names its requests. Prefer those locators
        # over scanning every conversation's routes for every history page.
        # They are only hints: the route, source host and result identity below
        # still have to match. Lost/older receipts retain the exhaustive fallback.
        known = set()
        if source_store is not None:
            turn_ids = dict.fromkeys(
                message.get("turn_id") for message in messages
                if message.get("message_id") in pending_message_ids
                and isinstance(message.get("turn_id"), str) and message.get("turn_id")
            )
            # A cursor page holds at most 200 rows. Wider reads with a dense
            # set of returns can skip opening each original Turn: the complete
            # route scan costs at most a Turn and route lookup per visible Turn.
            # Only choose locators here; the same route and result checks apply.
            if len(turn_ids) > 200:
                lookup_limit = 2 * len(turn_ids)
                try:
                    with scandir(routes) as entries:
                        names = list(islice((entry.name for entry in entries if fnmatch(entry.name, "*.json")),
                                            lookup_limit + 1))
                except OSError:
                    pass  # A direct locator may still be readable.
                else:
                    if 0 < len(names) <= lookup_limit:
                        yield from sorted(routes / name for name in names)
                        return
            for turn_id in turn_ids:
                try:
                    turn = source_store.load_turn(session_id, turn_id) or {}
                    if turn.get("session_id") != session_id or turn.get("turn_id") != turn_id:
                        continue
                    response = turn.get("response") or {}
                    if not isinstance(response, dict):
                        continue
                    receipts = response.get("context_handoff_receipts")
                    if receipts is None:
                        receipts = [response.get("context_handoff_receipt")]
                    for receipt in receipts if isinstance(receipts, list) else []:
                        request_id = receipt.get("request_id") if isinstance(receipt, dict) else None
                        if (isinstance(request_id, str) and BARE_SHA256_PATTERN.fullmatch(request_id)
                                and request_id not in known):
                            known.add(request_id)
                            yield routes / (request_id + ".json")
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        # This part is lazy: a fully resolved page never enumerates the directory.
        for path in sorted(routes.glob("*.json")):
            if path.stem not in known:
                yield path

    for path in candidate_paths():
        try:
            route = _read(path)
            if (route.get("kind") == "peer" or route.get("session_id") != session_id
                    or (source_store is not None and not is_source_chat_host(root, route, source_store))):
                continue
            request_id = str(route.get("request_id") or "")
            if path.stem != request_id or not BARE_SHA256_PATTERN.fullmatch(request_id):
                continue
            def observe_result(result_path, reply):
                mid = _return_message_id(request_id, result_path.stem)
                try:
                    files[mid] = _chat_return_files(root, route, result_path, reply,
                        visible[mid], source_store, registry)
                except (OSError, ValueError, KeyError, TypeError):
                    # Preserve delivery history even when a file cannot be read.
                    files[mid] = []
            # A legacy/unmatched row can require the exhaustive route fallback.
            # Match immutable result keys before reading potentially long reply
            # bodies and delivery sidecars for off-page results. The existing
            # result owner still validates every selected status on this read.
            for item in reply_status(
                root, route,
                include_result_key=lambda key: _return_message_id(request_id, key) in pending_message_ids,
                observe_result=observe_result,
                include_peer=False,
            ):
                message_id = _return_message_id(request_id, item.get("result_key", item["phase"]))
                if message_id not in pending_message_ids:
                    continue
                statuses[message_id] = {
                    "schema_version": "manager_return_delivery_status_v0",
                    **item,
                }
                pending_message_ids.discard(message_id)
            if not pending_message_ids:
                break
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return [
        (
            {**message, "return_delivery": statuses[message.get("message_id")],
             **({"attachments": [*(item for item in (message.get("attachments") or [])
                                    if item.get("id") not in {file["id"] for file in files[message["message_id"]]}),
                                  *files[message["message_id"]]]}
                if files.get(message.get("message_id")) else {})}
            if message.get("message_id") in statuses
            else message
        )
        for message in messages
    ]


def _saved_answer_rows(messages, message_id, expected_turn_id):
    matches = [row for row in messages if row.get("message_id") == message_id]
    if len(matches) > 1:
        raise ValueError("saved answer has conflicting message identities")
    if not matches or matches[0].get("role") not in {"agent", "assistant"}:
        return [], []
    answer = matches[0]
    turn_id = answer.get("turn_id")
    if expected_turn_id is not None and turn_id != expected_turn_id:
        return [], []
    if not turn_id:
        return [answer], [answer]
    original = [row for row in messages if row.get("turn_id") == turn_id]
    question = next((row for row in original if row.get("role") == "user"), None)
    return ([question, answer] if question else [answer]), original


def project_chat_session_snapshot(root, store, session_id, *, registry,
                                  message_limit=None, message_cursor=None, message_order=None, turn_id=None, report_message_id=None,
                                  resume_from=None, project_history_messages=None, include_turn_error=False, project_page=None):
    """Project return delivery state into one existing Chat snapshot."""

    turn = None
    if turn_id is not None and report_message_id is None:
        if message_limit is None:
            raise ValueError("a selected original Turn requires paged history")
        turn = store.load_turn(session_id, turn_id)
        if not turn or turn.get("session_id") != session_id or turn.get("turn_id") != turn_id:
            raise ValueError("original Turn is unavailable from this Session")
    strict = message_limit is not None or resume_from is not None or report_message_id is not None
    # Read the status first: terminal completion persists its answer before
    # publishing completed. An older message prefix must not appear final.
    snapshot = (
        store.session_snapshot(session_id, strict_messages=True, copy_messages=False)
        if strict and hasattr(store, "_paged_history_messages")
        else store.session_snapshot(session_id, strict_messages=True) if strict else store.session_snapshot(session_id)
    )
    report_context = None
    if report_message_id is not None:
        snapshot["messages"], report_context = _saved_answer_rows(snapshot["messages"], report_message_id, turn_id)
        snapshot["report_message_id"] = report_message_id
        snapshot["active_turn"] = None
    elif turn is not None:
        from ...chat.ingress_common import (
            QueuedTurnAttachmentRecoveryError,
            validate_recoverable_attachments,
        )
        from ...chat.steward_uploads import UploadValidationError, normalize_turn_uploads
        from ...chat.store import CHAT_MESSAGE_SCHEMA_VERSION, TERMINAL_TURN_STATES

        status = turn["status"]
        snapshot["selected_turn"] = {"turn_id": turn_id, "status": status, "terminal": status in TERMINAL_TURN_STATES}
        error = turn.get("error")
        if include_turn_error and status in {"failed", "timed_out"} and isinstance(error, str) and error.strip():
            snapshot["selected_turn"]["error"] = error
        snapshot["active_turn"] = None
        turn_messages = [row for row in snapshot["messages"] if row.get("turn_id") == turn_id]
        raw_attachments = turn.get("attachments")
        try:
            validated_attachments = validate_recoverable_attachments(raw_attachments)
            attachments_valid = True
        except QueuedTurnAttachmentRecoveryError:
            validated_attachments = None
            attachments_valid = False
        raw_uploads = turn.get("uploads")
        try:
            validated_uploads = normalize_turn_uploads(raw_uploads, session_id)
        except UploadValidationError:
            validated_uploads = None
        pending_mutation = turn.get("_queue_mutation")
        pending_result = effect_runtime_result(
            "chat.history.pending_queued_user",
            {
                "turn_id": turn_id,
                "status": status,
                "has_acceptance": "_acceptance" in turn,
                "queue_mutation_action": (
                    pending_mutation.get("action") if isinstance(pending_mutation, dict) else None
                ),
                "has_user_row": any(
                    row.get("role") == "user" and row.get("turn_id") == turn_id
                    for row in turn_messages
                ),
                "origin": turn.get("origin"),
                "attachments_valid": attachments_valid,
                "attachments_valid_nonempty": bool(validated_attachments),
                "uploads_valid_nonempty": bool(validated_uploads),
                "input_revision": turn.get("input_revision"),
            },
        )
        if isinstance(pending_result, dict) and pending_result.get("emit") is True:
            pending_user: dict[str, object] = {
                "schema_version": CHAT_MESSAGE_SCHEMA_VERSION,
                "message_id": str(pending_result["message_id"]),
                "turn_id": turn_id,
                "role": "user",
                "text": str(turn.get("message") or ""),
                "created_at": turn.get("created_at"),
            }
            if pending_result.get("include_origin") is True:
                pending_user["origin"] = turn["origin"]
            if pending_result.get("include_attachments") is True:
                pending_user["attachments"] = validated_attachments
            if pending_result.get("include_uploads") is True:
                pending_user["uploads"] = validated_uploads
            raw_revision = pending_result.get("queue_input_revision")
            if type(raw_revision) is int:
                pending_user["queue_input_revision"] = raw_revision
            turn_messages.insert(0, pending_user)
        snapshot["messages"] = turn_messages
    else:
        from .chat_history import order_legacy_queued_messages

        snapshot["messages"] = order_legacy_queued_messages(snapshot["messages"])
        if project_history_messages is not None:
            snapshot["messages"] = project_history_messages(snapshot["messages"])
    if resume_from is not None and not 0 <= len(snapshot["messages"]) - resume_from <= 200:
        return None  # Bound the complete visible stream, including provider-only notices.
    from .chat_history import page_chat_messages
    page = (page_chat_messages(session_id, snapshot["messages"], limit=message_limit,
                              cursor=message_cursor, turn_id=turn_id,
                              tail=message_order == "tail") if message_limit is not None else None)
    context_messages = snapshot["messages"] if report_context is None else report_context
    if page is not None:
        context_messages = context_messages[:page["message_page"]["total"]]
        snapshot["messages"] = page["messages"]
    snapshot["messages"] = project_chat_return_deliveries(
        root, session_id, snapshot["messages"], source_store=store, registry=registry
    )
    from .presentation import project_collaboration
    projected = project_collaboration(store, root, session_id, snapshot["messages"],
        registry=registry, context_messages=context_messages)
    if report_message_id is not None:
        visible_ids = {row.get("message_id") for row in snapshot["messages"]}
        projected = [row for row in projected if row.get("message_id") in visible_ids]
    snapshot["messages"] = deepcopy(projected) if (page is not None or report_message_id is not None) else projected
    if project_page is not None:
        snapshot["messages"] = project_page(snapshot["messages"], context_messages)
    if page is not None:
        snapshot["message_page"] = page["message_page"]
    return snapshot



def parse_chat_history_selection(query, *, store=None, session_id=None):
    """Validate one HTTP history selection before any recovery observation."""
    from .chat_history import MAX_KNOWN_HISTORY_MESSAGES, select_client_turn
    keys = set(query)
    report = "report_message_id" in keys
    if (keys - {"message_limit", "message_cursor", "message_order", "turn_id", "client_turn_id", "known_history",
                      "task_goal_id", "task_todo_id", "report_message_id"}
            or any(len(values) != 1 or not values[0] for values in query.values())
            or (report and keys - {"report_message_id", "turn_id"})
            or (not report and "message_limit" not in keys and keys & {"message_cursor", "message_order", "turn_id", "known_history"})):
        raise ValueError("invalid history page arguments")
    limit = int(query["message_limit"][0]) if "message_limit" in query else None
    if limit is not None and not 1 <= limit <= 200:
        raise ValueError("message_limit must be between 1 and 200")
    order = query.get("message_order", [None])[0]
    if order is not None and order != "tail":
        raise ValueError("invalid history page order")
    if order == "tail" and "known_history" in keys:
        raise ValueError("invalid history resume arguments")
    if "client_turn_id" in keys:
        query = select_client_turn(query, store=store, session_id=session_id)
    task_scope = None
    if "task_goal_id" in query or "task_todo_id" in query:
        if not {"turn_id", "message_limit", "task_goal_id", "task_todo_id"} <= query.keys():
            raise ValueError("a Task receipt requires its Goal, Task and original Turn")
        task_scope = (query["task_goal_id"][0], query["task_todo_id"][0])
    basis = query.get("known_history", [None])[0]
    parsed_basis = None
    if basis is not None:
        if limit != 200 or "turn_id" in query or "message_cursor" in query:
            raise ValueError("invalid history resume arguments")
        count_text, _, proof = basis.partition(":")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", count_text):
            raise ValueError("invalid known history proof")
        count = int(count_text)
        if count > MAX_KNOWN_HISTORY_MESSAGES or len(proof) != ((count + 199) // 200) * 64 or not re.fullmatch(r"[a-f0-9]+", proof):
            raise ValueError("invalid known history proof")
        parsed_basis = (basis, count, proof)
    return {"message_limit": limit, "message_cursor": query.get("message_cursor", [None])[0],
            "message_order": order, "turn_id": query.get("turn_id", [None])[0], "known_history": parsed_basis,
            "task_scope": task_scope, "report_message_id": query.get("report_message_id", [None])[0]}


def prepare_chat_history_session(store, session_id, selection, *, recover_turn):
    """Use the existing lifecycle owner only for the execution this read owns."""
    task_scope = selection["task_scope"]
    turn_id = selection["turn_id"]
    if task_scope is None:
        if turn_id is None and selection["report_message_id"] is None:
            recover_turn(session_id)
        return store.load_session(session_id) or {}

    session = store.load_session(session_id) or {}
    goal_id, todo_id = task_scope
    if session.get("goal_id") != goal_id or session.get("channel_id") != f"task.{todo_id}":
        raise ValueError("the original Task Session could not be verified")
    if selection["message_cursor"] is not None or session.get("active_turn_id") != turn_id:
        return session

    turn = store.load_turn(session_id, turn_id)
    if not turn or turn.get("session_id") != session_id or turn.get("turn_id") != turn_id:
        raise ValueError("the original Task Turn could not be verified")
    recover_turn(session_id, turn_id)
    return store.load_session(session_id) or {}


def _visible_history_page_digest(session_id, offset, messages):
    # Bind the displayed rows, including fresh provider projections, to the source.
    body = json.dumps([session_id, offset, messages], sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")
    return sha256(body).hexdigest()


def _missing_tail_returns(messages):
    """A visible commitment in a live tail precedes its appended Chat replies."""
    present = {row.get("message_id") for row in messages if row.get("origin") == "manager_followup"}
    missing = set()
    for row in messages:
        update = (row.get("return_delivery") or {}).get("collaboration")
        for card in ([update] if update else row.get("collaborations", ())):
            for reply in reversed(card["returns"]):
                mid = _return_message_id(card["request_id"], reply.get("result_key", reply["phase"]))
                # A follow-up only witnesses later appends. Earlier results may
                # legitimately precede the start of this window.
                if update and mid == row.get("message_id"):
                    break
                if reply["phase"] == "conclusion" and reply["status"] == "delivered" and mid not in present:
                    missing.add(mid)
    return missing


def read_chat_history_selection(root, store, session_id, *, registry, selection, project_provider,
                                project_history_messages=None, project_page=None):
    """Compose the same provider projections for page reads and suffix proof."""
    from .chat_history import MAX_KNOWN_HISTORY_MESSAGES
    basis = selection["known_history"]
    if basis is None:
        def read_page():
            return project_chat_session_snapshot(root, store, session_id, registry=registry,
                message_limit=selection["message_limit"], message_cursor=selection["message_cursor"],
                message_order=selection.get("message_order"),
                turn_id=selection["turn_id"], project_history_messages=project_history_messages,
                report_message_id=selection["report_message_id"],
                include_turn_error=selection["task_scope"] is not None, project_page=project_page)

        snapshot = read_page()
        if (selection.get("message_order") == "tail" and selection["message_cursor"] is None
                and selection["turn_id"] is None):
            # A receipt can settle between the transcript read and the card read.
            # Rebuild the entire live page, including its cursors. Never advance a pinned page.
            missing = _missing_tail_returns(snapshot["messages"])
            if missing:
                snapshot = read_page()
                if _missing_tail_returns(snapshot["messages"]) - missing:
                    raise ValueError("history source changed again; restart the read")
        snapshot["messages"] = project_provider(snapshot["messages"])
        if selection["message_limit"] == 200 and selection["turn_id"] is None and selection.get("message_order") != "tail":
            page = snapshot["message_page"]
            if 1 <= page["total"] <= MAX_KNOWN_HISTORY_MESSAGES:
                page["visible_page_sha256"] = _visible_history_page_digest(
                    session_id, page["offset"], snapshot["messages"])
        return snapshot

    basis, count, proof = basis
    resume = {"schema_version": "loopx_chat_history_resume_v1"}
    restart = {"ok": True, **resume, "status": "restart"}
    snapshot = project_chat_session_snapshot(root, store, session_id, registry=registry, resume_from=count,
        project_history_messages=project_history_messages, project_page=project_page)
    if snapshot is None or len(snapshot["messages"]) > MAX_KNOWN_HISTORY_MESSAGES:
        return restart
    messages = project_provider(snapshot["messages"])
    current_prefix = "".join(
        _visible_history_page_digest(session_id, offset, messages[offset:min(offset + 200, count)])
        for offset in range(0, count, 200))
    if current_prefix != proof:
        return restart
    total = len(messages)
    unchanged = count if total == count else count - count % 200
    next_proof = proof[:((unchanged + 199) // 200) * 64] + "".join(
        _visible_history_page_digest(session_id, offset, messages[offset:offset + 200])
        for offset in range(unchanged, total, 200))
    return {**snapshot, "messages": deepcopy(messages[count:]), "history_resume": {
        **resume, "base": basis, "next": f"{total}:{next_proof}",
    }}


RETURN_DELIVERY_TRANSACTION = "manager_return_delivery_transaction_v0"
CHECKPOINT_BEFORE_EFFECT = "checkpoint_before_effect_v1"


def _hold_return_source_fence(root, route, effects):
    # Match the grant writer through transcript/provider publication. Owner-only
    # returns stay independent of source policy and create no policy storage.
    if conversation_scope(route)["kind"] == "external_audience":
        effects.enter_context(source_policy_fence(_root(root) / "policy.json"))


@contextmanager
def _return_source(host, path, frozen_route, original_grant=None, *, original_turn_id=None):
    """Observe original Chat/provider sources under their existing lifetime fence."""
    root, registry, store, exact = (host[key] for key in ("root", "registry", "store", "exact"))
    with ExitStack() as guards:
        try:
            if frozen_route.get("kind") == "peer":
                raise ValueError("peer return cannot be admitted by the conversation pump")
            # Original conversation results and their source entries belong to File.
            reply = _read_file(path)
            scope = guards.enter_context(collaboration_goal_scope(
                registry, goal_id=reply["goal_id"],
                agents=(reply["agent_id"],) if exact else (),
                caller_goal_ref=reply.get("goal_ref") if exact else None,
            ))
            if exact:
                guards.enter_context(_request_lock(root, reply["request_id"], scope, path.with_suffix(".lock")))
            row = _entry(root, reply["goal_id"], reply["agent_id"], reply["request_id"], scope=scope, include_peer=False)
            route = _route(root, row, scope=scope)
            if route != frozen_route:
                raise ValueError("context return route changed during admission")
            # Legacy routes may require an exhaustive archive search. A missing
            # recipient already precludes delivery under the current Goal fence.
            # Presence alone never authorizes a send.
            target = scope.target(reply["agent_id"])
            if not exact and target not in registered_context_recipients({"goals": [scope.goal]})["available"]:
                raise ReturnResolutionBlocked("return_authorization_unavailable", "return recipient unavailable")
            session = store.load_session(route["session_id"])
            turn = original_return_turn(store, route, turn_id=original_turn_id) if session else None
            grant = original_grant
            if grant is None and session and turn:
                grant = (target_authority(root, session=session, turn=turn,
                    target={key: row[key] for key in ("goal_id", "agent_id")})
                    if exact else authority(root, registry, session, turn))
            facts = {
                "entry": row,
                "entry_path": str(_root(root) / "entries" / _hash(target) / (reply["request_id"] + ".json")),
                "route": route, "session": session, "turn": turn,
                "grant": grant or {"targets": []},
                "scope": {"profile_id": scope.profile_id,
                    "caller_goal_ref": scope.caller_goal_ref,
                    "current_goal_ref": scope.current_goal_ref},
                "initial_delivery": original_delivery_facts(row, route, turn,
                    source_id=(grant or {}).get("source_id")) if turn else None,
            }
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            facts = {"error": exc.reason if isinstance(exc, ReturnResolutionBlocked) else "return_source_unavailable"}
        yield facts


def _return_transaction(host, path, phase, request):
    root, exact = (host[key] for key in ("root", "exact"))
    payload = {key: value for key, value in request.items() if key != "facts"}
    observed = dict(request["facts"])
    for field, keys in {
        "session": ("session_id", "goal_id", "channel_id", "status", "project_context", "steward_context"),
        "turn": ("turn_id", "client_turn_id", "status", "origin"),
        "grant": ("source_id", "targets"),
    }.items():
        if isinstance(observed.get(field), dict):
            observed[field] = {key: observed[field][key] for key in keys if key in observed[field]}
    witness = {}
    if str(observed.get("entry", {}).get("source_id", "")).startswith("lark:"):
        try:
            witness["witness_directory"] = return_witness_directory(root)
        except (OSError, ValueError, RuntimeError):
            pass  # The typed owner holds an enrolled return when its evidence is unavailable.
    result = effect_runtime_result("manager.return_delivery.transact", {
        "schema_version": RETURN_DELIVERY_TRANSACTION,
        "runtime_root": str(root), "request_id": path.parent.name,
        "result_key": path.stem, "phase": phase, "now": host["clock"]().isoformat(),
        "exact": exact, "facts": observed, **witness, **payload,
    }, retry_safe=False)
    if (not isinstance(result, dict) or result.get("schema_version") != RETURN_DELIVERY_TRANSACTION
            or result.get("action") not in {"skip", "private", "verify", "send", "reconcile_private"}
            or type(result.get("processed")) is not int or result["processed"] not in {0, 1}):
        raise RuntimeError("return delivery transaction result shape mismatch")
    return result


def _return_provider(plan, source, sender, record_attempt, checkpointed_send=None):
    route, session, turn = (source[key] for key in ("route", "session", "turn"))
    # The typed transaction owns the canonical result identity. Transports may
    # verify a mirror of this message, never guess its identity from its body.
    route = {**route, "return_message_id": plan["message_id"],
             "provider_delivery_id": plan.get("provider_delivery_id")}
    attachments = plan.get("attachments") or []
    if attachments:
        if getattr(sender, "supports_result_files", False) is not True:
            raise ValueError("return_transport_unavailable")
        route = {**route, "result_attachments": attachments}
    if plan["action"] == "private":
        return {"kind": "private"}
    if plan["action"] == "verify":
        attempt = plan.get("attempt")
        if not attempt or attempt.get("message_ref") is None:
            return {"kind": "locator_unavailable"}
        verifier = getattr(sender, "verify", None)
        if not callable(verifier):
            return {"kind": "verify_unavailable"}
        return {"kind": "verified", "verification": verifier(
            {**route, "original_publisher": plan.get("original_publisher")}, session, turn, plan["text"], attempt)}
    if plan.get("dispatch_protocol") == CHECKPOINT_BEFORE_EFFECT:
        select = getattr(sender, "checkpointed_return_sender", None)
        if not callable(checkpointed_send) or not callable(select) or select(route, session) != checkpointed_send:
            raise ReturnTransportUnavailable("checkpointed return transport changed")
        provider = checkpointed_send
    else:
        provider = getattr(sender, "send_with_attempt", None)
    if callable(provider):
        sent = provider(route, session, turn, plan["text"], record_attempt)
    elif callable(sender):
        sent = sender(route, session, turn, plan["text"])
    else:
        return {"kind": "sender_unavailable"}
    if sent.get("provider_write_attempted") is True and sent.get("external_write_performed", False) is None:
        # The provider may already have published this result. A later drain
        # cannot recover a missing locator by starting a new outbound send.
        return {"kind": "locator_unavailable"}
    if isinstance(sent.get("verification"), dict) and sent.get("external_write_performed") is False:
        # A provider outbox may already own publication. Its adapter records the
        # existing attempt before returning a readback, including unavailable
        # or mismatched results, through the ordinary verification state machine.
        return {"kind": "verified", "verification": sent["verification"]}
    return {"kind": "sent", "reply_verified": sent.get("reply_verified"),
            "external_write_performed": sent.get("external_write_performed"),
            "idempotency_key": sent.get("idempotency_key")}


class _PriorDispatchUnknown(Exception):
    """The original worker could have sent before it saved a provider locator."""


class _ReturnAttemptRecorder:
    """Keep dispatch and locator checkpoints fenced to the same return."""

    def __init__(self, transact, checkpoint, exact, original_provider):
        self.original_provider = original_provider
        self.transact = transact
        self.checkpoint = checkpoint
        self.exact = exact
        self.dispatch_started = False

    def _save(self, phase, **payload):
        result = self.transact(phase, **payload)
        self.checkpoint.update({key: result[key] for key in ("revision", "token")})
        return result

    def before_provider_send(self):
        self.before_provider_dispatch(None)

    def before_provider_dispatch(self, provider):
        check_transcript = provider is not None and not self.exact
        dispatch: dict[str, object] = {"replay": self.dispatch_started}
        if check_transcript:
            dispatch.update(
                dispatch_provider=provider,
                original_dispatch_provider=self.original_provider,
            )
        result = self._save("dispatch", **dispatch)
        self.dispatch_started = True
        if check_transcript and result.get("dispatch_allowed") is not True:
            raise _PriorDispatchUnknown

    def __call__(self, attempt):
        self._save("attempt", attempt=dict(attempt))

    def record_lark_attempt(self, attempt, publisher):
        self._save("attempt", attempt=dict(attempt), original_publisher=dict(publisher))


def _refresh_return_session(store, session_id):
    # The reply may already be visible while its provider receipt is queued.
    # Invalidate the session read hint without rewriting history or activity.
    try:
        store.update_session(session_id)
    except (OSError, ValueError):
        # A presentation hint failure cannot reclassify committed delivery.
        logging.getLogger(__name__).warning("Manager return session read hint unavailable")


def _deliver_return(host, path, sender, frozen_route):
    from ...chat import ChatMessagePayloadConflictError

    store, cancelled = host["store"], host["cancelled"]
    with _return_source(host, path, frozen_route) as facts:
        select = getattr(sender, "checkpointed_return_sender", None)
        checkpointed_send = None
        if host["exact"] and not facts.get("error") and callable(select) and facts.get("session"):
            checkpointed_send = select(facts["route"], facts["session"])
        request = {"facts": facts}
        if callable(checkpointed_send):
            request["dispatch_protocol"] = CHECKPOINT_BEFORE_EFFECT
        plan = _return_transaction(host, path, "prepare", request)
        source = dict(facts)
    if plan.get("source_unavailable") is True:
        logging.getLogger(__name__).warning("Exact manager return admission unavailable")
    if plan["action"] == "skip":
        return plan["processed"]
    if cancelled():
        return 0
    checkpoint = {key: plan[key] for key in ("revision", "token")}

    def transact(phase, **payload):
        with _return_source(host, path, frozen_route, source["grant"],
                            original_turn_id=source["turn"]["turn_id"]) as current:
            return _return_transaction(host, path, phase,
                {"facts": current, **checkpoint, **payload})

    if plan["action"] == "reconcile_private":
        try:
            original = store.read_history_message(source["route"]["session_id"], plan["message_id"], include_archived=True)
        except (OSError, ValueError, KeyError):
            return 0
        if cancelled():
            return 0
        recovered = transact("settle", private_readback=original)
        if recovered["processed"]:
            _refresh_return_session(store, source["route"]["session_id"])
        return recovered["processed"]

    try:
        provider = None
        if plan.get("check_original_dispatch"):
            identify = getattr(sender, "return_dispatch_provider", None)
            if callable(identify):
                # Resolve the original provider before writing the transcript.
                # A transient binding read failure must leave the fresh result
                # retryable rather than persisting an indistinguishable legacy row.
                provider = identify(source["route"], source["session"])
        source_anchor = source["route"].get("source_message_id")
        if source_anchor is None:
            source_anchor = live_legacy_return_anchor(store, source["route"], source["turn"])
        original_message = store.append_message(source["route"]["session_id"], role="agent", text=plan["text"],
            turn_id=source["turn"]["turn_id"], origin="manager_followup", message_id=plan["message_id"],
            return_source_message_id=source_anchor,
            **({"return_dispatch_provider": provider} if provider else {}))
        record_attempt = _ReturnAttemptRecorder(transact, checkpoint, host["exact"],
            original_provider=original_message.get("return_dispatch_provider") if isinstance(original_message, dict) else None)
        if cancelled():
            return 0
        outcome = _return_provider(plan, source, sender, record_attempt, checkpointed_send)
        if outcome["kind"] == "private" and source["turn"].get("origin") == "native_loopx":
            outcome["original_message"] = original_message
    except _PriorDispatchUnknown:
        outcome = {"kind": "locator_unavailable"}
    except ChatMessagePayloadConflictError as exc:
        logging.getLogger(__name__).warning("Manager return payload conflict on %s: %s", plan["message_id"], exc.field)
        outcome = {"kind": "conflict"}
    except ReturnTransportUnavailable:
        outcome = {"kind": "verification_error" if plan["action"] == "verify" else "sender_unavailable"}
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        outcome = {"kind": "verification_error" if plan["action"] == "verify" else "error",
                   "blocker": exc.reason if isinstance(exc, ReturnResolutionBlocked) else None}
    settled = transact("settle", outcome=outcome, message_id=plan["message_id"])
    _refresh_return_session(store, source["route"]["session_id"])
    if settled.get("observe_verified"):
        from ...usage_ping import observe_verified_return
        observe_verified_return()
    return settled["processed"]


def _belongs_to_chat_host(root, store, path):
    from ...control_plane.collaboration.source_chat_observation import is_source_chat_host

    route_path = _root(root) / "roundtrips" / (path.parent.name + ".json")
    try:
        route = _read(route_path) if route_path.exists() else {}
        return route.get("kind") != "peer" and is_source_chat_host(root, route, store)
    except (OSError, ValueError, TypeError):
        logging.getLogger(__name__).warning("Manager return source provenance unavailable")
        return False


def _delivery_fingerprint(path: Path) -> tuple[int, ...] | None:
    try:
        return file_change_fingerprint(path)
    except OSError:
        return None


class _TerminalReturnScanCache:
    """Retain verified terminal fingerprints and the hosted scan position between ticks."""

    def __init__(self, position_path: Path | None = None) -> None:
        self._terminal: dict[tuple[bool, Path], tuple[int, ...]] = {}
        self._position_path = position_path
        self.after_request_id: str | None = None
        if position_path is not None:
            try:
                with position_path.open("rb") as stream:
                    saved = stream.read(66).decode("ascii").removesuffix("\n")
                if BARE_SHA256_PATTERN.fullmatch(saved):
                    self.after_request_id = saved
            except (OSError, UnicodeError):
                pass  # The scan can start from the beginning without a scheduling hint.

    def advance(self, request_id: str) -> None:
        self.after_request_id = request_id
        if self._position_path is not None:
            try:
                write_bytes_atomic(self._position_path, (request_id + "\n").encode("ascii"),
                                   directory_mode=0o700, fsync_directory=True, replace_retry_seconds=0.5)
            except OSError:
                logging.getLogger(__name__).warning("Manager return scan position unavailable")

    def matches(self, key: tuple[bool, Path], fp: tuple[int, ...]) -> bool:
        return self._terminal.get(key) == fp

    def remember(self, key: tuple[bool, Path], fp: tuple[int, ...]) -> None:
        self._terminal[key] = fp

    def drop(self, key: tuple[bool, Path]) -> None:
        self._terminal.pop(key, None)

    def prune(self, exact: bool, seen: set[tuple[bool, Path]]) -> None:
        stale = [key for key in self._terminal if key[0] == exact and key not in seen]
        for key in stale:
            del self._terminal[key]


def _scan_batch(host, batch, scan_cache):
    root, scan_at, exact = (host[key] for key in ("root", "scan_at", "exact"))
    candidates = [{"request_id": path.parent.name, "result_key": path.stem} for path, _, _ in batch]
    selected = effect_runtime_result("manager.return_delivery.transact", {
        "schema_version": RETURN_DELIVERY_TRANSACTION, "phase": "scan",
        "runtime_root": str(root), "now": scan_at.isoformat(), "exact": exact,
        "candidates": candidates,
    })
    if not isinstance(selected, dict) or selected.get("schema_version") != RETURN_DELIVERY_TRANSACTION:
        raise RuntimeError("return delivery scan result shape mismatch")
    if selected.get("unavailable_count"):
        logging.getLogger(__name__).warning("Unreadable manager return receipt")
    ready = {(row["request_id"], row["result_key"]) for row in selected["candidates"]}
    if scan_cache is not None:
        terminal = {(row["request_id"], row["result_key"]) for row in (selected.get("terminal_candidates") or ())}
        for path, delivery_path, before_fp in batch:
            if (path.parent.name, path.stem) in terminal and before_fp is not None:
                if _delivery_fingerprint(delivery_path) == before_fp:
                    scan_cache.remember((exact, path), before_fp)
    return [path for path, _, _ in batch if (path.parent.name, path.stem) in ready]


def _pending_return_paths(host, paths, *, scan_cache=None):
    exact, cancelled = host["exact"], host["cancelled"]
    if scan_cache is None:
        paths_iter = iter(paths)
        while not cancelled() and (batch := list(islice(paths_iter, 128))):
            yield from _scan_batch(host, [(path, path, None) for path in batch], None)
        return
    seen_keys: set[tuple[bool, Path]] = set()
    batch: list[tuple[Path, Path, tuple[int, ...] | None]] = []
    for path in paths:
        if cancelled():
            return
        key = (exact, path)
        seen_keys.add(key)
        delivery_path = path.with_name(path.stem + ".delivery.json")
        before_fp = _delivery_fingerprint(delivery_path)
        if before_fp is not None and scan_cache.matches(key, before_fp):
            continue
        scan_cache.drop(key)
        batch.append((path, delivery_path, before_fp))
        if len(batch) == 128:
            yield from _scan_batch(host, batch, scan_cache)
            batch = []
    if batch and not cancelled():
        yield from _scan_batch(host, batch, scan_cache)
    if not cancelled():
        scan_cache.prune(exact, seen_keys)


@effect_runtime_request_scope()
def drain(root, registry, store, external_sender, *, now=None, cancelled=lambda: False, progress=lambda: None, scan_cache=None):
    """Run the typed return transaction with the existing Chat/provider adapters."""
    if cancelled():
        return 0

    # Derive source paths and the typed transaction's root from one directory.
    root = root.resolve()

    def clock() -> datetime:
        return datetime.now(timezone.utc) if now is None else now

    # Keep one eligibility instant for the scan. The per-return transaction
    # observes its own time after acquiring the route and source guards.
    scan_at = clock()
    # An unreadable registry cannot authorize legacy delivery. Let the hosted
    # worker retry the scan without advancing any of its receipts.
    exact = load_project_registry(registry).get("profile_id") == SOURCE_SESSION_PROFILE_ID
    processed = 0
    host = {
        "root": root, "registry": registry, "store": store,
        "scan_at": scan_at, "clock": clock, "exact": exact, "cancelled": cancelled,
    }
    paths = iter_result_paths(
        _root(root) / "replies",
        after_request_id=scan_cache.after_request_id if scan_cache is not None else None,
    )
    for path in _pending_return_paths(host, paths, scan_cache=scan_cache):
        progress()
        if cancelled():
            break
        if not _belongs_to_chat_host(root, store, path):
            continue
        lock_path = (_root(root) / "return-effect-locks" / path.parent.name / path.stem
                     if exact else path.with_suffix(".lock"))
        try:
            with exclusive_file_lock(lock_path, **({"policy": LockAcquisitionPolicy.SINGLE_FLIGHT,
                                     "operation": "manager_return_delivery"} if exact else {})), ExitStack() as effects:
                frozen_route = _read(_root(root) / "roundtrips" / (path.parent.name + ".json"))
                _hold_return_source_fence(root, frozen_route, effects)
                processed += _deliver_return(host, path, external_sender, frozen_route)
        except LockAcquireTimeoutError:
            continue
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            logging.getLogger(__name__).warning("Manager return transaction unavailable")
        if processed >= 20:
            if scan_cache is not None:
                scan_cache.advance(path.parent.name)
            break
    return processed


def recover_source_chat_provenance(root, registry, store, *, cancelled=lambda: False):
    """Backfill legacy addresses from this host's committed, authorized sources.

    Run once on host startup, including for already delivered returns. Never
    scan other Chat roots or rewrite a pinned source, grant, result or receipt.
    """
    from ...control_plane.collaboration.source_chat_observation import observe_source_chat

    if store.root.parent.resolve() == root.resolve():
        return 0  # Co-located legacy routes already have the right address.
    recovered = 0
    for path in sorted((_root(root) / "roundtrips").glob("*.json")):
        if cancelled():
            break
        try:
            route = _read(path)
            if route.get("kind") == "peer" or "source_chat_runtime_root" in route:
                continue
            if path.stem != route.get("request_id"):
                continue
            # Reject other hosts before taking a Goal lifetime lock or loading
            # its registry. This is one startup pass.
            session, turn = observe_source_chat(store.root.parent, route)
            with collaboration_goal_scope(
                registry, goal_id=route["goal_id"], agents=(route["agent_id"],),
                caller_goal_ref=route.get("goal_ref"), require_active=True,
            ) as scope:
                row = _entry(root, scope.goal_id, route["agent_id"], route["request_id"], scope=scope, include_peer=False)
                if any(route.get(key) != row.get(key) for key in
                       ("request_id", "goal_id", "agent_id", "source_id", "goal_ref")):
                    continue
                grant = (target_authority(root, session=session, turn=turn,
                                          target={"goal_id": row["goal_id"], "agent_id": row["agent_id"]})
                         if scope.exact else authority(root, registry, session, turn))
                if {"goal_id": row["goal_id"], "agent_id": row["agent_id"]} not in grant["targets"]:
                    continue
                decide_collaboration_lifecycle(
                    scope, operation="original_return_admit", record=row, route=route,
                    initial_delivery=original_delivery_facts(row, route, turn,
                                                               source_id=grant.get("source_id")),
                )
                if cancelled():
                    break
                register(root, row, session, turn, scope=scope, source_store=store)
                recovered += 1
        except (OSError, ValueError, KeyError, TypeError, EffectRuntimeRejected):
            # Unrelated unavailable/revoked sources cannot starve valid ones.
            # Preserve their records; peer admission still reports recovery.
            continue
    return recovered


class ReturnService:
    """Cheap local receipt pump hosted by the existing Chat server."""

    def __init__(self, root, registry, store, external_sender):
        self.args = (root, registry, store, external_sender)
        self.stop = threading.Event()
        scope = _hash([str(root.resolve()), str(registry.resolve())])
        position = windows_extended_path(store.root / "manager-return-scan" / (scope + ".txt"))
        self._scan_cache = _TerminalReturnScanCache(position)
        self._execution_pump = None
        self._return_worker = HostedWorker(target=self.run, stop=self.stop,
                                          name="loopx-manager-returns", retry_seconds=3)
        self._execution_worker = HostedWorker(target=self.run_executions, stop=self.stop,
                                             name="loopx-manager-executions", retry_seconds=3)
        self.thread = self._return_worker.thread
        self.execution_thread = self._execution_worker.thread

    def start(self) -> None:
        self._return_worker.start()
        self._execution_worker.start()
        self.thread = self._return_worker.thread
        self.execution_thread = self._execution_worker.thread

    def run(self):
        try:
            recover_source_chat_provenance(*self.args[:3], cancelled=self.stop.is_set)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            logging.getLogger(__name__).warning("Source Chat provenance recovery unavailable")
        self._return_worker.repeat(
            self._return_step, interval_seconds=3,
            on_error=lambda: logging.getLogger(__name__).warning(
                "Manager return receipts unavailable; retrying"),
        )

    def _return_step(self) -> None:
        drain(
            *self.args,
            cancelled=self.stop.is_set,
            progress=self._return_worker.checkpoint,
            scan_cache=self._scan_cache,
        )

    def run_executions(self) -> None:
        # Native previews may wait on a subprocess. Keep result publication
        # independent, using the same server lifetime and one serial probe.
        from .execution import QueuedSourcePump
        if self._execution_pump is None:
            self._execution_pump = QueuedSourcePump(*self.args[:3])
        execution_pump = self._execution_pump

        def step() -> None:
            execution_pump.tick(cancelled=self.stop.is_set)

        self._execution_worker.repeat(step, interval_seconds=3,
            on_error=lambda: logging.getLogger(__name__).warning(
                "Queued source execution unavailable; retrying"))

    def close(self) -> None:
        self.stop.set()
        self._return_worker.close(timeout=1.5)
        self._execution_worker.close(timeout=1.5)
