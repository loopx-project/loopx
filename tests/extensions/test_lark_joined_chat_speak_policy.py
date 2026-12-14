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
            "chat_id": "oc_newmeegochat01",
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
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_newmeegochat01", is_mention=True) is True
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_newmeegochat01", is_mention=False) is False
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
            "--reason", "Meego sync group created by Agent",
        ]
    )
    assert rc_prev == 0 and prev["ok"] is True and prev["executed"] is False
    assert is_joined_chat_reply_authorized(store_path, chat_id="oc_agentcreated1", is_mention=True) is False

    rc_exec, applied = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-register-created",
            "--project", str(project), "--config", str(cfg),
            "--chat-id", "oc_agentcreated1", "--agent-id", "worker-1",
            "--reason", "Meego sync group created by Agent", "--execute",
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
