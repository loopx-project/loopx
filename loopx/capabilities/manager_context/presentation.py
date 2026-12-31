"""Owner-local collaboration readback in the conversation that delegated it."""

from collections import OrderedDict
from functools import lru_cache
from importlib import import_module
from pathlib import Path
from stat import S_ISREG
import sys
from threading import Lock
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "_read": ("loopx.capabilities.manager_context", "_read"),
    "_root": ("loopx.capabilities.manager_context", "_root"),
    "_entry": ("loopx.capabilities.manager_context.tracking", "_entry"),
    "_receipt": ("loopx.capabilities.manager_context.tracking", "_receipt"),
    "original_delivery_facts": (
        "loopx.control_plane.collaboration.source_chat_observation",
        "original_delivery_facts",
    ),
    "is_source_chat_host": (
        "loopx.control_plane.collaboration.source_chat_observation",
        "is_source_chat_host",
    ),
    "redact_local_paths": ("loopx.chat", "redact_local_paths"),
    "conversation_scope": ("loopx.control_plane.collaboration", "conversation_scope"),
    "collaboration_goal_scope": (
        "loopx.control_plane.collaboration.goal_instance_scope",
        "collaboration_goal_scope",
    ),
    "decide_collaboration_lifecycle": (
        "loopx.control_plane.collaboration.goal_instance_scope",
        "decide_collaboration_lifecycle",
    ),
    "request_receipt_snapshot": (
        "loopx.control_plane.collaboration.inbox",
        "request_receipt_snapshot",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

_TERMINAL_STATUSES = frozenset({"completed", "interrupted", "timed_out", "failed"})
_PLAIN_TURN_CACHE_MAX = 16384
_PLAIN_TURN_LOCK = Lock()
_PLAIN_TURN_FINGERPRINTS: OrderedDict[Path, tuple[int, int, int, int, int]] = OrderedDict()


def _plain_revision(path: Path):
    st = path.lstat()
    if not S_ISREG(st.st_mode):
        raise ValueError("not a regular Turn file")
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size


def _collaboration_turns(store, session_id: str, ids: list[str]):
    turns, revisions, missing = {}, {}, []
    path_for = getattr(store, "_turn_path", None)
    for tid in ids:
        if sys.platform != "win32" and callable(path_for):
            try:
                path = path_for(session_id, tid)
                if isinstance(path, Path):
                    fp = _plain_revision(path)
                    with _PLAIN_TURN_LOCK:
                        if _PLAIN_TURN_FINGERPRINTS.get(path) == fp:
                            _PLAIN_TURN_FINGERPRINTS.move_to_end(path)
                            turns[tid] = {"response": {}}
                            continue
                    revisions[tid] = path, fp
            except (OSError, ValueError):
                pass
        missing.append(tid)
    if missing:
        batch = getattr(store, "collaboration_turns", None)
        turns.update(batch(session_id, missing) if callable(batch) else {
            tid: store.load_turn(session_id, tid) or {} for tid in missing
        })
    for tid, (path, fp) in revisions.items():
        turn = turns[tid]
        response = turn.get("response")
        if (turn.get("status") in _TERMINAL_STATUSES and isinstance(response, dict)
                and response.get("context_handoff_receipts") is None
                and not response.get("context_handoff_receipt")):
            try:
                if _plain_revision(path) == fp:
                    with _PLAIN_TURN_LOCK:
                        _PLAIN_TURN_FINGERPRINTS[path] = fp
                        _PLAIN_TURN_FINGERPRINTS.move_to_end(path)
                        while len(_PLAIN_TURN_FINGERPRINTS) > _PLAIN_TURN_CACHE_MAX:
                            _PLAIN_TURN_FINGERPRINTS.popitem(last=False)
            except (OSError, ValueError):
                pass
    return turns


@lru_cache(maxsize=4)
def _route_discovery(directory: Path):
    from ..native_chat.file_discovery import FileChatDiscovery

    return FileChatDiscovery()


def _recovery_paths(root, session_id, missing_clients, read):
    """Cache only locator fields. Always reopen candidates for the source and receipt checks."""
    if not missing_clients:
        return
    directory = _resolve("_root")(root) / "roundtrips"

    def read_hint(path):
        try:
            return read(path)
        except (OSError, ValueError, TypeError):
            return {}

    def locate(_path, route):
        if not route:
            return None  # Retry transient failures even if the fingerprint stays unchanged.
        sid, client = route.get("session_id"), route.get("client_turn_id")
        if not isinstance(sid, str) or (client is not None and not isinstance(client, str)):
            return {}
        return {"session_id": sid, "client_turn_id": client}

    for path, hint, _ in _route_discovery(directory).rows_with_fingerprints(
        directory, sorted(directory.glob("*.json"))[:2000],
        read=read_hint, project=locate, copy_cached=False,
    ):
        if hint and hint["session_id"] == session_id and hint["client_turn_id"] in missing_clients:
            yield path


def project_collaboration(
    store, root, session_id, messages, *, registry, context_messages=None
):
    scope_fn = _resolve("conversation_scope")
    session = store.load_session(session_id)
    if not session or not scope_fn(session)["private_conversation"]:
        return messages
    # Prefer the saved answer; when it was lost, keep the commitment on the
    # original user message. Never append a synthetic answer or mutate Chat.
    carriers = {}
    for message in messages if context_messages is None else context_messages:
        tid = message.get("turn_id")
        if not tid or message.get("origin") == "manager_followup":
            continue
        if message.get("role") in {"agent", "assistant"} or tid not in carriers:
            carriers[tid] = message.get("message_id")
    visible_ids = {message.get("message_id") for message in messages}
    if context_messages is not None:
        # A returned result may be on a later page than its commitment. Read
        # that original carrier for revision labels, without rendering it twice.
        returned_turns = {
            message.get("turn_id")
            for message in messages
            if isinstance(message.get("return_delivery"), dict)
        }
        messages = [
            message
            for message in context_messages
            if message.get("turn_id") in returned_turns
            and carriers.get(message.get("turn_id")) == message.get("message_id")
            and message.get("message_id") not in visible_ids
        ] + messages
    ids = dict.fromkeys(tid for message in messages if (tid := message.get("turn_id"))
                        and carriers.get(tid) == message.get("message_id"))
    turns = _collaboration_turns(store, session_id, list(ids))
    # A private managed Session also carries scheduler Turns. Use the
    # original ingress scope before looking for a lost delegation across
    # other Sessions. Preserve the historical fallback for missing origins.
    private_origins = {}
    missing_clients = set()
    for turn in turns.values():
        if turn.get("response") is not None:
            continue
        origin = turn.get("origin")
        if session.get("managed_agent_id") and isinstance(origin, str) and origin:
            if origin not in private_origins:
                private_origins[origin] = scope_fn(session, origin=origin)["private_conversation"]
            if not private_origins[origin]:
                continue
        missing_clients.add(turn.get("client_turn_id"))
    recovered = {}
    # Existing route records contain only delivery identity. The original
    # request is read below only after matching this owner-private conversation.
    # Keep the same bounded historical discovery as the existing Inbox readback.
    read_fn = _resolve("_read")
    is_source_host = _resolve("is_source_chat_host")
    for path in _recovery_paths(root, session_id, missing_clients, read_fn):
        try:
            route = read_fn(path)
            client = route.get("client_turn_id")
            if (
                route.get("session_id") != session_id
                or client not in missing_clients
                or not is_source_host(root, route, store)
            ):
                continue
            request_id = route.get("request_id")
            if not isinstance(request_id, str):
                continue
            candidates = recovered.setdefault(client, {})
            # A duplicate route cannot establish this request's lost answer.
            # Other recipients of the same Turn remain independently readable.
            candidates[request_id] = route if request_id not in candidates else None
        except (OSError, ValueError, TypeError):
            continue
    result = []
    delivery_fields = {}
    returned = {
        (message.get("turn_id"), message.get("message_id"))
        for message in messages
        if message.get("origin") == "manager_followup" and isinstance(message.get("return_delivery"), dict)
    }
    for message in messages:
        tid = message.get("turn_id")
        if not tid or carriers.get(tid) != message.get("message_id"):
            result.append(message)
            continue
        turn = turns[tid]
        response = turn.get("response") or {}
        receipts = response.get("context_handoff_receipts")
        if receipts is None:
            receipt = response.get("context_handoff_receipt")
            receipts = (
                [receipt] if receipt else [
                    route for route in recovered.get(turn.get("client_turn_id"), {}).values()
                    if route is not None
                ]
            )
        collaborations = []
        for receipt in receipts if isinstance(receipts, list) else []:
            try:
                projected = _project_receipt(
                    store,
                    root,
                    registry,
                    session_id,
                    tid,
                    turn,
                    receipt,
                    delivery_fields,
                    returned if message.get("message_id") not in visible_ids else (),
                )
                if projected is not None:
                    collaborations.append(projected)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        result.append(
            {
                **message,
                **({"collaborations": collaborations} if collaborations else {}),
                **(
                    {"collaboration": collaborations[0]}
                    if len(collaborations) == 1
                    else {}
                ),
            }
        )
    return [
        {
            **message,
            "return_delivery": {
                **message["return_delivery"],
                **delivery_fields[message["message_id"]],
            },
        }
        if message.get("message_id") in delivery_fields
        and isinstance(message.get("return_delivery"), dict)
        else message
        for message in result
        if message.get("message_id") in visible_ids
    ]


def _project_receipt(
    store, root, registry, session_id, tid, turn, receipt, delivery_fields, returned
):
    # History belongs to the committed request's exact Goal instance, including
    # after the alias is recreated. Reuse the typed history decision;
    # a current alias alone must never redirect this read.
    with _resolve("collaboration_goal_scope")(
        registry,
        goal_id=receipt["goal_id"],
        agents=(),
        caller_goal_ref=receipt.get("goal_ref"),
    ) as scope:
        row = _resolve("_entry")(
            root,
            receipt["goal_id"],
            receipt["agent_id"],
            receipt["request_id"],
            scope=scope,
        )
        route = _resolve("_read")(_resolve("_root")(root) / "roundtrips" / (row["request_id"] + ".json"))
        if not _resolve("is_source_chat_host")(root, route, store):
            return None
        lifetime = _resolve("decide_collaboration_lifecycle")(
            scope,
            operation="original_request_inspect",
            record=row,
            route=route,
            initial_delivery=_resolve("original_delivery_facts")(
                row, route, turn, source_id=row["source_id"]
            ),
        )
    if (
        route.get("session_id") != session_id
        or route.get("client_turn_id") != turn.get("client_turn_id")
        or route.get("goal_ref") != row.get("goal_ref")
        or receipt.get("goal_ref") != row.get("goal_ref")
        or not row.get("brief")
    ):
        return None
    receipt_fn = _resolve("_receipt")
    decision, error = receipt_fn(root, "decisions", row)
    read, read_error = receipt_fn(root, "reads", row)
    redact_fn = _resolve("redact_local_paths")

    # Only display data is redacted. The receiver's immutable original
    # context is retained in the owner-private store.
    def safe(value):
        if isinstance(value, str):
            return redact_fn(value)
        if isinstance(value, list):
            return [safe(item) for item in value]
        if isinstance(value, dict):
            return {key: safe(item) for key, item in value.items()}
        return value

    from .roundtrip import _return_message_id
    controlled, returns = _resolve("request_receipt_snapshot")(root, row)
    collaboration = {
        "schema_version": "collaboration_request_readback_v0",
        "request_id": row["request_id"],
        "agent_id": row["agent_id"],
        "goal_id": row["goal_id"],
        "brief": safe(row["brief"]),
        "read_status": "unavailable"
        if read_error
        else "supplied"
        if read
        else "pending",
        "decision": "unavailable" if error else decision.get("decision", "pending"),
        "decision_reason": safe(decision.get("reason", "")) if not error else "",
        "returns": returns,
    }
    if scope.exact:
        collaboration["control_route"] = {
            "available": lifetime.get("mode") == "current_instance",
            "goal_id": row["goal_id"],
            "goal_instance_id": row["goal_ref"]["goal_instance_id"],
            "agent_id": row["agent_id"],
            "request_id": row["request_id"],
            "session_id": session_id,
            "turn_id": tid,
        }
    # Delivery closes one message, not necessarily the request. Expose only
    # the validated latest result's marker, never its private work details.
    if controlled["kind"] == "awaiting_conclusion" and controlled.get("remaining_work"):
        for reply in collaboration["returns"]:
            if reply.get("result_key", reply["phase"]) == controlled.get("latest_result_key"):
                reply["has_remaining_work"] = True
    if "request_control" in row:
        current = controlled.get("readback")
        collaboration["request_control"] = safe(controlled.get("request_control_view"))
        collaboration["receipt_warnings"] = controlled["warnings"]
        if current is not None:
            collaboration.update(
                brief=safe(current["brief"]),
                request_revision=current["request_revision"],
                read_status=current["card_read_status"],
                decision=current["card_decision"],
                decision_reason=safe(current["decision"]["reason"] or ""),
            )
        else:
            collaboration.update(
                read_status="unavailable", decision="unavailable", decision_reason=""
            )
        revisions = controlled.get("result_revisions")
        for reply in collaboration["returns"]:
            key = reply.get("result_key", reply["phase"])
            revision = next(
                (
                    value["request_revision"]
                    for value in revisions or []
                    if value["result_key"] == key
                ),
                None,
            )
            reply["request_revision"] = revision
            delivery_fields[_return_message_id(row["request_id"], key)] = {"request_revision": revision}
    if returned:
        # The original card fell off this page. Relay its status on just one
        # verified reply without relaying the route, work details or controls.
        for reply in reversed(returns):
            mid = _return_message_id(row["request_id"], reply.get("result_key", reply["phase"]))
            if (tid, mid) not in returned:
                continue
            summary = {k: collaboration[k] for k in (
                "schema_version", "goal_id", "request_id", "agent_id", "request_revision",
                "decision", "read_status", "returns",
            ) if k in collaboration}
            summary["brief"] = {"purpose": collaboration["brief"].get("purpose", "")}
            control = collaboration.get("request_control")
            if isinstance(control, dict):
                summary["request_control"] = {k: control.get(k) for k in ("request_id", "revision", "control_state")}
            delivery_fields.setdefault(mid, {})["collaboration"] = summary
            break
    return collaboration
