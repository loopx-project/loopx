"""Disposable packaged UI + native HTTP/Core fixture; model/provider are synthetic.

Run with the project's development dependencies and --output-dir outside Git.
Control files change synthetic provider readiness or start the existing
host wake/outbound owners. No real account, Goal, workspace or listener is used.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--baseline-assets-dir", type=Path)
    parser.add_argument("--invalid-editorial", action="store_true", help="Return a known invalid synthetic report to inspect owner cancellation and retained failure.")
    parser.add_argument("--host-failure", action="store_true", help="Fail the synthetic native model before an editorial result; retain the original window without retry authority.")
    parser.add_argument("--retained-executor", action="store_true", help="Keep an original configured window after selecting an executor without native scheduled-work support; readback only.")
    journey = parser.add_mutually_exclusive_group()
    journey.add_argument("--managed-session", action="store_true", help="Exercise ordinary Goal Session native work with the existing task validator, instead of a scheduled report.")
    journey.add_argument("--managed-report", action="store_true", help="Configure a calendar report for an existing local Agent Session through the packaged Goal settings.")
    journey.add_argument("--managed-calendar-task", choices=("file", "sqlite"), help="Repeat a completed, independently validated Task through the real calendar and packaged Goal settings.")
    args = parser.parse_args()
    if args.retained_executor and (args.host_failure or args.invalid_editorial or args.managed_session or args.managed_report or args.managed_calendar_task):
        parser.error("retained executor readback uses the original steward journey alone")
    if args.host_failure and (args.invalid_editorial or args.managed_session or args.managed_calendar_task):
        parser.error("select the pre-editorial report failure journey alone")
    if args.invalid_editorial and (args.managed_session or args.managed_calendar_task):
        parser.error("editorial failure requires a report journey")
    repo = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(repo), str(repo / "tests")]
    from test_native_steward_private import steward
    from test_native_steward_managed_mode import original, storage
    from test_native_steward_reports import install_model
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.chat.loopx_mode import DelegationWakeService
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService
    from loopx.extensions.lark.cli_resolution import LarkCliResolution
    from loopx.presentation.codex_accounts_api import CodexAccountService
    from loopx.capabilities.native_chat.steward_reports import StewardReports

    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="loopx-report-qa-") as directory:
        root = Path(directory)
        fixture = steward.__wrapped__(root)
        data = next(fixture)
        store, runtime, provider, transport, binding, capture, workspace = data
        managed_session = None
        local_owner = None
        if args.managed_calendar_task:
            import pytest
            from test_managed_session_calendar_tasks import setup_task
            from loopx.configure_goal import configure_goal
            from loopx.capabilities.native_chat.session_calendar_tasks import SessionCalendarTasks
            monkeypatch = pytest.MonkeyPatch()
            managed_session, actor, _, capture, task_workspace, configuration = setup_task(
                data, root, monkeypatch, args.managed_calendar_task)
            sid, managed = managed_session["session_id"], transport.managed_steward
            local_tasks = SessionCalendarTasks(runtime)
            local_owner = local_tasks
            managed_todo_id = configuration["task"]["source_todo_id"]
            configuration = {**configuration, "schedule": {**configuration["schedule"], "start_date": "2999-01-01"}}
            configure_goal(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
                periodic_report_configuration={**configuration, "enabled": False}, execute=True)
            artifact = task_workspace / "total.json"
            artifact.unlink()  # The next period must produce and validate its own artifact.
        elif args.managed_report:
            import pytest
            from test_native_steward_reports import configured_local_report
            from loopx.configure_goal import configure_goal
            monkeypatch = pytest.MonkeyPatch()
            managed_session, local_reports, configuration, managed_todo_id = configured_local_report(
                data, root, monkeypatch, "sqlite", start_date="2999-01-01")
            local_owner = local_reports
            sid = managed_session["session_id"]
            actor = local_reports.selected(sid)["actor"]
            managed = transport.managed_steward
            configure_goal(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
                periodic_report_configuration={**configuration, "enabled": False}, execute=True)
            install_model(data, root, sid)
        elif args.managed_session:
            import pytest
            from test_native_steward_turn_host import managed_fixture
            monkeypatch = pytest.MonkeyPatch()
            _, managed_session, actor, managed_todo_id, artifact, _ = managed_fixture(data, root, monkeypatch)
            sid, managed = actor["session_id"], transport.managed_steward
        else:
            sid, managed = original(data)
            storage(runtime, "file")
            plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
            actor = managed.prepare(binding["binding_id"], session_id=sid, execute=True,
                expected_plan_id=plan["plan_id"])["actor"]
            install_model(data, root, sid)
        if managed_session:
            from loopx.capabilities.native_chat.steward_reports import ManagedSessionReports
            # A seed helper also prepares a private steward. This journey uses
            # the returned local Session, not that separate preparation actor.
            local_owner = local_owner or ManagedSessionReports(runtime)
            sid = managed_session["session_id"]
            actor = local_owner.selected(sid)["actor"]
        transport.reconcile()
        if args.host_failure:
            from loopx.chat.agent import CodexChatAgentError
            from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

            def fail_report(_adapter, _prompt, event_sink):
                event_sink("turn.started", {"upstream_turn_id": "synthetic-unknown-report"})
                raise CodexChatAgentError("Synthetic report host failure.")

            CodexAppServerAdapter.start_turn = fail_report
        if args.invalid_editorial:
            helper = root / "report_model.py"
            helper.write_text(helper.read_text().replace('"request_digest": request["request_digest"]', '"request_digest": "known-invalid"'))
        if args.retained_executor:
            from datetime import datetime, timezone
            from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window
            reports = StewardReports(runtime)
            schedule = {"schema_version": "periodic_report_schedule_v0", "schedule_id": "retained-report",
                "timezone": "UTC", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "start_date": "2001-01-01"}
            plan = reports.configure(binding["binding_id"], operation="enable", schedule=schedule)["plan"]
            reports.configure(binding["binding_id"], operation="enable", schedule=schedule,
                execute=True, expected_plan_id=plan["plan_id"])
            subscription = reports.subscription(binding["binding_id"])
            admit_cadence_window(runtime_root=runtime.coordination_runtime_root, goal_id=actor["goal_id"],
                agent_id=actor["agent_id"], subscription=subscription, now=datetime.now(timezone.utc),
                subscription_resolver=lambda: subscription)
            current = transport.bindings.read()
            selected = next(row for row in current["bindings"] if row["binding_id"] == binding["binding_id"])
            selected["executor_endpoint_id"] = "antigravity"
            transport.bindings.path.write_text(json.dumps(current))
        before_calls, before_messages = capture.read_bytes(), store.messages(sid)
        server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
        server.chat_store, server.runtime_controller = store, runtime
        server.registry_path, server.runtime_root_override = runtime.registry_path, str(store.root.parent)
        server.runtime_root = runtime.coordination_runtime_root
        server.scan_roots, server.limit, server.selected_goal_id = [workspace], 20, None
        current_assets = repo / "loopx/web/chat"
        baseline_assets = args.baseline_assets_dir.resolve() if args.baseline_assets_dir else current_assets
        if not (baseline_assets / "index.html").is_file():
            raise ValueError("baseline assets must be an existing packaged Chat bundle")
        server.assets_dir, server.verbose = baseline_assets, False
        server.codex_bin, server.ssh_config_path = runtime.codex_bin, None
        server.goal_subagent_configuration_enabled = False
        server.codex_account_service = CodexAccountService(runtime.coordination_runtime_root)
        server.action_service, server.action_store = transport.core.actions, transport.core.actions.store
        server.lark_cli_resolution = LarkCliResolution(command="lark-cli", available=True,
            source="explicit", version="synthetic-browser-fixture", error_code=None)
        server.lark_runner, server.lark_private_conversations = provider, transport
        server.lark_goal_topic_runtime = SimpleNamespace(health_snapshot=lambda: {
            "steward-app": {"status": "listening"}, "notes-app": {"status": "stopped"}}, close=lambda: None)
        server.lark_app_setup_manager = SimpleNamespace(session=None, close=lambda: None)
        stop = threading.Event()
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        threading.Thread(target=server.serve_forever, daemon=True).start()
        (output / "ready.json").write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}/chat/",
            "fixture_pid": os.getpid(),
            "binding_id": binding["binding_id"], "session_id": sid,
            **({"managed_session_id": managed_session["session_id"], "goal_id": actor["goal_id"],
                "managed_todo_id": managed_todo_id} if managed_session else {}),
            **({"authority_provider": args.managed_calendar_task,
                "calendar_task_configuration": configuration} if args.managed_calendar_task else {})}))
        wake, outbound, delivery = None, None, None
        owner_start_count = 0
        restart_tokens = set()
        restart_refusals = set()
        executor_restored = False
        executor_allocated = False
        try:
            while not stop.wait(.2):
                server.assets_dir = current_assets if (output / "use-current-assets").exists() else baseline_assets
                if args.retained_executor and not executor_allocated and (output / "qualify-codex-fallback").exists():
                    from test_native_steward_managed_mode import retain_codex_fallback
                    retain_codex_fallback(store, runtime, sid)
                    executor_allocated = True
                if args.retained_executor and not executor_restored and (output / "restore-supported-executor").exists():
                    current = transport.bindings.read()
                    selected = next(row for row in current["bindings"] if row["binding_id"] == binding["binding_id"])
                    selected["executor_endpoint_id"] = "codex"
                    transport.bindings.path.write_text(json.dumps(current))
                    executor_restored = True
                provider.owner_ready = not (output / "provider-unavailable").exists()
                owners_stopped = (output / "stop-existing-wake").exists()
                if owners_stopped and wake:
                    wake.close()
                    wake = None
                restart_file = output / "restart-runtime"
                restart_token = restart_file.read_text().strip() if restart_file.is_file() else None
                if (args.managed_calendar_task and restart_token
                        and restart_token not in restart_tokens | restart_refusals):
                    with runtime.lock:
                        restart_busy = (not owners_stopped or store.load_session(sid).get("active_turn_id")
                            or any(not done.is_set() for done in runtime.turn_done_events.values()))
                    if restart_busy:
                        restart_refusals.add(restart_token)
                        (output / "restart-rejected.json").write_text(json.dumps({
                            "operation": restart_token, "reason": "stop_wake_and_await_original_work",
                            "session_id": sid, "runtime_restarted": False, "synthetic_only": True}))
                if (args.managed_calendar_task and restart_token
                        and restart_token not in restart_tokens | restart_refusals):
                    # Disposable QA only: reconstruct the normal controller over
                    # its original physical state, never reseed the fixture or
                    # retain a second wake/model owner across the restart.
                    from loopx.chat.actions import ChatActionService
                    from loopx.control_plane.collaboration.action_store import ChatActionStore
                    from loopx.chat.runtime import ChatRuntimeController
                    from loopx.chat.store import ChatSessionStore
                    from loopx.extensions.lark.private_conversations import LarkPrivateConversations
                    history, prior_session = store.messages(sid), store.load_session(sid)
                    prior_calls, prior_writes = capture.read_bytes(), list(provider.writes)
                    server.shutdown()
                    old_runtime = runtime
                    old_runtime.close()
                    store = ChatSessionStore(store.root.parent)
                    runtime = ChatRuntimeController(store=store, codex_bin=old_runtime.codex_bin,
                        project_contexts=old_runtime.project_contexts, registry_path=old_runtime.registry_path)
                    transport = LarkPrivateConversations(controller=runtime, runtime_root=store.root.parent,
                        runner=provider, cli_bin="lark-cli")
                    runtime.manager_scope_resolver = transport.bindings.steward_scope
                    transport.core.actions = ChatActionService(store=ChatActionStore(store.root / "actions"),
                        registry_path=runtime.registry_path, chat_store=store, runtime_controller=runtime,
                        workspace_roots=[workspace])
                    local_tasks = SessionCalendarTasks(runtime)
                    local_owner = local_tasks
                    server.chat_store, server.runtime_controller = store, runtime
                    server.lark_private_conversations = transport
                    server.action_service, server.action_store = transport.core.actions, transport.core.actions.store
                    threading.Thread(target=server.serve_forever, daemon=True).start()
                    assert old_runtime.closed.is_set()
                    assert store.load_session(sid) == prior_session and store.messages(sid) == history
                    assert local_owner.selected(sid)["actor"] == actor
                    assert capture.read_bytes() == prior_calls and provider.writes == prior_writes
                    restart_tokens.add(restart_token)
                    (output / "restart-readback.json").write_text(json.dumps({
                        "operation": restart_token, "runtime_restarts": len(restart_tokens),
                        "session_id": sid, "actor": actor, "message_count": len(history),
                        "prior_runtime_closed": True, "history_and_identity_preserved": True,
                        "model_or_delivery_replayed": False, "synthetic_only": True}))
                if wake is None and not owners_stopped and (output / "start-existing-owners").exists():
                    wake = DelegationWakeService(runtime, interval=.1).start()
                    owner_start_count += 1
                    if not (args.managed_report or args.managed_calendar_task) and outbound is None:
                        outbound = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {},
                            runtime_root=runtime.coordination_runtime_root, runtime_controller=runtime,
                            private_conversations=transport)
                        delivery = threading.Thread(target=outbound._reconcile_private)
                        delivery.start()
                calendar_health = local_tasks.health(sid) if args.managed_calendar_task else None
                (output / "observed.json").write_text(json.dumps({
                    "report": local_reports.health(sid) if args.managed_report else None if args.managed_calendar_task else StewardReports(runtime).health(binding["binding_id"]),
                    "same_actor": local_owner.selected(sid)["actor"] == actor if local_owner else managed.health(binding["binding_id"])["session_id"] == actor["session_id"],
                    "history_prefix_retained": store.messages(sid)[:len(before_messages)] == before_messages,
                    "model_call_count": sum(json.loads(line).get("method") == "turn/start"
                        for line in capture.read_bytes()[len(before_calls):].splitlines()),
                    "provider_writes": len(provider.writes),
                    "private_outbound_alive": delivery.is_alive() if delivery else None,
                    "private_ingress": transport.ingress.health(binding["binding_id"]),
                    "provider_history_pages": sum("+chat-messages-list" in call for call in provider.calls),
                    "existing_wake_owner_running": wake is not None,
                    "existing_wake_owner_starts": owner_start_count,
                    "retained_executor_restored": executor_restored,
                    "retained_executor_allocated": executor_allocated,
                    "runtime_restarts": len(restart_tokens),
                    "runtime_restart_rejections": len(restart_refusals),
                    **({"managed_source_present": artifact.exists(),
                        "managed_session": store.load_session(managed_session["session_id"])} if args.managed_session else {}),
                    **({"managed_report": True,
                        "managed_session": store.load_session(managed_session["session_id"])} if args.managed_report else {}),
                    **({"calendar_task": calendar_health,
                        "calendar_artifact": json.loads(artifact.read_text()) if calendar_health.get("completion_verified") else None,
                        "managed_session": store.load_session(sid)} if args.managed_calendar_task else {}),
                    "synthetic_only": True}, ensure_ascii=False))
        finally:
            if wake:
                wake.close()
            if outbound:
                outbound.close()
                delivery.join(5)
            server.shutdown()
            server.server_close()
            if managed_session:
                monkeypatch.undo()
            try:
                next(fixture)
            except StopIteration:
                pass


if __name__ == "__main__":
    main()
