from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_chat_ordinary_project import ordinary as history_server  # noqa: F401

from loopx.capabilities.native_chat.steward_turn_context import finalize_steward_execution_response
from loopx.capabilities.native_chat.turn_feedback import (
    LEGACY_FALLBACK,
    incomplete_turn_feedback,
    project_native_terminal_feedback,
    project_native_turn_feedback,
)
from loopx.chat.server import ChatRequestHandler


def test_stale_proposal_is_distinct_from_pending_write_and_real_failure():
    result = {"schema_version": "loopx_turn_execution_v0", "mode": "run_once", "ok": False,
              "error_code": "quota_canonical_source_changed", "effects_scope": "current_invocation",
              "agent_selection": {"host_invoked": True, "todo_id": "todo_demo"},
              "effects": dict(host_invoked=True, state_written=False, quota_spent=False, scheduler_acknowledged=False)}
    old = incomplete_turn_feedback({**result, "error_code": "other"})
    assert "执行失败" in old
    for native, expected in [(result, "重选"), ({**result, "result_kind": "writeback_failed"}, "写回时")]:
        turn = {"turn_id": "t", "session_id": "s", "origin": "native_loopx", "loopx_execution": True,
                "response": {"message": old, "native_loopx": native}}
        rows = [{"message_id": "managed.t.completed", "turn_id": "t", "role": "agent", "text": old}]
        event = {"kind": "turn.completed", "payload": {"response": deepcopy(turn["response"])}}
        before = deepcopy((turn, rows, event))
        message = incomplete_turn_feedback(native)
        assert expected in message and "未扣任务额度" in message and "失败" not in message
        assert project_native_turn_feedback(rows, "s", lambda *_: turn)[0]["text"] == message
        replay = project_native_terminal_feedback(event, turn, "s", "t", store=None, controller=None)
        assert replay["payload"]["response"]["message"] == message
        assert before == (turn, rows, event)
    assert "重选" not in incomplete_turn_feedback({**result, "receipt": {}})
    assert "重选" not in incomplete_turn_feedback({**result, "effects": {}})


def test_confirmed_oversize_refusal_is_distinct_from_a_model_failure():
    result = {"ok": False, "error_code": "input_too_large",
              "effects": {"host_invoked": True, "state_written": False}}
    assert incomplete_turn_feedback(result) == "请求超过执行器的输入上限，模型尚未启动。未写回任务状态。"
    result.update(error_code="protocol_error", error="input_too_large")
    assert "尚未启动" not in incomplete_turn_feedback(result)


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


def test_model_refusal_names_the_cause_and_the_repair():
    result = {"ok": False, "status": "failed", "result_kind": "host_failure", "error_code": "unsupported_model",
              "effects": {"host_invoked": True, "state_written": False}}
    assert incomplete_turn_feedback(result) == (
        "本轮执行失败。执行器当前不支持会话所选的模型。本次调用已调用执行器，未写回任务状态。"
        "请为该执行器换一个当前账户可用的模型，或修正它的默认模型后再继续。")
    # Any other code, or none, keeps the generic failure text that history already holds.
    assert incomplete_turn_feedback({**result, "error_code": "host_gate"}) == "本轮执行失败。本次调用已调用执行器，未写回任务状态。"
    assert incomplete_turn_feedback({k: v for k, v in result.items() if k != "error_code"}) == (
        "本轮执行失败。本次调用已调用执行器，未写回任务状态。")


def test_quota_exhausted_feedback_distinguishes_unbound_selection_and_bound_task():
    unbound = {
        "ok": False,
        "error_code": "quota_exhausted",
        "effects": {"host_invoked": True, "state_written": True},
        "agent_selection": {"host_invoked": True, "todo_id": None},
    }
    feedback = incomplete_turn_feedback(unbound)
    assert feedback == "执行器上游额度已达限制，本轮未完成。未进入任务执行，冷却后将自动重试。"
    assert "已写回任务状态" not in feedback

    bound = {
        "ok": False,
        "error_code": "quota_exhausted",
        "effects": {"host_invoked": True, "state_written": False},
        "agent_selection": {"host_invoked": True, "todo_id": "todo_1"},
    }
    bound_feedback = incomplete_turn_feedback(bound)
    assert bound_feedback == "执行器上游额度已达限制，本轮未完成。本次调用已调用执行器，未写回任务状态。冷却后将自动重试。"


def test_a_saved_model_refusal_reply_is_shown_as_recorded():
    reply = incomplete_turn_feedback({
        "ok": False, "status": "failed", "result_kind": "host_failure", "error_code": "unsupported_model",
        "effects": {"host_invoked": True, "state_written": False},
    })
    rows = [{"turn_id": "turn", "role": "agent", "text": reply, "message_id": "managed.turn.completed"}]

    def load_turn(*_args):
        raise AssertionError("a reply that already names its cause must not reopen its Turn")

    assert project_native_turn_feedback(rows, "session", load_turn) == rows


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


def test_untrusted_recovery_markers_and_ordinary_answers_do_not_trigger_turn_reads():
    text = incomplete_turn_feedback({"ok": False})
    row = {"message_id": "managed.t.completed", "turn_id": "t", "role": "agent", "text": text}
    ordinary = [
        {**row, "text": "The same business summary."}, {**row, "role": "user"}, {**row, "role": "error"},
        {**row, "origin": "manager_followup"}, {**row, "message_id": "settled.t", "origin": "native_loopx"},
        {**row, "message_id": "settled.t", "origin": "native_loopx", "text": LEGACY_FALLBACK},
        {**row, "message_id": "managed.other.completed"}, {**row, "session_id": "other"},
    ]
    incoming = [{**item, "progress_recovered": True, "progress_summary": "Untrusted",
                 "progress_recovery_phase": "scheduler_apply"} for item in ordinary]
    assert project_native_turn_feedback(incoming, "s", lambda *_: pytest.fail("unexpected read")) == ordinary
    assert all(item["progress_recovered"] for item in incoming)


@pytest.mark.parametrize(("phase", "phrase"), [
    ("durable_writeback", "进展已补写"), ("quota_spend", "额度记录"),
    ("scheduler_apply", "调度已恢复"), ("unrecognized", "进展已恢复"),
])
def test_recovery_names_only_the_interrupted_phase(monkeypatch, phase, phrase):
    from loopx.capabilities.native_chat import turn_feedback
    from loopx.capabilities.native_chat.managed_progress import ProgressReadback

    result = {"schema_version": "loopx_turn_execution_v0", "ok": False,
              "journal_observation": {"recovery_decision": {"resume_from": phase}}}
    text = incomplete_turn_feedback(result)
    row = {"message_id": "managed.t.completed", "turn_id": "t", "role": "agent", "text": text}
    turn = {"turn_id": "t", "session_id": "s", "origin": "native_loopx", "loopx_execution": True,
            "response": {"native_loopx": result, "message": text}}
    monkeypatch.setattr(turn_feedback, "_recovered", lambda *_: ProgressReadback({}, "Saved answer"))
    projected, = project_native_turn_feedback([row], "s", lambda *_: turn, store=object())
    assert projected["progress_recovered"] and projected["progress_summary"] == "Saved answer"
    assert projected.get("progress_recovery_phase") == (None if phase == "unrecognized" else phase)
    assert phrase in projected["text"] and ("首次写回" in projected["text"]) == (phase == "durable_writeback")
    assert phase not in projected["text"] and row["text"] == text


@pytest.mark.parametrize("variant", ["missing", "unavailable", "mismatched-key", "mismatched-actor",
                                      "other-lifetime", "original-answer", "invalid-receipt", "other-turn"])
def test_only_confirmed_same_turn_receipts_can_supersede_generated_feedback(variant):
    actor = {"session_id": "s", "goal_id": "g", "agent_id": "member", "goal_instance_id": "one"}
    failure = {"schema_version": "loopx_turn_execution_v0", "ok": False, "resume_turn_key": "k",
               "error_code": "lock_acquire_timeout",
               "journal_observation": {"recovery_decision": {"resume_from": "durable_writeback"}}}
    answer = incomplete_turn_feedback(failure)
    turn = {"session_id": "s", "turn_id": "t", "origin": "native_loopx", "loopx_execution": True,
            "status": "completed", "loopx_request": {"actor": actor, "work_kind": "native_turn", "turn_instance_id": "i"},
            "response": {"message": answer, "native_loopx": failure}}
    if variant == "mismatched-actor":
        actor["session_id"] = "other"
    if variant == "original-answer":
        turn["response"]["message"] = "Actual report from the executor"
    if variant == "other-turn":
        turn["turn_id"] = "other"

    class Store:
        def load_session(self, sid):
            return {"session_id": sid, "goal_id": "g", "managed_agent_id": "member",
                    "goal_instance_id": "two" if variant == "other-lifetime" else "one"}

        def events_after(self, sid, tid, cursor):
            if variant == "unavailable":
                raise OSError("temporarily unavailable")
            if variant == "missing":
                return []
            if variant not in ("mismatched-key", "invalid-receipt"):
                pytest.fail("unrelated Turn should never be probed")
            return [{"kind": "native_loopx.result", "payload": {
                "resume_turn_key": "k" if variant == "invalid-receipt" else "other",
                "status": "committed", "result_kind": "validated_progress", "ok": True,
            }}]

    rows = [{"message_id": "managed.t.completed", "turn_id": "t", "role": "agent", "text": answer},
            {"message_id": "settled.t", "turn_id": "t", "role": "agent", "text": "Summary", "origin": "native_loopx"}]
    event = {"kind": "turn.completed", "payload": {"response": deepcopy(turn["response"])}}
    before = deepcopy((turn, rows, event))
    assert project_native_turn_feedback(rows, "s", lambda *_: turn, store=Store()) == rows
    assert project_native_terminal_feedback(event, turn, "s", "t", store=Store(), controller=None) == event
    assert (turn, rows, event) == before


@pytest.mark.parametrize(("host", "disconnect"), [
    ("127.0.0.1", False), ("0.0.0.0", False), ("127.0.0.1", True),
])
def test_session_snapshot_resolves_store_load_turn_lazily(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host: str, disconnect: bool,
) -> None:
    session = {"session_id": "s1", "session_mode": "managed_runtime",
               "agent_id": "codex", "adapter_kind": "codex_app_server"}
    sent: list[dict[str, object]] = []
    errors: list[tuple[str, int]] = []
    getattr_accesses: list[str] = []

    class StoreWithoutLoadTurn:
        def load_session(self, _sid: str) -> dict[str, object]:
            return dict(session)

        def session_snapshot(self, _sid: str, **_kwargs: object) -> dict[str, object]:
            return {
                "ok": True,
                "schema_version": "loopx_chat_store_v1",
                "session": dict(session),
                "messages": [],
                "active_turn": None,
            }

        def __getattr__(self, name: str) -> object:
            getattr_accesses.append(name)
            raise AttributeError(name)

    def send(payload: dict[str, object], *, status: int = 200) -> None:
        assert status == 200
        sent.append(payload)
        if disconnect:
            raise BrokenPipeError("client disconnected")

    # Exercise the real history renderer and listener boundary without opening a socket.
    handler = ChatRequestHandler.__new__(ChatRequestHandler)
    handler.path = "/api/chat/sessions/s1?message_limit=200"
    server = SimpleNamespace(
        server_address=(host, 0),
        registry_path=tmp_path / "registry.json",
        chat_store=StoreWithoutLoadTurn(),
        private_media_history=SimpleNamespace(read=lambda *_: []),
        runtime_controller=SimpleNamespace(
            coordination_runtime_root=tmp_path, project_contexts=None, recover_exited_turn=lambda *_: None,
        ),
    )
    monkeypatch.setattr(handler, "headers", {}, raising=False)
    monkeypatch.setattr(handler, "server", server, raising=False)
    monkeypatch.setattr(handler, "_send_json", send)
    monkeypatch.setattr(handler, "_send_error", lambda message, status=400, **_: errors.append((message, status)))
    handler._session_snapshot("s1")
    assert errors == []
    assert len(sent) == 1
    capabilities = {"input_images": True, "steering_images": True} if host == "127.0.0.1" else {}
    result = sent[0]["session"]
    assert isinstance(result, dict) and result["session_id"] == "s1"
    assert {k: result[k] for k in ("input_images", "steering_images") if k in result} == capabilities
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


def test_original_progress_summary_is_a_bounded_typed_host_field():
    from loopx.capabilities.native_chat.managed_progress import _original_summary

    host = {"turn_key": "same", "schema_version": "loopx_turn_result_v0", "result_kind": "validated_progress",
            "summary": "Published the first check.", "next_action": "This stays private."}
    journal = {"host_result": host, "result_kind": "validated_progress"}
    assert _original_summary(journal, "same") == host["summary"]
    assert _original_summary({"host_result": host}, "same") is None
    assert _original_summary({**journal, "result_kind": "validated_completion"}, "same") is None
    for change in ({"turn_key": "different"}, {"schema_version": "unknown"}, {"result_kind": "wait"},
                   {"summary": None}, {"summary": {}}, {"summary": " "}, {"summary": "x" * 401},
                   {"summary": "Unprintable\x00answer"}, {"summary": str(Path("/") / "home" / "sample" / "notes")}):
        assert _original_summary({**journal, "host_result": {**host, **change}}, "same") is None


def test_interval_wait_renders_distinct_non_failure_feedback_and_reprojects_saved_failure_copy():
    result = {
        "ok": False,
        "schema_version": "loopx_turn_execution_v0",
        "status": "interval_wait",
        "error_code": "interval_wait",
        "admission": {"admitted": False, "reason": "minimum_interval_wait"},
        "effects": {"host_invoked": False, "state_written": False},
    }
    expected = "尚未到达自动续跑的最小运行间隔，本轮未启动执行器。"
    assert incomplete_turn_feedback(result) == expected
    assert "本轮执行失败" not in incomplete_turn_feedback(result)

    stale_saved = "本轮执行失败。本次调用未调用执行器，未写回任务状态。"
    rows = [
        {
            "turn_id": "t-wait",
            "session_id": "s1",
            "role": "agent",
            "text": stale_saved,
            "message_id": "managed.t-wait.completed",
        }
    ]
    turn = {
        "turn_id": "t-wait",
        "session_id": "s1",
        "origin": "native_loopx",
        "loopx_execution": True,
        "status": "completed",
        "response": {"message": stale_saved, "native_loopx": result},
    }
    projected = project_native_turn_feedback(rows, "s1", lambda _s, _t: turn)
    assert projected[0]["text"] == expected


@pytest.mark.parametrize("reason, phrase", [
    ("no_typed_host_result", "可核验"),
    ("missing_host_execution_evidence", "工作证据"),
    ("unsupported_host_result_kind", "结果类型"),
    ("other_private_reason", "已暂停"),
])
def test_unspent_wait_uses_only_bound_public_receipt(tmp_path, monkeypatch, reason, phrase):
    import json

    from loopx.capabilities.native_chat import managed_progress
    from loopx.control_plane.effect_program import SettlementIdentity
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    key = "sha256:" + "1" * 64
    identity = SettlementIdentity("goal", "agent", "todo", "instance")
    actor = {"session_id": "s", "goal_id": "goal", "goal_instance_id": "generation", "agent_id": "agent"}
    session = dict(actor, managed_agent_id="agent")
    store = SimpleNamespace(load_session=lambda _: session)
    monkeypatch.setattr(managed_progress, "native_goal_source", lambda *_: (tmp_path, tmp_path))
    receipt = {"status": "stopped", "result_kind": "wait", "turn_key": key,
               "lineage": {"goal_id": "goal", "agent_id": "agent", "todo_id": "todo"}}
    result = {**receipt, "schema_version": "loopx_turn_execution_v0", "ok": True, "receipt": receipt,
              "quota_slot_spend_count": 0, "resume_turn_key": key, "effects": {"quota_spent": False}}
    message = incomplete_turn_feedback(result)
    turn = {"turn_id": "t", "session_id": "s", "origin": "native_loopx", "loopx_execution": True,
            "status": "completed", "_automatic_continuation": True,
            "loopx_request": {"actor": actor, "host": "test", "turn_instance_id": "instance"},
            "response": {"native_loopx": result, "message": message}}
    host = {"schema_version": "loopx_turn_result_v0", "turn_key": key, "result_kind": "wait",
            "classification": reason, "next_action": "private action"}
    journal = {**receipt, "schema_version": "loopx_turn_journal_v0", "receipt": receipt,
               "host": {"kind": "test"}, "host_result": host,
               "plan": {"goal_ref": {"goal_instance_id": "generation"},
                        "transaction": {"settlement_plan": {"identity": identity.as_dict()}}}}
    path = turn_journal_path(tmp_path, goal_id="goal", turn_key=key)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(journal))
    row = {"role": "agent", "message_id": "managed.t.completed", "turn_id": "t", "text": message}

    def project(**changes):
        return project_native_turn_feedback([{**row, "wait_reason": "forged", **changes}], "s",
                                            lambda *_: turn, store=store, controller=object())[0]

    # The runtime must use the same proof as the displayed reason, regardless
    # of the saved message. A mid-size transcript alone cannot cause a reset.
    from loopx.chat.oar_chat_adapter import should_rotate_bloated_agy_oar_thread

    monkeypatch.setenv("LOOPX_AGY_BRAIN_ROOT", str(tmp_path))
    monkeypatch.setenv("LOOPX_AGY_MAX_TRANSCRIPT_BYTES", "1000")
    log = tmp_path / "thread-agy-001" / ".system_generated" / "logs" / "transcript.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("x" * 400)
    store.messages = lambda _: [row]
    store.load_turn = lambda *_: turn

    def rotates():
        return should_rotate_bloated_agy_oar_thread(
            SimpleNamespace(store=store), session=session, selected_agent="agy-cli", native_resume="thread-agy-001",
        )

    assert rotates() == (reason == "no_typed_host_result")
    view = project()
    assert view["wait_reason"] == ("wait" if phrase == "已暂停" else reason)
    assert phrase in view["text"] and "private" not in str(view)
    event = {"kind": "turn.completed", "payload": {"response": turn["response"]}}
    replay = project_native_terminal_feedback(event, turn, "s", "t", store=store, controller=object())
    assert replay["payload"]["response"]["message"] == view["text"]
    assert event["payload"]["response"]["message"] == message
    assert "wait_reason" not in project(origin="native_loopx")
    assert "wait_reason" not in project(role="user")
    turn["response"]["message"] = "An actual answer"
    assert rotates() == (reason == "no_typed_host_result")
    assert project(text="An actual answer")["text"] == "An actual answer"
    turn["response"]["message"] = message
    for obj, field, value in [(session, "managed_agent_id", "other"), (actor, "goal_instance_id", "new"),
                              (result, "quota_slot_spend_count", 1), (result["effects"], "quota_spent", True),
                              (receipt["lineage"], "todo_id", "another"), (host, "turn_key", "different"),
                              (journal, "receipt", {}), (journal, "status", "committed")]:
        original = obj[field]
        obj[field] = value
        path.write_text(json.dumps(journal))
        assert project() == row
        assert not rotates()
        obj[field] = original
    path.unlink()
    assert not rotates()
    assert project() == row


def test_two_terminal_transport_stops_offer_one_in_place_handoff(tmp_path, monkeypatch):
    import json
    from loopx.capabilities.native_chat import managed_progress as progress
    from loopx.control_plane.effect_program import SettlementIdentity
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.control_plane.turn_driver.session_recovery import observe_turn_executor_activity, record_executor_cutover

    actor = dict(session_id="s", goal_id="g", goal_instance_id="gen", agent_id="a")
    session = dict(actor, managed_agent_id="a", session_mode="managed_runtime", adapter_kind="oar_runtime",
                   upstream_thread_id="original")
    monkeypatch.setattr(progress, "native_goal_source", lambda *_: (tmp_path, tmp_path))
    monkeypatch.setenv("LOOPX_AGY_BRAIN_ROOT", str(tmp_path))
    monkeypatch.setenv("LOOPX_AGY_MAX_TRANSCRIPT_BYTES", "100000")
    path = tmp_path / "original" / ".system_generated" / "logs" / "transcript.jsonl"
    path.parent.mkdir(parents=True)
    turns, rows = [], []
    for i in (1, 2):
        clock = f"2026-01-01T00:0{i}:"
        rows.append(dict(type="USER_INPUT", source="USER_EXPLICIT"))
        for attempt in (1, 2):
            rows.append(dict(type="ERROR_MESSAGE", source="SYSTEM", status="DONE", created_at=clock+f"0{attempt}Z",
                             error=f"API error (attempt {attempt}): transport: EOF"))
        key = "sha256:" + str(i) * 64
        identity = SettlementIdentity("g", "a", "todo", str(i))
        receipt = dict(status="stopped", result_kind="wait", turn_key=key,
                       lineage=dict(goal_id="g", agent_id="a", todo_id="todo"))
        execution = dict(receipt, schema_version="loopx_turn_execution_v0", ok=True, receipt=receipt,
                         resume_turn_key=key, quota_slot_spend_count=0, effects=dict(quota_spent=False))
        journal = dict(receipt, schema_version="loopx_turn_journal_v0", receipt=receipt, host=dict(kind="oar"),
                       host_result=dict(schema_version="loopx_turn_result_v0", result_kind="wait",
                                        turn_key=key, classification="no_typed_host_result"),
                       plan=dict(goal_ref=dict(goal_instance_id="gen"),
                                 transaction=dict(settlement_plan=dict(identity=identity.as_dict()))))
        file = turn_journal_path(tmp_path, goal_id="g", turn_key=key)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(journal))
        turns.insert(0, dict(turn_id=str(i), session_id="s", origin="native_loopx", status="completed",
                             created_at=clock+"00Z", completed_at=clock+"03Z", loopx_execution=True,
                             _automatic_continuation=True, _managed_source_thread_id="original",
                             loopx_request=dict(actor=actor, host="oar", turn_instance_id=str(i)),
                             response=dict(native_loopx=execution)))

    def offer(extra=()):
        path.write_text("".join(json.dumps(x)+"\n" for x in [*rows, *extra]))
        store = SimpleNamespace(previous_reply_turns=lambda *a, **kw: turns)
        return progress.managed_thread_rotation(SimpleNamespace(store=store), session, "agy-cli", "original",
                                                stalled_turn=turns[0])

    binding = dict(goal_id="g", agent_id="a", host="oar", runtime_id="antigravity", native_session_id="original")
    observe_turn_executor_activity(tmp_path, **binding, work_attempted=True, turn_committed=True)
    assert offer()
    assert not offer([dict(type="PLANNER_RESPONSE")])
    rows[-1]["source"] = "MODEL"
    assert not offer()
    rows[-1]["source"] = "SYSTEM"
    turns[1]["_managed_source_thread_id"] = "other"
    assert not offer()
    turns[1]["_managed_source_thread_id"] = "original"
    turns[0]["completed_at"] = "2026-01-01T00:02:01Z"
    assert not offer()
    turns[0]["completed_at"] = "2026-01-01T00:02:03Z"
    assert offer()
    record_executor_cutover(tmp_path, **binding, from_executor="agy-cli", to_executor="agy-cli", auto_rotation=True)
    assert not offer()


def test_bounded_native_history_reads_original_receipts_without_reconnecting(history_server, monkeypatch):  # noqa: F811
    import json
    from loopx.chat import store_turns
    from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION

    store, _, _, request, *_ = history_server
    sid = store.create_session(goal_id="g", managed_agent_id="writer", agent_id="codex",
        managed_workspace_path=str(store.root), adapter_kind="codex_app_server",
        upstream_thread_id="thread", channel_id="agent.writer")["session_id"]
    for tid in ("older", "failed", "wrong", "live", "missing", "ordinary"):
        store.append_message(sid, turn_id=tid, role="user", text="work",
                             origin="web" if tid == "ordinary" else "native_loopx")
        if tid == "missing":
            continue
        file = store._turn_path(sid, tid)
        file.parent.mkdir(exist_ok=True)
        file.write_text(json.dumps(dict(schema_version=CHAT_TURN_SCHEMA_VERSION, session_id=sid,
            turn_id="other" if tid == "wrong" else tid, origin="native_loopx", loopx_execution=True,
            status="running" if tid == "live" else "completed", sse_reconnect_count=9,
            loopx_request={"private": True}, response={"native_loopx": {"ok": False,
                "status": "failed", "host_evidence": {"raw": "private"}}})))
    original = store_turns.chat_store_transact
    batches = []

    def observed(root, op, params, **kwargs):
        if op == "turn.history" and not params.get("collaboration"):
            batches.append(params["turn_ids"])
        return original(root, op, params, **kwargs)

    monkeypatch.setattr(store_turns, "chat_store_transact", observed)
    url = f"/api/chat/sessions/{sid}?message_limit=5&message_order=tail"
    assert "terminal_turns" not in request(url)[1]
    assert request(url + "&turn_receipts=0")[0] == 400
    assert batches == []
    status, snapshot = request(url + "&turn_receipts=1")
    assert status == 200, snapshot
    assert batches == [["failed", "wrong", "live", "missing"]]
    [row] = snapshot["terminal_turns"]
    assert row["turn_id"] == "failed" and row["session_id"] == sid and row["status"] == "completed"
    assert row["response"]["native_loopx"]["ok"] is False
    assert "private" not in json.dumps(row)
    assert snapshot["native_turn_total"] == 5
    assert store.load_turn(sid, "failed")["sse_reconnect_count"] == 9


def test_bounded_native_history_reports_exact_native_turn_total_and_fails_closed(history_server):  # noqa: F811
    import json
    from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION

    store, _, _, request, *_ = history_server
    sid = store.create_session(goal_id="g", managed_agent_id="writer", agent_id="codex",
        managed_workspace_path=str(store.root), adapter_kind="codex_app_server",
        upstream_thread_id="thread", channel_id="agent.writer")["session_id"]

    # Build a 257-message history: 11 older native_loopx turns interleaved with ordinary chat,
    # followed by 4 native_loopx turns inside the tail 80 messages (total 15 native turns).
    for idx in range(1, 12):
        tid = f"native-{idx:02d}"
        store.append_message(sid, turn_id=tid, role="user", text="auto", origin="native_loopx")
        store.append_message(sid, turn_id=tid, role="agent", text="done", origin="native_loopx")
        tpath = store._turn_path(sid, tid)
        tpath.parent.mkdir(exist_ok=True)
        tpath.write_text(json.dumps(dict(
            schema_version=CHAT_TURN_SCHEMA_VERSION, session_id=sid, turn_id=tid,
            origin="native_loopx", loopx_execution=True, status="completed",
            response={"native_loopx": {"ok": True, "status": "committed", "result_kind": "validated_progress"}},
        )))
        for chat_idx in range(7):
            ctid = f"chat-{idx:02d}-{chat_idx}"
            store.append_message(sid, turn_id=ctid, role="user", text="hi", origin="web")
            store.append_message(sid, turn_id=ctid, role="agent", text="reply", origin="web")

    for idx in range(12, 16):
        tid = f"native-{idx:02d}"
        store.append_message(sid, turn_id=tid, role="user", text="auto", origin="native_loopx")
        store.append_message(sid, turn_id=tid, role="agent", text="done", origin="native_loopx")
        tpath = store._turn_path(sid, tid)
        tpath.parent.mkdir(exist_ok=True)
        tpath.write_text(json.dumps(dict(
            schema_version=CHAT_TURN_SCHEMA_VERSION, session_id=sid, turn_id=tid,
            origin="native_loopx", loopx_execution=True, status="completed",
            response={"native_loopx": {"ok": True, "status": "committed", "result_kind": "validated_progress"}},
        )))
        for chat_idx in range(8):
            ctid = f"tail-chat-{idx:02d}-{chat_idx}"
            store.append_message(sid, turn_id=ctid, role="user", text="hi", origin="web")
            store.append_message(sid, turn_id=ctid, role="agent", text="reply", origin="web")

    # 11*(2+14) + 4*(2+16) = 176 + 72 = 248 messages; add 7 more web messages -> 255 total,
    # keeping all 4 tail native_loopx turns (native-12..15) inside the last 80 messages (79 <= 80).
    for extra in range(7):
        store.append_message(sid, turn_id=f"extra-{extra}", role="user", text="ping", origin="web")

    url = f"/api/chat/sessions/{sid}?message_limit=80&message_order=tail&turn_receipts=1"
    status, snapshot = request(url)
    assert status == 200, snapshot
    assert snapshot["message_page"]["prev_cursor"]
    assert len(snapshot["terminal_turns"]) == 4
    assert snapshot["native_turn_total"] == 15

    # Concurrent append_message racing right after _render_history (before terminal_turns read)
    # must NOT inflate native_turn_total past the rendered snapshot's 15 turns.
    original_history_turns = store.history_turns
    injected_race = False

    def racing_history_turns(s_id, msgs, active_id):
        nonlocal injected_race
        if not injected_race:
            injected_race = True
            store.append_message(s_id, turn_id="native-raced-99", role="user", text="raced", origin="native_loopx")
        return original_history_turns(s_id, msgs, active_id)

    store.history_turns = racing_history_turns
    try:
        raced_status, raced_snapshot = request(url)
        assert raced_status == 200, raced_snapshot
        assert injected_race is True
        assert [m["turn_id"] for m in raced_snapshot["messages"] if m.get("origin") == "native_loopx" and m.get("role") == "user"] == [
            "native-12", "native-13", "native-14", "native-15",
        ]
        assert raced_snapshot["native_turn_total"] == 15, "native_turn_total must match the rendered snapshot, not post-render appends"
    finally:
        store.history_turns = original_history_turns

    # Subsequent fresh snapshot observes the newly appended 16th native turn consistently.
    after_race_status, after_race_snapshot = request(url)
    assert after_race_status == 200
    assert after_race_snapshot["native_turn_total"] == 16

    # Active native turn not yet in messages.jsonl is unioned into native_turn_total.
    active_tid = "native-active-17"
    active_path = store._turn_path(sid, active_tid)
    active_path.write_text(json.dumps(dict(
        schema_version=CHAT_TURN_SCHEMA_VERSION, session_id=sid, session_mode="managed_runtime", turn_id=active_tid,
        origin="native_loopx", loopx_execution=True, status="running",
    )))
    turns_with_active, total_with_active = store.history_turns_with_total(sid, [], active_tid)
    assert turns_with_active == []
    assert total_with_active == 17

    # Push all native_loopx messages completely out of the 80-message tail page.
    for push in range(45):
        store.append_message(sid, turn_id=f"push-{push}", role="user", text="chat", origin="web")
        store.append_message(sid, turn_id=f"push-{push}", role="agent", text="ack", origin="web")
    status_zero_tail, snapshot_zero_tail = request(url)
    assert status_zero_tail == 200, snapshot_zero_tail
    assert snapshot_zero_tail["terminal_turns"] == []
    assert snapshot_zero_tail["native_turn_total"] == 16

    # Malformed journal fails closed (omits native_turn_total instead of returning partial count).
    msg_file = store._session_dir(sid) / "messages.jsonl"
    with msg_file.open("a", encoding="utf-8") as fh:
        fh.write("{not-valid-json\n")
    turns_corrupt, total_corrupt = store.history_turns_with_total(sid, [], None)
    assert turns_corrupt == []
    assert total_corrupt is None


def test_feedback_page_reads_only_generated_answers_and_keeps_identity(tmp_path, monkeypatch):
    import json
    from loopx.chat import store_turns
    from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore

    store = ChatSessionStore(tmp_path, startup_maintenance=False)
    session = store.create_session(session_id="s", goal_id="book", goal_instance_id="edition", agent_id="codex",
                                   adapter_kind="codex_app_server", managed_agent_id="editor", channel_id="agent.editor",
                                   upstream_thread_id="example", managed_workspace_path=str(tmp_path))
    actor = {"session_id": "s", "goal_id": "book", "goal_instance_id": "edition", "agent_id": "editor"}
    result = {"schema_version": "loopx_turn_execution_v0", "ok": False, "status": "failed", "usage": {"amount": 1.0}}
    store._turn_path("s", "t0").parent.mkdir(exist_ok=True)
    rows = []
    for i in range(6):
        tid = f"t{i}"
        turn = {"schema_version": CHAT_TURN_SCHEMA_VERSION, "turn_id": tid,
                "session_id": "s" if i != 3 else "other", "status": "completed",
                "origin": "native_loopx", "loopx_execution": True, "loopx_request": {"actor": actor},
                "response": {"message": LEGACY_FALLBACK, "native_loopx": result, "other": "unrelated"}}
        if i != 2:
            store._turn_path("s", tid).write_text(json.dumps(turn))
        rows.append({"role": "agent", "message_id": f"managed.{tid}.completed", "turn_id": tid,
                     "text": LEGACY_FALLBACK if i != 4 else "ordinary"})
    rows.append(dict(rows[1]))
    expected = project_native_turn_feedback(rows, "s", store.load_turn, store=store)
    calls = []
    transact = store_turns.chat_store_transact

    def record(root, op, params):
        calls.append((op, params["turn_ids"]))
        return transact(root, op, params)

    monkeypatch.setattr(store_turns, "chat_store_transact", record)
    monkeypatch.setattr(store, "load_session", lambda *_: pytest.fail("already admitted"))
    actual = project_native_turn_feedback(rows, "s", store=store, session=session)
    assert calls == [("turn.history", ["t0", "t1", "t2", "t3", "t5"])]
    assert actual == expected
    assert actual[0]["text"] == incomplete_turn_feedback(result)
    assert actual[2:5] == rows[2:5]
    inputs = store.feedback_turns("s", ["t0"])["t0"]["response"]
    assert "other" not in inputs and type(inputs["native_loopx"]["usage"]["amount"]) is float
    assert "native_loopx" not in json.dumps(actual)


def test_unreadable_feedback_batch_does_not_hide_other_answers():
    def batch(*_):
        raise ValueError("unreadable receipt")

    def load(sid, tid):
        if tid == "bad":
            raise OSError()
        return {"session_id": sid, "turn_id": tid, "origin": "native_loopx", "loopx_execution": True,
                "response": {"message": LEGACY_FALLBACK, "native_loopx": result}}

    result = {"schema_version": "loopx_turn_execution_v0", "status": "interval_wait"}
    rows = [{"turn_id": tid, "role": "agent", "text": LEGACY_FALLBACK} for tid in ("bad", "good")]
    store = SimpleNamespace(feedback_turns=batch, load_turn=load)
    projected = project_native_turn_feedback(rows, "s", store=store)
    assert projected == [rows[0], {**rows[1], "text": incomplete_turn_feedback(result)}]
