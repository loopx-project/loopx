import json
from pathlib import Path
from unittest.mock import Mock

from loopx.cli_commands import lark_inbox as lark_inbox_cli
from loopx.control_plane.capability_hooks import dispatch_turn_start_hooks
from loopx.extensions.lark import managed_inbox_steering as steering
from loopx.extensions.lark.event_inbox import ingest_lark_event_inbox
from loopx.extensions.lark.routed_inbox import project_routed_lark_event_inbox_urgency


def _write_dual_route_collector(project: Path) -> tuple[Path, Path, Path]:
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    inbox_a = cfg_dir / "inbox-a.json"
    inbox_b = cfg_dir / "inbox-b.json"
    for path, route_key, chat_id in (
        (inbox_a, "group_a", "oc_group_a"),
        (inbox_b, "group_b", "oc_group_b"),
    ):
        path.write_text(
            json.dumps(
                {
                    "schema_version": "lark_event_inbox_config_v0",
                    "enabled": True,
                    "route_key": route_key,
                    "inbox_dir": f".loopx/inbox/{route_key}",
                    "capture_scope": "configured_chat_all",
                    "reply": {
                        "enabled": True,
                        "sender_profile": "context-bot",
                        "sender_identity": "bot",
                        "bot_display_name": "Context Bot",
                        "bot_app_id": "cli_test",
                        "chat_id": chat_id,
                        "placement_policy": "source_context",
                    },
                    "material_review": {"enabled": True, "drain_limit": 3},
                }
            ),
            encoding="utf-8",
        )
    collector = cfg_dir / "collector.json"
    collector.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_collector_config_v1",
                "enabled": True,
                "service_name": "loopx-test-collector",
                "event_key": "im.message.receive_v1",
                "identity": "bot",
                "supervisor": "systemd",
                "consume_timeout": "30m",
                "lark_cli_bin": "lark-cli",
                "routes": [
                    {
                        "route_key": "group_a",
                        "chat_id": "oc_group_a",
                        "event_inbox_config": ".loopx/config/inbox-a.json",
                    },
                    {
                        "route_key": "group_b",
                        "chat_id": "oc_group_b",
                        "event_inbox_config": ".loopx/config/inbox-b.json",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    return collector, inbox_a, inbox_b


def test_routed_urgency_scopes_reply_routes_and_defers_material_review(tmp_path: Path):
    collector, inbox_a, inbox_b = _write_dual_route_collector(tmp_path)
    ingest_lark_event_inbox(
        project=tmp_path,
        config_path=inbox_b,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_b_mention",
                "message_id": "om_b_mention",
                "route_key": "group_b",
                "content": "@Context Bot status in group B?",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        execute=True,
    )
    ingest_lark_event_inbox(
        project=tmp_path,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_a_note",
                "message_id": "om_a_note",
                "route_key": "group_a",
                "content": "Ordinary non-at update in group A.",
            }
        ],
        execute=True,
    )

    # Default (non-managed) projection keeps full-route urgency unchanged.
    default_urgency = project_routed_lark_event_inbox_urgency(
        project=tmp_path, config_path=collector
    )
    assert default_urgency["reply_due"] is True
    assert default_urgency["material_review_due"] is True
    assert default_urgency["pending_count"] == 2

    # Scoped to group_a with material review deferred: group_b @ does not trigger reply_due.
    scoped_a = project_routed_lark_event_inbox_urgency(
        project=tmp_path,
        config_path=collector,
        allowed_reply_routes=("group_a",),
        defer_material_review_preemption=True,
    )
    assert scoped_a["reply_due"] is False
    assert scoped_a["material_review_due"] is False
    assert scoped_a["pending_count"] == 2
    assert scoped_a["material_review_count"] >= 1

    # Scoped to group_b sees group_b's reply_due; empty allowed_reply_routes suppresses all.
    scoped_b = project_routed_lark_event_inbox_urgency(
        project=tmp_path,
        config_path=collector,
        allowed_reply_routes=("group_b",),
        defer_material_review_preemption=True,
    )
    assert scoped_b["reply_due"] is True
    assert scoped_b["material_review_due"] is False

    scoped_none = project_routed_lark_event_inbox_urgency(
        project=tmp_path,
        config_path=collector,
        allowed_reply_routes=(),
        defer_material_review_preemption=True,
    )
    assert scoped_none["reply_due"] is False
    assert scoped_none["material_review_due"] is False


def test_turn_start_hook_observes_local_pending_messages_when_sync_disabled(
    tmp_path: Path, monkeypatch
):
    collector, inbox_a, _ = _write_dual_route_collector(tmp_path)
    monkeypatch.setattr(
        lark_inbox_cli,
        "_resolve_lark_activation",
        lambda *_args, **_kwargs: {"ok": True},
    )
    hook = lark_inbox_cli.build_lark_turn_start_inbox_hook(
        project=tmp_path,
        config_path=collector,
        runtime_root_arg=None,
        required_read_command="loopx lark-inbox drain --goal-id demo",
    )

    # Empty inbox stays not_applicable with no required_reads.
    empty_dispatch = dispatch_turn_start_hooks([hook])
    assert empty_dispatch["results"][0]["status"] == "not_applicable"
    assert empty_dispatch["results"][0]["agent_read_required"] is False
    assert empty_dispatch["required_reads"] == []

    # Ordinary non-@ message written by realtime collector/ingest surfaces in Turn inbox hook.
    ingest_lark_event_inbox(
        project=tmp_path,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_ordinary",
                "message_id": "om_ordinary",
                "route_key": "group_a",
                "content": "FYI team deployed staging.",
            }
        ],
        execute=True,
    )
    observed_dispatch = dispatch_turn_start_hooks([hook])
    result = observed_dispatch["results"][0]
    assert result["status"] == "observed"
    assert result["observation_count"] == 1
    assert result["agent_read_required"] is True
    assert result["external_reads_performed"] is False
    assert result["local_private_state_mutated"] is False
    assert len(observed_dispatch["required_reads"]) == 1
    assert observed_dispatch["required_reads"][0]["kind"] == "operator_inbox"
    assert "lark-inbox drain" in observed_dispatch["required_reads"][0]["command"]


def test_deliver_idle_mention_converts_bound_mention_and_skips_already_steered(
    tmp_path: Path, monkeypatch
):
    collector, inbox_a, inbox_b = _write_dual_route_collector(tmp_path)
    ingest_lark_event_inbox(
        project=tmp_path,
        config_path=inbox_b,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_b",
                "message_id": "om_b",
                "route_key": "group_b",
                "content": "@Context Bot foreign group",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        execute=True,
    )
    ingest_lark_event_inbox(
        project=tmp_path,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_a_plain",
                "message_id": "om_a_plain",
                "route_key": "group_a",
                "content": "Ordinary non-at message",
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_a_steered",
                "message_id": "om_a_steered",
                "route_key": "group_a",
                "content": "@Context Bot already steered",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": "evt_a_fresh",
                "message_id": "om_a_fresh",
                "route_key": "group_a",
                "content": "@Context Bot please summarize release status",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            },
        ],
        execute=True,
    )

    actor = {
        "goal_id": "demo",
        "agent_id": "worker",
        "session_id": "sid_1",
        "workspace_path": str(tmp_path),
    }
    service = Mock()
    service.store.load_session.return_value = {
        "session_id": "sid_1",
        "goal_id": "demo",
        "managed_agent_id": "worker",
        "continue_goal": True,
        "continuation_reply_route": "group_a",
        "active_turn_id": None,
    }
    service.store.queued_turns.return_value = []
    steered_ingress = steering._mention_ingress_id("group_a", "om_a_steered")
    service.store.turn_for_client.return_value = None
    service.store.steering_receipt.side_effect = (
        lambda sid, iid: {"status": "delivered"} if iid == steered_ingress else None
    )
    service.controller.enqueue_turn.return_value = (
        {"turn_id": "t_idle", "origin": "lark"},
        True,
    )
    monkeypatch.setattr(
        steering,
        "_resolve_route_inbox",
        lambda _svc, _act, route: (
            tmp_path / "registry.json",
            tmp_path / "runtime",
            {"control_plane": {}},
            tmp_path,
            inbox_a if route == "group_a" else inbox_b,
        ),
    )
    monkeypatch.setattr(steering, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    delivered = steering.deliver_idle_mention(service, actor, "group_a")
    assert delivered == {"turn_id": "t_idle", "origin": "lark"}
    kwargs = service.controller.enqueue_turn.call_args.kwargs
    assert kwargs["session_id"] == "sid_1"
    assert kwargs["origin"] == "lark"
    assert kwargs["client_turn_id"] == steering._mention_ingress_id("group_a", "om_a_fresh")
    assert "om_a_fresh" in kwargs["message"]
    assert "please summarize release status" in kwargs["message"]
    assert "lark-inbox reply" in kwargs["message"]
    assert "lark-inbox ack" in kwargs["message"]
