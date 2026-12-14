"""Present native execution receipts in the original chat, including saved v0 answers."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from itertools import product
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...chat_runtime import ChatRuntimeController
    from ...chat_store import ChatSessionStore

LEGACY_FALLBACK = "本轮任务尚未完成；执行状态已保留。"
# Older execution receipts carry this public binding diagnostic only as text.
# Translate only the known literal. Arbitrary executor errors may be private.
_LEGACY_LINEAGE_ERROR = "host-bound routes require goal, agent, todo, and action-hash lineage"


def incomplete_turn_feedback(result: Mapping[str, object]) -> str:
    kind = result.get("result_kind")
    if result.get("status") == "stopped" and kind == "wait":
        return "本轮等待后续执行条件。"
    if result.get("status") == "stopped" and kind == "user_action_required":
        summary = "本轮已暂停，执行器请求协助。具体待办和负责人可在目标的任务列表中查看。"
    elif result.get("error_code") == "turn_todo_selection_deferred":
        summary = "本轮任务选择已推迟。"
    elif result.get("error_code") == "turn_lineage_missing" or (
        not result.get("error_code") and result.get("error") == _LEGACY_LINEAGE_ERROR
    ):
        summary = "本轮执行失败。无法将宿主请求绑定到目标、员工、任务和对应动作。"
    elif result.get("ok") is False:
        summary = "本轮执行失败。"
    else:
        summary = "本轮未完成。"
    effects = result.get("effects")
    facts = []
    if isinstance(effects, Mapping):
        if effects.get("host_invoked") is True:
            facts.append("已调用执行器")
        elif effects.get("host_invoked") is False:
            facts.append("未调用执行器")
        if effects.get("state_written") is True:
            facts.append("已写回任务状态")
        elif effects.get("state_written") is False:
            facts.append("未写回任务状态")
    if facts:
        summary += "本次调用" + "，".join(facts) + "。"
    journal = result.get("journal_observation")
    if isinstance(journal, Mapping) and journal.get("status") == "unavailable":
        summary += "原回合的执行日志不可用。"
    if not facts:
        summary += "无法确认执行器调用和任务写回情况。"
    return summary


# A history read must not open every Turn file. These exact generated copies
# are only a read filter. A new status needs the original row and receipt below.
_FAILURE_COPIES = frozenset(
    incomplete_turn_feedback({
        "ok": False, "effects": {"host_invoked": invoked, "state_written": written},
        "journal_observation": {"status": journal},
    })
    for invoked, written, journal in product((True, False, None), (True, False, None), ("unavailable", None))
)
_RECOVERED = "本轮进展已补写。首次写回未完成。"


def _recovered(
    turn: Mapping[str, object], store: ChatSessionStore, controller: ChatRuntimeController | None,
) -> bool:
    from .managed_progress import recovered_progress

    session_id = turn.get("session_id")
    request = turn.get("loopx_request")
    actor = request.get("actor") if isinstance(request, Mapping) else None
    if (not isinstance(actor, Mapping) or turn.get("status") != "completed"
            or not isinstance(session_id, str) or actor.get("session_id") != session_id):
        return False
    try:
        session = store.load_session(session_id)
        if not isinstance(session, Mapping) or any(session.get(field) != actor.get(key) for field, key in (
            ("session_id", "session_id"), ("goal_id", "goal_id"),
            ("managed_agent_id", "agent_id"), ("goal_instance_id", "goal_instance_id"),
        )):
            return False
        return recovered_progress(store, turn, controller=controller) is not None
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        # A missing or temporarily unavailable proof leaves the old answer visible.
        return False


def _feedback(
    turn: Mapping[str, object], text: str, *, store: ChatSessionStore | None, controller: ChatRuntimeController | None,
) -> dict[str, object]:
    response = turn.get("response")
    if (turn.get("origin") != "native_loopx" or turn.get("loopx_execution") is not True
            or not isinstance(response, Mapping) or response.get("message") != text):
        return {}
    result = response.get("native_loopx")
    if (not isinstance(result, Mapping) or result.get("schema_version") != "loopx_turn_execution_v0"
            or result.get("status") == "committed"):
        return {}
    original = incomplete_turn_feedback(result)
    if text not in (LEGACY_FALLBACK, original):
        return {}
    if store is not None and result.get("ok") is False and _recovered(turn, store, controller):
        return {"text": _RECOVERED, "progress_recovered": True}
    return {"text": original} if text == LEGACY_FALLBACK else {}


def project_native_turn_feedback(
    rows: list[dict[str, object]], session_id: str,
    load_turn: Callable[[str, str], Mapping[str, object] | None] | None = None,
    *, store: ChatSessionStore | None = None, controller: ChatRuntimeController | None = None,
) -> list[dict[str, object]]:
    projected = []
    for row in rows:
        # The marker is a view fact. Imported or archived rows cannot supply it.
        if "progress_recovered" in row:
            row = {k: v for k, v in row.items() if k != "progress_recovered"}
        turn_id, text = row.get("turn_id"), row.get("text")
        projected.append(row)
        if row.get("role") != "agent" or not isinstance(turn_id, str) or not turn_id or not isinstance(text, str):
            continue
        # A separately appended business summary can share the exact wording.
        if row.get("message_id") == f"settled.{turn_id}":
            continue
        original = row.get("message_id") == f"managed.{turn_id}.completed" and row.get("origin") is None
        if text != LEGACY_FALLBACK and not (original and text in _FAILURE_COPIES):
            continue
        if load_turn is None:
            load_turn = getattr(store, "load_turn", None)
            if not callable(load_turn):
                continue
        try:
            turn = load_turn(session_id, turn_id)
        except (OSError, ValueError):
            continue
        if not turn or turn.get("session_id") != session_id or turn.get("turn_id") != turn_id:
            continue
        update = _feedback(turn, text, store=store if original else None, controller=controller)
        if update:
            projected[-1] = {**row, **update}
    return projected


def project_native_terminal_feedback(
    event: dict[str, object], turn: Mapping[str, object], session_id: str, turn_id: str,
    *, store: ChatSessionStore, controller: ChatRuntimeController | None,
) -> dict[str, object]:
    """Present the effective message on replay, preserving the original receipt and SSE cursor."""
    payload = event.get("payload")
    response = payload.get("response") if isinstance(payload, Mapping) else None
    if (event.get("kind") != "turn.completed" or not isinstance(response, Mapping)
            or turn.get("session_id") != session_id or turn.get("turn_id") != turn_id
            or response != turn.get("response")):
        return event
    text = response.get("message")
    if not isinstance(text, str) or (text not in _FAILURE_COPIES and text != LEGACY_FALLBACK):
        return event
    update = _feedback(turn, text, store=store, controller=controller)
    if not update.get("progress_recovered"):
        return event
    return {**event, "payload": {**payload, "response": {**response, "message": update["text"]}}}
