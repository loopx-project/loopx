"""Tests for observe-all joined Lark chats, fast-tracks, and Speak-Grant approvals."""

from __future__ import annotations

import io
import json
import stat
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_runtime import main as loopx_main
from loopx.extensions.lark.event_collector import (
    _jq_projection,
    load_lark_event_collector_config,
)
from loopx.extensions.lark.event_collector_runtime import run_lark_event_collector
from loopx.extensions.lark.joined_chat_speak_policy import (
    DECISION_APPROVE_ONCE,
    DECISION_DENY,
    DECISION_GRANT_FULL_PARTICIPANT,
    DECISION_GRANT_REPLY_ON_MENTION,
    DECISION_SET_READ_ONLY_ALERT,
    SPEAK_POLICY_FULL_PARTICIPANT,
    SPEAK_POLICY_OBSERVE_ONLY,
    SPEAK_POLICY_READ_ONLY_ALERT,
    SPEAK_POLICY_REPLY_ON_MENTION,
    TRIGGER_MENTION_IN_OBSERVE_ONLY,
    TRIGGER_PROACTIVE_AMBIENT,
    decide_speak_grant,
    evaluate_joined_chat_event,
    inspect_joined_chat_speak_status,
    is_joined_chat_reply_authorized,
    joined_chat_policy_store_path,
    register_agent_created_chat,
    request_speak_grant,
)


def _init_git_project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    return project


def _write_collector_fixture(
    project: Path,
    *,
    joined_chats_policy: dict[str, Any] | None = None,
) -> Path:
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    primary_inbox = cfg_dir / "primary-inbox.json"
    primary_inbox.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/primary",
                "capture_scope": "configured_chat_all",
                "material_review": {"enabled": True, "drain_limit": 12},
                "reply": {
                    "enabled": True,
                    "bot_app_id": "cli_testbot001",
                    "bot_open_id": "ou_bot0000000001",
                    "bot_display_name": "SyntheticBot",
                    "sender_profile": "synthetic-bot",
                    "sender_identity": "bot",
                    "chat_id": "oc_primarychat0001",
                    "placement_policy": "source_thread",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    collector_cfg = cfg_dir / "collector.json"
    payload: dict[str, Any] = {
        "schema_version": "lark_event_collector_config_v1",
        "enabled": True,
        "identity": "bot",
        "profile": "synthetic-bot",
        "service_name": "loopx-synthetic-ingress",
        "supervisor": "systemd",
        "routes": [
            {
                "route_key": "primary-route",
                "chat_id": "oc_primarychat0001",
                "event_inbox_config": ".loopx/config/primary-inbox.json",
            }
        ],
    }
    if joined_chats_policy is not None:
        payload["joined_chats_policy"] = joined_chats_policy
    collector_cfg.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return collector_cfg


def _run_cli_json(argv: list[str]) -> tuple[int, dict[str, Any]]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = loopx_main(argv)
    return code, json.loads(buf.getvalue())


def test_jq_projection_supports_observe_all_joined_with_exclusions() -> None:
    explicit = _jq_projection(["oc_alpha0001", "oc_beta0002"])
    assert '.chat_id == "oc_alpha0001"' in explicit
    assert '.chat_id == "oc_beta0002"' in explicit

    all_joined = _jq_projection(
        ["oc_alpha0001"],
        observe_all_joined=True,
        exclude_chat_ids=("oc_noisy9999",),
    )
    assert 'startswith("oc_")' in all_joined
    assert '.chat_id != "oc_noisy9999"' in all_joined
    assert '.chat_id == "oc_alpha0001"' not in all_joined


def test_collector_config_validates_joined_chats_policy(tmp_path: Path) -> None:
    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined",
            "owner_open_ids": ["ou_owner0000001"],
            "read_only_alert_chat_ids": ["oc_alert0000001"],
            "exclude_chat_ids": ["oc_ignore000001"],
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_testbot001",
                "bot_open_id": "ou_bot0000000001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
            },
        },
    )
    loaded = load_lark_event_collector_config(project=project, config_path=cfg)
    jp = loaded["joined_chats_policy"]
    assert jp["enabled"] is True
    assert jp["mode"] == "observe_all_joined"
    assert jp["owner_open_ids"] == ["ou_owner0000001"]
    assert jp["read_only_alert_chat_ids"] == ["oc_alert0000001"]
    assert jp["exclude_chat_ids"] == ["oc_ignore000001"]

    # Reject mismatched profile in reply_template
    bad_cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "reply_template": {
                "bot_display_name": "SyntheticBot",
                "sender_profile": "other-bot",
            },
        },
    )
    with pytest.raises(ValueError, match="must match collector profile"):
        load_lark_event_collector_config(project=project, config_path=bad_cfg)


def test_joined_chat_runtime_observes_new_groups_fast_tracks_owner_and_requests_for_strangers(
    tmp_path: Path,
) -> None:
    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined",
            "owner_open_ids": ["ou_owner0000001"],
            "read_only_alert_chat_ids": ["oc_alertgroup01"],
            "exclude_chat_ids": ["oc_excluded0001"],
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_testbot001",
                "bot_open_id": "ou_bot0000000001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
            },
        },
    )

    events = [
        # 1. Excluded chat -> dropped completely
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_excl_1",
            "message_id": "om_excluded0001",
            "create_time": "2026-12-14 15:00:00",
            "content": "@SyntheticBot ignore me",
            "sender_type": "user",
            "sender_id": "ou_owner0000001",
            "chat_id": "oc_excluded0001",
            "mentions": [{"id": "ou_bot0000000001", "name": "SyntheticBot"}],
        },
        # 2. New joined group where Owner @Bot -> fast-track auto-promotes to reply_on_mention
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_owner_1",
            "message_id": "om_owner_mention1",
            "create_time": "2026-12-14 15:01:00",
            "content": "@SyntheticBot follow up on this MR",
            "sender_type": "user",
            "sender_id": "ou_owner0000001",
            "chat_id": "oc_newsyncchat001",
            "mentions": [{"id": "ou_bot0000000001", "name": "SyntheticBot"}],
        },
        # 3. Unfamiliar group where non-owner @Bot -> stays observe_only and creates Speak-Grant request
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_peer_1",
            "message_id": "om_peer_mention1",
            "create_time": "2026-12-14 15:02:00",
            "content": "@SyntheticBot can you check this?",
            "sender_type": "user",
            "sender_id": "ou_teammate0002",
            "chat_id": "oc_strangergroup1",
            "mentions": [{"id": "ou_bot0000000001", "name": "SyntheticBot"}],
        },
        # 4. Read-only alert group where even Owner @Bot -> stays read_only_alert (fail-closed)
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_alert_1",
            "message_id": "om_alert_mention1",
            "create_time": "2026-12-14 15:03:00",
            "content": "@SyntheticBot alert fired",
            "sender_type": "user",
            "sender_id": "ou_owner0000001",
            "chat_id": "oc_alertgroup01",
            "mentions": [{"id": "ou_bot0000000001", "name": "SyntheticBot"}],
        },
        # 5. Ambient non-mention message in another new group -> captured as observe_only, no auto request
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "ev_ambient_1",
            "message_id": "om_ambient_msg01",
            "create_time": "2026-12-14 15:04:00",
            "content": "We hit a regression in the video pipeline",
            "sender_type": "user",
            "sender_id": "ou_teammate0003",
            "chat_id": "oc_ambientgroup01",
        },
    ]

    fake_cli = tmp_path / "fake-lark-cli"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_testbot001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)

    res = run_lark_event_collector(
        project=project,
        config_path=cfg,
        lark_cli_executable=str(fake_cli),
    )
    assert res["ok"] is True
    assert res["captured_count"] == 4
    assert res["joined_chats_dynamic_route_count"] == 4
    assert res["joined_chats_fast_track_count"] == 1
    assert res["joined_chats_speak_request_count"] == 1

    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined")
    # Owner fast-track group authorized for mentions, not unsolicited ambient messages
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_newsyncchat001", is_mention=True) is True
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_newsyncchat001", is_mention=False) is False
    # Non-owner @Bot group remains fail-closed until Owner approves
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_strangergroup1", message_id="om_peer_mention1", is_mention=True
    ) is False
    # Read-only alert group never authorizes even for Owner @Bot
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_alertgroup01", message_id="om_alert_mention1", is_mention=True
    ) is False
    # Ambient group captured as observe_only
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_ambientgroup01", message_id="om_ambient_msg01", is_mention=False
    ) is False

    status = inspect_joined_chat_speak_status(store_path)
    assert status["discovered_chat_count"] == 4
    assert status["pending_request_count"] == 1
    pending_req = status["pending_requests"][0]
    assert pending_req["trigger_kind"] == TRIGGER_MENTION_IN_OBSERVE_ONLY
    assert pending_req["message_id"] == "om_peer_mention1"


def test_speak_grant_fast_tracks_proactive_weak_trigger_and_cli_decisions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.cli_commands import lark_inbox as lark_inbox_cli

    monkeypatch.setattr(
        lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True}
    )
    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined",
            "owner_open_ids": ["ou_owner0000001"],
            "read_only_alert_chat_ids": ["oc_alertlocked01"],
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_testbot001",
                "bot_open_id": "ou_bot0000000001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
            },
        },
    )
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined")

    # 1. Fast-track Agent-created collaboration group via CLI (preview then execute)
    rc_prev, prev = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-register-created",
            "--project", str(project), "--config", str(cfg),
            "--chat-id", "oc_agentcreated1", "--agent-id", "worker-1",
            "--reason", "Sync group created by Agent",
        ]
    )
    assert rc_prev == 0 and prev["ok"] is True and prev["executed"] is False
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_agentcreated1", is_mention=True) is False

    rc_exec, applied = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-register-created",
            "--project", str(project), "--config", str(cfg),
            "--chat-id", "oc_agentcreated1", "--agent-id", "worker-1",
            "--reason", "Sync group created by Agent", "--execute",
        ]
    )
    assert rc_exec == 0 and applied["ok"] is True and applied["executed"] is True
    assert applied["speak_policy"] == SPEAK_POLICY_REPLY_ON_MENTION
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_agentcreated1", is_mention=True) is True

    # 2. Weak trigger: Agent proactively requests permission to chime in on an ambient message (no @Bot)
    rc_w, weak = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-request",
            "--project", str(project), "--config", str(cfg),
            "--chat-id", "oc_ambientchat02",
            "--trigger-kind", TRIGGER_PROACTIVE_AMBIENT,
            "--message-id", "om_ambient_target1",
            "--intent", "Flag that MR !123 already fixes this exact timeout regression.",
            "--execute",
        ]
    )
    assert rc_w == 0 and weak["ok"] is True and weak["action"] == "speak_grant_requested"
    req_id = weak["request"]["request_id"]
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_ambientchat02", message_id="om_ambient_target1", is_mention=False
    ) is False

    # Owner approves one-shot speech -> ONLY that exact message_id becomes authorized; group stays observe_only
    rc_d1, dec1 = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-decide",
            "--project", str(project), "--config", str(cfg),
            "--request-id", req_id, "--decision", DECISION_APPROVE_ONCE,
            "--actor-id", "ou_owner0000001", "--execute",
        ]
    )
    assert rc_d1 == 0 and dec1["ok"] is True
    assert dec1["speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert dec1["replay_message_ids"] == ["om_ambient_target1"]
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_ambientchat02", message_id="om_ambient_target1", is_mention=False
    ) is True
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_ambientchat02", message_id="om_other_msg00002", is_mention=True
    ) is False

    # 3. Owner upgrades group to reply_on_mention and full_participant, then locks as read_only_alert
    dec2 = decide_speak_grant(
        store_path, chat_id="oc_ambientchat02", decision=DECISION_GRANT_REPLY_ON_MENTION, execute=True
    )
    assert dec2["speak_policy"] == SPEAK_POLICY_REPLY_ON_MENTION
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_ambientchat02", is_mention=True) is True

    dec3 = decide_speak_grant(
        store_path, chat_id="oc_ambientchat02", decision=DECISION_GRANT_FULL_PARTICIPANT, execute=True
    )
    assert dec3["speak_policy"] == SPEAK_POLICY_FULL_PARTICIPANT
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_ambientchat02", is_mention=False) is True

    # 4. Locking as read_only_alert revokes grants and blocks all future proactive requests & fast-tracks
    dec4 = decide_speak_grant(
        store_path, chat_id="oc_ambientchat02", decision=DECISION_SET_READ_ONLY_ALERT, execute=True
    )
    assert dec4["speak_policy"] == SPEAK_POLICY_READ_ONLY_ALERT
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_ambientchat02", message_id="om_ambient_target1", is_mention=True
    ) is False
    with pytest.raises(ValueError, match="read_only_alert"):
        request_speak_grant(
            store_path,
            chat_id="oc_ambientchat02",
            trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
            proposed_intent="Try to speak in muted alert chat",
            execute=True,
        )
    with pytest.raises(ValueError, match="read_only_alert"):
        register_agent_created_chat(
            store_path, chat_id="oc_ambientchat02", agent_id="worker-1", execute=True
        )

    # 5. Deny path leaves group observe_only and clears pending request
    r_deny = request_speak_grant(
        store_path,
        chat_id="oc_denychat00001",
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_deny_msg0001",
        proposed_intent="Offer unrequested hint",
        execute=True,
    )
    dec_deny = decide_speak_grant(
        store_path,
        request_id=r_deny["request"]["request_id"],
        decision=DECISION_DENY,
        execute=True,
    )
    assert dec_deny["speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert is_joined_chat_reply_authorized(
        store_path, chat_id="oc_denychat00001", message_id="om_deny_msg0001", is_mention=True
    ) is False

    # 6. CLI speak-status readback works cleanly and redacts raw chat_ids
    rc_st, st_out = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-status",
            "--project", str(project), "--config", str(cfg),
        ]
    )
    assert rc_st == 0 and st_out["ok"] is True
    assert st_out["discovered_chat_count"] == 3
    assert st_out["pending_request_count"] == 0
    assert "oc_ambientchat02" not in json.dumps(st_out)


def test_cli_two_cycle_deny_deduplication_and_explicit_reopen_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Repeated requests after denial never leave stuck pending records; --reopen mints a new generation."""
    from loopx.cli_commands import lark_inbox as lark_inbox_cli
    from loopx.extensions.lark.joined_chat_speak_policy import evaluate_joined_chat_event

    monkeypatch.setattr(
        lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True}
    )
    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined-chats",
            "reply_template": {
                "bot_app_id": "cli_testbot001",
                "bot_open_id": "ou_bot0000000001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
            },
        },
    )
    chat_id = "oc_twocycle00001"
    msg_id = "om_twocycle_msg1"
    intent = "Share a concise follow-up note"
    base_req_args = [
        "--format", "json", "lark-inbox", "speak-request",
        "--project", str(project), "--config", str(cfg),
        "--chat-id", chat_id,
        "--trigger-kind", TRIGGER_PROACTIVE_AMBIENT,
        "--message-id", msg_id,
        "--intent", intent,
    ]
    status_args = [
        "--format", "json", "lark-inbox", "speak-status",
        "--project", str(project), "--config", str(cfg),
    ]

    # Preview does not persist a pending request.
    rc_prev, prev_out = _run_cli_json(base_req_args)
    assert rc_prev == 0 and prev_out["ok"] is True and prev_out["executed"] is False
    rc_s0, s0 = _run_cli_json(status_args)
    assert rc_s0 == 0 and s0["pending_request_count"] == 0

    # Cycle 1: execute request, deduplicate while pending, deny -> pending drops to 0.
    rc_r1, r1 = _run_cli_json([*base_req_args, "--execute"])
    assert rc_r1 == 0 and r1["action"] == "speak_grant_requested"
    req_id = r1["request"]["request_id"]
    assert r1["request"]["generation"] == 1
    rc_dup, dup = _run_cli_json([*base_req_args, "--execute"])
    assert rc_dup == 0 and dup["action"] == "already_pending"
    rc_s1, s1 = _run_cli_json(status_args)
    assert rc_s1 == 0 and s1["pending_request_count"] == 1

    # Chat-only deny without --request-id must fail closed in both preview and execute and leave pending intact.
    for extra in ([], ["--execute"]):
        rc_bad_deny, bad_deny = _run_cli_json(
            [
                "--format", "json", "lark-inbox", "speak-decide",
                "--project", str(project), "--config", str(cfg),
                "--chat-id", chat_id, "--decision", DECISION_DENY, *extra,
            ]
        )
        assert rc_bad_deny != 0 and bad_deny["ok"] is False and "request_id" in str(bad_deny.get("error") or "")
    rc_s1b, s1b = _run_cli_json(status_args)
    assert rc_s1b == 0 and s1b["pending_request_count"] == 1

    decide_args = [
        "--format", "json", "lark-inbox", "speak-decide",
        "--project", str(project), "--config", str(cfg),
        "--request-id", req_id, "--decision", DECISION_DENY, "--execute",
    ]
    rc_d1, d1 = _run_cli_json(decide_args)
    assert rc_d1 == 0 and d1["action"] == "speak_grant_decided" and d1["executed"] is True
    rc_s2, s2 = _run_cli_json(status_args)
    assert rc_s2 == 0 and s2["pending_request_count"] == 0

    # Cycle 2 (default repeat without --reopen): returns settled decision, never resurrects pending.
    rc_r2, r2 = _run_cli_json([*base_req_args, "--execute"])
    assert rc_r2 == 0 and r2["action"] == "already_decided"
    assert r2["request"]["request_id"] == req_id and r2["request"]["decision"] == DECISION_DENY
    rc_d2, d2 = _run_cli_json(decide_args)
    assert rc_d2 == 0 and d2["action"] == "already_decided" and d2["decision"] == DECISION_DENY
    rc_s3, s3 = _run_cli_json(status_args)
    assert rc_s3 == 0 and s3["pending_request_count"] == 0

    # Cycle 3 (explicit --reopen): mints independent generation -g2, and denying it clears pending to 0.
    rc_r3, r3 = _run_cli_json([*base_req_args, "--reopen", "--execute"])
    assert rc_r3 == 0 and r3["action"] == "speak_grant_requested"
    req_id_g2 = r3["request"]["request_id"]
    assert req_id_g2 == f"{req_id}-g2" and r3["request"]["generation"] == 2
    rc_s4, s4 = _run_cli_json(status_args)
    assert rc_s4 == 0 and s4["pending_request_count"] == 1
    rc_d3, d3 = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-decide",
            "--project", str(project), "--config", str(cfg),
            "--request-id", req_id_g2, "--decision", DECISION_DENY, "--execute",
        ]
    )
    assert rc_d3 == 0 and d3["action"] == "speak_grant_decided"
    rc_s5, s5 = _run_cli_json(status_args)
    assert rc_s5 == 0 and s5["pending_request_count"] == 0

    # Collector auto-evaluation of an already-denied @Bot message also stays settled (no pending resurrection).
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    ev1 = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_collectordeny1",
        message_id="om_col_deny_0001",
        sender_id="ou_nonowner00001",
        addressed_to_bot=True,
        message_preview="@LoopX Bot help",
    )
    assert ev1["action"] == "speak_grant_requested"
    decide_speak_grant(store_path, request_id=ev1["request_id"], decision=DECISION_DENY, execute=True)
    ev2 = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_collectordeny1",
        message_id="om_col_deny_0001",
        sender_id="ou_nonowner00001",
        addressed_to_bot=True,
        message_preview="@LoopX Bot help",
    )
    assert ev2["action"] == "already_decided"
    assert inspect_joined_chat_speak_status(store_path)["pending_request_count"] == 0


def test_end_to_end_collector_scope_and_inbox_reply_speak_grant_enforcement(tmp_path: Path) -> None:
    """End-to-end check: only in-scope chats are collected, unauthorized chats send 0 replies, granted chats reply."""
    from loopx.extensions.lark.inbox_reply import (
        reply_lark_event_inbox,
        send_lark_inbox_message,
    )
    from loopx.extensions.lark.joined_chat_speak_policy import joined_chat_route_key

    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined-chats",
            "owner_open_ids": ["ou_owner_e2e0001"],
            "read_only_alert_chat_ids": ["oc_alert_e2e0001"],
            "exclude_chat_ids": ["oc_excl_e2e00001"],
            "reply_template": {
                "bot_app_id": "cli_testbot001",
                "bot_open_id": "ou_bot0000000001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
            },
        },
    )
    events = [
        # Out-of-scope excluded chat: must NOT be collected at all.
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_excl_1",
            "message_id": "om_excl_msg00001",
            "create_time": "1734150000000",
            "chat_id": "oc_excl_e2e00001",
            "sender_type": "user",
            "sender_id": "ou_owner_e2e0001",
            "content": json.dumps({"text": "@SyntheticBot ping in excluded chat"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000001"}, "name": "SyntheticBot"}],
        },
        # Stranger observe_only chat with non-owner @Bot: captured + Speak-Grant pending, 0 sends.
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_stranger_1",
            "message_id": "om_stranger_msg1",
            "create_time": "1734150001000",
            "chat_id": "oc_strangere2e01",
            "sender_type": "user",
            "sender_id": "ou_stranger_0001",
            "content": json.dumps({"text": "@SyntheticBot please answer"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000001"}, "name": "SyntheticBot"}],
        },
        # Read-only alert chat even with Owner @Bot: captured, 0 requests, 0 sends.
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_alert_1",
            "message_id": "om_alert_msg0001",
            "create_time": "1734150002000",
            "chat_id": "oc_alert_e2e0001",
            "sender_type": "user",
            "sender_id": "ou_owner_e2e0001",
            "content": json.dumps({"text": "@SyntheticBot alert ping"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000001"}, "name": "SyntheticBot"}],
        },
        # Owner @Bot fast-track chat: auto-promoted to reply_on_mention.
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_owner_1",
            "message_id": "om_owner_msg0001",
            "create_time": "1734150003000",
            "chat_id": "oc_owner_e2e0001",
            "sender_type": "user",
            "sender_id": "ou_owner_e2e0001",
            "content": json.dumps({"text": "@SyntheticBot join this sync"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000001"}, "name": "SyntheticBot"}],
        },
    ]

    fake_cli = tmp_path / "fake-lark-cli-e2e"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_testbot001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    summary = run_lark_event_collector(
        project=project,
        config_path=cfg,
        lark_cli_executable=str(fake_cli),
    )
    assert summary["captured_count"] == 3
    assert summary["joined_chats_dynamic_route_count"] == 3
    assert summary["joined_chats_fast_track_count"] == 1
    assert summary["joined_chats_speak_request_count"] == 1

    joined_root = project / ".loopx/inbox/joined-chats"
    assert not (joined_root / joined_chat_route_key("oc_excl_e2e00001")).exists()
    stranger_cfg = joined_root / joined_chat_route_key("oc_strangere2e01") / "inbox.json"
    alert_cfg = joined_root / joined_chat_route_key("oc_alert_e2e0001") / "inbox.json"
    owner_cfg = joined_root / joined_chat_route_key("oc_owner_e2e0001") / "inbox.json"
    assert stranger_cfg.is_file() and alert_cfg.is_file() and owner_cfg.is_file()

    # Spy runner proves 0 outbound calls for unauthorized chats (observe_only & read_only_alert).
    outbound_calls: list[list[str]] = []

    def spy_runner(argv: list[str]) -> dict[str, object]:
        outbound_calls.append(list(argv))
        return {"returncode": 0, "stdout": "{}", "stderr": ""}

    blocked_stranger = reply_lark_event_inbox(
        project=project,
        config_path=stranger_cfg,
        message_id="om_stranger_msg1",
        text="Unauthorized reply attempt",
        execute=True,
        runner=spy_runner,
    )
    assert blocked_stranger["ok"] is False
    assert blocked_stranger["status"] == "gate_required"
    assert blocked_stranger["blocker"] == "lark_inbox_reply_speak_grant_required"
    assert outbound_calls == []

    blocked_alert = reply_lark_event_inbox(
        project=project,
        config_path=alert_cfg,
        message_id="om_alert_msg0001",
        text="Unauthorized alert reply attempt",
        execute=True,
        runner=spy_runner,
    )
    assert blocked_alert["ok"] is False
    assert blocked_alert["status"] == "gate_required"
    assert blocked_alert["blocker"] == "lark_inbox_reply_speak_grant_required"
    assert outbound_calls == []

    # Owner fast-track chat allows mention reply preview, but blocks proactive non-mention post.
    allowed_owner_reply = reply_lark_event_inbox(
        project=project,
        config_path=owner_cfg,
        message_id="om_owner_msg0001",
        text="Authorized owner fast-track reply",
        execute=False,
        runner=spy_runner,
    )
    assert allowed_owner_reply["ok"] is True
    assert allowed_owner_reply["status"] == "preview_ready"

    blocked_proactive = send_lark_inbox_message(
        project=project,
        config_path=owner_cfg,
        text="Unrequested proactive post in reply_on_mention chat",
        execute=True,
        runner=spy_runner,
    )
    assert blocked_proactive["ok"] is False
    assert blocked_proactive["status"] == "gate_required"
    assert blocked_proactive["blocker"] == "lark_outbound_message_speak_grant_required"
    assert outbound_calls == []

    # After Owner grants reply_on_mention on stranger chat, mention reply is authorized immediately.
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    pending_id = inspect_joined_chat_speak_status(store_path)["pending_requests"][0]["request_id"]
    decide_speak_grant(
        store_path,
        request_id=pending_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id="ou_owner_e2e0001",
        execute=True,
    )
    allowed_stranger_reply = reply_lark_event_inbox(
        project=project,
        config_path=stranger_cfg,
        message_id="om_stranger_msg1",
        text="Authorized reply after Owner Speak-Grant",
        execute=False,
        runner=spy_runner,
    )
    assert allowed_stranger_reply["ok"] is True
    assert allowed_stranger_reply["status"] == "preview_ready"

    # Granting full_participant also unlocks proactive send_lark_inbox_message.
    decide_speak_grant(
        store_path,
        chat_id="oc_strangere2e01",
        decision=DECISION_GRANT_FULL_PARTICIPANT,
        actor_id="ou_owner_e2e0001",
        execute=True,
    )
    allowed_proactive = send_lark_inbox_message(
        project=project,
        config_path=stranger_cfg,
        text="Authorized proactive update in full_participant chat",
        execute=False,
        runner=spy_runner,
    )
    assert allowed_proactive["ok"] is True
    assert allowed_proactive["status"] == "preview_ready"


def test_config_read_only_alert_transition_dismisses_pending_requests_with_chat_isolation(
    tmp_path: Path,
) -> None:
    """Switching a chat to read_only_alert_chat_ids must dismiss only that chat's pending requests."""
    store_path = tmp_path / "joined-chat-speak-policy.json"
    # Create pending requests in two different chats plus one settled request in target chat.
    ev_a1 = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_alerttarget01",
        message_id="om_alert_m1",
        sender_id="ou_stranger_01",
        addressed_to_bot=True,
        message_preview="Hi @SyntheticBot first mention",
        owner_open_ids=["ou_owner_01"],
    )
    assert ev_a1["action"] == "speak_grant_requested"
    req_a1 = ev_a1["request_id"]
    assert req_a1

    # Settle req_a1 as denied, then reopen and create a second pending request in oc_alerttarget01.
    decide_speak_grant(
        store_path,
        request_id=req_a1,
        decision=DECISION_DENY,
        actor_id="ou_owner_01",
        execute=True,
    )
    ev_a2 = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_alerttarget01",
        message_id="om_alert_m2",
        sender_id="ou_stranger_02",
        addressed_to_bot=True,
        message_preview="Hi @SyntheticBot second mention",
        owner_open_ids=["ou_owner_01"],
    )
    assert ev_a2["action"] == "speak_grant_requested"
    req_a2 = ev_a2["request_id"]

    # Create an unrelated pending request in another chat.
    ev_b = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_otherchat0002",
        message_id="om_other_m1",
        sender_id="ou_stranger_03",
        addressed_to_bot=True,
        message_preview="Hi @SyntheticBot other chat",
        owner_open_ids=["ou_owner_01"],
    )
    assert ev_b["action"] == "speak_grant_requested"
    req_b = ev_b["request_id"]

    # Switch oc_alerttarget01 into read_only_alert_chat_ids and collect an ordinary message.
    ev_muted = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_alerttarget01",
        message_id="om_alert_m3",
        sender_id="ou_stranger_02",
        addressed_to_bot=False,
        message_preview="ordinary alert notification",
        owner_open_ids=["ou_owner_01"],
        read_only_alert_chat_ids=["oc_alerttarget01"],
    )
    assert ev_muted["action"] == "observe_read_only_alert"
    assert ev_muted["speak_policy"] == SPEAK_POLICY_READ_ONLY_ALERT

    status = inspect_joined_chat_speak_status(store_path)
    pending_ids = [r["request_id"] for r in status["pending_requests"]]
    assert pending_ids == [req_b]
    raw_state = json.loads(store_path.read_text(encoding="utf-8"))
    by_id = {r["request_id"]: r for r in raw_state["requests"]}
    assert by_id[req_a1]["status"] == "denied"
    assert by_id[req_a2]["status"] == "dismissed_read_only_alert"
    assert by_id[req_b]["status"] == "pending"

    # Repeated collection also repairs any pre-existing stale pending row in an already-muted chat.
    by_id[req_a2]["status"] = "pending"
    store_path.write_text(json.dumps(raw_state), encoding="utf-8")
    ev_repeat = evaluate_joined_chat_event(
        store_path,
        chat_id="oc_alerttarget01",
        message_id="om_alert_m4",
        sender_id="ou_stranger_02",
        addressed_to_bot=False,
        message_preview="second ordinary alert notification",
        owner_open_ids=["ou_owner_01"],
        read_only_alert_chat_ids=["oc_alerttarget01"],
    )
    assert ev_repeat["action"] == "observe_read_only_alert"
    status_after = inspect_joined_chat_speak_status(store_path)
    assert [r["request_id"] for r in status_after["pending_requests"]] == [req_b]


def test_grant_reply_on_mention_at_65_pending_ambient_requests_honors_64_grant_cap(
    tmp_path: Path,
) -> None:
    """Batch approval must not promise 65 replays when only 64 one-shot grants persist."""
    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox
    from loopx.extensions.lark.joined_chat_speak_policy import joined_chat_route_key

    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined-overflow",
            "owner_open_ids": ["ou_owner_cap0001"],
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_syn_cap001",
                "bot_open_id": "ou_bot_cap0001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
                "sender_identity": "bot",
            },
        },
    )
    chat_id = "oc_overflowcap01"
    other_chat_id = "oc_othercapchat2"
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": f"evt_cap_{idx:03d}",
            "message_id": f"om_capmsg_{idx:03d}",
            "create_time": str(1734000000000 + idx * 1000),
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_member_cap1",
            "content": json.dumps({"text": f"Ambient message {idx}"}),
            "mentions": [],
        }
        for idx in range(1, 66)
    ]
    fake_cli = tmp_path / "fake_lark_overflow.py"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = ' '.join(sys.argv[1:])\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_syn_cap001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    run_lark_event_collector(
        project=project,
        config_path=cfg,
        lark_cli_executable=str(fake_cli),
    )
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-overflow")
    for idx in range(1, 66):
        request_speak_grant(
            store_path,
            chat_id=chat_id,
            trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
            message_id=f"om_capmsg_{idx:03d}",
            proposed_intent=f"Follow up on item {idx}",
            execute=True,
        )
    other_req = request_speak_grant(
        store_path,
        chat_id=other_chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_other_cap001",
        proposed_intent="Unrelated chat request",
        execute=True,
    )
    other_req_id = other_req["request"]["request_id"]

    # Preview and execute must report the exact same 64-item replay list + 1 deferred pending request.
    preview = decide_speak_grant(
        store_path,
        chat_id=chat_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id="ou_owner_cap0001",
        execute=False,
    )
    assert len(preview["replay_message_ids"]) == 64
    assert preview["replay_message_ids"][0] == "om_capmsg_001"
    assert preview["replay_message_ids"][-1] == "om_capmsg_064"
    assert preview["deferred_pending_count"] == 1

    executed = decide_speak_grant(
        store_path,
        chat_id=chat_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id="ou_owner_cap0001",
        execute=True,
    )
    assert executed["replay_message_ids"] == preview["replay_message_ids"]
    assert executed["deferred_pending_count"] == 1

    status = inspect_joined_chat_speak_status(store_path)
    pending_by_route = {r["route_key"]: r for r in status["pending_requests"]}
    assert len(status["pending_requests"]) == 2
    assert pending_by_route[joined_chat_route_key(chat_id)]["message_id"] == "om_capmsg_065"
    assert pending_by_route[joined_chat_route_key(other_chat_id)]["request_id"] == other_req_id

    # First and 64th messages pass reply preview; 65th stays gated (still pending) and approve_once rejects overflow.
    dyn_cfg = project / ".loopx" / "inbox" / "joined-overflow" / joined_chat_route_key(chat_id) / "inbox-config.json"
    if not dyn_cfg.is_file():
        dyn_cfg = project / ".loopx" / "inbox" / "joined-overflow" / joined_chat_route_key(chat_id) / "inbox.json"
    def spy_runner(*args, **kwargs):
        return {"ok": True}
    first_preview = reply_lark_event_inbox(
        project=project, config_path=dyn_cfg, message_id="om_capmsg_001",
        text="Reply 1", execute=False, runner=spy_runner,
    )
    assert first_preview["ok"] is True and first_preview["status"] == "preview_ready"
    last_settled_preview = reply_lark_event_inbox(
        project=project, config_path=dyn_cfg, message_id="om_capmsg_064",
        text="Reply 64", execute=False, runner=spy_runner,
    )
    assert last_settled_preview["ok"] is True and last_settled_preview["status"] == "preview_ready"
    overflow_preview = reply_lark_event_inbox(
        project=project, config_path=dyn_cfg, message_id="om_capmsg_065",
        text="Reply 65", execute=False, runner=spy_runner,
    )
    assert overflow_preview["ok"] is False and overflow_preview["status"] == "gate_required"

    with pytest.raises(ValueError, match="capacity"):
        decide_speak_grant(
            store_path,
            request_id=pending_by_route[joined_chat_route_key(chat_id)]["request_id"],
            decision=DECISION_APPROVE_ONCE,
            actor_id="ou_owner_cap0001",
            execute=True,
        )

    # Negative check: previews and failed deliveries must NOT release one-shot slots.
    from loopx.extensions.lark.joined_chat_speak_policy import (
        consume_dynamic_joined_inbox_one_shot_grant,
    )
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config

    status_after_preview = inspect_joined_chat_speak_status(store_path)
    chat_row_before = next(
        row for row in status_after_preview["chats"] if row["route_key"] == joined_chat_route_key(chat_id)
    )
    assert chat_row_before["approved_one_shot_count"] == 64

    auth_ok_stdout = json.dumps({
        "ok": True,
        "appId": "cli_syn_cap001",
        "identities": {
            "bot": {
                "available": True,
                "verified": True,
                "appName": "SyntheticBot",
            }
        },
    })

    def failing_send_runner(command: list[str], **_kwargs: object) -> dict[str, object]:
        if "+messages-reply" in command or "+messages-send" in command:
            return {"returncode": 1, "stdout": "", "stderr": "transient send failure"}
        if "+chat-members-list" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"users": [], "bots": [{"member_id": "ou_bot_cap0001", "app_id": "cli_syn_cap001"}]}}),
                "stderr": "",
            }
        return {"returncode": 0, "stdout": auth_ok_stdout, "stderr": ""}

    failed = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id="om_capmsg_001",
        text="Reply 1 failed",
        execute=True,
        runner=failing_send_runner,
    )
    assert failed["status"] != "sent_verified"
    status_after_fail = inspect_joined_chat_speak_status(store_path)
    chat_row_fail = next(
        row for row in status_after_fail["chats"] if row["route_key"] == joined_chat_route_key(chat_id)
    )
    assert chat_row_fail["approved_one_shot_count"] == 64

    # Verified delivery idempotently releases the slot without touching other chats.
    def verified_runner(command: list[str], **_kwargs: object) -> dict[str, object]:
        if "--dry-run" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "api": [{"body": {"content": json.dumps({"text": "Reply 1 verified"})}}]}),
                "stderr": "",
            }
        if "+messages-reply" in command or "+messages-send" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"message_id": "om_sent_cap_001"}}),
                "stderr": "",
            }
        if "+messages-mget" in command or "/open-apis/im/v1/messages/om_sent_cap_001" in " ".join(command):
            return {
                "returncode": 0,
                "stdout": json.dumps({
                    "ok": True,
                    "data": {
                        "items": [{
                            "message_id": "om_sent_cap_001",
                            "parent_id": "om_capmsg_001",
                            "root_id": "om_capmsg_001",
                            "chat_id": chat_id,
                            "body": {"content": json.dumps({"text": "Reply 1 verified"})},
                            "mentions": [],
                        }]
                    },
                }),
                "stderr": "",
            }
        if "+chat-members-list" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"users": [], "bots": [{"member_id": "ou_bot_cap0001", "app_id": "cli_syn_cap001"}]}}),
                "stderr": "",
            }
        return {"returncode": 0, "stdout": auth_ok_stdout, "stderr": ""}

    delivered = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id="om_capmsg_001",
        text="Reply 1 verified",
        execute=True,
        runner=verified_runner,
    )
    assert delivered["status"] == "sent_verified", delivered
    # Idempotent second consume returns False; slot count is now 63.
    loaded_dyn = load_lark_event_inbox_config(project=project, config_path=dyn_cfg)
    assert consume_dynamic_joined_inbox_one_shot_grant(loaded_dyn, source_message_id="om_capmsg_001") is False
    status_after_send = inspect_joined_chat_speak_status(store_path)
    chat_row_after = next(
        row for row in status_after_send["chats"] if row["route_key"] == joined_chat_route_key(chat_id)
    )
    assert chat_row_after["approved_one_shot_count"] == 63

    # 65th message can now be approved once cleanly!
    approved_65 = decide_speak_grant(
        store_path,
        request_id=pending_by_route[joined_chat_route_key(chat_id)]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_cap0001",
        execute=True,
    )
    assert approved_65["ok"] is True
    assert approved_65["replay_message_ids"] == ["om_capmsg_065"]


def test_one_shot_grant_survives_multipart_markdown_reply_and_retires_once_after_full_batch(
    tmp_path: Path,
) -> None:
    """A 3-part markdown reply with approve_once must deliver all parts, stay idempotent on retry, then retire."""
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox
    from loopx.extensions.lark.joined_chat_speak_policy import (
        consume_dynamic_joined_inbox_one_shot_grant,
        joined_chat_route_key,
    )

    project = _init_git_project(tmp_path)
    chat_id = "oc_multi_part001"
    msg_id = "om_mp_msg_001"
    inbox_root_ref = ".loopx/inbox/joined-mp"
    cfg_path = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "owner_open_ids": ["ou_owner_mp0001"],
            "inbox_root": inbox_root_ref,
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_syn_mp001",
                "bot_open_id": "ou_bot_mp001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
                "sender_identity": "bot",
            },
        },
    )
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_mp_001",
            "message_id": msg_id,
            "create_time": "1734000001000",
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_member_mp001",
            "content": json.dumps({"text": "please send detailed analysis"}),
            "mentions": [],
        }
    ]
    fake_cli = tmp_path / "fake_lark_mp.py"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = ' '.join(sys.argv[1:])\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_syn_mp001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    run_lark_event_collector(
        project=project,
        config_path=cfg_path,
        lark_cli_executable=str(fake_cli),
    )
    store_path = joined_chat_policy_store_path(project, inbox_root_ref)
    dyn_inbox_dir = project / inbox_root_ref / joined_chat_route_key(chat_id)
    dyn_cfg = dyn_inbox_dir / "inbox.json"
    req = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=msg_id,
        proposed_intent="long answer",
        execute=True,
    )
    dec = decide_speak_grant(
        store_path,
        request_id=req["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_mp0001",
        execute=True,
    )
    assert dec["ok"] is True

    sent_messages: dict[str, dict[str, Any]] = {}
    send_count = 0
    fail_second_mget_once = True
    auth_ok_stdout = json.dumps(
        {
            "ok": True,
            "appId": "cli_syn_mp001",
            "identities": {
                "bot": {"available": True, "verified": True, "appName": "SyntheticBot"}
            },
        }
    )

    def multipart_runner(command: list[str], **_kwargs: object) -> dict[str, object]:
        nonlocal send_count, fail_second_mget_once
        if "+messages-reply" in command or "+messages-send" in command:
            content = json.loads(command[command.index("--content") + 1])
            body = {
                "msg_type": "post",
                "content": json.dumps(content, ensure_ascii=False, separators=(",", ":")),
                "uuid": command[command.index("--idempotency-key") + 1],
                "receive_id": chat_id,
            }
            if "--dry-run" in command:
                return {"returncode": 0, "stdout": json.dumps({"ok": True, "api": [{"body": body}]}), "stderr": ""}
            send_count += 1
            mid = f"om_sent_mp_{send_count}"
            sent_messages[mid] = {
                "message_id": mid,
                "chat_id": chat_id,
                "parent_id": msg_id,
                "root_id": msg_id,
                "msg_type": "post",
                "body": {"content": json.dumps(content, ensure_ascii=False, separators=(",", ":"))},
                "mentions": [],
            }
            return {"returncode": 0, "stdout": json.dumps({"ok": True, "data": {"message_id": mid}}), "stderr": ""}
        if "+messages-mget" in command or "/open-apis/im/v1/messages/" in " ".join(command):
            joined_cmd = " ".join(command)
            if "om_sent_mp_2" in joined_cmd and fail_second_mget_once:
                fail_second_mget_once = False
                return {"returncode": 1, "stdout": "", "stderr": "transient part-2 readback error"}
            matched = [item for mid, item in sent_messages.items() if mid in joined_cmd]
            return {"returncode": 0, "stdout": json.dumps({"ok": True, "data": {"items": matched}}), "stderr": ""}
        if "+chat-members-list" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"users": [], "bots": [{"member_id": "ou_bot_mp001", "app_id": "cli_syn_mp001"}]}}),
                "stderr": "",
            }
        return {"returncode": 0, "stdout": auth_ok_stdout, "stderr": ""}

    long_markdown = "测" * 20000
    preview = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id=msg_id,
        text=long_markdown,
        content_format="markdown",
        provider_preflight=True,
        execute=False,
        runner=multipart_runner,
    )
    assert preview["status"] == "preview_ready"
    assert preview["delivery_part_count"] == 3

    # First execution: part 1 verifies, part 2 hits transient error (and stall notice sends);
    # the one-shot grant MUST NOT be consumed yet!
    first_try = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id=msg_id,
        text=long_markdown,
        content_format="markdown",
        execute=True,
        finalize_reactions=False,
        runner=multipart_runner,
    )
    assert first_try["status"] != "sent_verified"
    status_mid = inspect_joined_chat_speak_status(store_path)
    row_mid = next(row for row in status_mid["chats"] if row["route_key"] == joined_chat_route_key(chat_id))
    assert row_mid["approved_one_shot_count"] == 1
    sends_before_retry = send_count

    # Retry reconciles part 2 without re-sending parts 1/2, delivers part 3, then retires the grant!
    retried = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id=msg_id,
        text=long_markdown,
        content_format="markdown",
        execute=True,
        finalize_reactions=False,
        runner=multipart_runner,
    )
    assert retried["status"] == "sent_verified", retried
    assert retried["reply_verified"] is True
    assert send_count == sends_before_retry + 1

    status_done = inspect_joined_chat_speak_status(store_path)
    row_done = next(row for row in status_done["chats"] if row["route_key"] == joined_chat_route_key(chat_id))
    assert row_done["approved_one_shot_count"] == 0

    # Subsequent fresh reply on the same message must fail closed!
    second_reply = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id=msg_id,
        text="second unauthorized reply",
        execute=True,
        finalize_reactions=False,
        runner=multipart_runner,
    )
    assert second_reply["status"] == "gate_required"
    assert second_reply["blocker"] == "lark_inbox_reply_speak_grant_required"
    loaded = load_lark_event_inbox_config(project=project, config_path=dyn_cfg)
    assert consume_dynamic_joined_inbox_one_shot_grant(loaded, source_message_id=msg_id) is False


def test_deferred_verify_lark_inbox_reply_retires_one_shot_grant_and_frees_capacity(
    tmp_path: Path,
) -> None:
    """When initial mget fails and verify_lark_inbox_reply later confirms delivery, the one-shot slot must retire."""
    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox, verify_lark_inbox_reply
    from loopx.extensions.lark.joined_chat_speak_policy import joined_chat_route_key

    project = _init_git_project(tmp_path)
    chat_id = "oc_defer_cap001"
    inbox_root_ref = ".loopx/inbox/joined-def"
    cfg_path = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "owner_open_ids": ["ou_owner_def0001"],
            "inbox_root": inbox_root_ref,
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_syn_def001",
                "bot_open_id": "ou_bot_def0001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
                "sender_identity": "bot",
            },
        },
    )
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": f"evt_def_{idx:03d}",
            "message_id": f"om_defmsg_{idx:03d}",
            "create_time": str(1734000000000 + idx * 1000),
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_member_def001",
            "content": json.dumps({"text": f"message {idx}"}),
            "mentions": [],
        }
        for idx in range(1, 66)
    ]
    fake_cli = tmp_path / "fake_lark_def.py"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = ' '.join(sys.argv[1:])\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_syn_def001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    run_lark_event_collector(
        project=project,
        config_path=cfg_path,
        lark_cli_executable=str(fake_cli),
    )
    store_path = joined_chat_policy_store_path(project, inbox_root_ref)
    dyn_inbox_dir = project / inbox_root_ref / joined_chat_route_key(chat_id)
    dyn_cfg = dyn_inbox_dir / "inbox.json"

    req_65_id = ""
    for idx in range(1, 66):
        mid = f"om_defmsg_{idx:03d}"
        ev = request_speak_grant(
            store_path,
            chat_id=chat_id,
            trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
            message_id=mid,
            proposed_intent=f"reason {idx}",
            execute=True,
        )
        rid = ev["request"]["request_id"]
        if idx <= 64:
            dec = decide_speak_grant(
                store_path,
                request_id=rid,
                decision=DECISION_APPROVE_ONCE,
                actor_id="ou_owner_def0001",
                execute=True,
            )
            assert dec["ok"] is True
        else:
            req_65_id = rid

    # 65th approval blocked at cap=64.
    with pytest.raises(ValueError, match="capacity"):
        decide_speak_grant(
            store_path,
            request_id=req_65_id,
            decision=DECISION_APPROVE_ONCE,
            actor_id="ou_owner_def0001",
            execute=True,
        )

    recorded_attempts: list[dict[str, Any]] = []
    mget_fail = True
    auth_ok_stdout = json.dumps(
        {
            "ok": True,
            "appId": "cli_syn_def001",
            "identities": {
                "bot": {"available": True, "verified": True, "appName": "SyntheticBot"}
            },
        }
    )

    def deferred_runner(command: list[str], **_kwargs: object) -> dict[str, object]:
        if "--dry-run" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "api": [{"body": {"content": json.dumps({"text": "Deferred reply"})}}]}),
                "stderr": "",
            }
        if "+messages-reply" in command or "+messages-send" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"message_id": "om_sent_def_001"}}),
                "stderr": "",
            }
        if "+messages-mget" in command or "/open-apis/im/v1/messages/om_sent_def_001" in " ".join(command):
            if mget_fail:
                return {"returncode": 1, "stdout": "", "stderr": "transient readback unavailable"}
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "data": {
                            "items": [
                                {
                                    "message_id": "om_sent_def_001",
                                    "parent_id": "om_defmsg_001",
                                    "root_id": "om_defmsg_001",
                                    "chat_id": chat_id,
                                    "body": {"content": json.dumps({"text": "Deferred reply"})},
                                    "mentions": [],
                                }
                            ]
                        },
                    }
                ),
                "stderr": "",
            }
        if "+chat-members-list" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"users": [], "bots": [{"member_id": "ou_bot_def0001", "app_id": "cli_syn_def001"}]}}),
                "stderr": "",
            }
        return {"returncode": 0, "stdout": auth_ok_stdout, "stderr": ""}

    initial = reply_lark_event_inbox(
        project=project,
        config_path=dyn_cfg,
        message_id="om_defmsg_001",
        text="Deferred reply",
        execute=True,
        finalize_reactions=False,
        delivery_attempt_recorder=lambda payload: recorded_attempts.append(dict(payload)),
        runner=deferred_runner,
    )
    assert initial["status"] == "sent_unverified", initial
    assert recorded_attempts
    # Still at capacity 64 while unverified.
    status_unverified = inspect_joined_chat_speak_status(store_path)
    row_unv = next(row for row in status_unverified["chats"] if row["route_key"] == joined_chat_route_key(chat_id))
    assert row_unv["approved_one_shot_count"] == 64

    # Deferred verification succeeds and retires the slot (64 -> 63)!
    mget_fail = False
    verified = verify_lark_inbox_reply(
        project=project,
        config_path=dyn_cfg,
        message_id="om_defmsg_001",
        text="Deferred reply",
        attempt=recorded_attempts[-1],
        finalize_reactions=False,
        runner=deferred_runner,
    )
    assert verified["ok"] is True
    assert verified["reply_verified"] is True
    status_after = inspect_joined_chat_speak_status(store_path)
    row_after = next(row for row in status_after["chats"] if row["route_key"] == joined_chat_route_key(chat_id))
    assert row_after["approved_one_shot_count"] == 63

    # 65th approve_once now succeeds cleanly!
    approved_65 = decide_speak_grant(
        store_path,
        request_id=req_65_id,
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_def0001",
        execute=True,
    )
    assert approved_65["ok"] is True
    assert approved_65["replay_message_ids"] == ["om_defmsg_065"]


def test_consume_one_shot_grant_serializes_on_policy_lock_preserving_concurrent_other_chat_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retiring a one-shot grant in chat A must share _policy_lock_path so a concurrent chat B request is never lost."""
    import threading
    from loopx.extensions.lark import joined_chat_speak_policy as policy_mod
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.joined_chat_speak_policy import (
        consume_dynamic_joined_inbox_one_shot_grant,
        joined_chat_route_key,
    )

    project = _init_git_project(tmp_path)
    chat_a = "oc_lockrace_chA1"
    chat_b = "oc_lockrace_chB2"
    inbox_root_ref = ".loopx/inbox/joined-lockrace"
    cfg_path = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "owner_open_ids": ["ou_owner_lr0001"],
            "inbox_root": inbox_root_ref,
            "allow_proactive_speak_requests": True,
            "reply_template": {
                "bot_app_id": "cli_syn_lr001",
                "bot_open_id": "ou_bot_lr0001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
                "sender_identity": "bot",
            },
        },
    )
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_lr_a1",
            "message_id": "om_lr_msg_a1",
            "create_time": "1734000021000",
            "chat_id": chat_a,
            "sender_type": "user",
            "sender_id": "ou_member_lra1",
            "content": json.dumps({"text": "Chat A ambient"}),
            "mentions": [],
        }
    ]
    fake_cli = tmp_path / "fake_lark_lr.py"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = ' '.join(sys.argv[1:])\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_syn_lr001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    run_lark_event_collector(
        project=project,
        config_path=cfg_path,
        lark_cli_executable=str(fake_cli),
    )
    store_path = joined_chat_policy_store_path(project, inbox_root_ref)
    req_a = request_speak_grant(
        store_path,
        chat_id=chat_a,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_lr_msg_a1",
        proposed_intent="Reply in chat A",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=req_a["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_lr0001",
        execute=True,
    )
    dyn_cfg_a = project / inbox_root_ref / joined_chat_route_key(chat_a) / "inbox.json"
    loaded_a = load_lark_event_inbox_config(project=project, config_path=dyn_cfg_a)

    real_save = policy_mod._save_store
    consumer_paused = threading.Event()
    release_consumer = threading.Event()
    paused_once = {"done": False}

    def _pausing_save(path: Path, state: dict[str, Any]) -> None:
        if path == store_path and not paused_once["done"] and threading.current_thread() is threading.main_thread():
            paused_once["done"] = True
            consumer_paused.set()
            release_consumer.wait(timeout=1.5)
        real_save(path, state)

    monkeypatch.setattr(policy_mod, "_save_store", _pausing_save)

    other_outcome: dict[str, Any] = {}

    def _writer_b() -> None:
        assert consumer_paused.wait(timeout=2.0)
        other_outcome["res"] = request_speak_grant(
            store_path,
            chat_id=chat_b,
            trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
            message_id="om_lr_msg_b1",
            proposed_intent="Proactive request in chat B",
            execute=True,
        )
        release_consumer.set()

    t_b = threading.Thread(target=_writer_b, daemon=True)
    t_b.start()
    try:
        assert consume_dynamic_joined_inbox_one_shot_grant(loaded_a, source_message_id="om_lr_msg_a1") is True
    finally:
        release_consumer.set()
        t_b.join(timeout=5.0)
    assert not t_b.is_alive()
    req_b_id = other_outcome["res"]["request"]["request_id"]
    final_status = inspect_joined_chat_speak_status(store_path)
    chats_by_route = {row["route_key"]: row for row in final_status["chats"]}
    assert chats_by_route[joined_chat_route_key(chat_a)]["approved_one_shot_count"] == 0
    assert joined_chat_route_key(chat_b) in chats_by_route
    pending_ids = {req["request_id"] for req in final_status["pending_requests"]}
    assert req_b_id in pending_ids


@pytest.mark.parametrize("fast_track_mode", ["owner_mention", "agent_created_chat"])
def test_reply_on_mention_fast_track_settles_only_same_chat_pending_mention_requests(
    tmp_path: Path, fast_track_mode: str
) -> None:
    """Fast-tracking a chat to reply_on_mention must settle pending mention requests in that chat only."""
    from loopx.extensions.lark.joined_chat_speak_policy import (
        evaluate_joined_chat_event,
        joined_chat_route_key,
        register_agent_created_chat,
    )

    store_path = tmp_path / "joined-chat-speak-policy.json"
    chat_a = "oc_ft_chat_a0001"
    chat_b = "oc_ft_chat_b0002"
    owner_id = "ou_owner_ft00001"

    ev_member_a = evaluate_joined_chat_event(
        store_path,
        chat_id=chat_a,
        message_id="om_ft_mention_a1",
        sender_id="ou_member_fta1",
        addressed_to_bot=True,
        owner_open_ids=[owner_id],
    )
    assert ev_member_a["authorized"] is False
    mention_req_a = ev_member_a["request_id"]
    assert mention_req_a

    ambient_a = request_speak_grant(
        store_path,
        chat_id=chat_a,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_ft_ambient_a2",
        proposed_intent="Ambient follow-up in chat A",
        execute=True,
    )
    ambient_req_a = ambient_a["request"]["request_id"]

    ev_member_b = evaluate_joined_chat_event(
        store_path,
        chat_id=chat_b,
        message_id="om_ft_mention_b1",
        sender_id="ou_member_ftb1",
        addressed_to_bot=True,
        owner_open_ids=[owner_id],
    )
    mention_req_b = ev_member_b["request_id"]
    assert mention_req_b

    if fast_track_mode == "owner_mention":
        ft = evaluate_joined_chat_event(
            store_path,
            chat_id=chat_a,
            message_id="om_ft_owner_a3",
            sender_id=owner_id,
            addressed_to_bot=True,
            owner_open_ids=[owner_id],
        )
        assert ft["action"] == "fast_track_granted"
    else:
        reg = register_agent_created_chat(
            store_path,
            chat_id=chat_a,
            agent_id="worker-ft-1",
            reason="created collab group",
            execute=True,
        )
        assert reg["speak_policy"] == SPEAK_POLICY_REPLY_ON_MENTION

    status = inspect_joined_chat_speak_status(store_path)
    pending_ids = {row["request_id"] for row in status["pending_requests"]}
    assert mention_req_a not in pending_ids
    assert ambient_req_a in pending_ids
    assert mention_req_b in pending_ids

    row_a = next(row for row in status["chats"] if row["route_key"] == joined_chat_route_key(chat_a))
    assert row_a["approved_one_shot_count"] == 0

    stale_decide = decide_speak_grant(
        store_path,
        request_id=mention_req_a,
        decision=DECISION_APPROVE_ONCE,
        actor_id=owner_id,
        execute=True,
    )
    assert stale_decide["action"] == "already_decided"
    assert stale_decide["replay_message_ids"] == []
    status_after = inspect_joined_chat_speak_status(store_path)
    row_a_after = next(row for row in status_after["chats"] if row["route_key"] == joined_chat_route_key(chat_a))
    assert row_a_after["approved_one_shot_count"] == 0


def test_manual_grant_reply_on_mention_keeps_intent_only_ambient_request_pending(tmp_path: Path) -> None:
    """Manual grant_reply_on_mention settles only fulfillable requests, keeping intent-only ambient requests pending."""
    store_path = tmp_path / "speak-policy.json"
    chat_id = "oc_fixture_manual_intent_only"
    owner_id = "ou_fixture_owner_1"

    ambient = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent="Report queue progress",
        execute=True,
    )
    assert ambient["ok"] is True
    ambient_req_id = ambient["request"]["request_id"]

    mention = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_MENTION_IN_OBSERVE_ONLY,
        message_id="om_fixture_mention_only_1",
        sender_id="ou_fixture_member_1",
        execute=True,
    )
    assert mention["ok"] is True
    mention_req_id = mention["request"]["request_id"]

    preview = decide_speak_grant(
        store_path,
        request_id=mention_req_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id=owner_id,
        execute=False,
    )
    assert preview["ok"] is True
    assert preview["replay_message_ids"] == ["om_fixture_mention_only_1"]

    decided = decide_speak_grant(
        store_path,
        request_id=mention_req_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id=owner_id,
        execute=True,
    )
    assert decided["ok"] is True
    assert decided["speak_policy"] == "reply_on_mention"
    assert decided["replay_message_ids"] == ["om_fixture_mention_only_1"]

    status = inspect_joined_chat_speak_status(store_path)
    pending_ids = [row["request_id"] for row in status["pending_requests"]]
    assert pending_ids == [ambient_req_id]
    assert is_joined_chat_reply_authorized(
        store_path,
        chat_id=chat_id,
        message_id=None,
        is_mention=False,
    ) is False

    # Re-submitting the identical intent deduplicates against the still-pending request (not already_decided).
    resubmit = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent="Report queue progress",
        execute=True,
    )
    assert resubmit["ok"] is True
    assert resubmit["request"]["request_id"] == ambient_req_id
    assert resubmit["request"]["status"] == "pending"


def test_proactive_ambient_requests_sharing_120_char_prefix_receive_distinct_request_ids(
    tmp_path: Path,
) -> None:
    """Two proactive requests sharing >120 chars of template preamble must not collide (pending or denied)."""
    store_path = tmp_path / "joined-chat-speak-policy.json"
    chat_id = "oc_fixture_prefix_collision_1"
    owner_id = "ou_fixture_owner_prefix"
    preamble = "A" * 135
    intent_one = f"{preamble} Report release progress"
    intent_two = f"{preamble} Collect feedback on the training plan"

    first = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_one,
        execute=True,
    )
    assert first["ok"] is True and first["action"] == "speak_grant_requested"
    first_id = first["request"]["request_id"]

    second = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_two,
        execute=True,
    )
    assert second["ok"] is True and second["action"] == "speak_grant_requested"
    second_id = second["request"]["request_id"]
    assert second_id != first_id

    status = inspect_joined_chat_speak_status(store_path)
    assert sorted(row["request_id"] for row in status["pending_requests"]) == sorted([first_id, second_id])

    # Retrying the exact same >120-char intent still deduplicates against the pending request.
    retry_one = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_one,
        execute=True,
    )
    assert retry_one["action"] == "already_pending"
    assert retry_one["request"]["request_id"] == first_id

    # Denying a first request must not block a distinct second request sharing the same >120-char prefix.
    store_denied = tmp_path / "joined-chat-speak-policy-denied.json"
    denied_first = request_speak_grant(
        store_denied,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_one,
        execute=True,
    )
    denied_first_id = denied_first["request"]["request_id"]
    decided = decide_speak_grant(
        store_denied,
        request_id=denied_first_id,
        decision=DECISION_DENY,
        actor_id=owner_id,
        execute=True,
    )
    assert decided["ok"] is True

    after_deny_second = request_speak_grant(
        store_denied,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_two,
        execute=True,
    )
    assert after_deny_second["action"] == "speak_grant_requested"
    assert after_deny_second["request"]["request_id"] != denied_first_id
    assert len(inspect_joined_chat_speak_status(store_denied)["pending_requests"]) == 1

    # Retrying the denied intent itself still returns already_decided.
    retry_denied = request_speak_grant(
        store_denied,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_one,
        execute=True,
    )
    assert retry_denied["action"] == "already_decided"
    assert retry_denied["request"]["request_id"] == denied_first_id


def test_proactive_ambient_intent_bound_and_full_approval_summary_visibility(
    tmp_path: Path,
) -> None:
    """Accepted intents up to 400 chars stay fully visible in approval summaries; >400 chars are rejected explicitly."""
    store_path = tmp_path / "joined-chat-speak-policy-bound.json"
    chat_id = "oc_fixture_intent_bound_1"
    preamble_309 = "B" * 309
    intent_one = f"{preamble_309} Report release progress"
    intent_two = f"{preamble_309} Collect feedback on the training plan"
    assert 300 < len(intent_one) <= 400 and 300 < len(intent_two) <= 400

    r1 = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_one,
        execute=True,
    )
    r2 = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_two,
        execute=True,
    )
    assert r1["request"]["request_id"] != r2["request"]["request_id"]
    status = inspect_joined_chat_speak_status(store_path)
    pending_intents = {row["request_id"]: row["proposed_intent"] for row in status["pending_requests"]}
    assert pending_intents == {
        r1["request"]["request_id"]: intent_one,
        r2["request"]["request_id"]: intent_two,
    }
    assert pending_intents[r1["request"]["request_id"]] != pending_intents[r2["request"]["request_id"]]

    # Intents exceeding 400 normalized characters must be rejected before dedup/storage rather than silently colliding.
    overlong_one = ("C" * 430) + " Report release progress"
    overlong_two = ("C" * 430) + " Collect feedback on the training plan"
    for overlong in (overlong_one, overlong_two):
        with pytest.raises(ValueError, match="must not exceed 400 characters"):
            request_speak_grant(
                store_path,
                chat_id=chat_id,
                trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
                message_id=None,
                proposed_intent=overlong,
                execute=True,
            )


@pytest.mark.parametrize("other_decisions", [199, 200])
def test_reopen_request_id_stays_unique_across_history_pruning_and_blocks_stale_denial_replay(
    tmp_path: Path,
    other_decisions: int,
) -> None:
    """Reopening after 199 or 200 other settled decisions must mint a distinct ID immune to stale denial replay."""
    store_path = tmp_path / f"joined-chat-speak-policy-prune-{other_decisions}.json"
    chat_a = "oc_fixture_prune_chat_a"
    chat_b = "oc_fixture_prune_chat_b"
    owner_id = "ou_fixture_owner_prune"
    intent_a = "Share weekly release checkpoint with stakeholders"

    first = request_speak_grant(
        store_path,
        chat_id=chat_a,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_a,
        execute=True,
    )
    first_id = first["request"]["request_id"]
    denied_first = decide_speak_grant(
        store_path,
        request_id=first_id,
        decision=DECISION_DENY,
        actor_id=owner_id,
        execute=True,
    )
    assert denied_first["ok"] is True and denied_first["action"] == "speak_grant_decided"

    for idx in range(other_decisions):
        req_b = request_speak_grant(
            store_path,
            chat_id=chat_b,
            trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
            message_id=None,
            proposed_intent=f"Other chat update number {idx}",
            execute=True,
        )
        decide_speak_grant(
            store_path,
            request_id=req_b["request"]["request_id"],
            decision=DECISION_DENY,
            actor_id=owner_id,
            execute=True,
        )

    reopened = request_speak_grant(
        store_path,
        chat_id=chat_a,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_a,
        reopen=True,
        execute=True,
    )
    assert reopened["ok"] is True and reopened["action"] == "speak_grant_requested"
    reopened_id = reopened["request"]["request_id"]
    assert reopened_id != first_id

    # Retrying the same pending intent deduplicates to reopened_id.
    retry_pending = request_speak_grant(
        store_path,
        chat_id=chat_a,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=None,
        proposed_intent=intent_a,
        execute=True,
    )
    assert retry_pending["action"] == "already_pending"
    assert retry_pending["request"]["request_id"] == reopened_id

    # Replaying the stale denial against first_id must NOT decide or clear reopened_id.
    if other_decisions < 200:
        stale_replay = decide_speak_grant(
            store_path,
            request_id=first_id,
            decision=DECISION_DENY,
            actor_id=owner_id,
            execute=True,
        )
        assert stale_replay["action"] == "already_decided"
    else:
        with pytest.raises(ValueError, match="speak_grant_request not found"):
            decide_speak_grant(
                store_path,
                request_id=first_id,
                decision=DECISION_DENY,
                actor_id=owner_id,
                execute=True,
            )

    status = inspect_joined_chat_speak_status(store_path)
    assert [row["request_id"] for row in status["pending_requests"]] == [reopened_id]


def test_joined_chats_policy_validates_max_ambient_events_per_chat(tmp_path: Path) -> None:
    from loopx.extensions.lark.joined_chat_speak_policy import (
        DEFAULT_MAX_AMBIENT_EVENTS_PER_CHAT,
        MAX_AMBIENT_EVENTS_PER_CHAT_LIMIT,
        parse_joined_chats_policy,
    )

    project = _init_git_project(tmp_path)
    base_raw = {
        "enabled": True,
        "mode": "observe_all_joined",
        "inbox_root": ".loopx/inbox/joined-chats",
        "reply_template": {
            "bot_app_id": "cli_testbot001",
            "bot_open_id": "ou_bot0000000001",
            "bot_display_name": "SyntheticBot",
            "sender_profile": "synthetic-bot",
        },
    }
    defaulted = parse_joined_chats_policy(
        base_raw, root=project, collector_profile="synthetic-bot", schema_version="lark_event_collector_config_v1"
    )
    assert defaulted["max_ambient_events_per_chat"] == DEFAULT_MAX_AMBIENT_EVENTS_PER_CHAT

    disabled = parse_joined_chats_policy(
        None, root=project, collector_profile="synthetic-bot", schema_version="lark_event_collector_config_v1"
    )
    assert disabled["max_ambient_events_per_chat"] == 0

    explicit_zero = parse_joined_chats_policy(
        {**base_raw, "max_ambient_events_per_chat": 0},
        root=project,
        collector_profile="synthetic-bot",
        schema_version="lark_event_collector_config_v1",
    )
    assert explicit_zero["max_ambient_events_per_chat"] == 0

    for bad in (-1, True, "500", MAX_AMBIENT_EVENTS_PER_CHAT_LIMIT + 1):
        with pytest.raises(ValueError, match="max_ambient_events_per_chat"):
            parse_joined_chats_policy(
                {**base_raw, "max_ambient_events_per_chat": bad},
                root=project,
                collector_profile="synthetic-bot",
                schema_version="lark_event_collector_config_v1",
            )


def test_collector_enforces_bounded_ambient_retention_for_dynamic_joined_chats(tmp_path: Path) -> None:
    from loopx.extensions.lark.event_collector_runtime import run_lark_event_collector
    from loopx.extensions.lark.joined_chat_speak_policy import (
        joined_chat_route_key,
        protected_joined_chat_message_ids,
    )

    project = _init_git_project(tmp_path)
    cfg = _write_collector_fixture(
        project,
        joined_chats_policy={
            "enabled": True,
            "mode": "observe_all_joined",
            "inbox_root": ".loopx/inbox/joined-chats",
            "max_ambient_events_per_chat": 2,
            "reply_template": {
                "bot_app_id": "cli_testbot001",
                "bot_open_id": "ou_bot0000000001",
                "bot_display_name": "SyntheticBot",
                "sender_profile": "synthetic-bot",
            },
        },
    )
    chat_id = "oc_ambientcap001"
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    # Register a pending proactive speak request targeting om_amb_0001 so it stays protected.
    req = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_amb_0001",
        proposed_intent="Highlight matching fix",
        execute=True,
    )
    assert req["ok"] is True
    assert protected_joined_chat_message_ids(store_path, chat_id) == frozenset({"om_amb_0001"})

    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": f"evt_amb_{idx}",
            "message_id": f"om_amb_{idx:04d}",
            "create_time": str(1734150000000 + idx * 1000),
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_member_0001",
            "content": json.dumps({"text": f"ambient update {idx}"}),
            "mentions": [],
        }
        for idx in range(1, 6)
    ]
    events.insert(
        2,
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_mention_01",
            "message_id": "om_mention_0001",
            "create_time": "1734150002500",
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_member_0002",
            "content": json.dumps({"text": "@SyntheticBot check this"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000001"}, "name": "SyntheticBot"}],
        },
    )
    fake_cli = tmp_path / "fake-lark-cli-retention"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_testbot001'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    summary = run_lark_event_collector(
        project=project,
        config_path=cfg,
        lark_cli_executable=str(fake_cli),
    )
    assert summary["captured_count"] == 6
    assert summary["joined_chats_pruned_ambient_count"] == 3
    route_dir = project / ".loopx/inbox/joined-chats" / joined_chat_route_key(chat_id)
    surviving = sorted(p.stem for p in route_dir.glob("om_*.json"))
    # om_amb_0001 (protected pending speak request) + om_mention_0001 (@Bot) + om_amb_0005 (newest ambient)
    # survive while oldest unprotected ambient files (0002, 0003, 0004) are pruned to satisfy cap=2.
    assert surviving == ["om_amb_0001", "om_amb_0005", "om_mention_0001"]

    # Fail-closed: corrupt policy store must return None and disable pruning rather than risk deleting approved messages.
    store_path.write_text("{invalid json", encoding="utf-8")
    assert protected_joined_chat_message_ids(store_path, chat_id) is None
