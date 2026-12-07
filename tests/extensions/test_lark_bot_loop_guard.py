"""End-to-end tests for shared-chat cross-bot loop guard in Lark Goal Topics."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from loopx.extensions.lark import goal_topic_runtime as runtime
from loopx.extensions.lark.bot_loop_guard import (
    BOT_LOOP_STATE_DIR,
    bot_loop_state_path,
    close_bot_loop_prune_cursors,
    evaluate_lark_bot_loop_guard,
    resolve_bot_loop_thread_scope,
)
from loopx.extensions.lark.event_inbox import (
    is_lark_event_inbox_processed,
    project_lark_event_inbox_urgency,
)
from loopx.extensions.lark.goal_channel_contracts import (
    LarkTopicEventDecisionReason,
    read_goal_channel_binding,
)
from loopx.extensions.lark.goal_channel_targets import read_goal_channel_targets
from loopx.extensions.lark.goal_topic_connections import connect_lark_goal_topic
from loopx.extensions.lark.goal_topic_routing import CaptureScope, IngressMode

CHAT_ID = "oc_bot_loop_guard_fixture"
STEWARD_APP_ID = "cli_steward_bot_fixture"
WORKER_APP_ID = "cli_worker_bot_fixture"
STEWARD_PROFILE = "steward_bot"
WORKER_PROFILE = "worker_bot"
TOPIC_ROOT_A = "om_topic_root_alpha"
TOPIC_ROOT_B = "om_topic_root_beta"


@pytest.fixture(autouse=True)
def _close_prune_cursors_between_tests():
    close_bot_loop_prune_cursors()
    try:
        yield
    finally:
        close_bot_loop_prune_cursors()


def _reply_runner(replies: dict[str, Any]):
    counter = {"n": 0}

    def run(args: list[str]) -> dict[str, Any]:
        if args[3:6] == ["auth", "status", "--verify"]:
            profile = args[args.index("--profile") + 1] if "--profile" in args else STEWARD_PROFILE
            app_name = "LoopX Steward" if profile == STEWARD_PROFILE else "LoopX Worker"
            payload: Any = {
                "identities": {
                    "bot": {
                        "available": True,
                        "verified": True,
                        "appName": app_name,
                    }
                }
            }
        elif args[3:6] == ["im", "chats", "get"]:
            payload = {"data": {"chat_id": CHAT_ID}}
        elif "+messages-reply" in args or "+messages-send" in args:
            if "--content" in args:
                raw_content = args[args.index("--content") + 1]
                msg_type = "post"
                reply_text = json.loads(raw_content)["zh_cn"]["content"][0][0]["text"]
            else:
                reply_text = args[args.index("--text") + 1]
                raw_content = json.dumps({"text": reply_text}, ensure_ascii=False)
                msg_type = "text"
            if "--dry-run" in args:
                payload = {
                    "api": [
                        {
                            "body": {
                                "msg_type": msg_type,
                                "content": raw_content,
                            }
                        }
                    ]
                }
            else:
                counter["n"] += 1
                mid = f"om_sent_reply_{counter['n']}"
                replies.setdefault("sent", []).append(
                    {"message_id": mid, "text": reply_text, "msg_type": msg_type}
                )
                replies.setdefault("messages", {})[mid] = {
                    "message_id": mid,
                    "chat_id": CHAT_ID,
                    "msg_type": msg_type,
                    "body": {"content": raw_content},
                }
                payload = {"data": {"message_id": mid}}
        elif "+messages-mget" in args or "+messages-get" in args:
            mid = args[args.index("--message-ids") + 1]
            payload = {"data": {"items": [replies["messages"][mid]]}}
        else:
            payload = {"ok": True}
        return {"returncode": 0, "stdout": json.dumps(payload, ensure_ascii=False), "stderr": ""}

    return run


def _seed_shared_chat_steward_and_worker(
    tmp_path: Path,
    *,
    worker_ingress_mode: str = IngressMode.SESSION_QUEUE.value,
) -> dict[str, Any]:
    """Create one shared Lark group chat with a Steward manager and a Worker topic."""

    target_path = tmp_path / "targets.json"
    manager_binding_path = tmp_path / "manager_binding.json"
    worker_binding_path = tmp_path / "worker_binding.json"
    registry_path = tmp_path / "registry.json"
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    registry_payload: dict[str, Any] = {
        "schema_version": "loopx_project_registry_v0",
        "goals": [
            {
                "id": "goal-alpha",
                "title": "Goal Alpha",
                "repo": str(repo_dir),
                "active": True,
                "registered_agents": [
                    {"agent_id": "agent-worker", "role": "worker"},
                ],
            }
        ],
    }
    registry_path.write_text(json.dumps(registry_payload), encoding="utf-8")

    setup_state: dict[str, str] = {}

    def setup_runner(args: list[str], _cwd: object, _timeout: object) -> dict[str, Any]:
        profile = args[args.index("--profile") + 1] if "--profile" in args else STEWARD_PROFILE
        app_id = STEWARD_APP_ID if profile == STEWARD_PROFILE else WORKER_APP_ID
        app_name = "LoopX Steward" if profile == STEWARD_PROFILE else "LoopX Worker"
        if "auth" in args and "check" in args:
            payload: Any = {
                "ok": True,
                "granted": ["im:message", "im:message:readonly"],
                "missing": [],
            }
        elif "auth" in args and "status" in args:
            payload = {
                "appId": app_id,
                "identities": {
                    "bot": {
                        "available": True,
                        "verified": True,
                        "appName": app_name,
                    }
                },
            }
        elif "chats" in args and "get" in args:
            payload = {"data": {"chat_id": CHAT_ID}}
        elif "+chat-members-list" in args:
            payload = {"data": {"chats": [{"app_id": app_id}]}}
        elif "+messages-send" in args:
            setup_state["topic_text"] = args[args.index("--text") + 1]
            payload = {
                "api": [{"body": {"msg_type": "text"}}]
                if "--dry-run" in args
                else {"data": {"message_id": TOPIC_ROOT_A}},
            }
        elif "+messages-mget" in args:
            payload = {
                "data": {
                    "items": [
                        {
                            "message_id": TOPIC_ROOT_A,
                            "chat_id": CHAT_ID,
                            "msg_type": "text",
                            "body": {"content": setup_state.get("topic_text", "Goal Alpha Topic")},
                        }
                    ]
                }
            }
        else:
            payload = {"ok": True}
        return {"returncode": 0, "stdout": json.dumps(payload), "stderr": ""}

    # 1. Manager (Steward) connection in the shared chat.
    steward_result = connect_lark_goal_topic(
        registry=registry_payload,
        goal_id="goal-alpha",
        app_ref=STEWARD_PROFILE,
        chat_id=CHAT_ID,
        binding_path=manager_binding_path,
        target_path=target_path,
        registry_path=registry_path,
        runner=setup_runner,
        execute=True,
        conversation_kind="manager",
        session_id="steward-session",
        executor_endpoint_id="codex",
    )
    assert steward_result["ok"] is True

    # 2. Separate Worker Bot target + Worker Topic connection in the SAME chat.
    worker_result = connect_lark_goal_topic(
        registry=registry_payload,
        goal_id="goal-alpha",
        app_ref=WORKER_PROFILE,
        chat_id=CHAT_ID,
        binding_path=worker_binding_path,
        target_path=target_path,
        registry_path=registry_path,
        runner=setup_runner,
        execute=True,
        agent_id="agent-worker",
        session_id="worker-session",
        ingress_mode=worker_ingress_mode,
        capture_scope=CaptureScope.ADDRESSED_ONLY.value,
    )
    assert worker_result["ok"] is True

    return {
        "targets": read_goal_channel_targets(target_path),
        "manager_bindings": {"goal-alpha": read_goal_channel_binding(manager_binding_path)},
        "worker_bindings": {"goal-alpha": read_goal_channel_binding(worker_binding_path)},
    }


def _event(
    *,
    message_id: str,
    sender_type: str,
    sender_id: str,
    mentions: list[dict[str, str]],
    content: str,
    root_id: str = "",
    thread_id: str = "",
    create_time: str | None = None,
    historical: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "chat_id": CHAT_ID,
        "message_id": message_id,
        "event_id": f"evt_{message_id}",
        "sender_type": sender_type,
        "sender_id": sender_id,
        "mentions": mentions,
        "create_time": create_time or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "content": content,
    }
    if root_id:
        payload["root_id"] = root_id
    if thread_id:
        payload["thread_id"] = thread_id
    if historical:
        payload["historical_context_only"] = True
    return payload


def test_worker_to_steward_admitted_while_cross_bot_ping_pong_trips_and_human_resets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Single-hop worker->steward works; multi-hop bot ping-pong stops; human resets."""

    fixture = _seed_shared_chat_steward_and_worker(tmp_path)
    runtime_root = tmp_path / "runtime"
    monkeypatch.setattr(runtime, "ensure_lark_event_inbox_received_reaction", lambda **_: {"ok": True})

    answers: list[str] = []
    observed_context_materials: list[list[dict[str, Any]]] = []
    replies: dict[str, Any] = {}

    def answer(route: dict[str, Any], text: str) -> dict[str, Any]:
        answers.append(f"{route.get('conversation_kind', 'worker')}:{text}")
        observed_context_materials.append(list(route.get("context_materials") or []))
        return {
            "response_text": f"Ack turn {len(answers)}",
            "effect_receipt": runtime._session_turn_effect(route),
        }

    runner = _reply_runner(replies)
    t_base = datetime.now(UTC) - timedelta(seconds=30)

    # Initial human message H0 before bot hops (later replayed to verify old human
    # redelivery cannot clear a newer cooldown).
    h0_event = _event(
        message_id="om_human_initial_0",
        sender_type="user",
        sender_id="ou_owner_human",
        mentions=[],
        content="Kick off the review workflow.",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=1)).isoformat().replace("+00:00", "Z"),
    )
    h0_res = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=h0_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert h0_res["status"] == "context_only_captured"

    # Hop 1: Worker Bot mentions Steward (intended worker -> steward entry point).
    hop1_event = _event(
        message_id="om_worker_to_steward_1",
        sender_type="app",
        sender_id=WORKER_APP_ID,
        mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
        content="@LoopX Steward gate ready for owner review",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=5)).isoformat().replace("+00:00", "Z"),
    )
    hop1 = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=hop1_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hop1["status"] == "replied_and_acknowledged", hop1
    assert len(answers) == 1

    # Hop 2: Steward Bot replies mentioning Worker Bot in the same topic (hop 2 of 2).
    hop2_event = _event(
        message_id="om_steward_to_worker_2",
        sender_type="app",
        sender_id=STEWARD_APP_ID,
        mentions=[{"id": WORKER_APP_ID, "name": "LoopX Worker"}],
        content="@LoopX Worker please verify artifact hash",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
    )
    hop2 = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["worker_bindings"],
        event=hop2_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hop2["status"] == "replied_and_acknowledged", hop2
    assert len(answers) == 2

    # Hop 3: Worker Bot bounces back to Steward -> trips bot_loop_hop_limit!
    # Manager persists bot_loop_guarded=True so the event stays readable in the
    # next authorized Turn's context_materials without reply-due urgency.
    hop3_event = _event(
        message_id="om_worker_to_steward_3",
        sender_type="app",
        sender_id=WORKER_APP_ID,
        mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
        content="@LoopX Steward ping pong 3",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=15)).isoformat().replace("+00:00", "Z"),
    )
    hop3 = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=hop3_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hop3["status"] == "context_only_captured", hop3
    assert hop3["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_HOP_LIMIT.value
    assert hop3["turn_authorized"] is False
    assert hop3["model_invoked"] is False
    assert hop3["external_write_performed"] is False
    assert len(answers) == 2

    # Manager urgency projector must NOT treat loop-guarded hop3 as reply_due,
    # including when a loop-guarded bot message is a verified reply to the bot.
    manager_urgency = project_lark_event_inbox_urgency(
        project=runtime_root, config_path=Path(str(hop3["inbox_config_ref"]))
    )
    assert manager_urgency["reply_due"] is False
    assert manager_urgency["attention_required_count"] == 0

    from loopx.extensions.lark.event_inbox import (
        acknowledge_lark_event_inbox as _ack_inbox,
    )
    from loopx.extensions.lark.event_inbox import (
        ingest_lark_event_inbox as _ingest_inbox,
    )

    # Control: an unguarded verified reply with valid parent_id MUST project reply_due=True.
    unguarded_reply_canonical = runtime._canonical_topic_event(
        _event(
            message_id="om_worker_unguarded_reply_ctrl",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="verified reply control",
            root_id=TOPIC_ROOT_A,
            create_time=(t_base + timedelta(seconds=16)).isoformat().replace("+00:00", "Z"),
        )
    )
    unguarded_reply_canonical["parent_id"] = "om_steward_prev_reply_001"
    unguarded_reply_canonical["reply_to_bot"] = True
    unguarded_reply_canonical["reply_context_verified"] = True
    ctrl_seed = _ingest_inbox(
        project=runtime_root,
        config_path=Path(str(hop3["inbox_config_ref"])),
        events=[unguarded_reply_canonical],
        execute=True,
    )
    assert ctrl_seed["accepted_count"] == 1
    ctrl_urgency = project_lark_event_inbox_urgency(
        project=runtime_root, config_path=Path(str(hop3["inbox_config_ref"]))
    )
    assert ctrl_urgency["reply_due"] is True
    assert ctrl_urgency["attention_required_count"] == 1
    _ack_inbox(
        project=runtime_root,
        config_path=Path(str(hop3["inbox_config_ref"])),
        message_ids=["om_worker_unguarded_reply_ctrl"],
        execute=True,
    )

    # Guarded verified reply with the same valid parent_id MUST project reply_due=False.
    guarded_reply_canonical = runtime._canonical_topic_event(
        _event(
            message_id="om_worker_guarded_reply",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="verified reply while guarded",
            root_id=TOPIC_ROOT_A,
            create_time=(t_base + timedelta(seconds=16)).isoformat().replace("+00:00", "Z"),
        )
    )
    guarded_reply_canonical["parent_id"] = "om_steward_prev_reply_001"
    guarded_reply_canonical["reply_to_bot"] = True
    guarded_reply_canonical["reply_context_verified"] = True
    guarded_reply_canonical["bot_loop_guarded"] = True
    guarded_reply_canonical["bot_loop_guard_reason"] = LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    reply_seed = _ingest_inbox(
        project=runtime_root,
        config_path=Path(str(hop3["inbox_config_ref"])),
        events=[guarded_reply_canonical],
        execute=True,
    )
    assert reply_seed["accepted_count"] == 1
    manager_urgency_with_reply = project_lark_event_inbox_urgency(
        project=runtime_root, config_path=Path(str(hop3["inbox_config_ref"]))
    )
    assert manager_urgency_with_reply["reply_due"] is False
    assert manager_urgency_with_reply["attention_required_count"] == 0

    # Replaying old human message H0 must NOT clear the active cooldown!
    h0_replay = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=h0_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert h0_replay["status"] == "context_only_already_captured"

    # Hop 4 (Manager side): Subsequent bot mention during cooldown -> STILL bot_loop_cooldown.
    hop4_event = _event(
        message_id="om_worker_to_steward_4",
        sender_type="app",
        sender_id=WORKER_APP_ID,
        mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
        content="@LoopX Steward ping pong 4",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=20)).isoformat().replace("+00:00", "Z"),
    )
    hop4 = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=hop4_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hop4["status"] == "context_only_captured", hop4
    assert hop4["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    assert hop4["model_invoked"] is False
    assert len(answers) == 2

    # Hop 4b (Worker side): Steward mentioning Worker during cooldown -> ignored AND
    # durably acknowledged in processed.json so ProfileTopicIntake.finish() unlinks it.
    hop4_worker_event = _event(
        message_id="om_steward_to_worker_4b",
        sender_type="app",
        sender_id=STEWARD_APP_ID,
        mentions=[{"id": WORKER_APP_ID, "name": "LoopX Worker"}],
        content="@LoopX Worker still bouncing",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=21)).isoformat().replace("+00:00", "Z"),
    )
    hop4_worker = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["worker_bindings"],
        event=hop4_worker_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hop4_worker["status"] == "ignored", hop4_worker
    assert hop4_worker["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    assert hop4_worker["model_invoked"] is False
    assert len(answers) == 2
    assert is_lark_event_inbox_processed(
        project=runtime_root,
        config_path=Path(str(hop2["inbox_config_ref"])),
        message_id="om_steward_to_worker_4b",
    )

    # Public return packets must never leak raw chat, message, or sender identifiers.
    serialized_public = json.dumps([hop3, hop4, hop4_worker])
    for secret in (CHAT_ID, WORKER_APP_ID, STEWARD_APP_ID, "om_worker_to_steward_3"):
        assert secret not in serialized_public

    # Persisted private state lives under .loopx/state/lark-goal-topic-bot-loops/ with 0700/0600 perms.
    state_path = bot_loop_state_path(runtime_root, chat_id=CHAT_ID, thread_scope=TOPIC_ROOT_A)
    assert state_path is not None and state_path.is_file()
    assert stat.S_IMODE(state_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(state_path.stat().st_mode) == 0o600

    # Historical human backfill must NOT clear active cooldown.
    historical_human = _event(
        message_id="om_historical_human_1",
        sender_type="user",
        sender_id="ou_owner_human",
        mentions=[],
        content="old message from backfill",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=22)).isoformat().replace("+00:00", "Z"),
        historical=True,
    )
    hist_res = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=historical_human,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hist_res["reason"] == LarkTopicEventDecisionReason.HISTORICAL_CONTEXT_ONLY.value
    still_blocked = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=_event(
            message_id="om_worker_still_blocked",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
            content="@LoopX Steward still in cooldown",
            root_id=TOPIC_ROOT_A,
            create_time=(t_base + timedelta(seconds=23)).isoformat().replace("+00:00", "Z"),
        ),
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert still_blocked["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value

    # New live verified human message H1 resets the guard!
    human_event = _event(
        message_id="om_human_reset_1",
        sender_type="user",
        sender_id="ou_owner_human",
        mentions=[],
        content="Okay I reviewed both outputs, proceed with step 2.",
        root_id=TOPIC_ROOT_A,
        create_time=(t_base + timedelta(seconds=25)).isoformat().replace("+00:00", "Z"),
    )
    human_res = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=human_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert human_res["status"] == "context_only_captured"

    late_bot = {**hop3_event, "message_id": "om_pre_human_late", "event_id": "ev_pre_human_late"}
    for expected_status in ("context_only_captured", "context_only_already_captured"):
        late = runtime.process_lark_goal_topic_event(
            target_payload=fixture["targets"], binding_payloads=fixture["manager_bindings"],
            event=late_bot, runtime_root=runtime_root, answer=answer, reply_runner=runner,
        )
        assert late["status"] == expected_status
        assert late["reason"] == LarkTopicEventDecisionReason.HISTORICAL_CONTEXT_ONLY.value
        assert late["turn_authorized"] is False

    # Replaying previously rejected hop3 after human reset STILL keeps hop3 rejected!
    hop3_replay = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=hop3_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert hop3_replay["status"] == "context_only_already_captured"
    assert hop3_replay["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_HOP_LIMIT.value
    assert len(answers) == 2

    # Fresh worker -> steward mention after human reset is admitted immediately AND
    # receives the loop-guarded hop3 message in its manager context_materials!
    after_reset = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=_event(
            message_id="om_worker_after_human_reset",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
            content="@LoopX Steward step 2 completed",
            root_id=TOPIC_ROOT_A,
            create_time=(t_base + timedelta(seconds=28)).isoformat().replace("+00:00", "Z"),
        ),
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert after_reset["status"] == "replied_and_acknowledged", after_reset
    assert len(answers) == 3
    last_context_ids = {item["message_id"] for item in observed_context_materials[-1]}
    assert "om_worker_to_steward_3" in last_context_ids
    assert "om_human_reset_1" in last_context_ids

    # Even if guard decisions evict om_worker_to_steward_3 AND the replay omits create_time,
    # durable manager inbox persistence keeps it downgraded without starting a new turn.
    state_file = bot_loop_state_path(
        runtime_root,
        chat_id=CHAT_ID,
        thread_scope=resolve_bot_loop_thread_scope({"root_id": TOPIC_ROOT_A}),
    )
    assert state_file is not None
    guard_state = json.loads(state_file.read_text(encoding="utf-8"))
    guard_state["decisions"] = []
    guard_state["consecutive_bot_hops"] = 0
    guard_state["cooldown_until"] = None
    state_file.write_text(json.dumps(guard_state), encoding="utf-8")

    untimed_hop3 = {key: value for key, value in hop3_event.items() if key != "create_time"}
    evicted_untimed_replay = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=untimed_hop3,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert evicted_untimed_replay["status"] == "context_only_already_captured"
    assert evicted_untimed_replay["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_HOP_LIMIT.value
    assert evicted_untimed_replay["turn_authorized"] is False
    assert len(answers) == 3

    # Pre-existing unacknowledged inbox item (e.g. written earlier by historical sync)
    # must still persist bot_loop_guarded when first live delivery is held by loop guard,
    # so an untimed replay after 64-entry eviction and cooldown expiry never starts a turn.
    from loopx.extensions.lark.event_inbox import (
        existing_lark_event_inbox_bot_loop_guard,
        ingest_lark_event_inbox,
    )

    preexisting_event = _event(
        message_id="om_preexisting_sync_bot",
        sender_type="app",
        sender_id=WORKER_APP_ID,
        mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
        content="@LoopX Steward pre-synced bot event",
        root_id=TOPIC_ROOT_A,
    )
    preexisting_canonical = runtime._canonical_topic_event(preexisting_event)
    preexisting_canonical["historical_context_only"] = True
    seed_ingest = ingest_lark_event_inbox(
        project=runtime_root,
        config_path=Path(str(hop3["inbox_config_ref"])),
        events=[preexisting_canonical],
        execute=True,
    )
    assert seed_ingest["accepted_count"] == 1, seed_ingest
    assert (
        existing_lark_event_inbox_bot_loop_guard(
            project=runtime_root,
            config_path=Path(str(hop3["inbox_config_ref"])),
            message_id="om_preexisting_sync_bot",
        )
        is None
    )
    # Put guard in active cooldown (2 consecutive hops already recorded).
    guard_state = json.loads(state_file.read_text(encoding="utf-8"))
    guard_state["consecutive_bot_hops"] = 2
    guard_state["last_bot_hop_at"] = (datetime.now(UTC) - timedelta(seconds=5)).isoformat()
    guard_state["cooldown_until"] = (datetime.now(UTC) + timedelta(seconds=240)).isoformat()
    state_file.write_text(json.dumps(guard_state), encoding="utf-8")

    preexisting_live = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=preexisting_event,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert preexisting_live["status"] == "context_only_already_captured"
    assert preexisting_live["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    assert preexisting_live["turn_authorized"] is False
    assert (
        existing_lark_event_inbox_bot_loop_guard(
            project=runtime_root,
            config_path=Path(str(hop3["inbox_config_ref"])),
            message_id="om_preexisting_sync_bot",
        )
        == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    )
    assert len(answers) == 3

    # Evict guard decisions and clear cooldown, then replay untimed preexisting_event.
    guard_state = json.loads(state_file.read_text(encoding="utf-8"))
    guard_state["decisions"] = []
    guard_state["consecutive_bot_hops"] = 0
    guard_state["cooldown_until"] = None
    state_file.write_text(json.dumps(guard_state), encoding="utf-8")

    untimed_preexisting = {
        key: value for key, value in preexisting_event.items() if key != "create_time"
    }
    assert "create_time" not in untimed_preexisting
    preexisting_replay = runtime.process_lark_goal_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=fixture["manager_bindings"],
        event=untimed_preexisting,
        runtime_root=runtime_root,
        answer=answer,
        reply_runner=runner,
    )
    assert preexisting_replay["status"] == "context_only_already_captured"
    assert preexisting_replay["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    assert preexisting_replay["turn_authorized"] is False
    assert len(answers) == 3


def test_bot_loop_guard_thread_id_isolation_and_binary_corrupt_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """thread_id scopes stay isolated, non-UTF-8 corrupt state fails closed for bots and heals on human."""

    runtime_root = tmp_path / "runtime"
    t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=UTC)

    # 1. Separate thread_id values without root_id resolve to distinct scopes.
    scope_alpha = resolve_bot_loop_thread_scope({"thread_id": "omt_alpha"})
    scope_beta = resolve_bot_loop_thread_scope({"thread_id": "omt_beta"})
    assert scope_alpha == "thread:omt_alpha"
    assert scope_beta == "thread:omt_beta"

    for idx in range(1, 3):
        res = evaluate_lark_bot_loop_guard(
            runtime_root,
            event=_event(
                message_id=f"om_ta_{idx}",
                sender_type="app",
                sender_id=WORKER_APP_ID,
                mentions=[],
                content="hop",
                thread_id="omt_alpha",
            ),
            message_id=f"om_ta_{idx}",
            turn_authorized=True,
            now=t0 + timedelta(seconds=idx * 5),
        )
        assert res["allowed"] is True

    tripped_alpha = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_ta_3",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="hop 3",
            thread_id="omt_alpha",
        ),
        message_id="om_ta_3",
        turn_authorized=True,
        now=t0 + timedelta(seconds=15),
    )
    assert tripped_alpha["allowed"] is False
    assert tripped_alpha["reason"] == "bot_loop_hop_limit"

    admitted_beta = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_tb_1",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="independent thread",
            thread_id="omt_beta",
        ),
        message_id="om_tb_1",
        turn_authorized=True,
        now=t0 + timedelta(seconds=16),
    )
    assert admitted_beta["allowed"] is True
    assert admitted_beta["consecutive_bot_hops"] == 1

    # 2. Non-UTF-8 binary corruption fails closed for bots (no UnicodeDecodeError) and heals on human.
    path_beta = bot_loop_state_path(runtime_root, chat_id=CHAT_ID, thread_scope=scope_beta)
    assert path_beta is not None
    path_beta.write_bytes(b"\xff\xfe\x00invalid")

    corrupt_bot = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_tb_corrupt_bot",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="bot on binary corrupt state",
            thread_id="omt_beta",
        ),
        message_id="om_tb_corrupt_bot",
        turn_authorized=True,
        now=t0 + timedelta(seconds=20),
    )
    assert corrupt_bot["allowed"] is False
    assert corrupt_bot["reason"] == "bot_loop_cooldown"

    recover_human = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_tb_human_recover",
            sender_type="user",
            sender_id="ou_owner_human",
            mentions=[],
            content="human reset",
            thread_id="omt_beta",
        ),
        message_id="om_tb_human_recover",
        turn_authorized=True,
        now=t0 + timedelta(seconds=25),
    )
    assert recover_human["allowed"] is True
    repaired = json.loads(path_beta.read_text(encoding="utf-8"))
    assert repaired["consecutive_bot_hops"] == 0
    assert repaired["cooldown_until"] is None
    assert "om_tb_human_recover" in repaired["processed_human_reset_ids"]
    assert os.path.isfile(path_beta)

    # 3. Guard state write OSError must NEVER break normal human intake (fail open for humans, closed for bots).
    from loopx.extensions.lark import bot_loop_guard as guard_module

    def _raise_disk_full(_path: Path, _payload: object) -> None:
        raise OSError("simulated disk full")

    monkeypatch.setattr(guard_module, "write_private_json_atomic", _raise_disk_full)

    human_on_write_err = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_human_write_err",
            sender_type="user",
            sender_id="ou_owner_human",
            mentions=[],
            content="normal human turn during disk failure",
            thread_id="omt_write_err",
        ),
        message_id="om_human_write_err",
        turn_authorized=True,
        now=t0 + timedelta(seconds=30),
    )
    assert human_on_write_err["allowed"] is True
    assert human_on_write_err["reason"] == "guard_state_unavailable"

    bot_on_write_err = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_bot_write_err",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="bot mention during disk failure",
            thread_id="omt_write_err",
        ),
        message_id="om_bot_write_err",
        turn_authorized=True,
        now=t0 + timedelta(seconds=31),
    )
    assert bot_on_write_err["allowed"] is False
    assert bot_on_write_err["reason"] == "bot_loop_cooldown"


def test_property_parent_id_quote_chains_sender_parity_and_concurrent_burst(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Property & invariant suite: parent_id chains bounded, sender parity, historical fail-closed, concurrent burst."""
    from concurrent.futures import ThreadPoolExecutor

    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeStartupError
    from loopx.extensions.lark import bot_loop_guard as guard_module
    from loopx.extensions.lark.bot_loop_guard import (
        _normalize_event_at,
        classify_lark_event_sender,
    )

    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True)
    t0 = datetime(2026, 12, 5, 11, 0, 0, tzinfo=UTC)

    # 1. parent_id-only quote chain in a flat chat MUST map to chat_root and trip at hop 3.
    prev_id = "om_quote_0"
    outcomes: list[tuple[bool, str]] = []
    for hop in range(1, 7):
        msg_id = f"om_quote_{hop}"
        ev = _event(
            message_id=msg_id,
            sender_type="app",
            sender_id=WORKER_APP_ID if hop % 2 else STEWARD_APP_ID,
            mentions=[],
            content=f"quote hop {hop}",
        )
        ev["parent_id"] = prev_id
        assert resolve_bot_loop_thread_scope(ev) == "chat_root"
        res = evaluate_lark_bot_loop_guard(
            runtime_root,
            event=ev,
            message_id=msg_id,
            turn_authorized=True,
            now=t0 + timedelta(seconds=hop * 2),
            max_bot_hops=2,
        )
        outcomes.append((bool(res["allowed"]), str(res["reason"])))
        prev_id = msg_id
    assert [allowed for allowed, _ in outcomes] == [True, True, False, False, False, False]
    assert outcomes[2][1] == "bot_loop_hop_limit"
    assert all(reason == "bot_loop_cooldown" for _, reason in outcomes[3:])

    # 2. Historical bot event fails closed (aligned with TS), and sender classification handles case/nested shapes.
    hist_bot = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_hist_bot",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="backfill bot msg",
            historical=True,
        ),
        message_id="om_hist_bot",
        turn_authorized=True,
        now=t0 + timedelta(seconds=20),
    )
    assert hist_bot["allowed"] is False
    assert hist_bot["reason"] == "historical_context_only"

    for ev_shape, expected in (
        ({"sender_type": "app"}, "bot"),
        ({"sender_type": "APP"}, "bot"),
        ({"sender_type": "bot"}, "bot"),
        ({"sender": {"sender_type": "bot", "id": "cli_x"}}, "bot"),
        ({"sender_type": "user", "sender_id": "ou_123"}, "human"),
        ({"sender": {"sender_type": "USER", "id": "ou_123"}}, "human"),
        ({"sender_type": "user", "sender_id": "   "}, "other"),
        ({"sender_type": ""}, "other"),
    ):
        assert classify_lark_event_sender(ev_shape) == expected

    # 3. create_time boundary & microsecond/float normalization never produce year-5000+ timestamps.
    assert _normalize_event_at({"create_time": 100_000_000_000}) is not None
    assert _normalize_event_at({"create_time": 100_000_000_000})[:4] == "1973"
    assert _normalize_event_at({"create_time": 1_764_928_200_000_000})[:4] == "2025"
    assert _normalize_event_at({"create_time": "1764928200.5"})[:4] == "2025"
    for invalid_time in (float("nan"), 10**400, "9" * 5000, "0001-01-01T00:00:00+12:00"):
        assert _normalize_event_at({"create_time": invalid_time}) is None

    # 4. Concurrent burst across 8 threads admits at most max_bot_hops=2 with zero state corruption.
    concurrent_chat = "oc_concurrent_burst_test"
    def _submit(idx: int) -> bool:
        ev = {
            "chat_id": concurrent_chat,
            "message_id": f"om_conc_{idx}",
            "root_id": "om_conc_root",
            "sender_type": "app",
            "sender_id": WORKER_APP_ID,
            "create_time": str(int((t0 + timedelta(seconds=idx)).timestamp() * 1000)),
        }
        res = evaluate_lark_bot_loop_guard(
            runtime_root,
            event=ev,
            message_id=f"om_conc_{idx}",
            turn_authorized=True,
            now=t0 + timedelta(seconds=idx),
            max_bot_hops=2,
        )
        return bool(res["allowed"])

    with ThreadPoolExecutor(max_workers=8) as pool:
        admitted_flags = list(pool.map(_submit, range(12)))
    assert sum(admitted_flags) == 2

    # 5. EffectRuntimeStartupError fails closed for bots and open for humans instead of crashing uncaught.
    def _raise_startup(**_kwargs: object) -> dict[str, object]:
        raise EffectRuntimeStartupError("daemon restarting", diagnostic_code="runtime_startup_failed")

    monkeypatch.setattr(guard_module, "conversation_bot_loop_guard", _raise_startup)
    bot_on_rpc_err = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_bot_rpc_err",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[],
            content="bot during rpc outage",
            thread_id="omt_rpc_err",
        ),
        message_id="om_bot_rpc_err",
        turn_authorized=True,
        now=t0 + timedelta(seconds=40),
    )
    assert bot_on_rpc_err["allowed"] is False
    assert bot_on_rpc_err["reason"] == "bot_loop_cooldown"

    human_on_rpc_err = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_human_rpc_err",
            sender_type="user",
            sender_id="ou_owner_human",
            mentions=[],
            content="human during rpc outage",
            thread_id="omt_rpc_err",
        ),
        message_id="om_human_rpc_err",
        turn_authorized=True,
        now=t0 + timedelta(seconds=41),
    )
    assert human_on_rpc_err["allowed"] is True
    assert human_on_rpc_err["reason"] == "guard_state_unavailable"


def test_async_inbox_requires_admission_receipt_for_collector_items_and_survives_eviction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Collector-ingested items without an admission receipt must still evaluate the guard."""
    import loopx.extensions.lark.goal_topic_connections as connections
    from loopx.extensions.lark.bot_loop_guard import bot_loop_recipient_key
    from loopx.extensions.lark.event_inbox import (
        ingest_lark_event_inbox,
        is_lark_event_inbox_bot_loop_admitted,
    )

    monkeypatch.setattr(
        connections,
        "configure_goal_with_global_sync",
        lambda **_kwargs: {"ok": True},
    )
    fixture = _seed_shared_chat_steward_and_worker(
        tmp_path,
        worker_ingress_mode=IngressMode.ASYNC_INBOX.value,
    )
    repo_dir = tmp_path / "repo"
    runtime_root = tmp_path / "runtime"
    worker_bindings = fixture["worker_bindings"]
    t_base = datetime(2026, 12, 5, 13, 0, 0, tzinfo=UTC)

    def _worker_ev(msg_id: str, offset_sec: int, *, sender_type: str = "app", sender_id: str = STEWARD_APP_ID) -> dict[str, Any]:
        return _event(
            message_id=msg_id,
            sender_type=sender_type,
            sender_id=sender_id,
            mentions=[{"id": WORKER_APP_ID, "name": "LoopX Worker"}],
            content=f"@LoopX Worker task {msg_id}",
            root_id=TOPIC_ROOT_A,
            create_time=(t_base + timedelta(seconds=offset_sec)).isoformat().replace("+00:00", "Z"),
        )

    runner = _reply_runner({})

    def _process(ev: dict[str, Any]) -> dict[str, Any]:
        return runtime.process_lark_goal_topic_event(
            target_payload=fixture["targets"],
            binding_payloads=worker_bindings,
            event=ev,
            runtime_root=runtime_root,
            goal_contexts={"goal-alpha": {"work_dir": str(repo_dir)}},
            answer=lambda _ctx: "unused",
            reply_runner=runner,
        )

    # 1. Admit two hops on async_inbox worker route -> both receive durable admission receipts.
    hop1_ev = _worker_ev("om_async_admit_1", 1)
    hop1 = _process(hop1_ev)
    assert hop1["status"] == "queued_for_agent", hop1
    inbox_cfg = Path(str(hop1["inbox_config_ref"]))

    decision1 = runtime.decide_lark_topic_event(
        target_payload=fixture["targets"],
        binding_payloads=worker_bindings,
        event=hop1_ev,
        runtime_root=runtime_root,
    )
    worker_rk = bot_loop_recipient_key(decision1["route"])
    assert worker_rk is not None
    assert is_lark_event_inbox_bot_loop_admitted(
        project=repo_dir,
        config_path=inbox_cfg,
        message_id="om_async_admit_1",
        recipient_key=worker_rk,
    )
    assert not is_lark_event_inbox_bot_loop_admitted(
        project=repo_dir,
        config_path=inbox_cfg,
        message_id="om_async_admit_1",
        recipient_key="r_0000000000000000",
    )

    hop2 = _process(_worker_ev("om_async_admit_2", 3))
    assert hop2["status"] == "queued_for_agent", hop2

    # 2. Trip hop limit / cooldown on hop 3.
    hop3 = _process(_worker_ev("om_async_trip_3", 5))
    assert hop3["status"] == "ignored"
    assert hop3["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_HOP_LIMIT.value

    # 3. Collector ingests a brand-new bot message directly into the inbox WITHOUT evaluating
    #    the guard; processing the async route during cooldown MUST reject & terminally ACK it.
    unadmitted_ev = _worker_ev("om_collector_unadmitted_4", 7)
    raw_ingest = ingest_lark_event_inbox(
        project=repo_dir,
        config_path=inbox_cfg,
        events=[runtime._canonical_topic_event(unadmitted_ev)],
        execute=True,
    )
    assert raw_ingest["accepted_count"] == 1
    assert not is_lark_event_inbox_bot_loop_admitted(
        project=repo_dir,
        config_path=inbox_cfg,
        message_id="om_collector_unadmitted_4",
        recipient_key=worker_rk,
    )
    rejected = _process(unadmitted_ev)
    assert rejected["status"] == "ignored", rejected
    assert rejected["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    assert is_lark_event_inbox_processed(
        project=repo_dir,
        config_path=inbox_cfg,
        message_id="om_collector_unadmitted_4",
    )

    # 4. Evict guard decision history while cooldown stays active: previously admitted hop1
    #    MUST remain queued_for_agent thanks to its durable per-binding admission receipt.
    state_file = bot_loop_state_path(
        runtime_root,
        chat_id=CHAT_ID,
        thread_scope=resolve_bot_loop_thread_scope({"root_id": TOPIC_ROOT_A}),
    )
    assert state_file is not None
    state_payload = json.loads(state_file.read_text(encoding="utf-8"))
    state_payload["decisions"] = []
    state_file.write_text(json.dumps(state_payload), encoding="utf-8")

    redelivered_hop1 = _process(hop1_ev)
    assert redelivered_hop1["status"] == "queued_for_agent", redelivered_hop1

    # 5. Reset cooldown via live human, pre-ingest a fresh bot event via collector, then process:
    #    guard admits it and stamps bot_loop_admitted onto the existing file.
    human_reset_ev = _worker_ev("om_human_reset_async", 12, sender_type="user", sender_id="ou_owner_human")
    assert _process(human_reset_ev)["status"] == "queued_for_agent"

    late = _process(_worker_ev("om_after_reset_old_timestamp", 10))
    assert late["status"] == "ignored"
    assert late["reason"] == LarkTopicEventDecisionReason.HISTORICAL_CONTEXT_ONLY.value

    precollected_ev = _worker_ev("om_collector_then_admitted", 15)
    pre_res = ingest_lark_event_inbox(
        project=repo_dir,
        config_path=inbox_cfg,
        events=[runtime._canonical_topic_event(precollected_ev)],
        execute=True,
    )
    assert pre_res["accepted_count"] == 1
    admitted_pre = _process(precollected_ev)
    assert admitted_pre["status"] == "queued_for_agent", admitted_pre
    assert is_lark_event_inbox_bot_loop_admitted(
        project=repo_dir,
        config_path=inbox_cfg,
        message_id="om_collector_then_admitted",
        recipient_key=worker_rk,
    )


def test_pruner_serializes_with_writer_lock_rechecks_freshness_and_retains_lock_inode(
    tmp_path: Path,
) -> None:
    """Pruning must never delete a locked or freshly updated state file or unlink its .lock inode."""
    from loopx.extensions.lark.bot_loop_guard import (
        _PRUNE_META_FILENAME,
        _prune_stale_state_files,
    )
    from loopx.file_lock import LockAcquireTimeoutError, exclusive_file_lock

    state_dir = tmp_path / "state"
    bucket_dir = state_dir / "00"
    bucket_dir.mkdir(parents=True)
    stale_path = bucket_dir / "00aa1111222233334444555566667777.json"
    current_path = bucket_dir / "00ff1111222233334444555566667777.json"
    stale_path.write_text('{"schema_version":"loopx_conversation_bot_loop_guard_v0"}', encoding="utf-8")
    current_path.write_text('{"schema_version":"loopx_conversation_bot_loop_guard_v0"}', encoding="utf-8")

    now_epoch = datetime(2026, 12, 5, 14, 0, 0, tzinfo=UTC).timestamp()
    stale_epoch = now_epoch - (9 * 24 * 3600)
    os.utime(stale_path, (stale_epoch, stale_epoch))

    # 1. While writer holds exclusive_file_lock(stale_path), pruning MUST skip it and keep the lock intact.
    with exclusive_file_lock(stale_path, operation="test_writer") as lock_path:
        lock_inode = lock_path.stat().st_ino
        pruned = _prune_stale_state_files(
            state_dir,
            current_path=current_path,
            now_epoch=now_epoch,
            interval_seconds=0.0,
        )
        assert pruned == 0
        assert stale_path.is_file()
        assert lock_path.is_file()
        assert lock_path.stat().st_ino == lock_inode
        # A concurrent writer still cannot acquire a second lock while the first holds it.
        with pytest.raises(LockAcquireTimeoutError):
            with exclusive_file_lock(stale_path, operation="test_rival", timeout_seconds=0.0):
                pass

    # 2. If freshness changed before deletion, rechecking under lock preserves the file.
    (state_dir / _PRUNE_META_FILENAME).unlink(missing_ok=True)
    os.utime(stale_path, (now_epoch, now_epoch))
    pruned_fresh = _prune_stale_state_files(
        state_dir,
        current_path=current_path,
        now_epoch=now_epoch + 1.0,
        interval_seconds=0.0,
    )
    assert pruned_fresh == 0
    assert stale_path.is_file()

    # 3. Once unlocked and stale, pruning deletes ONLY the JSON file and retains the .lock inode.
    (state_dir / _PRUNE_META_FILENAME).unlink(missing_ok=True)
    os.utime(stale_path, (stale_epoch, stale_epoch))
    pruned_stale = _prune_stale_state_files(
        state_dir,
        current_path=current_path,
        now_epoch=now_epoch + 2.0,
        interval_seconds=0.0,
    )
    assert pruned_stale == 1
    assert not stale_path.exists()
    assert lock_path.is_file()
    assert lock_path.stat().st_ino == lock_inode


def test_maintenance_pruning_runs_outside_event_lock_with_constant_amortized_io(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Normal updates stay O(1) across buckets, bound iteration count, and never scan under event lock."""
    from contextlib import contextmanager

    from loopx.extensions.lark import bot_loop_guard as guard_module
    from loopx.extensions.lark.bot_loop_guard import (
        BOT_LOOP_STATE_DIR,
        _PRUNE_BUDGET_ENTRIES,
        _PRUNE_INTERVAL_SECONDS,
    )

    runtime_root = tmp_path / "runtime"
    state_dir = runtime_root / BOT_LOOP_STATE_DIR
    state_dir.mkdir(parents=True)
    t0 = datetime(2026, 12, 5, 15, 0, 0, tzinfo=UTC)
    now_ts = t0.timestamp()
    created_paths: list[Path] = []
    for i in range(136):
        bucket = f"{(i * 2) % 256:02x}"
        bucket_dir = state_dir / bucket
        bucket_dir.mkdir(exist_ok=True)
        p = bucket_dir / f"{bucket}{i:030x}.json"
        p.write_text('{"schema_version":"loopx_conversation_bot_loop_guard_v0"}', encoding="utf-8")
        os.utime(p, (now_ts, now_ts))
        created_paths.append(p)

    event_lock_depth = 0
    scandir_calls = 0
    scandir_inside_event_lock = 0
    dir_entries_iterated = 0
    stat_calls_in_scandir = 0
    real_lock = guard_module.exclusive_file_lock
    real_scandir = guard_module.os.scandir

    @contextmanager
    def _tracking_lock(path: Path, *args: Any, **kwargs: Any):
        nonlocal event_lock_depth
        is_event = kwargs.get("operation") == "lark_bot_loop_guard"
        if is_event:
            event_lock_depth += 1
        try:
            with real_lock(path, *args, **kwargs) as locked:
                yield locked
        finally:
            if is_event:
                event_lock_depth -= 1

    class _CountingEntry:
        def __init__(self, inner: os.DirEntry[str]) -> None:
            self._inner = inner
            self.name = inner.name
            self.path = inner.path

        def stat(self, *args: Any, **kwargs: Any) -> os.stat_result:
            nonlocal stat_calls_in_scandir
            stat_calls_in_scandir += 1
            return self._inner.stat(*args, **kwargs)

        def __getattr__(self, attr: str) -> Any:
            return getattr(self._inner, attr)

    class _CountingScandir:
        def __init__(self, target: Any) -> None:
            self._cm = real_scandir(target)
            self._it = self._cm

        def __enter__(self):
            self._it = self._cm.__enter__()
            return self

        def __exit__(self, *exc: Any):
            return self._cm.__exit__(*exc)

        def __iter__(self):
            return self

        def __next__(self):
            nonlocal dir_entries_iterated
            item = next(self._it)
            dir_entries_iterated += 1
            return _CountingEntry(item)

    def _tracking_scandir(target: Any):
        nonlocal scandir_calls, scandir_inside_event_lock
        if not isinstance(target, (str, os.PathLike)):
            return real_scandir(target)
        target_path = Path(target)
        if target_path != state_dir and state_dir not in target_path.parents:
            return real_scandir(target)
        scandir_calls += 1
        if event_lock_depth > 0:
            scandir_inside_event_lock += 1
        return _CountingScandir(target)

    monkeypatch.setattr(guard_module, "exclusive_file_lock", _tracking_lock)
    monkeypatch.setattr(guard_module.os, "scandir", _tracking_scandir)

    for step in range(5):
        res = evaluate_lark_bot_loop_guard(
            runtime_root,
            event=_event(
                message_id=f"om_hot_{step}",
                sender_type="user",
                sender_id="ou_owner_human",
                mentions=[],
                content=f"human {step}",
                thread_id="omt_hot_perf",
                create_time=(t0 + timedelta(seconds=step * 2)).isoformat().replace("+00:00", "Z"),
            ),
            message_id=f"om_hot_{step}",
            turn_authorized=True,
            now=t0 + timedelta(seconds=step * 2),
        )
        assert res["allowed"] is True

    assert scandir_inside_event_lock == 0
    assert scandir_calls <= _PRUNE_BUDGET_ENTRIES
    assert dir_entries_iterated <= _PRUNE_BUDGET_ENTRIES
    assert stat_calls_in_scandir <= _PRUNE_BUDGET_ENTRIES

    # Rate-limited: updates 2..5 did not trigger any additional sweeps.
    scandir_after_first = scandir_calls
    entries_after_first = dir_entries_iterated
    evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_hot_rate_limited",
            sender_type="user",
            sender_id="ou_owner_human",
            mentions=[],
            content="within interval",
            thread_id="omt_hot_perf",
            create_time=(t0 + timedelta(seconds=20)).isoformat().replace("+00:00", "Z"),
        ),
        message_id="om_hot_rate_limited",
        turn_authorized=True,
        now=t0 + timedelta(seconds=20),
    )
    assert scandir_calls == scandir_after_first
    assert dir_entries_iterated == entries_after_first

    # Incremental bucket cursor advancement: mark 5 files across spread-out buckets stale
    # and sweep across due intervals until all 5 are reclaimed with strict O(1) work per sweep.
    stale_targets = [created_paths[idx] for idx in (0, 32, 64, 96, 127)]
    stale_mtime = now_ts - (9 * 24 * 3600)
    for target in stale_targets:
        os.utime(target, (stale_mtime, stale_mtime))

    sweep_time = t0
    for step in range(16):
        sweep_time = sweep_time + timedelta(seconds=_PRUNE_INTERVAL_SECONDS + 1)
        before_entries = dir_entries_iterated
        before_stats = stat_calls_in_scandir
        before_scandirs = scandir_calls
        evaluate_lark_bot_loop_guard(
            runtime_root,
            event=_event(
                message_id=f"om_cursor_{step}",
                sender_type="user",
                sender_id="ou_owner_human",
                mentions=[],
                content=f"cursor {step}",
                thread_id="omt_hot_perf",
                create_time=sweep_time.isoformat().replace("+00:00", "Z"),
            ),
            message_id=f"om_cursor_{step}",
            turn_authorized=True,
            now=sweep_time,
        )
        assert (dir_entries_iterated - before_entries) <= _PRUNE_BUDGET_ENTRIES
        assert (stat_calls_in_scandir - before_stats) <= _PRUNE_BUDGET_ENTRIES
        assert (scandir_calls - before_scandirs) <= _PRUNE_BUDGET_ENTRIES

    assert all(not target.exists() for target in stale_targets)
    # Recent files remain untouched.
    assert created_paths[1].is_file()


def test_pruning_reaches_dense_bucket_tails_and_preserves_live_records(tmp_path: Path) -> None:
    from loopx.extensions.lark import bot_loop_guard as guard

    now = datetime.now(UTC).timestamp()
    state_root = tmp_path / "state"
    (state_root / "00").mkdir(parents=True)
    (state_root / "01").mkdir()
    active = state_root / "00" / "active.json"
    active.write_text("{}", encoding="utf-8")
    stale = []
    fresh = []
    for directory in (state_root / "00", state_root / "01", state_root):
        for index in range(64):
            (directory / f"{index:032x}.json").write_text("{}", encoding="utf-8")
        # Use the real filesystem order. Keep a full sweep budget of fresh
        # entries ahead of the stale record on each platform.
        with os.scandir(directory) as entries:
            records = [Path(entry.path) for entry in entries
                       if entry.name.endswith(".json") and Path(entry.path) != active]
        fresh.append(records[0])
        stale.append(records[-1])
    for path in [active, *stale]:
        os.utime(path, (now - 9 * 86400, now - 9 * 86400))

    for _ in range(100):
        guard._prune_stale_state_files(state_root, current_path=active, now_epoch=now,
                                       budget=16, interval_seconds=0)
        if not any(path.exists() for path in stale):
            break
    assert not any(path.exists() for path in stale)
    assert all(path.exists() for path in [active, *fresh])


def test_prune_cursor_eviction_closes_the_iterator_and_retains_next_bucket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.extensions.lark import bot_loop_guard as guard

    monkeypatch.setattr(guard, "_MAX_PRUNE_CURSORS", 1)
    first, second = tmp_path / "first", tmp_path / "second"
    for root in (first, second):
        bucket = root / "00"
        bucket.mkdir(parents=True)
        for index in range(8):
            (bucket / f"{index}.json").write_text("{}", encoding="utf-8")
    now = datetime.now(UTC).timestamp()

    def sweep(root: Path) -> None:
        guard._prune_stale_state_files(root, current_path=root / "live.json", now_epoch=now,
                                       budget=2, interval_seconds=0)

    first_key = guard._prune_cursor_key(first)
    second_key = guard._prune_cursor_key(second)
    sweep(first)
    opened = guard._prune_cursors[first_key].entries
    sweep(second)
    assert next(opened, None) is None
    assert list(guard._prune_cursors) == [second_key]
    assert json.loads((first / guard._PRUNE_META_FILENAME).read_text())["bucket"] == 1
    sweep(first)
    assert json.loads((first / guard._PRUNE_META_FILENAME).read_text())["bucket"] > 1


def test_prune_cursor_handles_inode_swap_iteration_error_normalization_and_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inode replacement, mid-scan OSError, path aliases, close-fencing, and concurrent sweeps stay leak-free."""
    from loopx.extensions.lark import bot_loop_guard as guard

    now = datetime.now(UTC).timestamp()
    stale_epoch = now - 9 * 86400
    real_scandir = guard.os.scandir
    opens = closes = 0

    class _TrackedScan:
        def __init__(self, target: Any, *, fail_after: int | None = None) -> None:
            self._cm = real_scandir(target)
            self._it: Any = None
            self._seen = 0
            self._fail_after = fail_after
            self._entered = False

        def __enter__(self) -> _TrackedScan:
            nonlocal opens
            self._it = self._cm.__enter__()
            self._entered = True
            opens += 1
            return self

        def __exit__(self, *exc: Any) -> Any:
            nonlocal closes
            if self._entered:
                self._entered = False
                closes += 1
                return self._cm.__exit__(*exc)
            return False

        def __iter__(self) -> _TrackedScan:
            return self

        def __next__(self) -> os.DirEntry[str]:
            if self._fail_after is not None and self._seen >= self._fail_after:
                raise OSError("simulated EIO during readdir")
            item = next(self._it)
            self._seen += 1
            return item

    # 1. Directory inode replacement closes stale scandir FD immediately and scans the live replacement bucket.
    # Windows prevents renaming a directory with an active FindFirstFileW handle.
    if os.name != "nt":
        swap_root = tmp_path / "swap_state"
        swap_bucket = swap_root / "00"
        swap_bucket.mkdir(parents=True)
        for index in range(64):
            (swap_bucket / f"old_{index:03d}.json").write_text("{}", encoding="utf-8")

        opens = closes = 0
        with monkeypatch.context() as mp:
            mp.setattr(guard.os, "scandir", lambda target: _TrackedScan(target))
            guard._prune_stale_state_files(
                swap_root, current_path=swap_bucket / "live.json", now_epoch=now, budget=16, interval_seconds=0,
            )
            assert opens == 1 and closes == 0

            renamed_away = tmp_path / "00_renamed_away"
            swap_bucket.rename(renamed_away)
            swap_bucket.mkdir()
            new_stale = []
            for index in range(4):
                path = swap_bucket / f"new_stale_{index}.json"
                path.write_text("{}", encoding="utf-8")
                os.utime(path, (stale_epoch, stale_epoch))
                new_stale.append(path)

            pruned = guard._prune_stale_state_files(
                swap_root, current_path=swap_bucket / "live.json", now_epoch=now + 1, budget=16, interval_seconds=0,
            )
            assert pruned == 4
            assert not any(path.exists() for path in new_stale)
            assert opens == closes

    # 2. Mid-iteration OSError closes the underlying scandir FD, evicts the cursor, and lets next sweep advance.
    err_root = tmp_path / "err_state"
    err_b0 = err_root / "00"
    err_b1 = err_root / "01"
    err_b0.mkdir(parents=True)
    err_b1.mkdir(parents=True)
    for index in range(12):
        (err_b0 / f"e0_{index:02d}.json").write_text("{}", encoding="utf-8")
    stale_b1 = err_b1 / "stale_after_err.json"
    stale_b1.write_text("{}", encoding="utf-8")
    os.utime(stale_b1, (stale_epoch, stale_epoch))

    opens = closes = 0
    with monkeypatch.context() as mp:
        def _failing_scandir(target: Any) -> _TrackedScan:
            return _TrackedScan(target, fail_after=3 if Path(target) == err_b0 else None)

        mp.setattr(guard.os, "scandir", _failing_scandir)
        pruned_err = guard._prune_stale_state_files(
            err_root, current_path=err_b0 / "live.json", now_epoch=now, budget=16, interval_seconds=0,
        )
        assert pruned_err == 1
        assert not stale_b1.exists()
        assert guard._prune_cursor_key(err_root) not in guard._prune_cursors
        assert opens == closes

    # 3. Relative/absolute path aliases share one normalized cursor key; mid-sweep close fences stale re-insertion.
    alias_root = tmp_path / "alias_state"
    alias_b0 = alias_root / "00"
    alias_b0.mkdir(parents=True)
    for index in range(40):
        (alias_b0 / f"a_{index:02d}.json").write_text("{}", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.chdir(tmp_path)
        rel_alias = Path("alias_state")
        guard._prune_stale_state_files(
            alias_root, current_path=alias_b0 / "live.json", now_epoch=now, budget=8, interval_seconds=0,
        )
        assert list(guard._prune_cursors) == [guard._prune_cursor_key(alias_root)]
        guard._prune_stale_state_files(
            rel_alias, current_path=rel_alias / "00" / "live.json", now_epoch=now + 1, budget=8, interval_seconds=0,
        )
        assert list(guard._prune_cursors) == [guard._prune_cursor_key(alias_root)]

    # Generation fencing: explicit close during an active sweep closes the finished cursor instead of re-caching it.
    opens = closes = 0
    with monkeypatch.context() as mp:
        close_bot_loop_prune_cursors()
        triggered_close = False

        class _CloseMidScan(_TrackedScan):
            def __next__(self) -> os.DirEntry[str]:
                nonlocal triggered_close
                item = super().__next__()
                if not triggered_close:
                    triggered_close = True
                    close_bot_loop_prune_cursors()
                return item

        mp.setattr(guard.os, "scandir", lambda target: _CloseMidScan(target))
        guard._prune_stale_state_files(
            alias_root, current_path=alias_b0 / "live.json", now_epoch=now + 2, budget=8, interval_seconds=0,
        )
        assert guard._prune_cursors == {}
        assert opens == closes

    # 4. Multi-threaded sweeps across 12 dense roots respect _MAX_PRUNE_CURSORS without races or handle leaks.
    roots = []
    for root_idx in range(12):
        r = tmp_path / f"conc_{root_idx}"
        b = r / "00"
        b.mkdir(parents=True)
        for index in range(32):
            p = b / f"c_{index:02d}.json"
            p.write_text("{}", encoding="utf-8")
            if index % 4 == 0:
                os.utime(p, (stale_epoch, stale_epoch))
        roots.append(r)

    opens = closes = 0
    with monkeypatch.context() as mp:
        mp.setattr(guard.os, "scandir", lambda target: _TrackedScan(target))

        def _worker(idx: int) -> None:
            r = roots[idx % len(roots)]
            guard._prune_stale_state_files(
                r, current_path=r / "00" / "live.json", now_epoch=now + idx, budget=8, interval_seconds=0,
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(_worker, range(48)))
        assert len(guard._prune_cursors) <= guard._MAX_PRUNE_CURSORS
        close_bot_loop_prune_cursors()
        assert guard._prune_cursors == {}
        assert opens == closes


def test_prune_cursor_fork_closes_inherited_os_fds_and_preserves_parent_progress(
    tmp_path: Path,
) -> None:
    """POSIX fork closes inherited scandir OS FDs in the child while the parent finishes draining."""
    if not hasattr(os, "fork"):
        pytest.skip("os.fork is unavailable on this platform")

    state_root = tmp_path / "fork_state"
    bucket = state_root / "00"
    bucket.mkdir(parents=True)
    now = datetime.now(UTC).timestamp()
    stale_epoch = now - 9 * 86400
    for index in range(48):
        p = bucket / f"{index:032x}.json"
        p.write_text("{}", encoding="utf-8")
        os.utime(p, (stale_epoch, stale_epoch))

    script = """
import json, os, sys
from pathlib import Path
from loopx.extensions.lark import bot_loop_guard as g

root = Path(sys.argv[1])
now = float(sys.argv[2])
live = root / "00" / "live.json"

def fds_under(target: Path) -> list[str]:
    proc_fd = Path("/proc/self/fd")
    if not proc_fd.is_dir():
        return []
    prefix = str(target.resolve())
    found = []
    for entry in os.listdir(proc_fd):
        try:
            resolved = os.readlink(proc_fd / entry)
        except OSError:
            continue
        if resolved == prefix or resolved.startswith(prefix + os.sep):
            found.append(resolved)
    return found

g._prune_stale_state_files(root, current_path=live, now_epoch=now, budget=16, interval_seconds=0)
parent_before = len(fds_under(root))
r_fd, w_fd = os.pipe()
pid = os.fork()
if pid == 0:
    os.close(r_fd)
    payload = {"child_cursors": len(g._prune_cursors), "child_fds": fds_under(root)}
    os.write(w_fd, json.dumps(payload).encode("utf-8"))
    os.close(w_fd)
    os._exit(0)
os.close(w_fd)
raw = b""
while chunk := os.read(r_fd, 4096):
    raw += chunk
os.close(r_fd)
_, status = os.waitpid(pid, 0)
assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
child_report = json.loads(raw.decode("utf-8"))
for step in range(1, 20):
    g._prune_stale_state_files(root, current_path=live, now_epoch=now + step, budget=16, interval_seconds=0)
    if not list((root / "00").glob("*.json")):
        break
g.close_bot_loop_prune_cursors()
print(json.dumps({
    "parent_before": parent_before,
    "child_cursors": child_report["child_cursors"],
    "child_fds": child_report["child_fds"],
    "remaining_json": len(list((root / "00").glob("*.json"))),
    "parent_after_close": fds_under(root),
}))
"""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
    proc = subprocess.run(
        [sys.executable, "-c", script, str(state_root), str(now)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=True,
    )
    report = json.loads(proc.stdout.strip())
    assert report["child_cursors"] == 0
    assert report["child_fds"] == []
    assert report["remaining_json"] == 0
    assert report["parent_after_close"] == []
    if Path("/proc/self/fd").is_dir():
        assert report["parent_before"] == 1


def test_due_sweep_bounds_directory_iteration_at_4096_records_without_prefix_walk(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Due sweeps must stay strictly <= budget entries even with 4096 files and high cursors."""
    from loopx.extensions.lark import bot_loop_guard as guard_module
    from loopx.extensions.lark.bot_loop_guard import (
        BOT_LOOP_STATE_DIR,
        _PRUNE_BUCKET_COUNT,
        _PRUNE_BUDGET_ENTRIES,
        _PRUNE_META_FILENAME,
    )

    runtime_root = tmp_path / "runtime_4096"
    state_dir = runtime_root / BOT_LOOP_STATE_DIR
    state_dir.mkdir(parents=True)
    t0 = datetime(2026, 12, 5, 16, 0, 0, tzinfo=UTC)
    now_ts = t0.timestamp()

    # Populate 4096 sharded records (16 per bucket across all 256 buckets) AND 4096 flat legacy files.
    for bucket_idx in range(_PRUNE_BUCKET_COUNT):
        bucket = f"{bucket_idx:02x}"
        bucket_dir = state_dir / bucket
        bucket_dir.mkdir()
        for j in range(16):
            p = bucket_dir / f"{bucket}{j:030x}.json"
            p.write_text('{"schema_version":"loopx_conversation_bot_loop_guard_v0"}', encoding="utf-8")
            os.utime(p, (now_ts, now_ts))
    for k in range(4096):
        flat = state_dir / f"{k:032x}.json"
        flat.write_text('{"schema_version":"loopx_conversation_bot_loop_guard_v0"}', encoding="utf-8")
        os.utime(flat, (now_ts, now_ts))

    real_scandir = guard_module.os.scandir
    entries_yielded = 0
    stat_calls = 0

    class _Entry:
        def __init__(self, inner: os.DirEntry[str]) -> None:
            self._inner = inner
            self.name = inner.name
            self.path = inner.path

        def stat(self, *args: Any, **kwargs: Any) -> os.stat_result:
            nonlocal stat_calls
            stat_calls += 1
            return self._inner.stat(*args, **kwargs)

        def __getattr__(self, attr: str) -> Any:
            return getattr(self._inner, attr)

    class _Scan:
        def __init__(self, target: Any) -> None:
            self._cm = real_scandir(target)
            self._it = self._cm

        def __enter__(self):
            self._it = self._cm.__enter__()
            return self

        def __exit__(self, *exc: Any):
            return self._cm.__exit__(*exc)

        def __iter__(self):
            return self

        def __next__(self):
            nonlocal entries_yielded
            item = next(self._it)
            entries_yielded += 1
            return _Entry(item)

    def _counting_scandir(target: Any):
        if isinstance(target, (str, os.PathLike)):
            target_path = Path(target)
            if target_path == state_dir or state_dir in target_path.parents:
                return _Scan(target)
        return real_scandir(target)

    monkeypatch.setattr(guard_module.os, "scandir", _counting_scandir)

    meta_path = state_dir / _PRUNE_META_FILENAME
    scenarios = [
        {"last_sweep_epoch": 0, "bucket": 0},
        {"last_sweep_epoch": 0, "bucket": 250},
        {"last_sweep_epoch": 0, "offset": 4000},
        {"last_sweep_epoch": 0, "bucket": _PRUNE_BUCKET_COUNT},
    ]
    for idx, meta_payload in enumerate(scenarios):
        meta_path.write_text(json.dumps(meta_payload), encoding="utf-8")
        entries_yielded = 0
        stat_calls = 0
        step_now = t0 + timedelta(seconds=idx * 10 + 1)
        res = evaluate_lark_bot_loop_guard(
            runtime_root,
            event=_event(
                message_id=f"om_4096_{idx}",
                sender_type="user",
                sender_id="ou_owner_human",
                mentions=[],
                content=f"probe {idx}",
                thread_id="omt_4096_perf",
                create_time=step_now.isoformat().replace("+00:00", "Z"),
            ),
            message_id=f"om_4096_{idx}",
            turn_authorized=True,
            now=step_now,
        )
        assert res["allowed"] is True
        assert entries_yielded <= _PRUNE_BUDGET_ENTRIES, (meta_payload, entries_yielded)
        assert stat_calls <= _PRUNE_BUDGET_ENTRIES, (meta_payload, stat_calls)

    # Oversized legacy flat slot must advance cursor back to bucket 0 rather than starving sharded buckets.
    saved_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert saved_meta["bucket"] == 0


def test_legacy_flat_state_file_migrates_without_losing_active_cooldown(tmp_path: Path) -> None:
    """Pre-sharding flat state files preserve active cooldown and corrupt fail-closed semantics on upgrade."""
    runtime_root = tmp_path / "runtime_upgrade"
    state_root = runtime_root / BOT_LOOP_STATE_DIR
    state_root.mkdir(parents=True)

    t0 = datetime(2026, 12, 5, 17, 0, 0, tzinfo=UTC)
    sharded = bot_loop_state_path(runtime_root, chat_id=CHAT_ID, thread_scope="thread:omt_upgrade_1")
    assert sharded is not None
    legacy_flat = state_root / sharded.name
    legacy_payload = {
        "schema_version": "loopx_conversation_bot_loop_guard_v0",
        "consecutive_bot_hops": 2,
        "last_bot_hop_at": t0.isoformat().replace("+00:00", "Z"),
        "cooldown_until": (t0 + timedelta(seconds=300)).isoformat().replace("+00:00", "Z"),
        "last_human_at": None,
        "last_human_event_at": None,
        "last_human_message_id": None,
        "last_bot_event_at": t0.isoformat().replace("+00:00", "Z"),
        "decisions": [],
    }
    legacy_flat.write_text(json.dumps(legacy_payload), encoding="utf-8")

    blocked = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_upgrade_bot_1",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
            content="still cooling down",
            thread_id="omt_upgrade_1",
            create_time=(t0 + timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
        ),
        message_id="om_upgrade_bot_1",
        turn_authorized=True,
        now=t0 + timedelta(seconds=10),
    )
    assert blocked["allowed"] is False
    assert blocked["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value
    assert sharded.is_file()
    assert not legacy_flat.exists()
    assert stat.S_IMODE(state_root.stat().st_mode) == 0o700
    assert stat.S_IMODE(sharded.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(sharded.stat().st_mode) == 0o600

    # Corrupt legacy flat file fails closed for bots and recovers cleanly on live human reset.
    sharded_corrupt = bot_loop_state_path(runtime_root, chat_id=CHAT_ID, thread_scope="thread:omt_upgrade_corrupt")
    assert sharded_corrupt is not None
    legacy_corrupt = state_root / sharded_corrupt.name
    legacy_corrupt.write_bytes(b"\xff\xfe{corrupt")

    corrupt_bot = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_upgrade_corrupt_bot",
            sender_type="app",
            sender_id=WORKER_APP_ID,
            mentions=[{"id": STEWARD_APP_ID, "name": "LoopX Steward"}],
            content="blocked",
            thread_id="omt_upgrade_corrupt",
            create_time=(t0 + timedelta(seconds=15)).isoformat().replace("+00:00", "Z"),
        ),
        message_id="om_upgrade_corrupt_bot",
        turn_authorized=True,
        now=t0 + timedelta(seconds=15),
    )
    assert corrupt_bot["allowed"] is False
    assert corrupt_bot["reason"] == LarkTopicEventDecisionReason.BOT_LOOP_COOLDOWN.value

    recovered = evaluate_lark_bot_loop_guard(
        runtime_root,
        event=_event(
            message_id="om_upgrade_corrupt_human",
            sender_type="user",
            sender_id="ou_owner_human",
            mentions=[],
            content="reset",
            thread_id="omt_upgrade_corrupt",
            create_time=(t0 + timedelta(seconds=20)).isoformat().replace("+00:00", "Z"),
        ),
        message_id="om_upgrade_corrupt_human",
        turn_authorized=True,
        now=t0 + timedelta(seconds=20),
    )
    assert recovered["allowed"] is True
    assert sharded_corrupt.is_file()
    assert not legacy_corrupt.exists()
