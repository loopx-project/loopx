"""Unit tests preventing synthetic fallback boilerplate from swallowing live-steered native Turn answers."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from loopx.capabilities.native_chat.turn_feedback import incomplete_turn_feedback
from loopx.capabilities.native_chat.steward_turn_execution import (
    _is_safe_visible_steered_answer,
    _resolve_live_steered_wait_answer,
)
from loopx.chat.store import ChatSessionStore
from loopx.extensions.lark import managed_inbox_steering as steering_mod
from loopx.extensions.lark.event_inbox import (
    ingest_lark_event_inbox,
    is_lark_event_inbox_processed,
)
from tests.extensions.test_lark_conversation_interaction import (
    _FakeLarkRunner,
)


def _write_inbox_config(project: Path, *, route_key: str, chat_id: str) -> Path:
    cfg_path = project / ".loopx" / "config" / f"{route_key}.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "route_key": route_key,
                "inbox_dir": f".loopx/inbox/{route_key}",
                "capture_scope": "configured_chat_all",
                "material_review": {"enabled": True, "drain_limit": 12},
                "reply": {
                    "enabled": True,
                    "bot_app_id": "cli_test",
                    "bot_open_id": "ou_bot_1",
                    "bot_display_name": "Context Bot",
                    "sender_profile": "context-bot",
                    "sender_identity": "bot",
                    "chat_id": chat_id,
                    "placement_policy": "source_thread",
                    "received_reaction_emoji": "Get",
                    "processing_reaction_emoji": "OnIt",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return cfg_path


def test_store_has_delivered_live_steer_reads_canonical_ingress_ledger(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path / "chat")
    session = store.create_session(
        goal_id="demo",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thr-demo-1",
    )
    sid = session["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="managed.adv.1", message="work", origin="native_loopx")
    tid = turn["turn_id"]

    assert store.has_delivered_live_steer(sid, tid) is False

    # Pending live_steering does not count as delivered.
    store.create_ingress_receipt(
        sid,
        client_ingress_id="inbox." + "a" * 64,
        mode="live_steering",
        message="hello",
        expected_turn_id=tid,
    )
    assert store.has_delivered_live_steer(sid, tid) is False

    # Pre-IO native_steering write while status is still pending must NOT count as delivered.
    store.update_ingress_receipt(
        sid,
        "inbox." + "a" * 64,
        native_steering={"local_turn_id": tid, "thread_id": "thr-demo-1", "turn_id": "up-1"},
    )
    assert store.has_delivered_live_steer(sid, tid) is False

    # Failed live_steering receipt with pre-IO native_steering must stay False.
    store.update_ingress_receipt(
        sid,
        "inbox." + "a" * 64,
        status="failed",
        error_code="live_steering_rejected",
    )
    assert store.has_delivered_live_steer(sid, tid) is False

    # OAR queued_next_turn receipt (status=delivered, landed=queued) must NOT trigger current-turn promotion.
    store.create_ingress_receipt(
        sid,
        client_ingress_id="inbox." + "b" * 64,
        mode="live_steering",
        message="next turn question",
        expected_turn_id=tid,
    )
    store.update_ingress_receipt(
        sid,
        "inbox." + "b" * 64,
        status="delivered",
        active_turn_id=tid,
        native_steering={
            "local_turn_id": tid,
            "landed": "queued",
            "delivery_mode": "queued_next_turn",
        },
    )
    assert store.has_delivered_live_steer(sid, tid) is False

    # OAR confirmed mid-turn steer (status=delivered, landed=steered) returns True.
    store.update_ingress_receipt(
        sid,
        "inbox." + "b" * 64,
        native_steering={
            "local_turn_id": tid,
            "landed": "steered",
            "delivery_mode": "mid_turn_steer",
        },
    )
    assert store.has_delivered_live_steer(sid, tid) is True

    # Standard Codex delivered live_steering (no landed/delivery_mode fields) returns True; other turn_id stays False.
    store.create_ingress_receipt(
        sid,
        client_ingress_id="inbox." + "c" * 64,
        mode="live_steering",
        message="codex steer",
        expected_turn_id=tid,
    )
    store.update_ingress_receipt(sid, "inbox." + "c" * 64, status="delivered", active_turn_id=tid)
    assert store.has_delivered_live_steer(sid, tid) is True
    assert store.has_delivered_live_steer(sid, "other-turn-id") is False


def test_resolve_live_steered_wait_answer_blocks_truncated_control_json_and_unconfirmed_steers(
    tmp_path: Path,
) -> None:
    store = ChatSessionStore(tmp_path / "chat-exec")
    session = store.create_session(
        goal_id="demo",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thr-exec-1",
    )
    sid = session["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="managed.adv.2", message="work", origin="native_loopx")
    tid = turn["turn_id"]
    no_typed_built = {
        "turn_key": "tk-1",
        "result_kind": "wait",
        "classification": "no_typed_host_result",
    }

    # Unconfirmed pre-IO pending steer must NOT promote even a valid Markdown response.
    store.create_ingress_receipt(
        sid,
        client_ingress_id="inbox." + "d" * 64,
        mode="live_steering",
        message="status?",
        expected_turn_id=tid,
    )
    store.update_ingress_receipt(
        sid,
        "inbox." + "d" * 64,
        native_steering={"local_turn_id": tid},
    )
    assert (
        _resolve_live_steered_wait_answer(
            store,
            session_id=sid,
            turn_id=tid,
            built=no_typed_built,
            response={"message": "Still working on the task."},
            managed_answer="Unrelated wait summary.",
        )
        == ""
    )

    # OAR queued_next_turn receipt must NOT promote current-turn wait summary.
    store.update_ingress_receipt(
        sid,
        "inbox." + "d" * 64,
        status="delivered",
        active_turn_id=tid,
        native_steering={
            "local_turn_id": tid,
            "landed": "queued",
            "delivery_mode": "queued_next_turn",
        },
    )
    assert (
        _resolve_live_steered_wait_answer(
            store,
            session_id=sid,
            turn_id=tid,
            built={"turn_key": "tk-1", "result_kind": "wait", "classification": "wait"},
            response={"message": '{"result_kind": "wait", "summary": "Unrelated wait summary."}'},
            managed_answer="Unrelated wait summary.",
        )
        == ""
    )

    # Confirmed mid-turn steer promotes safe natural Markdown on no_typed_host_result...
    store.update_ingress_receipt(
        sid,
        "inbox." + "d" * 64,
        status="delivered",
        active_turn_id=tid,
        native_steering={
            "local_turn_id": tid,
            "landed": "steered",
            "delivery_mode": "mid_turn_steer",
        },
    )
    safe_markdown = "The multi-group bridge runs inside the LoopX Python `loopx-lark` extension."
    assert (
        _resolve_live_steered_wait_answer(
            store,
            session_id=sid,
            turn_id=tid,
            built=no_typed_built,
            response={"message": safe_markdown},
            managed_answer="",
        )
        == safe_markdown
    )

    # Technical Markdown discussing loopx_turn_result_v0 / "result_kind" / inline JSON snippets
    # must also be preserved across host-format fallback classifications after a confirmed steer.
    technical_steered = (
        '已完成修复：`parse_model_json` 不再把 `{"todo_id":"todo_1"}` 当成 `loopx_turn_result_v0`，'
        '也不会因为提到 `"result_kind"` 而吞掉回答。'
    )
    assert _is_safe_visible_steered_answer(technical_steered) is True
    for cls in ("no_typed_host_result", "unsupported_host_result_kind", "missing_host_execution_evidence"):
        assert (
            _resolve_live_steered_wait_answer(
                store,
                session_id=sid,
                turn_id=tid,
                built={"turn_key": "tk-1", "result_kind": "wait", "classification": cls},
                response={"message": technical_steered},
                managed_answer="",
            )
            == technical_steered
        )

    # ...but MUST reject truncated or malformed Turn / ManagedInbox control JSON payloads.
    unsafe_payloads = (
        '{"schema_version": "loopx_turn_result_v0", "inbox_actions": [{"read_token": "abc',
        '```json\n{"result_kind": "wait", "inbox_read": {"read_token": "deadbeef"}',
        'Partial update\n{"inbox_actions": [{"acknowledge_command": "loopx ack"}]}',
        'Review output\n<loopx-review-json>\n{"verdict": "request_changes"',
        '{"unclosed": true',
    )
    for payload in unsafe_payloads:
        assert _is_safe_visible_steered_answer(payload) is False
        assert (
            _resolve_live_steered_wait_answer(
                store,
                session_id=sid,
                turn_id=tid,
                built=no_typed_built,
                response={"message": payload},
                managed_answer="",
            )
            == ""
        )


def test_extract_turn_response_markdown_suppresses_synthetic_native_fallback_boilerplate() -> None:
    wait_native = {"status": "stopped", "result_kind": "wait", "ok": True}
    fallback_text = incomplete_turn_feedback(wait_native)
    assert fallback_text == "本轮等待后续执行条件。"

    # Synthetic fallback boilerplate must be suppressed so Lark never delivers or false-ACKs it.
    assert steering_mod._extract_turn_response_markdown(
        {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": fallback_text,
            "native_loopx": wait_native,
        }
    ) == ""

    # Genuine Markdown answer on the exact same stopped/wait native Turn is preserved verbatim.
    real_answer = "当前飞书多群接入使用的是 LoopX Python `loopx-lark` 扩展，而非 Workbench 代码。"
    assert steering_mod._extract_turn_response_markdown(
        {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": real_answer,
            "native_loopx": wait_native,
        }
    ) == real_answer


def test_finalize_managed_inbox_mention_suppresses_fallback_and_preserves_real_steered_answer(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    inbox_cfg = _write_inbox_config(project, route_key="group_a", chat_id="oc_group_a")
    for idx, mid in enumerate(("om_fallback_01", "om_real_ans_01"), start=1):
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_cfg,
            execute=True,
            events=[{
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{idx}",
                "message_id": mid,
                "chat_id": "oc_group_a",
                "create_time": "1765980000000",
                "sender_type": "user",
                "sender_id": "ou_user_1",
                "content": json.dumps({"text": f"@Bot question {idx}"}),
                "mentions": [{"id": {"open_id": "ou_bot_1"}, "name": "Bot"}],
            }],
        )

    controller = SimpleNamespace(coordination_runtime_root=runtime)
    session = {
        "session_id": "sess-steer-1",
        "goal_id": "demo",
        "managed_agent_id": "worker-1",
        "continue_goal": True,
        "continuation_reply_routes": ["group_a"],
    }

    # Case 1: Synthetic wait fallback -> MUST NOT reply to Lark and MUST NOT ACK!
    steering_mod._record_managed_delivery_binding(
        runtime_root=runtime,
        session_id="sess-steer-1",
        turn_id="turn-fallback-1",
        goal_id="demo",
        agent_id="worker-1",
        kind="live_steer",
        route="group_a",
        message_id="om_fallback_01",
        client_ingress_id="inbox." + "1" * 64,
        project=project,
        config_path=inbox_cfg,
    )
    runner1 = _FakeLarkRunner()
    wait_native: dict[str, Any] = {"status": "stopped", "result_kind": "wait", "ok": True}
    res1 = steering_mod.finalize_managed_inbox_mention_turn(
        controller,
        session=session,
        turn={"turn_id": "turn-fallback-1", "status": "completed"},
        response={
            "schema_version": "loopx_chat_agent_response_v0",
            "message": incomplete_turn_feedback(wait_native),
            "native_loopx": wait_native,
        },
        runner=runner1,
    )
    assert len(res1) == 1
    assert res1[0]["delivered"] is False
    assert res1[0]["status"] == "answer_empty"
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_cfg, message_id="om_fallback_01") is False

    # Case 2: Preserved real steered Markdown answer on the same wait native Turn -> delivered & ACKed!
    steering_mod._record_managed_delivery_binding(
        runtime_root=runtime,
        session_id="sess-steer-1",
        turn_id="turn-real-2",
        goal_id="demo",
        agent_id="worker-1",
        kind="live_steer",
        route="group_a",
        message_id="om_real_ans_01",
        client_ingress_id="inbox." + "2" * 64,
        project=project,
        config_path=inbox_cfg,
    )
    runner2 = _FakeLarkRunner()
    res2 = steering_mod.finalize_managed_inbox_mention_turn(
        controller,
        session=session,
        turn={"turn_id": "turn-real-2", "status": "completed"},
        response={
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "Verified answer: multi-group ingress uses the loopx-lark extension.",
            "native_loopx": wait_native,
        },
        runner=runner2,
    )
    assert len(res2) == 1
    assert res2[0]["delivered"] is True, res2[0]
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_cfg, message_id="om_real_ans_01") is True
