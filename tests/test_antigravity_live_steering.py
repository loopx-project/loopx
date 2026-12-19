"""End-to-end and unit tests for AntigravityAdapter (antigravity_ls) mid-turn live steering."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import threading
from typing import Any, Callable, cast

import pytest
from test_antigravity_steward_adapter import language_server  # noqa: F401
from test_lark_private_conversations import _private_mention_event
from test_native_steward_private import steward

from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
from loopx.capabilities.native_chat.queued_admission import reconcile_steering_delivery
from loopx.chat.endpoint_catalog import builtin_chat_endpoints
from loopx.chat_agent import CodexChatAgentError
from loopx.extensions.lark.conversation_identity import identity_ref


def _new_adapter(
    tmp_path: Path,
    ls_state: dict[str, Any],
    *,
    runtime_profile: str = "trusted_owner",
) -> AntigravityAdapter:
    return AntigravityAdapter(
        work_dir=tmp_path,
        objective="Verify Antigravity live mid-turn steering",
        cascade_id="synthetic-cascade",
        ls_url=str(ls_state["url"]),
        csrf_token="synthetic-csrf-token",
        model_id="gemini-4-argon-high",
        model_placeholder="MODEL_PLACEHOLDER_M417",
        reasoning_effort="high",
        runtime_profile=runtime_profile,
    )


def test_antigravity_adapter_and_endpoint_catalog_advertise_live_steering(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, language_server: dict[str, Any]  # noqa: F811
) -> None:
    adapter = _new_adapter(tmp_path, language_server)
    assert adapter.capabilities() == {
        "adapter_kind": "antigravity_ls",
        "streaming": True,
        "resume": True,
        "interrupt": True,
        "steering": True,
    }
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.antigravity_adapter.probe_antigravity_endpoint",
        lambda env=None: (True, "antigravity-ls", "http://127.0.0.1:0"),
    )
    rows = {
        row["agent_id"]: row
        for row in builtin_chat_endpoints(
            codex_bin="missing-codex",
            claude_bin="missing-claude",
            kiro_cli_bin="missing-kiro",
            runtime_root=tmp_path,
        )
    }
    assert rows["antigravity"]["steering"] is True
    assert rows["codex"]["steering"] is True


@pytest.mark.parametrize("runtime_profile", ["trusted_owner", "restricted"])
def test_antigravity_adapter_steers_running_turn_and_records_rollover_history(
    tmp_path: Path, language_server: dict[str, Any], runtime_profile: str  # noqa: F811
) -> None:
    adapter = _new_adapter(tmp_path, language_server, runtime_profile=runtime_profile)
    language_server["mode"] = "running"
    steered_event = threading.Event()
    language_server["steered_event"] = steered_event

    started_turn_id: list[str] = []
    started_ready = threading.Event()
    result_box: dict[str, Any] = {}
    error_box: list[BaseException] = []

    def on_event(kind: str, payload: dict[str, Any]) -> None:
        if kind == "turn.started":
            started_turn_id.append(str(payload["upstream_turn_id"]))
            started_ready.set()

    def run_turn() -> None:
        try:
            result_box["parsed"] = adapter.start_turn("Analyze current module", on_event)
        except BaseException as exc:  # pragma: no cover - surfaced below
            error_box.append(exc)

    worker = threading.Thread(target=run_turn, daemon=True)
    worker.start()
    assert started_ready.wait(5)
    assert language_server["sent"].wait(5)

    turn_id = started_turn_id[0]
    delivery = adapter.steer_turn(
        "Also include shortcut swap verification",
        turn_id,
        "client-msg-1",
    )
    assert delivery == {"landed": "steered", "delivery_mode": "mid_turn_steer"}
    assert steered_event.wait(5)

    readback = adapter.steering_delivery_readback(turn_id, start_step_index=0)
    assert readback == [
        {
            "turnId": turn_id,
            "item": {
                "type": "userMessage",
                "clientId": None,
                "content": [{"type": "text", "text": "Also include shortcut swap verification"}],
            },
        }
    ]

    language_server["mode"] = "complete"
    worker.join(timeout=10)
    assert not worker.is_alive()
    assert error_box == []
    assert "steered: Also include shortcut swap verification" in str(
        result_box["parsed"]["message"]
    )
    history_contents = [item["content"] for item in adapter._recent_history]
    assert "Analyze current module" in history_contents
    assert "Also include shortcut swap verification" in history_contents


def test_antigravity_restricted_mode_still_rejects_unsolicited_external_user_input(
    tmp_path: Path, language_server: dict[str, Any]  # noqa: F811
) -> None:
    adapter = _new_adapter(tmp_path, language_server, runtime_profile="restricted")
    sent_prompt = adapter._build_turn_prompt("Check read-only invariant")
    exec_id = "exec-restricted-unsolicited"
    language_server["frames"] = [
        {
            "at": 1.0,
            "status": "CASCADE_RUN_STATUS_IDLE",
            "steps": [
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:00Z",
                        "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 0},
                    },
                    "userInput": {"items": [{"text": sent_prompt}]},
                },
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:02Z",
                        "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 1},
                    },
                    "userInput": {"items": [{"text": "External IDE injected prompt"}]},
                },
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:05Z",
                        "source": "CORTEX_STEP_SOURCE_MODEL",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 2},
                    },
                    "plannerResponse": {
                        "response": 'Done.\n\n<loopx-review-json>{"message":"","proposals":[],"context_handoff":null,"gate":null}</loopx-review-json>',
                        "stopReason": "STOP_REASON_STOP_PATTERN",
                    },
                },
            ],
        }
    ]
    with pytest.raises(CodexChatAgentError) as exc_info:
        adapter.start_turn("Check read-only invariant")
    assert exc_info.value.error_code == "upstream_transport_failure"


def test_antigravity_stream_filter_resets_after_mid_turn_steered_user_input(
    tmp_path: Path, language_server: dict[str, Any]  # noqa: F811
) -> None:
    adapter = _new_adapter(tmp_path, language_server, runtime_profile="trusted_owner")
    sent_prompt = adapter._build_turn_prompt("Draft response")
    exec_id = "exec-stream-reset"
    pre_steer_partial = (
        'Initial answer.\n<loopx-review-json>{"message":"","proposals":[],"context_handoff":null,"gate":null}'
    )
    post_steer_final = (
        'Revised post-steer answer.\n\n<loopx-review-json>{"message":"","proposals":[],"context_handoff":null,"gate":null}</loopx-review-json>'
    )
    language_server["frames"] = [
        {
            "at": 1.0,
            "status": "CASCADE_RUN_STATUS_RUNNING",
            "steps": [
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:00Z",
                        "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 0},
                    },
                    "userInput": {"items": [{"text": sent_prompt}]},
                },
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_CANCELED",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:01Z",
                        "source": "CORTEX_STEP_SOURCE_MODEL",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 1},
                    },
                    "plannerResponse": {"response": pre_steer_partial},
                },
            ],
        },
        {
            "at": 2.0,
            "status": "CASCADE_RUN_STATUS_IDLE",
            "steps": [
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:00Z",
                        "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 0},
                    },
                    "userInput": {"items": [{"text": sent_prompt}]},
                },
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_CANCELED",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:01Z",
                        "source": "CORTEX_STEP_SOURCE_MODEL",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 1},
                    },
                    "plannerResponse": {"response": pre_steer_partial},
                },
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:02Z",
                        "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                        "executionId": exec_id,
                        "isInterruptingStep": True,
                        "sourceTrajectoryStepInfo": {"stepIndex": 2},
                    },
                    "userInput": {"items": [{"text": "Revise the conclusion"}]},
                },
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-19T07:00:04Z",
                        "source": "CORTEX_STEP_SOURCE_MODEL",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": 3},
                    },
                    "plannerResponse": {
                        "response": post_steer_final,
                        "stopReason": "STOP_REASON_STOP_PATTERN",
                    },
                },
            ],
        },
    ]
    deltas: list[str] = []
    parsed = adapter.start_turn(
        "Draft response",
        lambda kind, payload: deltas.append(str(payload.get("text") or ""))
        if kind == "answer.delta"
        else None,
    )
    assert parsed["message"] == "Revised post-steer answer."
    assert "Revised post-steer answer." in "".join(deltas)


def test_antigravity_steer_turn_rejects_idle_mismatched_or_isolated_states(
    tmp_path: Path, language_server: dict[str, Any]  # noqa: F811
) -> None:
    adapter = _new_adapter(tmp_path, language_server)
    with pytest.raises(ValueError):
        adapter.steer_turn("", "agy_turn_1")
    with pytest.raises(CodexChatAgentError) as inactive_err:
        adapter.steer_turn("Late steer", "agy_turn_1")
    assert inactive_err.value.error_code == "steer_turn_mismatch"

    # Simulate an active turn whose cascade already transitioned to IDLE right before steer_turn ran.
    adapter._active_turn_id = "agy_turn_live"
    adapter._active_cascade_id = "synthetic-cascade"
    adapter._active_start_step_index = 0
    language_server["active"] = False
    language_server["mode"] = "complete"
    before_calls = [m for m, _ in language_server["calls"] if m == "SendUserCascadeMessage"]
    with pytest.raises(CodexChatAgentError) as idle_err:
        adapter.steer_turn("Too late steer", "agy_turn_live")
    assert idle_err.value.error_code == "steer_turn_mismatch"
    after_calls = [m for m, _ in language_server["calls"] if m == "SendUserCascadeMessage"]
    assert after_calls == before_calls


def test_private_steward_antigravity_mention_steers_active_turn_and_recovers_uncertain_receipt(
    tmp_path: Path, language_server: dict[str, Any]  # noqa: F811
) -> None:
    unwrapped_steward = cast(Callable[[Path], Any], getattr(steward, "__wrapped__"))
    fixture = unwrapped_steward(tmp_path)
    store, runtime, provider, transport, binding, _, _ = next(fixture)
    typed_mention_event = cast(Callable[[Any, str, str, str], dict[str, Any]], _private_mention_event)
    with closing(fixture):
        binding = transport.bindings.configure(
            transport_ref="steward-app",
            project_ref=binding["project_ref"],
            executor_endpoint_id="antigravity",
            context_kind="steward",
        )
        language_server["mode"] = "running"
        steered_event = threading.Event()
        language_server["steered_event"] = steered_event

        first_event = typed_mention_event(
            provider,
            "steward-app",
            "topic-live-steer-1",
            "Check current Fast-Lane PR monitor status.",
        )
        assert transport.admit("steward-app", first_event)["status"] == "durably_accepted"
        first_ref = identity_ref(binding["provider_ref"], first_event["message_id"])
        first_row = transport.core.read_request(first_ref)
        sid = str(first_row["session_id"])
        tid1 = str(first_row["turn_id"])

        assert language_server["sent"].wait(10)
        active_session = store.load_session(sid)
        assert active_session is not None
        assert active_session["adapter_kind"] == "antigravity_ls"
        assert active_session["active_turn_id"] == tid1

        # Wait until turn.started persisted upstream_turn_id on tid1.
        deadline_turn = store.load_turn(sid, tid1)
        for _ in range(100):
            deadline_turn = store.load_turn(sid, tid1)
            if (deadline_turn or {}).get("upstream_turn_id"):
                break
            threading.Event().wait(0.02)
        assert (deadline_turn or {}).get("upstream_turn_id")

        follow_event = typed_mention_event(
            provider,
            "steward-app",
            "topic-live-steer-2",
            "Same account is fine as long as review agent identity is explicit.",
        )
        follow_msg = provider.messages[follow_event["message_id"]]
        follow_msg["root_id"] = first_event["message_id"]
        follow_msg["parent_id"] = first_event["message_id"]
        follow_event["root_id"] = first_event["message_id"]
        follow_event["parent_id"] = first_event["message_id"]

        assert transport.admit("steward-app", follow_event)["status"] == "command_recorded"
        assert steered_event.wait(5)
        follow_ref = identity_ref(binding["provider_ref"], follow_event["message_id"])
        follow_row = transport.core.read_request(follow_ref)
        assert follow_row["status"] == "command_completed"
        assert follow_row["session_id"] == sid
        assert follow_row["mention_capture"]["target_turn_id"] == tid1
        assert follow_row["mention_delivery"] == {"action": "delivered", "target_turn_id": tid1}
        assert store.queued_turns(sid) == []

        # Also verify crash-recovery reconciliation via Antigravity trajectory readback:
        # inject a second steered step on LS alongside a pending ingress receipt (without `landed`),
        # and confirm `reconcile_steering_delivery` settles it from GetCascadeTrajectorySteps without resending!
        upstream_tid = str((store.load_turn(sid, tid1) or {})["upstream_turn_id"])
        language_server["inputs"][-1]["steered"].append(
            {
                "text": "Recovered mid-crash steering instruction.",
                "created_at": "2026-12-19T07:10:00Z",
            }
        )
        pending_receipt, _ = store.create_ingress_receipt(
            sid,
            client_ingress_id="crash-steer-1",
            mode="live_steering",
            message="Recovered mid-crash steering instruction.",
            expected_turn_id=tid1,
        )
        store.update_ingress_receipt(
            sid,
            "crash-steer-1",
            native_steering={
                "adapter_kind": "antigravity_ls",
                "local_turn_id": tid1,
                "thread_id": "synthetic-cascade",
                "turn_id": upstream_tid,
                "client_message_id": "loopx-steer-crash-1",
                "start_step_index": 0,
                "queued_turn_id": None,
                "origin": "lark",
            },
        )
        latest_session = store.load_session(sid)
        assert latest_session is not None
        reconciled = reconcile_steering_delivery(
            runtime,
            latest_session,
            store.steering_receipt(sid, "crash-steer-1"),
        )
        assert reconciled is not None and reconciled["turn_id"] == tid1
        settled_receipt = store.steering_receipt(sid, "crash-steer-1")
        assert settled_receipt is not None and settled_receipt["status"] == "delivered"

        language_server["mode"] = "complete"
        done1 = runtime.wait_for_turn(session_id=sid, turn_id=tid1, timeout_sec=15)
        assert done1["status"] == "completed"
        assert "Same account is fine" in str(done1["response"]["message"])
        assert "Recovered mid-crash steering instruction." in str(done1["response"]["message"])
