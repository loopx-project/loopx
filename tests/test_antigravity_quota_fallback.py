"""Focused tests for Antigravity Claude 5.5 discovery, zero-delta quota fallback, and Lark quota notices."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from loopx.capabilities.native_chat.antigravity_adapter import (
    ANTIGRAVITY_MODEL_OPTIONS,
    ANTIGRAVITY_QUOTA_FALLBACK_CONTINUE_PROMPT,
    AntigravityAdapter,
    resolve_antigravity_model_placeholder,
)
from loopx.capabilities.native_chat.manager_input import manager_turn_input
from loopx.chat_agent import CodexChatAgentError
from loopx.extensions.lark.manager_context import manager_failure_reply


def test_antigravity_claude_catalog_and_zero_delta_model_family_quota_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Preserve existing Gemini 4 ordering while registering Claude 5.5 family placeholders & aliases.
    assert [row["id"] for row in ANTIGRAVITY_MODEL_OPTIONS[:3]] == [
        "gemini-4-argon-high",
        "gemini-4-argon-medium",
        "gemini-4-argon-low",
    ]
    assert resolve_antigravity_model_placeholder("claude-sonnet-5-5-high") == (
        "claude-sonnet-5-5-high",
        "MODEL_PLACEHOLDER_M405",
    )
    assert resolve_antigravity_model_placeholder("claude-opus-5-5", "medium") == (
        "claude-opus-5-5-medium",
        "MODEL_PLACEHOLDER_M401",
    )

    token = "synthetic-csrf-fallback"
    reset_ts = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0).isoformat()
    steps: list[dict[str, Any]] = []
    send_calls: list[dict[str, Any]] = []
    model_configs = [
        {
            "modelId": "gemini-4-carbon-high",
            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"},
            "supportsImages": True,
            "quotaInfo": {"remainingFraction": 0.0, "resetTime": reset_ts},
        },
        {
            "modelId": "claude-sonnet-5-5-high",
            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M405"},
            "supportsImages": True,
            "quotaInfo": {"remainingFraction": 1.0, "resetTime": reset_ts},
        },
    ]

    class _FallbackLSHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: object) -> None:
            return

        def do_POST(self) -> None:
            assert self.headers.get("x-codeium-csrf-token") == token
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            now_iso = datetime.now(timezone.utc).isoformat()
            if method == "GetCascadeModelConfigData":
                resp: dict[str, object] = {"clientModelConfigs": model_configs}
            elif method == "GetUserStatus":
                resp = {
                    "userStatus": {
                        "email": "operator@invalid.example",
                        "cascadeModelConfigData": {"clientModelConfigs": model_configs},
                    }
                }
            elif method == "StartCascade":
                resp = {"cascadeId": "cascade-fallback-1"}
            elif method == "GetCascadeTrajectory":
                resp = {
                    "trajectory": {"cascadeId": "cascade-fallback-1"},
                    "numTotalSteps": len(steps),
                    "status": "CASCADE_RUN_STATUS_IDLE",
                }
            elif method == "GetCascadeTrajectorySteps":
                start = int(body.get("startIndex", 0))
                end = int(body.get("endIndex", len(steps)))
                resp = {
                    "steps": [
                        {
                            **steps[idx],
                            "metadata": {
                                **dict(steps[idx]["metadata"]),
                                "sourceTrajectoryStepInfo": {"stepIndex": idx},
                            },
                        }
                        for idx in range(start, min(end, len(steps)))
                    ]
                }
            elif method == "SendUserCascadeMessage":
                send_calls.append(body)
                requested_model = (
                    body.get("cascadeConfig", {})
                    .get("plannerConfig", {})
                    .get("requestedModel", {})
                    .get("model")
                )
                prompt_text = body["items"][0]["text"]
                exec_id = f"exec-{len(send_calls)}"
                steps.append(
                    {
                        "type": "CORTEX_STEP_TYPE_USER_INPUT",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"createdAt": now_iso, "executionId": exec_id},
                        "userInput": {"items": [{"text": prompt_text}]},
                    }
                )
                if requested_model == "MODEL_PLACEHOLDER_M427":
                    steps.append(
                        {
                            "type": "CORTEX_STEP_TYPE_VIEW_FILE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"createdAt": now_iso, "executionId": exec_id},
                            "viewFile": {"absolutePathUri": tmp_path.as_uri()},
                        }
                    )
                    steps.append(
                        {
                            "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"createdAt": now_iso, "executionId": exec_id},
                            "errorMessage": {
                                "shouldShowUser": True,
                                "error": {
                                    "errorCode": 429,
                                    "userErrorMessage": (
                                        "Individual quota reached. Please upgrade your subscription "
                                        "to increase your limits. Resets in 2h36m31s."
                                    ),
                                    "rpcErrorDetails": [
                                        json.dumps(
                                            {
                                                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                                                "reason": "QUOTA_EXHAUSTED",
                                                "domain": "cloudcode-pa.googleapis.com",
                                                "metadata": {
                                                    "model": "MODEL_PLACEHOLDER_M427",
                                                    "quotaResetDelay": "2h36m31.337288643s",
                                                    "quotaResetTimeStamp": reset_ts,
                                                },
                                            }
                                        )
                                    ],
                                },
                            },
                        }
                    )
                else:
                    assert requested_model == "MODEL_PLACEHOLDER_M405"
                    answer_payload = json.dumps(
                        {
                            "message": f"Completed via Claude fallback turn {len(send_calls)}",
                            "proposals": [],
                            "context_handoff": [],
                            "gate": None,
                            "goal_draft": None,
                            "protected_action": None,
                            "unfinished_work": None,
                        }
                    )
                    steps.append(
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"createdAt": now_iso, "executionId": exec_id},
                            "plannerResponse": {
                                "response": f"<loopx-review-json>{answer_payload}</loopx-review-json>",
                                "stopReason": "STOP_REASON_STOP_PATTERN",
                            },
                        }
                    )
                resp = {}
            else:
                resp = {}
            encoded = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FallbackLSHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ls_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        discovered = {"url": ls_url, "csrf_token": token, "pid": 12345, "source": "test"}
        monkeypatch.setattr(
            "loopx.capabilities.native_chat.antigravity_adapter.discover_antigravity_language_server",
            lambda **_kw: discovered,
        )
        adapter = AntigravityAdapter.start(
            work_dir=tmp_path,
            objective="Inspect user screenshot.",
            runtime_profile="trusted_owner",
            executor_model={
                "model": "gemini-4-carbon-high",
                "reasoning_effort": "high",
                "selection_policy": "flexible",
            },
        )
        events: list[tuple[str, dict[str, object]]] = []
        request_ref = "6" * 24
        user_msg = "Inspect screenshot navigation."
        framed_input = manager_turn_input(
            adapter,
            user_msg,
            json.dumps(
                {
                    "schema_version": "manager_turn_context_v1",
                    "context_delegation": {"source_id": request_ref},
                },
                ensure_ascii=False,
            ),
        )
        started_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        parsed = adapter.start_turn(
            framed_input,
            lambda kind, payload: events.append((kind, dict(payload))),
            media=[{"mimeType": "image/png", "inlineData": "AAAA", "description": "shot.png"}],
        )
        completed_at = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
        assert parsed["message"] == "Completed via Claude fallback turn 2"
        assert adapter.current_model_id == "gemini-4-carbon-high"
        assert len(send_calls) == 2
        assert (
            send_calls[0]["cascadeConfig"]["plannerConfig"]["requestedModel"]["model"]
            == "MODEL_PLACEHOLDER_M427"
        )
        assert (
            send_calls[1]["cascadeConfig"]["plannerConfig"]["requestedModel"]["model"]
            == "MODEL_PLACEHOLDER_M405"
        )
        assert send_calls[1]["items"][0]["text"] == ANTIGRAVITY_QUOTA_FALLBACK_CONTINUE_PROMPT
        fallback_events = [
            payload
            for kind, payload in events
            if kind == "agent.phase" and payload.get("method") == "native/quota_fallback"
        ]
        assert len(fallback_events) == 1
        assert fallback_events[0]["from_model_id"] == "gemini-4-carbon-high"
        assert fallback_events[0]["to_model_id"] == "claude-sonnet-5-5-high"

        # Verify completed_result_observation accepts the multi-segment fallback turn.
        started_event = next(payload for kind, payload in events if kind == "turn.started")
        observed = AntigravityAdapter.completed_result_observation(
            cascade_id="cascade-fallback-1",
            request_ref=request_ref,
            message=user_msg,
            started_at=started_at,
            completed_at=completed_at,
            work_dir=tmp_path,
            input_anchor=started_event["native_input"],  # type: ignore[arg-type]
        )
        assert observed is not None
        assert observed["response"]["message"] == "Completed via Claude fallback turn 2"

        # Immediate second turn reuses cached in-memory fallback model without hitting M427 429 first.
        second = adapter.start_turn("Follow-up question.")
        assert second["message"] == "Completed via Claude fallback turn 3"
        assert len(send_calls) == 3
        assert (
            send_calls[2]["cascadeConfig"]["plannerConfig"]["requestedModel"]["model"]
            == "MODEL_PLACEHOLDER_M405"
        )
    finally:
        server.shutdown()
        server.server_close()


def test_antigravity_quota_fallback_refuses_after_visible_delta_or_exhausted_pool_and_formats_redacted_lark_notice(
    tmp_path: Path,
) -> None:
    token = "synthetic-csrf-exhausted"
    reset_ts = "2026-12-18T16:44:44+00:00"
    mode = {"partial_delta": True}
    steps: list[dict[str, Any]] = []
    send_calls: list[dict[str, Any]] = []

    class _ExhaustedLSHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: object) -> None:
            return

        def do_POST(self) -> None:
            assert self.headers.get("x-codeium-csrf-token") == token
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            now_iso = datetime.now(timezone.utc).isoformat()
            if method == "GetUserStatus":
                fraction = 1.0 if mode["partial_delta"] else 0.0
                resp: dict[str, object] = {
                    "userStatus": {
                        "email": "operator@invalid.example",
                        "cascadeModelConfigData": {
                            "clientModelConfigs": [
                                {
                                    "modelId": "claude-sonnet-5-5-high",
                                    "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M405"},
                                    "quotaInfo": {"remainingFraction": fraction, "resetTime": reset_ts},
                                }
                            ]
                        },
                    }
                }
            elif method == "GetCascadeTrajectory":
                resp = {
                    "trajectory": {"cascadeId": "cascade-exhausted-1"},
                    "numTotalSteps": len(steps),
                    "status": "CASCADE_RUN_STATUS_IDLE",
                }
            elif method == "GetCascadeTrajectorySteps":
                start = int(body.get("startIndex", 0))
                end = int(body.get("endIndex", len(steps)))
                resp = {
                    "steps": [
                        {
                            **steps[idx],
                            "metadata": {
                                **dict(steps[idx]["metadata"]),
                                "sourceTrajectoryStepInfo": {"stepIndex": idx},
                            },
                        }
                        for idx in range(start, min(end, len(steps)))
                    ]
                }
            elif method == "SendUserCascadeMessage":
                send_calls.append(body)
                exec_id = f"exec-ex-{len(send_calls)}"
                steps.append(
                    {
                        "type": "CORTEX_STEP_TYPE_USER_INPUT",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"createdAt": now_iso, "executionId": exec_id},
                        "userInput": {"items": [{"text": body["items"][0]["text"]}]},
                    }
                )
                if mode["partial_delta"]:
                    steps.append(
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "metadata": {"createdAt": now_iso, "executionId": exec_id},
                            "plannerResponse": {"response": "Partial streamed output before error.\n"},
                        }
                    )
                steps.append(
                    {
                        "type": "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                        "status": "CORTEX_STEP_STATUS_DONE",
                        "metadata": {"createdAt": now_iso, "executionId": exec_id},
                        "errorMessage": {
                            "shouldShowUser": True,
                            "error": {
                                "errorCode": 429,
                                "userErrorMessage": (
                                    "Individual quota reached. NATIVE_PRIVATE_SENTINEL "
                                    "Resets in 2h36m31s."
                                ),
                                "rpcErrorDetails": [
                                    json.dumps(
                                        {
                                            "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                                            "reason": "QUOTA_EXHAUSTED",
                                            "domain": "cloudcode-pa.googleapis.com",
                                            "metadata": {
                                                "model": "MODEL_PLACEHOLDER_M427",
                                                "quotaResetDelay": "2h36m31.337288643s",
                                                "quotaResetTimeStamp": reset_ts,
                                            },
                                        }
                                    )
                                ],
                            },
                        },
                    }
                )
                resp = {}
            else:
                resp = {}
            encoded = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ExhaustedLSHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    ls_url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        adapter = AntigravityAdapter(
            work_dir=tmp_path,
            objective="Test quota guards.",
            cascade_id="cascade-exhausted-1",
            ls_url=ls_url,
            csrf_token=token,
            model_id="gemini-4-carbon-high",
            model_placeholder="MODEL_PLACEHOLDER_M427",
            reasoning_effort="high",
            runtime_profile="trusted_owner",
            allow_quota_model_fallback=True,
        )
        # 1. Partial visible delta already streamed -> never fall back mid-answer.
        partial_events: list[dict[str, object]] = []
        with pytest.raises(CodexChatAgentError) as exc_partial:
            adapter.start_turn(
                "Stream partial output.",
                lambda kind, payload: partial_events.append({"kind": kind, "payload": dict(payload)}),
            )
        assert exc_partial.value.error_code == "antigravity_step_error"
        assert any(event["kind"] == "answer.delta" for event in partial_events)
        assert len(send_calls) == 1

        # 2. Zero visible delta, but all candidate models are exhausted -> emit validated native/quota_exhausted.
        steps.clear()
        send_calls.clear()
        mode["partial_delta"] = False
        exhausted_events: list[dict[str, object]] = []
        with pytest.raises(CodexChatAgentError) as exc_exhausted:
            adapter.start_turn(
                "All models exhausted.",
                lambda kind, payload: exhausted_events.append({"kind": kind, "payload": dict(payload)}),
            )
        assert exc_exhausted.value.error_code == "antigravity_step_error"
        assert len(send_calls) == 1
        code, reply = manager_failure_reply(exc_exhausted.value, phase_events=exhausted_events)
        assert code == "processing_failed"
        assert "gemini-4-carbon-high" in reply
        assert "2h36m31s" in reply
        assert reset_ts in reply
        assert "NATIVE_PRIVATE_SENTINEL" not in reply
        assert "原生助手调用失败" not in reply
    finally:
        server.shutdown()
        server.server_close()
