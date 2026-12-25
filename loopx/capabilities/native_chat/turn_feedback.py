"""Present native execution receipts in the original chat, including saved v0 answers."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from itertools import product
from typing import TYPE_CHECKING

from ...hosts.errors import UNSUPPORTED_MODEL_ERROR_CODE

if TYPE_CHECKING:
    from ...chat.runtime import ChatRuntimeController
    from ...chat.store import ChatSessionStore
    from .managed_progress import ProgressReadback

_WAIT_COPY = "本轮等待后续执行条件。"
LEGACY_FALLBACK = "本轮任务尚未完成；执行状态已保留。"
# Older execution receipts carry this public binding diagnostic only as text.
# Translate only the known literal. Arbitrary executor errors may be private.
_LEGACY_LINEAGE_ERROR = "host-bound routes require goal, agent, todo, and action-hash lineage"
# A model the executor cannot serve is a typed host error. A reader sees the
# cause and the repair; the recorded effect facts stay as they were.
_UNSUPPORTED_MODEL_CAUSE = "执行器当前不支持会话所选的模型。"
_UNSUPPORTED_MODEL_NEXT_STEP = "请为该执行器换一个当前账户可用的模型，或修正它的默认模型后再继续。"


def incomplete_turn_feedback(result: Mapping[str, object]) -> str:
    kind = result.get("result_kind")
    unsupported_model = result.get("error_code") == UNSUPPORTED_MODEL_ERROR_CODE
    quota_exhausted = result.get("error_code") == "quota_exhausted"
    refused = result.get("error_code") == "input_too_large"
    if result.get("error_code") == "agent_workspace_repair":
        return "任务需要匹配的独立工作树，本轮未启动任务执行。请检查任务仓库和工作目录。"
    if result.get("status") == "interval_wait" or result.get("error_code") == "interval_wait":
        return "尚未到达自动续跑的最小运行间隔，本轮未启动执行器。"
    if result.get("status") == "stopped" and kind == "wait":
        return _WAIT_COPY
    selection = result.get("agent_selection")
    if (quota_exhausted and isinstance(selection, Mapping)
            and selection.get("todo_id") is None and result.get("receipt") is None):
        return "执行器上游额度已达限制，本轮未完成。未进入任务执行，冷却后将自动重试。"
    if result.get("status") == "stopped" and kind == "user_action_required":
        summary = "本轮已暂停，执行器请求协助。具体待办和负责人可在目标的任务列表中查看。"
    elif result.get("error_code") == "turn_todo_selection_deferred":
        summary = "本轮任务选择已推迟。"
    elif result.get("error_code") == "turn_lineage_missing" or (
        not result.get("error_code") and result.get("error") == _LEGACY_LINEAGE_ERROR
    ):
        summary = "本轮执行失败。无法将宿主请求绑定到目标、员工、任务和对应动作。"
    elif refused:
        summary = "请求超过执行器的输入上限，模型尚未启动。"
    elif quota_exhausted:
        summary = "执行器上游额度已达限制，本轮未完成。"
    elif unsupported_model:
        summary = "本轮执行失败。" + _UNSUPPORTED_MODEL_CAUSE
    elif result.get("ok") is False:
        summary = "本轮执行失败。"
    else:
        summary = "本轮未完成。"
    effects = result.get("effects")
    facts = []
    if isinstance(effects, Mapping):
        if effects.get("host_invoked") is True:
            if not refused:
                facts.append("已调用执行器")
        elif effects.get("host_invoked") is False:
            facts.append("未调用执行器")
        if effects.get("state_written") is True:
            facts.append("已写回任务状态")
        elif effects.get("state_written") is False:
            facts.append("未写回任务状态")
    if facts:
        summary += ("" if refused else "本次调用") + "，".join(facts) + "。"
    journal = result.get("journal_observation")
    if isinstance(journal, Mapping) and journal.get("status") == "unavailable":
        summary += "原回合的执行日志不可用。"
    if not facts:
        summary += "无法确认任务写回情况。" if refused else "无法确认执行器调用和任务写回情况。"
    if quota_exhausted:
        return summary + "冷却后将自动重试。"
    return summary + (_UNSUPPORTED_MODEL_NEXT_STEP if unsupported_model else "")


# A history read must not open every Turn file. These exact generated copies
# are only a read filter. A new status needs the original row and receipt below.
_FAILURE_COPIES = frozenset(
    incomplete_turn_feedback({
        "ok": False, "effects": {"host_invoked": invoked, "state_written": written},
        "journal_observation": {"status": journal},
    })
    for invoked, written, journal in product((True, False, None), (True, False, None), ("unavailable", None))
)
_WAIT_REASONS = {
    "no_typed_host_result": "助手没有提交可核验的结果。请让助手核对已有工作并补交结果。",
    "missing_host_execution_evidence": "结果缺少工作证据。请让助手补充改动记录或验证结果。",
    "unsupported_host_result_kind": "无法识别助手提交的结果类型。请让助手按任务要求重新提交已有结果。",
}
_GENERATED_COPIES = _FAILURE_COPIES | {_WAIT_COPY, LEGACY_FALLBACK}
_PROJECTION_FIELDS = frozenset(("wait_reason", "progress_recovered", "progress_summary", "progress_recovery_phase"))
_RECOVERED = {
    "durable_writeback": "本轮进展已补写。首次写回未完成。",
    "quota_spend": "已确认本轮额度记录，任务进展已保留。",
    "scheduler_apply": "本轮调度已恢复，任务进展已保留。",
}


def _recovery_feedback(result: Mapping[str, object]) -> dict[str, object]:
    """Name the interrupted phase only after the original settlement is confirmed."""
    observation = result.get("journal_observation")
    decision = observation.get("recovery_decision") if isinstance(observation, Mapping) else None
    phase = decision.get("resume_from") if isinstance(decision, Mapping) else None
    if phase is None and result.get("error_code") == "refresh_task_lease_unavailable":
        phase = "durable_writeback"
    if isinstance(phase, str) and phase in _RECOVERED:
        return {"progress_recovered": True, "progress_recovery_phase": phase, "text": _RECOVERED[phase]}
    return {"progress_recovered": True, "text": "本轮进展已恢复。"}


def _same_session(turn: Mapping[str, object], store: ChatSessionStore) -> bool:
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
        return True
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return False


def _wait_feedback(
    turn: Mapping[str, object], result: Mapping[str, object], controller: ChatRuntimeController,
) -> dict[str, object]:
    """Only display known diagnostics from this stopped attempt. Never echo host prose."""
    from ...control_plane.turn_driver.host_candidate import stopped_result_reason
    from .managed_progress import _original_journal

    receipt, effects = result.get("receipt"), result.get("effects")
    if (not isinstance(receipt, Mapping) or not isinstance(receipt.get("turn_key"), str)
            or receipt.get("status") != "stopped"
            or receipt.get("result_kind") != "wait" or receipt.get("turn_key") != result.get("resume_turn_key")
            or not isinstance(effects, Mapping) or effects.get("quota_spent") is not False
            or type(result.get("quota_slot_spend_count")) is not int or result["quota_slot_spend_count"] != 0):
        return {}
    try:
        matched = _original_journal(controller, turn, result, kind="wait", status="stopped")
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return {}
    if not matched:
        return {}
    _, _, identity, journal = matched
    lineage = receipt.get("lineage")
    if (journal.get("receipt") != receipt or not isinstance(lineage, Mapping)
            or any(lineage.get(k) != v for k, v in (
                ("goal_id", identity.goal_id), ("agent_id", identity.agent_id), ("todo_id", identity.todo_id)))):
        return {}
    reason = stopped_result_reason(journal, receipt)
    if reason is None:
        return {}
    if reason not in _WAIT_REASONS:
        return {"wait_reason": "wait", "text": "本轮已暂停。请查看任务中的待办条件。"}
    return {"wait_reason": reason, "text": _WAIT_REASONS[reason]}


def _recovered(
    turn: Mapping[str, object], store: ChatSessionStore, controller: ChatRuntimeController | None,
) -> ProgressReadback | None:
    from .managed_progress import recovered_progress_readback

    if not _same_session(turn, store):
        return None
    try:
        return recovered_progress_readback(store, turn, controller=controller)
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        # A missing or temporarily unavailable proof leaves the old answer visible.
        return None


def _settled_turn(row: Mapping[str, object], session_id: str) -> str | None:
    tid = row.get("turn_id")
    if (isinstance(tid, str) and row.get("session_id", session_id) == session_id and row.get("role") == "agent"
            and row.get("origin") == "native_loopx" and row.get("message_id") == f"settled.{tid}"):
        return tid
    return None


def _feedback(
    turn: Mapping[str, object], text: str, *, store: ChatSessionStore | None,
    controller: ChatRuntimeController | None, already_shown: Callable[[str], bool],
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
    is_interval_wait = result.get("status") == "interval_wait" or result.get("error_code") == "interval_wait"
    if text not in (LEGACY_FALLBACK, original) and not (is_interval_wait and text in _FAILURE_COPIES):
        return {}
    if (store is not None and controller is not None and result.get("result_kind") == "wait"
            and result.get("status") == "stopped"
            and result.get("ok") is True and _same_session(turn, store)):
        return _wait_feedback(turn, result, controller)
    if store is not None and result.get("ok") is False and not is_interval_wait:
        progress = _recovered(turn, store, controller)
        if progress:
            feedback = _recovery_feedback(result)
            tid = turn.get("turn_id")
            if isinstance(tid, str) and not already_shown(tid):
                summary = progress.display_summary(turn, controller)
                if summary:
                    return {**feedback, "text": f"{summary}\n\n{feedback['text']}", "progress_summary": summary}
            return feedback
    return {"text": original} if (text == LEGACY_FALLBACK or (is_interval_wait and text != original)) else {}


def project_native_turn_feedback(
    rows: list[dict[str, object]], session_id: str,
    load_turn: Callable[[str, str], Mapping[str, object] | None] | None = None,
    *, store: ChatSessionStore | None = None, controller: ChatRuntimeController | None = None,
    source: list[dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    projected = []
    settled: set[str] | None = None

    def already_shown(tid: str) -> bool:
        # A page can split the answers. Index the source only if a journal
        # would contribute a missing summary, never once per Turn.
        nonlocal settled
        if settled is None:
            history = source if source is not None else rows
            settled = {key for item in history if (key := _settled_turn(item, session_id))}
        return tid in settled

    for row in rows:
        # The marker is a view fact. Imported or archived rows cannot supply it.
        if not _PROJECTION_FIELDS.isdisjoint(row):
            row = {k: v for k, v in row.items() if k not in _PROJECTION_FIELDS}
        turn_id, text = row.get("turn_id"), row.get("text")
        projected.append(row)
        if (row.get("role") != "agent" or not isinstance(turn_id, str) or not turn_id or not isinstance(text, str)
                or row.get("session_id", session_id) != session_id):
            continue
        # A separately appended business summary can share the exact wording.
        if row.get("message_id") == f"settled.{turn_id}":
            continue
        original = row.get("message_id") == f"managed.{turn_id}.completed" and row.get("origin") is None
        if text != LEGACY_FALLBACK and not (original and text in _GENERATED_COPIES):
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
        update = _feedback(turn, text, store=store if original else None, controller=controller,
                           already_shown=already_shown)
        if update:
            projected[-1] = {**row, **update}
    return projected


def project_native_terminal_feedback(
    event: dict[str, object], turn: Mapping[str, object], session_id: str, turn_id: str,
    *, store: ChatSessionStore, controller: ChatRuntimeController | None,
) -> dict[str, object]:
    """Present the effective message on replay, preserving the original receipt and SSE cursor."""
    payload = event.get("payload")
    if not isinstance(payload, Mapping):
        return event
    response = payload.get("response")
    if (event.get("kind") != "turn.completed" or not isinstance(response, Mapping)
            or turn.get("session_id") != session_id or turn.get("turn_id") != turn_id
            or event.get("session_id", session_id) != session_id or event.get("turn_id", turn_id) != turn_id
            or response != turn.get("response")):
        return event
    text = response.get("message")
    if not isinstance(text, str) or text not in _GENERATED_COPIES:
        return event

    def already_shown(tid: str) -> bool:
        try:
            return _settled_turn(store.read_history_message(session_id, f"settled.{tid}"), session_id) == tid
        except KeyError:
            return False
        except (OSError, ValueError):
            return True  # Unavailable history cannot authorize another copy.

    update = _feedback(turn, text, store=store, controller=controller, already_shown=already_shown)
    if not (update.get("progress_recovered") or update.get("wait_reason")):
        return event
    return {**event, "payload": {**payload, "response": {**response, "message": update["text"]}}}
