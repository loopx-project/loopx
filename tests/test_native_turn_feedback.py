from copy import deepcopy

import pytest

from loopx.capabilities.native_chat.turn_feedback import (
    LEGACY_FALLBACK,
    incomplete_turn_feedback,
    project_native_turn_feedback,
)


def test_failed_binding_with_unknown_effects_never_claims_saved_state():
    result = {
        "ok": False,
        "error": "host-bound routes require goal, agent, todo, and action-hash lineage",
        "effects": {"state_written": None, "host_invoked": None},
        "journal_observation": {"status": "unavailable"},
    }
    feedback = incomplete_turn_feedback(result)
    assert all(term in feedback for term in ("绑定", "日志不可用", "无法确认"))
    assert "已保留" not in feedback
    result["error"] = "secret provider diagnostic"
    assert result["error"] not in incomplete_turn_feedback(result)


def test_known_stop_and_deferral_have_distinct_feedback():
    result = {"status": "stopped", "result_kind": "user_action_required",
              "effects": {"host_invoked": True, "state_written": False}}
    feedback = incomplete_turn_feedback(result)
    assert all(term in feedback for term in ("执行器请求协助", "负责人", "已调用执行器", "未写回"))
    assert "任务选择已推迟" in incomplete_turn_feedback({"error_code": "turn_todo_selection_deferred"})


@pytest.mark.parametrize("variant,project", [
    ("original", True), ("other-session", False), ("other-turn", False), ("user", False),
    ("other-origin", False), ("committed", False), ("missing", False), ("different-answer", False),
])
def test_saved_history_requires_original_native_receipt(variant, project):
    rows = [{"turn_id": "turn", "role": "user" if variant == "user" else "agent", "text": LEGACY_FALLBACK}]
    result = {"schema_version": "loopx_turn_execution_v0", "status": "committed" if variant == "committed" else "stopped",
              "result_kind": "user_action_required"}
    turn = {"turn_id": "elsewhere" if variant == "other-turn" else "turn",
            "session_id": "elsewhere" if variant == "other-session" else "session",
            "origin": "" if variant == "other-origin" else "native_loopx", "loopx_execution": True,
            "response": {"message": "" if variant == "different-answer" else LEGACY_FALLBACK, "native_loopx": result}}
    before = deepcopy((turn, rows))

    def load(session_id, turn_id):
        assert variant != "user" and (session_id, turn_id) == ("session", "turn")
        return None if variant == "missing" else turn

    projected = project_native_turn_feedback(rows, "session", load)
    assert (projected[0]["text"] != LEGACY_FALLBACK) is project
    assert (turn, rows) == before
