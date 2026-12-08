"""Present native execution receipts in the original chat, including saved v0 answers."""
from __future__ import annotations

from collections.abc import Callable, Mapping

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


def project_native_turn_feedback(
    rows: list[dict[str, object]], session_id: str,
    load_turn: Callable[[str, str], Mapping[str, object] | None],
) -> list[dict[str, object]]:
    projected = []
    for row in rows:
        turn_id = row.get("turn_id")
        if row.get("role") == "agent" and row.get("text") == LEGACY_FALLBACK and isinstance(turn_id, str) and turn_id:
            try:
                turn = load_turn(session_id, turn_id)
            except ValueError:
                turn = None
            if (turn and turn.get("session_id") == session_id and turn.get("turn_id") == turn_id
                    and turn.get("origin") == "native_loopx" and turn.get("loopx_execution") is True):
                response = turn.get("response")
                if isinstance(response, Mapping) and response.get("message") == LEGACY_FALLBACK:
                    result = response.get("native_loopx")
                    if (isinstance(result, Mapping) and result.get("schema_version") == "loopx_turn_execution_v0"
                            and result.get("status") != "committed"):
                        row = {**row, "text": incomplete_turn_feedback(result)}
        projected.append(row)
    return projected
