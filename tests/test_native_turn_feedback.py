from copy import deepcopy
from pathlib import Path

import pytest

from loopx.capabilities.native_chat.steward_turn_context import finalize_steward_execution_response
from loopx.capabilities.native_chat.turn_feedback import (
    LEGACY_FALLBACK,
    incomplete_turn_feedback,
    project_native_turn_feedback,
)
from loopx.chat_server import ChatRequestHandler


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


def test_empty_or_non_legacy_history_does_not_load_turns():
    calls: list[tuple[str, str]] = []

    def load(session_id: str, turn_id: str):
        calls.append((session_id, turn_id))
        raise ValueError("invalid turn id")

    assert project_native_turn_feedback([], "session", load) == []
    ordinary = [
        {"turn_id": "turn", "role": "agent", "text": "Normal completed answer."},
        {"turn_id": "", "role": "agent", "text": LEGACY_FALLBACK},
    ]
    assert project_native_turn_feedback(ordinary, "session", load) == ordinary
    assert calls == []

    malformed = [{"turn_id": "../bad", "role": "agent", "text": LEGACY_FALLBACK}]
    assert project_native_turn_feedback(malformed, "session", load) == malformed
    assert calls == [("session", "../bad")]


def test_session_snapshot_resolves_store_load_turn_lazily(tmp_path: Path):
    sent: list[dict[str, object]] = []
    errors: list[tuple[str, int]] = []
    getattr_accesses: list[str] = []

    class StoreWithoutLoadTurn:
        def load_session(self, _sid: str) -> dict[str, object]:
            return {"session_id": "s1"}

        def session_snapshot(self, _sid: str, **_kwargs: object) -> dict[str, object]:
            return {
                "ok": True,
                "schema_version": "loopx_chat_store_v1",
                "session": {"session_id": "s1"},
                "messages": [],
                "active_turn": None,
            }

        def __getattr__(self, name: str):
            getattr_accesses.append(name)
            raise AttributeError(name)

    class Handler:
        path = "/api/chat/sessions/s1?message_limit=200"

        class server:
            registry_path = tmp_path / "registry.json"
            chat_store = StoreWithoutLoadTurn()

            class private_media_history:
                @staticmethod
                def read(*_args: object) -> list[dict[str, object]]:
                    return []

            class runtime_controller:
                coordination_runtime_root = tmp_path
                project_contexts = None

                @staticmethod
                def recover_exited_turn(_sid: str, _tid: str | None = None) -> None:
                    return None

        @staticmethod
        def _link_history_images(_sid: str, _session: object, _sel: object, rows: list[dict[str, object]]) -> list[dict[str, object]]:
            return rows

        @staticmethod
        def _send_json(payload: dict[str, object], status: int = 200) -> None:
            assert status == 200
            sent.append(payload)

        @staticmethod
        def _send_error(message: str, status: int = 400, **_kwargs: object) -> None:
            errors.append((message, status))

    ChatRequestHandler._session_snapshot(Handler(), "s1")  # type: ignore[arg-type]
    assert errors == []
    assert len(sent) == 1
    assert "load_turn" not in getattr_accesses


def test_finalize_preserves_managed_stop_answer_before_incomplete_fallback():
    stopped_result = {
        "status": "stopped",
        "result_kind": "user_action_required",
        "effects": {"host_invoked": True, "state_written": False},
    }
    common = dict(
        host=object(),
        actor={},
        session_id="s1",
        turn_id="t1",
        request={"work_kind": "task"},
        selection_recovery=None,
        result=stopped_result,
        reports=None,
        report_owner_key=None,
        runtime_root=Path("/tmp"),
        local_session=True,
        steward_advancement=False,
        steward_actions_state={},
        managed_turn_validation_unavailable=False,
        managed_answer="",
        managed_lease_request=None,
    )
    with_stop_answer = finalize_steward_execution_response(
        **common, managed_stop_answer="Blocked on credentials.\n\nPlease refresh the token."
    )
    assert with_stop_answer["message"] == "Blocked on credentials.\n\nPlease refresh the token."

    without_stop_answer = finalize_steward_execution_response(**common, managed_stop_answer="")
    assert without_stop_answer["message"] == incomplete_turn_feedback(stopped_result)
    assert "执行器请求协助" in without_stop_answer["message"]
    assert "已调用执行器" in without_stop_answer["message"]
