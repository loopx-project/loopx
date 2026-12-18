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

from loopx.cli_commands import lark_inbox as lark_inbox_cli
from loopx.cli_runtime import main as loopx_main
from loopx.extensions import runtime as ext_runtime
from loopx.extensions.lark.event_collector_runtime import run_lark_event_collector
from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox, is_lark_event_inbox_processed
from loopx.extensions.lark.joined_chat_speak_policy import (
    DECISION_GRANT_FULL_PARTICIPANT,
    DECISION_GRANT_REPLY_ON_MENTION,
    JOINED_CHAT_WILDCARD_ROUTE,
    SPEAK_POLICY_FULL_PARTICIPANT,
    SPEAK_POLICY_OBSERVE_ONLY,
    SPEAK_POLICY_READ_ONLY_ALERT,
    SPEAK_POLICY_REPLY_ON_MENTION,
    decide_speak_grant,
    joined_chat_policy_store_path,
    joined_chat_route_key,
    list_authorized_joined_chat_routes,
    list_joined_chat_routes,
    materialize_joined_chat_route,
)
from loopx.extensions.lark.routed_inbox import (
    acknowledge_routed_lark_event_inbox,
    inspect_routed_lark_event_inbox,
    project_routed_lark_event_inbox_urgency,
    read_routed_material_review,
    resolve_routed_lark_inbox_route,
    settle_routed_lark_event_inbox_material_review,
)


def _init_project(tmp_path: Path) -> Path:
    project = tmp_path / "repo"
    project.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    (project / ".loopx" / "inbox" / "primary").mkdir(parents=True, exist_ok=True)
    (project / ".loopx" / "inbox" / "primary" / "inbox.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/primary",
                "capture_scope": "configured_chat_all",
                "material_review": {"enabled": True, "drain_limit": 20},
                "reply": {
                    "enabled": True,
                    "sender_identity": "bot",
                    "sender_profile": "synthetic-bot",
                    "chat_id": "oc_primarychat001",
                    "bot_app_id": "cli_syntheticbot01",
                    "bot_open_id": "ou_syntheticbot01",
                    "bot_display_name": "SyntheticBot",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return project


def _write_collector(
    project: Path,
    *,
    turn_start_sync_enabled: bool = False,
    read_only_alert_chat_ids: list[str] | None = None,
    exclude_chat_ids: list[str] | None = None,
    allow_proactive_speak_requests: bool = True,
) -> Path:
    cfg = project / ".loopx" / "inbox" / "collector.json"
    cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "service_name": "loopx-lark-joined-default-inbox",
                "profile": "synthetic-bot",
                "supervisor": "systemd",
                "turn_start_sync": {"enabled": turn_start_sync_enabled},
                "routes": [
                    {
                        "route_key": "primary-route",
                        "chat_id": "oc_primarychat001",
                        "event_inbox_config": ".loopx/inbox/primary/inbox.json",
                    }
                ],
                "joined_chats_policy": {
                    "enabled": True,
                    "mode": "observe_all_joined",
                    "inbox_root": ".loopx/inbox/joined-chats",
                    "owner_open_ids": ["ou_owner_def00001"],
                    "read_only_alert_chat_ids": list(read_only_alert_chat_ids or ["oc_alertchat00001"]),
                    "exclude_chat_ids": list(exclude_chat_ids or ["oc_excludedchat01"]),
                    "allow_proactive_speak_requests": allow_proactive_speak_requests,
                    "reply_template": {
                        "sender_identity": "bot",
                        "sender_profile": "synthetic-bot",
                        "bot_app_id": "cli_syntheticbot01",
                        "bot_open_id": "ou_syntheticbot01",
                        "bot_display_name": "SyntheticBot",
                    },
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return cfg


def _run_collector_events(
    tmp_path: Path, project: Path, cfg: Path, events: list[dict[str, Any]]
) -> dict[str, Any]:
    fake_cli = tmp_path / "fake-lark-cli-default-inbox"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_syntheticbot01'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    return run_lark_event_collector(
        project=project,
        config_path=cfg,
        lark_cli_executable=str(fake_cli),
    )


def test_all_joined_chat_messages_enter_inbox_and_surface_on_next_turn_start_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observe-only, read-only alert, and authorized joined chats all surface via turn-start inbox hook without unapproved wakes."""
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    project = _init_project(tmp_path)
    cfg = _write_collector(project, turn_start_sync_enabled=False)

    observe_chat = "oc_observechat001"
    alert_chat = "oc_alertchat00001"
    excluded_chat = "oc_excludedchat01"
    mention_chat = "oc_mentionchat001"
    full_chat = "oc_fullpartchat01"

    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    decide_speak_grant(
        store_path,
        chat_id=mention_chat,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id="ou_owner_def00001",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        chat_id=full_chat,
        decision=DECISION_GRANT_FULL_PARTICIPANT,
        actor_id="ou_owner_def00001",
        execute=True,
    )

    events = [
        {
            "event_id": "evt_obs_0001",
            "message_id": "om_obs_00000001",
            "chat_id": observe_chat,
            "create_time": "1734001001000",
            "sender_type": "user",
            "sender_id": "ou_member_000001",
            "content": json.dumps({"text": "Ambient architecture update in observe-only chat"}),
            "mentions": [],
        },
        {
            "event_id": "evt_alert_001",
            "message_id": "om_alert_000001",
            "chat_id": alert_chat,
            "create_time": "1734001002000",
            "sender_type": "user",
            "sender_id": "ou_member_000002",
            "content": json.dumps({"text": "Staging alert: elevated latency observed"}),
            "mentions": [],
        },
        {
            "event_id": "evt_excl_0001",
            "message_id": "om_excl_0000001",
            "chat_id": excluded_chat,
            "create_time": "1734001003000",
            "sender_type": "user",
            "sender_id": "ou_member_000003",
            "content": json.dumps({"text": "Should never enter inbox"}),
            "mentions": [],
        },
        {
            "event_id": "evt_ment_amb1",
            "message_id": "om_ment_amb0001",
            "chat_id": mention_chat,
            "create_time": "1734001004000",
            "sender_type": "user",
            "sender_id": "ou_member_000004",
            "content": json.dumps({"text": "Ordinary unaddressed chatter in reply_on_mention group"}),
            "mentions": [],
        },
        {
            "event_id": "evt_full_amb1",
            "message_id": "om_full_amb0001",
            "chat_id": full_chat,
            "create_time": "1734001005000",
            "sender_type": "user",
            "sender_id": "ou_member_000005",
            "content": json.dumps({"text": "Ambient note in full_participant group"}),
            "mentions": [],
        },
    ]
    collected = _run_collector_events(tmp_path, project, cfg, events)
    assert collected["captured_count"] == 4

    # Read-side discovery includes all 4 non-excluded joined chats, while authorized-only excludes observe/alert.
    all_joined = list_joined_chat_routes(project=project, config_path=cfg)
    by_chat = {row["chat_id"]: row for row in all_joined}
    assert set(by_chat) == {observe_chat, alert_chat, mention_chat, full_chat}
    assert by_chat[observe_chat]["speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert by_chat[alert_chat]["speak_policy"] == SPEAK_POLICY_READ_ONLY_ALERT
    assert by_chat[mention_chat]["speak_policy"] == SPEAK_POLICY_REPLY_ON_MENTION
    assert by_chat[full_chat]["speak_policy"] == SPEAK_POLICY_FULL_PARTICIPANT

    auth_joined = list_authorized_joined_chat_routes(project=project, config_path=cfg)
    assert {row["chat_id"] for row in auth_joined} == {mention_chat, full_chat}

    # Urgency reports pending_count=4 (for next turn-start inbox hook) without triggering material_review_due.
    urgency = project_routed_lark_event_inbox_urgency(
        project=project,
        config_path=cfg,
        allowed_reply_routes=["primary-route"],
    )
    assert urgency["pending_count"] == 4
    assert urgency["joined_pending_count"] == 4
    assert urgency["joined_route_count"] == 4
    assert urgency["joined_routes_with_pending_count"] == 4
    assert urgency["reply_due"] is False
    assert urgency["material_review_due"] is False
    assert urgency["chat_ids_returned"] is False
    assert urgency["profiles_returned"] is False

    # Next turn-start hook detects all 4 joined-chat messages and mandates `lark-inbox drain` before work.
    hook = lark_inbox_cli.build_lark_turn_start_inbox_hook(
        project=project,
        config_path=cfg,
        runtime_root_arg=tmp_path / "runtime",
        required_read_command="loopx lark-inbox drain --goal-id g-test --agent-id worker-1",
    )
    hook_result = hook.producer()
    assert hook_result["status"] == "observed"
    assert hook_result["observation_count"] == 4
    assert hook_result["agent_read_required"] is True
    assert hook_result["private_content_returned"] is False

    # `lark-inbox drain` returns all 4 joined-chat items in order with accurate speak/reply boundaries and zero raw chat_ids.
    drained = inspect_routed_lark_event_inbox(project=project, config_path=cfg, limit=20)
    assert drained["pending_count"] == 4
    assert drained["joined_pending_count"] == 4
    assert drained["joined_route_count"] == 4
    assert drained["chat_ids_returned"] is False
    assert drained["profiles_returned"] is False
    serialized = json.dumps(drained, ensure_ascii=False)
    for cid in (observe_chat, alert_chat, mention_chat, full_chat, excluded_chat):
        assert cid not in serialized

    by_mid = {item["message_id"]: item for item in drained["items"]}
    assert [item["message_id"] for item in drained["items"]] == [
        "om_obs_00000001",
        "om_alert_000001",
        "om_ment_amb0001",
        "om_full_amb0001",
    ]
    assert by_mid["om_obs_00000001"]["joined_chat_speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert by_mid["om_obs_00000001"]["outbound_reply_allowed"] is False
    assert by_mid["om_obs_00000001"]["reply_guidance"]["speak_request_allowed"] is True

    assert by_mid["om_alert_000001"]["joined_chat_speak_policy"] == SPEAK_POLICY_READ_ONLY_ALERT
    assert by_mid["om_alert_000001"]["outbound_reply_allowed"] is False
    assert by_mid["om_alert_000001"]["reply_guidance"]["speak_request_allowed"] is False

    assert by_mid["om_ment_amb0001"]["joined_chat_speak_policy"] == SPEAK_POLICY_REPLY_ON_MENTION
    assert by_mid["om_ment_amb0001"]["outbound_reply_allowed"] is False

    assert by_mid["om_full_amb0001"]["joined_chat_speak_policy"] == SPEAK_POLICY_FULL_PARTICIPANT
    assert by_mid["om_full_amb0001"]["outbound_reply_allowed"] is True

    # Outbound route resolution stays fail-closed for observe_only and read_only_alert chats.
    with pytest.raises(ValueError, match="configured route_key"):
        resolve_routed_lark_inbox_route(
            project=project, config_path=cfg, route_key=joined_chat_route_key(observe_chat)
        )
    with pytest.raises(ValueError, match="configured route_key"):
        resolve_routed_lark_inbox_route(
            project=project, config_path=cfg, route_key=joined_chat_route_key(alert_chat)
        )

    # Agent settles observe_only via material-review and read_only_alert + others via ACK.
    settled_obs = settle_routed_lark_event_inbox_material_review(
        project=project,
        config_path=cfg,
        message_id="om_obs_00000001",
        no_follow_up_reason="Noted architecture context; no reply needed.",
        execute=True,
    )
    assert settled_obs["ok"] is True
    obs_readback = read_routed_material_review(
        project=project, config_path=cfg, message_id="om_obs_00000001"
    )
    assert obs_readback["status"] == "committed"

    acked = acknowledge_routed_lark_event_inbox(
        project=project,
        config_path=cfg,
        message_ids=["om_alert_000001", "om_ment_amb0001", "om_full_amb0001"],
        execute=True,
    )
    assert acked["ok"] is True and acked["new_count"] == 3

    # Once settled, the subsequent turn-start hook returns not_applicable with agent_read_required=False.
    after_hook = hook.producer()
    assert after_hook["observation_count"] == 0
    assert after_hook["agent_read_required"] is False


def test_turn_start_hook_adds_joined_pending_when_static_sync_also_observed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When static turn-start sync observes new items AND joined chats have pending items, observation_count includes both."""
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    project = _init_project(tmp_path)
    cfg = _write_collector(project, turn_start_sync_enabled=True)

    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_joined_co1",
                "message_id": "om_joined_co001",
                "chat_id": "oc_coexistchat01",
                "create_time": "1734002001000",
                "sender_type": "user",
                "sender_id": "ou_member_co001",
                "content": json.dumps({"text": "Joined-group context note"}),
                "mentions": [],
            },
            {
                "event_id": "evt_joined_co2",
                "message_id": "om_joined_co002",
                "chat_id": "oc_coexistchat01",
                "create_time": "1734002002000",
                "sender_type": "user",
                "sender_id": "ou_member_co002",
                "content": json.dumps({"text": "Second joined-group note"}),
                "mentions": [],
            },
        ],
    )

    real_host_export = lark_inbox_cli._host_export

    def _patched_host_export(name: str) -> Any:
        if name == "sync_lark_turn_start_inbox":
            return lambda **_kw: {
                "ok": True,
                "status": "observed",
                "observation_count": 1,
                "agent_read_required": True,
                "external_reads_performed": True,
                "external_writes_performed": False,
                "local_private_state_mutated": True,
                "error_code": None,
            }
        return real_host_export(name)

    monkeypatch.setattr(lark_inbox_cli, "_host_export", _patched_host_export)
    hook = lark_inbox_cli.build_lark_turn_start_inbox_hook(
        project=project,
        config_path=cfg,
        runtime_root_arg=tmp_path / "runtime",
        required_read_command="loopx lark-inbox drain --goal-id g-co --agent-id worker-1",
    )
    result = hook.producer()
    assert result["status"] == "observed"
    assert result["observation_count"] == 3
    assert result["agent_read_required"] is True


def test_crash_window_materialized_joined_inbox_surfaces_read_only_before_policy_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A materialized joined-<hash>/inbox.json with pending messages before policy store creation still surfaces read-only."""
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    project = _init_project(tmp_path)
    cfg = _write_collector(project, turn_start_sync_enabled=False)
    from loopx.extensions.lark.event_collector import load_lark_event_collector_config

    loaded = load_lark_event_collector_config(project=project, config_path=cfg)
    crash_chat = "oc_crashwinchat1"
    route = materialize_joined_chat_route(
        project,
        joined_policy=loaded["joined_chats_policy"],
        chat_id=crash_chat,
    )
    ingest_lark_event_inbox(
        project=project,
        config_path=route["event_inbox_config_ref"],
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_crashwin_01",
                "message_id": "om_crashwin_001",
                "chat_id": crash_chat,
                "create_time": "1734003001000",
                "sender_type": "user",
                "sender_id": "ou_member_cw001",
                "content": "Arrived right before crash",
                "mentions": [],
                "route_key": route["route_key"],
            }
        ],
        execute=True,
    )

    # Policy store file does not even exist yet -> read side still discovers & drains it fail-closed as observe_only.
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    assert not store_path.exists()

    drained = inspect_routed_lark_event_inbox(project=project, config_path=cfg, limit=20)
    assert drained["pending_count"] == 1
    assert drained["items"][0]["message_id"] == "om_crashwin_001"
    assert drained["items"][0]["joined_chat_speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert drained["items"][0]["outbound_reply_allowed"] is False

    urgency = project_routed_lark_event_inbox_urgency(
        project=project,
        config_path=cfg,
        allowed_reply_routes=[JOINED_CHAT_WILDCARD_ROUTE],
    )
    assert urgency["pending_count"] == 1
    assert urgency["reply_due"] is False


def test_cli_drain_settle_and_fail_closed_reply_for_observe_only_joined_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end CLI: drain sees observe_only joined chat, reply fails closed, material-review & ack settle it."""
    project = _init_project(tmp_path)
    cfg = _write_collector(project, turn_start_sync_enabled=False)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "g-joined-cli-hook"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Joined Default Inbox Hook CLI Test",
                        "repo": str(project),
                        "status": "active",
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": str(cfg.relative_to(project)),
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    obs_chat = "oc_cliobs0000001"
    msg_id = "om_cliobs_msg001"
    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_cliobs_0001",
                "message_id": msg_id,
                "chat_id": obs_chat,
                "create_time": "1734004001000",
                "sender_type": "user",
                "sender_id": "ou_member_cli01",
                "content": json.dumps({"text": "Please note release cut is moved to Friday"}),
                "mentions": [],
            }
        ],
    )

    monkeypatch.setattr(ext_runtime, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})

    def _run_cli(args: list[str]) -> tuple[int, dict[str, Any]]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main(["--format", "json", "--registry", str(registry_path), "--runtime-root", str(runtime_root), *args])
        return rc, json.loads(buf.getvalue())

    # 1. CLI drain surfaces the observe_only joined chat message.
    rc_drain, out_drain = _run_cli(["lark-inbox", "drain", "--goal-id", goal_id, "--limit", "20"])
    assert rc_drain == 0 and out_drain["ok"] is True
    assert out_drain["pending_count"] == 1
    assert out_drain["items"][0]["message_id"] == msg_id
    assert out_drain["items"][0]["outbound_reply_allowed"] is False
    assert obs_chat not in json.dumps(out_drain)

    # 2. Outbound reply fails closed on observe_only joined chat.
    rc_reply, out_reply = _run_cli(
        ["lark-inbox", "reply", "--goal-id", goal_id, "--message-id", msg_id, "--text", "Unauthorized reply"]
    )
    assert rc_reply == 1 and out_reply["ok"] is False

    # 3. Silent settlement via material-review works and clears pending_count to 0.
    rc_mat, out_mat = _run_cli(
        [
            "lark-inbox",
            "material-review",
            "--goal-id",
            goal_id,
            "--message-id",
            msg_id,
            "--no-follow-up",
            "Captured release schedule context for next plan.",
            "--execute",
        ]
    )
    assert rc_mat == 0 and out_mat["ok"] is True
    dyn_cfg = project / ".loopx/inbox/joined-chats" / joined_chat_route_key(obs_chat) / "inbox.json"
    assert is_lark_event_inbox_processed(project=project, config_path=dyn_cfg, message_id=msg_id) is True

    rc_drain2, out_drain2 = _run_cli(["lark-inbox", "drain", "--goal-id", goal_id, "--limit", "20"])
    assert rc_drain2 == 0 and out_drain2["pending_count"] == 0


def test_noisy_observe_only_joined_chat_cannot_starve_primary_or_other_joined_chats(
    tmp_path: Path,
) -> None:
    """Fair-share bounded drain guarantees static routes and quieter joined chats are not starved by one noisy chat."""
    project = _init_project(tmp_path)
    cfg = _write_collector(project, turn_start_sync_enabled=False)

    noisy_chat = "oc_noisychat00001"
    quiet_chat = "oc_quietchat00001"
    events: list[dict[str, Any]] = [
        {
            "event_id": f"evt_noisy_{idx:03d}",
            "message_id": f"om_noisy_{idx:06d}",
            "chat_id": noisy_chat,
            "create_time": str(1734005000000 + idx * 1000),
            "sender_type": "user",
            "sender_id": "ou_member_noisy1",
            "content": json.dumps({"text": f"Noisy chat message {idx}"}),
            "mentions": [],
        }
        for idx in range(25)
    ]
    # Newer messages in primary static route and a second quieter joined chat must still surface in limit=5!
    events.extend(
        [
            {
                "event_id": "evt_primary_new1",
                "message_id": "om_primary_new001",
                "chat_id": "oc_primarychat001",
                "create_time": "1734009001000",
                "sender_type": "user",
                "sender_id": "ou_member_prim01",
                "content": json.dumps({"text": "Fresh primary route message"}),
                "mentions": [],
            },
            {
                "event_id": "evt_quiet_new001",
                "message_id": "om_quiet_new0001",
                "chat_id": quiet_chat,
                "create_time": "1734009002000",
                "sender_type": "user",
                "sender_id": "ou_member_quiet1",
                "content": json.dumps({"text": "Fresh quiet joined chat message"}),
                "mentions": [],
            },
        ]
    )
    _run_collector_events(tmp_path, project, cfg, events)

    drained = inspect_routed_lark_event_inbox(project=project, config_path=cfg, limit=5)
    returned_ids = {item["message_id"] for item in drained["items"]}
    assert len(drained["items"]) == 5
    assert "om_primary_new001" in returned_ids
    assert "om_quiet_new0001" in returned_ids


def test_drain_applies_effective_read_only_alert_veto_over_prior_full_participant_grant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a previously full_participant chat is moved to read_only_alert_chat_ids, drain must advertise outbound_reply_allowed=False."""
    project = _init_project(tmp_path)
    obs_chat = "oc_demotedalert01"
    msg_id = "om_demoted_msg001"
    cfg = _write_collector(project, turn_start_sync_enabled=False)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "g-demoted-alert"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Demoted Alert Test",
                        "repo": str(project),
                        "status": "active",
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": str(cfg.relative_to(project)),
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    decide_speak_grant(
        store_path,
        chat_id=obs_chat,
        decision=DECISION_GRANT_FULL_PARTICIPANT,
        actor_id="ou_owner_def00001",
        execute=True,
    )
    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_demoted_0001",
                "message_id": msg_id,
                "chat_id": obs_chat,
                "create_time": "1734006001000",
                "sender_type": "user",
                "sender_id": "ou_member_dem01",
                "content": json.dumps({"text": "Message captured before chat became read-only alert"}),
                "mentions": [],
            }
        ],
    )

    monkeypatch.setattr(ext_runtime, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})

    def _run_cli(args: list[str]) -> tuple[int, dict[str, Any]]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main(["--format", "json", "--registry", str(registry_path), "--runtime-root", str(runtime_root), *args])
        return rc, json.loads(buf.getvalue())

    # Positive control while still full_participant: drain allows reply and reply preview succeeds.
    rc_before, drain_before = _run_cli(["lark-inbox", "drain", "--goal-id", goal_id, "--limit", "20"])
    assert rc_before == 0 and drain_before["ok"] is True
    item_before = drain_before["items"][0]
    assert item_before["joined_chat_speak_policy"] == SPEAK_POLICY_FULL_PARTICIPANT
    assert item_before["outbound_reply_allowed"] is True
    assert item_before["reply_guidance"]["outbound_reply_allowed"] is True
    rc_reply_ok, out_reply_ok = _run_cli(
        ["lark-inbox", "reply", "--goal-id", goal_id, "--message-id", msg_id, "--text", "Preview while authorized"]
    )
    assert rc_reply_ok == 0 and out_reply_ok["ok"] is True

    # Demote chat to read_only_alert_chat_ids in collector config without re-collecting.
    _write_collector(project, turn_start_sync_enabled=False, read_only_alert_chat_ids=[obs_chat])

    rc_after, drain_after = _run_cli(["lark-inbox", "drain", "--goal-id", goal_id, "--limit", "20"])
    assert rc_after == 0 and drain_after["ok"] is True
    item_after = drain_after["items"][0]
    assert item_after["joined_chat_speak_policy"] == SPEAK_POLICY_READ_ONLY_ALERT
    assert item_after["outbound_reply_allowed"] is False
    assert item_after["reply_guidance"]["outbound_reply_allowed"] is False
    assert item_after["reply_guidance"]["speak_request_allowed"] is False

    rc_reply_blocked, out_reply_blocked = _run_cli(
        ["lark-inbox", "reply", "--goal-id", goal_id, "--message-id", msg_id, "--text", "Must fail closed"]
    )
    assert rc_reply_blocked == 1 and out_reply_blocked["ok"] is False

    # Silent settlement via ACK still works cleanly on the read_only_alert chat.
    rc_ack, out_ack = _run_cli(["lark-inbox", "ack", "--goal-id", goal_id, "--message-id", msg_id, "--execute"])
    assert rc_ack == 0 and out_ack["ok"] is True


def test_proactive_speak_request_flag_matches_cli_preview_for_normal_and_mention_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """speak_request_allowed must match speak-request preview across proactive toggle and real mentions."""
    project = _init_project(tmp_path)
    obs_chat = "oc_proactchat001"
    normal_msg_id = "om_proact_norm01"
    mention_msg_id = "om_proact_ment01"
    cfg = _write_collector(
        project,
        turn_start_sync_enabled=False,
        allow_proactive_speak_requests=True,
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "goal-proactive-flag-parity"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Proactive Speak Request Parity Test",
                        "repo": str(project),
                        "status": "active",
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": str(cfg.relative_to(project)),
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_proact_norm_01",
                "message_id": normal_msg_id,
                "chat_id": obs_chat,
                "create_time": "1734007001000",
                "sender_type": "user",
                "sender_id": "ou_member_pr01",
                "content": json.dumps({"text": "Ambient group update without bot mention"}),
                "mentions": [],
            },
            {
                "event_id": "evt_proact_ment_01",
                "message_id": mention_msg_id,
                "chat_id": obs_chat,
                "create_time": "1734007002000",
                "sender_type": "user",
                "sender_id": "ou_member_pr02",
                "content": json.dumps({"text": "@_user_1 please check this issue"}),
                "mentions": [
                    {"key": "@_user_1", "name": "SyntheticBot", "id": {"open_id": "ou_syntheticbot01"}}
                ],
            },
        ],
    )

    monkeypatch.setattr(ext_runtime, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})

    def _run_cli(args: list[str]) -> tuple[int, dict[str, Any]]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main(["--format", "json", "--registry", str(registry_path), "--runtime-root", str(runtime_root), *args])
        return rc, json.loads(buf.getvalue())

    # 1. Proactive enabled: both normal and mention messages allow speak-request preview.
    rc_on, drain_on = _run_cli(["lark-inbox", "drain", "--goal-id", goal_id, "--limit", "20"])
    assert rc_on == 0 and drain_on["ok"] is True
    by_id_on = {item["message_id"]: item for item in drain_on["items"]}
    assert by_id_on[normal_msg_id]["joined_chat_speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert by_id_on[normal_msg_id]["reply_guidance"]["speak_request_allowed"] is True
    assert by_id_on[normal_msg_id]["reply_guidance"]["proactive_speak_request_allowed"] is True
    assert by_id_on[normal_msg_id]["reply_guidance"]["mention_speak_request_allowed"] is False
    assert by_id_on[mention_msg_id]["reply_guidance"]["speak_request_allowed"] is True
    assert by_id_on[mention_msg_id]["reply_guidance"]["mention_speak_request_allowed"] is True

    rc_req_norm_on, out_req_norm_on = _run_cli(
        ["lark-inbox", "speak-request", "--project", str(project), "--config", str(cfg), "--chat-id", obs_chat, "--message-id", normal_msg_id, "--intent", "Share triage context"]
    )
    assert rc_req_norm_on == 0 and out_req_norm_on["ok"] is True

    # 2. Disable allow_proactive_speak_requests without conflating with read_only_alert.
    _write_collector(project, turn_start_sync_enabled=False, allow_proactive_speak_requests=False)
    rc_off, drain_off = _run_cli(["lark-inbox", "drain", "--goal-id", goal_id, "--limit", "20"])
    assert rc_off == 0 and drain_off["ok"] is True
    by_id_off = {item["message_id"]: item for item in drain_off["items"]}

    # Normal message: remains observe_only, speak_request_allowed is False, default preview fails closed.
    assert by_id_off[normal_msg_id]["joined_chat_speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert by_id_off[normal_msg_id]["reply_guidance"]["speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert by_id_off[normal_msg_id]["reply_guidance"]["speak_request_allowed"] is False
    assert by_id_off[normal_msg_id]["reply_guidance"]["proactive_speak_request_allowed"] is False
    assert by_id_off[normal_msg_id]["reply_guidance"]["mention_speak_request_allowed"] is False
    rc_req_norm_off, out_req_norm_off = _run_cli(
        ["lark-inbox", "speak-request", "--project", str(project), "--config", str(cfg), "--chat-id", obs_chat, "--message-id", normal_msg_id, "--intent", "Share triage context"]
    )
    assert rc_req_norm_off == 1 and out_req_norm_off["ok"] is False

    # Real mention: still allows mention-triggered speak-request preview even when proactive is disabled.
    assert by_id_off[mention_msg_id]["joined_chat_speak_policy"] == SPEAK_POLICY_OBSERVE_ONLY
    assert by_id_off[mention_msg_id]["reply_guidance"]["speak_request_allowed"] is True
    assert by_id_off[mention_msg_id]["reply_guidance"]["proactive_speak_request_allowed"] is False
    assert by_id_off[mention_msg_id]["reply_guidance"]["mention_speak_request_allowed"] is True
    rc_req_ment_off, out_req_ment_off = _run_cli(
        ["lark-inbox", "speak-request", "--project", str(project), "--config", str(cfg), "--chat-id", obs_chat, "--message-id", mention_msg_id, "--trigger-kind", "mention_in_observe_only_chat", "--intent", "Reply to explicit mention"]
    )
    assert rc_req_ment_off == 0 and out_req_ment_off["ok"] is True

    # Silent settlement of the normal message still succeeds cleanly.
    rc_ack, out_ack = _run_cli(["lark-inbox", "ack", "--goal-id", goal_id, "--message-id", normal_msg_id, "--execute"])
    assert rc_ack == 0 and out_ack["ok"] is True
