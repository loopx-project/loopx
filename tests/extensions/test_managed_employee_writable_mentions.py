"""Regression tests for writable OAR employee mentions, portfolio-wrap bypass, and Lark dict unwrap."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat_agent import CodexChatAgentError, CodexChatTimeoutError
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore
from loopx.extensions.lark import managed_inbox_steering as steering
from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox
from loopx.hosts.oar_client import OarHostError
from tests.extensions.test_managed_inbox_steering import _write_dual_route_collector


class _FakeOarClient:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.prompts: list[str] = []
        self.calls: list[dict[str, object]] = []
        self.error = error

    def open_session(self, params: dict[str, object], *, timeout: float = 60.0) -> dict[str, object]:
        return {
            "session_key": "oar-sess-1",
            "native_session_id": "native-agy-1",
            "model": "test-model",
        }

    def prompt_stream(
        self,
        prepare,
        *,
        on_event=None,
        timeout: float | None = None,
        idle_timeout: float | None = None,
        launch_guard=None,
    ) -> dict[str, object]:
        payload = prepare()
        self.prompts.append(str(payload.get("input") or ""))
        self.calls.append({"timeout": timeout, "idle_timeout": idle_timeout})
        if self.error is not None:
            raise self.error
        response_text = "Executed directly."
        if on_event is not None:
            on_event(
                {
                    "kind": "text_delta",
                    "session_id": "native-agy-1",
                    "text": response_text,
                }
            )
        return {
            "kind": "ended",
            "native_session_id": "native-agy-1",
            "text": response_text,
            "outcome": {"kind": "completed"},
        }


def test_oar_unrestricted_explicit_uses_trusted_owner_and_primes_turn_two(tmp_path: Path):
    """unrestricted_explicit OAR sessions use trusted_owner (no read-only block) and prime turn 2."""
    client = _FakeOarClient()
    adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=client,  # type: ignore[arg-type]
    )

    resp1 = adapter.start_turn("Create the design doc and open an MR.")
    assert resp1["message"] == "Executed directly."
    assert len(client.prompts) == 1
    p1 = client.prompts[0]
    assert "trusted_owner" in p1
    assert "Do not edit files, mutate LoopX state" not in p1
    assert "You are the planning agent inside LoopX Chat" not in p1
    assert adapter._turn_prompt_primed is True

    resp2 = adapter.start_turn("Now verify the deployed lane.")
    assert resp2["message"] == "Executed directly."
    assert len(client.prompts) == 2
    p2 = client.prompts[1]
    assert "Do not edit files, mutate LoopX state" not in p2
    assert len(p2) < len(p1)

    # Non-unrestricted sessions MUST stay fail-closed on restricted planning prompt.
    ro_client = _FakeOarClient()
    ro_adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity",
        work_dir=tmp_path,
        permission_mode="read_only",
        oar_client=ro_client,  # type: ignore[arg-type]
    )
    ro_adapter.start_turn("Check repository status.")
    assert "Do not edit files, mutate LoopX state" in ro_client.prompts[0]


def test_single_goal_managed_runtime_non_native_turn_skips_portfolio_wrap(
    tmp_path: Path, monkeypatch
):
    """Non-native turns on a single-Goal managed employee session skip prepare_turn_context + manager_turn_input."""
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "demo-goal",
                        "repo": str(tmp_path),
                        "coordination": {"registered_agents": ["worker-a"]},
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    store = ChatSessionStore(runtime_root)
    controller = ChatRuntimeController(
        store=store,
        codex_bin="unused",
        registry_path=registry_path,
    )
    session = store.create_session(
        goal_id="demo-goal",
        managed_agent_id="worker-a",
        managed_workspace_path=str(tmp_path.resolve()),
        channel_id="agent.worker-a",
        agent_id="agy-cli",
        executor_endpoint_id="agy-cli",
        adapter_kind="oar_runtime",
        session_mode="managed_runtime",
        upstream_thread_id="thread-emp-1",
        upstream_mode="chat",
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="inbox.mention.1",
        message="Group mention: build A/B feature and open MR.",
        origin="lark",
    )

    received_messages: list[str] = []

    class _RecordingAdapter:
        upstream_thread_id = "thread-emp-1"
        current_model_id = "test-model"
        model_settings: dict[str, str | None] = {}
        team_plan_context = None

        def start_turn(self, message: str, event_sink=None) -> dict[str, object]:
            received_messages.append(message)
            return {
                "schema_version": "loopx_chat_agent_response_v0",
                "message": "Done directly.",
                "protected_action": None,
            }

        def healthcheck(self) -> bool:
            return True

        def close_session(self) -> None:
            pass

    adapter = _RecordingAdapter()
    controller.adapters[session["session_id"]] = adapter  # type: ignore[assignment]

    import loopx.chat.coordination as coordination_mod
    import loopx.capabilities.native_chat.manager_input as manager_input_mod

    monkeypatch.setattr(
        coordination_mod,
        "prepare_turn_context",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("prepare_turn_context must not run for single-goal managed employee")),
    )
    monkeypatch.setattr(
        manager_input_mod,
        "manager_turn_input",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("manager_turn_input must not run for single-goal managed employee")),
    )

    try:
        controller._run_turn(
            session_id=session["session_id"],
            turn_id=turn["turn_id"],
            message="Group mention: build A/B feature and open MR.",
            attachments=[],
            adapter=adapter,  # type: ignore[arg-type]
        )
    finally:
        controller.close()

    assert received_messages == ["Group mention: build A/B feature and open MR."]
    saved_turn = store.load_turn(session["session_id"], turn["turn_id"])
    assert saved_turn is not None and saved_turn["status"] == "completed"
    assert saved_turn["response"]["message"] == "Done directly."


def test_extract_turn_response_markdown_and_reconcile_never_leak_response_dict(
    tmp_path: Path, monkeypatch
):
    """Both dict and stringified loopx_chat_agent_response_v0 unwrap cleanly to Markdown in Feishu."""
    payload = {
        "schema_version": "loopx_chat_agent_response_v0",
        "message": "## 验收报告\n- Link: https://example.com/mr/42",
        "protected_action": None,
    }
    assert steering._extract_turn_response_markdown(payload) == "## 验收报告\n- Link: https://example.com/mr/42"
    assert steering._extract_turn_response_markdown(repr(payload)) == "## 验收报告\n- Link: https://example.com/mr/42"
    assert steering._extract_turn_response_markdown(json.dumps(payload, ensure_ascii=False)) == "## 验收报告\n- Link: https://example.com/mr/42"
    assert steering._extract_turn_response_markdown("Plain markdown reply") == "Plain markdown reply"
    assert steering._extract_turn_response_markdown({"schema_version": "loopx_chat_agent_response_v0"}) == ""
    plain_json_mentioning_schema = '{"example": "loopx_chat_agent_response_v0", "note": "protocol doc"}'
    assert steering._extract_turn_response_markdown(plain_json_mentioning_schema) == plain_json_mentioning_schema

    # End-to-end delivery + reconcile path across typed dict, legacy string envelope,
    # and an ordinary JSON-shaped plain-text answer mentioning the schema name.
    _collector, inbox_a, _ = _write_dual_route_collector(tmp_path)
    ingest_lark_event_inbox(
        project=tmp_path,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{idx}",
                "message_id": f"om_dict_test_{idx}",
                "route_key": "group_a",
                "content": "@Context Bot ship report",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
            for idx in (1, 2, 3)
        ],
        execute=True,
    )
    runtime_root = tmp_path / "runtime"
    session = {
        "session_id": "sess-1",
        "goal_id": "demo",
        "managed_agent_id": "worker",
        "continue_goal": True,
        "continuation_reply_routes": ["group_a"],
    }

    delivered_texts: list[str] = []

    def fake_deliver_lark_markdown_reply(**kwargs):
        delivered_texts.append(str(kwargs.get("text") or ""))
        return {
            "ok": True,
            "reply_verified": True,
            "source_acknowledged": True,
            "reaction_cleanup_verified": True,
            "reply_message_id": f"om_reply_{len(delivered_texts)}",
        }

    monkeypatch.setattr(steering, "deliver_lark_markdown_reply", fake_deliver_lark_markdown_reply)

    cases = [
        ("turn-1", "om_dict_test_1", "ing-1", payload, "## 验收报告\n- Link: https://example.com/mr/42"),
        ("turn-2", "om_dict_test_2", "ing-2", repr(payload), "## 验收报告\n- Link: https://example.com/mr/42"),
        ("turn-3", "om_dict_test_3", "ing-3", plain_json_mentioning_schema, plain_json_mentioning_schema),
    ]
    for turn_id, msg_id, ingress_id, raw_response, expected_text in cases:
        turn = {"turn_id": turn_id, "status": "completed", "response": raw_response}
        store = Mock()
        store.load_turn.return_value = turn
        store.load_session.return_value = session
        controller = SimpleNamespace(coordination_runtime_root=runtime_root, store=store)
        steering._record_managed_delivery_binding(
            runtime_root=runtime_root,
            session_id="sess-1",
            turn_id=turn_id,
            goal_id="demo",
            agent_id="worker",
            kind="idle_enqueue",
            route="group_a",
            message_id=msg_id,
            client_ingress_id=ingress_id,
            project=tmp_path,
            config_path=inbox_a,
        )
        delivered_texts.clear()
        outcomes = steering._reconcile_turn_binding_if_terminal(
            controller,
            session_id="sess-1",
            turn_id=turn_id,
            fallback_session=session,
        )
        assert outcomes and outcomes[0]["status"] == "delivered"
        assert delivered_texts == [expected_text]


def test_format_mention_steering_message_includes_direct_execution_and_todo_registration(tmp_path: Path):
    text = steering.format_mention_steering_message(
        {"message_id": "om_123", "content": "@Bot build A/B feature", "attachment_count": 0},
        route="research-requirements",
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime",
        goal_id="demo-goal",
        agent_id="worker-a",
        agent_scoped=True,
    )
    assert "execute requested deliverables" in text
    assert "todo add --goal-id demo-goal --role agent --claimed-by worker-a" in text
    assert "lark-inbox reply" in text
    assert "lark-inbox ack" in text


def test_oar_chat_adapter_uses_idle_timeout_without_hard_wall_clock_guillotine(tmp_path: Path):
    """OarChatAdapter disables hard wall-clock timeouts by default, uses idle_timeout_sec=600.0, and preserves session health on timeout."""
    client = _FakeOarClient()
    adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=client,  # type: ignore[arg-type]
    )
    adapter.start_turn("Run a long-horizon engineering turn.")
    assert client.calls == [{"timeout": None, "idle_timeout": 600.0}]
    assert adapter._unhealthy is False

    # Inactivity timeout raises CodexChatTimeoutError(error_code="idle_timeout") without marking session unhealthy.
    idle_client = _FakeOarClient(
        error=OarHostError("oar_idle_timeout", "OAR prompt timed out waiting for activity", failure_kind="executor_timeout")
    )
    idle_adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=idle_client,  # type: ignore[arg-type]
    )
    with pytest.raises(CodexChatTimeoutError) as idle_exc:
        idle_adapter.start_turn("Stalled turn.")
    assert idle_exc.value.error_code == "idle_timeout"
    assert idle_adapter._unhealthy is False

    # Explicit hard_timeout_sec forwards timeout and raises CodexChatTimeoutError(error_code="hard_timeout") without poisoning session.
    hard_client = _FakeOarClient(
        error=OarHostError("oar_prompt_timeout", "OAR prompt timed out waiting for turn completion", failure_kind="executor_timeout")
    )
    hard_adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        hard_timeout_sec=45.0,
        idle_timeout_sec=120.0,
        oar_client=hard_client,  # type: ignore[arg-type]
    )
    with pytest.raises(CodexChatTimeoutError) as hard_exc:
        hard_adapter.start_turn("Hard-capped turn.")
    assert hard_client.calls == [{"timeout": 45.0, "idle_timeout": 120.0}]
    assert hard_exc.value.error_code == "hard_timeout"
    assert hard_adapter._unhealthy is False

    # Non-timeout OAR host errors still mark the adapter unhealthy and raise CodexChatAgentError.
    lost_client = _FakeOarClient(
        error=OarHostError("oar_session_unavailable", "session disconnected", failure_kind="transport_lost")
    )
    lost_adapter = OarChatAdapter.start(
        runtime_id="antigravity",
        display_name="Antigravity",
        work_dir=tmp_path,
        permission_mode="unrestricted_explicit",
        oar_client=lost_client,  # type: ignore[arg-type]
    )
    with pytest.raises(CodexChatAgentError) as lost_exc:
        lost_adapter.start_turn("Disconnected turn.")
    assert not isinstance(lost_exc.value, CodexChatTimeoutError)
    assert lost_adapter._unhealthy is True


def test_real_oar_daemon_distinguishes_confirmed_idle_abort_from_unconfirmed_abort_rpc_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Paired check on one isolated local OAR daemon: confirmed idle abort permits same-session reuse, whereas an abort RPC timeout surfaces oar_abort_unconfirmed and preserves the original turn link."""
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(runtime_dir=tmp_path / "oar_daemon", allow_scripted_runtime=True)
    try:
        # Arm 1: Confirmed idle abort stops the native turn and allows continuing in the same session.
        confirmed_adapter = OarChatAdapter.start(
            runtime_id="scripted",
            display_name="Antigravity",
            work_dir=tmp_path,
            permission_mode="unrestricted_explicit",
            idle_timeout_sec=0.1,
            oar_client=client,
            oar_scripted_turns=[
                {"delayMs": 3000, "text": "stalled-first"},
                {"text": "recovered-same-session"},
            ],
        )
        confirmed_key = confirmed_adapter._oar_session_key
        assert confirmed_key is not None
        with pytest.raises(CodexChatTimeoutError) as confirmed_exc:
            confirmed_adapter.start_turn("Slow turn 1")
        assert confirmed_exc.value.error_code == "idle_timeout"
        telemetry_after_confirmed = client.session_telemetry(confirmed_key, status_only=True)
        assert telemetry_after_confirmed["status"]["kind"] == "idle"
        assert confirmed_adapter.healthcheck() is True
        assert confirmed_adapter._turns.current_id() is None

        resumed_reply = confirmed_adapter.start_turn("Follow-up turn")
        assert resumed_reply["message"] == "recovered-same-session"
        assert confirmed_adapter._oar_session_key == confirmed_key

        # Arm 2: On the same daemon, a single abort RPC timeout leaves the native turn running;
        # the adapter must surface oar_abort_unconfirmed, mark non-reusable, and preserve original turn association.
        unconfirmed_adapter = OarChatAdapter.start(
            runtime_id="scripted",
            display_name="Antigravity",
            work_dir=tmp_path,
            permission_mode="unrestricted_explicit",
            idle_timeout_sec=0.1,
            oar_client=client,
            oar_scripted_turns=[
                {"delayMs": 3000, "text": "still-running-turn"},
                {"text": "after-explicit-interrupt"},
            ],
        )
        unconfirmed_key = unconfirmed_adapter._oar_session_key
        assert unconfirmed_key is not None
        started_events: list[dict[str, object]] = []

        real_abort = client.abort
        fault_remaining = True

        def fault_abort_once(
            session_key: str, *, expected_turn_id: str | None = None, timeout: float | None = None
        ) -> dict[str, object]:
            nonlocal fault_remaining
            if fault_remaining and session_key == unconfirmed_key:
                fault_remaining = False
                raise TimeoutError("simulated abort control RPC timeout")
            return real_abort(session_key, expected_turn_id=expected_turn_id, timeout=timeout)

        monkeypatch.setattr(client, "abort", fault_abort_once)

        with pytest.raises(CodexChatAgentError) as unconfirmed_exc:
            unconfirmed_adapter.start_turn(
                "Slow turn with abort fault",
                lambda kind, payload: started_events.append(dict(payload)) if kind == "turn.started" else None,
            )
        assert not isinstance(unconfirmed_exc.value, CodexChatTimeoutError)
        assert unconfirmed_exc.value.error_code == "oar_abort_unconfirmed"
        assert "cancellation" in str(unconfirmed_exc.value).lower()
        assert "unconfirmed" in str(unconfirmed_exc.value).lower()
        gate = unconfirmed_exc.value.gate or {}
        assert "retry in the same session" not in str(gate.get("next_action") or "").lower()

        telemetry_while_unconfirmed = client.session_telemetry(unconfirmed_key, status_only=True)
        assert telemetry_while_unconfirmed["status"]["kind"] == "running"
        assert unconfirmed_adapter.healthcheck() is False

        assert len(started_events) == 1
        original_turn_id = str(started_events[0]["upstream_turn_id"])
        assert original_turn_id
        assert original_turn_id in str(unconfirmed_exc.value)
        assert unconfirmed_adapter._turns.current_id() == original_turn_id

        # Bare retry in the same session is blocked while cancellation remains unconfirmed.
        with pytest.raises(CodexChatAgentError) as retry_exc:
            unconfirmed_adapter.start_turn("Premature bare retry")
        assert retry_exc.value.error_code == "oar_abort_unconfirmed"
        assert original_turn_id in str(retry_exc.value)

        # Explicit interrupt against the preserved original turn ID confirms stop and restores session health.
        unconfirmed_adapter.interrupt_turn(original_turn_id)
        assert client.session_telemetry(unconfirmed_key, status_only=True)["status"]["kind"] == "idle"
        assert unconfirmed_adapter._turns.current_id() is None
        assert unconfirmed_adapter.healthcheck() is True

        recovered_reply = unconfirmed_adapter.start_turn("Follow-up after confirmed interrupt")
        assert recovered_reply["message"] == "after-explicit-interrupt"
    finally:
        client.shutdown()
        client.close_transport()
