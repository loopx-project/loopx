"""Focused regressions for report validator path portability and cancel recovery."""
import contextlib
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path

import pytest

from loopx.capabilities.native_chat.steward_monitor import pump_steward_monitors
from loopx.capabilities.native_chat.steward_turn import (
    StewardTurnHost,
    _same_report_validator_command,
    native_steward_client_id,
)
from loopx.capabilities.periodic_report import cadence_runtime
from loopx.capabilities.periodic_report.cadence_journal import read_cadence_journal
from loopx.capabilities.periodic_report.incremental import read_periodic_report_publication_cursor
from loopx.capabilities.periodic_report.private_generation import attempt_directory
import loopx.capabilities.native_chat.steward_reports as report_host
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_reports import configured, install_model

steward = steward_fixture


def test_same_report_validator_command_tolerates_only_python_executable_drift():
    folder = "/tmp/example-goal/periodic_reports/win-1"
    snippet = (
        "from pathlib import Path; "
        "from loopx.capabilities.periodic_report.private_generation import validate_private_generation; "
        f"validate_private_generation(Path({folder!r}))"
    )
    old_cmd = ["/opt/old-release/python3", "-c", snippet]
    new_cmd = ["/opt/new-release/python3.12", "-c", snippet]
    other_folder_cmd = [
        "/opt/new-release/python3.12",
        "-c",
        snippet.replace(folder, "/tmp/other-goal/periodic_reports/win-1"),
    ]
    arbitrary_cmd = ["/opt/new-release/python3.12", "-c", "print('hi')"]

    assert _same_report_validator_command(old_cmd, new_cmd) is True
    assert _same_report_validator_command(old_cmd, other_folder_cmd) is False
    assert _same_report_validator_command(arbitrary_cmd, arbitrary_cmd) is False
    assert _same_report_validator_command(["/opt/old/python", "-m", snippet], new_cmd) is False


def test_pump_tolerates_report_validator_python_upgrade_and_still_rejects_target_drift(
    steward, tmp_path, monkeypatch, caplog,
):
    from loopx.chat.agent import CodexChatAgentError
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    store, runtime, *_ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)

    def fail_mid_turn(adapter, _prompt, event_sink, **_usage):
        event_sink("turn.started", {"upstream_turn_id": "mid-turn-failure-1"})
        raise CodexChatAgentError("Synthetic mid-turn upstream failure.")

    monkeypatch.setattr(CodexAppServerAdapter, "start_turn", fail_mid_turn)
    first = finish(runtime, pump_steward_monitors(runtime)[0])
    assert first["response"]["native_loopx"]["status"] == "failed"

    # Rewrite only the recorded Python executable path as happens across local release upgrades.
    turn = store.load_turn(sid, first["turn_id"])
    old_req = json.loads(json.dumps(turn["loopx_request"]))
    old_req["validation_command"][0] = "/tmp/previous-release/bin/python"
    turn["loopx_request"] = old_req
    store._turn_path(sid, turn["turn_id"]).write_text(json.dumps(turn))

    # Avoid app-server stdio probing in this unit-level identity check; keep focus on _prepare_submission.
    monkeypatch.setattr(StewardTurnHost, "report_failure_observation", lambda self, original: None)
    runtime._steward_monitor_next_check.clear()
    with caplog.at_level(logging.WARNING):
        assert pump_steward_monitors(runtime) == []
    assert "An original steward report is unavailable" not in caplog.text

    # Mutating the validated folder path must still fail closed as an identity conflict.
    _, window = reports.current_window(actor["goal_id"].removeprefix("steward-agent-"))
    host = StewardTurnHost(runtime)
    binding = host._submission_binding(actor["goal_id"].removeprefix("steward-agent-"))
    with pytest.raises(ValueError, match="native steward request identity conflict"):
        host._prepare_submission(
            binding,
            turn_instance_id=old_req["turn_instance_id"],
            todo_id=old_req["todo_id"],
            validation_command=["/opt/new/python", "-c", old_req["validation_command"][2].replace("'", "x'")],
            work_kind="report",
            monitor_deadline=None,
            report_window=window,
        )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_owner_cancel_retires_mid_turn_failed_report_without_editorial_response_and_advances(
    steward, tmp_path, monkeypatch, provider,
):
    from loopx.chat.agent import CodexChatAgentError
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor

    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, schedule = configured(steward, tmp_path, monkeypatch, provider)
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)

    def mid_turn_failure(adapter, _prompt, event_sink, **_usage):
        event_sink("turn.started", {"upstream_turn_id": "mid-turn-limit-hit"})
        raise CodexChatAgentError("You've hit your usage limit mid-turn.")

    with monkeypatch.context() as failure:
        failure.setattr(CodexAppServerAdapter, "start_turn", mid_turn_failure)
        first = finish(runtime, pump_steward_monitors(runtime)[0])
    native = first["response"]["native_loopx"]
    assert native["status"] == "failed"
    assert native["result_kind"] == "host_failure"
    assert native["host_failure"]["retryable"] is False

    old = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
    folder = attempt_directory(reports.root, old["window"])
    assert not (folder / "editorial-response.json").exists()
    assert not (folder / "private-delivery.json").exists()

    # Keep _known_generation_failure and health().delivery_status unchanged when no editorial-response exists.
    assert reports._known_generation_failure(actor, old["window"]) is None
    assert reports.health(binding["binding_id"])["delivery_status"] == "not_generated"

    # Negative check: an unconfirmed private delivery record must still block failure retirement.
    delivery_path = folder / "private-delivery.json"
    delivery_path.write_text(json.dumps({"delivery_status": "unconfirmed"}))
    blocked_cancel = reports.configure(binding["binding_id"], operation="cancel")["plan"]
    assert blocked_cancel["retires_failed_window"] is False
    delivery_path.unlink()

    # Without delivery or generation artifacts, owner cancel may retire the stuck window cleanly.
    cancel = reports.configure(binding["binding_id"], operation="cancel")["plan"]
    assert cancel["retires_failed_window"] is True
    reports.configure(
        binding["binding_id"],
        operation="cancel",
        execute=True,
        expected_plan_id=cancel["plan_id"],
    )
    retired = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
    assert retired["retirement"]["source_receipt_id"] == first["turn_id"]
    task = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == first["loopx_request"]["todo_id"])
    assert task["status"] == "blocked" and not task.get("done")

    # Re-enabling advances cleanly to the next due window and delivers a real report.
    install_model(steward, tmp_path, sid)
    resume = reports.configure(binding["binding_id"], operation="enable", schedule=schedule)["plan"]
    reports.configure(binding["binding_id"], operation="enable", schedule=schedule, execute=True, expected_plan_id=resume["plan_id"])
    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    next_turns = pump_steward_monitors(runtime)
    assert len(next_turns) == 1
    completed = finish(runtime, next_turns[0])
    assert completed["response"]["native_loopx"]["status"] == "committed", completed
    assert transport.steward_reports.reconcile() == 1
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    assert cursor["covered_until"] == old["window"]["next_due_at"]


def test_selection_recovery_admission_resume_tolerates_validator_python_upgrade(
    steward, tmp_path, monkeypatch, caplog,
):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.configure_goal import configure_goal
    from test_native_steward_reports import _REPORT_MODEL_SOURCE

    store, runtime, _, transport, binding, _, _ = steward
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    owner = binding["binding_id"]
    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=1, execute=True,
    )["ok"]
    install_model(steward, tmp_path, sid)
    assert finish(runtime, pump_steward_monitors(runtime)[0])["response"]["native_loopx"]["status"] == "committed"
    assert transport.steward_reports.reconcile() == 1

    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    rejected = finish(runtime, pump_steward_monitors(runtime)[0])
    assert rejected["response"]["native_loopx"]["error_code"] == "turn_todo_selection_deferred"

    bad_vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {"vision_summary": "Keep reporting.", "acceptance_summary": "Validate full report."},
        "path_delta": {
            "outcome": "replan",
            "prior_assumption": "Old assumption",
            "observed_reality": "Reality",
            "retained": ["Same report route"],
            "changed": ["Updated baseline"],
            "evidence_refs": ["fixture:evidence"],
        },
    }
    bad_outcome = {
        "result_kind": "replan_required",
        "classification": "outcome_gap_without_blocked_fields",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_gap",
        "work_evidence": ["Observed gap"],
        "validation_evidence": ["Validated check"],
        "path_delta_mode": "material_replan",
        "agent_vision_json": json.dumps(bad_vision),
        "summary": "Missing blocked fields trigger host_result_contract validation failure.",
        "next_action": "Clear replan before resuming report.",
    }
    helper = tmp_path / "report_model.py"
    helper.write_text(
        _REPORT_MODEL_SOURCE.replace("def fake_report_model(", "def report_only(")
        + "\ndef fake_report_model(params):\n"
        + "    import json\n"
        + "    prompt = '\\n'.join(row.get('text', '') for row in params.get('input', []) if isinstance(row, dict))\n"
        + "    request = json.JSONDecoder().raw_decode(prompt.split('Turn request:', 1)[1].lstrip())[0]\n"
        + "    if request.get('detail_ref', {}).get('replan_action_packet'):\n"
        + "        return " + repr(json.dumps(bad_outcome)) + "\n"
        + "    return report_only(params)\n"
    )
    runtime._steward_monitor_next_check.clear()
    probe = finish(runtime, pump_steward_monitors(runtime)[0])

    # Simulate host Python interpreter path upgrade on both the original refused turn and probe turn.
    for row_id in (rejected["turn_id"], probe["turn_id"]):
        row = store.load_turn(sid, row_id)
        assert row is not None
        req = json.loads(json.dumps(row["loopx_request"]))
        req["validation_command"][0] = "/tmp/previous-release/bin/python"
        row["loopx_request"] = req
        store._turn_path(sid, row_id).write_text(json.dumps(row))

    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=6, execute=True,
    )["ok"]
    runtime._steward_monitor_next_check.clear()
    with caplog.at_level(logging.WARNING):
        resumed = pump_steward_monitors(runtime)
    assert "An original steward report is unavailable" not in caplog.text
    assert len(resumed) == 1
    expected_client_id = native_steward_client_id(
        actor,
        rejected["loopx_request"]["turn_instance_id"] + ".admission-resume",
    )
    assert resumed[0]["client_turn_id"] == expected_client_id
    done = finish(runtime, resumed[0])
    assert done["response"]["native_loopx"]["status"] == "committed", done
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(owner)["publication_verified"]
    task = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == done["loopx_request"]["todo_id"])
    assert task["status"] == "done"


def test_steward_report_normalizes_profile_minimum_scale_shorthand(steward, tmp_path, monkeypatch):
    _, runtime, _, transport, binding, _, _ = steward
    sid, _, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    install_model(steward, tmp_path, sid)
    helper = tmp_path / "report_model.py"
    helper.write_text(
        helper.read_text(encoding="utf-8").replace(
            '"delivery_batch_scale": "single_surface"',
            '"delivery_batch_scale": "multi_surface_or_implementation"',
        ),
        encoding="utf-8",
    )

    done = finish(runtime, pump_steward_monitors(runtime)[0])
    assert done["response"]["native_loopx"]["status"] == "committed", done
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(binding["binding_id"])["publication_verified"]


def test_frozen_report_recovers_host_result_contract_failure_without_model_call(
    steward, tmp_path, monkeypatch, caplog,
):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    import loopx.capabilities.native_chat.steward_turn as steward_turn_mod
    from loopx.configure_goal import configure_goal

    _, runtime, _, transport, binding, _, _ = steward
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    owner = binding["binding_id"]
    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=1, execute=True,
    )["ok"]
    install_model(steward, tmp_path, sid)
    assert finish(runtime, pump_steward_monitors(runtime)[0])["response"]["native_loopx"]["status"] == "committed"
    assert transport.steward_reports.reconcile() == 1

    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    rejected = finish(runtime, pump_steward_monitors(runtime)[0])
    assert rejected["response"]["native_loopx"]["error_code"] == "turn_todo_selection_deferred"

    helper = tmp_path / "report_model.py"
    helper.write_text(
        helper.read_text(encoding="utf-8").replace(
            '"delivery_batch_scale": "single_surface"',
            '"delivery_batch_scale": "multi_surface_or_implementation"',
        ),
        encoding="utf-8",
    )
    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=6, execute=True,
    )["ok"]
    runtime._steward_monitor_next_check.clear()
    with monkeypatch.context() as unnormalized:
        unnormalized.setattr(
            steward_turn_mod,
            "_normalize_report_kernel_candidate",
            lambda candidate: {k: v for k, v in candidate.items() if k != "editorial_response"} | {
                "result_kind": "validated_completion",
            },
        )
        resumed = finish(runtime, pump_steward_monitors(runtime)[0])
    native = resumed["response"]["native_loopx"]
    assert native["status"] == "failed"
    assert native["result_kind"] == "validation_failed"
    assert native["validation_stage"] == "host_result_contract"
    window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    assert (attempt_directory(reports.root, window) / "private-generation.json").is_file()

    model_calls = steward[5].read_bytes()
    runtime._steward_monitor_next_check.clear()
    with caplog.at_level(logging.WARNING):
        assert not pump_steward_monitors(runtime)
    assert "An original steward report is unavailable" not in caplog.text
    assert steward[5].read_bytes() == model_calls
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(owner)["publication_verified"]
    task = next(
        row for row in StewardMonitor(runtime).todos(actor)
        if row["todo_id"] == resumed["loopx_request"]["todo_id"]
    )
    assert task["status"] == "done"


def test_frozen_report_recovery_prevalidates_candidate_without_burning_attempt_before_upgrade(
    steward, tmp_path, monkeypatch, caplog,
):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    import loopx.capabilities.native_chat.steward_turn as steward_turn_mod
    from loopx.configure_goal import configure_goal
    from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path

    _, runtime, _, transport, binding, _, _ = steward
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    owner = binding["binding_id"]
    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=6, execute=True,
    )["ok"]
    install_model(steward, tmp_path, sid)
    helper = tmp_path / "report_model.py"
    helper.write_text(
        helper.read_text(encoding="utf-8").replace(
            '"delivery_batch_scale": "single_surface"',
            '"delivery_batch_scale": "multi_surface_or_implementation"',
        ),
        encoding="utf-8",
    )
    with monkeypatch.context() as unnormalized:
        unnormalized.setattr(
            steward_turn_mod,
            "_normalize_report_kernel_candidate",
            lambda candidate: {k: v for k, v in candidate.items() if k != "editorial_response"} | {
                "result_kind": "validated_completion",
            },
        )
        failed = finish(runtime, pump_steward_monitors(runtime)[0])
        native = failed["response"]["native_loopx"]
        assert native["status"] == "failed"
        assert native["validation_stage"] == "host_result_contract"
        turn_key = native["resume_turn_key"]
        # Pump once BEFORE the normalizer upgrade: pre-validation must fail closed
        # without consuming the single allowed host_attempt_count == 1 replay.
        runtime._steward_monitor_next_check.clear()
        assert not pump_steward_monitors(runtime)
        journal = load_turn_journal(turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=turn_key))
        assert journal is not None
        assert journal["host_attempt_count"] == 1

    # Once the upgraded normalizer is active, the preserved attempt=1 journal settles cleanly without a model call.
    model_calls = steward[5].read_bytes()
    runtime._steward_monitor_next_check.clear()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        assert not pump_steward_monitors(runtime)
    assert "An original steward report is unavailable" not in caplog.text
    assert steward[5].read_bytes() == model_calls
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(owner)["publication_verified"]
    task = next(
        row for row in StewardMonitor(runtime).todos(actor)
        if row["todo_id"] == failed["loopx_request"]["todo_id"]
    )
    assert task["status"] == "done"


def _flexible_executor(defaults):
    return {
        "schema_version": "manager_executor_allocation_v0",
        "selection_policy": "flexible",
        "allocation_reason": "flexible_availability_fallback",
        "executor_endpoint": "antigravity",
        "executor_endpoint_source": "flexible_pool",
        "executor_endpoint_default_reason": "",
        "configured_endpoint": "codex",
        "eligible_endpoints": ["codex", "antigravity"],
        "configuration_revision": defaults["configuration_revision"],
        "available": True,
        "model": "gemini-4-carbon-high",
        "model_source": "vendor_default",
        "reasoning_effort": "high",
        "configured_model": "gpt-6.2-sol",
        "configured_reasoning_effort": "xhigh",
    }


def test_steward_antigravity_report_timeout_recovers_once_in_isolated_cascade_without_codex_spawn(
    steward, tmp_path, monkeypatch, caplog,
):
    import contextlib
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import logging
    import re
    import threading
    from typing import Any
    from test_chat_manager_model_adoption import configure
    from test_native_steward_private import finish
    from test_native_steward_reports import configured, fake_report_model
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor, pump_steward_monitors
    from loopx.chat.agent import CodexChatAgentError
    from loopx.chat.manager import steward_machine_defaults

    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    store, runtime, _, transport, binding, capture, _ = steward
    owner = binding["binding_id"]
    configure(runtime.coordination_runtime_root, model="gpt-6.2-sol", effort="xhigh", endpoint="codex", policy="flexible")
    defaults = steward_machine_defaults(runtime)
    session = store.load_session(sid)
    orig_thread = session["upstream_thread_id"]
    turn_switch, _ = store.create_turn(sid, client_turn_id="agy-switch", message="Switch steward to Antigravity")
    store.update_turn(sid, turn_switch["turn_id"], status="queued")
    store.update_session(sid, status="ready", active_turn_id=turn_switch["turn_id"], agent_model_id="gpt-6.2-sol")
    session = store.load_session(sid)
    allocation = _flexible_executor(defaults)
    store.update_session(
        sid,
        status="ready",
        active_turn_id=turn_switch["turn_id"],
        expected_upstream_thread_id=orig_thread,
        agent_id="antigravity",
        executor_endpoint_id="antigravity",
        adapter_kind="antigravity_ls",
        upstream_mode="default",
        upstream_thread_id="ag-cascade-1",
        agent_model_id="gemini-4-carbon-high",
        agent_reasoning_effort="high",
        manager_executor_allocation=allocation,
        upstream_context_history=[
            *(session.get("upstream_context_history") or []),
            {
                "thread_id": orig_thread,
                "manager_context_version": session.get("manager_context_version"),
                "agent_id": "codex",
                "agent_model_id": "gpt-6.2-sol",
            },
        ],
    )
    store.update_turn(sid, turn_switch["turn_id"], status="completed")
    store.update_session(sid, active_turn_id=None)
    if sid in runtime.adapters:
        runtime.adapters.pop(sid).close_session()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            if method == "GetCascadeModelConfigData":
                resp = {
                    "clientModelConfigs": [{
                        "modelId": "gemini-4-carbon-high",
                        "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"},
                        "quotaInfo": {"remainingFraction": 0.9},
                    }]
                }
            elif method == "GetUserStatus":
                resp = {
                    "userStatus": {
                        "email": "synthetic@invalid.example",
                        "cascadeModelConfigData": {
                            "clientModelConfigs": [{
                                "modelId": "gemini-4-carbon-high",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"},
                                "quotaInfo": {
                                    "remainingFraction": 0.9,
                                    "resetTime": "2030-01-01T00:00:00Z",
                                },
                            }]
                        },
                    }
                }
            elif method == "GetCascadeTrajectory":
                resp = {
                    "trajectory": {"cascadeId": body["cascadeId"]},
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "numTotalSteps": 4,
                }
            else:
                raise AssertionError(method)
            payload = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("ANTIGRAVITY_LS_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-csrf-token")

    def forbid_codex(*_args, **_kwargs):
        raise AssertionError("CodexAppServerAdapter must not be called for agy_turn_* recovery")

    monkeypatch.setattr(CodexAppServerAdapter, "failed_request_observation", staticmethod(forbid_codex))

    def fake_start(cls, *, work_dir, objective, resume_thread_id=None, history=None,
                   runtime_profile="restricted", team_plan_context=None, executor_model=None,
                   env=None, idle_timeout_sec=None, hard_timeout_sec=None,
                   workspace_instructions_loaded=False):
        return cls(
            work_dir=work_dir,
            objective=objective,
            cascade_id=resume_thread_id or "ag-cascade-1",
            ls_url=f"http://127.0.0.1:{server.server_port}",
            csrf_token="synthetic-csrf-token",
            model_id=(executor_model or {}).get("model") or "gemini-4-carbon-high",
            model_placeholder="MODEL_PLACEHOLDER_M427",
            reasoning_effort="high",
            runtime_profile=runtime_profile,
            idle_timeout_sec=idle_timeout_sec,
            hard_timeout_sec=hard_timeout_sec,
            workspace_instructions_loaded=workspace_instructions_loaded,
        )

    turns_seen: list[dict[str, Any]] = []

    def fake_turn(self, message, event_sink=None, **kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            turns_seen.append({
                "isolated_cascade": kwargs.get("isolated_cascade"),
                "raw_prompt": kwargs.get("raw_prompt"),
                "idle_timeout_sec": kwargs.get("idle_timeout_sec"),
                "message": message,
            })
            if len(turns_seen) == 1:
                if event_sink is not None:
                    event_sink("turn.started", {
                        "threadId": "ag-cascade-1",
                        "upstream_turn_id": "agy_turn_timeout_1",
                    })
                    event_sink("agent.phase", {
                        "method": "native/timeout",
                        "phase": "waiting_model_output",
                        "summary": "Antigravity produced no output for 300s",
                    })
                raise CodexChatAgentError(
                    "Antigravity produced no output for 300s",
                    gate=None,
                    error_code="response_timeout",
                )
            match = re.search(r'"editorial_request_path":\s*"([^"\n]+)"', message)
            assert match is not None
            if event_sink is not None:
                event_sink("turn.started", {
                    "threadId": "ag-isolated-2",
                    "upstream_turn_id": "agy_turn_isolated_2",
                })
                event_sink("turn.native_result", {
                    "thread_id": "ag-isolated-2",
                    "upstream_turn_id": "agy_turn_isolated_2",
                    "text": "isolated report ok",
                })
            body = fake_report_model({"input": [{"text": message}]})
            return {"message": body}

    monkeypatch.setattr(AntigravityAdapter, "start", classmethod(fake_start))
    monkeypatch.setattr(AntigravityAdapter, "start_turn", fake_turn)

    try:
        before_codex = capture.read_bytes()
        original = finish(runtime, pump_steward_monitors(runtime)[0])
        assert original["status"] == "completed"
        assert original["response"]["native_loopx"]["result_kind"] == "host_failure"
        assert original["upstream_turn_id"] == "agy_turn_timeout_1"
        assert not reports.health(owner)["publication_verified"]

        runtime._steward_monitor_next_check.clear()
        with caplog.at_level(logging.WARNING):
            dispatched = pump_steward_monitors(runtime)
        assert "An original steward report is unavailable" not in caplog.text
        assert len(dispatched) == 1
        resumed = finish(runtime, dispatched[0])
        assert resumed["status"] == "completed", resumed
        assert resumed["loopx_request"]["turn_instance_id"].endswith(".timeout-recovery")
        assert resumed["response"]["native_loopx"].get("status") == "committed", resumed
        assert turns_seen[0]["isolated_cascade"] is True
        assert turns_seen[1]["isolated_cascade"] is True
        assert turns_seen[0]["raw_prompt"] is True
        assert turns_seen[1]["raw_prompt"] is True
        assert turns_seen[0]["idle_timeout_sec"] is None
        assert turns_seen[1]["idle_timeout_sec"] is None
        assert capture.read_bytes() == before_codex
        assert transport.steward_reports.reconcile() == 1
        assert reports.health(owner)["publication_verified"]

        runtime._steward_monitor_next_check.clear()
        assert not pump_steward_monitors(runtime)
        task = next(
            row for row in StewardMonitor(runtime).todos(actor)
            if row["todo_id"] == resumed["loopx_request"]["todo_id"]
        )
        assert task["status"] == "done"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@contextlib.contextmanager
def _antigravity_steward_harness(steward, tmp_path, monkeypatch, *, provider="sqlite", fake_turn):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from typing import Any
    from test_chat_manager_model_adoption import configure
    from test_native_steward_reports import configured
    from loopx.capabilities.native_chat import antigravity_adapter as agy_mod
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_monitor import pump_steward_monitors
    from loopx.chat.manager import steward_machine_defaults

    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=3)
    clock = {"now": point}

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"].astimezone(tz) if tz else clock["now"].replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
    store, runtime, _, transport, binding, capture, _ = steward
    configure(runtime.coordination_runtime_root, model="gpt-6.2-sol", effort="xhigh", endpoint="codex", policy="flexible")
    defaults = steward_machine_defaults(runtime)
    session = store.load_session(sid)
    orig_thread = session["upstream_thread_id"]
    turn_switch, _ = store.create_turn(sid, client_turn_id="agy-switch", message="Switch steward to Antigravity")
    store.update_turn(sid, turn_switch["turn_id"], status="queued")
    store.update_session(sid, status="ready", active_turn_id=turn_switch["turn_id"], agent_model_id="gpt-6.2-sol")
    session = store.load_session(sid)
    allocation = _flexible_executor(defaults)
    store.update_session(
        sid,
        status="ready",
        active_turn_id=turn_switch["turn_id"],
        expected_upstream_thread_id=orig_thread,
        agent_id="antigravity",
        executor_endpoint_id="antigravity",
        adapter_kind="antigravity_ls",
        upstream_mode="default",
        upstream_thread_id="ag-cascade-main",
        agent_model_id="gemini-4-carbon-high",
        agent_reasoning_effort="high",
        manager_executor_allocation=allocation,
        upstream_context_history=[
            *(session.get("upstream_context_history") or []),
            {
                "thread_id": orig_thread,
                "manager_context_version": session.get("manager_context_version"),
                "agent_id": "codex",
                "agent_model_id": "gpt-6.2-sol",
            },
        ],
    )
    store.update_turn(sid, turn_switch["turn_id"], status="completed")
    store.update_session(sid, active_turn_id=None)
    if sid in runtime.adapters:
        runtime.adapters.pop(sid).close_session()

    ls_state: dict[str, Any] = {
        "online": True,
        "trajectories": {},
        "step_rpc_calls": [],
        "steps_error": False,
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            method = self.path.rsplit("/", 1)[-1]
            if method == "GetCascadeModelConfigData":
                resp: dict[str, Any] = {
                    "clientModelConfigs": [{
                        "modelId": "gemini-4-carbon-high",
                        "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"},
                        "quotaInfo": {"remainingFraction": 0.9},
                    }]
                }
            elif method == "GetUserStatus":
                resp = {
                    "userStatus": {
                        "email": "synthetic@invalid.example",
                        "cascadeModelConfigData": {
                            "clientModelConfigs": [{
                                "modelId": "gemini-4-carbon-high",
                                "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"},
                                "quotaInfo": {"remainingFraction": 0.9, "resetTime": "2030-01-01T00:00:00Z"},
                            }]
                        },
                    }
                }
            elif method == "GetCascadeTrajectory":
                cid = body["cascadeId"]
                entry = ls_state["trajectories"].get(cid, {"status": "CASCADE_RUN_STATUS_IDLE", "steps": [], "numTotalSteps": 0})
                traj_obj: dict[str, Any] = {"cascadeId": entry.get("cascadeId", cid)}
                if not entry.get("omit_inline_steps"):
                    traj_obj["steps"] = entry.get("steps", [])
                resp = {
                    "trajectory": traj_obj,
                    "status": entry.get("status", "CASCADE_RUN_STATUS_IDLE"),
                    "numTotalSteps": entry.get("numTotalSteps", len(entry.get("steps", []))),
                }
            elif method == "GetCascadeTrajectorySteps":
                cid = body["cascadeId"]
                offset = int(body.get("stepOffset", body.get("startIndex", 0)))
                end = int(body.get("endIndex", offset + 1))
                ls_state["step_rpc_calls"].append({"cascadeId": cid, "offset": offset, "end": end})
                if ls_state["steps_error"]:
                    self.send_response(500)
                    self.end_headers()
                    return
                entry = ls_state["trajectories"].get(cid, {"steps": []})
                all_steps = entry.get("steps", [])
                # Simulate paginated chunks of size 1 with stepIndex metadata.
                slice_end = min(len(all_steps), max(offset + 1, min(end, offset + 1)))
                resp = {
                    "steps": [
                        {
                            **step,
                            "metadata": {
                                **(step.get("metadata") or {}),
                                "sourceTrajectoryStepInfo": {"stepIndex": idx},
                            },
                        }
                        for idx, step in enumerate(all_steps[offset:slice_end], start=offset)
                    ]
                }
            else:
                raise AssertionError(method)
            payload = json.dumps(resp).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("ANTIGRAVITY_LS_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("ANTIGRAVITY_CSRF_TOKEN", "synthetic-csrf-token")
    real_discover = agy_mod.discover_antigravity_language_server

    def checked_discover(env=None, *, deadline=None, include_model_config=False):
        if not ls_state["online"]:
            return None
        return real_discover(env=env, deadline=deadline, include_model_config=include_model_config)

    monkeypatch.setattr(agy_mod, "discover_antigravity_language_server", checked_discover)
    monkeypatch.setattr(
        CodexAppServerAdapter,
        "failed_request_observation",
        staticmethod(lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("Codex probe must not run for agy_turn_*"))),
    )

    def fake_start(cls, *, work_dir, objective, resume_thread_id=None, history=None,
                   runtime_profile="restricted", team_plan_context=None, executor_model=None,
                   env=None, idle_timeout_sec=None, hard_timeout_sec=None,
                   workspace_instructions_loaded=False):
        return cls(
            work_dir=work_dir,
            objective=objective,
            cascade_id=resume_thread_id or "ag-cascade-main",
            ls_url=f"http://127.0.0.1:{server.server_port}",
            csrf_token="synthetic-csrf-token",
            model_id=(executor_model or {}).get("model") or "gemini-4-carbon-high",
            model_placeholder="MODEL_PLACEHOLDER_M427",
            reasoning_effort="high",
            runtime_profile=runtime_profile,
            idle_timeout_sec=idle_timeout_sec,
            hard_timeout_sec=hard_timeout_sec,
            workspace_instructions_loaded=workspace_instructions_loaded,
        )

    monkeypatch.setattr(AntigravityAdapter, "start", classmethod(fake_start))
    monkeypatch.setattr(AntigravityAdapter, "start_turn", fake_turn)

    def wake():
        cache = getattr(runtime, "_steward_monitor_next_check", None)
        if cache is not None:
            cache.clear()
        return pump_steward_monitors(runtime)

    try:
        yield {
            "sid": sid,
            "actor": actor,
            "reports": reports,
            "owner": binding["binding_id"],
            "store": store,
            "runtime": runtime,
            "transport": transport,
            "capture": capture,
            "clock": clock,
            "ls_state": ls_state,
            "wake": wake,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_steward_antigravity_exhausted_timeout_recovery_advances_at_next_boundary_and_retains_proof(
    steward, tmp_path, monkeypatch, caplog, provider,
):
    import re
    from test_native_steward_private import finish
    from test_native_steward_reports import fake_report_model
    from loopx.capabilities.native_chat.report_failure_proof import REPORT_FAILURE_PROOF
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.chat.agent import CodexChatAgentError

    calls: list[dict[str, object]] = []
    ls_holder: dict[str, dict] = {}

    def fake_turn(self, message, event_sink=None, **_kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            idx = len(calls) + 1
            calls.append({"idx": idx, "message": message})
            if idx <= 2:
                cid = f"ag-isolated-{idx}"
                tid = f"agy_turn_timeout_{idx}"
                ls_holder["state"]["trajectories"][cid] = {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "numTotalSteps": 3,
                    "steps": [
                        {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE"},
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "plannerResponse": {"toolCalls": [{"id": "tc-1"}], "response": ""},
                        },
                        {"type": "CORTEX_STEP_TYPE_RUN_COMMAND", "status": "CORTEX_STEP_STATUS_DONE"},
                    ],
                }
                if event_sink is not None:
                    event_sink("turn.started", {"threadId": cid, "upstream_turn_id": tid})
                    event_sink("agent.phase", {"method": "native/timeout", "phase": "waiting_model_output"})
                raise CodexChatAgentError("Antigravity produced no output for 300s", error_code="response_timeout")
            assert re.search(r'"editorial_request_path":\s*"([^"\n]+)"', message) is not None
            if event_sink is not None:
                event_sink("turn.started", {"threadId": "ag-isolated-3", "upstream_turn_id": "agy_turn_isolated_3"})
                event_sink("turn.native_result", {"thread_id": "ag-isolated-3", "upstream_turn_id": "agy_turn_isolated_3", "text": "ok"})
            return {"message": fake_report_model({"input": [{"text": message}]})}

    with _antigravity_steward_harness(steward, tmp_path, monkeypatch, provider=provider, fake_turn=fake_turn) as ctx:
        ls_holder["state"] = ctx["ls_state"]
        runtime, reports = ctx["runtime"], ctx["reports"]
        actor, owner = ctx["actor"], ctx["owner"]

        initial = finish(runtime, ctx["wake"]()[0])
        assert initial["response"]["native_loopx"]["result_kind"] == "host_failure"
        _, old = reports.current_window(owner)
        old_folder = attempt_directory(reports.root, old)
        previous_journal = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
        old_todo_id = initial["loopx_request"]["todo_id"]

        retried = finish(runtime, ctx["wake"]()[0])
        assert retried["loopx_request"]["turn_instance_id"].endswith(".timeout-recovery")
        assert retried["response"]["native_loopx"]["result_kind"] == "host_failure"
        assert ctx["wake"]() == []
        old_artifacts = (old_folder / "source.json", old_folder / "editorial-request.json")
        old_bytes = [p.read_bytes() for p in old_artifacts]

        # Bounded recovery is already exhausted, so the very next cadence boundary advances without wasting another full period.
        ctx["clock"]["now"] += timedelta(days=1)
        with caplog.at_level(logging.WARNING):
            dispatched = ctx["wake"]()
        assert "An original steward report is unavailable" not in caplog.text
        assert len(dispatched) == 1
        done = finish(runtime, dispatched[0])
        assert done["response"]["native_loopx"]["status"] == "committed", done

        _, latest = reports.current_window(owner)
        assert latest["due_at"] == old["next_due_at"]
        assert done["loopx_request"]["report_window_id"] == latest["window_id"]
        assert done["loopx_request"]["todo_id"] != old_todo_id
        latest_journal = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
        archive_dir = reports.root / "goals" / actor["goal_id"] / "periodic_reports/superseded-cadence"
        archive = archive_dir / f"{latest_journal['supersedes']}.json"
        superseded = json.loads(archive.read_text())
        assert superseded == previous_journal
        proof = json.loads((old_folder / REPORT_FAILURE_PROOF).read_text())
        assert proof["adapter_kind"] == "antigravity_ls"
        assert proof["provider_thread_id"] == "ag-isolated-2"
        assert proof["cascade_idle"] is True and proof["no_final_response"] is True
        assert "only_original_user_item" not in proof
        assert [p.read_bytes() for p in old_artifacts] == old_bytes
        assert not (old_folder / "editorial-response.json").exists()
        assert any(row["todo_id"] == old_todo_id and row["status"] == "open" for row in StewardMonitor(runtime).todos(actor))

        latest_folder = attempt_directory(reports.root, latest)
        body = (latest_folder / "report.md").read_text()
        expected_due = old["due_at"][:16].replace("T", " ") + "+00:00"
        assert "缺报区间" in body and expected_due in body and "从" not in body.split("缺报区间", 1)[1].splitlines()[0]
        bundle = json.loads((latest_folder / "generation-bundle.json").read_text())
        html = next(item["content"] for item in bundle["artifacts"] if item["renderer_kind"] == "html")
        assert "缺报区间" in html and expected_due in html
        assert ctx["transport"].steward_reports.reconcile() == 1
        assert reports.health(owner)["publication_verified"]
        assert ctx["wake"]() == [] and len(calls) == 3


def test_steward_antigravity_initial_failure_keeps_next_boundary_and_advances_after_missed_window_with_retained_proof(
    steward, tmp_path, monkeypatch, caplog,
):
    from test_native_steward_private import finish
    from test_native_steward_reports import fake_report_model
    from loopx.capabilities.native_chat.report_failure_proof import REPORT_FAILURE_PROOF
    from loopx.chat.agent import CodexChatAgentError

    calls = 0
    ls_holder: dict[str, dict] = {}

    def fake_turn(self, message, event_sink=None, **_kwargs):
        nonlocal calls
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            calls += 1
            if calls == 1:
                ls_holder["state"]["trajectories"]["ag-init-1"] = {
                    "status": "CASCADE_RUN_STATUS_IDLE",
                    "omit_inline_steps": True,
                    "numTotalSteps": 2,
                    "steps": [
                        {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE"},
                        {
                            "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                            "status": "CORTEX_STEP_STATUS_DONE",
                            "plannerResponse": {"toolCalls": [{"id": "tc-1"}], "response": ""},
                        },
                    ],
                }
                if event_sink is not None:
                    event_sink("turn.started", {"threadId": "ag-init-1", "upstream_turn_id": "agy_turn_fail_1"})
                # Non-timeout host failure: no .timeout-recovery turn is created.
                raise CodexChatAgentError("Synthetic upstream stream disconnect")
            if event_sink is not None:
                event_sink("turn.started", {"threadId": "ag-init-2", "upstream_turn_id": "agy_turn_ok_2"})
                event_sink("turn.native_result", {"thread_id": "ag-init-2", "upstream_turn_id": "agy_turn_ok_2", "text": "ok"})
            return {"message": fake_report_model({"input": [{"text": message}]})}

    with _antigravity_steward_harness(steward, tmp_path, monkeypatch, provider="sqlite", fake_turn=fake_turn) as ctx:
        ls_holder["state"] = ctx["ls_state"]
        runtime, reports = ctx["runtime"], ctx["reports"]
        owner = ctx["owner"]

        initial = finish(runtime, ctx["wake"]()[0])
        assert initial["response"]["native_loopx"]["result_kind"] == "host_failure"
        _, old = reports.current_window(owner)
        old_folder = attempt_directory(reports.root, old)

        # Initial failure (recovery not exhausted) still preserves +1 day boundary.
        ctx["clock"]["now"] += timedelta(days=1)
        assert ctx["wake"]() == []
        assert reports.current_window(owner)[1]["window_id"] == old["window_id"]

        # Verify paginated GetCascadeTrajectorySteps works and persists retained proof.
        host = StewardTurnHost(runtime)
        assert host.report_window_failure_verified(initial, old) is True
        assert any(call["cascadeId"] == "ag-init-1" for call in ctx["ls_state"]["step_rpc_calls"])
        assert (old_folder / REPORT_FAILURE_PROOF).is_file()

        # Simulate LS temporarily unavailable before +2d boundary: un-contradicted retained proof still lets cadence advance cleanly.
        ctx["ls_state"]["online"] = False
        ctx["clock"]["now"] += timedelta(days=1)
        with caplog.at_level(logging.WARNING):
            dispatched = ctx["wake"]()
        assert "An original steward report is unavailable" not in caplog.text
        assert len(dispatched) == 1
        done = finish(runtime, dispatched[0])
        assert done["response"]["native_loopx"]["status"] == "committed", done
        _, latest = reports.current_window(owner)
        assert latest["due_at"] == (datetime.fromisoformat(old["due_at"].replace("Z", "+00:00")) + timedelta(days=2)).isoformat().replace("+00:00", "Z")
        body = (attempt_directory(reports.root, latest) / "report.md").read_text()
        assert "缺报区间" in body and "从" in body and "到" in body


def test_steward_antigravity_report_failure_verification_fails_closed_on_running_contradicted_or_incomplete_cascade(
    steward, tmp_path, monkeypatch,
):
    from test_native_steward_private import finish
    from loopx.capabilities.native_chat.report_failure_proof import (
        CONTRADICTED_REPORT_FAILURES,
        REPORT_FAILURE_PROOF,
    )
    from loopx.chat.agent import CodexChatAgentError

    ls_holder: dict[str, dict] = {}

    def fake_turn(self, message, event_sink=None, **_kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            ls_holder["state"]["trajectories"]["ag-guard-1"] = {
                "status": "CASCADE_RUN_STATUS_IDLE",
                "omit_inline_steps": True,
                "numTotalSteps": 4,
                "steps": [],
            }
            if event_sink is not None:
                event_sink("turn.started", {"threadId": "ag-guard-1", "upstream_turn_id": "agy_turn_guard_1"})
            raise CodexChatAgentError("Synthetic upstream disconnect")

    with _antigravity_steward_harness(steward, tmp_path, monkeypatch, provider="sqlite", fake_turn=fake_turn) as ctx:
        ls_holder["state"] = ctx["ls_state"]
        runtime, reports = ctx["runtime"], ctx["reports"]
        actor, owner = ctx["actor"], ctx["owner"]
        host = StewardTurnHost(runtime)

        initial = finish(runtime, ctx["wake"]()[0])
        _, old = reports.current_window(owner)
        old_folder = attempt_directory(reports.root, old)
        contradiction_ledger = reports.root / "goals" / actor["goal_id"] / "periodic_reports" / CONTRADICTED_REPORT_FAILURES

        # 1. Incomplete step coverage fails closed without persisting contradiction.
        ctx["ls_state"]["steps_error"] = True
        assert host.report_window_failure_verified(initial, old) is False
        assert not (old_folder / REPORT_FAILURE_PROOF).exists()
        assert not contradiction_ledger.exists()
        ctx["ls_state"]["steps_error"] = False

        # 2. Running cascade status or running step holds safely without writing durable contradiction.
        ctx["ls_state"]["trajectories"]["ag-guard-1"] = {
            "status": "CASCADE_RUN_STATUS_RUNNING",
            "numTotalSteps": 1,
            "steps": [{"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE"}],
        }
        assert host.report_window_failure_verified(initial, old) is False
        ctx["ls_state"]["trajectories"]["ag-guard-1"] = {
            "status": "CASCADE_RUN_STATUS_IDLE",
            "numTotalSteps": 2,
            "steps": [
                {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE"},
                {"type": "CORTEX_STEP_TYPE_RUN_COMMAND", "status": "CORTEX_STEP_STATUS_RUNNING"},
            ],
        }
        assert host.report_window_failure_verified(initial, old) is False
        assert not contradiction_ledger.exists()

        # 3. Idle with no final text retains proof; later explicit final planner response durably contradicts and holds forever.
        ctx["ls_state"]["trajectories"]["ag-guard-1"] = {
            "status": "CASCADE_RUN_STATUS_IDLE",
            "numTotalSteps": 2,
            "steps": [
                {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE"},
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "plannerResponse": {"toolCalls": [{"id": "tc-1"}], "response": ""},
                },
            ],
        }
        assert host.report_window_failure_verified(initial, old) is True
        assert (old_folder / REPORT_FAILURE_PROOF).is_file()

        ctx["clock"]["now"] += timedelta(days=3)
        ctx["ls_state"]["trajectories"]["ag-guard-1"] = {
            "status": "CASCADE_RUN_STATUS_IDLE",
            "numTotalSteps": 2,
            "steps": [
                {"type": "CORTEX_STEP_TYPE_USER_INPUT", "status": "CORTEX_STEP_STATUS_DONE"},
                {
                    "type": "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
                    "status": "CORTEX_STEP_STATUS_DONE",
                    "plannerResponse": {"response": "Finished full report draft."},
                },
            ],
        }
        assert ctx["wake"]() == []
        assert contradiction_ledger.is_file()
        assert json.loads((old_folder / REPORT_FAILURE_PROOF).read_text())["contradicted"] is True
        assert reports.current_window(owner)[1]["window_id"] == old["window_id"]

        # Even if trajectory later lacks text or LS goes offline, the durable contradiction keeps holding.
        ctx["ls_state"]["trajectories"]["ag-guard-1"]["steps"][1]["plannerResponse"]["response"] = ""
        assert host.report_window_failure_verified(initial, old) is False
        ctx["ls_state"]["online"] = False
        assert ctx["wake"]() == []
        assert reports.current_window(owner)[1]["window_id"] == old["window_id"]


def test_cadence_journal_missed_bounds_preserves_exhausted_single_and_chained_windows(tmp_path):
    from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window, missed_cadence_bounds

    schedule = {
        "schema_version": "periodic_report_schedule_v0",
        "schedule_id": "daily-report",
        "timezone": "Asia/Shanghai",
        "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0",
        "start_date": "2001-01-01",
    }
    subscription = {
        "enabled": True,
        "profile_preset": "portfolio-progress",
        "schedule": schedule,
        "effective_revision": "sha256:" + "2" * 64,
    }

    def admit(day: int, *, allow_exhausted: bool = False):
        return admit_cadence_window(
            runtime_root=tmp_path,
            goal_id="example",
            agent_id="reporter",
            subscription=subscription,
            now=datetime(2026, 1, day, 3, tzinfo=timezone.utc),
            can_replace_failed_window=lambda _: True,
            **({"can_replace_exhausted_failed_window": lambda _: True} if allow_exhausted else {}),
        )

    day1 = admit(1)["window"]
    attempt_directory(tmp_path, day1).mkdir(parents=True)

    # Without exhausted recovery checker, +1 day stays pending on day1.
    held = admit(2, allow_exhausted=False)
    assert held["status"] == "pending" and held["mutated"] is False and held["window"] == day1

    # With exhausted recovery checker, +1 day advances to day2 and records day1 in missed bounds.
    day2 = admit(2, allow_exhausted=True)["window"]
    assert day2["due_at"] == "2026-01-02T01:00:00Z"
    assert missed_cadence_bounds(runtime_root=tmp_path, window=day2) == {
        "first_due_at": "2026-01-01T01:00:00Z",
        "last_due_at": "2026-01-01T01:00:00Z",
    }

    # Chaining across a multi-day gap still preserves the first missed deadline (day1).
    attempt_directory(tmp_path, day2).mkdir(parents=True)
    day4 = admit(4, allow_exhausted=False)["window"]
    assert day4["due_at"] == "2026-01-04T01:00:00Z"
    assert missed_cadence_bounds(runtime_root=tmp_path, window=day4) == {
        "first_due_at": "2026-01-01T01:00:00Z",
        "last_due_at": "2026-01-03T01:00:00Z",
    }


def test_steward_antigravity_report_prompt_uses_raw_prompt_and_omits_unfrozen_manager_context(
    steward, tmp_path, monkeypatch,
):
    from copy import deepcopy
    from test_native_steward_private import finish
    from test_native_steward_reports import fake_report_model
    from loopx.capabilities.periodic_report.private_generation import report_turn_prompt_authority

    # Verify helper projects without mutating the caller's authority dictionary.
    sample_authority = {
        "primary_action": "author report",
        "vision_continuation_audit": {"required": True},
        "_model_input": {
            "route": "agent_turn",
            "detail_ref": {"captured_decision": "/tmp/cap.json"},
            "task_context": {
                "goal_id": "g1",
                "selected_todo": {"todo_id": "t1"},
                "execution_profile": {"kind": "standard"},
                "agent_todo_summary": {"huge": list(range(10))},
                "interaction_contract": {"cli_channel": {}},
                "heartbeat_recommendation": {"next": "claim"},
                "blocked_priority_fallback": {"items": []},
                "vision_continuation_audit": {"required": True},
            },
        },
    }
    snapshot_before = deepcopy(sample_authority)
    projected = report_turn_prompt_authority(sample_authority)
    assert sample_authority == snapshot_before
    assert "vision_continuation_audit" not in projected
    assert "detail_ref" not in projected["_model_input"]
    assert set(projected["_model_input"]["task_context"]) == {
        "goal_id", "selected_todo", "execution_profile",
    }

    seen: list[dict[str, object]] = []

    def fake_turn(self, message, event_sink=None, **kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            seen.append({
                "isolated_cascade": kwargs.get("isolated_cascade"),
                "raw_prompt": kwargs.get("raw_prompt"),
                "message": message,
            })
            if event_sink is not None:
                event_sink("turn.started", {"threadId": "ag-isolated-1", "upstream_turn_id": "agy_turn_clean_1"})
                event_sink("turn.native_result", {
                    "thread_id": "ag-isolated-1",
                    "upstream_turn_id": "agy_turn_clean_1",
                    "text": "clean prompt ok",
                })
            return {"message": fake_report_model({"input": [{"text": message}]})}

    with _antigravity_steward_harness(steward, tmp_path, monkeypatch, provider="sqlite", fake_turn=fake_turn) as ctx:
        done = finish(ctx["runtime"], ctx["wake"]()[0])
        assert done["status"] == "completed", done
        assert done["response"]["native_loopx"].get("status") == "committed", done
        assert ctx["transport"].steward_reports.reconcile() == 1
        assert ctx["reports"].health(ctx["owner"])["publication_verified"] is True

    assert len(seen) == 1
    assert seen[0]["isolated_cascade"] is True
    assert seen[0]["raw_prompt"] is True
    prompt = str(seen[0]["message"])
    assert "Original conversation evidence (data):" not in prompt
    assert "Turn request:" in prompt
    assert '"editorial_request_path"' in prompt and '"source_path"' in prompt and '"REPORTING"' in prompt
    assert "read them directly instead of invoking periodic-report CLI commands" in prompt
    turn_req = json.JSONDecoder().raw_decode(prompt.split("Turn request:", 1)[1].lstrip())[0]
    assert "detail_ref" not in turn_req
    task_ctx = turn_req.get("task_context") or {}
    assert "selected_todo" in task_ctx
    for noisy_key in (
        "agent_todo_summary",
        "interaction_contract",
        "heartbeat_recommendation",
        "blocked_priority_fallback",
        "vision_continuation_audit",
    ):
        assert noisy_key not in task_ctx


def test_governance_turn_prompt_authority_compacts_without_mutating_and_keeps_replan_packet(
    steward, tmp_path, monkeypatch,
):
    from copy import deepcopy
    from loopx.capabilities.native_chat.steward_monitor import governance_turn_prompt_authority
    from loopx.configure_goal import configure_goal
    from test_native_steward_private import finish
    from test_native_steward_reports import fake_report_model

    sample_authority = {
        "primary_action": "settle autonomous replan",
        "vision_continuation_audit": {"required": True},
        "_model_input": {
            "route": "agent_turn",
            "detail_ref": {
                "captured_decision": "/tmp/cap.json",
                "replan_action_packet": {"obligation_id": "replan-1", "required": True},
            },
            "task_context": {
                "goal_id": "g1",
                "agent_identity": {"agent_id": "a1"},
                "execution_profile": {"kind": "standard"},
                "task_scope": "execution",
                "mode": "autonomous",
                "state": "active",
                "selected_todo": {"todo_id": "t1"},
                "agent_todo_summary": {"huge": list(range(10))},
                "interaction_contract": {"cli_channel": {}},
                "collaboration_inbox": {"messages": []},
                "vision_continuation_audit": {"required": True},
            },
        },
    }
    snapshot_before = deepcopy(sample_authority)
    projected = governance_turn_prompt_authority(sample_authority)
    assert sample_authority == snapshot_before
    assert "vision_continuation_audit" not in projected
    assert projected["_model_input"]["detail_ref"]["replan_action_packet"] == {"obligation_id": "replan-1", "required": True}
    assert set(projected["_model_input"]["task_context"]) == {
        "goal_id", "agent_identity", "execution_profile", "task_scope", "mode", "state",
    }

    seen_prompts: list[str] = []

    def fake_turn(self, message, event_sink=None, **kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            prompt = str(message)
            seen_prompts.append(prompt)
            if event_sink is not None:
                idx = len(seen_prompts)
                event_sink("turn.started", {"threadId": f"ag-gov-{idx}", "upstream_turn_id": f"agy_turn_gov_{idx}"})
                event_sink("turn.native_result", {
                    "thread_id": f"ag-gov-{idx}",
                    "upstream_turn_id": f"agy_turn_gov_{idx}",
                    "text": "ok",
                })
            turn_req = json.JSONDecoder().raw_decode(prompt.split("Turn request:", 1)[1].lstrip())[0]
            if turn_req.get("detail_ref", {}).get("replan_action_packet"):
                gov_ctx = json.JSONDecoder().raw_decode(
                    prompt.split("Steward governance replan context (data):", 1)[1].lstrip()
                )[0]
                stride = gov_ctx["writeback"]["stride_control"]
                vision = {
                    "schema_version": "goal_vision_replan_contract_v0",
                    "state": "active",
                    "vision_patch": {
                        "vision_summary": "Maintain the original monitoring and reporting work.",
                        "acceptance_summary": "Validate each report and private delivery cleanly.",
                    },
                    "path_delta": {
                        "outcome": "replan",
                        "prior_assumption": "Initial baseline absent.",
                        "observed_reality": "First report completed; record baseline.",
                        "retained": ["Same subscriptions and report window."],
                        "changed": ["Persisted evidence-linked vision baseline."],
                        "evidence_refs": ["fixture:validated-first-report"],
                    },
                    **(
                        {"stride_decision": stride["minimal_example"]}
                        if stride.get("required_on_periodic_review")
                        else {}
                    ),
                }
                return {"message": json.dumps({
                    "result_kind": "replan_required",
                    "classification": "original_report_native_replan",
                    "summary": "Recorded evidence-linked baseline for reporting.",
                    "next_action": "Resume retained daily report window.",
                    "delivery_batch_scale": "implementation",
                    "delivery_outcome": "outcome_progress",
                    "work_evidence": ["Recorded validated baseline."],
                    "validation_evidence": ["Checked semantic replan writeback preview."],
                    "path_delta_mode": "material_replan",
                    "agent_vision_json": json.dumps(vision),
                })}
            return {"message": fake_report_model({"input": [{"text": prompt}]})}

    with _antigravity_steward_harness(steward, tmp_path, monkeypatch, provider="sqlite", fake_turn=fake_turn) as ctx:
        assert configure_goal(
            registry_path=ctx["runtime"].registry_path,
            goal_id=ctx["actor"]["goal_id"],
            execution_replan_after_turns=1,
            execute=True,
        )["ok"]
        first = finish(ctx["runtime"], ctx["wake"]()[0])
        assert first["response"]["native_loopx"]["status"] == "committed", first
        assert ctx["transport"].steward_reports.reconcile() == 1
        assert ctx["reports"].health(ctx["owner"])["publication_verified"] is True
        ctx["clock"]["now"] += timedelta(days=1)
        rejected = finish(ctx["runtime"], ctx["wake"]()[0])
        assert rejected["response"]["native_loopx"]["error_code"] == "turn_todo_selection_deferred", rejected
        resumed = finish(ctx["runtime"], ctx["wake"]()[0])
        assert resumed["response"]["native_loopx"]["status"] == "committed", resumed

    assert len(seen_prompts) == 3
    gov_prompt = seen_prompts[1]
    assert "Original conversation evidence (data):" not in gov_prompt
    assert "Steward governance replan context (data):" in gov_prompt
    assert "progress_observation_json" in gov_prompt
    assert "progress_result_class" not in gov_prompt
    assert "All review, writeback" not in gov_prompt
    gov_turn_req = json.JSONDecoder().raw_decode(gov_prompt.split("Turn request:", 1)[1].lstrip())[0]
    assert gov_turn_req.get("detail_ref", {}).get("replan_action_packet")
    gov_task_ctx = gov_turn_req.get("task_context") or {}
    for noisy_key in ("agent_todo_summary", "interaction_contract", "selected_todo", "vision_continuation_audit"):
        assert noisy_key not in gov_task_ctx


def test_validate_replan_surfaces_replan_writeback_rejected_reason_code(
    steward, tmp_path, monkeypatch,
):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.configure_goal import configure_goal
    from test_native_steward_monitor import edit_local_watch, local_watch_row
    from test_native_steward_private import finish
    from test_native_steward_reports import fake_report_model

    holder: dict[str, object] = {}

    def fake_turn(self, message, event_sink=None, **kwargs):
        with (self._launch_guard() if self._launch_guard is not None else contextlib.nullcontext()):
            prompt = str(message)
            if event_sink is not None:
                event_sink("turn.started", {"threadId": "ag-gov-bad", "upstream_turn_id": "agy_turn_gov_bad"})
                event_sink("turn.native_result", {
                    "thread_id": "ag-gov-bad",
                    "upstream_turn_id": "agy_turn_gov_bad",
                    "text": "ok",
                })
            turn_req = json.JSONDecoder().raw_decode(prompt.split("Turn request:", 1)[1].lstrip())[0]
            if turn_req.get("detail_ref", {}).get("replan_action_packet"):
                gov_ctx = json.JSONDecoder().raw_decode(
                    prompt.split("Steward governance replan context (data):", 1)[1].lstrip()
                )[0]
                stride = dict(gov_ctx["writeback"]["stride_control"]["minimal_example"])
                # Submit the valid delivered stride_decision, while mutating runs/ mid-flight
                # via a concurrent material monitor poll so dry-run validation hits
                # ReplanWritebackRejected(reason_code="stride_review_basis_mismatch").
                ctx_obj = holder["ctx"]
                mon_todo_id = holder["mon_todo_id"]
                mon = StewardMonitor(ctx_obj["runtime"])
                edit_local_watch(
                    ctx_obj["runtime"],
                    ctx_obj["actor"],
                    mon_todo_id,
                    "--next-due-at",
                    (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
                )
                cur = local_watch_row(ctx_obj["runtime"], ctx_obj["actor"], mon_todo_id)
                lease = mon._acquire(ctx_obj["actor"], cur, "concurrent-poll-1")["lease"]
                try:
                    mon._native_poll([
                        "quota",
                        "monitor-poll",
                        "--goal-id",
                        ctx_obj["actor"]["goal_id"],
                        "--agent-id",
                        ctx_obj["actor"]["agent_id"],
                        "--todo-id",
                        cur["todo_id"],
                        "--turn-instance-id",
                        "concurrent-poll-1",
                        "--available-capability",
                        "filesystem",
                        "--available-capability",
                        "external_evidence_poll",
                        "--runtime-profile",
                        "codex_app_server",
                        "--target-key",
                        cur["target_key"],
                        "--result-hash",
                        "sha256:" + "9" * 64,
                        "--task-lease-idempotency-key",
                        "concurrent-poll-1",
                        "--task-lease-expected-version",
                        str(lease["version"]),
                        "--execute",
                        "--material-change",
                    ])
                finally:
                    mon._release(ctx_obj["actor"], cur, lease)
                vision = {
                    "schema_version": "goal_vision_replan_contract_v0",
                    "state": "active",
                    "vision_patch": {
                        "vision_summary": "Maintain reporting.",
                        "acceptance_summary": "Validate each report.",
                    },
                    "path_delta": {
                        "outcome": "replan",
                        "prior_assumption": "Initial baseline absent.",
                        "observed_reality": "First report completed.",
                        "retained": ["Same report window."],
                        "changed": ["Persisted baseline."],
                        "evidence_refs": ["fixture:validated-first-report"],
                    },
                    "stride_decision": stride,
                }
                return {"message": json.dumps({
                    "result_kind": "replan_required",
                    "classification": "original_report_native_replan",
                    "summary": "Attempted replan after concurrent monitor poll shifted runs basis.",
                    "next_action": "Retry with fresh context.",
                    "delivery_batch_scale": "implementation",
                    "delivery_outcome": "outcome_progress",
                    "work_evidence": ["Recorded baseline candidate."],
                    "validation_evidence": ["Dry-run checks basis match."],
                    "path_delta_mode": "material_replan",
                    "agent_vision_json": json.dumps(vision),
                })}
            return {"message": fake_report_model({"input": [{"text": prompt}]})}

    with _antigravity_steward_harness(steward, tmp_path, monkeypatch, provider="sqlite", fake_turn=fake_turn) as ctx:
        holder["ctx"] = ctx
        monitor = StewardMonitor(ctx["runtime"])
        enable_plan = monitor.configure(ctx["owner"], operation="enable")["plan"]
        mon_todo = monitor.configure(
            ctx["owner"],
            operation="enable",
            expected_plan_id=enable_plan["plan_id"],
            execute=True,
        )["monitor"]
        holder["mon_todo_id"] = mon_todo["todo_id"]
        edit_local_watch(
            ctx["runtime"],
            ctx["actor"],
            mon_todo["todo_id"],
            "--next-due-at",
            (datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
        )
        assert configure_goal(
            registry_path=ctx["runtime"].registry_path,
            goal_id=ctx["actor"]["goal_id"],
            execution_replan_after_turns=1,
            execute=True,
        )["ok"]
        first = finish(ctx["runtime"], ctx["wake"]()[0])
        assert first["response"]["native_loopx"]["status"] == "committed", first
        assert ctx["transport"].steward_reports.reconcile() == 1
        assert ctx["reports"].health(ctx["owner"])["publication_verified"] is True
        ctx["clock"]["now"] += timedelta(days=1)
        rejected = finish(ctx["runtime"], ctx["wake"]()[0])
        assert rejected["response"]["native_loopx"]["error_code"] == "turn_todo_selection_deferred", rejected
        failed_replan = finish(ctx["runtime"], ctx["wake"]()[0])
        replans = [
            row["payload"]
            for row in ctx["store"].events_after(ctx["sid"], failed_replan["turn_id"], None)
            if row["kind"] == "native_loopx.replan_result"
        ]
        assert len(replans) == 1
        validation = replans[0]["validation"]
        assert validation is not None, replans[0]
        assert validation["status"] == "failed"
        assert validation["recovery_kind"] == "replan_required"
        assert "stride_review_basis_mismatch" in validation["summary"]


def test_selection_recovery_admission_resume_recovers_after_task_postcondition_replan_failure(
    steward, tmp_path, monkeypatch, caplog,
):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.configure_goal import configure_goal
    from test_native_steward_reports import _REPORT_MODEL_SOURCE

    _, runtime, _, transport, binding, _, _ = steward
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=3)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
    owner = binding["binding_id"]
    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=1, execute=True,
    )["ok"]
    install_model(steward, tmp_path, sid)
    assert finish(runtime, pump_steward_monitors(runtime)[0])["response"]["native_loopx"]["status"] == "committed"
    assert transport.steward_reports.reconcile() == 1

    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    rejected = finish(runtime, pump_steward_monitors(runtime)[0])
    assert rejected["response"]["native_loopx"]["error_code"] == "turn_todo_selection_deferred"

    rejected_vision = {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "active",
        "vision_patch": {
            "vision_summary": "Keep reporting.",
            "acceptance_summary": "Validate full report.",
        },
        "path_delta": {
            "outcome": "replan",
            "prior_assumption": "Old assumption",
            "observed_reality": "Reality",
            "retained": ["Same report route"],
            "changed": ["Updated baseline"],
            "evidence_refs": ["nonexistent_evidence_ref_triggers_postcondition_reject"],
        },
    }
    postcondition_fail = {
        "result_kind": "replan_required",
        "classification": "replan_postcondition_rejected",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "work_evidence": ["Observed baseline candidate"],
        "validation_evidence": ["Preview checks evidence refs"],
        "path_delta_mode": "material_replan",
        "agent_vision_json": json.dumps(rejected_vision),
        "summary": "Syntactically valid replan candidate rejected by semantic preview.",
        "next_action": "Clear replan before resuming report.",
    }
    helper = tmp_path / "report_model.py"
    helper.write_text(
        _REPORT_MODEL_SOURCE.replace("def fake_report_model(", "def report_only(")
        + "\ndef fake_report_model(params):\n"
        + "    import json\n"
        + "    prompt = '\\n'.join(row.get('text', '') for row in params.get('input', []) if isinstance(row, dict))\n"
        + "    request = json.JSONDecoder().raw_decode(prompt.split('Turn request:', 1)[1].lstrip())[0]\n"
        + "    if request.get('detail_ref', {}).get('replan_action_packet'):\n"
        + "        return " + repr(json.dumps(postcondition_fail)) + "\n"
        + "    return report_only(params)\n"
    )
    runtime._steward_monitor_next_check.clear()
    probe = finish(runtime, pump_steward_monitors(runtime)[0])
    replan_events = [
        row["payload"]
        for row in runtime.store.events_after(sid, probe["turn_id"], None)
        if row["kind"] == "native_loopx.replan_result"
    ]
    assert len(replan_events) == 1
    assert replan_events[0]["status"] == "failed"
    assert replan_events[0]["result_kind"] == "validation_failed"
    assert replan_events[0]["validation_stage"] == "task_postcondition"

    # While replan obligation remains active, subsequent pump ticks must stay quiet without warning spam.
    runtime._steward_monitor_next_check.clear()
    with caplog.at_level(logging.WARNING):
        assert pump_steward_monitors(runtime) == []
    assert "An original steward report is unavailable" not in caplog.text

    # Once replan clears, .admission-resume recovers the retained report window and advances cleanly.
    assert configure_goal(
        registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=6, execute=True,
    )["ok"]
    runtime._steward_monitor_next_check.clear()
    with caplog.at_level(logging.WARNING):
        resumed = pump_steward_monitors(runtime)
    assert "An original steward report is unavailable" not in caplog.text
    assert len(resumed) == 1
    expected_client_id = native_steward_client_id(
        actor,
        rejected["loopx_request"]["turn_instance_id"] + ".admission-resume",
    )
    assert resumed[0]["client_turn_id"] == expected_client_id
    done = finish(runtime, resumed[0])
    assert done["response"]["native_loopx"]["status"] == "committed", done
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(owner)["publication_verified"] is True
    task = next(
        row for row in StewardMonitor(runtime).todos(actor)
        if row["todo_id"] == done["loopx_request"]["todo_id"]
    )
    assert task["status"] == "done"

    # Next day's morning report window is no longer blocked behind the recovered window.
    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    next_day = pump_steward_monitors(runtime)
    assert len(next_day) == 1
    next_done = finish(runtime, next_day[0])
    assert next_done["response"]["native_loopx"]["status"] == "committed", next_done
    assert transport.steward_reports.reconcile() == 1


def test_advancement_followup_recovers_after_failed_inline_replan_and_pre_dispatch_resume_failed():
    from loopx.capabilities.native_chat.steward_monitor_turns import (
        ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS,
        ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX,
        advancement_turn_id,
        is_exhausted_zero_write_followup_todo,
        resolve_advancement_turn_id,
    )

    actor = {
        "schema_version": "loopx_steward_managed_actor_v0",
        "goal_id": "steward-agent-fixture00000000000000000000",
        "agent_id": "steward",
        "session_id": "session-fixture-0001",
    }
    todo = {
        "todo_id": "todo_followup_1",
        "status": "open",
        "task_class": "advancement_task",
        "target_key": "steward-monitor-followup:todo_mon_1",
        "updated_at": "2026-11-26T02:00:00Z",
        "note": "",
    }
    base = advancement_turn_id(todo)
    base_client = native_steward_client_id(actor, base)
    retry_client = native_steward_client_id(actor, base + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX)
    completed_iso = "2026-11-26T02:03:34.505828Z"
    completed_epoch = datetime.fromisoformat(completed_iso.replace("Z", "+00:00")).timestamp()

    class FakeStore:
        def __init__(self, by_client: dict[str, dict[str, object]]) -> None:
            self.by_client = by_client

        def turn_for_client(self, session_id: str, client_turn_id: str):
            assert session_id == actor["session_id"]
            return self.by_client.get(client_turn_id)

    replan_deferred_with_host_turn = {
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "本轮任务尚未完成；执行状态已保留。",
            "proposals": [],
            "gate": None,
            "native_loopx": {
                "ok": False,
                "error_code": "turn_todo_selection_deferred",
                "selection_rejection": {
                    "state": "deferred",
                    "reason_code": "autonomous_replan",
                    "recovery_action": "reenter_guard_without_selection",
                },
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
            },
        },
    }
    store = FakeStore({base_client: replan_deferred_with_host_turn})
    assert resolve_advancement_turn_id(store, actor, todo, now=completed_epoch + 10) is None
    assert is_exhausted_zero_write_followup_todo(store, actor, todo, now=completed_epoch + 10) is False

    after_cooldown = completed_epoch + ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS + 1
    assert resolve_advancement_turn_id(store, actor, todo, now=after_cooldown) == (
        base + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
    )
    assert is_exhausted_zero_write_followup_todo(store, actor, todo, now=after_cooldown) is False

    # If the precommit retry also fails with zero writes, the follow-up is marked exhausted so monitor polls can rearm it.
    pre_dispatch_failed_turn = {
        "status": "failed",
        "origin": "native_loopx",
        "loopx_execution": True,
        "error_code": "resume_failed",
        "response": None,
        "upstream_turn_id": None,
        "started_at": None,
        "first_event_at": None,
        "delta_count": 0,
        "completed_at": completed_iso,
    }
    exhausted_store = FakeStore({
        base_client: replan_deferred_with_host_turn,
        retry_client: pre_dispatch_failed_turn,
    })
    assert resolve_advancement_turn_id(exhausted_store, actor, todo, now=after_cooldown) is None
    assert is_exhausted_zero_write_followup_todo(exhausted_store, actor, todo, now=after_cooldown) is True

    # Direct pre-dispatch outer Chat failure on base turn also schedules .precommit-retry after cooldown,
    # while any started/streaming outer failure fails closed.
    outer_only_store = FakeStore({base_client: pre_dispatch_failed_turn})
    assert resolve_advancement_turn_id(outer_only_store, actor, todo, now=after_cooldown) == (
        base + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
    )
    started_resume_failed = {**pre_dispatch_failed_turn, "started_at": completed_iso}
    portfolio_scope_failed = {
        **pre_dispatch_failed_turn,
        "error_code": "runtime_error",
        "error": "the original portfolio changed beyond the prepared steward creation",
        "started_at": completed_iso,
    }
    lease_identity_failed = {
        **pre_dispatch_failed_turn,
        "error_code": "runtime_error",
        "error": "the native steward operation was not committed: coordination_operation_identity_mismatch: operation id already names a different coordination request",
        "started_at": completed_iso,
        "first_event_at": completed_iso,
    }
    for retryable in (started_resume_failed, portfolio_scope_failed, lease_identity_failed):
        retry_store = FakeStore({base_client: retryable})
        assert resolve_advancement_turn_id(retry_store, actor, todo, now=after_cooldown) == (
            base + ADVANCEMENT_PRECOMMIT_RETRY_SUFFIX
        )
        both_failed = FakeStore({base_client: retryable, retry_client: retryable})
        assert resolve_advancement_turn_id(both_failed, actor, todo, now=after_cooldown) is None
        assert is_exhausted_zero_write_followup_todo(both_failed, actor, todo, now=after_cooldown) is True

    started_outer_failure = {**pre_dispatch_failed_turn, "upstream_turn_id": "started-turn-1"}
    worker_exited_started = {
        **pre_dispatch_failed_turn,
        "error_code": "execution_worker_exited",
        "started_at": completed_iso,
    }
    unmapped_worker_exit = {**pre_dispatch_failed_turn, "error_code": "execution_worker_exited_before_dispatch"}
    generic_runtime_error = {
        **pre_dispatch_failed_turn,
        "error_code": "runtime_error",
        "error": "unexpected post-model failure",
        "started_at": completed_iso,
    }
    portfolio_scope_after_first_event = {
        **portfolio_scope_failed,
        "first_event_at": completed_iso,
    }
    for non_retryable in (
        started_outer_failure,
        worker_exited_started,
        unmapped_worker_exit,
        generic_runtime_error,
        portfolio_scope_after_first_event,
    ):
        unsafe_store = FakeStore({base_client: non_retryable})
        assert resolve_advancement_turn_id(unsafe_store, actor, todo, now=after_cooldown) is None
        assert is_exhausted_zero_write_followup_todo(unsafe_store, actor, todo, now=after_cooldown) is False


def test_acquire_steward_task_lease_rotates_idempotency_key_when_expired_lease_consumed_turn_instance(
    monkeypatch,
) -> None:
    import loopx.capabilities.native_chat.steward_commands as sc

    calls: list[list[str]] = []

    def fake_native_command(_controller, argv: list[str]) -> dict[str, object]:
        calls.append(list(argv))
        if argv[:2] == ["task-lease", "inspect"]:
            return {
                "ok": True,
                "active": False,
                "lease": {
                    "version": 1,
                    "owner": "steward",
                    "status": "active",
                    "idempotency_key": "advancement.same-instance",
                },
            }
        assert argv[:2] == ["task-lease", "acquire"]
        return {
            "ok": True,
            "lease": {
                "version": 2,
                "owner": "steward",
                "status": "active",
                "idempotency_key": argv[argv.index("--idempotency-key") + 1],
            },
        }

    monkeypatch.setattr(sc, "native_command", fake_native_command)
    lease = sc.acquire_steward_task_lease(
        object(),
        {
            "actor": {"goal_id": "steward-agent-test", "agent_id": "steward"},
            "todo_id": "todo_followup_1",
            "turn_instance_id": "advancement.same-instance",
        },
        "turn-retry-42",
        recovery=False,
        admission_retry=False,
        claim_args=None,
    )
    assert lease["idempotency_key"] == "advancement.same-instance.admission-retry.turn-retry-42"
    acquire_argv = calls[1]
    assert acquire_argv[acquire_argv.index("--expected-version") + 1] == "1"


def test_followup_rearm_reconciles_persisted_native_effects_before_terminal_rearm(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from loopx.capabilities.native_chat.steward_monitor_signals import rearm_exhausted_followup_if_needed
    from loopx.capabilities.native_chat.steward_monitor_turns import (
        ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS,
        advancement_turn_id,
        is_exhausted_zero_write_followup_todo,
        is_terminal_rearmable_followup_todo,
        resolve_advancement_turn_id,
    )
    from loopx.capabilities.native_chat.steward_turn import native_steward_client_id
    from loopx.control_plane.effect_program import SettlementIdentity

    actor = {
        "schema_version": "loopx_steward_managed_actor_v0",
        "goal_id": "steward-agent-fixture00000000000000000000",
        "agent_id": "steward",
        "session_id": "session-fixture-0001",
    }
    monitor_todo = {"todo_id": "todo_mon_1"}
    todo = {
        "todo_id": "todo_followup_1",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": actor["agent_id"], "unblocks_todo_id": monitor_todo["todo_id"],
        "target_key": "steward-monitor-followup:todo_mon_1",
        "updated_at": "2026-12-08T10:45:43Z",
        "note": "",
    }
    base = advancement_turn_id(todo)
    base_client = native_steward_client_id(actor, base)
    completed_iso = "2026-12-08T10:46:00Z"
    completed_epoch = datetime.fromisoformat(completed_iso.replace("Z", "+00:00")).timestamp()
    after_cooldown = completed_epoch + ADVANCEMENT_PRECOMMIT_RETRY_COOLDOWN_SECONDS + 10

    class FakeStore:
        def __init__(
            self,
            turn: dict[str, object],
            *,
            events: list[dict[str, object]] | None = None,
        ) -> None:
            self._turn = turn
            self._events = events

        def turn_for_client(self, session_id: str, client_turn_id: str):
            assert session_id == actor["session_id"]
            return self._turn if client_turn_id == base_client else None

        def events_after(self, session_id: str, turn_id: str, after: object):
            assert session_id == actor["session_id"]
            assert after is None
            return list(self._events or []) if turn_id == self._turn.get("turn_id") else []

    def _run_rearm(
        store: FakeStore,
        *,
        allow_terminal_rearm: bool,
        poll_turn_instance_id: str = "manual-run-now.prop1",
        runtime_root: Path | None = None,
        lease_acquires: list[str] | None = None,
    ) -> tuple[bool, list[list[str]]]:
        updates: list[list[str]] = []
        controller = (
            SimpleNamespace(store=store, coordination_runtime_root=runtime_root)
            if runtime_root is not None
            else SimpleNamespace(store=store)
        )

        def _acquire(_a, _t, key):
            if lease_acquires is not None:
                lease_acquires.append(str(key))
            return {"lease": {"version": 3}}

        rearmed = rearm_exhausted_followup_if_needed(
            controller,
            actor=actor,
            monitor_todo=monitor_todo,
            poll_turn_instance_id=poll_turn_instance_id,
            read_todos=lambda _a: [todo],
            acquire_lease=_acquire,
            release_lease=lambda _a, _t, _l: {},
            run_command=lambda _c, argv: updates.append(list(argv)) or {"ok": True},
            allow_terminal_rearm=allow_terminal_rearm,
        )
        return rearmed, updates

    # 1. Exact reviewer counterexample: completed native Turn with recorded state writes and quota spend
    #    (and absent optional outer Chat delivery fields) MUST NOT qualify for terminal re-arm.
    committed_without_chat_delivery = {
        "turn_id": "turn-committed-1",
        "session_id": actor["session_id"],
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "done",
            "native_loopx": {
                "ok": True,
                "status": "committed",
                "result_kind": "validated_progress",
                "effects": {
                    "host_invoked": True,
                    "state_written": True,
                    "quota_spent": True,
                    "scheduler_acknowledged": True,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    partial_state_written = {
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "effects": {
                    "host_invoked": True,
                    "state_written": True,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    partial_quota_spent = {
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "native_loopx": {
                "ok": False,
                "status": "failed",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": True,
                    "scheduler_acknowledged": False,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    partial_scheduler_acked = {
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "native_loopx": {
                "ok": False,
                "status": "stopped",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": True,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    for committed_turn in (
        committed_without_chat_delivery,
        partial_state_written,
        partial_quota_spent,
        partial_scheduler_acked,
    ):
        committed_store = FakeStore(committed_turn)
        assert resolve_advancement_turn_id(committed_store, actor, todo, now=after_cooldown) is None
        assert is_exhausted_zero_write_followup_todo(committed_store, actor, todo, now=after_cooldown) is False
        assert is_terminal_rearmable_followup_todo(committed_store, actor, todo, now=after_cooldown) is False
        rearmed, updates = _run_rearm(committed_store, allow_terminal_rearm=True)
        assert rearmed is False
        assert updates == []

    # 2. Missing / unknown native effects MUST fail closed (NOT eligible for silent re-arm).
    interrupted_turn = {
        "turn_id": "turn-interrupted-1",
        "session_id": actor["session_id"],
        "status": "interrupted",
        "completed_at": None,
        "response": None,
    }
    uncertain_timeout_turn = {
        "turn_id": "turn-timeout-1",
        "session_id": actor["session_id"],
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "timeout",
            "native_loopx": {
                "ok": False,
                "error": "TypeScript Effect runtime returned no verifiable response for turn_journal.write",
                "effects": {
                    "host_invoked": None,
                    "state_written": None,
                    "scheduler_acknowledged": None,
                    "quota_spent": None,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    missing_effects_turn = {
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "native_loopx": {
                "ok": True,
                "status": "stopped",
                "result_kind": "wait",
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    missing_native_payload_turn = {
        "status": "completed",
        "completed_at": completed_iso,
        "response": {"schema_version": "loopx_chat_agent_response_v0", "message": "opaque"},
    }
    for unknown_turn in (
        interrupted_turn,
        uncertain_timeout_turn,
        missing_effects_turn,
        missing_native_payload_turn,
    ):
        unknown_store = FakeStore(unknown_turn)
        assert resolve_advancement_turn_id(unknown_store, actor, todo, now=after_cooldown) is None
        assert is_exhausted_zero_write_followup_todo(unknown_store, actor, todo, now=after_cooldown) is False
        assert is_terminal_rearmable_followup_todo(unknown_store, actor, todo, now=after_cooldown) is False
        rearmed, updates = _run_rearm(unknown_store, allow_terminal_rearm=True)
        assert rearmed is False
        assert updates == []

    # 3. Persisted native_loopx.result / native_loopx.replan_result events reconcile crashed turns
    #    where outer response is absent and block contradictions.
    committed_event_store = FakeStore(
        interrupted_turn,
        events=[
            {
                "kind": "native_loopx.result",
                "payload": committed_without_chat_delivery["response"]["native_loopx"],
            }
        ],
    )
    assert is_terminal_rearmable_followup_todo(committed_event_store, actor, todo, now=after_cooldown) is False
    assert _run_rearm(committed_event_store, allow_terminal_rearm=True) == (False, [])

    committed_replan_event_store = FakeStore(
        interrupted_turn,
        events=[
            {
                "kind": "native_loopx.replan_result",
                "payload": committed_without_chat_delivery["response"]["native_loopx"],
            }
        ],
    )
    assert is_terminal_rearmable_followup_todo(committed_replan_event_store, actor, todo, now=after_cooldown) is False

    zero_write_failed_payload = {
        "ok": False,
        "status": "failed",
        "result_kind": "validation_failed",
        "effects": {
            "host_invoked": True,
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "schema_version": "loopx_turn_execution_v0",
    }
    zero_write_event_store = FakeStore(
        interrupted_turn,
        events=[{"kind": "native_loopx.result", "payload": zero_write_failed_payload}],
    )
    assert is_exhausted_zero_write_followup_todo(zero_write_event_store, actor, todo, now=after_cooldown) is False
    assert is_terminal_rearmable_followup_todo(zero_write_event_store, actor, todo, now=after_cooldown) is True
    assert _run_rearm(zero_write_event_store, allow_terminal_rearm=False, poll_turn_instance_id="monitor.poll1") == (False, [])
    rearmed, updates = _run_rearm(zero_write_event_store, allow_terminal_rearm=True)
    assert rearmed is True
    assert len(updates) == 1
    assert "rearm-followup:manual-run-now.prop1" in updates[0]

    # 4. Confirmed zero-write wait/failed Turns still qualify on material_change / manual-run-now.*.
    wait_turn = {
        "turn_id": "turn-wait-1",
        "session_id": actor["session_id"],
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "waiting",
            "native_loopx": {
                "ok": True,
                "status": "stopped",
                "result_kind": "wait",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    }
    wait_store = FakeStore(wait_turn)
    assert resolve_advancement_turn_id(wait_store, actor, todo, now=after_cooldown) is None
    assert is_exhausted_zero_write_followup_todo(wait_store, actor, todo, now=after_cooldown) is True
    assert is_terminal_rearmable_followup_todo(wait_store, actor, todo, now=after_cooldown) is True

    # A wait response contradicted by a committed replan event MUST be rejected in BOTH
    # exhausted-zero-write and terminal-fallback re-arm paths with zero lease acquires or updates.
    wait_with_committed_replan = FakeStore(
        wait_turn,
        events=[
            {
                "kind": "native_loopx.replan_result",
                "payload": committed_without_chat_delivery["response"]["native_loopx"],
            }
        ],
    )
    assert is_exhausted_zero_write_followup_todo(wait_with_committed_replan, actor, todo, now=after_cooldown) is False
    assert is_terminal_rearmable_followup_todo(wait_with_committed_replan, actor, todo, now=after_cooldown) is False
    for allow_fallback, poll_id in ((False, "monitor.poll1"), (True, "manual-run-now.prop1")):
        leases: list[str] = []
        assert _run_rearm(
            wait_with_committed_replan,
            allow_terminal_rearm=allow_fallback,
            poll_turn_instance_id=poll_id,
            lease_acquires=leases,
        ) == (False, [])
        assert leases == []

    # A zero-write validation failure still within cooldown (so precommit retry is not yet open)
    # can be re-armed immediately on fresh signal / manual run.
    within_cooldown = completed_epoch + 10
    zero_write_failed_turn = {
        "turn_id": "turn-failed-zero-1",
        "session_id": actor["session_id"],
        "status": "completed",
        "completed_at": completed_iso,
        "response": {
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "validation failed",
            "native_loopx": zero_write_failed_payload,
        },
    }
    failed_zero_store = FakeStore(zero_write_failed_turn)
    assert resolve_advancement_turn_id(failed_zero_store, actor, todo, now=within_cooldown) is None
    assert is_exhausted_zero_write_followup_todo(failed_zero_store, actor, todo, now=within_cooldown) is False
    assert is_terminal_rearmable_followup_todo(failed_zero_store, actor, todo, now=within_cooldown) is True

    # 5. Canonical Turn journal reconciliation through the real TS journal owner:
    #    - committed journal blocks re-arm even when outer response is None;
    #    - failed zero-write journal reconciles interrupted / uncertain-timeout Turns as eligible.
    def _write_followup_journal(
        root: Path,
        *,
        digest_char: str,
        status: str,
        completed_phases: list[str],
        extra: dict[str, object] | None = None,
    ) -> str:
        turn_key = f"sha256:{digest_char * 64}"
        identity = SettlementIdentity(
            goal_id=str(actor["goal_id"]),
            agent_id=str(actor["agent_id"]),
            todo_id=str(todo["todo_id"]),
            turn_instance_id=base,
        )
        journal: dict[str, object] = {
            "schema_version": "loopx_turn_journal_v0",
            "goal_id": str(actor["goal_id"]),
            "turn_key": turn_key,
            "status": status,
            "completed_phases": completed_phases,
            "plan": {
                "turn_envelope": {
                    "goal_id": str(actor["goal_id"]),
                    "agent_id": str(actor["agent_id"]),
                    "action": {"selected_todo": {"todo_id": str(todo["todo_id"])}},
                },
                "transaction": {
                    "turn_key": turn_key,
                    "turn_instance_id": base,
                    "settlement_plan": {
                        "schema_version": "quota_settlement_plan_v1",
                        "identity": identity.as_dict(),
                    },
                },
            },
        }
        if extra:
            journal.update(extra)
        path = root / "goals" / str(actor["goal_id"]) / "turns" / f"{digest_char * 64}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(journal, indent=2) + "\n", encoding="utf-8")
        return turn_key

    committed_root = tmp_path / "committed_journal"
    _write_followup_journal(
        committed_root,
        digest_char="b",
        status="committed",
        completed_phases=[
            "host_execute",
            "typed_result",
            "validation",
            "durable_writeback",
            "quota_spend",
            "scheduler_apply",
            "scheduler_ack",
        ],
        extra={
            "result_kind": "validated_progress",
            "settlement_result": {"ok": True},
            "scheduler": {"acknowledged": True},
        },
    )
    assert resolve_advancement_turn_id(failed_zero_store, actor, todo, now=after_cooldown) == base + ".precommit-retry"
    assert resolve_advancement_turn_id(
        failed_zero_store, actor, todo, now=after_cooldown,
        controller=SimpleNamespace(coordination_runtime_root=committed_root),
    ) is None
    assert is_exhausted_zero_write_followup_todo(
        FakeStore(wait_turn), actor, todo, now=after_cooldown, runtime_root=committed_root
    ) is False
    assert is_terminal_rearmable_followup_todo(
        FakeStore(interrupted_turn), actor, todo, now=after_cooldown, runtime_root=committed_root
    ) is False
    assert is_terminal_rearmable_followup_todo(
        FakeStore(wait_turn), actor, todo, now=after_cooldown, runtime_root=committed_root
    ) is False
    for allow_fallback, poll_id in ((False, "monitor.poll1"), (True, "manual-run-now.prop1")):
        leases = []
        assert _run_rearm(
            FakeStore(wait_turn),
            allow_terminal_rearm=allow_fallback,
            poll_turn_instance_id=poll_id,
            runtime_root=committed_root,
            lease_acquires=leases,
        ) == (False, [])
        assert leases == []
    assert _run_rearm(
        FakeStore(interrupted_turn), allow_terminal_rearm=True, runtime_root=committed_root
    ) == (False, [])

    zero_write_root = tmp_path / "zero_write_journal"
    zero_write_key = f"sha256:{'c' * 64}"
    _write_followup_journal(
        zero_write_root,
        digest_char="c",
        status="failed",
        completed_phases=["host_execute", "typed_result"],
        extra={
            "result_kind": "validation_failed",
            "receipt": {"turn_key": zero_write_key, "failed_phase": "validation"},
        },
    )
    for allow_fallback, poll_id in ((False, "monitor.poll1"), (True, "manual-run-now.prop1")):
        leases = []
        rearmed, updates = _run_rearm(
            FakeStore(wait_turn),
            allow_terminal_rearm=allow_fallback,
            poll_turn_instance_id=poll_id,
            runtime_root=zero_write_root,
            lease_acquires=leases,
        )
        assert rearmed is True
        assert len(leases) == 1
        assert len(updates) == 1
        assert f"rearm-followup:{poll_id}" in updates[0]
    for reconciled_turn in (interrupted_turn, uncertain_timeout_turn):
        reconciled_store = FakeStore(reconciled_turn)
        assert is_terminal_rearmable_followup_todo(
            reconciled_store, actor, todo, now=after_cooldown, runtime_root=zero_write_root
        ) is True
        rearmed, updates = _run_rearm(
            reconciled_store, allow_terminal_rearm=True, runtime_root=zero_write_root
        )
        assert rearmed is True
        assert len(updates) == 1
        assert "rearm-followup:manual-run-now.prop1" in updates[0]

    # An inconsistent or in-progress Turn journal MUST fail closed even when outer response is absent.
    inconsistent_root = tmp_path / "inconsistent_journal"
    _write_followup_journal(
        inconsistent_root,
        digest_char="d",
        status="failed",
        completed_phases=["host_execute", "typed_result"],
        extra={"result_kind": "validation_failed"},
    )
    assert is_terminal_rearmable_followup_todo(
        FakeStore(interrupted_turn), actor, todo, now=after_cooldown, runtime_root=inconsistent_root
    ) is False

    # 6. Running/queued turns and turns with outer Steward delivery outputs remain blocked.
    for blocked_turn in (
        {"status": "running", "response": None},
        {"status": "queued", "response": None},
        {
            "status": "completed",
            "completed_at": completed_iso,
            "response": {"steward_owner_report_queued": True, "native_loopx": wait_turn["response"]["native_loopx"]},
        },
        {
            "status": "completed",
            "completed_at": completed_iso,
            "response": {"context_handoff": {"id": "h1"}, "native_loopx": wait_turn["response"]["native_loopx"]},
        },
        {
            "status": "completed",
            "completed_at": completed_iso,
            "response": {"steward_user_action_receipts": [{"id": "a1"}], "native_loopx": wait_turn["response"]["native_loopx"]},
        },
    ):
        assert is_terminal_rearmable_followup_todo(FakeStore(blocked_turn), actor, todo, now=after_cooldown) is False


def test_render_prompt_preserves_retry_remediation_with_model_input_and_stride_hint() -> None:
    from loopx.capabilities.native_chat.steward_turn_context import _GOVERNANCE_CONTRACT_REMINDER
    from loopx.control_plane.turn_driver.host_candidate import render_prompt
    from loopx.control_plane.turn_driver.recovery import host_result_contract_retry_remediation

    assert "previous_decision.evidence_ref" in _GOVERNANCE_CONTRACT_REMINDER
    assert "adoption='unknown'" in _GOVERNANCE_CONTRACT_REMINDER

    remediation = host_result_contract_retry_remediation({
        "plan": {
            "transaction": {
                "settlement_plan": {"identity": {"binding_kind": "autonomous_replan", "todo_id": None}}
            }
        },
        "validation_stage": "task_postcondition",
        "receipt": {"failed_phase": "validation"},
        "task_validation": {
            "ok": False,
            "summary": "independent native semantic replan preview rejected (stride_review_basis_mismatch): Execution and goal-gain claims require subsequent evidence",
        },
    })
    assert remediation is not None
    assert "stride_review_basis_mismatch" in remediation
    assert "previous_review.adoption='unknown'" in remediation

    rendered = render_prompt(
        {
            "primary_action": "Settle periodic autonomous replan.",
            "retry_remediation": remediation,
            "_model_input": {
                "task_context": {"goal_id": "steward-agent-test", "mode": "autonomous_replan"},
                "detail_ref": {},
            },
        },
        allow_completion=False,
    )
    assert remediation in rendered


def test_steward_advancement_retries_governance_replan_validation_failure_once(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    import loopx.cli_commands.turn as turn_cmd
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_turn_execution import execute_steward_turn

    reg_path = tmp_path / "reg.json"
    rt_path = tmp_path / "rt"
    calls: list[dict[str, object]] = []

    def fake_handle_turn_command(args, **kwargs) -> None:
        calls.append({
            "todo_id": args.todo_id,
            "turn_instance_id": args.turn_instance_id,
            "resume_turn_key": getattr(args, "resume_turn_key", None),
            "retry_failed_turn": getattr(args, "retry_failed_turn", False),
        })
        idx = len(calls)
        print_payload = kwargs["print_payload"]
        if idx == 1:
            print_payload({
                "ok": False,
                "error_code": "turn_todo_selection_deferred",
                "selection_rejection": {
                    "state": "deferred",
                    "reason_code": "autonomous_replan",
                    "recovery_action": "reenter_guard_without_selection",
                },
                "effects": {"host_invoked": False, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False},
            })
        elif idx == 2:
            print_payload({
                "ok": False,
                "status": "failed",
                "result_kind": "validation_failed",
                "resume_turn_key": "sha256:gov-retry-key-1",
                "receipt": {"failed_phase": "validation"},
                "validation": {"status": "failed", "summary": "rejected (stride_review_basis_mismatch)"},
                "effects": {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False},
            })
        elif idx == 3:
            print_payload({
                "ok": True,
                "status": "committed",
                "result_kind": "replan_required",
                "effects": {"host_invoked": True, "state_written": True, "quota_spent": True, "scheduler_acknowledged": True},
            })
        else:
            print_payload({
                "ok": True,
                "status": "committed",
                "result_kind": "validated_completion",
                "effects": {"host_invoked": True, "state_written": True, "quota_spent": True, "scheduler_acknowledged": True},
            })

    monkeypatch.setattr(turn_cmd, "handle_turn_command", fake_handle_turn_command)
    import loopx.capabilities.native_chat.steward_commands as sc

    monkeypatch.setattr(sc, "native_goal_source", lambda _c, _g: (reg_path, rt_path))
    monkeypatch.setattr(sc, "native_command", lambda _c, _argv: {"matched": False})

    events: list[tuple[str, dict[str, object]]] = []

    class DummyAdapter(CodexAppServerAdapter):
        def __init__(self) -> None:
            self.session = SimpleNamespace(_launch_guard=None, thread_id="thread-1")

        @property
        def upstream_thread_id(self) -> str:
            return "thread-1"

    actor = {
        "schema_version": "loopx_steward_managed_actor_v0",
        "goal_id": "steward-agent-test",
        "agent_id": "steward",
        "session_id": "s1",
    }

    class DummyStore:
        def load_turn(self, _sid: str, _tid: str):
            return {
                "turn_id": "t1",
                "session_id": "s1",
                "loopx_request": {
                    "actor": actor,
                    "host": "codex-app-server",
                    "todo_id": "todo_followup_1",
                    "turn_instance_id": "advancement.abc",
                    "work_kind": "native_turn",
                },
            }

        def append_event(self, _sid: str, _tid: str, *, kind: str, payload: dict[str, object]) -> None:
            events.append((kind, dict(payload)))

        def events_after(self, _sid: str, _tid: str, _after):
            return [{"kind": k, "payload": p} for k, p in events]

    host = SimpleNamespace(
        store=DummyStore(),
        controller=SimpleNamespace(registry_path=reg_path, coordination_runtime_root=rt_path),
        bindings=None,
        _admit=lambda _req, **_kw: {
            "actor": actor,
            "observation_only": False,
            "workspace_path": str(tmp_path),
        },
        _task_lease_proof=lambda _req, _lease: {},
        _cleared_replan_guard=lambda _actor: None,
    )
    out = execute_steward_turn(
        host,
        session_id="s1",
        turn_id="t1",
        adapter=DummyAdapter(),
        event_sink=None,
        context={},
        normalize_advancement=lambda x: dict(x),
        normalize_report=lambda x: dict(x),
        is_replan_deferral=lambda res: res.get("error_code") == "turn_todo_selection_deferred",
    )
    assert len(calls) == 4
    assert calls[1]["turn_instance_id"] == "advancement.abc.replan"
    assert calls[2] == {
        "todo_id": None,
        "turn_instance_id": None,
        "resume_turn_key": "sha256:gov-retry-key-1",
        "retry_failed_turn": True,
    }
    assert calls[3]["todo_id"] == "todo_followup_1"
    assert out["native_loopx"]["status"] == "committed"
    assert out["native_loopx"]["result_kind"] == "validated_completion"


def test_followup_rearm_fails_closed_on_transient_goal_route_failure_with_separate_runtimes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from loopx.capabilities.native_chat import steward_commands
    from loopx.capabilities.native_chat.steward_monitor_signals import (
        rearm_exhausted_followup_if_needed,
    )
    from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id
    from loopx.capabilities.native_chat.steward_turn import native_steward_client_id
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane.effect_program import SettlementIdentity

    goal_id = "steward-agent-splitroute0000000000000000"
    chat_runtime_root = tmp_path / "chat_runtime"
    goal_runtime_root = tmp_path / "goal_runtime"
    chat_runtime_root.mkdir(parents=True, exist_ok=True)
    goal_runtime_root.mkdir(parents=True, exist_ok=True)

    project_registry = tmp_path / "project" / "registry.json"
    project_registry.parent.mkdir(parents=True, exist_ok=True)
    project_registry_payload = json.dumps(
        {
            "common_runtime_root": str(goal_runtime_root),
            "goals": [{"id": goal_id, "repo": str(project_registry.parent)}],
        },
        indent=2,
    )
    project_registry.write_text(project_registry_payload, encoding="utf-8")

    global_registry = tmp_path / "global" / "registry.json"
    global_registry.parent.mkdir(parents=True, exist_ok=True)
    global_registry.write_text(
        json.dumps(
            {
                "registry_role": "global-local",
                "common_runtime_root": str(chat_runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(project_registry.parent),
                        "source_registry": str(project_registry),
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    store = ChatSessionStore(chat_runtime_root / "chat")
    session = store.create_session(
        session_id="session-split-route-1",
        goal_id=goal_id,
        agent_id="steward",
        adapter_kind="codex",
        upstream_thread_id="thread-split-route-1",
    )
    actor = {
        "schema_version": "loopx_steward_managed_actor_v0",
        "goal_id": goal_id,
        "agent_id": "steward",
        "session_id": session["session_id"],
    }
    monitor_todo = {"todo_id": "todo_mon_split_1"}
    todo = {
        "todo_id": "todo_followup_split_1",
        "status": "open",
        "task_class": "advancement_task",
        "claimed_by": actor["agent_id"], "unblocks_todo_id": monitor_todo["todo_id"],
        "target_key": "steward-monitor-followup:todo_mon_split_1",
        "updated_at": "2026-12-08T10:45:43Z",
        "note": "",
    }
    base = advancement_turn_id(todo)
    base_client = native_steward_client_id(actor, base)

    chat_turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id=base_client,
        message="Follow up on monitor signal",
    )
    store.update_turn(
        session["session_id"],
        chat_turn["turn_id"],
        status="completed",
        completed_at="2026-12-08T10:46:00Z",
        response={
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "waiting",
            "native_loopx": {
                "ok": True,
                "status": "stopped",
                "result_kind": "wait",
                "effects": {
                    "host_invoked": True,
                    "state_written": False,
                    "quota_spent": False,
                    "scheduler_acknowledged": False,
                },
                "schema_version": "loopx_turn_execution_v0",
            },
        },
    )

    def _write_journal(
        *,
        digest_char: str,
        status: str,
        completed_phases: list[str],
        extra: dict[str, object],
    ) -> Path:
        turns_dir = goal_runtime_root / "goals" / goal_id / "turns"
        if turns_dir.exists():
            for existing in turns_dir.glob("*.json"):
                existing.unlink()
        turn_key = f"sha256:{digest_char * 64}"
        identity = SettlementIdentity(
            goal_id=goal_id,
            agent_id="steward",
            todo_id=str(todo["todo_id"]),
            turn_instance_id=base,
        )
        journal: dict[str, object] = {
            "schema_version": "loopx_turn_journal_v0",
            "goal_id": goal_id,
            "turn_key": turn_key,
            "status": status,
            "completed_phases": completed_phases,
            "plan": {
                "turn_envelope": {
                    "goal_id": goal_id,
                    "agent_id": "steward",
                    "action": {"selected_todo": {"todo_id": str(todo["todo_id"])}},
                },
                "transaction": {
                    "turn_key": turn_key,
                    "turn_instance_id": base,
                    "settlement_plan": {
                        "schema_version": "quota_settlement_plan_v1",
                        "identity": identity.as_dict(),
                    },
                },
            },
            **extra,
        }
        path = turns_dir / f"{digest_char * 64}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(journal, indent=2) + "\n", encoding="utf-8")
        return path

    _write_journal(
        digest_char="e",
        status="committed",
        completed_phases=[
            "host_execute",
            "typed_result",
            "validation",
            "durable_writeback",
            "quota_spend",
            "scheduler_apply",
            "scheduler_ack",
        ],
        extra={
            "result_kind": "validated_progress",
            "settlement_result": {"ok": True},
            "scheduler": {"acknowledged": True},
        },
    )

    controller = SimpleNamespace(
        store=store,
        registry_path=global_registry,
        coordination_runtime_root=chat_runtime_root,
    )
    resolved_registry, resolved_goal_root = steward_commands.native_goal_source(controller, goal_id)
    assert resolved_registry == project_registry.resolve()
    assert resolved_goal_root == goal_runtime_root.resolve()
    assert resolved_goal_root != chat_runtime_root.resolve()

    def _run_rearm(
        ctrl: object,
        *,
        allow_terminal_rearm: bool,
        poll_turn_instance_id: str,
    ) -> tuple[bool, list[str], list[list[str]]]:
        leases: list[str] = []
        updates: list[list[str]] = []

        def _acquire(_a: object, _t: object, key: str) -> dict[str, object]:
            leases.append(str(key))
            return {"lease": {"version": 3}}

        rearmed = rearm_exhausted_followup_if_needed(
            ctrl,  # type: ignore[arg-type]
            actor=actor,
            monitor_todo=monitor_todo,
            poll_turn_instance_id=poll_turn_instance_id,
            read_todos=lambda _a: [todo],
            acquire_lease=_acquire,
            release_lease=lambda _a, _t, _l: {},
            run_command=lambda _c, argv: updates.append(list(argv)) or {"ok": True},
            allow_terminal_rearm=allow_terminal_rearm,
        )
        return rearmed, leases, updates

    # 1. Transient native_goal_source failure on the first read (even though it would recover
    #    before acquire_lease runs) MUST fail closed in both normal poll and Run now paths.
    real_native_goal_source = steward_commands.native_goal_source
    for allow_fallback, poll_id in (
        (False, "monitor.poll-transient-oserror"),
        (True, "manual-run-now.transient-oserror"),
    ):
        route_attempts = 0

        def _transient_fail_once(ctrl: object, gid: str) -> tuple[Path, Path]:
            nonlocal route_attempts
            route_attempts += 1
            if route_attempts == 1:
                raise OSError("transient goal registry read failure")
            return real_native_goal_source(ctrl, gid)  # type: ignore[arg-type]

        with monkeypatch.context() as patch:
            patch.setattr(steward_commands, "native_goal_source", _transient_fail_once)
            rearmed, leases, updates = _run_rearm(
                controller,
                allow_terminal_rearm=allow_fallback,
                poll_turn_instance_id=poll_id,
            )
        assert rearmed is False
        assert leases == []
        assert updates == []
        assert route_attempts == 1

    # 2. Missing source_registry on disk (real native_goal_source ValueError) MUST also fail closed.
    project_registry.unlink()
    try:
        for allow_fallback, poll_id in (
            (False, "monitor.poll-missing-source"),
            (True, "manual-run-now.missing-source"),
        ):
            rearmed, leases, updates = _run_rearm(
                controller,
                allow_terminal_rearm=allow_fallback,
                poll_turn_instance_id=poll_id,
            )
            assert rearmed is False
            assert leases == []
            assert updates == []
    finally:
        project_registry.write_text(project_registry_payload, encoding="utf-8")

    # 3. Once the canonical Goal route recovers, both paths reconcile against goal_runtime_root
    #    and STILL block the committed Turn with 0 lease acquires and 0 Todo updates.
    for allow_fallback, poll_id in (
        (False, "monitor.poll-recovered-committed"),
        (True, "manual-run-now.recovered-committed"),
    ):
        rearmed, leases, updates = _run_rearm(
            controller,
            allow_terminal_rearm=allow_fallback,
            poll_turn_instance_id=poll_id,
        )
        assert rearmed is False
        assert leases == []
        assert updates == []

    # 4. A genuinely zero-write Turn journal in goal_runtime_root still re-arms cleanly once healthy.
    zero_key = f"sha256:{'f' * 64}"
    _write_journal(
        digest_char="f",
        status="failed",
        completed_phases=["host_execute", "typed_result"],
        extra={
            "result_kind": "validation_failed",
            "receipt": {"turn_key": zero_key, "failed_phase": "validation"},
        },
    )
    for allow_fallback, poll_id in (
        (False, "monitor.poll-recovered-zero-write"),
        (True, "manual-run-now.recovered-zero-write"),
    ):
        rearmed, leases, updates = _run_rearm(
            controller,
            allow_terminal_rearm=allow_fallback,
            poll_turn_instance_id=poll_id,
        )
        assert rearmed is True
        assert len(leases) == 1
        assert len(updates) == 1
        assert f"rearm-followup:{poll_id}" in updates[0]

    # 5. Without a declared registry_path, the legal default coordination_runtime_root is preserved.
    default_root_controller = SimpleNamespace(
        store=store,
        coordination_runtime_root=goal_runtime_root,
    )
    rearmed, leases, updates = _run_rearm(
        default_root_controller,
        allow_terminal_rearm=False,
        poll_turn_instance_id="monitor.poll-default-runtime",
    )
    assert rearmed is True
    assert len(leases) == 1
    assert len(updates) == 1
    assert "rearm-followup:monitor.poll-default-runtime" in updates[0]
