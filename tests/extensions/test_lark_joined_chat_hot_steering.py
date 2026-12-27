"""Tests for Phase 2 dynamic joined-chat hot steering (`joined:*`) and Owner approval cards."""

from __future__ import annotations

import io
import json
import stat
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from loopx.cli_runtime import main as loopx_main
from loopx.extensions.lark.event_collector_runtime import run_lark_event_collector
from loopx.extensions.lark.joined_chat_speak_policy import (
    DECISION_APPROVE_ONCE,
    DECISION_GRANT_REPLY_ON_MENTION,
    JOINED_CHAT_WILDCARD_ROUTE,
    TRIGGER_PROACTIVE_AMBIENT,
    decide_speak_grant,
    inspect_joined_chat_speak_status,
    is_joined_chat_route_key,
    is_route_authorized_by_session,
    joined_chat_policy_store_path,
    joined_chat_route_key,
    list_authorized_joined_chat_routes,
    request_speak_grant,
)
from loopx.extensions.lark.routed_inbox import (
    inspect_routed_lark_event_inbox,
    project_routed_lark_event_inbox_urgency,
    resolve_routed_lark_inbox_route,
)


def _init_project(tmp_path: Path) -> Path:
    project = tmp_path / "proj"
    project.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    return project


def _write_collector(
    project: Path,
    *,
    owner_open_ids: list[str] | None = None,
    read_only_alert_chat_ids: list[str] | None = None,
) -> Path:
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "primary-inbox.json").write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/primary",
                "capture_scope": "configured_chat_all",
                "material_review": {"enabled": True, "drain_limit": 12},
                "reply": {
                    "enabled": True,
                    "bot_app_id": "cli_testbot002",
                    "bot_open_id": "ou_bot0000000002",
                    "bot_display_name": "SyntheticBot",
                    "sender_profile": "synthetic-bot",
                    "sender_identity": "bot",
                    "chat_id": "oc_primaryhot0001",
                    "placement_policy": "source_thread",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    collector_cfg = cfg_dir / "collector.json"
    collector_cfg.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "identity": "bot",
                "profile": "synthetic-bot",
                "service_name": "loopx-synthetic-hot-ingress",
                "supervisor": "systemd",
                "routes": [
                    {
                        "route_key": "primary-route",
                        "chat_id": "oc_primaryhot0001",
                        "event_inbox_config": ".loopx/config/primary-inbox.json",
                    }
                ],
                "joined_chats_policy": {
                    "enabled": True,
                    "mode": "observe_all_joined",
                    "inbox_root": ".loopx/inbox/joined-chats",
                    "owner_open_ids": owner_open_ids or ["ou_owner_hot0001"],
                    "read_only_alert_chat_ids": read_only_alert_chat_ids or ["oc_alerthot00001"],
                    "allow_proactive_speak_requests": True,
                    "reply_template": {
                        "bot_app_id": "cli_testbot002",
                        "bot_open_id": "ou_bot0000000002",
                        "bot_display_name": "SyntheticBot",
                        "sender_profile": "synthetic-bot",
                    },
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return collector_cfg


def _run_collector_events(tmp_path: Path, project: Path, cfg: Path, events: list[dict[str, Any]]) -> dict[str, Any]:
    fake_cli = tmp_path / "fake-lark-cli-hot"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "args = sys.argv[1:]\n"
        "if 'event' in args and 'consume' in args:\n"
        f"    for row in {events!r}:\n"
        "        print(json.dumps(row, ensure_ascii=False), flush=True)\n"
        "elif 'auth' in args:\n"
        "    print(json.dumps({'app_id': 'cli_testbot002'}))\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)
    return run_lark_event_collector(
        project=project,
        config_path=cfg,
        lark_cli_executable=str(fake_cli),
    )


def _run_cli_json(argv: list[str]) -> tuple[int, dict[str, Any]]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = loopx_main(argv)
    return code, json.loads(buf.getvalue())


def test_material_recovery_checks_new_observe_only_routes_without_granting_access(tmp_path):
    from loopx.extensions.lark import routed_inbox

    project = _init_project(tmp_path)
    config = _write_collector(project)
    scope = dict(project=project, config_path=config)
    event = {
        "schema_version": "lark_event_inbox_event_v0", "message_id": "om_shared",
        "sender_type": "user", "sender_id": "ou_peer_hot00001", "create_time": "1734160000000",
        "content": json.dumps({"text": "ordinary update"}), "mentions": [],
    }
    routed_inbox.ingest_routed_lark_event_inbox(
        **scope, events=[dict(event, event_id="evt_primary", chat_id="oc_primaryhot0001")], execute=True,
    )
    page = routed_inbox.material_review_page(**scope, limit=1)
    assert len(page["items"]) == 1
    assert routed_inbox.material_review_page_existing_receipts(**scope, page=page) == []
    alert = "oc_alerthot00001"
    _run_collector_events(tmp_path, project, config, [dict(event, chat_id=alert, event_id="evt_shadow")])
    with pytest.raises(ValueError, match="configured route_key"):
        resolve_routed_lark_inbox_route(**scope, route_key=joined_chat_route_key(alert))
    with pytest.raises(ValueError, match="receipt"):
        routed_inbox.material_review_page_existing_receipts(**scope, page=page)
    with pytest.raises(ValueError, match="exactly one"):
        routed_inbox.acknowledge_routed_lark_event_inbox(**scope, message_ids=["om_shared"], execute=True)
    assert not list((project / ".loopx/inbox").rglob("processed.json"))


def test_joined_wildcard_route_matching_and_routed_inbox_hot_wakeup(tmp_path: Path) -> None:
    """`joined:*` wakes routed urgency and resolves inbox strictly after Speak-Grant approval."""
    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    stranger_chat = "oc_strangerhot01"
    alert_chat = "oc_alerthot00001"
    ambient_chat = "oc_ambienthot001"
    stranger_route = joined_chat_route_key(stranger_chat)
    alert_route = joined_chat_route_key(alert_chat)
    ambient_route = joined_chat_route_key(ambient_chat)

    assert is_joined_chat_route_key(stranger_route) is True
    assert is_joined_chat_route_key("joined-invalid") is False
    assert is_route_authorized_by_session(stranger_route, ("primary-route", JOINED_CHAT_WILDCARD_ROUTE)) is True
    assert is_route_authorized_by_session("unknown-route", ("primary-route", JOINED_CHAT_WILDCARD_ROUTE)) is False

    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_hot_stranger_1",
            "message_id": "om_hot_stranger1",
            "create_time": "1734160000000",
            "chat_id": stranger_chat,
            "sender_type": "user",
            "sender_id": "ou_peer_hot00001",
            "content": json.dumps({"text": "@SyntheticBot please check status"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}],
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_hot_alert_1",
            "message_id": "om_hot_alert0001",
            "create_time": "1734160001000",
            "chat_id": alert_chat,
            "sender_type": "user",
            "sender_id": "ou_owner_hot0001",
            "content": json.dumps({"text": "@SyntheticBot alert ping"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}],
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_hot_ambient_1",
            "message_id": "om_hot_ambient01",
            "create_time": "1734160002000",
            "chat_id": ambient_chat,
            "sender_type": "user",
            "sender_id": "ou_peer_hot00002",
            "content": json.dumps({"text": "Discussing a regression in staging without mention"}),
            "mentions": [],
        },
    ]
    res = _run_collector_events(tmp_path, project, cfg, events)
    assert res["captured_count"] == 3

    # Before approval: zero authorized dynamic routes, reply_due=False, route lookup fails closed.
    assert list_authorized_joined_chat_routes(project=project, config_path=cfg) == []
    urg_before = project_routed_lark_event_inbox_urgency(
        project=project,
        config_path=cfg,
        allowed_reply_routes=["primary-route", JOINED_CHAT_WILDCARD_ROUTE],
    )
    assert urg_before["reply_due"] is False
    with pytest.raises(ValueError, match="configured route_key"):
        resolve_routed_lark_inbox_route(project=project, config_path=cfg, route_key=stranger_route)
    with pytest.raises(ValueError, match="configured route_key"):
        resolve_routed_lark_inbox_route(project=project, config_path=cfg, route_key=alert_route)

    # Owner approves weak-trigger ambient message via approve_once -> immediately wakes routed urgency!
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    weak_req = request_speak_grant(
        store_path,
        chat_id=ambient_chat,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_hot_ambient01",
        proposed_intent="Share staging root cause",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=weak_req["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )
    urg_ambient = project_routed_lark_event_inbox_urgency(
        project=project,
        config_path=cfg,
        allowed_reply_routes=[JOINED_CHAT_WILDCARD_ROUTE],
    )
    assert urg_ambient["reply_due"] is True
    resolved_ambient = resolve_routed_lark_inbox_route(
        project=project, config_path=cfg, route_key=ambient_route
    )
    assert resolved_ambient.endswith(f"{ambient_route}/inbox.json")

    # A broken ACK must not turn a previously handled message into a new wakeup.
    ack = project / ".loopx/inbox/joined-chats" / ambient_route / "processed.json"
    ack.write_text(json.dumps({
        "schema_version": "lark_event_inbox_processed_v0", "message_ids": "om_hot_ambient01",
    }), encoding="utf-8")
    scoped = dict(project=project, config_path=cfg, allowed_reply_routes=[ambient_route])
    broken = project_routed_lark_event_inbox_urgency(**scoped)
    assert broken["reply_due"] is False
    assert broken["enabled"] is True and broken["thread_complete"] is False
    assert broken["joined_route_count"] == 3 and broken["joined_pending_count"] == 2
    page = inspect_routed_lark_event_inbox(project=project, config_path=cfg)
    assert page["thread_complete"] is False and page["pending_count"] == 2
    assert all(item["route_key"] != ambient_route for item in page["items"])
    ack.write_text(json.dumps({
        "schema_version": "lark_event_inbox_processed_v0", "message_ids": ["om_hot_ambient01"],
    }), encoding="utf-8")
    settled = project_routed_lark_event_inbox_urgency(**scoped)
    assert settled["thread_complete"] is True and settled["reply_due"] is False
    ack.unlink()
    assert project_routed_lark_event_inbox_urgency(**scoped)["reply_due"] is True
    assert project_routed_lark_event_inbox_urgency(project=project, config_path=cfg)["reply_due"] is False

    # Owner grants reply_on_mention on stranger chat -> immediately discoverable and resolvable!
    pending_id = inspect_joined_chat_speak_status(store_path)["pending_requests"][0]["request_id"]
    decide_speak_grant(
        store_path,
        request_id=pending_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id="ou_owner_hot0001",
        execute=True,
    )
    dyn_keys = [r["route_key"] for r in list_authorized_joined_chat_routes(project=project, config_path=cfg)]
    assert stranger_route in dyn_keys and ambient_route in dyn_keys and alert_route not in dyn_keys
    resolved_stranger = resolve_routed_lark_inbox_route(
        project=project, config_path=cfg, route_key=stranger_route
    )
    assert resolved_stranger.endswith(f"{stranger_route}/inbox.json")

    # A misbound config cannot use a scoped grant to wake another joined inbox.
    assert project_routed_lark_event_inbox_urgency(
        project=project, config_path=cfg, allowed_reply_routes=[stranger_route],
    )["reply_due"] is True
    (project / resolved_ambient).write_bytes((project / resolved_stranger).read_bytes())
    misbound = project_routed_lark_event_inbox_urgency(**scoped)
    assert misbound["reply_due"] is False and misbound["thread_complete"] is False
    assert misbound["joined_pending_count"] == 2
    page = inspect_routed_lark_event_inbox(project=project, config_path=cfg)
    assert page["thread_complete"] is False and page["pending_count"] == 2
    with pytest.raises(ValueError):
        resolve_routed_lark_inbox_route(project=project, config_path=cfg, route_key=ambient_route)


def test_speak_cards_cli_renders_owner_approval_cards_and_deduplicates_notifications(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`speak-cards --only-unnotified --execute` renders public-safe cards once without spamming."""
    from loopx.cli_commands import lark_inbox as lark_inbox_cli

    monkeypatch.setattr(
        lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True}
    )
    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    req = request_speak_grant(
        store_path,
        chat_id="oc_cardchat00001",
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_card_msg00001",
        proposed_intent="Offer verified fix summary",
        execute=True,
    )
    req_id = req["request"]["request_id"]

    # Dry-run preview renders the card without marking notified_at.
    rc_prev, prev = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-cards",
            "--project", str(project), "--config", str(cfg), "--only-unnotified",
        ]
    )
    assert rc_prev == 0 and prev["ok"] is True and prev["executed"] is False
    assert prev["card_count"] == 1
    card_item = prev["cards"][0]
    assert card_item["request_id"] == req_id
    assert card_item["card"]["schema"] == "2.0"
    assert "oc_cardchat00001" not in json.dumps(card_item)
    assert "approve_once --execute" in json.dumps(card_item)
    assert str(project) not in json.dumps(card_item)
    assert str(cfg) not in json.dumps(card_item)
    assert "--project <project-root>" in json.dumps(card_item)

    # Execute marks notified_at so subsequent --only-unnotified returns 0 cards.
    rc_exec, executed = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-cards",
            "--project", str(project), "--config", str(cfg), "--only-unnotified", "--execute",
        ]
    )
    assert rc_exec == 0 and executed["executed"] is True and executed["card_count"] == 1
    rc_again, again = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-cards",
            "--project", str(project), "--config", str(cfg), "--only-unnotified",
        ]
    )
    assert rc_again == 0 and again["card_count"] == 0

    # Without --only-unnotified, pending card remains visible until decided.
    rc_all, all_cards = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-cards",
            "--project", str(project), "--config", str(cfg),
        ]
    )
    assert rc_all == 0 and all_cards["card_count"] == 1


def test_speak_cards_commands_redact_absolute_paths_quote_spaces_and_preview_from_outside_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cards rendered from outside --project must stay portable, redact host paths, and handle spaces."""
    import re
    import shlex
    from loopx.cli_commands import lark_inbox as lark_inbox_cli

    monkeypatch.setattr(
        lark_inbox_cli, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True}
    )
    project = _init_project(tmp_path)
    spaced_dir = project / ".loopx" / "config" / "team bot"
    spaced_dir.mkdir(parents=True, exist_ok=True)
    orig_cfg = _write_collector(project)
    spaced_cfg = spaced_dir / "collector bot.json"
    spaced_cfg.write_text(orig_cfg.read_text(encoding="utf-8"), encoding="utf-8")

    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    req = request_speak_grant(
        store_path,
        chat_id="oc_cardspace0001",
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_card_space01",
        proposed_intent="Verify spaced config path portability",
        execute=True,
    )
    req_id = req["request"]["request_id"]

    # Invoke from parent directory (outside project) with an absolute --config path containing spaces.
    monkeypatch.chdir(tmp_path)
    rc_cards, cards_payload = _run_cli_json(
        [
            "--format", "json", "lark-inbox", "speak-cards",
            "--project", project.name, "--config", str(spaced_cfg.resolve()),
        ]
    )
    assert rc_cards == 0 and cards_payload["card_count"] == 1
    serialized = json.dumps(cards_payload, ensure_ascii=False)
    assert str(tmp_path) not in serialized
    assert str(spaced_cfg.resolve()) not in serialized
    assert "oc_cardspace0001" not in serialized

    md = cards_payload["cards"][0]["card"]["body"]["elements"][0]["content"]
    match = re.search(r"`(loopx lark-inbox speak-decide [^`]+ approve_once --execute)`", md)
    assert match is not None, md
    tokens = shlex.split(match.group(1))
    assert tokens[0] == "loopx"
    assert "--project" in tokens
    proj_idx = tokens.index("--project")
    assert tokens[proj_idx + 1] == "<project-root>"
    cfg_idx = tokens.index("--config")
    assert tokens[cfg_idx + 1] == ".loopx/config/team bot/collector bot.json"

    # Substitute <project-root> -> project.name, drop --execute, and run real CLI preview from parent dir.
    preview_argv = [
        "--format", "json",
        *[project.name if tok == "<project-root>" else tok for tok in tokens[1:] if tok != "--execute"],
    ]
    rc_preview, preview_out = _run_cli_json(preview_argv)
    assert rc_preview == 0, preview_out
    assert preview_out["ok"] is True
    assert preview_out["executed"] is False
    assert preview_out["request_id"] == req_id
    assert preview_out["decision"] == "approve_once"

    # Dropping --project also works when executed inside the project root directory.
    monkeypatch.chdir(project)
    in_proj_argv = ["--format", "json"]
    skip_next = False
    for tok in tokens[1:]:
        if skip_next:
            skip_next = False
            continue
        if tok == "--project":
            skip_next = True
            continue
        if tok == "--execute":
            continue
        in_proj_argv.append(tok)
    rc_in, in_out = _run_cli_json(in_proj_argv)
    assert rc_in == 0 and in_out["ok"] is True and in_out["request_id"] == req_id


def test_configure_continuation_accepts_joined_wildcard_and_rejects_arbitrary_wildcards() -> None:
    """`configure_continuation` accepts `joined:*` while still rejecting arbitrary wildcard tokens."""
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn

    class _DummyLock:
        def __enter__(self):
            return None

        def __exit__(self, *args):
            return False

    class _DummyStore:
        def __init__(self) -> None:
            self.session = {
                "session_id": "s" * 32,
                "goal_id": "g1",
                "managed_agent_id": "worker-1",
                "continue_goal": True,
                "continuation_reply_routes": ["primary-route"],
            }

        def load_session(self, sid: str):
            return dict(self.session)

        def update_session(self, sid: str, **kwargs):
            self.session.update(kwargs)

    class _DummyController:
        def _session_adapter_lock(self, sid: str):
            return _DummyLock()

    turn_svc = object.__new__(ManagedSessionTurn)
    turn_svc.store = _DummyStore()
    turn_svc.controller = _DummyController()
    turn_svc._request = lambda *a, **kw: {}
    turn_svc.admit = lambda *a, **kw: None

    ok = turn_svc.configure_continuation(
        "s" * 32,
        agent_id="worker-1",
        continue_goal=True,
        reply_routes=["primary-route", JOINED_CHAT_WILDCARD_ROUTE],
    )
    assert ok["ok"] is True
    assert ok["reply_routes"] == ["primary-route", JOINED_CHAT_WILDCARD_ROUTE]
    assert turn_svc.store.session["continuation_reply_routes"] == [
        "primary-route",
        JOINED_CHAT_WILDCARD_ROUTE,
    ]

    with pytest.raises(ValueError, match="reply_routes"):
        turn_svc.configure_continuation(
            "s" * 32,
            agent_id="worker-1",
            continue_goal=True,
            reply_routes=["*"],
        )


def test_running_grant_change_revisits_pending_mention_without_new_inbox_file(tmp_path, monkeypatch):
    from loopx.extensions.lark import managed_inbox_steering as steering

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    chat = "oc_livegrant001"
    route = joined_chat_route_key(chat)
    mid = "om_pending_live"
    _run_collector_events(tmp_path, project, cfg, [{
        "schema_version": "lark_event_inbox_event_v0", "event_id": "evt_live_grant",
        "message_id": mid, "chat_id": chat, "sender_type": "user", "sender_id": "ou_peer_hot00001",
        "content": json.dumps({"text": "@SyntheticBot please investigate"}),
        "mentions": [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}],
    }])
    policy = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    state = json.loads(policy.read_text())
    row = state["chats"][chat]
    row["approved_message_ids"] = ["om_unrelated"]
    policy.write_text(json.dumps(state))
    directory = policy.parent / route
    stamp = directory.stat().st_mtime_ns

    svc = Mock()
    session = dict(session_id="sid", managed_agent_id="worker", goal_id="demo", continue_goal=True,
                   continuation_reply_routes=[route, JOINED_CHAT_WILDCARD_ROUTE, "primary-route"], active_turn_id="turn")
    turn = dict(turn_id="turn", status="running", upstream_turn_id="running", origin="lark",
                client_turn_id="inbox.initial", started_at="2020-01-01T00:00:00Z")
    svc.store.load_session.return_value = session
    svc.store.turn_for_client.return_value = {"status": "running"}
    monkeypatch.setattr(steering, "native_goal_source", lambda *_: (tmp_path / "registry", tmp_path))
    monkeypatch.setattr(steering, "resolve_goal_project_route", lambda **kw: ({}, project, cfg))
    monkeypatch.setattr(steering, "goal_inbox_config", lambda *a, **kw: cfg)
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *a, **kw: None)
    monkeypatch.setattr(steering, "_reconcile_existing_ingress_if_settled", lambda *a, **kw: None)
    observations = {}
    discovery = Mock(wraps=Path.iterdir)
    monkeypatch.setattr(Path, "iterdir", lambda path: discovery(path))

    def poll():
        if observations:
            observations["sid"] = ("turn", 0, observations["sid"][2])
        discovery.reset_mock()
        steering.steer_running_inbox(svc, session, turn, observations)
        assert sum(call.args == (policy.parent,) for call in discovery.call_args_list) == 1

    poll()
    svc.admit.assert_not_called()
    row["approved_message_ids"].append(mid)
    policy.write_text(json.dumps(state))
    assert directory.stat().st_mtime_ns == stamp
    with monkeypatch.context() as context:
        context.setattr(steering, "invoke_ts_module_export", lambda *_: [1])
        poll()
        svc.admit.assert_not_called()
    # A malformed selection cannot mark this unchanged directory as complete.
    poll()
    svc.store.turn_for_client.assert_called_once_with("sid", steering._mention_ingress_id(route, mid))
    poll()
    svc.admit.assert_called_once()


def test_managed_inbox_steering_expands_joined_wildcard_and_delivers_authorized_idle_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`deliver_idle_mention(..., 'joined:*')` ignores observe_only and dispatches authorized dynamic chats."""
    from loopx.extensions.lark import managed_inbox_steering as steering

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")

    stranger_chat = "oc_steermiss0001"
    owner_chat = "oc_steerhit00001"
    owner_route = joined_chat_route_key(owner_chat)

    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_sm_1",
            "message_id": "om_steer_miss001",
            "create_time": "1734161000000",
            "chat_id": stranger_chat,
            "sender_type": "user",
            "sender_id": "ou_peer_steer001",
            "content": json.dumps({"text": "@SyntheticBot unapproved ping"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}],
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_sm_2",
            "message_id": "om_steer_hit0001",
            "create_time": "1734161001000",
            "chat_id": owner_chat,
            "sender_type": "user",
            "sender_id": "ou_owner_hot0001",
            "content": json.dumps({"text": "@SyntheticBot approved owner fast-track"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}],
        },
    ]
    # Both routes sort before the healthy owner route. Isolate a damaged
    # configuration and a damaged ACK without repeating session recovery.
    broken = ("oc_badconfig0001", "oc_badledger0001")
    for i, chat_id in enumerate(broken):
        events.append(dict(events[-1], event_id=f"evt_broken_{i}", message_id=f"om_broken_{i}", chat_id=chat_id))
    _run_collector_events(tmp_path, project, cfg, events)
    joined = project / ".loopx/inbox/joined-chats"
    (joined / joined_chat_route_key(broken[0]) / "inbox.json").write_text("{")
    (joined / joined_chat_route_key(broken[1]) / "processed.json").write_text("{")

    sid = "d" * 32
    actor = {
        "session_id": sid,
        "goal_id": "g-hot",
        "agent_id": "worker-hot",
        "workspace_path": str(project),
    }
    session_row = {
        "session_id": sid,
        "goal_id": "g-hot",
        "managed_agent_id": "worker-hot",
        "continue_goal": True,
        "continuation_reply_routes": ["primary-route", JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        def __init__(self) -> None:
            self.root = runtime_root / "chat"

        def load_session(self, session_id: str) -> dict[str, Any]:
            return dict(session_row)

        def queued_turns(self, session_id: str) -> list[Any]:
            return []

        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any:
            return None

        def steering_receipt(self, session_id: str, ingress_id: str) -> Any:
            return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root

        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            row = {"turn_id": "turn-joined-1", "session_id": session_id, "prompt": message, **kwargs}
            submitted.append(row)
            return row, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store

        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}

        def admit(self, req: Any, **kwargs: Any) -> None:
            return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: ({"id": "g-hot", "lark_inbox_config": str(cfg)}, project, str(cfg)),
    )
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    svc = _StubService()
    # Concrete unauthorized joined route must fail closed even when session has joined:*
    assert steering._enrolled(svc, actor, owner_route)["session_id"] == sid
    ack = project / ".loopx/inbox/joined-chats" / owner_route / "processed.json"
    ack.write_text(json.dumps({
        "schema_version": "lark_event_inbox_processed_v0", "message_ids": "om_steer_hit0001",
    }), encoding="utf-8")
    assert steering.deliver_idle_mention(svc, actor, JOINED_CHAT_WILDCARD_ROUTE) is None
    assert not submitted
    ack.unlink()

    # None would let the idle pump clear reply preemption and take unrelated work.
    with monkeypatch.context() as context:
        context.setattr(steering, "invoke_ts_module_export", lambda *_: [1])
        with pytest.raises(ValueError, match="mention"):
            steering.deliver_idle_mention(svc, actor, JOINED_CHAT_WILDCARD_ROUTE)
        assert not submitted

    # A grant withdrawn after route lookup must still block the actual message.
    policy = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    granted = policy.read_text()
    inspect = steering.inspect_loaded_inbox

    def revoke_before_dispatch(*args, **kwargs):
        result = inspect(*args, **kwargs)
        state = json.loads(granted)
        state["chats"][owner_chat].update(speak_policy="observe_only", approved_message_ids=[])
        policy.write_text(json.dumps(state))
        return result

    with monkeypatch.context() as context:
        context.setattr(steering, "inspect_loaded_inbox", revoke_before_dispatch)
        assert steering.deliver_idle_mention(svc, actor, JOINED_CHAT_WILDCARD_ROUTE) is None
        assert policy.read_text() != granted
        assert not submitted
    policy.write_text(granted)

    reconcile = Mock()
    monkeypatch.setattr(steering, "reconcile_pending_managed_inbox_deliveries", reconcile)
    delivered = steering.deliver_idle_mention(svc, actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is not None and delivered["turn_id"] == "turn-joined-1"
    reconcile.assert_called_once()
    assert len(submitted) == 1
    assert "om_steer_hit0001" in submitted[0]["prompt"]
    assert "om_steer_miss001" not in submitted[0]["prompt"]


@pytest.mark.parametrize("grant_decision", [DECISION_GRANT_REPLY_ON_MENTION, "grant_full_participant"])
def test_idle_dispatch_under_full_participant_and_reply_on_mention_selects_mention_not_earlier_chatter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, grant_decision: str
) -> None:
    """Earlier unmentioned chatter A never steals the idle turn triggered by later mention B."""
    from loopx.extensions.lark import managed_inbox_steering as steering

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")

    chat_id = "oc_backlogchat01"
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_bk_a",
            "message_id": "om_backlog_msg_a",
            "create_time": "1734162000000",
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_peer_bk000001",
            "content": json.dumps({"text": "Ordinary ambient chatter A before mention"}),
            "mentions": [],
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_bk_b",
            "message_id": "om_backlog_msg_b",
            "create_time": "1734162001000",
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_peer_bk000002",
            "content": json.dumps({"text": "@SyntheticBot please handle real request B"}),
            "mentions": [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}],
        },
    ]
    _run_collector_events(tmp_path, project, cfg, events)
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    decide_speak_grant(
        store_path,
        chat_id=chat_id,
        decision=grant_decision,
        actor_id="ou_owner_hot0001",
        execute=True,
    )

    urg = project_routed_lark_event_inbox_urgency(
        project=project,
        config_path=cfg,
        allowed_reply_routes=[JOINED_CHAT_WILDCARD_ROUTE],
    )
    assert urg["reply_due"] is True

    sid = "f" * 32
    actor = {"session_id": sid, "goal_id": "g-bk", "agent_id": "worker-bk", "workspace_path": str(project)}
    session_row = {
        "session_id": sid,
        "goal_id": "g-bk",
        "managed_agent_id": "worker-bk",
        "continue_goal": True,
        "continuation_reply_routes": [JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        root = runtime_root / "chat"
        def load_session(self, session_id: str) -> dict[str, Any]: return dict(session_row)
        def queued_turns(self, session_id: str) -> list[Any]: return []
        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any: return None
        def steering_receipt(self, session_id: str, ingress_id: str) -> Any: return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root
        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            row = {"turn_id": "turn-bk-1", "session_id": session_id, "prompt": message, **kwargs}
            submitted.append(row)
            return row, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store
        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}
        def admit(self, req: Any, **kwargs: Any) -> None: return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(steering, "resolve_goal_project_route", lambda **_kw: ({"id": "g-bk", "lark_inbox_config": str(cfg)}, project, str(cfg)))
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    delivered = steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is not None and len(submitted) == 1
    assert "om_backlog_msg_b" in submitted[0]["prompt"]
    assert "om_backlog_msg_a" not in submitted[0]["prompt"]


def test_idle_dispatch_approve_once_selects_only_explicitly_approved_ambient_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`approve_once` dispatches the exact approved ambient message while skipping earlier unapproved chatter."""
    from loopx.extensions.lark import managed_inbox_steering as steering

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")

    chat_id = "oc_oncechat00001"
    events = [
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_once_1",
            "message_id": "om_once_skip0001",
            "create_time": "1734163000000",
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_peer_once0001",
            "content": json.dumps({"text": "Unapproved ambient message"}),
            "mentions": [],
        },
        {
            "schema_version": "lark_event_inbox_event_v0",
            "event_id": "evt_once_2",
            "message_id": "om_once_keep0001",
            "create_time": "1734163001000",
            "chat_id": chat_id,
            "sender_type": "user",
            "sender_id": "ou_peer_once0002",
            "content": json.dumps({"text": "Staging issue requiring approved ambient note"}),
            "mentions": [],
        },
    ]
    _run_collector_events(tmp_path, project, cfg, events)
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    req = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_once_keep0001",
        proposed_intent="Share staging root cause",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=req["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )

    sid = "a" * 32
    actor = {"session_id": sid, "goal_id": "g-once", "agent_id": "worker-once", "workspace_path": str(project)}
    session_row = {
        "session_id": sid,
        "goal_id": "g-once",
        "managed_agent_id": "worker-once",
        "continue_goal": True,
        "continuation_reply_routes": [JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        root = runtime_root / "chat"
        def load_session(self, session_id: str) -> dict[str, Any]: return dict(session_row)
        def queued_turns(self, session_id: str) -> list[Any]: return []
        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any: return None
        def steering_receipt(self, session_id: str, ingress_id: str) -> Any: return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root
        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            row = {"turn_id": "turn-once-1", "session_id": session_id, "prompt": message, **kwargs}
            submitted.append(row)
            return row, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store
        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}
        def admit(self, req: Any, **kwargs: Any) -> None: return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(steering, "resolve_goal_project_route", lambda **_kw: ({"id": "g-once", "lark_inbox_config": str(cfg)}, project, str(cfg)))
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    # Revoke after selection. Even full participation cannot turn unapproved
    # ambient messages into an idle trigger. A malformed string grants nothing.
    granted = store_path.read_text()
    select = steering._mention_candidates
    for revoked in ([], "om_once_keep0001"):
        def revoke_after_selection(*args, **kwargs):
            selected = select(*args, **kwargs)
            assert [item["message_id"] for item in selected] == ["om_once_keep0001"]
            state = json.loads(granted)
            state["chats"][chat_id].update(speak_policy="full_participant", approved_message_ids=revoked)
            store_path.write_text(json.dumps(state))
            return selected

        with monkeypatch.context() as context:
            context.setattr(steering, "_mention_candidates", revoke_after_selection)
            assert steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE) is None
            assert not submitted and store_path.read_text() != granted
        store_path.write_text(granted)
    delivered = steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is not None and len(submitted) == 1
    assert "om_once_keep0001" in submitted[0]["prompt"]
    assert "om_once_skip0001" not in submitted[0]["prompt"]


@pytest.mark.parametrize("context_flag", ["historical_context_only", "worker_co_addressed"])
def test_approved_context_only_joined_message_never_wakes_or_enqueues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, context_flag: str
) -> None:
    """Provenance guards must block historical_context_only and worker_co_addressed even if approved."""
    from loopx.extensions.lark import managed_inbox_steering as steering
    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.joined_chat_speak_policy import (
        is_joined_inbox_message_idle_eligible,
        joined_chat_route_key,
    )

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": []}), encoding="utf-8")
    chat_id = "oc_histctx0001"
    events = [
        {
            "chat_id": chat_id,
            "message_id": "om_ctxonly_0001",
            "sender_id": "ou_member_ctx1",
            "sender_type": "user",
            "content": "Backfilled context message",
            "mentions": [],
            "create_time": "1734000000000",
        },
    ]
    _run_collector_events(tmp_path, project, cfg, events)
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    req = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_ctxonly_0001",
        proposed_intent="Would reply if live",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=req["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )

    # Mark the persisted inbox event with the context-only provenance flag.
    route_key = joined_chat_route_key(chat_id)
    inbox_dir = project / ".loopx" / "inbox" / "joined-chats" / route_key
    inbox_cfg_path = inbox_dir / "inbox-config.json"
    if not inbox_cfg_path.is_file():
        inbox_cfg_path = next(inbox_dir.glob("*config*.json"), inbox_dir / "inbox.json")
    patched_row: dict[str, Any] | None = None
    for candidate in sorted(inbox_dir.rglob("*.json*")):
        if candidate == inbox_cfg_path:
            continue
        raw_text = candidate.read_text(encoding="utf-8")
        if "om_ctxonly_0001" not in raw_text:
            continue
        if candidate.suffix == ".jsonl":
            updated_lines = []
            for line in raw_text.splitlines():
                if not line.strip():
                    continue
                obj = json.loads(line)
                if obj.get("message_id") == "om_ctxonly_0001":
                    obj[context_flag] = True
                    patched_row = obj
                updated_lines.append(json.dumps(obj))
            candidate.write_text("\n".join(updated_lines) + "\n", encoding="utf-8")
        else:
            obj = json.loads(raw_text)
            if isinstance(obj, dict) and obj.get("message_id") == "om_ctxonly_0001":
                obj[context_flag] = True
                patched_row = obj
                candidate.write_text(json.dumps(obj), encoding="utf-8")
    assert patched_row is not None
    row = patched_row

    inbox_cfg = load_lark_event_inbox_config(project=project, config_path=inbox_cfg_path)
    assert is_joined_inbox_message_idle_eligible(inbox_cfg, row) is False
    assert project_routed_lark_event_inbox_urgency(
        project=project, config_path=cfg, allowed_reply_routes=[JOINED_CHAT_WILDCARD_ROUTE],
    )["reply_due"] is False

    sid = "b" * 32
    actor = {"session_id": sid, "goal_id": "g-ctx", "agent_id": "worker-ctx", "workspace_path": str(project)}
    session_row = {
        "session_id": sid,
        "goal_id": "g-ctx",
        "managed_agent_id": "worker-ctx",
        "continue_goal": True,
        "continuation_reply_routes": [JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        root = runtime_root / "chat"
        def load_session(self, session_id: str) -> dict[str, Any]: return dict(session_row)
        def queued_turns(self, session_id: str) -> list[Any]: return []
        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any: return None
        def steering_receipt(self, session_id: str, ingress_id: str) -> Any: return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root
        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            submitted.append({"session_id": session_id, "prompt": message, **kwargs})
            return {"turn_id": "turn-ctx-1"}, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store
        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}
        def admit(self, req: Any, **kwargs: Any) -> None: return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(steering, "resolve_goal_project_route", lambda **_kw: ({"id": "g-ctx", "lark_inbox_config": str(cfg)}, project, str(cfg)))
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    delivered = steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is None
    assert submitted == []


def test_speak_grant_card_omits_approve_once_when_message_id_absent(tmp_path: Path) -> None:
    """Approval cards for proactive requests without a message_id must not offer approve_once."""
    from loopx.extensions.lark.joined_chat_speak_policy import build_speak_grant_approval_card

    store_path = tmp_path / "joined-chat-speak-policy.json"
    no_msg = request_speak_grant(
        store_path,
        chat_id="oc_cardnomsg01",
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        proposed_intent="Share incident summary",
        execute=True,
    )
    card_no_msg = build_speak_grant_approval_card(no_msg["request"])
    md_no_msg = card_no_msg["card"]["body"]["elements"][0]["content"]
    assert "approve_once" not in md_no_msg
    assert "grant_reply_on_mention" in md_no_msg

    with_msg = request_speak_grant(
        store_path,
        chat_id="oc_cardwmsg002",
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_card_msg0001",
        proposed_intent="Reply to thread question",
        execute=True,
    )
    card_with_msg = build_speak_grant_approval_card(with_msg["request"])
    md_with_msg = card_with_msg["card"]["body"]["elements"][0]["content"]
    assert "approve_once" in md_with_msg


def test_queued_prompt_reply_and_ack_previews_resolve_approved_dynamic_message_and_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Queued prompt reply/ack commands must resolve an approved joined message and fail closed on revoke or ambiguity."""
    import io
    import shlex
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.extensions.lark import managed_inbox_steering as steering
    from loopx.extensions.lark.joined_chat_speak_policy import DECISION_SET_READ_ONLY_ALERT

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "g-prompt-route"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Prompt Route Test",
                        "repo": str(project),
                        "status": "active",
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": str(cfg.relative_to(project)),
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    chat_id = "oc_promptdyn0001"
    events = [
        {
            "chat_id": chat_id,
            "message_id": "om_dyn_skip0001",
            "sender_id": "ou_member_p1",
            "sender_type": "user",
            "content": "Earlier ambient chatter",
            "mentions": [],
            "create_time": "1734000001000",
        },
        {
            "chat_id": chat_id,
            "message_id": "om_dyn_keep0002",
            "sender_id": "ou_member_p2",
            "sender_type": "user",
            "content": "Approved ambient question",
            "mentions": [],
            "create_time": "1734000002000",
        },
    ]
    _run_collector_events(tmp_path, project, cfg, events)
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    req = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id="om_dyn_keep0002",
        proposed_intent="Answer approved question",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=req["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )

    sid = "c" * 32
    actor = {"session_id": sid, "goal_id": goal_id, "agent_id": "worker-p", "workspace_path": str(project)}
    session_row = {
        "session_id": sid,
        "goal_id": goal_id,
        "managed_agent_id": "worker-p",
        "continue_goal": True,
        "continuation_reply_routes": [JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        root = runtime_root / "chat"
        def load_session(self, session_id: str) -> dict[str, Any]: return dict(session_row)
        def queued_turns(self, session_id: str) -> list[Any]: return []
        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any: return None
        def steering_receipt(self, session_id: str, ingress_id: str) -> Any: return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root
        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            submitted.append({"prompt": message})
            return {"turn_id": "turn-p-1"}, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store
        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}
        def admit(self, req: Any, **kwargs: Any) -> None: return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: ({"id": goal_id, "lark_inbox_config": str(cfg.relative_to(project))}, project, str(cfg.relative_to(project))),
    )
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg.relative_to(project)))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    delivered = steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is not None and len(submitted) == 1
    prompt_text = submitted[0]["prompt"]

    reply_argv: list[str] | None = None
    ack_argv: list[str] | None = None
    for line in prompt_text.splitlines():
        if "lark-inbox reply " in line:
            idx = line.index("loopx ")
            cmd_str = line[idx:].split("`", 1)[0].strip()
            reply_argv = [tok for tok in shlex.split(cmd_str)[1:] if tok != "--execute"]
        elif "lark-inbox ack " in line:
            idx = line.index("loopx ")
            cmd_str = line[idx:].split("`", 1)[0].strip()
            ack_argv = [tok for tok in shlex.split(cmd_str)[1:] if tok != "--execute"]
    assert reply_argv is not None and ack_argv is not None

    from loopx.cli_commands import lark_inbox as lark_inbox_cli

    monkeypatch.setattr(lark_inbox_cli, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home"))
    (tmp_path / "isolated-home").mkdir()

    def _run_cli(argv: list[str]) -> tuple[int, dict[str, Any]]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = loopx_main(["--format", "json", *argv])
        return code, json.loads(buf.getvalue())

    rc_reply, out_reply = _run_cli(reply_argv)
    assert rc_reply == 0 and out_reply["ok"] is True and out_reply["status"] == "preview_ready", out_reply
    rc_ack, out_ack = _run_cli(ack_argv)
    assert rc_ack == 0 and out_ack["ok"] is True, out_ack

    # Unapproved earlier message in the same observe_only chat must fail closed.
    unapproved_reply_argv = [
        "om_dyn_skip0001" if tok == "om_dyn_keep0002" else tok for tok in reply_argv
    ]
    rc_unapproved, out_unapproved = _run_cli(unapproved_reply_argv)
    assert rc_unapproved == 1 and out_unapproved["ok"] is False

    # Ambiguous match across two authorized chats must fail closed.
    other_chat_id = "oc_promptdyn0002"
    from loopx.extensions.lark.joined_chat_speak_policy import DECISION_GRANT_REPLY_ON_MENTION

    decide_speak_grant(
        store_path,
        chat_id=other_chat_id,
        decision=DECISION_GRANT_REPLY_ON_MENTION,
        actor_id="ou_owner_hot0001",
        execute=True,
    )
    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_dup_second_chat_1",
                "chat_id": other_chat_id,
                "message_id": "om_dyn_keep0002",
                "sender_id": "ou_owner_hot0001",
                "sender_type": "user",
                "content": "@SyntheticBot duplicate message id in second chat",
                "mentions": [{"id": {"open_id": "ou_bot_hot00001"}, "name": "SyntheticBot"}],
                "create_time": "1734000003000",
            }
        ],
    )
    rc_ambig, out_ambig = _run_cli(reply_argv)
    assert rc_ambig == 1 and out_ambig["ok"] is False

    # Revoking authorization on both chats fails closed.
    for cid_to_mute in (chat_id, other_chat_id):
        decide_speak_grant(
            store_path,
            chat_id=cid_to_mute,
            decision=DECISION_SET_READ_ONLY_ALERT,
            actor_id="ou_owner_hot0001",
            execute=True,
        )
    rc_revoked, out_revoked = _run_cli(reply_argv)
    assert rc_revoked == 1 and out_revoked["ok"] is False
    rc_revoked_ack, out_revoked_ack = _run_cli(ack_argv)
    assert rc_revoked_ack == 1 and out_revoked_ack["ok"] is False


def test_queued_prompt_one_shot_reply_execute_allows_subsequent_ack_and_rejects_second_send(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a verified one-shot reply retires the grant, queued prompt ACK must still settle while second send fails."""
    import io
    import shlex
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.cli_commands import lark_inbox as lark_inbox_cli
    from loopx.extensions.lark import inbox_reply, managed_inbox_steering as steering
    from loopx.extensions.lark.event_inbox import is_lark_event_inbox_processed
    from loopx.extensions.lark.joined_chat_speak_policy import (
        DECISION_SET_READ_ONLY_ALERT,
        joined_chat_route_key,
    )

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "g-prompt-ack-after-reply"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Prompt Ack After Reply Test",
                        "repo": str(project),
                        "status": "active",
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": str(cfg.relative_to(project)),
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    chat_id = "oc_ackafter00001"
    msg_id = "om_ackafter_msg1"
    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_ackafter_1",
                "chat_id": chat_id,
                "message_id": msg_id,
                "sender_id": "ou_member_aa1",
                "sender_type": "user",
                "content": "One-shot ambient question",
                "mentions": [],
                "create_time": "1734000011000",
            }
        ],
    )
    store_path = joined_chat_policy_store_path(project, ".loopx/inbox/joined-chats")
    req = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=msg_id,
        proposed_intent="Answer once",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=req["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )

    sid = "d" * 32
    actor = {"session_id": sid, "goal_id": goal_id, "agent_id": "worker-aa", "workspace_path": str(project)}
    session_row = {
        "session_id": sid,
        "goal_id": goal_id,
        "managed_agent_id": "worker-aa",
        "continue_goal": True,
        "continuation_reply_routes": [JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        root = runtime_root / "chat"
        def load_session(self, session_id: str) -> dict[str, Any]: return dict(session_row)
        def queued_turns(self, session_id: str) -> list[Any]: return []
        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any: return None
        def steering_receipt(self, session_id: str, ingress_id: str) -> Any: return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root
        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            submitted.append({"prompt": message})
            return {"turn_id": "turn-aa-1"}, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store
        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}
        def admit(self, req: Any, **kwargs: Any) -> None: return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: ({"id": goal_id, "lark_inbox_config": str(cfg.relative_to(project))}, project, str(cfg.relative_to(project))),
    )
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg.relative_to(project)))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    delivered = steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is not None and len(submitted) == 1
    prompt_text = submitted[0]["prompt"]

    reply_exec_argv: list[str] | None = None
    ack_exec_argv: list[str] | None = None
    for line in prompt_text.splitlines():
        if "lark-inbox reply " in line:
            cmd_str = line[line.index("loopx "):].split("`", 1)[0].strip()
            reply_exec_argv = shlex.split(cmd_str)[1:]
        elif "lark-inbox ack " in line:
            cmd_str = line[line.index("loopx "):].split("`", 1)[0].strip()
            ack_exec_argv = shlex.split(cmd_str)[1:]
    assert reply_exec_argv is not None and ack_exec_argv is not None
    reply_preview_argv = [tok for tok in reply_exec_argv if tok != "--execute"]
    ack_preview_argv = [tok for tok in ack_exec_argv if tok != "--execute"]

    monkeypatch.setattr(lark_inbox_cli, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home-aa"))
    (tmp_path / "isolated-home-aa").mkdir()

    reply_text = reply_preview_argv[reply_preview_argv.index("--text") + 1]
    send_calls = 0
    auth_stdout = json.dumps(
        {
            "ok": True,
            "appId": "cli_testbot002",
            "identities": {"bot": {"available": True, "verified": True, "appName": "SyntheticBot"}},
        }
    )

    def fake_runner(command: list[str], **_kwargs: object) -> dict[str, object]:
        nonlocal send_calls
        if "--dry-run" in command:
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "api": [{"body": {"content": json.dumps({"text": reply_text})}}]}),
                "stderr": "",
            }
        if "+messages-reply" in command or "+messages-send" in command:
            send_calls += 1
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"message_id": "om_sent_aa_001"}}),
                "stderr": "",
            }
        if "+messages-mget" in command or "/open-apis/im/v1/messages/om_sent_aa_001" in " ".join(command):
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "data": {
                            "items": [
                                {
                                    "message_id": "om_sent_aa_001",
                                    "parent_id": msg_id,
                                    "root_id": msg_id,
                                    "chat_id": chat_id,
                                    "body": {"content": json.dumps({"text": reply_text})},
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
                "stdout": json.dumps({"ok": True, "data": {"users": [], "bots": [{"member_id": "ou_bot0000000002", "app_id": "cli_testbot002"}]}}),
                "stderr": "",
            }
        return {"returncode": 0, "stdout": auth_stdout, "stderr": ""}

    from types import SimpleNamespace

    def _fake_subprocess_run(args: list[str], **_kwargs: object) -> SimpleNamespace:
        res = fake_runner(list(args))
        return SimpleNamespace(
            returncode=int(res.get("returncode", 0)),
            stdout=str(res.get("stdout", "")),
            stderr=str(res.get("stderr", "")),
        )

    monkeypatch.setattr(inbox_reply.subprocess, "run", _fake_subprocess_run)
    monkeypatch.setattr(
        inbox_reply,
        "complete_lark_event_inbox_reactions",
        lambda **_kw: {"ok": True},
    )

    def _run_cli(argv: list[str]) -> tuple[int, dict[str, Any]]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = loopx_main(["--format", "json", *argv])
        return code, json.loads(buf.getvalue())

    # 1. Both previews succeed before execution.
    rc_rp, out_rp = _run_cli(reply_preview_argv)
    assert rc_rp == 0 and out_rp["status"] == "preview_ready", out_rp
    rc_ap, out_ap = _run_cli(ack_preview_argv)
    assert rc_ap == 0 and out_ap["ok"] is True, out_ap

    # 2. Execute one-shot reply -> verified, retires speak grant, exactly one send.
    rc_re, out_re = _run_cli(reply_exec_argv)
    assert rc_re == 0 and out_re["status"] == "sent_verified" and out_re["reply_verified"] is True, out_re
    assert send_calls == 1

    # 3. Second reply preview & execute are strictly rejected (no second send!).
    rc_rp2, out_rp2 = _run_cli(reply_preview_argv)
    assert rc_rp2 == 1 and out_rp2["ok"] is False
    rc_re2, out_re2 = _run_cli(reply_exec_argv)
    assert rc_re2 == 1 and out_re2["ok"] is False
    assert send_calls == 1

    # 4. Queued prompt ACK preview & execute STILL resolve and settle the original inbox message!
    #    Serialize concurrent cross-chat speak-grant requests on the same policy lock during ACK cleanup.
    import threading
    from loopx.extensions.lark import joined_chat_speak_policy as policy_mod

    rc_ap2, out_ap2 = _run_cli(ack_preview_argv)
    assert rc_ap2 == 0 and out_ap2["ok"] is True, out_ap2

    concurrent_chat_id = "oc_ackrace_other1"
    real_save_store = policy_mod._save_store
    ack_paused = threading.Event()
    release_ack = threading.Event()
    paused_flag = {"done": False}

    def _pausing_save_store(path: Path, state: dict[str, Any]) -> None:
        if path == store_path and not paused_flag["done"] and threading.current_thread() is threading.main_thread():
            paused_flag["done"] = True
            ack_paused.set()
            release_ack.wait(timeout=1.5)
        real_save_store(path, state)

    concurrent_result: dict[str, Any] = {}

    def _concurrent_other_chat_request() -> None:
        assert ack_paused.wait(timeout=2.0)
        concurrent_result["res"] = request_speak_grant(
            store_path,
            chat_id=concurrent_chat_id,
            trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
            message_id="om_ackrace_b1",
            proposed_intent="Concurrent proactive request in chat B",
            execute=True,
        )
        release_ack.set()

    monkeypatch.setattr(policy_mod, "_save_store", _pausing_save_store)
    other_thread = threading.Thread(target=_concurrent_other_chat_request, daemon=True)
    other_thread.start()
    try:
        rc_ae, out_ae = _run_cli(ack_exec_argv)
    finally:
        release_ack.set()
        other_thread.join(timeout=5.0)
        monkeypatch.setattr(policy_mod, "_save_store", real_save_store)
    assert not other_thread.is_alive()
    assert rc_ae == 0 and out_ae["ok"] is True, out_ae
    assert send_calls == 1

    dyn_cfg_path = project / ".loopx/inbox/joined-chats" / joined_chat_route_key(chat_id) / "inbox.json"
    assert is_lark_event_inbox_processed(project=project, config_path=dyn_cfg_path, message_id=msg_id) is True

    # Concurrent chat B request survived ACK cleanup and remains approvable!
    other_req_id = concurrent_result["res"]["request"]["request_id"]
    status_after_ack = inspect_joined_chat_speak_status(store_path)
    assert other_req_id in {row["request_id"] for row in status_after_ack["pending_requests"]}
    approved_other = decide_speak_grant(
        store_path,
        request_id=other_req_id,
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )
    assert approved_other["ok"] is True

    # 5. Once ACK executes, the temporary ACK binding is cleared; re-ACKing an already-settled
    # observed joined-chat message is idempotent (0 new ACKs) while outbound reply remains blocked.
    store_after_ack = json.loads(store_path.read_text(encoding="utf-8"))
    assert store_after_ack["chats"][chat_id].get("ack_pending_message_ids", []) == []
    rc_ae_after, out_ae_after = _run_cli(ack_preview_argv)
    assert rc_ae_after == 0 and out_ae_after["ok"] is True
    assert out_ae_after["new_count"] == 0 and out_ae_after["already_acknowledged_count"] == 1

    # 6. Revoking a chat to read_only_alert blocks any further outbound reply while allowing silent ACK settlement.
    msg_id_2 = "om_ackafter_msg2"
    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_ackafter_2",
                "chat_id": chat_id,
                "message_id": msg_id_2,
                "sender_id": "ou_member_aa2",
                "sender_type": "user",
                "content": "Second one-shot ambient question",
                "mentions": [],
                "create_time": "1734000012000",
            }
        ],
    )
    req2 = request_speak_grant(
        store_path,
        chat_id=chat_id,
        trigger_kind=TRIGGER_PROACTIVE_AMBIENT,
        message_id=msg_id_2,
        proposed_intent="Answer second",
        execute=True,
    )
    decide_speak_grant(
        store_path,
        request_id=req2["request"]["request_id"],
        decision=DECISION_APPROVE_ONCE,
        actor_id="ou_owner_hot0001",
        execute=True,
    )
    reply2_argv = [msg_id_2 if tok == msg_id else tok for tok in reply_exec_argv]
    ack2_argv = [msg_id_2 if tok == msg_id else tok for tok in ack_exec_argv]
    msg_id = msg_id_2
    rc_re3, out_re3 = _run_cli(reply2_argv)
    assert rc_re3 == 0 and out_re3["status"] == "sent_verified", out_re3
    decide_speak_grant(
        store_path,
        chat_id=chat_id,
        decision=DECISION_SET_READ_ONLY_ALERT,
        actor_id="ou_owner_hot0001",
        execute=True,
    )
    rc_revoked_reply2, out_revoked_reply2 = _run_cli(reply2_argv)
    assert rc_revoked_reply2 == 1 and out_revoked_reply2["ok"] is False
    rc_revoked_ack2, out_revoked_ack2 = _run_cli(ack2_argv)
    assert rc_revoked_ack2 == 0 and out_revoked_ack2["ok"] is True
    assert is_lark_event_inbox_processed(project=project, config_path=dyn_cfg_path, message_id=msg_id_2) is True


def test_owner_mention_fast_track_after_member_mention_produces_zero_stale_speak_cards_after_reply_and_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Member @Bot followed by Owner @Bot must settle the mention request so speak-cards emits 0 stale cards."""
    import io
    import shlex
    from contextlib import redirect_stdout
    from types import SimpleNamespace
    from loopx.cli_runtime import main as loopx_main
    from loopx.cli_commands import lark_inbox as lark_inbox_cli
    from loopx.extensions.lark import inbox_reply, managed_inbox_steering as steering
    from loopx.extensions.lark.event_inbox import is_lark_event_inbox_processed
    from loopx.extensions.lark.joined_chat_speak_policy import joined_chat_route_key

    project = _init_project(tmp_path)
    cfg = _write_collector(project)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "g-owner-ft-cards"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "name": "Owner Fast Track Speak Cards Test",
                        "repo": str(project),
                        "status": "active",
                        "control_plane": {
                            "lark_event_inbox": {
                                "enabled": True,
                                "config_path": str(cfg.relative_to(project)),
                            },
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    chat_id = "oc_ftcards000001"
    member_msg_id = "om_ftcard_mem001"
    owner_msg_id = "om_ftcard_own002"
    bot_mention = [{"id": {"open_id": "ou_bot0000000002"}, "name": "SyntheticBot"}]
    _run_collector_events(
        tmp_path,
        project,
        cfg,
        [
            {
                "event_id": "evt_ftc_1",
                "chat_id": chat_id,
                "message_id": member_msg_id,
                "sender_id": "ou_member_ftc001",
                "sender_type": "user",
                "content": "@SyntheticBot please check status",
                "mentions": bot_mention,
                "create_time": "1734000031000",
            },
            {
                "event_id": "evt_ftc_2",
                "chat_id": chat_id,
                "message_id": owner_msg_id,
                "sender_id": "ou_owner_hot0001",
                "sender_type": "user",
                "content": "@SyntheticBot go ahead in this group",
                "mentions": bot_mention,
                "create_time": "1734000032000",
            },
        ],
    )

    sid = "e" * 32
    actor = {"session_id": sid, "goal_id": goal_id, "agent_id": "worker-ftc", "workspace_path": str(project)}
    session_row = {
        "session_id": sid,
        "goal_id": goal_id,
        "managed_agent_id": "worker-ftc",
        "continue_goal": True,
        "continuation_reply_routes": [JOINED_CHAT_WILDCARD_ROUTE],
        "active_turn_id": None,
    }
    submitted: list[dict[str, Any]] = []

    class _StubStore:
        root = runtime_root / "chat"
        def load_session(self, session_id: str) -> dict[str, Any]: return dict(session_row)
        def queued_turns(self, session_id: str) -> list[Any]: return []
        def turn_for_client(self, session_id: str, client_turn_id: str) -> Any: return None
        def steering_receipt(self, session_id: str, ingress_id: str) -> Any: return None

    class _StubController:
        def __init__(self) -> None:
            self.store = _StubStore()
            self.coordination_runtime_root = runtime_root
        def enqueue_turn(self, *, session_id: str, message: str, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            submitted.append({"prompt": message})
            return {"turn_id": "turn-ftc-1"}, True

    class _StubService:
        def __init__(self) -> None:
            self.controller = _StubController()
            self.store = self.controller.store
        def _request(self, session_id: str, agent_id: str, op: str) -> dict[str, Any]:
            return {"session_id": session_id, "agent_id": agent_id, "op": op}
        def admit(self, req: Any, **kwargs: Any) -> None: return None

    monkeypatch.setattr(steering, "native_goal_source", lambda _c, _g: (registry_path, runtime_root))
    monkeypatch.setattr(
        steering,
        "resolve_goal_project_route",
        lambda **_kw: ({"id": goal_id, "lark_inbox_config": str(cfg.relative_to(project))}, project, str(cfg.relative_to(project))),
    )
    monkeypatch.setattr(steering, "goal_inbox_config", lambda _g, agent_id=None: str(cfg.relative_to(project)))
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setattr(steering, "emit_received_feedback", lambda **_kw: {"ok": True})
    monkeypatch.setattr(steering, "emit_processing_feedback", lambda **_kw: {"ok": True})

    delivered = steering.deliver_idle_mention(_StubService(), actor, JOINED_CHAT_WILDCARD_ROUTE)
    assert delivered is not None and len(submitted) == 1
    prompt_text = submitted[0]["prompt"]

    reply_exec_argv: list[str] | None = None
    ack_exec_argv: list[str] | None = None
    for line in prompt_text.splitlines():
        if "lark-inbox reply " in line:
            cmd_str = line[line.index("loopx "):].split("`", 1)[0].strip()
            reply_exec_argv = shlex.split(cmd_str)[1:]
        elif "lark-inbox ack " in line:
            cmd_str = line[line.index("loopx "):].split("`", 1)[0].strip()
            ack_exec_argv = shlex.split(cmd_str)[1:]
    assert reply_exec_argv is not None and ack_exec_argv is not None
    reply_text = reply_exec_argv[reply_exec_argv.index("--text") + 1]

    monkeypatch.setattr(lark_inbox_cli, "resolve_extension_activation", lambda *_a, **_kw: {"enabled": True})
    monkeypatch.setenv("HOME", str(tmp_path / "isolated-home-ftc"))
    (tmp_path / "isolated-home-ftc").mkdir()

    send_calls = 0
    auth_stdout = json.dumps(
        {
            "ok": True,
            "appId": "cli_testbot002",
            "identities": {"bot": {"available": True, "verified": True, "appName": "SyntheticBot"}},
        }
    )

    def fake_subprocess_run(args: list[str], **_kwargs: object) -> SimpleNamespace:
        nonlocal send_calls
        cmd = list(args)
        if "--dry-run" in cmd:
            out = json.dumps({"ok": True, "api": [{"body": {"content": json.dumps({"text": reply_text})}}]})
        elif "+messages-reply" in cmd or "+messages-send" in cmd:
            send_calls += 1
            out = json.dumps({"ok": True, "data": {"message_id": "om_sent_ftc_001"}})
        elif "+messages-mget" in cmd or "/open-apis/im/v1/messages/om_sent_ftc_001" in " ".join(cmd):
            out = json.dumps(
                {
                    "ok": True,
                    "data": {
                        "items": [
                            {
                                "message_id": "om_sent_ftc_001",
                                "parent_id": member_msg_id,
                                "root_id": member_msg_id,
                                "chat_id": chat_id,
                                "body": {"content": json.dumps({"text": reply_text})},
                                "mentions": [],
                            }
                        ]
                    },
                }
            )
        elif "+chat-members-list" in cmd:
            out = json.dumps({"ok": True, "data": {"users": [], "bots": [{"member_id": "ou_bot0000000002", "app_id": "cli_testbot002"}]}})
        else:
            out = auth_stdout
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    monkeypatch.setattr(inbox_reply.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(inbox_reply, "complete_lark_event_inbox_reactions", lambda **_kw: {"ok": True})

    def _run_cli(argv: list[str]) -> tuple[int, dict[str, Any]]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = loopx_main(["--format", "json", *argv])
        return code, json.loads(buf.getvalue())

    rc_re, out_re = _run_cli(reply_exec_argv)
    assert rc_re == 0 and out_re["status"] == "sent_verified" and out_re["reply_verified"] is True, out_re
    assert send_calls == 1
    rc_ae, out_ae = _run_cli(ack_exec_argv)
    assert rc_ae == 0 and out_ae["ok"] is True, out_ae

    dyn_cfg_path = project / ".loopx/inbox/joined-chats" / joined_chat_route_key(chat_id) / "inbox.json"
    assert is_lark_event_inbox_processed(project=project, config_path=dyn_cfg_path, message_id=member_msg_id) is True

    rc_cards, out_cards = _run_cli(
        [
            "lark-inbox",
            "speak-cards",
            "--project",
            str(project),
            "--config",
            str(cfg.relative_to(project)),
            "--only-unnotified",
        ]
    )
    assert rc_cards == 0 and out_cards["ok"] is True, out_cards
    assert out_cards["card_count"] == 0, out_cards
    assert out_cards["cards"] == [], out_cards
