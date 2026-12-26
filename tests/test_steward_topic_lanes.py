from __future__ import annotations

from contextlib import closing
import json
import threading
import time
from typing import Any

import pytest

from loopx.extensions.lark.conversation_identity import identity_ref
from test_native_steward_private import finish, steward  # noqa: F401


def _wait_turn_running(store: Any, session_id: str, turn_id: str, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        turn = store.load_turn(session_id, turn_id)
        if turn and turn.get("status") in {"starting", "running"} and turn.get("upstream_turn_id"):
            return
        time.sleep(0.02)
    raise AssertionError(f"Turn {turn_id} in session {session_id} did not reach running state")


def test_steward_explicit_topic_runs_concurrently_without_waiting_on_busy_lobby(steward):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    with closing(runtime):
        lobby_event = provider.event("steward-app", "lobby-slow", "wait for interrupt")
        assert transport.admit("steward-app", lobby_event)["status"] == "durably_accepted"
        lobby_ref = identity_ref(binding["provider_ref"], lobby_event["message_id"])
        lobby_req = transport.core.read_request(lobby_ref)
        _wait_turn_running(store, lobby_req["session_id"], lobby_req["turn_id"])

        # Explicit Feishu topic message arrives while Lobby is blocked on a long turn.
        root = provider.event("steward-app", "topic-anchor", "Earlier topic root")
        topic_event = provider.event("steward-app", "topic-question", "Quick read-only check in topic")
        topic_event.update(
            root_id=root["message_id"],
            parent_id=root["message_id"],
            thread_id=f"omt_{root['message_id']}",
        )
        provider.messages[topic_event["message_id"]].update(
            root_id=root["message_id"],
            parent_id=root["message_id"],
            thread_id=f"omt_{root['message_id']}",
        )
        assert transport.admit("steward-app", topic_event)["status"] == "durably_accepted"
        topic_ref_id = identity_ref(binding["provider_ref"], topic_event["message_id"])
        topic_req = transport.core.read_request(topic_ref_id)

        assert topic_req["session_id"] != lobby_req["session_id"]
        expected_topic_ref = identity_ref(binding["provider_ref"], topic_event["chat_id"], root["message_id"])
        assert topic_req["source"]["topic_ref"] == expected_topic_ref

        # Topic lane finishes immediately even while Lobby turn is still running!
        completed_topic = finish(runtime, topic_req)
        assert completed_topic["status"] == "completed"
        assert store.load_turn(lobby_req["session_id"], lobby_req["turn_id"])["status"] == "running"

        transport.reconcile()
        assert any(root_id == root["message_id"] for _, root_id, _ in provider.topic_writes)

        # Cleanly stop the busy Lobby turn.
        stop_lobby = provider.event("steward-app", "stop-lobby", "/stop")
        assert transport.admit("steward-app", stop_lobby)["status"] == "command_recorded"
        assert finish(runtime, lobby_req)["status"] == "interrupted"


def test_busy_lobby_auto_forks_new_topic_lane_and_preserves_followup_continuity(steward):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    with closing(runtime):
        # Select App steward so we can verify Desktop App stays pinned to Lobby.
        transport.bindings.select_app_steward(
            binding["binding_id"], expected_revision=transport.bindings.read()["revision"]
        )

        # 1. Start a long-running turn in Lobby.
        lobby_event = provider.event("steward-app", "lobby-busy", "wait for interrupt")
        assert transport.admit("steward-app", lobby_event)["status"] == "durably_accepted"
        lobby_req = transport.core.read_request(identity_ref(binding["provider_ref"], lobby_event["message_id"]))
        _wait_turn_running(store, lobby_req["session_id"], lobby_req["turn_id"])

        # 2. Send a top-level independent message while Lobby is busy -> auto-forks new Topic Lane!
        top_followup = provider.event("steward-app", "auto-fork-msg", "Independent question while lobby busy")
        assert transport.admit("steward-app", top_followup)["status"] == "durably_accepted"
        fork_ref = identity_ref(binding["provider_ref"], top_followup["message_id"])
        fork_req = transport.core.read_request(fork_ref)
        fork_delivery = transport.root / f"{fork_ref}.json"

        assert fork_req["session_id"] != lobby_req["session_id"]
        expected_lane = identity_ref(binding["provider_ref"], top_followup["chat_id"], top_followup["message_id"])
        assert fork_req["source"]["topic_ref"] == expected_lane
        assert finish(runtime, fork_req)["status"] == "completed"

        # Reconcile delivers the reply in a new Feishu thread rooted at top_followup["message_id"]!
        assert transport.reconcile_request(fork_delivery) == 1
        assert any(
            root_id == top_followup["message_id"]
            for _, root_id, _ in provider.topic_writes
        )

        # 3. User replies inside that newly created Feishu thread -> hits the EXACT SAME child session!
        in_thread = provider.event("steward-app", "thread-continuation", "Follow-up inside the forked thread")
        in_thread.update(
            root_id=top_followup["message_id"],
            parent_id=top_followup["message_id"],
            thread_id=f"omt_{top_followup['message_id']}",
        )
        provider.messages[in_thread["message_id"]].update(
            root_id=top_followup["message_id"],
            parent_id=top_followup["message_id"],
            thread_id=f"omt_{top_followup['message_id']}",
        )
        assert transport.admit("steward-app", in_thread)["status"] == "durably_accepted"
        cont_req = transport.core.read_request(identity_ref(binding["provider_ref"], in_thread["message_id"]))
        assert cont_req["session_id"] == fork_req["session_id"]
        assert finish(runtime, cont_req)["status"] == "completed"

        # 4. Desktop App steward target still points to primary Lobby session, never hijacked by child lane!
        assert transport.bindings.app_steward_session()["session_id"] == lobby_req["session_id"]

        # Stop Lobby cleanly.
        transport.admit("steward-app", provider.event("steward-app", "stop-lobby-2", "/stop"))
        assert finish(runtime, lobby_req)["status"] == "interrupted"


def test_steward_topic_lanes_enforce_bounded_concurrency_limit(steward, monkeypatch):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 2

    active_lock = threading.Lock()
    active_count = 0
    peak_active = 0
    two_running = threading.Event()
    release_turns = threading.Event()
    original_run_turn = runtime._run_turn

    def tracked_run_turn(**kwargs: Any) -> Any:
        nonlocal active_count, peak_active
        with active_lock:
            active_count += 1
            peak_active = max(peak_active, active_count)
            if active_count >= 2:
                two_running.set()
        try:
            release_turns.wait(timeout=8.0)
            return original_run_turn(**kwargs)
        finally:
            with active_lock:
                active_count -= 1

    monkeypatch.setattr(runtime, "_run_turn", tracked_run_turn)
    try:
        requests = []
        for idx in range(4):
            root = provider.event("steward-app", f"root-{idx}", f"Topic root {idx}")
            ev = provider.event("steward-app", f"msg-{idx}", f"Parallel topic message {idx}")
            ev.update(
                root_id=root["message_id"],
                parent_id=root["message_id"],
                thread_id=f"omt_{root['message_id']}",
            )
            provider.messages[ev["message_id"]].update(
                root_id=root["message_id"],
                parent_id=root["message_id"],
                thread_id=f"omt_{root['message_id']}",
            )
            assert transport.admit("steward-app", ev)["status"] == "durably_accepted"
            requests.append(transport.core.read_request(identity_ref(binding["provider_ref"], ev["message_id"])))

        assert len({r["session_id"] for r in requests}) == 4
        assert two_running.wait(timeout=5.0)
        # Give the 3rd and 4th queue workers a window to contend on the semaphore.
        time.sleep(0.15)
        assert peak_active == 2

        release_turns.set()
        for req in requests:
            assert finish(runtime, req)["status"] == "completed"
        assert peak_active == 2
    finally:
        release_turns.set()
        runtime.close()


def test_topic_lane_stop_and_status_are_lane_scoped_without_stopping_lobby(steward):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    with closing(runtime):
        # Start a slow turn in Lobby.
        lobby_ev = provider.event("steward-app", "lobby-keep-alive", "wait for interrupt")
        assert transport.admit("steward-app", lobby_ev)["status"] == "durably_accepted"
        lobby_req = transport.core.read_request(identity_ref(binding["provider_ref"], lobby_ev["message_id"]))
        _wait_turn_running(store, lobby_req["session_id"], lobby_req["turn_id"])

        # Start a slow turn in a distinct Topic Lane.
        root = provider.event("steward-app", "topic-stop-root", "Topic root")
        topic_ev = provider.event("steward-app", "topic-slow", "wait for interrupt")
        topic_ev.update(
            root_id=root["message_id"],
            parent_id=root["message_id"],
            thread_id=f"omt_{root['message_id']}",
        )
        provider.messages[topic_ev["message_id"]].update(
            root_id=root["message_id"],
            parent_id=root["message_id"],
            thread_id=f"omt_{root['message_id']}",
        )
        assert transport.admit("steward-app", topic_ev)["status"] == "durably_accepted"
        topic_req = transport.core.read_request(identity_ref(binding["provider_ref"], topic_ev["message_id"]))
        _wait_turn_running(store, topic_req["session_id"], topic_req["turn_id"])

        # Send /stop inside the Topic Lane -> interrupts ONLY the Topic Lane, NOT Lobby!
        stop_topic = provider.event("steward-app", "stop-topic-only", "/stop")
        stop_topic.update(
            root_id=root["message_id"],
            parent_id=topic_ev["message_id"],
            thread_id=f"omt_{root['message_id']}",
        )
        provider.messages[stop_topic["message_id"]].update(
            root_id=root["message_id"],
            parent_id=topic_ev["message_id"],
            thread_id=f"omt_{root['message_id']}",
        )
        assert transport.admit("steward-app", stop_topic)["status"] == "command_recorded"
        assert finish(runtime, topic_req)["status"] == "interrupted"
        assert store.load_turn(lobby_req["session_id"], lobby_req["turn_id"])["status"] == "running"

        # Now stop Lobby cleanly.
        assert transport.admit("steward-app", provider.event("steward-app", "stop-lobby-final", "/stop"))["status"] == "command_recorded"
        assert finish(runtime, lobby_req)["status"] == "interrupted"


def test_stop_in_unopened_topic_thread_does_not_interrupt_running_lobby(steward):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    with closing(runtime):
        lobby_ev = provider.event("steward-app", "lobby-running-unopened", "wait for interrupt")
        assert transport.admit("steward-app", lobby_ev)["status"] == "durably_accepted"
        lobby_req = transport.core.read_request(identity_ref(binding["provider_ref"], lobby_ev["message_id"]))
        _wait_turn_running(store, lobby_req["session_id"], lobby_req["turn_id"])

        # Send /stop inside a brand-new thread that has NO Steward Session yet.
        unopened_root = provider.event("steward-app", "unopened-root", "Unrelated thread root")
        stop_in_unopened = provider.event("steward-app", "stop-unopened-topic", "/stop")
        stop_in_unopened.update(
            root_id=unopened_root["message_id"],
            parent_id=unopened_root["message_id"],
            thread_id=f"omt_{unopened_root['message_id']}",
        )
        provider.messages[stop_in_unopened["message_id"]].update(
            root_id=unopened_root["message_id"],
            parent_id=unopened_root["message_id"],
            thread_id=f"omt_{unopened_root['message_id']}",
        )
        assert transport.admit("steward-app", stop_in_unopened)["status"] == "command_recorded"
        stop_ref = identity_ref(binding["provider_ref"], stop_in_unopened["message_id"])
        stop_row = transport.core.read_request(stop_ref)
        expected_topic = identity_ref(binding["provider_ref"], stop_in_unopened["chat_id"], unopened_root["message_id"])
        assert stop_row["source"]["topic_ref"] == expected_topic

        # Running Lobby turn MUST remain running untouched!
        assert store.load_turn(lobby_req["session_id"], lobby_req["turn_id"])["status"] == "running"
        assert transport.reconcile_request(transport.root / f"{stop_ref}.json") == 1
        assert any(root_id == unopened_root["message_id"] for _, root_id, _ in provider.topic_writes)

        # Cleanly stop Lobby via top-level /stop.
        assert transport.admit("steward-app", provider.event("steward-app", "stop-lobby-clean", "/stop"))["status"] == "command_recorded"
        assert finish(runtime, lobby_req)["status"] == "interrupted"


def test_auto_forked_topic_recovers_delayed_readback_progress_edit_and_worker_return_in_thread(steward, monkeypatch):  # noqa: F811
    import json
    from loopx.extensions.lark.manager_returns import send_return, verify_return

    store, runtime, provider, transport, binding, _, _ = steward
    with closing(runtime):
        # 0. Create one authorized Goal under this steward binding so worker returns have a valid goal_id.
        transport.admit("steward-app", provider.event("steward-app", "delegate-ret", "/delegate --tokens 12000 Inspect README"))
        transport.reconcile()
        proposal = transport.core.actions.store.list()[0]
        transport.admit("steward-app", provider.event("steward-app", "confirm-ret", "/confirm " + proposal["proposal_id"]))
        transport.reconcile()
        resources = transport.core.actions.load(proposal["proposal_id"])["receipt"]["resource_ids"]
        assert finish(runtime, resources)["status"] == "completed"
        transport.reconcile()
        writes_baseline = len(provider.writes)

        # 1. Keep Lobby busy so a new top-level message auto-forks into a source_thread lane.
        lobby_ev = provider.event("steward-app", "lobby-busy-ret", "wait for interrupt")
        assert transport.admit("steward-app", lobby_ev)["status"] == "durably_accepted"
        lobby_req = transport.core.read_request(identity_ref(binding["provider_ref"], lobby_ev["message_id"]))
        _wait_turn_running(store, lobby_req["session_id"], lobby_req["turn_id"])

        fork_ev = provider.event("steward-app", "auto-fork-ret", "Run delegated task in forked lane")
        assert transport.admit("steward-app", fork_ev)["status"] == "durably_accepted"
        fork_ref = identity_ref(binding["provider_ref"], fork_ev["message_id"])
        fork_req = transport.core.read_request(fork_ref)
        fork_path = transport.root / f"{fork_ref}.json"

        # 2. Deliver a progress reply in the auto-forked thread, then simulate first mget readback lag on terminal/progress recovery.
        raw_record = json.loads(fork_path.read_text())
        assert raw_record["auto_topic_lane"] is True

        # Simulate first mget readback failure after +messages-reply write, followed by recovery via verify_lark_inbox_reply.
        fail_first_out_mget = {"armed": True}
        orig_reply_runner = transport._reply_runner

        def lagging_runner(args):
            if (
                fail_first_out_mget["armed"]
                and "+messages-mget" in args
                and any(str(a).startswith("om_out_") for a in args)
            ):
                fail_first_out_mget["armed"] = False
                return {"returncode": 1, "stdout": '{"ok":false}', "stderr": "temporary lag"}
            return orig_reply_runner(args)

        monkeypatch.setattr(transport, "_reply_runner", lagging_runner)
        # Send progress message first: write succeeds once, readback lags -> unverified attempt recorded.
        assert transport._deliver(
            fork_path,
            raw_record,
            "progress",
            "Processing in forked thread...",
            inbox=lambda: transport._inbox(raw_record),
        ) is False
        writes_after_first = len(provider.writes)
        assert writes_after_first == writes_baseline + 1
        assert provider.topic_writes[-1][1] == fork_ev["message_id"]

        # Second call recovers the existing attempt via verify_lark_inbox_reply in source_thread WITHOUT resending!
        raw_record = json.loads(fork_path.read_text())
        assert transport._deliver(
            fork_path,
            raw_record,
            "progress",
            "Processing in forked thread...",
            inbox=lambda: transport._inbox(raw_record),
        ) is True
        assert len(provider.writes) == writes_after_first

        # 3. Complete the auto-forked Turn -> edits the progress message in-place preserving source_thread receipt!
        assert finish(runtime, fork_req)["status"] == "completed"
        assert transport.reconcile_request(fork_path) == 1
        settled_record = json.loads(fork_path.read_text())
        assert settled_record["deliveries"]["terminal"]["verified"] is True
        assert len(provider.writes) == writes_after_first  # Edited in-place, no extra send!

        # 4. Async worker return for this auto-forked Turn MUST also post to source_thread (not main chat_root) and verify on recovery!
        from loopx.capabilities.manager_context import POLICY_SCHEMA, _root, _write, deliver

        fork_session = store.load_session(fork_req["session_id"])
        fork_turn = store.load_turn(fork_req["session_id"], fork_req["turn_id"])
        target = {"goal_id": resources["goal_id"], "agent_id": "codex"}
        _write(
            _root(transport.runtime_root) / "policy.json",
            {
                "schema_version": POLICY_SCHEMA,
                "sources": {
                    fork_session["channel_id"]: {
                        "local_delivery_scope": "selected",
                        "sender_ids": [binding["operator_ref"]],
                        "targets": [target],
                    }
                },
            },
        )
        delivered = deliver(
            transport.runtime_root,
            runtime.registry_path,
            session=fork_session,
            turn=fork_turn,
            request=target,
            source_store=store,
        )
        route = {
            **target,
            "request_id": delivered["request_id"],
            "session_id": fork_req["session_id"],
            "source_id": fork_ref,
        }
        recorded_attempts: list[dict[str, Any]] = []
        topic_writes_before = len(provider.topic_writes)
        ret = send_return(
            root=transport.runtime_root,
            registry=runtime.registry_path,
            snapshot_provider=lambda *_a, **_kw: {},
            route=route,
            session=fork_session,
            turn=fork_turn,
            text="Worker conclusion inside forked topic.",
            delivery_attempt_recorder=lambda att: recorded_attempts.append(dict(att)),
            private_transport=transport,
        )
        assert ret["reply_verified"] is True
        assert len(provider.topic_writes) == topic_writes_before + 1
        assert provider.topic_writes[-1] == (
            fork_ev["chat_id"],
            fork_ev["message_id"],
            "Worker conclusion inside forked topic.",
        )
        assert recorded_attempts
        reverified = verify_return(
            root=transport.runtime_root,
            registry=runtime.registry_path,
            snapshot_provider=lambda *_a, **_kw: {},
            route=route,
            session=fork_session,
            turn=fork_turn,
            text="Worker conclusion inside forked topic.",
            attempt=recorded_attempts[-1],
            private_transport=transport,
        )
        assert reverified["reply_verified"] is True

        assert transport.admit("steward-app", provider.event("steward-app", "stop-lobby-ret", "/stop"))["status"] == "command_recorded"
        assert finish(runtime, lobby_req)["status"] == "interrupted"


def test_auto_forked_source_thread_recovers_using_original_message_readback(  # noqa: F811
    steward, monkeypatch  # noqa: F811
):
    from pathlib import Path
    from loopx.capabilities.manager_context import POLICY_SCHEMA, _root, _write, deliver
    from loopx.extensions.lark.manager_returns import send_return, verify_return
    from loopx.extensions.lark.inbox_reply import (
        update_lark_inbox_reply,
        verify_lark_inbox_reply,
    )

    store, runtime, provider, transport, binding, _, _ = steward
    with closing(runtime):
        transport.admit("steward-app", provider.event("steward-app", "delegate-real", "/delegate --tokens 12000 Inspect README"))
        transport.reconcile()
        proposal = transport.core.actions.store.list()[0]
        transport.admit("steward-app", provider.event("steward-app", "confirm-real", "/confirm " + proposal["proposal_id"]))
        transport.reconcile()
        resources = transport.core.actions.load(proposal["proposal_id"])["receipt"]["resource_ids"]
        assert finish(runtime, resources)["status"] == "completed"
        transport.reconcile()
        writes_baseline = len(provider.writes)

        lobby_ev = provider.event("steward-app", "lobby-busy-real", "wait for interrupt")
        assert transport.admit("steward-app", lobby_ev)["status"] == "durably_accepted"
        lobby_req = transport.core.read_request(identity_ref(binding["provider_ref"], lobby_ev["message_id"]))
        _wait_turn_running(store, lobby_req["session_id"], lobby_req["turn_id"])

        fork_ev = provider.event("steward-app", "auto-fork-real", "Check PR report status")
        assert transport.admit("steward-app", fork_ev)["status"] == "durably_accepted"
        fork_ref = identity_ref(binding["provider_ref"], fork_ev["message_id"])
        fork_req = transport.core.read_request(fork_ref)
        fork_path = transport.root / f"{fork_ref}.json"
        raw_record = json.loads(fork_path.read_text(encoding="utf-8"))
        assert raw_record["auto_topic_lane"] is True

        fail_first_out_mget = {"armed": True}
        omit_thread_replies = {"active": False}
        fail_raw_lookup = {"active": False}
        orig_reply_runner = transport._reply_runner

        def _cli_formatted_mget_item(ref: str) -> dict[str, Any]:
            stored = dict(provider.messages[ref])
            root_id = str(stored.pop("root_id", None) or stored.get("message_id") or "")
            stored.pop("parent_id", None)
            tid = str(stored.get("thread_id") or "")
            if not tid:
                # Real `lark-cli +messages-mget` sets thread_id and thread_message_position="-1"
                # on the root message once at least one reply exists in the thread.
                has_child = any(
                    (m.get("root_id") or m.get("parent_id")) == ref
                    for m in provider.messages.values()
                )
                if has_child:
                    tid = f"omt_{ref}"
            if tid:
                stored["thread_id"] = tid
                stored["thread_message_position"] = "-1" if ref == root_id else "1"
                if not omit_thread_replies["active"]:
                    replies = []
                    for mid, msg in provider.messages.items():
                        msg_root = str(msg.get("root_id") or msg.get("parent_id") or mid)
                        if msg.get("thread_id") == tid or mid == root_id or (msg_root == root_id and tid == f"omt_{root_id}"):
                            item = {k: v for k, v in msg.items() if k not in ("root_id", "parent_id")}
                            item["thread_id"] = tid
                            item["thread_message_position"] = "-1" if mid == root_id else "1"
                            replies.append(item)
                    stored["thread_replies"] = replies
            return stored

        def real_cli_shape_runner(args):
            if "+messages-mget" in args:
                refs = args[args.index("--message-ids") + 1].split(",")
                if fail_first_out_mget["armed"] and any(r.startswith("om_out_") for r in refs):
                    fail_first_out_mget["armed"] = False
                    return {"returncode": 1, "stdout": '{"ok":false}', "stderr": "temporary lag"}
                return {
                    "returncode": 0,
                    "stdout": json.dumps(
                        {"ok": True, "identity": "bot", "data": {"messages": [_cli_formatted_mget_item(r) for r in refs]}}
                    ),
                    "stderr": "",
                }
            if fail_raw_lookup["active"] and "api" in args:
                path = args[args.index("api") + 2]
                if path.startswith("/open-apis/im/v1/messages/om_out_"):
                    return {"returncode": 1, "stdout": '{"ok":false}', "stderr": "temporary raw readback lag"}
            return orig_reply_runner(args)

        monkeypatch.setattr(transport, "_reply_runner", real_cli_shape_runner)

        # 1. Progress message sends once with initial mget lag, then recovers via verify_lark_inbox_reply.
        assert transport._deliver(
            fork_path, raw_record, "progress", "⏳ **已开始处理**", inbox=lambda: transport._inbox(raw_record),
        ) is False
        writes_after_first = len(provider.writes)
        assert writes_after_first == writes_baseline + 1
        raw_record = json.loads(fork_path.read_text(encoding="utf-8"))
        assert transport._deliver(
            fork_path, raw_record, "progress", "⏳ **已开始处理**", inbox=lambda: transport._inbox(raw_record),
        ) is True
        assert len(provider.writes) == writes_after_first

        # 2. Recovery waits for the raw direct-parent evidence while the formatted message is already visible.
        inbox_cfg = transport._inbox(raw_record)
        cfg_path = inbox_cfg if isinstance(inbox_cfg, Path) else Path(str(inbox_cfg))
        progress_attempt = json.loads(fork_path.read_text(encoding="utf-8"))["deliveries"]["progress"]["attempt"]
        omit_thread_replies["active"] = True
        fail_raw_lookup["active"] = True
        unavailable = verify_lark_inbox_reply(
            project=transport.runtime_root,
            config_path=cfg_path,
            message_id=fork_ev["message_id"],
            text="⏳ **已开始处理**",
            attempt=progress_attempt,
            reply_placement="source_thread",
            runner=transport._reply_runner,
            source_membership_verifier=lambda: True,
            finalize_reactions=False,
        )
        assert unavailable["reply_verified"] is False
        assert unavailable["verification_performed"] is False
        assert unavailable["blocker"] == "provider_verification_unavailable"

        fail_raw_lookup["active"] = False
        recovered_truncated = verify_lark_inbox_reply(
            project=transport.runtime_root,
            config_path=cfg_path,
            message_id=fork_ev["message_id"],
            text="⏳ **已开始处理**",
            attempt=progress_attempt,
            reply_placement="source_thread",
            runner=transport._reply_runner,
            source_membership_verifier=lambda: True,
            finalize_reactions=False,
        )
        assert recovered_truncated["reply_verified"] is True
        omit_thread_replies["active"] = False

        # A pending edit also waits for the raw readback before sending.
        omit_thread_replies["active"] = True
        fail_raw_lookup["active"] = True
        update_unavailable = update_lark_inbox_reply(
            project=transport.runtime_root,
            config_path=cfg_path,
            message_id=fork_ev["message_id"],
            text="Updated answer text",
            previous_text="⏳ **已开始处理**",
            attempt=progress_attempt,
            reply_placement="source_thread",
            runner=transport._reply_runner,
            source_membership_verifier=lambda: True,
            before_send=lambda _intent: {"continue_delivery": True},
            delivery_attempt_recorder=lambda _att: None,
        )
        assert update_unavailable["reply_verified"] is False
        assert update_unavailable["blocker"] == "provider_verification_unavailable"
        omit_thread_replies["active"] = False
        fail_raw_lookup["active"] = False

        # 3. Complete Turn -> terminal edit in-place via update_lark_inbox_reply succeeds on real CLI mget shape!
        assert finish(runtime, fork_req)["status"] == "completed"
        assert transport.reconcile_request(fork_path) == 1
        settled_record = json.loads(fork_path.read_text(encoding="utf-8"))
        assert settled_record["deliveries"]["terminal"]["verified"] is True
        assert settled_record["status"] == "delivered"
        assert len(provider.writes) == writes_after_first

        # 4. Async manager return in the same forked thread also verifies on real CLI mget shape.
        fork_session = store.load_session(fork_req["session_id"])
        fork_turn = store.load_turn(fork_req["session_id"], fork_req["turn_id"])
        target = {"goal_id": resources["goal_id"], "agent_id": "codex"}
        _write(
            _root(transport.runtime_root) / "policy.json",
            {
                "schema_version": POLICY_SCHEMA,
                "sources": {
                    fork_session["channel_id"]: {
                        "local_delivery_scope": "selected",
                        "sender_ids": [binding["operator_ref"]],
                        "targets": [target],
                    }
                },
            },
        )
        delivered = deliver(
            transport.runtime_root, runtime.registry_path, session=fork_session, turn=fork_turn,
            request=target, source_store=store,
        )
        route = {
            **target, "request_id": delivered["request_id"], "session_id": fork_req["session_id"], "source_id": fork_ref,
        }
        recorded_attempts: list[dict[str, Any]] = []
        ret = send_return(
            root=transport.runtime_root, registry=runtime.registry_path, snapshot_provider=lambda *_a, **_kw: {},
            route=route, session=fork_session, turn=fork_turn, text="Real CLI mget async return.",
            delivery_attempt_recorder=lambda att: recorded_attempts.append(dict(att)), private_transport=transport,
        )
        assert ret["reply_verified"] is True
        reverified = verify_return(
            root=transport.runtime_root, registry=runtime.registry_path, snapshot_provider=lambda *_a, **_kw: {},
            route=route, session=fork_session, turn=fork_turn, text="Real CLI mget async return.",
            attempt=recorded_attempts[-1], private_transport=transport,
        )
        assert reverified["reply_verified"] is True

        assert transport.admit("steward-app", provider.event("steward-app", "stop-lobby-real", "/stop"))["status"] == "command_recorded"
        assert finish(runtime, lobby_req)["status"] == "interrupted"


def test_explicit_placement_readback_fails_closed_on_mismatched_and_leaked_thread_shapes():
    from loopx.extensions.lark.inbox_reply import _reply_readback

    def placement(message, chat_id, reply_placement="chat_root", source_message_id="om_other", source_event=None):
        return _reply_readback(
            message=message, placement_message=message, text="", markdown=True, chat_id=chat_id,
            reply_placement=reply_placement, source_message_id=source_message_id, source_event=source_event,
        ).placement

    chat_id = "oc_test_chat"
    src_id = "om_source_root"
    other_root = "om_other_root"
    thread_id = "omt_expected"

    # chat_root accepts unthreaded root and a root message promoted to thread_message_position="-1",
    # A child position is a conflict and an omitted position leaves the placement unknown.
    assert placement({"chat_id": chat_id, "message_id": "om_top"}, chat_id) is True
    assert placement(
        {"chat_id": chat_id, "message_id": src_id, "thread_id": thread_id, "thread_message_position": "-1"},
        chat_id,
    ) is True
    assert placement(
        {"chat_id": chat_id, "message_id": "om_child", "thread_id": thread_id, "thread_message_position": "0"},
        chat_id,
    ) is False
    assert placement(
        {"chat_id": chat_id, "message_id": "om_child", "thread_id": thread_id},
        chat_id,
    ) is None

    # source_thread fails closed on top-level chat_root leak (no thread_id), root self-reference,
    # non-numeric position, foreign thread_id, and explicit parent_id/root_id mismatch.
    assert placement(
        {"chat_id": chat_id, "message_id": "om_leaked_root"},
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id, source_event=None,
    ) is None
    assert placement(
        {
            "chat_id": chat_id, "message_id": src_id, "thread_id": thread_id,
            "thread_message_position": "-1",
            "thread_replies": [{"chat_id": chat_id, "message_id": src_id, "thread_id": thread_id}],
        },
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id, source_event=None,
    ) is False
    assert placement(
        {
            "chat_id": chat_id, "message_id": "om_reply", "thread_id": thread_id,
            "thread_message_position": "bad-pos",
            "thread_replies": [{"chat_id": chat_id, "message_id": src_id, "thread_id": thread_id}],
        },
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id, source_event=None,
    ) is None
    assert placement(
        {
            "chat_id": chat_id, "message_id": "om_reply", "thread_id": "omt_wrong",
            "thread_message_position": "0",
            "thread_replies": [{"chat_id": chat_id, "message_id": other_root, "thread_id": "omt_wrong"}],
        },
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id,
        source_event={"root_id": src_id, "thread_id": thread_id},
    ) is False
    # Explicit root_id/parent_id mismatch must never fall through even when thread_replies has a matching thread_id.
    assert placement(
        {
            "chat_id": chat_id, "message_id": "om_reply", "parent_id": other_root, "root_id": other_root,
            "thread_id": thread_id, "thread_message_position": "0",
            "thread_replies": [{"chat_id": chat_id, "message_id": src_id, "thread_id": thread_id}],
        },
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id, source_event=None,
    ) is False
    # Thread and root membership do not identify the direct parent.
    assert placement(
        {"chat_id": chat_id, "message_id": "om_reply", "root_id": src_id, "thread_id": thread_id},
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id,
        source_event={"root_id": src_id, "thread_id": thread_id},
    ) is None

    assert placement(
        {"chat_id": chat_id, "message_id": "om_reply", "root_id": src_id, "thread_id": thread_id, "parent_id": src_id},
        chat_id=chat_id, reply_placement="source_thread", source_message_id=src_id, source_event=None,
    ) is True


def _admit_topic_message(transport, provider, binding, tag: str, text: str) -> dict[str, Any]:
    root = provider.event("steward-app", f"{tag}-root", f"Topic root {tag}")
    ev = provider.event("steward-app", tag, text)
    ev.update(
        root_id=root["message_id"],
        parent_id=root["message_id"],
        thread_id=f"omt_{root['message_id']}",
    )
    provider.messages[ev["message_id"]].update(
        root_id=root["message_id"],
        parent_id=root["message_id"],
        thread_id=f"omt_{root['message_id']}",
    )
    assert transport.admit("steward-app", ev)["status"] == "durably_accepted"
    return transport.core.read_request(identity_ref(binding["provider_ref"], ev["message_id"]))


def test_steward_topic_lanes_default_allows_six_concurrent_lanes(steward, monkeypatch):  # noqa: F811
    from loopx.capabilities.native_chat.session_queue import STEWARD_MAX_CONCURRENT_LANES_DEFAULT

    assert STEWARD_MAX_CONCURRENT_LANES_DEFAULT == 12
    _, runtime, provider, transport, binding, _, _ = steward
    gate = threading.Event()
    all_six_running = threading.Event()
    active_lock = threading.Lock()
    active_sessions: list[str] = []
    original_run_turn = runtime._run_turn

    def barrier_run_turn(**kwargs: Any) -> Any:
        with active_lock:
            active_sessions.append(kwargs["session_id"])
            if len(active_sessions) == 6:
                all_six_running.set()
        gate.wait(timeout=8.0)
        return original_run_turn(**kwargs)

    monkeypatch.setattr(runtime, "_run_turn", barrier_run_turn)
    try:
        requests = [
            _admit_topic_message(transport, provider, binding, f"six-{idx}", f"Concurrent default message {idx}")
            for idx in range(6)
        ]
        assert len({r["session_id"] for r in requests}) == 6
        assert all_six_running.wait(timeout=8.0)
        gate.set()
        for req in requests:
            assert finish(runtime, req)["status"] == "completed"
    finally:
        gate.set()
        runtime.close()


def test_steward_topic_lanes_fifo_order_and_deferred_adapter_prep(steward, monkeypatch):  # noqa: F811
    _, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 1

    first_started = threading.Event()
    release_first = threading.Event()
    prep_lock = threading.Lock()
    prepared_sessions: list[str] = []
    run_order: list[str] = []
    original_ensure_adapter = runtime._ensure_adapter
    original_run_turn = runtime._run_turn

    def tracked_ensure_adapter(session: dict[str, Any], **kwargs: Any) -> Any:
        with prep_lock:
            prepared_sessions.append(str(session["session_id"]))
        return original_ensure_adapter(session, **kwargs)

    def tracked_run_turn(**kwargs: Any) -> Any:
        sid = str(kwargs["session_id"])
        with prep_lock:
            run_order.append(sid)
            if len(run_order) == 1:
                first_started.set()
        if sid == req_a["session_id"]:
            release_first.wait(timeout=8.0)
        return original_run_turn(**kwargs)

    monkeypatch.setattr(runtime, "_ensure_adapter", tracked_ensure_adapter)
    monkeypatch.setattr(runtime, "_run_turn", tracked_run_turn)
    try:
        req_a = _admit_topic_message(transport, provider, binding, "fifo-a", "First lane")
        assert first_started.wait(timeout=5.0)
        req_b = _admit_topic_message(transport, provider, binding, "fifo-b", "Second lane")
        time.sleep(0.05)
        req_c = _admit_topic_message(transport, provider, binding, "fifo-c", "Third lane")
        time.sleep(0.1)

        with prep_lock:
            assert prepared_sessions == [req_a["session_id"]]

        release_first.set()
        for req in (req_a, req_b, req_c):
            assert finish(runtime, req)["status"] == "completed"

        expected = [req_a["session_id"], req_b["session_id"], req_c["session_id"]]
        assert prepared_sessions == expected
        assert run_order == expected
    finally:
        release_first.set()
        runtime.close()


def test_stop_in_queued_topic_lane_interrupts_without_waiting_for_slot(steward, monkeypatch):  # noqa: F811
    store, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 1

    prep_lock = threading.Lock()
    prepared_sessions: list[str] = []
    ran_sessions: list[str] = []
    original_ensure_adapter = runtime._ensure_adapter
    original_run_turn = runtime._run_turn

    def tracked_ensure_adapter(session: dict[str, Any], **kwargs: Any) -> Any:
        with prep_lock:
            prepared_sessions.append(str(session["session_id"]))
        return original_ensure_adapter(session, **kwargs)

    def tracked_run_turn(**kwargs: Any) -> Any:
        with prep_lock:
            ran_sessions.append(str(kwargs["session_id"]))
        return original_run_turn(**kwargs)

    monkeypatch.setattr(runtime, "_ensure_adapter", tracked_ensure_adapter)
    monkeypatch.setattr(runtime, "_run_turn", tracked_run_turn)
    try:
        root_a = provider.event("steward-app", "stop-active-root", "Active thread root")
        ev_a = provider.event("steward-app", "stop-active", "wait for interrupt")
        ev_a.update(
            root_id=root_a["message_id"],
            parent_id=root_a["message_id"],
            thread_id=f"omt_{root_a['message_id']}",
        )
        provider.messages[ev_a["message_id"]].update(
            root_id=root_a["message_id"],
            parent_id=root_a["message_id"],
            thread_id=f"omt_{root_a['message_id']}",
        )
        assert transport.admit("steward-app", ev_a)["status"] == "durably_accepted"
        req_active = transport.core.read_request(identity_ref(binding["provider_ref"], ev_a["message_id"]))
        _wait_turn_running(store, req_active["session_id"], req_active["turn_id"])

        root_q = provider.event("steward-app", "stop-queued-root", "Queued thread root")
        ev_q = provider.event("steward-app", "stop-queued-msg", "Wait behind busy slot")
        ev_q.update(
            root_id=root_q["message_id"],
            parent_id=root_q["message_id"],
            thread_id=f"omt_{root_q['message_id']}",
        )
        provider.messages[ev_q["message_id"]].update(
            root_id=root_q["message_id"],
            parent_id=root_q["message_id"],
            thread_id=f"omt_{root_q['message_id']}",
        )
        assert transport.admit("steward-app", ev_q)["status"] == "durably_accepted"
        req_queued = transport.core.read_request(identity_ref(binding["provider_ref"], ev_q["message_id"]))

        # Wait briefly so the queued worker is parked inside _acquire_steward_lane_slot.
        has_waiter = False
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            with runtime.lock:
                limiter = getattr(runtime, "_steward_lane_limiter", None)
                has_waiter = limiter is not None and len(limiter._waiters) == 1
            if has_waiter:
                break
            time.sleep(0.01)
        assert has_waiter

        stop_ev = provider.event("steward-app", "stop-queued-cmd", "/stop")
        stop_ev.update(
            root_id=root_q["message_id"],
            parent_id=ev_q["message_id"],
            thread_id=f"omt_{root_q['message_id']}",
        )
        provider.messages[stop_ev["message_id"]].update(
            root_id=root_q["message_id"],
            parent_id=ev_q["message_id"],
            thread_id=f"omt_{root_q['message_id']}",
        )
        t0 = time.monotonic()
        stop_result = transport.admit("steward-app", stop_ev)
        elapsed = time.monotonic() - t0
        assert stop_result["status"] == "command_recorded"
        assert elapsed < 2.0

        interrupted = store.load_turn(req_queued["session_id"], req_queued["turn_id"])
        assert interrupted is not None
        assert interrupted["status"] == "interrupted"
        assert req_queued["session_id"] not in prepared_sessions
        assert req_queued["session_id"] not in ran_sessions

        # Active running lane stays untouched; stop it cleanly afterward.
        active_turn = store.load_turn(req_active["session_id"], req_active["turn_id"])
        assert active_turn is not None and active_turn["status"] in {"starting", "running"}

        stop_active = provider.event("steward-app", "stop-active-cmd", "/stop")
        stop_active.update(
            root_id=root_a["message_id"],
            parent_id=ev_a["message_id"],
            thread_id=f"omt_{root_a['message_id']}",
        )
        provider.messages[stop_active["message_id"]].update(
            root_id=root_a["message_id"],
            parent_id=ev_a["message_id"],
            thread_id=f"omt_{root_a['message_id']}",
        )
        assert transport.admit("steward-app", stop_active)["status"] == "command_recorded"
        assert finish(runtime, req_active)["status"] == "interrupted"
    finally:
        runtime.close()


def test_steward_topic_lanes_dynamic_limit_increase_wakes_waiters_without_overadmission(
    steward, monkeypatch  # noqa: F811
):
    from loopx.capabilities.native_chat.session_queue import notify_steward_lane_waiters

    _, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 1

    active_lock = threading.Lock()
    active_count = 0
    peak_active = 0
    one_running = threading.Event()
    three_running = threading.Event()
    release_all = threading.Event()
    original_run_turn = runtime._run_turn

    def tracked_run_turn(**kwargs: Any) -> Any:
        nonlocal active_count, peak_active
        with active_lock:
            active_count += 1
            peak_active = max(peak_active, active_count)
            if active_count >= 1:
                one_running.set()
            if active_count >= 3:
                three_running.set()
        release_all.wait(timeout=8.0)
        try:
            return original_run_turn(**kwargs)
        finally:
            with active_lock:
                active_count -= 1

    monkeypatch.setattr(runtime, "_run_turn", tracked_run_turn)
    try:
        requests = [
            _admit_topic_message(transport, provider, binding, f"dyn-{idx}", f"Dynamic limit {idx}")
            for idx in range(4)
        ]
        assert one_running.wait(timeout=5.0)
        time.sleep(0.1)
        assert peak_active == 1

        # Raising limit from 1 to 3 wakes waiting lanes up to 3 total (never 1+3=4).
        runtime.max_steward_concurrent_lanes = 3
        notify_steward_lane_waiters(runtime)
        assert three_running.wait(timeout=5.0)
        time.sleep(0.1)
        assert peak_active == 3

        release_all.set()
        for req in requests:
            assert finish(runtime, req)["status"] == "completed"
        assert peak_active == 3
    finally:
        release_all.set()
        runtime.close()


def test_reopened_runtime_settles_persisted_pre_dispatch_interrupting_turn_and_runs_successor_once(
    steward,  # noqa: F811
):
    from loopx.chat.runtime import ChatRuntimeController

    store, runtime, _provider, _transport, _binding, capture, workspace = steward
    runtime.close()
    runtime.registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "runtime_root": str(store.root.parent),
                "goals": [
                    {
                        "goal_id": "public-research",
                        "title": "Public Research",
                        "objective": "Verify restart recovery",
                        "workspace_path": str(workspace),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    session = store.create_session(
        goal_id="public-research",
        agent_id="codex",
        channel_id="goal.public-research",
        executor_endpoint_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="public-thread",
        upstream_mode="chat",
    )
    sid = str(session["session_id"])

    def _count_turn_starts() -> int:
        if not capture.exists():
            return 0
        return sum(
            1
            for line in capture.read_text(encoding="utf-8").splitlines()
            if line.strip() and json.loads(line).get("method") == "turn/start"
        )

    baseline_starts = _count_turn_starts()
    first = store.accept_managed_turn(sid, client_turn_id="pre-stop-1", message="First request").turn
    second, _ = store.create_queued_turn(sid, client_turn_id="successor-2", message="Successor request", origin="web")
    assert store.begin_turn_interrupt(sid, first["turn_id"], expected_statuses={"queued"}) is not None
    persisted_first = store.load_turn(sid, first["turn_id"])
    assert persisted_first is not None
    assert persisted_first["status"] == "interrupting"
    assert persisted_first.get("started_at") is None
    assert persisted_first.get("upstream_turn_id") is None

    reopened = ChatRuntimeController(
        store=store,
        codex_bin=runtime.codex_bin,
        registry_path=runtime.registry_path,
    )
    try:
        reopened.resume_session_queue(session_id=sid, work_dir=workspace, objective="Test")
        settled_second = reopened.wait_for_turn(session_id=sid, turn_id=second["turn_id"], timeout_sec=8.0)
        assert settled_second["status"] == "completed"

        settled_first = store.load_turn(sid, first["turn_id"])
        assert settled_first is not None
        assert settled_first["status"] == "failed"
        assert settled_first.get("error_code") == "server_restarted"
        assert _count_turn_starts() - baseline_starts == 1
    finally:
        reopened.close()


def test_steward_lane_limiter_strict_fifo_order_and_cancellation_wakeup() -> None:
    from types import SimpleNamespace
    from loopx.capabilities.native_chat.session_queue import (
        _StewardLaneLimiter,
        _StewardLaneWaitAborted,
    )

    controller = SimpleNamespace(
        closed=threading.Event(),
        max_steward_concurrent_lanes=1,
        steward_fast_lane_reserved_slots=0,
    )
    limiter = _StewardLaneLimiter()

    lease0 = limiter.acquire(controller, lane="fast", is_cancelled=lambda: False)
    acquired_order: list[str] = []
    aborted: list[tuple[str, str]] = []
    waiter_entered = {name: threading.Event() for name in ("w1", "w2", "w3")}
    cancel_w1 = threading.Event()

    def _run_waiter(name: str, *, cancel_flag: threading.Event | None = None) -> None:
        waiter_entered[name].set()
        try:
            lease = limiter.acquire(
                controller,
                lane="fast",
                is_cancelled=(lambda: cancel_flag.is_set()) if cancel_flag is not None else (lambda: False),
            )
        except _StewardLaneWaitAborted as exc:
            aborted.append((name, exc.reason))
            return
        acquired_order.append(name)
        limiter.release(lease)

    threads: list[threading.Thread] = []
    for name, flag in (("w1", cancel_w1), ("w2", None), ("w3", None)):
        th = threading.Thread(target=_run_waiter, args=(name,), kwargs={"cancel_flag": flag}, daemon=True)
        threads.append(th)
        th.start()
        assert waiter_entered[name].wait(timeout=2.0)
        # Wait until ticket is visibly queued in FIFO _waiters before starting next waiter.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with limiter._condition:
                if len(limiter._waiters) >= len(threads):
                    break
            time.sleep(0.005)
        with limiter._condition:
            assert len(limiter._waiters) == len(threads)

    # Cancel middle head waiter w1 cleanly without waking w2 prematurely or leaking waiters.
    cancel_w1.set()
    limiter.notify_all()
    threads[0].join(timeout=2.0)
    assert not threads[0].is_alive()
    assert aborted == [("w1", "cancelled")]
    assert acquired_order == []

    # Releasing lease0 wakes w2 then w3 in deterministic FIFO order.
    limiter.release(lease0)
    for th in threads[1:]:
        th.join(timeout=2.0)
        assert not th.is_alive()
    assert acquired_order == ["w2", "w3"]
    with limiter._condition:
        assert limiter._active_count == 0
        assert limiter._fast_active == 0
        assert limiter._slow_active == 0
        assert len(limiter._waiters) == 0


def test_steward_fast_slow_lane_isolation_prevents_interactive_starvation(
    steward, monkeypatch  # noqa: F811
) -> None:
    from loopx.capabilities.native_chat.session_queue import (
        STEWARD_FAST_LANE_RESERVED_DEFAULT,
        STEWARD_MAX_CONCURRENT_LANES_DEFAULT,
        _classify_steward_turn_lane,
        _resolve_steward_fast_lane_reserved_slots,
        _steward_lane_limiter,
    )

    assert STEWARD_MAX_CONCURRENT_LANES_DEFAULT == 12
    assert STEWARD_FAST_LANE_RESERVED_DEFAULT == 4
    _, runtime, provider, transport, binding, _, workspace = steward
    assert _resolve_steward_fast_lane_reserved_slots(runtime, 12) == 4

    # With limit=6 -> reserved_fast=2, slow_limit=4: saturating 4 slow slots leaves 2 dedicated fast slots.
    runtime.max_steward_concurrent_lanes = 6
    assert _resolve_steward_fast_lane_reserved_slots(runtime, 6) == 2

    store = runtime.store
    active_lock = threading.Lock()
    slow_running_sids: set[str] = set()
    fast_running_sids: set[str] = set()
    four_slow_running = threading.Event()
    release_slow = threading.Event()
    original_run_turn = runtime._run_turn

    def tracked_run_turn(**kwargs: Any) -> Any:
        sid = str(kwargs["session_id"])
        tid = str(kwargs["turn_id"])
        sess = store.load_session(sid)
        turn = store.load_turn(sid, tid)
        lane = _classify_steward_turn_lane(sess, turn)
        if lane == "slow":
            with active_lock:
                slow_running_sids.add(sid)
                if len(slow_running_sids) >= 4:
                    four_slow_running.set()
            release_slow.wait(timeout=8.0)
            store.update_turn(sid, tid, status="completed", response={"message": "slow ok", "proposals": []})
            store.update_session(sid, active_turn_id=None)
            done_ev = kwargs.get("done_event")
            if done_ev is not None:
                done_ev.set()
            return
        with active_lock:
            fast_running_sids.add(sid)
        return original_run_turn(**kwargs)

    monkeypatch.setattr(runtime, "_run_turn", tracked_run_turn)
    try:
        # Enqueue 5 heavy slow Steward turns across distinct Topic Lane sessions.
        slow_reqs = []
        for idx in range(5):
            source_ref = identity_ref(binding["provider_ref"], f"slow-chat-{idx}")
            selected = transport.bindings.resolve(
                binding_id=binding["binding_id"],
                source_ref=source_ref,
                sender_ref=binding["operator_ref"],
                private_human_message=True,
            )
            sess = store.create_session(
                goal_id="loopx-manager",
                agent_id=str(binding["executor_endpoint_id"]),
                executor_endpoint_id=str(binding["executor_endpoint_id"]),
                adapter_kind="codex_app_server",
                upstream_thread_id=f"slow-thread-{idx}",
                channel_id=selected["channel_id"],
                steward_context=selected["context"],
            )
            turn, _ = store.create_queued_turn(
                sess["session_id"],
                client_turn_id=f"slow-turn-{idx}",
                message=f"Heavy background task {idx}",
                origin="native_loopx",
            )
            slow_reqs.append(turn)
            runtime.resume_session_queue(session_id=sess["session_id"], work_dir=workspace, objective="Slow lane")

        assert four_slow_running.wait(timeout=5.0)
        time.sleep(0.1)
        with active_lock:
            assert len(slow_running_sids) == 4
        limiter = _steward_lane_limiter(runtime)
        with limiter._condition:
            assert limiter._slow_active == 4
            assert len(limiter._waiters) == 1

        # While all 4 slow slots are saturated and the 5th slow turn is waiting,
        # 2 interactive foreground Steward Q&A Topic Lanes complete immediately!
        fast_reqs = [
            _admit_topic_message(transport, provider, binding, f"fast-qa-{idx}", f"Fast interactive QA {idx}")
            for idx in range(2)
        ]
        for req in fast_reqs:
            assert finish(runtime, req)["status"] == "completed"
        with active_lock:
            assert {r["session_id"] for r in fast_reqs} <= fast_running_sids
            assert len(slow_running_sids) == 4  # 5th slow turn remained blocked behind slow_limit

        release_slow.set()
        for t in slow_reqs:
            assert runtime.wait_for_turn(session_id=t["session_id"], turn_id=t["turn_id"], timeout_sec=8.0)["status"] in {
                "completed", "failed",
            }
        with limiter._condition:
            assert limiter._active_count == 0
            assert limiter._fast_active == 0
            assert limiter._slow_active == 0
    finally:
        release_slow.set()
        runtime.close()


def test_steward_foreground_soft_timeout_graceful_handoff_prevents_lockup_and_preserves_default_off(
    steward, monkeypatch  # noqa: F811
) -> None:
    from loopx.capabilities.native_chat.session_queue import (
        _resolve_steward_foreground_soft_timeout_sec,
        _steward_lane_limiter,
    )

    store, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 1

    # 1. Default-off parity: soft_timeout_sec resolves to None (--hard-timeout-seconds 0) -> no handoff fires.
    assert _resolve_steward_foreground_soft_timeout_sec(runtime) is None
    handoff_calls: list[dict[str, Any]] = []
    runtime.steward_foreground_soft_timeout_hook = lambda **kw: handoff_calls.append(kw)

    slow_started = threading.Event()
    release_slow = threading.Event()
    original_run_turn = runtime._run_turn

    def gated_run_turn(**kwargs: Any) -> Any:
        if kwargs["session_id"] == slow_target["sid"]:
            slow_started.set()
            release_slow.wait(timeout=8.0)
        return original_run_turn(**kwargs)

    slow_target: dict[str, str] = {"sid": ""}
    monkeypatch.setattr(runtime, "_run_turn", gated_run_turn)
    try:
        default_req = _admit_topic_message(transport, provider, binding, "default-off-qa", "Default off check")
        assert finish(runtime, default_req)["status"] == "completed"
        assert handoff_calls == []

        # 2. Configured soft timeout frees the foreground slot gracefully without failing the active Turn.
        runtime.steward_foreground_soft_timeout_sec = 0.08
        hook_fired = threading.Event()

        def _hook(**kw: Any) -> None:
            handoff_calls.append(kw)
            hook_fired.set()

        runtime.steward_foreground_soft_timeout_hook = _hook

        slow_req = _admit_topic_message(transport, provider, binding, "long-fg-qa", "Long foreground query")
        slow_target["sid"] = slow_req["session_id"]
        assert slow_started.wait(timeout=5.0)
        assert hook_fired.wait(timeout=5.0)
        assert len(handoff_calls) == 1
        assert handoff_calls[0]["session_id"] == slow_req["session_id"]
        assert handoff_calls[0]["turn_id"] == slow_req["turn_id"]
        assert handoff_calls[0]["lane"] == "fast"
        assert handoff_calls[0]["soft_timeout_sec"] == 0.08

        # Durable soft-timeout handoff event was recorded while the turn stayed non-terminal.
        events = store.events_after(slow_req["session_id"], slow_req["turn_id"], None)
        assert any(ev.get("kind") == "turn.soft_timeout_handoff" for ev in events)
        still_running = store.load_turn(slow_req["session_id"], slow_req["turn_id"])
        assert still_running is not None and still_running["status"] in {"queued", "starting", "running"}

        # A second interactive foreground Q&A now runs immediately without waiting on slow_req!
        quick_req = _admit_topic_message(transport, provider, binding, "quick-fg-qa", "Quick follow-up question")
        assert finish(runtime, quick_req)["status"] == "completed"

        # Now let the original handed-off turn finish gracefully; limiter slot accounting must not underflow.
        release_slow.set()
        assert finish(runtime, slow_req)["status"] == "completed"
        limiter = _steward_lane_limiter(runtime)
        with limiter._condition:
            assert limiter._active_count == 0
            assert limiter._fast_active == 0
            assert limiter._slow_active == 0
    finally:
        release_slow.set()
        runtime.close()


def test_steward_lane_slot_released_when_soft_timeout_timer_start_fails(
    steward, monkeypatch  # noqa: F811
) -> None:
    from loopx.capabilities.native_chat import session_queue as session_queue_mod
    from loopx.capabilities.native_chat.session_queue import _steward_lane_limiter

    store, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 1
    runtime.steward_foreground_soft_timeout_sec = 0.08
    limiter = _steward_lane_limiter(runtime)

    real_timer_cls = session_queue_mod.threading.Timer
    lock = threading.Lock()
    stats = {"starts": 0, "failures": 0}

    class _FailingOnceTimer:
        def __init__(self, interval: float, function: Any, args: Any = None, kwargs: Any = None) -> None:
            self._inner = real_timer_cls(interval, function, args=args, kwargs=kwargs)
            self.daemon = False

        def start(self) -> None:
            with lock:
                attempt = stats["starts"]
                stats["starts"] += 1
                if attempt == 0:
                    stats["failures"] += 1
                    raise RuntimeError("cannot start timer")
            self._inner.daemon = self.daemon
            self._inner.start()

        def cancel(self) -> None:
            self._inner.cancel()

    monkeypatch.setattr(session_queue_mod.threading, "Timer", _FailingOnceTimer)

    try:
        first_req = _admit_topic_message(transport, provider, binding, "timer-fail-qa", "Trigger timer setup failure")
        assert finish(runtime, first_req)["status"] == "completed"
        assert stats["failures"] == 1
        assert store.load_session(first_req["session_id"])["active_turn_id"] is None

        with limiter._condition:
            assert limiter._active_count == 0
            assert limiter._fast_active == 0
            assert limiter._slow_active == 0

        # Next queued turn uses the same limit=1 limiter cleanly and starts its soft-timeout timer normally.
        followup_req = _admit_topic_message(transport, provider, binding, "timer-recover-qa", "Subsequent healthy turn")
        assert finish(runtime, followup_req)["status"] == "completed"
        assert stats["starts"] >= 2 and stats["failures"] == 1
        with limiter._condition:
            assert limiter._active_count == 0
            assert limiter._fast_active == 0
            assert limiter._slow_active == 0
    finally:
        runtime.close()


def test_steward_queue_worker_recovers_slot_and_turn_when_lane_setup_raises(
    steward, monkeypatch  # noqa: F811
) -> None:
    from loopx.capabilities.native_chat import session_queue as session_queue_mod
    from loopx.capabilities.native_chat.session_queue import _steward_lane_limiter

    store, runtime, provider, transport, binding, _, _ = steward
    runtime.max_steward_concurrent_lanes = 1
    limiter = _steward_lane_limiter(runtime)

    real_resolver = session_queue_mod._resolve_steward_foreground_soft_timeout_sec
    lock = threading.Lock()
    failed_once = {"done": False}

    def _failing_once_resolver(controller: Any) -> float | None:
        with lock:
            if not failed_once["done"]:
                failed_once["done"] = True
                raise RuntimeError("simulated lane setup error")
        return real_resolver(controller)

    monkeypatch.setattr(
        session_queue_mod,
        "_resolve_steward_foreground_soft_timeout_sec",
        _failing_once_resolver,
    )

    try:
        failing_req = _admit_topic_message(transport, provider, binding, "lane-setup-fail", "First turn fails cleanly")
        assert finish(runtime, failing_req)["status"] == "failed"
        assert failed_once["done"] is True
        assert store.load_session(failing_req["session_id"])["active_turn_id"] is None

        with limiter._condition:
            assert limiter._active_count == 0
            assert limiter._fast_active == 0
            assert limiter._slow_active == 0

        followup_req = _admit_topic_message(transport, provider, binding, "lane-setup-ok", "Second turn succeeds")
        assert finish(runtime, followup_req)["status"] == "completed"
        with limiter._condition:
            assert limiter._active_count == 0
            assert limiter._fast_active == 0
            assert limiter._slow_active == 0
    finally:
        runtime.close()


@pytest.mark.parametrize("kind", ["text", "post"])
def test_history_answer_uses_existing_topic_without_creating_one(steward, monkeypatch, kind):  # noqa: F811
    from datetime import datetime, timedelta
    from loopx.capabilities.native_chat import external_conversations

    class ObservationClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + timedelta(seconds=30)

    store, runtime, provider, transport, binding, _, _ = steward
    profile = "steward-app"
    root = provider.event(profile, "anchor", "Existing report")["message_id"]
    ancestry = dict(root_id=root, parent_id=root, thread_id="omt_report")

    def question(name):
        event = provider.event(profile, name, "Explain the report")
        event.update(ancestry)
        provider.messages[event["message_id"]].update(ancestry)
        return event, identity_ref(binding["provider_ref"], event["message_id"])

    event, ref = question("live")
    assert transport.admit(profile, event)["status"] == "durably_accepted"
    original = transport.core.read_request(ref)
    assert finish(runtime, original)["status"] == "completed"
    missed, key = question("missed")
    if kind == "post":
        missed.update(message_type=kind, content="**Explain** the report",
                      create_time=provider.messages[missed["message_id"]]["create_time"])
        body = {"title": "", "content": [[{"tag": "text", "text": "Explain", "style": ["bold"]},
                                         {"tag": "text", "text": " the report"}]]}
        provider.messages[missed["message_id"]].update(
            msg_type=kind, content=missed["content"], body={"content": json.dumps(body)})
    # Observe the verified message after the source freshness interval.
    with monkeypatch.context() as clock:
        clock.setattr(external_conversations, "datetime", ObservationClock)
        assert transport.admit(profile, missed, history_review=True)["status"] == "durably_accepted"
    recovered = transport.core.read_request(key)
    assert recovered["source"] == original["source"]
    assert recovered["session_id"] == original["session_id"]
    assert recovered["capture_origin"] == "provider_history"
    assert recovered["context_recovery"]["read_only_review"] is True
    assert finish(runtime, recovered)["status"] == "completed"
    path = transport.root / f"{key}.json"
    assert transport.reconcile_request(path) == 1
    answer = json.loads(path.read_text())
    assert answer["status"] == "delivered"
    assert answer["deliveries"]["terminal.recovery.history.answer.1"]["verified"] is True
    assert any(root_id == root for _, root_id, _ in provider.topic_writes)

    # An unrelated topic has no original Session and cannot borrow this one.
    ancestry.update(root_id="om_missing", parent_id="om_missing", thread_id="omt_missing")
    provider.event(profile, "missing", "Different report")
    other, other_key = question("unrelated")
    assert transport.admit(profile, other, history_review=True)["status"] == "history_answer_held"
    held = json.loads((transport.root / f"{other_key}.json").read_text())
    assert held["history_answer_hold"] == "original_session_unavailable"
    assert not (transport.core.root / f"{other_key}.json").exists()


@pytest.mark.parametrize("kind", ["text", "post"])
def test_topic_capture_survives_session_lookup_timeout(steward, monkeypatch, kind):  # noqa: F811
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous

    store, runtime, provider, transport, binding, _, _ = steward
    profile = "steward-app"
    root = provider.event(profile, "report", "Report")["message_id"]
    ancestry = dict(root_id=root, parent_id=root, thread_id="omt_report")
    event = provider.event(profile, "question", "Explain the report", kind=kind)
    event.update(ancestry)
    provider.messages[event["message_id"]].update(ancestry)
    ref = identity_ref(binding["provider_ref"], event["message_id"])
    path = transport.root / f"{ref}.json"

    def unavailable(**kwargs):
        assert ".topic." in kwargs["channel_id"]
        raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)

    with monkeypatch.context() as fault:
        fault.setattr(store, "list_sessions", unavailable)
        assert transport.admit(profile, event)["status"] == "captured"
    original = path.read_bytes()
    assert json.loads(original)["event"] == event
    assert path in transport.pending_delivery_paths()
    assert not (transport.core.root / path.name).exists()
    with monkeypatch.context() as changed:
        changed.setattr(transport, "_binding", lambda _: {**binding, "binding_id": "replacement"})
        assert transport.reconcile_request(path) == 0
        assert not (transport.core.root / path.name).exists()
    assert transport.admit(profile, {**event, "parent_id": "om_elsewhere"})["status"] == "source_conflict"
    assert transport.admit(profile, event, history_review=True)["status"] == "history_answer_held"
    assert path.read_bytes() == original

    transport.reconcile_request(path)
    request = transport.core.read_request(ref)
    assert request["source"]["topic_ref"] == identity_ref(binding["provider_ref"], event["chat_id"], root)
    assert not request.get("context_recovery")
    assert finish(runtime, request)["status"] == "completed"
    transport.reconcile_request(path)
    assert json.loads(path.read_text())["deliveries"]["terminal"]["verified"] is True
    transport.admit(profile, event)
    assert transport.core.read_request(ref)["turn_id"] == request["turn_id"]
