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


def test_execution_prompt_rules_require_goal_language_human_prose_and_ascii_contract_tokens():
    from loopx.control_plane.quota.execution_prompt_rules import (
        HUMAN_READABLE_RESULT_LANGUAGE_RULE,
        build_codex_material_result_instructions,
        build_structured_result_schema_rules,
    )

    schema_rules = build_structured_result_schema_rules(allow_completion=True, has_execution_profile=True)
    material_rules = " ".join(build_codex_material_result_instructions({"replan_admitted": True}))
    for text in (schema_rules, material_rules):
        assert HUMAN_READABLE_RESULT_LANGUAGE_RULE in text
        assert "Goal objective's language" in text
        assert "ASCII contract tokens" in text


def test_managed_answer_formats_structured_localized_markdown_and_keeps_wait_unchanged():
    from loopx.capabilities.native_chat.steward_turn_execution import _managed_answer

    zh_progress = _managed_answer(
        {
            "result_kind": "validated_progress",
            "summary": "已完成底部胶囊融合并提交 PR #12650。",
            "work_evidence": ["手机高度减少 48px", "定向单测 51/51 全绿", "已完成底部胶囊融合并提交 PR #12650。"],
            "next_action": "等待审阅并合入 PR #12650。",
        },
        context_text="推进目标：持续优化 Loop Workbench 移动体验",
    )
    assert zh_progress.startswith("**已推进**\n\n已完成底部胶囊融合并提交 PR #12650。")
    assert "**关键产出**\n- 手机高度减少 48px\n- 定向单测 51/51 全绿" in zh_progress
    assert "**下一步**\n等待审阅并合入 PR #12650。" in zh_progress

    zh_stop = _managed_answer(
        {
            "result_kind": "user_action_required",
            "summary": "当前 9 个 PR 均已就绪等待合入。",
            "next_action": "请确认是否合入 #12650 和 #12652。",
        },
        context_text="推进目标：优化移动体验",
    )
    assert "**需要你拍板**" in zh_stop
    assert "**需要你处理**\n请确认是否合入 #12650 和 #12652。" in zh_stop

    en_stop = _managed_answer(
        {
            "result_kind": "user_action_required",
            "summary": "All PRs are ready for owner merge.",
            "next_action": "Review and merge PR #12650.",
        },
        context_text="Advance goal: polish workbench mobile viewport",
    )
    assert "**Action needed**" in en_stop
    assert "**Action required**\nReview and merge PR #12650." in en_stop

    ja_replan = _managed_answer(
        {
            "result_kind": "replan_required",
            "summary": "再計画を完了しました。",
            "next_action": "次のタスクを確認してください。",
        },
        context_text="目標：モバイル画面を改善する",
    )
    assert "**再計画済み**" in ja_replan
    assert "**次のステップ**" in ja_replan

    assert _managed_answer({"result_kind": "wait", "summary": "Waiting on CI.", "next_action": "Retry later."}) == "Waiting on CI."
    assert _managed_answer({"result_kind": "user_action_required", "summary": "", "next_action": ""}) == ""


def test_request_language_hint_reads_real_authority_model_input_and_ignores_english_boilerplate():
    from loopx.capabilities.native_chat.steward_turn_execution import _managed_answer, _request_language_hint

    # Real v1 native_request has no top-level task_context; extract_turn_authority places it under _model_input.
    v1_native_request = {"schema_version": "loopx_turn_host_request_v1", "turn_key": "sha256:abc", "work_contract": {}}
    v1_authority = {
        "_model_input": {
            "task_context": {
                "planning_horizon": {"core_goal": {"objective": "持续打磨 Loop Workbench 移动端首屏体验"}},
                "selected_todo": {"text": "补齐 i18n 日文 カタカナ 词条校验"},
                "interaction_contract": {
                    "agent_channel": {"primary_action": "Execute bounded delivery on the selected Todo and verify."}
                },
            }
        }
    }
    hint = _request_language_hint(v1_native_request, authority=v1_authority)
    assert hint == "持续打磨 Loop Workbench 移动端首屏体验"
    # Even when model outputs pure English prose and Todo mentions Japanese kana, Chinese Goal objective wins.
    rendered = _managed_answer(
        {
            "result_kind": "validated_progress",
            "summary": "Updated mobile header spacing.",
            "work_evidence": ["Line 1\nLine 2 collapsed"],
            "next_action": "Await review.",
        },
        context_text=hint,
    )
    assert rendered.startswith("**已推进**\n\nUpdated mobile header spacing.")
    assert "**关键产出**\n- Line 1 Line 2 collapsed" in rendered
    assert "**下一步**\nAwait review." in rendered

    # Fallback to selected_todo when core_goal objective is absent, still ignoring English primary_action boilerplate.
    todo_only_authority = {
        "_model_input": {
            "task_context": {
                "selected_todo": {"text": "修复移动端卡片溢出"},
                "interaction_contract": {"agent_channel": {"primary_action": "Continue bounded work segment."}},
            }
        }
    }
    assert _request_language_hint(v1_native_request, authority=todo_only_authority) == "修复移动端卡片溢出"

    # Real v0 turn_envelope fallback without pre-extracted authority.
    v0_request = {"turn_envelope": {"action": {"selected_todo": {"text": "目標の状態を確認する"}}}}
    assert _request_language_hint(v0_request) == "目標の状態を確認する"

    # Real POSIX thin-captured v1 Turn: projectThinCapturedModelContext offloads planning_horizon
    # out of _model_input["task_context"], leaving planning_horizon on top-level authority / work_contract.
    thin_offloaded_authority = {
        "planning_horizon": {"core_goal": {"objective": "持续打磨 Loop Workbench 移动端首屏体验"}},
        "_model_input": {
            "detail_ref": {"offloaded_pointers": ["/planning_horizon"]},
            "task_context": {
                "selected_todo": {"text": "补齐 i18n 日文 カタカナ 词条校验"},
                "interaction_contract": {
                    "agent_channel": {"primary_action": "Execute bounded delivery on the selected Todo and verify."}
                },
            },
        },
    }
    thin_hint = _request_language_hint(v1_native_request, authority=thin_offloaded_authority)
    assert thin_hint == "持续打磨 Loop Workbench 移动端首屏体验"
    kana_rendered = _managed_answer(
        {
            "result_kind": "validated_progress",
            "summary": "已完成词条校验。",
            "work_evidence": ["三语键数量一致"],
            "next_action": "等待复审。",
        },
        context_text=thin_hint,
    )
    assert kana_rendered.startswith("**已推进**\n\n已完成词条校验。")
    assert "**关键产出**" in kana_rendered
    assert "**下一步**" in kana_rendered

    # End-to-end real CLI `turn plan` -> build_loopx_turn_host_request -> complete_host_input -> extract_turn_authority.
    from copy import deepcopy
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
    from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
    from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
    from loopx.control_plane.turn_driver.host_candidate import complete_host_input, extract_turn_authority
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority
    from tests.control_plane.test_turn_host_decision_capture import _fixture_module

    with TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        tmp_path.chmod(0o700)
        fixture = _fixture_module()
        project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
        state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
        zh_state = state.read_text(encoding="utf-8").replace(
            "status: active\n",
            'status: active\nobjective: "持续打磨 Loop Workbench 移动端首屏体验"\n',
            1,
        )
        state.write_text(zh_state, encoding="utf-8")
        summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
        initialize_canonical_authority(
            runtime,
            fixture.GOAL_ID,
            build_todo_runtime_shadow_projection(
                goal_id=fixture.GOAL_ID,
                handoff_mode="soft_claim",
                todos=summary["agent_todos"]["items"],
            ),
            state_path=state,
            provider="sqlite",
        )
        code, plan = fixture._run_cli([
            "--registry", str(registry),
            "--runtime-root", str(runtime),
            "--format", "json",
            "turn", "plan",
            "--goal-id", fixture.GOAL_ID,
            "--agent-id", fixture.AGENT_ID,
            "--turn-instance-id", "thin-offload-lang-check",
            "--host", "generic-cli",
            "--iteration-context", "fresh",
            "--execution-mode", "isolated-headless",
            "--include-transaction-detail",
        ])
        assert code == 0, plan
        captured = prepare_turn_decision_capture(
            deepcopy(plan),
            journal_path=tmp_path / "turn" / "journal.json",
            decision=plan["work_contract"],
            existing_journal=False,
        )
        host_req = complete_host_input(build_loopx_turn_host_request(captured))
        real_auth = extract_turn_authority(host_req)
        assert "planning_horizon" not in real_auth.get("_model_input", {}).get("task_context", {})
        assert "/planning_horizon" in real_auth.get("_model_input", {}).get("detail_ref", {}).get("offloaded_pointers", [])
        real_hint = _request_language_hint(host_req, authority=real_auth)
        assert "持续打磨 Loop Workbench 移动端首屏体验" in real_hint
        assert _managed_answer(
            {"result_kind": "validated_progress", "summary": "Finished validation.", "next_action": "Await merge."},
            context_text=real_hint,
        ).startswith("**已推进**\n\nFinished validation.")

    # Legacy v0 authority (top-level core_goal without _model_input) and staged-replan offloaded replan_context.
    v0_auth = {"core_goal": {"objective": "持续打磨 Loop Workbench 移动端首屏体验"}, "selected_todo": {"text": "Run check"}}
    assert _request_language_hint({}, authority=v0_auth) == "持续打磨 Loop Workbench 移动端首屏体验"
    replan_auth = {
        "autonomous_replan_obligation": {
            "replan_context": {"core_goal": {"objective": "持续打磨 Loop Workbench 移动端首屏体验"}}
        },
        "_model_input": {"task_context": {"selected_todo": {"text": "Replan English Todo"}}},
    }
    assert _request_language_hint(v1_native_request, authority=replan_auth) == "持续打磨 Loop Workbench 移动端首屏体验"

    # Quoted foreign tokens inside an English or Chinese Goal objective must not hijack display headings.
    en_quoting_zh = 'Translate the user\'s button label “确认” and "取消" into English across the settings dialog'
    en_quoting_ja = "Replace legacy 「進捗あり」 badge text in the English release checklist"
    for en_hint in (en_quoting_zh, en_quoting_ja):
        en_rendered = _managed_answer(
            {"result_kind": "validated_progress", "summary": "Updated dialog copy.", "next_action": "Run smoke checks."},
            context_text=en_hint,
        )
        assert en_rendered.startswith("**Progress**\n\nUpdated dialog copy."), en_rendered
        assert "**Next step**\nRun smoke checks." in en_rendered

    zh_quoting_ja = "把日文词条「進捗あり」和 `カタカナ` 校验收敛到统一多语言字典并补齐单测"
    zh_rendered = _managed_answer(
        {"result_kind": "validated_progress", "summary": "已完成字典收敛。", "next_action": "继续回归测试。"},
        context_text=zh_quoting_ja,
    )
    assert zh_rendered.startswith("**已推进**\n\n已完成字典收敛。"), zh_rendered
    assert "**下一步**\n继续回归测试。" in zh_rendered

    ja_with_en = "Loop Workbench のモバイル画面で「Progress」表示の状態を確認する"
    ja_rendered = _managed_answer(
        {"result_kind": "validated_progress", "summary": "表示を確認しました。", "next_action": "レビュー待ち。"},
        context_text=ja_with_en,
    )
    assert ja_rendered.startswith("**進捗あり**\n\n表示を確認しました。"), ja_rendered


def test_original_progress_summary_is_a_bounded_typed_host_field():
    from loopx.capabilities.native_chat.managed_progress import _original_summary

    host = {"turn_key": "same", "schema_version": "loopx_turn_result_v0", "result_kind": "validated_progress",
            "summary": "Published the first check.", "next_action": "This stays private."}
    assert _original_summary({"host_result": host}, "same") == host["summary"]
    for change in ({"turn_key": "different"}, {"schema_version": "unknown"}, {"result_kind": "wait"},
                   {"summary": None}, {"summary": {}}, {"summary": " "}, {"summary": "x" * 401},
                   {"summary": "Unprintable\x00answer"}, {"summary": str(Path("/") / "home" / "sample" / "notes")}):
        assert _original_summary({"host_result": {**host, **change}}, "same") is None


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
        if op == "turn.history":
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
    assert store.load_turn(sid, "failed")["sse_reconnect_count"] == 9
