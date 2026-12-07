"""A captured source preempts the original employee, then returns to Goal work."""

import json
import subprocess
import sys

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
from loopx.control_plane.todos.list_readback import list_goal_todos
from loopx.extensions.lark import managed_session_inbox
from loopx.extensions.lark.event_inbox import (
    acknowledge_lark_event_inbox,
    external_event_ref,
    ingest_lark_event_inbox,
)
from loopx.extensions.lark.routed_inbox import read_routed_material_review


def configure_inbox(controller, runtime, project, goal_id):
    for root in {runtime.resolve(), controller.coordination_runtime_root.resolve()}:
        _activate_lark(root)
    config = _config(project)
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


@pytest.mark.parametrize("addressed", [False, True], ids=["attachment", "mention"])
def test_native_inbox_source_and_effect(cart_host, monkeypatch, addressed):
    _, request, controller, capture, project, runtime = cart_host
    event = {
        "schema_version": "lark_event_inbox_event_v0",
        "event_id": "evt_input",
        "message_id": "om_input",
        "route_key": "updates",
        "content": "",
        "attachment_count": 1,
    }
    if addressed:
        event.update(
            content="@Context Bot what was verified?",
            mentions=[{"name": "Context Bot"}],
        )
    answer = {
        "message_id": event["message_id"],
        "disposition": "reply" if addressed else "follow_up",
        "text": "Inspect the original attachment.",
    }
    # Only the model's response and the out-of-process messaging service are scripted.
    binary = runtime / "synthetic-codex"
    marker = '        print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": response}}), flush=True)'
    script = binary.read_text()
    start = script.index('    elif method == "turn/start":')
    emit = script.index(marker, start)
    script = (
        script[:emit]
        + '        if "om_input" in json.dumps(request.get("params")):\n'
        + "            response = "
        + repr(json.dumps(answer))
        + "\n"
        + script[emit:]
    )
    binary.write_text(script)
    _, ids, _ = create_cart(cart_host)
    (project / "execute-native").write_text("inbox")
    sid = ids["session_id"]
    original = controller.store.load_session(sid)
    employee = ManagedSessionTurn(controller)
    status, setting = request(
        "/api/chat/sessions/" + sid + "/native-turn",
        {"agent_id": "codex", "continue_goal": True, "reply_route": "updates"},
    )
    assert status == 200, setting
    actor = employee._request(sid, "codex", "read")["actor"]
    config = configure_inbox(controller, runtime, project, actor["goal_id"])
    assert (
        ingest_lark_event_inbox(
            project=project, config_path=config, events=[event], execute=True
        )["accepted_count"]
        == 1
    )
    quota = [
        "quota",
        "should-run",
        "--goal-id",
        actor["goal_id"],
        "--agent-id",
        "codex",
        "--dry-run",
        "--context-delivery",
        "off",
    ]
    before = native_command(controller, quota)
    replies = []
    send = managed_session_inbox._inbox

    def provider(controller, actor, operation, *options):
        if operation == "reply":
            replies.append(options)
            return {"reply_verified": True}
        return send(controller, actor, operation, *options)

    monkeypatch.setattr(managed_session_inbox, "_inbox", provider)
    offset = capture.stat().st_size
    turn = advance_idle_session(employee, None, actor)
    assert turn["loopx_execution"] is True and turn["origin"] == "native_loopx"
    finished = controller.wait_for_turn(
        session_id=sid, turn_id=turn["turn_id"], timeout_sec=20
    )
    assert finished["status"] == "completed", finished.get("error")
    assert managed_session_inbox._answer(finished) == answer
    assert (
        managed_session_inbox.handle_managed_inbox(
            ManagedSessionTurn(controller), actor, before
        )
        is None
    )
    replay = ingest_lark_event_inbox(
        project=project, config_path=config, events=[event], execute=True
    )
    assert replay["duplicate_count"] == 1 and replay["accepted_count"] == 0
    # The next wake obtains a fresh decision. A settled material page is obsolete.
    assert native_command(controller, quota)["effective_action"] == "normal_run"
    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    starts = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert len(starts) == 1 and starts[0]["sandboxPolicy"] == {
        "type": "readOnly",
        "networkAccess": False,
    }
    assert not any(call["method"] == "thread/start" for call in calls)
    assert (
        controller.store.load_session(sid)["upstream_thread_id"]
        == original["upstream_thread_id"]
    )
    if addressed:
        assert (
            len(replies) == 1
            and event["message_id"] in replies[0]
            and answer["text"] in replies[0]
        )
    else:
        result = read_routed_material_review(
            project=project, config_path=config, message_id=event["message_id"]
        )
        assert (
            result["status"] == "committed"
            and result["receipt"]["effect_kind"] == "todo_update"
        )
        rows = list_goal_todos(
            registry_path=controller.registry_path,
            runtime_root_arg=str(runtime),
            goal_id=actor["goal_id"],
            role="agent",
            full_text=True,
        )["todos"]
        (followup,) = [row for row in rows if row["text"].endswith(answer["text"])]
        assert (
            followup["claimed_by"] == "codex"
            and external_event_ref(followup["todo_id"])
            == result["receipt"]["effect_ref"]
        )
        assert not replies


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


def test_live_group_mention_steers_and_replies_to_same_source(cart_host, monkeypatch):
    import time
    from loopx.capabilities.native_chat.steward_monitor_pump import (
        pump_managed_session_monitors,
    )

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
    response = {
        "disposition": "reply",
        "message_id": "om_live",
        "text": "The cart total is verified.",
    }
    emit = '        print(json.dumps({"method": "item/agentMessage/delta", "params": {"threadId": "durable-thread", "turnId": active_turn, "delta": response}}), flush=True)'
    code = binary.read_text()
    insertion = code.index(emit, code.index('    elif method == "turn/start":'))
    binary.write_text(
        code[:insertion]
        + '        if "om_live" in json.dumps(request.get("params")):\n'
        + "            response = "
        + repr(json.dumps(response))
        + "\n"
        + code[insertion:]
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
        "mentions": [{"name": "Context Bot"}],
    }
    event["mentions"] = [{"name": "Context Bot", "id": {"open_id": "cli_test"}}]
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
        (event, int(stamp)),
    ]:
        if row["message_id"] != event["message_id"]:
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
        starts = [c for c in calls if c["method"] == "turn/start"]
        steers = [c["params"] for c in calls if c["method"] == "turn/steer"]
        assert len(starts) == len(steers) == 1
        assert steers[0]["expectedTurnId"] == turn["upstream_turn_id"] and event[
            "content"
        ] in json.dumps(steers[0])
    finally:
        if controller.store.load_session(sid).get("active_turn_id") == tid:
            controller.interrupt_turn(session_id=sid, turn_id=tid)

    # Each decoy was retained without steering. Settle those fixture inputs so
    # the remainder of this journey follows the same event that was delivered.
    other_ids = ["om_old", "om_history", "om_import"]
    acknowledge_lark_event_inbox(
        project=project, config_path=config, message_ids=other_ids, execute=True
    )
    (project / "hold-turn").unlink()
    employee = ManagedSessionTurn(controller)
    actor = employee._request(sid, "codex", "read")["actor"]
    quota = [
        "quota",
        "should-run",
        "--goal-id",
        actor["goal_id"],
        "--agent-id",
        actor["agent_id"],
        "--dry-run",
        "--context-delivery",
        "off",
    ]
    delivered = []
    provider = managed_session_inbox._inbox

    def provider_with_readback(controller, actor, operation, *args):
        if operation == "reply":
            delivered.append(args)
            return {"reply_verified": len(delivered) > 1}
        return provider(controller, actor, operation, *args)

    monkeypatch.setattr(managed_session_inbox, "_inbox", provider_with_readback)
    submitted = advance_idle_session(employee, None, actor)
    assert submitted["origin"] == "native_loopx" and submitted["turn_id"] != tid
    finish = controller.wait_for_turn(
        session_id=sid, turn_id=submitted["turn_id"], timeout_sec=20
    )
    assert (
        finish["status"] == "completed"
        and managed_session_inbox._answer(finish) == response
    )
    decision = native_command(controller, quota)
    for count in (1, 2):
        assert (
            managed_session_inbox.handle_managed_inbox(employee, actor, decision)
            is None
        )
        assert len(delivered) == count and delivered[-1][:4] == (
            "--message-id",
            event["message_id"],
            "--text",
            response["text"],
        )
        pending = provider(controller, actor, "drain", "--limit", "20")["items"]
        assert (event["message_id"] in {row["message_id"] for row in pending}) == (
            count == 1
        )
    assert (
        native_command(controller, quota)["effective_action"] != "lark_inbox_reply_due"
    )
    duplicate = ingest_lark_event_inbox(
        project=project, config_path=config, events=[event], execute=True
    )
    assert duplicate["duplicate_count"] == 1 and duplicate["accepted_count"] == 0
