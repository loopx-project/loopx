"""Stateless paging of one original Chat transcript; no storage or execution owner."""
from __future__ import annotations

import base64
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import re
from threading import Lock

from ...control_plane.content_digest import BARE_SHA256_PATTERN

MAX_KNOWN_HISTORY_MESSAGES = 50_000
_SNAPSHOT_DIGEST_CACHE_MAX = 64
_SNAPSHOT_DIGEST_LOCK = Lock()
_SNAPSHOT_DIGEST_CACHE: OrderedDict[tuple[str, str | None, bytes, bytes, int], str] = OrderedDict()


@dataclass(frozen=True)
class ManagerTail:
    digest: str
    binding_revision: int | None = None

    def publish(self, payload, session, bindings, *, recheck=None) -> bool:
        """Finish the read against the same private grant, after page projection."""
        if self.binding_revision is not None:
            rendered = payload.get("session")
            if not isinstance(rendered, dict) or not self._current(rendered, session, bindings, recheck):
                return False
        payload["manager_tail"] = self.digest
        return True

    def _current(self, rendered, session, bindings, recheck) -> bool:
        try:
            # Manager open already fences the fresh session and rechecks the
            # grant. Also reject a deselect/reselect during this history read.
            current = (recheck or bindings.app_steward_session)()
            identity = ("session_id", "channel_id", "goal_id", "managed_agent_id")
            if not current or current.get("steward_context") != session.get("steward_context"):
                return False
            for row in (rendered, current):
                if row.get("status") == "closed" or any(row.get(k) != session.get(k) for k in identity):
                    return False
            return bindings.read()["revision"] == self.binding_revision
        except (KeyError, OSError, RuntimeError, TypeError, ValueError):
            return False


class StewardPageChanged(ValueError):
    """The first page no longer matches the selected conversation."""


def open_steward_page(controller, render, result, selected, recheck):
    """Opt-in first page, using the same projection and publication fence as GET."""
    from .roundtrip import parse_chat_history_selection, prepare_chat_history_session

    store = controller.store
    sid = selected["session_id"]
    bindings = controller.project_contexts.conversation_bindings
    selection = parse_chat_history_selection({"message_limit": ["30"], "message_order": ["tail"]})
    session = prepare_chat_history_session(store, sid, selection, recover_turn=controller.recover_exited_turn)
    marker = manager_tail_marker(store, sid, session, selection, bindings=bindings)
    if not marker or marker.binding_revision is None or session.get("steward_context") != selected.get("steward_context"):
        raise StewardPageChanged()
    page = render(sid, session, selection, bindings)
    if not marker.publish(page, selected, bindings, recheck=recheck):
        raise StewardPageChanged()
    result["history"] = page


def manager_tail_marker(store, session_id, session, selection, *, bindings=None) -> ManagerTail | None:
    """Invalidate an open manager tail without reading its messages. Never a history proof."""
    from ...chat.manager import MANAGER_AGENT_GOAL_ID, MANAGER_CHANNEL_ID

    if (session.get("goal_id") != MANAGER_AGENT_GOAL_ID or session.get("session_id") != session_id
            or session.get("managed_agent_id") is not None or session.get("status") == "closed"
            or selection["message_order"] != "tail" or selection["message_cursor"] is not None
            or selection["turn_id"] is not None or selection["report_message_id"] is not None):
        return None
    # Observe before rendering. An append racing this read can cause an extra refresh,
    # but the prior page can never acknowledge a revision newer than its messages.
    public = store.public_session(session)
    basis = [session_id, selection["message_limit"], public["transcript_revision"],
             public["active_turn_id"], public["status"], public["updated_at"]]
    revision = None
    if session.get("channel_id") != MANAGER_CHANNEL_ID:
        revision = _selected_steward_revision(session, bindings)
        if revision is None:
            return None
        basis.extend([revision, session["steward_context"]["binding_id"], session["channel_id"]])
    return ManagerTail(hashlib.sha256(json.dumps(basis, separators=(",", ":")).encode()).hexdigest(), revision)


def _selected_steward_revision(session, bindings) -> int | None:
    saved = session.get("steward_context")
    if (not bindings or not session.get("channel_id") or not isinstance(saved, dict) or saved.get("audience") != "bound_owner"
            or saved.get("topic_ref") or not saved.get("binding_id")):
        return None
    try:
        state = bindings.read()
        if state.get("app_steward_binding_id") != saved["binding_id"]:
            return None
        revision = state["revision"]
        return revision if type(revision) is int else None
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        # An unavailable source cannot opt into passive updates. Preserve the
        # normal explicit history read without exposing provider diagnostics.
        return None


def select_client_turn(query, *, store, session_id):
    """Resolve a lost POST acknowledgement within one Session before any recovery or paging."""
    clients = query["client_turn_id"]
    if (store is None or not session_id or set(query) - {"client_turn_id", "message_limit", "message_order"}
            or "message_limit" not in query or len(clients) != 1 or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}", clients[0])):
        raise ValueError("invalid client Turn selection")
    turn = store.turn_for_client(session_id, clients[0])
    if (not turn or turn.get("session_id") != session_id or turn.get("client_turn_id") != clients[0]
            or not isinstance(turn.get("turn_id"), str) or not turn["turn_id"]):
        raise ValueError("original Turn is unavailable from this Session")
    return {**{k: v for k, v in query.items() if k != "client_turn_id"}, "turn_id": [turn["turn_id"]]}


def _snapshot_prefix_digest(
    session_id: str, turn_id: str | None, messages: list[dict[str, object]], total: int,
) -> str:
    journal_sha256 = getattr(messages, "journal_sha256", None)
    markers_sha256 = getattr(messages, "markers_sha256", b"")
    cache_key: tuple[str, str | None, bytes, bytes, int] | None = None
    if isinstance(journal_sha256, bytes) and isinstance(markers_sha256, bytes):
        cache_key = (session_id, turn_id, journal_sha256, markers_sha256, total)
        with _SNAPSHOT_DIGEST_LOCK:
            cached = _SNAPSHOT_DIGEST_CACHE.get(cache_key)
            if cached is not None:
                _SNAPSHOT_DIGEST_CACHE.move_to_end(cache_key)
                return cached
    digest = hashlib.sha256(json.dumps(messages[:total], sort_keys=True,
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    if cache_key is not None:
        with _SNAPSHOT_DIGEST_LOCK:
            _SNAPSHOT_DIGEST_CACHE[cache_key] = digest
            _SNAPSHOT_DIGEST_CACHE.move_to_end(cache_key)
            while len(_SNAPSHOT_DIGEST_CACHE) > _SNAPSHOT_DIGEST_CACHE_MAX:
                _SNAPSHOT_DIGEST_CACHE.popitem(last=False)
    return digest


def _has_potentially_interleaved_queued_user_rows(
    messages: list[dict[str, object]],
) -> bool:
    """Fast-path check matching TS overlap detection so ordered histories skip IPC."""
    seen_user_turns: set[str] = set()
    seen_reply_turns: set[str] = set()
    open_turns = 0
    for row in messages:
        turn_id = row.get("turn_id")
        if not isinstance(turn_id, str) or not turn_id:
            continue
        role = row.get("role")
        if role == "user":
            if turn_id not in seen_user_turns:
                if open_turns > 0:
                    return True
                seen_user_turns.add(turn_id)
                if turn_id not in seen_reply_turns:
                    open_turns += 1
        elif (
            role in {"agent", "error"}
            and row.get("origin") != "manager_followup"
            and row.get("message_id") != f"settled.{turn_id}"
            and turn_id not in seen_reply_turns
        ):
            seen_reply_turns.add(turn_id)
            if turn_id in seen_user_turns:
                open_turns -= 1
    return False


def order_legacy_queued_messages(
    messages: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Delegate legacy interleaved transcript ordering to the TypeScript owner."""
    if len(messages) < 2 or not _has_potentially_interleaved_queued_user_rows(messages):
        return messages
    from ...control_plane.effect_runtime import effect_runtime_projection_result

    result = effect_runtime_projection_result(
        "chat.history.order_legacy_queued",
        {
            "rows": [
                {
                    "role": row.get("role"),
                    "turn_id": row.get("turn_id"),
                    "origin": row.get("origin"),
                    "message_id": row.get("message_id"),
                }
                for row in messages
            ]
        },
    )
    if not isinstance(result, dict):
        raise ValueError("chat history ordering result must be an object")
    if result.get("changed") is False:
        return messages
    order = result.get("order")
    if (
        result.get("changed") is not True
        or not isinstance(order, list)
        or len(order) != len(messages)
        or any(type(index) is not int or not 0 <= index < len(messages) for index in order)
        or len(set(order)) != len(messages)
    ):
        raise ValueError("chat history ordering result has invalid order")
    return [messages[index] for index in order]


def page_chat_messages(session_id: str, messages: list[dict[str, object]], *,
                 limit: int, cursor: str | None = None, turn_id: str | None = None,
                 tail: bool = False) -> dict[str, object]:
    """Page an append-ordered frozen prefix; a cursor is a read hint, not authority."""
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("message_limit must be between 1 and 200")
    total = len(messages)
    offset = max(0, total - limit) if tail else 0
    end = total if tail else min(limit, total)
    source_identity = session_id if turn_id is None else [session_id, turn_id]
    expected_digest = None
    if cursor is not None:
        try:
            if not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024:
                raise ValueError()
            decoded = json.loads(base64.b64decode(cursor + "=" * (-len(cursor) % 4),
                                                 altchars=b"-_", validate=True))
            if tail:
                if not isinstance(decoded, list) or len(decoded) != 5 or decoded[4] != "tail":
                    raise ValueError()
                source, cursor_end, total, expected_digest, _order = decoded
                if (source != source_identity or type(cursor_end) is not int or type(total) is not int
                        or not 0 < cursor_end <= total <= len(messages)
                        or not isinstance(expected_digest, str)
                        or not BARE_SHA256_PATTERN.fullmatch(expected_digest)):
                    raise ValueError()
                end = cursor_end
                offset = max(0, end - limit)
            else:
                if not isinstance(decoded, list) or len(decoded) != 4:
                    raise ValueError()
                source, offset, total, expected_digest = decoded
                if (source != source_identity or type(offset) is not int or type(total) is not int
                        or not 0 < offset < total <= len(messages)
                        or not isinstance(expected_digest, str)
                        or not BARE_SHA256_PATTERN.fullmatch(expected_digest)):
                    raise ValueError()
                end = min(offset + limit, total)
        except (ValueError, TypeError, UnicodeDecodeError) as exc:
            raise ValueError("invalid history cursor") from exc
    digest = _snapshot_prefix_digest(session_id, turn_id, messages, total)
    if expected_digest is not None and expected_digest != digest:
        raise ValueError("history cursor source changed; restart the read")
    if tail:
        prev_cursor = base64.urlsafe_b64encode(json.dumps([source_identity, offset, total, digest, "tail"],
            separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=") if offset > 0 else None
        return {"messages": messages[offset:end], "message_page": {
            "schema_version": "loopx_chat_message_page_v1", "offset": offset,
            "total": total, "snapshot_sha256": digest, "next_cursor": None,
            "prev_cursor": prev_cursor, "order": "tail",
            **({"turn_id": turn_id} if turn_id is not None else {}),
        }}
    next_cursor = base64.urlsafe_b64encode(json.dumps([source_identity, end, total, digest],
        separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=") if end < total else None
    return {"messages": messages[offset:end], "message_page": {
        "schema_version": "loopx_chat_message_page_v1", "offset": offset,
        "total": total, "snapshot_sha256": digest, "next_cursor": next_cursor,
        **({"turn_id": turn_id} if turn_id is not None else {}),
    }}
