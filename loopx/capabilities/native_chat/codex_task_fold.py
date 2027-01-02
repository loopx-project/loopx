"""Bounded Codex Task history replacement at the admitted native launch boundary."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import time

from ...chat.agent import CodexChatAgentError, CodexChatAgentSession
from ...control_plane.turn_driver.todo_unit_settlement import NativeFoldRequest
from ...hosts.codex_app_server import require_task_allowance, turn_items

TaskCompleted = Callable[[str, Mapping[str, object] | None], None]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tail(session: CodexChatAgentSession, deadline: float) -> list[str]:
    # thread/revert can only discard a suffix. Read the last turn and its
    # predecessor, never the unbounded transcript of a long-running task.
    page = session._request("thread/turns/list", {
        "threadId": session.thread_id, "sortDirection": "desc", "itemsView": "summary", "limit": 2,
    }, deadline=deadline)
    rows = page.get("data")
    if not isinstance(rows, list) or len(rows) > 2 or (len(rows) < 2 and page.get("nextCursor")):
        raise session._runtime_error("Cannot establish the native history boundary.")
    ids: list[str] = []
    for row in rows:
        uid = row.get("id") if isinstance(row, dict) else None
        if not isinstance(uid, str) or not uid or uid in ids or row.get("status") != "completed":
            raise session._runtime_error("Native history is not quiescent.")
        ids.append(uid)
    return ids


def _single_task_input(session: CodexChatAgentSession, turn: str, deadline: float, expected: object) -> bool:
    # Steering adds user input in the same turn. Never drop it, even at the tip.
    inputs: list[object] = []
    for row in turn_items(session, turn, deadline):
        item = row.get("item")
        if row.get("turnId") != turn or not isinstance(item, dict) or not item.get("type"):
            return False
        if item["type"] == "userMessage":
            inputs.append(item.get("content"))
    if len(inputs) != 1 or not isinstance(inputs[0], list) or len(inputs[0]) != 1:
        return False
    part = inputs[0][0]
    return (isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
            and _digest(part["text"]) == expected)


def _replace_tail(session: CodexChatAgentSession, bounds: Mapping[str, object]) -> bool:
    thread = session.thread_id
    turn = bounds.get("before_turn_id")
    if (not thread or not isinstance(turn, str) or not turn or session._launch_guard is None
            or session.current_turn_id or _digest(thread) != bounds.get("native_session_sha256")):
        return False
    deadline = time.monotonic() + min(5.0, session.response_timeout_sec or 5.0)
    try:
        prior = _tail(session, deadline)
        if (prior[:1] != [turn] or session._background_terminals(deadline)
                or not _single_task_input(session, turn, deadline, bounds.get("native_input_sha256"))
                or _tail(session, deadline) != prior or session.thread_id != thread):
            return False
    except (CodexChatAgentError, OSError):
        return False

    # A rejected task must not remove history for a replacement it cannot deliver.
    if getattr(session, "_managed_goal_read_default", False):
        require_task_allowance(session)

    # Use the same current Goal, lease and session guard as turn/start. A
    # rejected launch must propagate. An absent RPC ack is not proof of failure.
    try:
        result = session._request(
            "thread/revert", {"threadId": thread, "beforeTurnId": turn},
            write_guard=session._launch_guard,
        )
    except (CodexChatAgentError, OSError):
        result = None
    after = _tail(session, time.monotonic() + min(5.0, session.response_timeout_sec or 5.0))
    if session.thread_id == thread and after == prior:
        return False
    retained = result.get("thread") if result is not None else None
    if (session.thread_id != thread or after[:1] != prior[1:]
            or (result is not None and (not isinstance(retained, dict) or retained.get("id") != thread))):
        raise session._runtime_error("Native fold result is ambiguous. Reconcile the original thread before continuing.")
    session._primed_turn_prompt_mode = None
    return True


def prepare_codex_task_fold(
    session: CodexChatAgentSession, request: NativeFoldRequest, prompt: str,
) -> tuple[str, TaskCompleted]:
    """Deliver the receipt only on verified replacement and observe the next actual turn/start."""
    fold = request.fold
    if (fold.get("operator") == "FoldToReceipt" and fold.get("status") == "committed"
            and fold.get("history_erasure_mode") == "in_session_surface_replace"):
        bounds, replacement = fold.get("reclaim_bounds"), fold.get("replacement_text")
        if (isinstance(bounds, Mapping) and isinstance(replacement, str) and replacement.strip()
                and _replace_tail(session, bounds)):
            request.record_projection({**fold, "reverted_before_turn_id": bounds["before_turn_id"]})
            prompt = replacement + "\n\n" + prompt
        else:
            request.record_projection({
                **fold, "operator": "KeepRaw", "status": "fallback_keep_raw",
                "fallback_reason": "host_revert_failed" if bounds else "missing_source_ref",
                "preserves_raw_state": True,
                "history_erasure_mode": "retain_native_keep_raw", "replacement_text": None,
                "bytes_saved": 0, "net_savings_tokens": None, "reclaim_bounds": None,
            })

    thread = session.thread_id

    def completed(turn: str, usage: Mapping[str, object] | None) -> None:
        if not (thread and session.thread_id == thread and turn and turn == session.current_turn_id):
            return
        proof: dict[str, object] = {
            "before_turn_id": turn,
            "native_session_sha256": _digest(thread),
            "native_input_sha256": _digest(prompt),
        }
        # The last request occupies the window. The sum over a session does not.
        last = usage.get("last") if usage else None
        if usage and isinstance(last, Mapping):
            proof.update(context_tokens=last.get("totalTokens"), context_window=usage.get("modelContextWindow"))
        request.record_anchor(proof)

    return prompt, completed
