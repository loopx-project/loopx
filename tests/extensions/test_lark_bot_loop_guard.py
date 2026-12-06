"""End-to-end tests for shared-chat cross-bot loop guard in Lark Goal Topics."""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from loopx.extensions.lark import goal_topic_runtime as runtime
from loopx.extensions.lark.bot_loop_guard import (
    bot_loop_state_path,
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


def _seed_shared_chat_steward_and_worker(tmp_path: Path) -> dict[str, Any]:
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
        ingress_mode=IngressMode.SESSION_QUEUE.value,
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
    assert _normalize_event_at({"create_time": float("nan")}) is None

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
