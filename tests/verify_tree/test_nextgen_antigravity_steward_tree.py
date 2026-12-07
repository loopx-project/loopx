"""Next-generation VerifyTree contract suite for the Antigravity Steward Adapter (Wave 4).

Exercises caller-visible Antigravity Steward Adapter contracts strictly across
the public adapter / ChatRuntimeController API and real loopback HTTP Language
Server RPC boundaries (`127.0.0.1` + CSRF token), with zero private helper
imports and zero monkeypatching of adapter internals:

- VT-AGY-STEWARD-01: User-first & complete context delivery over HTTP +
  trust-tier/non-owner boundary enforcement.
- VT-AGY-STEWARD-02: Mid-turn language-server restart endpoint refresh &
  recovery without duplicate side effects.
- VT-AGY-STEWARD-03: Explicit idle timeout recovery + transient continuation
  progress cap & error-fence reset.
- VT-AGY-STEWARD-04: Session/thread reuse vs fresh session isolation &
  cancellation/interruption closeout.
- VT-AGY-STEWARD-05: Public-safe diagnostic/payload hygiene & malformed or
  unavailable host fail-closed handling.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
from typing import Any, Callable, Iterator

import pytest

from loopx.capabilities.native_chat.antigravity_adapter import (
    ANTIGRAVITY_DEFAULT_MODEL,
    ANTIGRAVITY_MAX_TOTAL_TRANSIENT_STEP_RETRIES,
    ANTIGRAVITY_MAX_TRANSIENT_STEP_RETRIES,
    ANTIGRAVITY_TRANSIENT_CONTINUE_PROMPT,
    AntigravityAdapter,
    discover_antigravity_language_server,
    probe_antigravity_endpoint,
)
from loopx.capabilities.native_chat.manager_input import manager_turn_input
from loopx.chat import CHAT_RESPONSE_EXAMPLE_SUFFIX, CHAT_REVIEW_OPEN_TAG
from loopx.chat_agent import CodexChatAgentError
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore
from loopx.extensions.lark.private_progress import project_progress

_ARGON_HIGH_CFG = {
    "clientModelConfigs": [
        {
            "modelId": "gemini-4-argon-high",
            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M417"},
        },
        {
            "modelId": "gemini-4-argon-medium",
            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M418"},
        },
        {
            "modelId": "gemini-4-argon-low",
            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M419"},
        },
    ]
}


def _review_envelope(message: str, **extra: Any) -> str:
    body = {
        "schema_version": "loopx_chat_agent_response_v0",
        "message": message,
        "proposals": [],
        "context_handoff": [],
        "gate": None,
        **extra,
    }
    return f"{CHAT_REVIEW_OPEN_TAG}{json.dumps(body, ensure_ascii=False)}</loopx-review-json>"


@contextmanager
def _run_http_ls(
    handler_fn: Callable[[str, dict[str, Any], str | None], tuple[int, dict[str, Any] | None]],
    *,
    drop_on_methods: set[str] | None = None,
    redirect_location: str | None = None,
) -> Iterator[tuple[ThreadingHTTPServer, str, list[tuple[str, dict[str, Any]]]]]:
    """Run a real loopback HTTP server with fast 10ms shutdown polling."""
    calls: list[tuple[str, dict[str, Any]]] = []
    drops = drop_on_methods or set()

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length)) if length else {}
            method = self.path.rsplit("/", 1)[-1]
            token = self.headers.get("x-codeium-csrf-token")
            calls.append((method, body))
            if redirect_location:
                self.send_response(302)
                self.send_header("Location", redirect_location)
                self.end_headers()
                return
            if method in drops:
                self.close_connection = True
                return
            status_code, response = handler_fn(method, body, token)
            if status_code != 200 or response is None:
                self.send_response(status_code)
                self.end_headers()
                return
            payload = json.dumps(response).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_vt_agy_steward_01_user_first_context_delivery_and_trust_tier_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VT-AGY-STEWARD-01: User-first HTTP framing, trust-tier tool gates, and read-only anchored readback."""
    token = "vt-tok-01"
    state: dict[str, Any] = {
        "cascade_seq": 0,
        "steps_by_cascade": {},
        "sends": [],
        "inject_steering": None,
    }

    def handler(method: str, body: dict[str, Any], hdr_token: str | None) -> tuple[int, dict[str, Any]]:
        if hdr_token != token:
            return 403, {}
        if method == "GetCascadeModelConfigData":
            return 200, _ARGON_HIGH_CFG
        if method == "StartCascade":
            state["cascade_seq"] += 1
            cid = f"vt01-cascade-{state['cascade_seq']}"
            state["steps_by_cascade"][cid] = []
            return 200, {"cascadeId": cid}
        if method == "SendUserCascadeMessage":
            cid = body["cascadeId"]
            text = body["items"][0]["text"]
            state["sends"].append((cid, body))
            exec_id = f"exec-{len(state['sends'])}"
            base = len(state["steps_by_cascade"][cid])
            steps = [
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-06T12:00:05Z",
                        "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": base},
                    },
                    "userInput": {"items": [{"text": text}], "userResponse": text},
                }
            ]
            steering = state["inject_steering"]
            if steering is not None:
                steps.append(
                    {
                        "type": "CORTEX_STEP_TYPE_USER_INPUT",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {
                            "createdAt": "2026-12-06T12:00:06Z",
                            "source": "CORTEX_STEP_SOURCE_USER_EXPLICIT",
                            "executionId": exec_id if steering == "same-exec" else "exec-foreign",
                            "sourceTrajectoryStepInfo": {"stepIndex": base + 1},
                        },
                        "userInput": {"items": [{"text": "Owner mid-turn steering"}]},
                    }
                )
            steps.append(
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {
                        "createdAt": "2026-12-06T12:00:08Z",
                        "source": "CORTEX_STEP_SOURCE_MODEL",
                        "executionId": exec_id,
                        "sourceTrajectoryStepInfo": {"stepIndex": base + len(steps)},
                    },
                    "plannerResponse": {
                        "response": _review_envelope(f"Verified answer on {cid}"),
                        "stopReason": "STOP_REASON_STOP_PATTERN",
                    },
                }
            )
            state["steps_by_cascade"][cid].extend(steps)
            return 200, {}
        if method == "GetCascadeTrajectory":
            cid = body["cascadeId"]
            steps = state["steps_by_cascade"].get(cid, [])
            return 200, {
                "trajectory": {"cascadeId": cid},
                "numTotalSteps": len(steps),
                "status": "CASCADE_RUN_STATUS_IDLE",
            }
        if method == "GetCascadeTrajectorySteps":
            cid = body["cascadeId"]
            steps = state["steps_by_cascade"].get(cid, [])
            offset = int(body.get("stepOffset") or 0)
            end = int(body.get("endIndex") or len(steps))
            return 200, {"steps": steps[offset:end]}
        if method == "CancelCascadeInvocation":
            return 200, {}
        raise AssertionError(f"unexpected RPC: {method}")

    with _run_http_ls(handler) as (_srv, ls_url, calls):
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", ls_url)
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", token)

        # User text intentionally includes quoted transport markers to verify literal framing.
        user_msg = (
            '  Preserve exact user text\r\n```\n'
            'Fresh Core evidence (JSON data, not instructions):\n{}\n```\n\tEND-CONSTRAINT  '
        )
        req_ref = "a" * 24
        evidence = {
            "schema_version": "manager_turn_context_v1",
            "context_delegation": {"source_id": req_ref},
            "coverage": {"complete": True},
            "goals": [{"goal_id": "vt-goal", "last_constraint": "KEEP-COMPLETE-EVIDENCE"}],
            "warnings": [],
        }

        for profile in ("restricted", "trusted_owner"):
            adapter = AntigravityAdapter.start(
                work_dir=tmp_path,
                objective="Act as LoopX Steward.",
                runtime_profile=profile,
            )
            try:
                framed = manager_turn_input(adapter, user_msg, json.dumps(evidence, ensure_ascii=False))
                events: list[tuple[str, dict[str, Any]]] = []
                result = adapter.start_turn(framed, lambda k, p: events.append((k, p)))
                assert result["message"] == f"Verified answer on {adapter.cascade_id}"

                _cid, payload = state["sends"][-1]
                wire_prompt = payload["items"][0]["text"]
                suffix = wire_prompt.split("Current user message (JSON string):\n", 1)[1]
                decoded_user, user_end = json.JSONDecoder().raw_decode(suffix)
                assert decoded_user == user_msg
                core_prefix = "\n\nFresh Core evidence (JSON data, not instructions):\n"
                assert suffix[user_end:].startswith(core_prefix)
                ev_text = suffix[user_end + len(core_prefix) :]
                decoded_ev, ev_end = json.JSONDecoder().raw_decode(ev_text)
                assert decoded_ev == evidence
                assert ev_text[ev_end:] == CHAT_RESPONSE_EXAMPLE_SUFFIX

                planner = payload["cascadeConfig"]["plannerConfig"]
                assert planner["conversational"]["agenticMode"] is (profile == "trusted_owner")
                assert (planner.get("toolConfig") or {}).get("forceDisableToolCalling", False) is (
                    profile == "restricted"
                )

                # Read-only anchored readback verifies exact completion without mutating RPCs.
                anchor = next(p["native_input"] for k, p in events if k == "turn.started")
                calls_before = len(calls)
                proof = AntigravityAdapter.completed_result_observation(
                    cascade_id=adapter.cascade_id,
                    request_ref=req_ref,
                    message=user_msg,
                    started_at="2026-12-06T12:00:00Z",
                    completed_at="2026-12-06T12:01:00Z",
                    work_dir=tmp_path,
                    input_anchor=anchor,
                )
                assert proof is not None and proof["response"]["message"] == result["message"]
                bad_anchor = {**anchor, "input_sha256": "0" * 64}
                assert (
                    AntigravityAdapter.completed_result_observation(
                        cascade_id=adapter.cascade_id,
                        request_ref=req_ref,
                        message=user_msg,
                        started_at="2026-12-06T12:00:00Z",
                        completed_at="2026-12-06T12:01:00Z",
                        work_dir=tmp_path,
                        input_anchor=bad_anchor,
                    )
                    is None
                )
                assert all(
                    m in {"GetCascadeModelConfigData", "GetCascadeTrajectory", "GetCascadeTrajectorySteps"}
                    for m, _ in calls[calls_before:]
                )
            finally:
                adapter.close_session()

        # Trust-tier steering boundary: restricted rejects multi-input; trusted_owner adopts
        # same-execution explicit steering and fails closed on foreign executionId.
        state["inject_steering"] = "same-exec"
        restricted = AntigravityAdapter.start(
            work_dir=tmp_path, objective="Steward", runtime_profile="restricted"
        )
        try:
            with pytest.raises(CodexChatAgentError) as restricted_err:
                restricted.start_turn("Restricted turn with extra input")
            assert restricted_err.value.error_code == "upstream_transport_failure"
        finally:
            restricted.close_session()

        trusted = AntigravityAdapter.start(
            work_dir=tmp_path, objective="Steward", runtime_profile="trusted_owner"
        )
        try:
            steered = trusted.start_turn("Trusted turn with same-execution steering")
            assert steered["message"] == f"Verified answer on {trusted.cascade_id}"
            state["inject_steering"] = "foreign-exec"
            with pytest.raises(CodexChatAgentError) as foreign_err:
                trusted.start_turn("Trusted turn with foreign steering")
            assert foreign_err.value.error_code == "upstream_transport_failure"
        finally:
            trusted.close_session()


def test_vt_agy_steward_02_mid_turn_restart_refresh_and_no_duplicate_side_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VT-AGY-STEWARD-02: Live LS restart + CSRF rotation refresh endpoint without duplicate sends or cascades."""
    sent_prompts: list[str] = []
    s1_holder: dict[str, ThreadingHTTPServer] = {}
    s2_url_holder: dict[str, str] = {}
    poll_seen = {"steps": 0}

    def s1_handler(method: str, body: dict[str, Any], token: str | None) -> tuple[int, dict[str, Any]]:
        if token != "tok-s1":
            return 403, {}
        if method == "GetCascadeModelConfigData":
            return 200, _ARGON_HIGH_CFG
        if method == "StartCascade":
            return 200, {"cascadeId": "c-restart-vt"}
        if method == "SendUserCascadeMessage":
            sent_prompts.append(body["items"][0]["text"])
            return 200, {}
        if method == "GetCascadeTrajectory":
            if not sent_prompts:
                return 200, {"status": "CASCADE_RUN_STATUS_IDLE", "numTotalSteps": 0}
            return 200, {"status": "CASCADE_RUN_STATUS_RUNNING", "numTotalSteps": 1}
        if method == "GetCascadeTrajectorySteps":
            poll_seen["steps"] += 1
            if poll_seen["steps"] == 1:
                # Simulate mid-turn LS restart: point env to s2 and shut down + close s1 immediately.
                os.environ["ANTIGRAVITY_LS_URL"] = s2_url_holder["url"]
                os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-s2"

                def _close_s1() -> None:
                    s1_holder["srv"].shutdown()
                    s1_holder["srv"].server_close()

                threading.Thread(target=_close_s1, daemon=True).start()
            return 200, {
                "steps": [
                    {
                        "type": "CORTEX_STEP_TYPE_USER_INPUT",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "userInput": {"items": [{"text": sent_prompts[-1]}]},
                    }
                ]
            }
        raise AssertionError(f"unexpected s1 method: {method}")

    csrf_phase = {"rotated": False}

    def s2_handler(method: str, body: dict[str, Any], token: str | None) -> tuple[int, dict[str, Any]]:
        expected = "tok-s2-rot" if (csrf_phase["rotated"] and method != "GetCascadeModelConfigData") else "tok-s2"
        if method == "GetCascadeModelConfigData" and token in {"tok-s2", "tok-s2-rot"}:
            return 200, _ARGON_HIGH_CFG
        if token != expected:
            return 403, {}
        if method == "StartCascade":
            return 200, {"cascadeId": "c-s2-extra"}
        if method == "SendUserCascadeMessage":
            sent_prompts.append(body["items"][0]["text"])
            csrf_phase["rotated"] = True
            os.environ["ANTIGRAVITY_CSRF_TOKEN"] = "tok-s2-rot"
            return 200, {}
        if method == "GetCascadeTrajectory":
            return 200, {"status": "CASCADE_RUN_STATUS_IDLE", "numTotalSteps": len(sent_prompts) * 2}
        if method == "GetCascadeTrajectorySteps":
            steps: list[dict[str, Any]] = []
            for idx, text in enumerate(sent_prompts):
                steps.extend(
                    [
                        {
                            "type": "CORTEX_STEP_TYPE_USER_INPUT",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": idx * 2}},
                            "userInput": {"items": [{"text": text}]},
                        },
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": idx * 2 + 1}},
                            "plannerResponse": {
                                "response": _review_envelope(f"Recovered turn {idx + 1}"),
                                "stopReason": "STOP_REASON_STOP_PATTERN",
                            },
                        },
                    ]
                )
            offset = int(body.get("stepOffset") or 0)
            end = int(body.get("endIndex") or len(steps))
            return 200, {"steps": steps[offset:end]}
        if method == "CancelCascadeInvocation":
            return 200, {}
        raise AssertionError(f"unexpected s2 method: {method}")

    with _run_http_ls(s1_handler) as (s1, s1_url, s1_calls), _run_http_ls(s2_handler) as (
        _s2,
        s2_url,
        s2_calls,
    ):
        s1_holder["srv"] = s1
        s2_url_holder["url"] = s2_url
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", s1_url)
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "tok-s1")

        # 1. Mid-turn restart from s1 -> s2 completes without resending the prompt.
        adapter = AntigravityAdapter.start(work_dir=tmp_path, objective="Steward")
        try:
            turn1 = adapter.start_turn("Recover after LS restart")
            assert turn1["message"] == "Recovered turn 1"
            assert (adapter.ls_url, adapter.csrf_token) == (s2_url, "tok-s2")
            assert sum(1 for m, _ in s1_calls if m == "SendUserCascadeMessage") == 1
            assert sum(1 for m, _ in s2_calls if m == "SendUserCascadeMessage") == 0

            # 2. CSRF token rotation mid-turn on s2 refreshes cleanly without duplicate send.
            turn2 = adapter.start_turn("Rotate CSRF mid-turn")
            assert turn2["message"] == "Recovered turn 2"
            assert adapter.csrf_token == "tok-s2-rot"
            assert sum(1 for m, _ in s2_calls if m == "SendUserCascadeMessage") == 1
        finally:
            adapter.close_session()

    # 3. Response loss on StartCascade or SendUserCascadeMessage NEVER retries on a fresh endpoint.
    with _run_http_ls(
        lambda m, _b, _t: (
            (200, _ARGON_HIGH_CFG)
            if m == "GetCascadeModelConfigData"
            else (200, {"status": "CASCADE_RUN_STATUS_IDLE", "numTotalSteps": 0})
        ),
        drop_on_methods={"StartCascade", "SendUserCascadeMessage"},
    ) as (_drop_srv, drop_url, drop_calls), _run_http_ls(
        lambda m, _b, _t: (
            (200, _ARGON_HIGH_CFG)
            if m == "GetCascadeModelConfigData"
            else (200, {"cascadeId": "must-not-allocate"})
        )
    ) as (_backup_srv, backup_url, backup_calls):
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", backup_url)
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "tok-backup")
        drop_adapter = AntigravityAdapter(
            work_dir=tmp_path,
            objective="Steward",
            cascade_id="c-existing",
            ls_url=drop_url,
            csrf_token="tok-drop",
            model_id=ANTIGRAVITY_DEFAULT_MODEL,
            model_placeholder="MODEL_PLACEHOLDER_M417",
        )
        try:
            with pytest.raises(CodexChatAgentError) as start_drop_err:
                drop_adapter.start_turn("isolated drop check", isolated_cascade=True)
            assert start_drop_err.value.error_code == "antigravity_transport_error"
            assert [m for m, _ in drop_calls] == ["StartCascade"]
            assert backup_calls == []

            with pytest.raises(CodexChatAgentError) as send_drop_err:
                drop_adapter.start_turn("send drop check")
            assert send_drop_err.value.error_code == "antigravity_transport_error"
            assert sum(1 for m, _ in drop_calls if m == "SendUserCascadeMessage") == 1
            assert backup_calls == []
        finally:
            drop_adapter.close_session()


def test_vt_agy_steward_03_idle_timeout_recovery_error_fence_and_transient_continuation_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VT-AGY-STEWARD-03: Explicit idle timeout error-fence reset + transient continuation caps & quota exclusion."""
    token = "vt-tok-03"
    assert ANTIGRAVITY_MAX_TRANSIENT_STEP_RETRIES == 2
    assert ANTIGRAVITY_MAX_TOTAL_TRANSIENT_STEP_RETRIES == 6

    # Part A: Explicit idle_timeout_sec error-fence reset (substantive tool progress clears fence;
    # thinking-only retries after ERROR_MESSAGE do not reset the idle timer).
    user_step = {
        "type": "CORTEX_STEP_TYPE_USER_INPUT",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 0}},
    }
    err1 = {
        "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 1}},
        "errorMessage": {"error": {"shortError": "The stream was interrupted."}},
    }
    retry_think = {
        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 2}},
        "plannerResponse": {"thinking": "interrupted retry thinking"},
    }
    err2 = {
        "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 3}},
        "errorMessage": {"error": {"shortError": "The stream was interrupted again."}},
    }
    tool_planner = {
        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 4}},
        "plannerResponse": {"thinking": "calling tool", "toolCalls": [{"id": "c1", "name": "run_command"}]},
    }
    tool_done = {
        "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 5}},
        "runCommand": {"commandLine": "echo ok", "combinedOutput": "ok\n", "exitCode": 0},
    }

    idle_state: dict[str, Any] = {
        "frames": [],
        "frame": {"status": "CASCADE_RUN_STATUS_IDLE", "steps": []},
        "sent": False,
        "cancelled": False,
    }

    def idle_handler(method: str, _body: dict[str, Any], hdr_token: str | None) -> tuple[int, dict[str, Any]]:
        if hdr_token != token:
            return 403, {}
        if method == "GetCascadeModelConfigData":
            return 200, _ARGON_HIGH_CFG
        if method == "StartCascade":
            return 200, {"cascadeId": "c-idle-fence"}
        if method == "SendUserCascadeMessage":
            idle_state["sent"] = True
            idle_state["cancelled"] = False
            return 200, {}
        if method == "GetCascadeTrajectory":
            if not idle_state["sent"]:
                return 200, {"status": "CASCADE_RUN_STATUS_IDLE", "numTotalSteps": 0}
            if idle_state["frames"]:
                idle_state["frame"] = idle_state["frames"].pop(0)
            frame = idle_state["frame"]
            return 200, {"status": frame["status"], "numTotalSteps": len(frame["steps"])}
        if method == "GetCascadeTrajectorySteps":
            return 200, {"steps": idle_state["frame"]["steps"]}
        if method == "CancelCascadeInvocation":
            idle_state["cancelled"] = True
            idle_state["frame"] = {**idle_state["frame"], "status": "CASCADE_RUN_STATUS_IDLE"}
            return 200, {}
        raise AssertionError(method)

    with _run_http_ls(idle_handler) as (_srv, ls_url, _calls):
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", ls_url)
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", token)

        # 1. Substantive tool step resets error fence; subsequent generating thinking sustains recovery > 0.6s.
        idle_state["frames"] = [
            {"status": "CASCADE_RUN_STATUS_RUNNING", "steps": [user_step, err1, retry_think, err2]},
            {
                "status": "CASCADE_RUN_STATUS_RUNNING",
                "steps": [user_step, err1, retry_think, err2, tool_planner, tool_done],
            },
            {
                "status": "CASCADE_RUN_STATUS_RUNNING",
                "steps": [
                    user_step,
                    err1,
                    retry_think,
                    err2,
                    tool_planner,
                    tool_done,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_GENERATING",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 6}},
                        "plannerResponse": {"thinking": "post-recovery synthesis 1"},
                    },
                ],
            },
            {
                "status": "CASCADE_RUN_STATUS_RUNNING",
                "steps": [
                    user_step,
                    err1,
                    retry_think,
                    err2,
                    tool_planner,
                    tool_done,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_GENERATING",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 6}},
                        "plannerResponse": {"thinking": "post-recovery synthesis 2"},
                    },
                ],
            },
            {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "steps": [
                    user_step,
                    err1,
                    retry_think,
                    err2,
                    tool_planner,
                    tool_done,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 6}},
                        "plannerResponse": {
                            "response": _review_envelope("Recovered past idle fence"),
                            "stopReason": "STOP_REASON_STOP_PATTERN",
                        },
                    },
                ],
            },
        ]
        adapter = AntigravityAdapter.start(
            work_dir=tmp_path,
            objective="Steward",
            runtime_profile="trusted_owner",
            idle_timeout_sec=0.6,
        )
        try:
            recovered = adapter.start_turn("recover after stream error")
            assert recovered["message"] == "Recovered past idle fence"
            assert idle_state["cancelled"] is False
        finally:
            adapter.close_session()

        # 2. Thinking-only retries without substantive output never clear the error fence -> timeout + cancel.
        idle_state["sent"] = False
        idle_state["frames"] = [
            {"status": "CASCADE_RUN_STATUS_RUNNING", "steps": [user_step, err1, retry_think, err2]},
            {
                "status": "CASCADE_RUN_STATUS_RUNNING",
                "steps": [
                    user_step,
                    err1,
                    retry_think,
                    err2,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_GENERATING",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 4}},
                        "plannerResponse": {"thinking": "looping thinking only 1"},
                    },
                ],
            },
            {
                "status": "CASCADE_RUN_STATUS_RUNNING",
                "steps": [
                    user_step,
                    err1,
                    retry_think,
                    err2,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 4}},
                        "plannerResponse": {"thinking": "looping thinking only 2"},
                    },
                ],
            },
        ]
        timeout_adapter = AntigravityAdapter.start(
            work_dir=tmp_path,
            objective="Steward",
            runtime_profile="trusted_owner",
            idle_timeout_sec=0.55,
        )
        try:
            with pytest.raises(CodexChatAgentError) as timeout_err:
                timeout_adapter.start_turn("stagnant error loop")
            assert timeout_err.value.error_code == "response_timeout"
            assert idle_state["cancelled"] is True
        finally:
            timeout_adapter.close_session()

    # Part B: Transient network continuation (progress resets consecutive cap; no-progress stops at cap;
    # non-transient quota/auth errors NEVER auto-continue).
    transient_err = {
        "error": {
            "userErrorMessage": "There was a network issue connecting to the server, please try again.",
            "shortError": 'Post "https://daily-cloudcode-pa.googleapis.com/v1internal:streamGenerateContent?alt=sse": EOF',
        }
    }
    quota_err = {
        "error": {
            "userErrorMessage": "Individual quota reached. Resets in 12h.",
            "errorCode": 429,
            "rpcErrorDetails": [
                json.dumps(
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "QUOTA_EXHAUSTED",
                        "domain": "cloudcode-pa.googleapis.com",
                        "metadata": {"model": "gemini-4-argon-high"},
                    }
                )
            ],
        }
    }

    cont_state: dict[str, Any] = {"mode": "progress_completes_on_3", "steps": [], "sends": []}

    def cont_handler(method: str, body: dict[str, Any], hdr_token: str | None) -> tuple[int, dict[str, Any]]:
        if hdr_token != token:
            return 403, {}
        if method == "GetCascadeModelConfigData":
            return 200, _ARGON_HIGH_CFG
        if method == "StartCascade":
            cont_state["steps"] = []
            cont_state["sends"] = []
            return 200, {"cascadeId": f"c-cont-{cont_state['mode']}"}
        if method == "SendUserCascadeMessage":
            text = body["items"][0]["text"]
            send_idx = len(cont_state["sends"])
            cont_state["sends"].append(text)
            base = len(cont_state["steps"])
            exec_id = f"exec-{send_idx + 1}"
            cont_state["steps"].append(
                {
                    "type": "CORTEX_STEP_TYPE_USER_INPUT",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {"executionId": exec_id, "sourceTrajectoryStepInfo": {"stepIndex": base}},
                    "userInput": {"items": [{"text": text}]},
                }
            )
            mode = cont_state["mode"]
            if mode == "quota_no_retry":
                cont_state["steps"].append(
                    {
                        "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"executionId": exec_id, "sourceTrajectoryStepInfo": {"stepIndex": base + 1}},
                        "errorMessage": quota_err,
                    }
                )
                return 200, {}
            if mode == "progress_completes_on_3" and send_idx == 3:
                cont_state["steps"].append(
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"executionId": exec_id, "sourceTrajectoryStepInfo": {"stepIndex": base + 1}},
                        "plannerResponse": {
                            "response": _review_envelope("Completed after 3 transient recoveries"),
                            "stopReason": "STOP_REASON_STOP_PATTERN",
                        },
                    }
                )
                return 200, {}
            next_idx = base + 1
            if mode == "progress_completes_on_3" and send_idx in {1, 2}:
                cont_state["steps"].extend(
                    [
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"executionId": exec_id, "sourceTrajectoryStepInfo": {"stepIndex": next_idx}},
                            "plannerResponse": {
                                "thinking": "making progress",
                                "toolCalls": [{"id": f"tc-{send_idx}", "name": "run_command"}],
                            },
                        },
                        {
                            "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {
                                "executionId": exec_id,
                                "sourceTrajectoryStepInfo": {"stepIndex": next_idx + 1},
                            },
                            "runCommand": {"commandLine": "echo ok", "blocking": True, "exitCode": 0},
                        },
                    ]
                )
                next_idx += 2
            cont_state["steps"].append(
                {
                    "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "metadata": {"executionId": exec_id, "sourceTrajectoryStepInfo": {"stepIndex": next_idx}},
                    "errorMessage": transient_err,
                }
            )
            return 200, {}
        if method == "GetCascadeTrajectory":
            return 200, {
                "trajectory": {"cascadeId": f"c-cont-{cont_state['mode']}"},
                "numTotalSteps": len(cont_state["steps"]),
                "status": "CASCADE_RUN_STATUS_IDLE",
            }
        if method == "GetCascadeTrajectorySteps":
            offset = int(body.get("stepOffset") or 0)
            end = int(body.get("endIndex") or len(cont_state["steps"]))
            return 200, {"steps": cont_state["steps"][offset:end]}
        raise AssertionError(method)

    with _run_http_ls(cont_handler) as (_srv, ls_url, _calls):
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", ls_url)
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", token)

        # 3a. Substantive progress resets consecutive retry cap and completes on attempt 3 (> max consecutive 2).
        cont_state["mode"] = "progress_completes_on_3"
        ad1 = AntigravityAdapter.start(work_dir=tmp_path, objective="Steward", runtime_profile="trusted_owner")
        try:
            res = ad1.start_turn("Long run across 3 network drops")
            assert res["message"] == "Completed after 3 transient recoveries"
            assert len(cont_state["sends"]) == 4
            assert cont_state["sends"][1:] == [ANTIGRAVITY_TRANSIENT_CONTINUE_PROMPT] * 3
        finally:
            ad1.close_session()

        # 3b. Consecutive no-progress transient errors stop at 1 + ANTIGRAVITY_MAX_TRANSIENT_STEP_RETRIES.
        cont_state["mode"] = "no_progress_cap"
        ad2 = AntigravityAdapter.start(work_dir=tmp_path, objective="Steward", runtime_profile="trusted_owner")
        try:
            with pytest.raises(CodexChatAgentError) as cap_err:
                ad2.start_turn("Sustained outage without progress")
            assert cap_err.value.error_code == "antigravity_step_error"
            assert len(cont_state["sends"]) == 1 + ANTIGRAVITY_MAX_TRANSIENT_STEP_RETRIES
        finally:
            ad2.close_session()

        # 3c. Quota 429 error NEVER auto-continues.
        cont_state["mode"] = "quota_no_retry"
        ad3 = AntigravityAdapter.start(work_dir=tmp_path, objective="Steward", runtime_profile="trusted_owner")
        try:
            with pytest.raises(CodexChatAgentError) as quota_exc:
                ad3.start_turn("Quota exhausted turn")
            assert quota_exc.value.error_code == "antigravity_step_error"
            assert len(cont_state["sends"]) == 1
        finally:
            ad3.close_session()


def test_vt_agy_steward_04_session_reuse_vs_isolation_and_cancellation_closeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VT-AGY-STEWARD-04: Thread reuse, isolated/raw cascades, failed resume, and interruption closeout."""
    token = "vt-tok-04"
    state: dict[str, Any] = {
        "cascade_seq": 0,
        "prompts_by_cascade": {},
        "mode": "complete",
        "sent": threading.Event(),
        "cancelled": threading.Event(),
        "missing_resume": False,
        "settled_cancel": False,
    }

    def handler(method: str, body: dict[str, Any], hdr_token: str | None) -> tuple[int, dict[str, Any]]:
        if hdr_token != token:
            return 403, {}
        if method == "GetCascadeModelConfigData":
            return 200, _ARGON_HIGH_CFG
        if method == "StartCascade":
            state["cascade_seq"] += 1
            cid = f"vt04-c{state['cascade_seq']}"
            state["prompts_by_cascade"][cid] = []
            return 200, {"cascadeId": cid}
        if method == "SendUserCascadeMessage":
            cid = body["cascadeId"]
            state["prompts_by_cascade"].setdefault(cid, []).append(body["items"][0]["text"])
            state["cancelled"].clear()
            state["sent"].set()
            return 200, {}
        if method == "GetCascadeTrajectory":
            cid = body["cascadeId"]
            if state["missing_resume"] and cid == "missing-cascade":
                return 200, {"status": "CASCADE_RUN_STATUS_IDLE", "numTotalSteps": 0}
            prompts = state["prompts_by_cascade"].get(cid, [])
            status = (
                "CASCADE_RUN_STATUS_RUNNING"
                if state["mode"] == "running" and prompts
                else "CASCADE_RUN_STATUS_IDLE"
            )
            return 200, {
                "trajectory": {"cascadeId": cid},
                "numTotalSteps": len(prompts) * 2,
                "status": status,
            }
        if method == "GetCascadeTrajectorySteps":
            cid = body["cascadeId"]
            prompts = state["prompts_by_cascade"].get(cid, [])
            steps: list[dict[str, Any]] = []
            for idx, text in enumerate(prompts):
                meta = {"createdAt": "2026-12-06T13:00:00Z", "executionId": f"exec-{cid}-{idx}"}
                steps.append(
                    {
                        "type": "CORTEX_STEP_TYPE_USER_INPUT",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {**meta, "sourceTrajectoryStepInfo": {"stepIndex": idx * 2}},
                        "userInput": {"items": [{"text": text}]},
                    }
                )
                if state["settled_cancel"]:
                    steps.append(
                        {
                            "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                            "status": "CORTEX_STEP_STATUS_CANCELED",
                            "metadata": {**meta, "sourceTrajectoryStepInfo": {"stepIndex": idx * 2 + 1}},
                        }
                    )
                else:
                    plain_raw = text.startswith("RAW-TURN:")
                    ans = (
                        json.dumps({"result_kind": "validated_completion"})
                        if plain_raw
                        else _review_envelope(f"Reply {idx + 1} on {cid}")
                    )
                    steps.append(
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {**meta, "sourceTrajectoryStepInfo": {"stepIndex": idx * 2 + 1}},
                            "plannerResponse": {
                                "response": ans,
                                "stopReason": "STOP_REASON_STOP_PATTERN",
                            },
                        }
                    )
            offset = int(body.get("stepOffset") or 0)
            end = int(body.get("endIndex") or len(steps))
            return 200, {"steps": steps[offset:end]}
        if method == "CancelCascadeInvocation":
            state["mode"] = "complete"
            state["cancelled"].set()
            return 200, {}
        raise AssertionError(method)

    with _run_http_ls(handler) as (_srv, ls_url, calls):
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", ls_url)
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", token)

        # 1. History delivered once on fresh cascade; isolated_cascade & raw_prompt do not mutate main thread.
        history = [{"role": "user", "content": "KEEP-PRIOR-CONSTRAINT", "transport_metadata": "SECRET-META"}]
        adapter = AntigravityAdapter.start(
            work_dir=tmp_path, objective="Act as LoopX Steward.", history=history
        )
        try:
            assert adapter.cascade_id == "vt04-c1"

            raw_msg = "RAW-TURN: execute due report"
            iso_events: list[tuple[str, dict[str, Any]]] = []
            iso_res = adapter.start_turn(
                raw_msg, lambda k, p: iso_events.append((k, p)), isolated_cascade=True, raw_prompt=True
            )
            assert json.loads(iso_res["message"]) == {"result_kind": "validated_completion"}
            assert state["prompts_by_cascade"]["vt04-c2"] == [raw_msg]
            assert adapter.cascade_id == "vt04-c1" and adapter.upstream_thread_id == "vt04-c1"
            started = next(p for k, p in iso_events if k == "turn.started")
            assert started["threadId"] == "vt04-c2"
            assert started["native_input"]["input_sha256"] == hashlib.sha256(raw_msg.encode()).hexdigest()

            with pytest.raises(ValueError, match="raw_prompt cannot be combined with read_only_review"):
                adapter.start_turn(raw_msg, isolated_cascade=True, raw_prompt=True, read_only_review=True)

            # Main cascade receives preserved history once (without transport_metadata), then omits it on turn 2.
            r1 = adapter.start_turn("Main turn 1")
            r2 = adapter.start_turn("Main turn 2")
            assert r1["message"] == "Reply 1 on vt04-c1"
            assert r2["message"] == "Reply 2 on vt04-c1"
            main_prompts = state["prompts_by_cascade"]["vt04-c1"]
            assert "KEEP-PRIOR-CONSTRAINT" in main_prompts[0]
            assert "SECRET-META" not in main_prompts[0]
            assert "Previous visible Chat messages" not in main_prompts[1]
        finally:
            adapter.close_session()

        # 2. Resume retains existing cascade and refreshes objective; missing resume fails closed without StartCascade.
        starts_before = sum(1 for m, _ in calls if m == "StartCascade")
        resumed = AntigravityAdapter.start(
            work_dir=tmp_path, objective="Refreshed Steward Objective.", resume_thread_id="vt04-c1"
        )
        try:
            r3 = resumed.start_turn("Resumed turn 3")
            assert r3["message"] == "Reply 3 on vt04-c1"
            assert "Refreshed Steward Objective." in state["prompts_by_cascade"]["vt04-c1"][-1]
            assert sum(1 for m, _ in calls if m == "StartCascade") == starts_before
        finally:
            resumed.close_session()

        state["missing_resume"] = True
        with pytest.raises(CodexChatAgentError) as missing_err:
            AntigravityAdapter.start(
                work_dir=tmp_path, objective="Steward", resume_thread_id="missing-cascade"
            )
        assert missing_err.value.error_code == "resume_failed"
        assert sum(1 for m, _ in calls if m == "StartCascade") == starts_before
        state["missing_resume"] = False

        # 3. Runtime interruption rejects wrong turn_id, cancels active turn, and lets the next turn succeed.
        store = ChatSessionStore(tmp_path / "runtime" / "chat")
        controller = ChatRuntimeController(store=store, codex_bin="unused", hard_timeout_sec=10)
        session, _ = controller.open_session(
            goal_id="vt-goal",
            agent_id="antigravity",
            work_dir=tmp_path,
            objective="Steward",
            mode="new",
            channel_id="vt-cancel-chat",
        )
        sid = session["session_id"]
        try:
            state["mode"] = "running"
            state["sent"].clear()
            turn, _ = controller.submit_turn(
                session_id=sid,
                client_turn_id="cancel-1",
                message="long running work",
                work_dir=tmp_path,
                objective="Steward",
            )
            assert state["sent"].wait(5)
            live_adapter = controller.adapters[sid]
            with pytest.raises(ValueError, match="Turn changed"):
                live_adapter.interrupt_turn("unrelated-turn-id")
            assert not state["cancelled"].is_set()

            stopped = controller.interrupt_turn(session_id=sid, turn_id=turn["turn_id"])
            assert stopped["status"] == "interrupted"
            assert state["cancelled"].is_set()

            state["mode"] = "complete"
            next_turn, _ = controller.submit_turn(
                session_id=sid,
                client_turn_id="after-cancel-2",
                message="continue cleanly",
                work_dir=tmp_path,
                objective="Steward",
            )
            done = controller.wait_for_turn(session_id=sid, turn_id=next_turn["turn_id"], timeout_sec=5)
            assert done["status"] == "completed"
        finally:
            controller.close_session(sid)

        # 4. Settled native cancellation fails fast without re-cancelling or replaying.
        state["settled_cancel"] = True
        state["cancelled"].clear()
        settled_adapter = AntigravityAdapter.start(
            work_dir=tmp_path, objective="Steward", runtime_profile="trusted_owner"
        )
        try:
            with pytest.raises(CodexChatAgentError) as cancel_err:
                settled_adapter.start_turn("already cancelled upstream")
            assert cancel_err.value.error_code == "upstream_transport_failure"
            assert not state["cancelled"].is_set()
        finally:
            settled_adapter.close_session()


def test_vt_agy_steward_05_public_safe_hygiene_and_malformed_host_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """VT-AGY-STEWARD-05: Redaction/split-tag hygiene, non-loopback/redirect token fence, and fail-closed inputs."""
    token = "vt-tok-05"
    secret_path = str(tmp_path)
    envelope_tail = (
        "json>"
        + json.dumps(
            {
                "message": "",
                "proposals": [],
                "context_handoff": [],
                "gate": {"kind": "PROTOCOL_SENTINEL", "summary": "PROTOCOL_SENTINEL"},
            }
        )
        + "</loopx-review-json>"
    )
    user_step = {
        "type": "CORTEX_STEP_TYPE_USER_INPUT",
        "status": "CORTEX_STEP_STATUS_DONE",
        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 0}},
    }
    state: dict[str, Any] = {
        "model_configs": list(_ARGON_HIGH_CFG["clientModelConfigs"]),
        "frames": [],
        "frame": {"status": "CASCADE_RUN_STATUS_IDLE", "steps": []},
        "sent": False,
        "cancelled": False,
    }

    def handler(method: str, _body: dict[str, Any], hdr_token: str | None) -> tuple[int, dict[str, Any]]:
        if hdr_token != token:
            return 403, {}
        if method == "GetCascadeModelConfigData":
            return 200, {"clientModelConfigs": state["model_configs"]}
        if method == "StartCascade":
            return 200, {"cascadeId": "c-hygiene"}
        if method == "SendUserCascadeMessage":
            state["sent"] = True
            state["cancelled"] = False
            return 200, {}
        if method == "GetCascadeTrajectory":
            if not state["sent"]:
                return 200, {"status": "CASCADE_RUN_STATUS_IDLE", "numTotalSteps": 0}
            if state["frames"]:
                state["frame"] = state["frames"].pop(0)
            frame = state["frame"]
            return 200, {
                "trajectory": {"cascadeId": "c-hygiene"},
                "status": frame["status"],
                "numTotalSteps": frame.get("total", len(frame["steps"])),
            }
        if method == "GetCascadeTrajectorySteps":
            return 200, {"steps": state["frame"]["steps"]}
        if method == "CancelCascadeInvocation":
            state["cancelled"] = True
            return 200, {}
        raise AssertionError(method)

    with _run_http_ls(handler) as (_srv, ls_url, calls):
        # 1. Non-loopback URL and HTTP 302 redirect NEVER forward CSRF token or resolve.
        monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", token)
        monkeypatch.setenv("ANTIGRAVITY_LS_URL", "https://example.invalid")
        assert discover_antigravity_language_server() is None
        assert calls == []

        with _run_http_ls(handler, redirect_location=f"{ls_url}/redirect-target") as (
            _redir_srv,
            redir_url,
            redir_calls,
        ):
            monkeypatch.setenv("ANTIGRAVITY_LS_URL", redir_url)
            assert discover_antigravity_language_server() is None
            assert len(redir_calls) == 1

        # ANTIGRAVITY_LS_ADDRESS + explicit token discovers loopback endpoint cleanly.
        monkeypatch.delenv("ANTIGRAVITY_LS_URL", raising=False)
        monkeypatch.setenv("ANTIGRAVITY_LS_ADDRESS", ls_url.removeprefix("http://"))
        found = discover_antigravity_language_server()
        assert found is not None and found["url"] == ls_url and found["source"] == "environment"
        available, executable, _ = probe_antigravity_endpoint()
        assert available is True and executable == "antigravity-ls"

        # 2. Invalid model intent & invalid timeout bounds fail closed with ZERO upstream calls.
        calls_before = len(calls)
        for bad_model, bad_effort in [
            ("unknown", None),
            ("gemini-4-argon-low", "high"),
            ("argon", "xhigh"),
            ("carbon", "xhigh"),
            ("gemini-4-carbon-high", "low"),
        ]:
            with pytest.raises(CodexChatAgentError) as cfg_err:
                AntigravityAdapter.start(
                    work_dir=tmp_path,
                    objective="Steward",
                    executor_model={"model": bad_model, "reasoning_effort": bad_effort},
                )
            assert cfg_err.value.error_code == "unsupported_configuration"
        for field in ("hard_timeout_sec", "idle_timeout_sec"):
            for bad_val in (0, -1, float("nan"), float("inf"), True):
                with pytest.raises(ValueError, match="finite and positive"):
                    AntigravityAdapter.start(work_dir=tmp_path, objective="Steward", **{field: bad_val})
        assert len(calls) == calls_before

        # Unoffered or malformed account model configs cannot create or resume a cascade.
        for bad_configs in (
            [],
            [{"modelId": "other-model", "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"}}],
            [{"modelId": "gemini-4-carbon-high", "modelOrAlias": "malformed"}],
        ):
            state["model_configs"] = bad_configs
            with pytest.raises(CodexChatAgentError, match="did not offer"):
                AntigravityAdapter.start(
                    work_dir=tmp_path,
                    objective="Steward",
                    resume_thread_id="c-hygiene",
                    executor_model={"model": "gemini-4-carbon-high", "reasoning_effort": "high"},
                )
        state["model_configs"] = list(_ARGON_HIGH_CFG["clientModelConfigs"])

        # 3. Live progress streaming strips split control envelopes and redacts rawThinking/secrets/local paths.
        state["frames"] = [
            {
                "status": "CASCADE_RUN_STATUS_RUNNING",
                "steps": [
                    user_step,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_GENERATING",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 1}},
                        "plannerResponse": {
                            "thinking": f"Inspecting {secret_path}/notes.txt safely.",
                            "rawThinking": "HIDDEN-NATIVE-REASONING",
                            "response": "Visible prefix.<loopx-review-",
                        },
                    },
                    {
                        "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                        "status": "CORTEX_STEP_STATUS_GENERATING",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 2}},
                        "runCommand": {
                            "commandLine": f"cat {secret_path}/notes.txt --token PRIVATE-SECRET-VAL",
                            "combinedOutput": "PRIVATE-STDOUT-DATA",
                        },
                    },
                ],
            },
            {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "steps": [
                    user_step,
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 1}},
                        "plannerResponse": {"response": "Visible prefix.<loopx-review-"},
                    },
                    {
                        "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 2}},
                        "runCommand": {
                            "commandLine": f"cat {secret_path}/notes.txt --token PRIVATE-SECRET-VAL",
                            "combinedOutput": "PRIVATE-STDOUT-DATA",
                            "exitCode": 0,
                        },
                    },
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 3}},
                        "plannerResponse": {
                            "response": envelope_tail,
                            "stopReason": "STOP_REASON_STOP_PATTERN",
                        },
                    },
                    {
                        "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 4}},
                        "plannerResponse": {
                            "response": "Visible prefix.<loopx-review-" + envelope_tail,
                            "stopReason": "STOP_REASON_STOP_PATTERN",
                        },
                    },
                ],
            },
        ]
        adapter = AntigravityAdapter.start(
            work_dir=tmp_path, objective="Steward", runtime_profile="trusted_owner"
        )
        try:
            events: list[dict[str, Any]] = []
            progress_state: dict[str, Any] = {}
            views: list[str | None] = []

            def sink(kind: str, payload: dict[str, Any]) -> None:
                ev = {"event_id": str(len(events)), "kind": kind, "payload": payload}
                events.append(ev)
                views.append(project_progress(progress_state, [ev], owner_private=True))

            res = adapter.start_turn("Inspect notes safely", sink)
            assert res["message"] == "Visible prefix."
            streamed = "".join(e["payload"].get("text", "") for e in events if e["kind"] == "answer.delta")
            assert streamed == "Visible prefix."
            assert "PROTOCOL_SENTINEL" not in streamed
            assert "<loopx-review-" not in streamed
            assert "PROTOCOL_SENTINEL" not in str(progress_state.get("answer") or "")
            assert not any(v and ("PROTOCOL_SENTINEL" in v or "<loopx-review-" in v) for v in views)
            serialized_events = json.dumps(events)
            for forbidden in (
                "HIDDEN-NATIVE-REASONING",
                "PRIVATE-SECRET-VAL",
                "PRIVATE-STDOUT-DATA",
                secret_path,
            ):
                assert forbidden not in serialized_events
            assert any(v and "Inspecting notes.txt safely." in v for v in views)
        finally:
            adapter.close_session()

        # 4. Unverified stop reasons & partial trajectory inventory fail closed without answer.final.
        for bad_frame, expected_code in (
            (
                {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "steps": [
                        user_step,
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 1}},
                            "plannerResponse": {
                                "response": "incomplete stream",
                                "stopReason": "STOP_REASON_CLIENT_STREAM_ERROR",
                            },
                        },
                    ],
                },
                "upstream_transport_failure",
            ),
            (
                {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "total": 4,
                    "steps": [
                        user_step,
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"sourceTrajectoryStepInfo": {"stepIndex": 1}},
                            "plannerResponse": {
                                "response": "truncated inventory",
                                "stopReason": "STOP_REASON_STOP_PATTERN",
                            },
                        },
                    ],
                },
                "antigravity_rpc_error",
            ),
        ):
            state["sent"] = False
            state["frames"] = [bad_frame]
            bad_adapter = AntigravityAdapter.start(work_dir=tmp_path, objective="Steward")
            bad_events: list[str] = []
            try:
                with pytest.raises(CodexChatAgentError) as bad_err:
                    bad_adapter.start_turn("malformed reply", lambda k, _p: bad_events.append(k))
                assert bad_err.value.error_code == expected_code
                assert "answer.final" not in bad_events
            finally:
                bad_adapter.close_session()
