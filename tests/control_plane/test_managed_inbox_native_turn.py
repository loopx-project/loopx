"""Native managed `loopx turn` continuation, thin `@ -> steering`, and Turn inbox hooks."""

import json
import subprocess
import sys
import time

import pytest

from test_explore_source_runtime_route import _activate_lark
from test_original_task_entry import (
    cart_host as cart_host,
    create_cart,
    environment as environment,
)
from tests.extensions.test_operator_inbox_material_review import _config
from loopx.capabilities.native_chat.managed_goal_continuation import (
    advance_idle_session,
)
from loopx.capabilities.native_chat.steward_commands import native_command
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.capabilities.native_chat.steward_monitor_pump import (
    pump_managed_session_monitors,
)
from loopx.extensions.lark.event_inbox import (
    acknowledge_lark_event_inbox,
    ingest_lark_event_inbox,
    inspect_lark_event_inbox,
)
from loopx.extensions.lark.managed_inbox_steering import deliver_idle_mention


def configure_inbox(controller, runtime, project, goal_id, config_path=None):
    for root in {runtime.resolve(), controller.coordination_runtime_root.resolve()}:
        _activate_lark(root)
    config = config_path if config_path is not None else _config(project)
    prefix = [
        sys.executable,
        "-m",
        "loopx.entrypoint",
        "--registry",
        str(controller.registry_path),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
    ]
    subprocess.run(
        [
            *prefix,
            "configure-goal",
            "--goal-id",
            goal_id,
            "--lark-event-inbox-config",
            str(config.relative_to(project)),
            "--execute",
        ],
        capture_output=True,
        check=True,
    )
    return config


def configure_dual_group_collector(controller, runtime, project, goal_id):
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
    configure_inbox(controller, runtime, project, goal_id, config_path=collector)
    return collector, inbox_a, inbox_b


@pytest.mark.parametrize(
    ("storage_provider", "reply_route"),
    [
        ("file", "group_a"),
        ("file", None),
        ("sqlite", "group_a"),
        ("sqlite", None),
    ],
    ids=["file_enrolled_a", "file_no_route", "sqlite_enrolled_a", "sqlite_no_route"],
)
def test_dual_group_collector_does_not_preempt_enrolled_employee_goal_work(
    environment, cart_host, storage_provider, reply_route
):
    """Unanswered messages in foreign group B never starve group A employee's Goal Todos."""
    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, capture, project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    original = controller.store.load_session(sid)
    settings = {"agent_id": "codex", "continue_goal": True}
    if reply_route is not None:
        settings["reply_route"] = reply_route
    status, saved = request(f"/api/chat/sessions/{sid}/native-turn", settings)
    assert status == 200, saved

    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    _, _, inbox_b = configure_dual_group_collector(
        controller, runtime, project, actor["goal_id"]
    )
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_b,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_foreign_b",
                    "message_id": "om_foreign_b",
                    "route_key": "group_b",
                    "content": "@Context Bot answer in foreign group B",
                    "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
                }
            ],
            execute=True,
        )["accepted_count"]
        == 1
    )

    # Unscoped non-managed quota should-run preserves full-route reply_due parity.
    unscoped = native_command(
        controller,
        [
            "quota",
            "should-run",
            "--goal-id",
            actor["goal_id"],
            "--agent-id",
            "codex",
            "--dry-run",
            "--context-delivery",
            "off",
        ],
    )
    assert unscoped["effective_action"] == "lark_inbox_reply_due"

    # Enrolled employee advances its original Goal Todo via managed loopx turn.
    (project / "execute-native").write_text("goal-work")
    offset = capture.stat().st_size
    turn = advance_idle_session(employee, actor)
    assert turn is not None
    assert turn["origin"] == "native_loopx" and turn["loopx_execution"] is True
    assert turn["loopx_request"]["todo_id"] == ids["todo_ids"][0]
    finished = controller.wait_for_turn(
        session_id=sid, turn_id=turn["turn_id"], timeout_sec=20
    )
    assert finished["status"] == "completed", finished.get("error")

    # Reused the original session thread and left group B's message untouched.
    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    assert not any(call.get("method") == "thread/start" for call in calls)
    assert (
        controller.store.load_session(sid)["upstream_thread_id"]
        == original["upstream_thread_id"]
    )
    pending_b = inspect_lark_event_inbox(project=project, config_path=inbox_b, limit=10)["items"]
    assert [row["message_id"] for row in pending_b] == ["om_foreign_b"]


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_idle_enrolled_mention_runs_same_steering_message_on_original_session(
    environment, cart_host, storage_provider
):
    """Idle @mention on bound route runs on the original session via native enqueue + dedup."""
    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, capture, project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    original = controller.store.load_session(sid)
    assert (
        request(
            f"/api/chat/sessions/{sid}/native-turn",
            {"agent_id": "codex", "continue_goal": True, "reply_route": "group_a"},
        )[0]
        == 200
    )
    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    _, inbox_a, inbox_b = configure_dual_group_collector(
        controller, runtime, project, actor["goal_id"]
    )
    event_a = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "evt_a_idle",
        "message_id": "om_a_idle",
        "route_key": "group_a",
        "content": "@Context Bot what was verified?",
        "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
    }
    event_b = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "evt_b_foreign",
        "message_id": "om_b_foreign",
        "route_key": "group_b",
        "content": "@Context Bot foreign group question",
        "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
    }
    assert ingest_lark_event_inbox(project=project, config_path=inbox_a, events=[event_a], execute=True)["accepted_count"] == 1
    assert ingest_lark_event_inbox(project=project, config_path=inbox_b, events=[event_b], execute=True)["accepted_count"] == 1

    offset = capture.stat().st_size
    turn = advance_idle_session(employee, actor)
    assert turn is not None
    assert turn["origin"] == "lark" and not turn.get("loopx_execution")
    finished = controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=20)
    assert finished["status"] == "completed", finished.get("error")

    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    starts = [call["params"] for call in calls if call.get("method") == "turn/start"]
    assert len(starts) == 1
    assert not any(call.get("method") == "thread/start" for call in calls)
    assert controller.store.load_session(sid)["upstream_thread_id"] == original["upstream_thread_id"]
    payload_text = json.dumps(starts[0])
    assert "om_a_idle" in payload_text
    assert "what was verified?" in payload_text
    assert "lark-inbox reply" in payload_text
    assert "om_b_foreign" not in payload_text

    # Re-ingest is deduplicated; second idle wake does not duplicate the mention turn
    # and falls back to normal Goal work instead of deadlocking.
    replay = ingest_lark_event_inbox(project=project, config_path=inbox_a, events=[event_a], execute=True)
    assert replay["duplicate_count"] == 1 and replay["accepted_count"] == 0
    assert deliver_idle_mention(employee, actor, "group_a") is None
    (project / "execute-native").write_text("after-mention")
    next_turn = advance_idle_session(employee, actor)
    assert next_turn is not None
    assert next_turn["origin"] == "native_loopx" and next_turn["loopx_execution"] is True
    finished_next = controller.wait_for_turn(session_id=sid, turn_id=next_turn["turn_id"], timeout_sec=20)
    assert finished_next["status"] == "completed", finished_next.get("error")


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_ordinary_non_at_group_message_flows_through_native_turn_inbox_hook(
    environment, cart_host, storage_provider
):
    """Ordinary non-@ messages never steer or preempt normal_run; they enter via turn_start hook."""
    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, capture, project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    assert (
        request(
            f"/api/chat/sessions/{sid}/native-turn",
            {"agent_id": "codex", "continue_goal": True, "reply_route": "updates"},
        )[0]
        == 200
    )
    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    config = configure_inbox(controller, runtime, project, actor["goal_id"])
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=config,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_plain_note",
                    "message_id": "om_plain_note",
                    "route_key": "updates",
                    "content": "Heads up: staging tests finished.",
                },
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_attachment",
                    "message_id": "om_attachment",
                    "route_key": "updates",
                    "content": "",
                    "attachment_count": 1,
                },
            ],
            execute=True,
        )["accepted_count"]
        == 2
    )

    # Non-managed quota should-run preserves operator_inbox_material_review_due parity.
    unscoped = native_command(
        controller,
        [
            "quota",
            "should-run",
            "--goal-id",
            actor["goal_id"],
            "--agent-id",
            "codex",
            "--dry-run",
            "--context-delivery",
            "off",
        ],
    )
    assert unscoped["effective_action"] == "operator_inbox_material_review_due"

    # Managed continuation runs normal_run natively and surfaces pending messages via turn_start hook.
    (project / "execute-native").write_text("with-inbox-hook")
    offset = capture.stat().st_size
    turn = advance_idle_session(employee, actor)
    assert turn is not None
    assert turn["origin"] == "native_loopx" and turn["loopx_execution"] is True
    assert turn["loopx_request"]["todo_id"] == ids["todo_ids"][0]
    finished = controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=20)
    assert finished["status"] == "completed", finished.get("error")

    authority = json.loads((runtime / "native-authority.json").read_text(encoding="utf-8"))
    task_context = authority.get("_model_input", {}).get("task_context") or {}
    reads = (
        task_context.get("interaction_contract", {})
        .get("agent_channel", {})
        .get("required_reads")
        or authority.get("required_reads")
        or []
    )
    lark_reads = [
        row
        for row in reads
        if row.get("kind") == "operator_inbox"
        and row.get("hook_id") == "lark.turn_start_inbox_sync"
        and "lark-inbox drain" in str(row.get("command") or "")
    ]
    assert len(lark_reads) == 1
    hook_dispatch = task_context.get("turn_start_capability_hook_dispatch") or {}
    assert hook_dispatch.get("failures") == []
    lark_hook_results = [
        row
        for row in hook_dispatch.get("results") or []
        if row.get("hook_id") == "lark.turn_start_inbox_sync"
    ]
    assert len(lark_hook_results) == 1
    assert lark_hook_results[0]["status"] == "observed"
    assert lark_hook_results[0]["observation_count"] == 2
    assert lark_hook_results[0]["agent_read_required"] is True
    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    assert not any(call.get("method") == "turn/steer" for call in calls)


def _settle_replan_before_inbox_recovery(employee, actor, controller, monkeypatch):
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_goal_continuation
    from loopx.control_plane.runtime.time import parse_timestamp

    # Exercise Inbox retries inside the initial quiet interval even on a slow
    # machine. The material review cooldown has its own clock in these tests.
    initial = advance_idle_session(employee, actor)
    if initial is not None:
        result = controller.wait_for_turn(
            session_id=actor["session_id"], turn_id=initial["turn_id"], timeout_sec=20,
        )
        ended = parse_timestamp(result["completed_at"])
        now_ns = int(ended.timestamp() * 1_000_000_000)
        monkeypatch.setattr(managed_goal_continuation, "time", SimpleNamespace(time_ns=lambda: now_ns))
    assert advance_idle_session(employee, actor) is None


def _idle_with_material(environment, cart_host, storage_provider, monkeypatch):
    configure, *_ = environment
    configure(storage_provider)
    _actions, request, controller, _capture, project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    assert (
        request(
            f"/api/chat/sessions/{sid}/native-turn",
            {"agent_id": "codex", "continue_goal": True, "reply_route": "updates"},
        )[0]
        == 200
    )

    # Complete all open advancement Todos so the managed employee becomes idle.
    for todo_id in ids["todo_ids"]:
        native_command(
            controller,
            [
                "todo",
                "complete",
                "--goal-id",
                "cart-repair",
                "--todo-id",
                todo_id,
                "--agent-id",
                "codex",
                "--recover-execution",
                "--no-follow-up",
                "--note",
                "fixture idle",
                "--evidence",
                "fixture completed",
                "--execute",
            ],
        )

    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    config = configure_inbox(controller, runtime, project, actor["goal_id"])
    # Drain any initial replan turn triggered by closing the last Todo so the employee is truly idle.
    _settle_replan_before_inbox_recovery(employee, actor, controller, monkeypatch)

    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=config,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_idle_plain_1",
                    "message_id": "om_idle_plain_1",
                    "route_key": "updates",
                    "content": "Should we schedule the rollout checklist before Friday?",
                }
            ],
            execute=True,
        )["accepted_count"]
        == 1
    )

    return employee, actor, controller, project, config


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
@pytest.mark.parametrize("change", ["prefix", "new_page", "unreadable"])
def test_material_review_needs_the_exact_automatic_page(
    environment, cart_host, storage_provider, monkeypatch, change,
):
    from loopx.extensions.lark.event_inbox import inspect_lark_event_inbox

    employee, actor, controller, project, config = _idle_with_material(
        environment, cart_host, storage_provider, monkeypatch,
    )
    sid = actor["session_id"]
    prompts = []

    def record(*args, **kwargs):
        prompts.append(kwargs)
        return {"message": json.dumps({"result_kind": "wait", "next_action": "No action."})}

    monkeypatch.setattr(controller.adapters[sid], "start_turn", record)
    if change == "prefix":
        turn, created = employee.submit(sid, agent_id="codex", operation_id="material-review.decoy")
        assert created
    elif change == "unreadable":
        from loopx.cli_commands import lark_inbox

        def unreadable(**kwargs):
            raise OSError("receipt store unavailable")

        monkeypatch.setattr(lark_inbox, "material_review_page_existing_receipts", unreadable)
        turn = advance_idle_session(employee, actor)
        assert turn is not None
    else:
        submit = employee.submit

        def change_page(*args, **kwargs):
            # The first item remains pending, but the batch grew after the idle observation.
            assert ingest_lark_event_inbox(project=project, config_path=config, events=[{
                "schema_version": "lark_event_inbox_event_v0", "event_id": "evt_next",
                "message_id": "om_next", "route_key": "updates", "content": "Another question.",
            }], execute=True)["accepted_count"] == 1
            return submit(*args, **kwargs)

        monkeypatch.setattr(employee, "submit", change_page)
        turn = advance_idle_session(employee, actor)
        assert turn is not None
    finished = controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=20)
    assert finished["status"] == "completed", finished.get("error")
    native = finished["response"]["native_loopx"]
    assert len(prompts) == 0
    assert native["effects"]["quota_spent"] is False
    assert native["effects"]["state_written"] is False
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == (
        2 if change == "new_page" else 1
    )


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_idle_managed_employee_runs_native_material_review_work_lane_and_deduplicates(
    environment, cart_host, storage_provider, monkeypatch
):
    """When idle with no runnable Todo, ordinary group messages wake a native material-review Turn."""
    employee, actor, controller, project, config = _idle_with_material(
        environment, cart_host, storage_provider, monkeypatch,
    )
    sid = actor["session_id"]
    captured_prompts: list[str] = []
    adapter = controller.adapters[sid]
    phase = {"step": "unsettled_with_unacked_reply"}
    reply_writes = {"count": 0}

    from loopx.extensions.lark.event_inbox import (
        acknowledge_lark_event_inbox,
        inspect_lark_event_inbox,
        load_lark_event_inbox_config,
        settle_lark_event_inbox_material_review,
    )
    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt

    def fake_start_turn(prompt, event_sink=None, **_kwargs):
        captured_prompts.append(prompt)
        step = phase["step"]
        if step == "unsettled_with_unacked_reply":
            # Simulate a partial turn: verified reply recorded, but ACK forgotten.
            inbox_cfg = load_lark_event_inbox_config(project=project, config_path=config)
            assert record_verified_reply_receipt(
                inbox_cfg,
                "om_idle_plain_1",
                event_id="evt_idle_plain_1",
                provider_receipt="sha256:" + "a" * 64,
                reply_message_id="om_reply_1",
            )
            reply_writes["count"] += 1
        elif step == "transient_ack_failure":
            # First recovery sees prior verified reply receipt (no duplicate send),
            # but hits a transient local ACK write failure leaving the item un-ACKed.
            assert "Recovery check:" in prompt and "om_idle_plain_1 (reply)" in prompt
        elif step == "recover_ack_only":
            # Recovery sees prior verified reply receipt and ONLY ACKs without re-sending.
            assert "Recovery check:" in prompt and "om_idle_plain_1 (reply)" in prompt
            assert acknowledge_lark_event_inbox(
                project=project,
                config_path=config,
                message_ids=["om_idle_plain_1"],
                execute=True,
            )["ok"]
        elif step == "silent_material_review":
            assert settle_lark_event_inbox_material_review(
                project=project,
                config_path=config,
                message_id="om_idle_plain_2",
                no_follow_up_reason="Reviewed silently; no group reply needed.",
                execute=True,
            )["ok"]
        return {
            "message": json.dumps(
                {
                    "result_kind": "validated_progress",
                    "classification": "operator_inbox_material_review",
                    "summary": "Reviewed ordinary group message and decided autonomously.",
                    "next_action": "Await next group or Goal update.",
                    "delivery_batch_scale": "single_surface",
                    "delivery_outcome": "outcome_progress",
                    "vision_unchanged_reason": "Group triage did not alter Goal path.",
                    "work_evidence": ["Reviewed om_idle_plain_1 via lark-inbox drain"],
                    "validation_evidence": ["Settled autonomous triage decision cleanly"],
                }
            )
        }

    monkeypatch.setattr(adapter, "start_turn", fake_start_turn)

    # 1. Negative case: un-ACKed page MUST NOT commit or spend quota even with validated_progress.
    turn = advance_idle_session(employee, actor)
    assert turn is not None
    assert turn["origin"] == "native_loopx" and turn["loopx_execution"] is True
    assert turn["client_turn_id"].startswith("managed.material-review.")
    assert turn["loopx_request"]["todo_id"] is None
    finished = controller.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=20)
    assert finished["status"] == "completed", finished.get("error")
    native_result = finished["response"]["native_loopx"]
    assert native_result.get("status") == "failed", native_result
    assert native_result.get("result_kind") == "validation_failed"
    assert native_result["validation"]["status"] == "failed", native_result["validation"]
    assert "unsettled" in native_result["validation"]["summary"]
    assert native_result["effects"]["quota_spent"] is False
    assert native_result["effects"]["state_written"] is False
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 1
    assert len(captured_prompts) == 1
    assert "operator_inbox_material_review_due" in captured_prompts[0]
    assert "lark-inbox drain" in captured_prompts[0]
    assert "NOT auto-posted" in captured_prompts[0]

    # 2. Transient recovery failure: first recovery hits an ACK write error without resending;
    # once storage recovers, the next bounded recovery (.recovery.2) reuses the verified reply receipt and ACKs.
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_goal_continuation._past_material_review_recovery_cooldown",
        lambda _turn, *, attempt, now=None: True,
    )
    phase["step"] = "transient_ack_failure"
    recovery_turn_1 = advance_idle_session(employee, actor)
    assert recovery_turn_1 is not None
    assert recovery_turn_1["client_turn_id"] == f"{turn['client_turn_id']}.recovery"
    finished_recovery_1 = controller.wait_for_turn(
        session_id=sid, turn_id=recovery_turn_1["turn_id"], timeout_sec=20
    )
    assert finished_recovery_1["status"] == "completed", finished_recovery_1.get("error")
    recovery_native_1 = finished_recovery_1["response"]["native_loopx"]
    assert recovery_native_1.get("status") == "failed", recovery_native_1
    assert recovery_native_1["effects"]["quota_spent"] is False
    assert recovery_native_1["effects"]["state_written"] is False
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 1
    assert reply_writes["count"] == 1

    phase["step"] = "recover_ack_only"
    recovery_turn_2 = advance_idle_session(employee, actor)
    assert recovery_turn_2 is not None
    assert recovery_turn_2["client_turn_id"] == f"{turn['client_turn_id']}.recovery.2"
    finished_recovery = controller.wait_for_turn(
        session_id=sid, turn_id=recovery_turn_2["turn_id"], timeout_sec=20
    )
    assert finished_recovery["status"] == "completed", finished_recovery.get("error")
    recovery_native = finished_recovery["response"]["native_loopx"]
    assert recovery_native.get("status") == "committed", recovery_native
    assert recovery_native["effects"]["quota_spent"] is True
    assert recovery_native["effects"]["state_written"] is True
    assert recovery_native["receipt"]["lineage"]["work_lane_obligation_id"].startswith("work_lane-")
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 0
    assert reply_writes["count"] == 1

    # Settled inbox stays quiet (drain any replan turn triggered by committed state writeback).
    post_replan = advance_idle_session(employee, actor)
    if post_replan is not None:
        assert post_replan["client_turn_id"].startswith("managed.replan.")
        controller.wait_for_turn(session_id=sid, turn_id=post_replan["turn_id"], timeout_sec=20)
    assert advance_idle_session(employee, actor) is None

    # 3. Positive silent branch: a new ordinary message wakes the idle agent and commits after material-review + ACK.
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=config,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_idle_plain_2",
                    "message_id": "om_idle_plain_2",
                    "route_key": "updates",
                    "content": "Also check whether staging telemetry is enabled.",
                }
            ],
            execute=True,
        )["accepted_count"]
        == 1
    )
    phase["step"] = "silent_material_review"
    second_turn = advance_idle_session(employee, actor)
    assert second_turn is not None
    assert second_turn["client_turn_id"].startswith("managed.material-review.")
    assert second_turn["client_turn_id"] != turn["client_turn_id"]
    finished_second = controller.wait_for_turn(
        session_id=sid, turn_id=second_turn["turn_id"], timeout_sec=20
    )
    assert finished_second["status"] == "completed", finished_second.get("error")
    second_native = finished_second["response"]["native_loopx"]
    assert second_native["status"] == "committed", second_native
    assert second_native["effects"]["quota_spent"] is True
    assert second_native["effects"]["state_written"] is True
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 0


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_production_idle_pump_recovers_second_attempt_and_projects_exhausted_ack_guidance(
    environment, cart_host, storage_provider, monkeypatch
):
    """Real idle monitor pump recovers on .recovery.2 and surfaces readable ACK guidance when exhausted."""
    configure, *_ = environment
    configure(storage_provider)
    _actions, request, controller, _capture, project, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    assert (
        request(
            f"/api/chat/sessions/{sid}/native-turn",
            {"agent_id": "codex", "continue_goal": True, "reply_route": "updates"},
        )[0]
        == 200
    )
    for todo_id in ids["todo_ids"]:
        native_command(
            controller,
            [
                "todo",
                "complete",
                "--goal-id",
                "cart-repair",
                "--todo-id",
                todo_id,
                "--agent-id",
                "codex",
                "--recover-execution",
                "--no-follow-up",
                "--note",
                "fixture idle",
                "--evidence",
                "fixture completed",
                "--execute",
            ],
        )
    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    config = configure_inbox(controller, runtime, project, actor["goal_id"])
    _settle_replan_before_inbox_recovery(employee, actor, controller, monkeypatch)

    def _clear_pump_throttle():
        for attr in (
            "_steward_monitor_next_check",
            "_steward_monitor_failure_state",
            "_steward_monitor_failure_witnesses",
        ):
            cache = getattr(controller, attr, None)
            if isinstance(cache, dict):
                cache.clear()

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_goal_continuation._past_material_review_recovery_cooldown",
        lambda _turn, *, attempt, now=None: True,
    )

    from loopx.extensions.lark.event_inbox import load_lark_event_inbox_config
    from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt

    session_obj = controller.store.load_session(sid)
    adapter = controller._ensure_adapter_locked(
        session_obj, work_dir=project, objective="Advance this Goal's authorized work."
    )
    mode = {"scenario": "second_recovery", "calls": 0}
    reply_writes = {"om_pump_recover": 0, "om_pump_exhaust": 0}

    def fake_start_turn(prompt, *_args, **_kwargs):
        mode["calls"] += 1
        if mode["scenario"] == "second_recovery":
            if mode["calls"] == 1:
                inbox_cfg = load_lark_event_inbox_config(project=project, config_path=config)
                assert record_verified_reply_receipt(
                    inbox_cfg,
                    "om_pump_recover",
                    event_id="evt_pump_recover",
                    provider_receipt="sha256:" + "d" * 64,
                    reply_message_id="om_bot_pump_recover_1",
                )
                reply_writes["om_pump_recover"] += 1
            elif mode["calls"] == 2:
                assert "prior verified event receipts already exist without ACK" in prompt
            elif mode["calls"] == 3:
                assert "prior verified event receipts already exist without ACK" in prompt
                assert acknowledge_lark_event_inbox(
                    project=project,
                    config_path=config,
                    message_ids=["om_pump_recover"],
                    execute=True,
                )["ok"]
        elif mode["scenario"] == "exhaust_recovery":
            if mode["calls"] == 1:
                inbox_cfg = load_lark_event_inbox_config(project=project, config_path=config)
                assert record_verified_reply_receipt(
                    inbox_cfg,
                    "om_pump_exhaust",
                    event_id="evt_pump_exhaust",
                    provider_receipt="sha256:" + "e" * 64,
                    reply_message_id="om_bot_pump_exhaust_1",
                )
                reply_writes["om_pump_exhaust"] += 1
            else:
                assert "prior verified event receipts already exist without ACK" in prompt
        return {
            "message": json.dumps(
                {
                    "result_kind": "validated_progress",
                    "classification": "operator_inbox_material_review",
                    "summary": "Reviewed ordinary group message.",
                    "next_action": "Await next group or Goal update.",
                    "delivery_batch_scale": "single_surface",
                    "delivery_outcome": "outcome_progress",
                    "vision_unchanged_reason": "Group triage did not alter Goal path.",
                    "work_evidence": ["Reviewed pending page via lark-inbox drain"],
                    "validation_evidence": ["Verified existing reply receipts before ACK"],
                }
            )
        }

    monkeypatch.setattr(adapter, "start_turn", fake_start_turn)

    # A. Real idle pump recovers on .recovery.2 after transient ACK failure without resending.
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=config,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_pump_recover",
                    "message_id": "om_pump_recover",
                    "route_key": "updates",
                    "content": "Check transient ACK recovery via real idle pump.",
                }
            ],
            execute=True,
        )["accepted_count"]
        == 1
    )
    seen_client_ids: list[str] = []
    for expected_status in ("failed", "failed", "committed"):
        _clear_pump_throttle()
        pumped = pump_managed_session_monitors(controller)
        assert len(pumped) == 1
        seen_client_ids.append(str(pumped[0]["client_turn_id"]))
        done = controller.wait_for_turn(session_id=sid, turn_id=str(pumped[0]["turn_id"]), timeout_sec=20)
        assert done["response"]["native_loopx"]["status"] == expected_status
    assert seen_client_ids[1] == f"{seen_client_ids[0]}.recovery"
    assert seen_client_ids[2] == f"{seen_client_ids[0]}.recovery.2"
    assert reply_writes["om_pump_recover"] == 1
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 0

    # Drain any post-commit replan turn before scenario B.
    post_replan = advance_idle_session(employee, actor)
    if post_replan is not None:
        controller.wait_for_turn(session_id=sid, turn_id=post_replan["turn_id"], timeout_sec=20)

    # B. Recovery exhaustion via real idle pump projects structured error_code + session readback guidance.
    mode["scenario"] = "exhaust_recovery"
    mode["calls"] = 0
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=config,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": "evt_pump_exhaust",
                    "message_id": "om_pump_exhaust",
                    "route_key": "updates",
                    "content": "Check exhausted ACK recovery escalation via real idle pump.",
                }
            ],
            execute=True,
        )["accepted_count"]
        == 1
    )
    due_guard = native_command(
        controller,
        [
            "quota",
            "should-run",
            "--goal-id",
            actor["goal_id"],
            "--agent-id",
            "codex",
            "--dry-run",
            "--context-delivery",
            "off",
        ],
    )
    expected_page_ref = due_guard["work_lane_contract"]["material_review_page_ref"]
    assert expected_page_ref

    # Initial attempt + 3 bounded recoveries all fail without ACK; zero duplicate replies.
    for _ in range(4):
        _clear_pump_throttle()
        pumped = pump_managed_session_monitors(controller)
        assert len(pumped) == 1
        done = controller.wait_for_turn(session_id=sid, turn_id=str(pumped[0]["turn_id"]), timeout_sec=20)
        native_res = done["response"]["native_loopx"]
        assert native_res["status"] == "failed"
        assert native_res["effects"]["quota_spent"] is False
        assert native_res["effects"]["state_written"] is False
    assert reply_writes["om_pump_exhaust"] == 1

    # Next real idle pump detects exhaustion: launches no new Turn, records structured error_code,
    # and projects an idempotent operator-readable recovery notice into session HTTP readback.
    _clear_pump_throttle()
    assert pump_managed_session_monitors(controller) == []
    failure_state = getattr(controller, "_steward_monitor_failure_state", {})
    fail_key = f"failure.continuation.session.{sid}"
    assert fail_key in failure_state
    assert "stage=managed_continuation" in failure_state[fail_key][1]
    assert "code=material_review_recovery_exhausted" in failure_state[fail_key][1]

    from loopx.capabilities.manager_context.roundtrip import (
        parse_chat_history_selection,
        read_chat_history_selection,
    )

    snapshot = read_chat_history_selection(
        controller.coordination_runtime_root,
        controller.store,
        sid,
        registry=controller.registry_path,
        selection=parse_chat_history_selection({}),
        project_provider=lambda rows: rows,
    )
    recovery_messages = [
        msg
        for msg in snapshot.get("messages") or []
        if isinstance(msg, dict) and "material_review_recovery_exhausted" in str(msg.get("text") or "")
    ]
    assert len(recovery_messages) == 1
    notice_text = str(recovery_messages[0]["text"])
    assert expected_page_ref in notice_text
    assert "om_pump_exhaust (reply)" in notice_text
    assert "do NOT re-send duplicate replies" in notice_text
    assert f"--expect-material-page {expected_page_ref}" in notice_text
    assert "--message-id om_pump_exhaust --execute" in notice_text

    # Repeated pump stays idempotent: still 1 notice, no extra Turn, no duplicate reply.
    _clear_pump_throttle()
    assert pump_managed_session_monitors(controller) == []
    snapshot_2 = read_chat_history_selection(
        controller.coordination_runtime_root,
        controller.store,
        sid,
        registry=controller.registry_path,
        selection=parse_chat_history_selection({}),
        project_provider=lambda rows: rows,
    )
    assert (
        len(
            [
                msg
                for msg in snapshot_2.get("messages") or []
                if isinstance(msg, dict) and "material_review_recovery_exhausted" in str(msg.get("text") or "")
            ]
        )
        == 1
    )
    assert reply_writes["om_pump_exhaust"] == 1
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 1

    # Authorized operator reads back the exact page and completes ACK without resending.
    cli_prefix = [
        sys.executable,
        "-m",
        "loopx.entrypoint",
        "--registry",
        str(controller.registry_path),
        "--runtime-root",
        str(controller.coordination_runtime_root),
        "--format",
        "json",
    ]
    drained_proc = subprocess.run(
        [
            *cli_prefix,
            "lark-inbox",
            "drain",
            "--goal-id",
            actor["goal_id"],
            "--agent-id",
            "codex",
            "--expect-material-page",
            expected_page_ref,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    drained = json.loads(drained_proc.stdout)
    assert drained["ok"] is True
    assert [item["message_id"] for item in drained["items"]] == ["om_pump_exhaust"]
    acked_proc = subprocess.run(
        [
            *cli_prefix,
            "lark-inbox",
            "ack",
            "--goal-id",
            actor["goal_id"],
            "--agent-id",
            "codex",
            "--message-id",
            "om_pump_exhaust",
            "--execute",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    acked = json.loads(acked_proc.stdout)
    assert acked["ok"] is True
    assert inspect_lark_event_inbox(project=project, config_path=config, limit=10)["pending_count"] == 0
    assert reply_writes["om_pump_exhaust"] == 1


def test_original_native_plan_observes_manager_inbox(cart_host):
    from loopx.capabilities.manager_context import deliver

    _, _, controller, _, _, runtime = cart_host
    _, ids, _ = create_cart(cart_host)
    goal = controller.store.load_session(ids["session_id"])["goal_id"]
    received = deliver(
        runtime,
        controller.registry_path,
        session={"session_id": "source", "channel_id": "manager"},
        turn={
            "client_turn_id": "manager-note",
            "origin": "web",
            "message": "Review the cart.",
        },
        request={"goal_id": goal, "agent_id": "codex"},
    )
    command = [
        sys.executable,
        "-m",
        "loopx.entrypoint",
        "--registry",
        str(controller.registry_path),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        "turn",
        "plan",
        "--goal-id",
        goal,
        "--agent-id",
        "codex",
        "--host",
        "generic-cli",
        "--turn-instance-id",
        "observe.manager",
    ]
    for _ in range(2):
        result = json.loads(subprocess.check_output(command))
        reads = result["turn_start_capability_hook_dispatch"]["required_reads"]
        (read,) = [item for item in reads if item["hook_id"] == "manager.context_inbox"]
        assert "--agent-id codex" in read["command"]
        assert received["request_id"] in json.dumps(
            result["turn_start_capability_hook_dispatch"]
        )


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_live_group_mention_steers_running_turn_and_deduplicates_idle_fallback(
    environment, cart_host, storage_provider
):
    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, capture, project, runtime = cart_host
    binary = runtime / "synthetic-codex"
    marker = '        if "typed terminal failure" in json.dumps'
    code = binary.read_text()
    assert code.count(marker) == 1
    binary.write_text(
        code.replace(
            marker,
            f'        if __import__("pathlib").Path({str(project / "hold-turn")!r}).exists():\n            continue\n'
            + marker,
        )
    )
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    config = configure_inbox(controller, runtime, project, "cart-repair")
    cfg = json.loads(config.read_text())
    cfg["reply"]["bot_app_id"] = "cli_test"
    config.write_text(json.dumps(cfg))
    endpoint = f"/api/chat/sessions/{sid}/native-turn"
    assert (
        request(
            endpoint,
            {"agent_id": "codex", "continue_goal": True, "reply_route": "default"},
        )[0]
        == 200
    )
    (project / "execute-native").write_text("read-only")
    (project / "hold-turn").touch()
    offset = capture.stat().st_size
    status, accepted = request(
        endpoint,
        {
            "agent_id": "codex",
            "operation_id": "cart-business",
            "todo_id": ids["todo_ids"][0],
        },
    )
    assert status == 202, accepted
    tid = accepted["turn"]["turn_id"]
    for _ in range(150):
        turn = controller.store.load_turn(sid, tid)
        if turn.get("upstream_turn_id") and turn["status"] == "running":
            break
        time.sleep(0.05)
    assert turn.get("upstream_turn_id"), (
        turn["status"],
        turn.get("error_code"),
        turn.get("response"),
    )
    stamp = str(int(time.time() * 1000))
    event = {
        "schema_version": "lark_event_inbox_event_v0",
        "message_id": "om_live",
        "event_id": "evt_live",
        "route_key": "default",
        "content": "Please check the cart total.",
        "sender_type": "user",
        "sender_id": "ou_reader",
        "create_time": stamp,
        "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
    }
    ordinary = {
        "schema_version": "lark_event_inbox_event_v0",
        "message_id": "om_ordinary",
        "event_id": "evt_ordinary",
        "route_key": "default",
        "content": "Ordinary chat message without mention.",
        "sender_type": "user",
        "sender_id": "ou_reader",
        "create_time": stamp,
    }
    for row, received in [
        (dict(event, event_id="evt_old", message_id="om_old"), 1000000000000),
        (
            dict(
                event,
                event_id="evt_history",
                message_id="om_history",
                historical_context_only=True,
            ),
            int(stamp),
        ),
        (
            dict(
                event,
                event_id="evt_import",
                message_id="om_import",
                live_mention_received_at_ms=int(stamp),
            ),
            None,
        ),
        (ordinary, int(stamp)),
        (event, int(stamp)),
    ]:
        if row["message_id"] not in {event["message_id"], ordinary["message_id"]}:
            row["content"] = "An older message to leave in the Inbox."
        assert (
            ingest_lark_event_inbox(
                project=project,
                config_path=config,
                events=[row],
                live_received_at_ms=received,
                execute=True,
            )["accepted_count"]
            == 1
        )
    try:
        pump_managed_session_monitors(controller)
        controller.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=6)
        calls = [
            json.loads(line) for line in capture.read_bytes()[offset:].splitlines()
        ]
        starts = [c for c in calls if c.get("method") == "turn/start"]
        steers = [c["params"] for c in calls if c.get("method") == "turn/steer"]
        assert len(starts) == len(steers) == 1
        assert steers[0]["expectedTurnId"] == turn["upstream_turn_id"]
        steer_text = json.dumps(steers[0])
        assert event["content"] in steer_text
        assert "om_live" in steer_text
        assert "lark-inbox reply" in steer_text
        assert "om_ordinary" not in steer_text
    finally:
        if controller.store.load_session(sid).get("active_turn_id") == tid:
            controller.interrupt_turn(session_id=sid, turn_id=tid)
        if (project / "hold-turn").exists():
            (project / "hold-turn").unlink()
        controller.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)

    # Settle decoys; om_live was already delivered via steering receipt so idle delivery must not duplicate it.
    acknowledge_lark_event_inbox(
        project=project,
        config_path=config,
        message_ids=["om_old", "om_history", "om_import", "om_ordinary"],
        execute=True,
    )
    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    assert deliver_idle_mention(employee, actor, "default") is None
    duplicate = ingest_lark_event_inbox(
        project=project, config_path=config, events=[event], execute=True
    )
    assert duplicate["duplicate_count"] == 1 and duplicate["accepted_count"] == 0


@pytest.mark.parametrize("storage_provider", ["file", "sqlite"])
def test_live_steering_completing_while_immediate_post_in_flight_settles_final_answer(
    environment, cart_host, storage_provider, monkeypatch
):
    """If the steered Turn finishes while the immediate receipt post is paused, final answer, OnIt cleanup, and ACK still settle."""
    import threading

    from loopx.extensions.lark import inbox_reply
    from loopx.extensions.lark.event_inbox import is_lark_event_inbox_processed

    configure, *_ = environment
    configure(storage_provider)
    actions, request, controller, capture, project, runtime = cart_host
    binary = runtime / "synthetic-codex"
    marker = '        if "typed terminal failure" in json.dumps'
    code = binary.read_text()
    assert code.count(marker) == 1
    binary.write_text(
        code.replace(
            marker,
            f'        if __import__("pathlib").Path({str(project / "hold-turn")!r}).exists():\n            continue\n'
            + marker,
        )
    )
    _, ids, _ = create_cart(cart_host)
    sid = ids["session_id"]
    (check,) = [
        p
        for p in actions.list(goal_id="cart-repair", context_kind="goal")
        if p["action_kind"] == "goal.acceptance.check"
    ]
    assert request(f"/api/actions/{check['proposal_id']}/apply", {})[0] == 200
    config = configure_inbox(controller, runtime, project, "cart-repair")
    cfg = json.loads(config.read_text())
    cfg["reply"]["bot_app_id"] = "cli_test"
    cfg["reply"]["received_reaction_emoji"] = "Get"
    cfg["reply"]["processing_reaction_emoji"] = "OnIt"
    chat_id = str(cfg["reply"]["chat_id"])
    bot_name = str(cfg["reply"]["bot_display_name"])
    config.write_text(json.dumps(cfg))
    endpoint = f"/api/chat/sessions/{sid}/native-turn"
    assert (
        request(
            endpoint,
            {"agent_id": "codex", "continue_goal": True, "reply_route": "default"},
        )[0]
        == 200
    )

    # Host completion can arrive right after the steer RPC, before the sender
    # persists delivery. Force that ordering instead of relying on timing.
    from loopx.capabilities.native_chat import queued_admission

    observed_pending = threading.Event()
    check_delivery = controller.store.has_delivered_live_steer
    record_delivery = queued_admission.record_steering_delivery

    def observe_check(session_id, turn_id):
        if (session_id, turn_id) == (sid, tid):
            observed_pending.set()
        return check_delivery(session_id, turn_id)

    def finish_delivery(store, **kwargs):
        assert observed_pending.wait(timeout=8)
        row = store.steering_receipt(sid, kwargs["ingress_id"])
        assert row and row["mode"] == "live_steering" and row["status"] == "pending" and row["native_steering"]
        return record_delivery(store, **kwargs)

    monkeypatch.setattr(controller.store, "has_delivered_live_steer", observe_check)
    monkeypatch.setattr(queued_admission, "record_steering_delivery", finish_delivery)

    immediate_post_entered = threading.Event()
    release_immediate_post = threading.Event()
    lock = threading.Lock()
    state: dict[str, object] = {
        "seq": 0,
        "created_reactions": [],
        "deleted_reactions": [],
        "sent_replies": [],
        "messages": {},
    }

    def controlled_runner(args):
        call = list(args)
        if call[3:6] == ["auth", "status", "--verify"]:
            return {
                "returncode": 0,
                "stdout": json.dumps(
                    {
                        "identities": {
                            "bot": {
                                "available": True,
                                "verified": True,
                                "appName": bot_name,
                            }
                        }
                    }
                ),
                "stderr": "",
            }
        if call[3:6] == ["im", "chats", "get"]:
            return {"returncode": 0, "stdout": "{}", "stderr": ""}
        if call[3:6] == ["im", "reactions", "create"]:
            message_id = call[call.index("--message-id") + 1]
            data = json.loads(call[call.index("--data") + 1])
            emoji = data["reaction_type"]["emoji_type"]
            with lock:
                state["seq"] = int(state["seq"]) + 1
                rid = f"react_{state['seq']}_{emoji}"
                state["created_reactions"].append((message_id, emoji, rid))
            return {
                "returncode": 0,
                "stdout": json.dumps({"ok": True, "data": {"reaction_id": rid}}),
                "stderr": "",
            }
        if call[3:6] == ["im", "reactions", "delete"]:
            message_id = call[call.index("--message-id") + 1]
            rid = call[call.index("--reaction-id") + 1]
            with lock:
                state["deleted_reactions"].append((message_id, rid))
            return {"returncode": 0, "stdout": json.dumps({"ok": True}), "stderr": ""}
        if "+messages-reply" in call or "+messages-send" in call:
            msg_type = call[call.index("--msg-type") + 1] if "--msg-type" in call else "text"
            content = call[call.index("--content") + 1] if "--content" in call else ""
            if "--dry-run" in call:
                return {
                    "returncode": 0,
                    "stdout": json.dumps(
                        {"data": {"api": [{"body": {"msg_type": msg_type, "content": content}}]}},
                        ensure_ascii=False,
                    ),
                    "stderr": "",
                }
            text = ""
            if msg_type == "post" and content:
                text = json.loads(content)["zh_cn"]["content"][0][0]["text"]
            if text == "已送达当前回合。":
                immediate_post_entered.set()
                assert release_immediate_post.wait(timeout=15)
            with lock:
                state["seq"] = int(state["seq"]) + 1
                reply_id = f"om_reply_{state['seq']}"
                source_id = call[call.index("--message-id") + 1] if "--message-id" in call else None
                state["sent_replies"].append(
                    {
                        "reply_id": reply_id,
                        "source_message_id": source_id,
                        "msg_type": msg_type,
                        "text": text,
                    }
                )
                state["messages"][reply_id] = {
                    "message_id": reply_id,
                    "chat_id": chat_id,
                    "msg_type": msg_type,
                    "content": text,
                }
            return {"returncode": 0, "stdout": json.dumps({"message_id": reply_id}), "stderr": ""}
        if "+messages-mget" in call:
            mid = call[call.index("--message-ids") + 1]
            with lock:
                row = state["messages"].get(mid)
            return {
                "returncode": 0,
                "stdout": json.dumps({"items": [row] if row else []}, ensure_ascii=False),
                "stderr": "",
            }
        raise AssertionError(f"unexpected lark-cli call: {call}")

    monkeypatch.setattr(inbox_reply, "_default_runner", controlled_runner)

    (project / "execute-native").write_text("read-only")
    (project / "hold-turn").touch()
    offset = capture.stat().st_size
    status, accepted = request(
        endpoint,
        {
            "agent_id": "codex",
            "operation_id": "cart-race",
            "todo_id": ids["todo_ids"][0],
        },
    )
    assert status == 202, accepted
    tid = accepted["turn"]["turn_id"]
    for _ in range(150):
        turn = controller.store.load_turn(sid, tid)
        if turn.get("upstream_turn_id") and turn["status"] == "running":
            break
        time.sleep(0.05)
    assert turn.get("upstream_turn_id")

    stamp = str(int(time.time() * 1000))
    event = {
        "schema_version": "lark_event_inbox_event_v0",
        "message_id": "om_live_race",
        "event_id": "evt_live_race",
        "route_key": "default",
        "content": "Please report cart verification result.",
        "sender_type": "user",
        "sender_id": "ou_reader",
        "create_time": stamp,
        "mentions": [{"name": bot_name, "id": {"open_id": "cli_test"}}],
    }
    assert (
        ingest_lark_event_inbox(
            project=project,
            config_path=config,
            events=[event],
            live_received_at_ms=int(stamp),
            execute=True,
        )["accepted_count"]
        == 1
    )

    pump_errors: list[Exception] = []

    def _run_pump() -> None:
        try:
            pump_managed_session_monitors(controller)
        except Exception as exc:  # pragma: no cover - surfaced below
            pump_errors.append(exc)

    pump_thread = threading.Thread(target=_run_pump, daemon=True)
    pump_thread.start()
    try:
        # Pause while immediate "已送达当前回合。" post is in flight.
        assert immediate_post_entered.wait(timeout=10), "immediate receipt post did not start"
        if (project / "hold-turn").exists():
            (project / "hold-turn").unlink()
        # Turn completes BEFORE immediate receipt post is released.
        finished = controller.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
        assert finished["status"] == "completed", finished.get("error")
    finally:
        release_immediate_post.set()
        pump_thread.join(timeout=10)
        if (project / "hold-turn").exists():
            (project / "hold-turn").unlink()

    assert not pump_thread.is_alive()
    assert not pump_errors

    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    steers = [c["params"] for c in calls if c.get("method") == "turn/steer"]
    assert len(steers) == 1

    sent_replies = list(state["sent_replies"])
    immediate_replies = [r for r in sent_replies if r["text"] == "已送达当前回合。"]
    final_replies = [r for r in sent_replies if r["text"] != "已送达当前回合。"]
    assert len(immediate_replies) == 1
    assert len(final_replies) == 1
    assert final_replies[0]["msg_type"] == "post"
    assert final_replies[0]["text"].strip()

    created_pairs = [(m, e) for m, e, _r in state["created_reactions"]]
    assert ("om_live_race", "Get") in created_pairs
    assert ("om_live_race", "OnIt") in created_pairs
    deleted_onit = [m for m, r in state["deleted_reactions"] if "OnIt" in r]
    assert deleted_onit == ["om_live_race"]
    assert is_lark_event_inbox_processed(project=project, config_path=config, message_id="om_live_race") is True
