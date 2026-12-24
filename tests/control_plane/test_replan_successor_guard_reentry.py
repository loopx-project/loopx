"""A canonical successor changes the frontier, never the original Turn binding."""
from __future__ import annotations

from contextlib import redirect_stderr
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
    managed_module_sqlite_runtime,
    run_json_cli_inprocess,
)
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload
from test_replan_successor_durable_ack import AGENT, GOAL, history, stride_vision

from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.control_plane.goals.goal_vision import compact_goal_vision_packet, normalize_goal_vision_packet
from loopx.goal_mode_mcp import GoalModeMCPConfig, GoalModeMCPControlPlane


TURN = "turn-periodic-successor-review"
ROOT = Path(__file__).resolve().parents[2]
_ORIGINAL_SUBPROCESS_RUN = subprocess.run


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "replan-successor-guard-reentry-runtime"):
        yield


def _can_run_cli_inprocess() -> bool:
    return (
        "PYTEST_CURRENT_TEST" in os.environ
        and threading.current_thread() is threading.main_thread()
        and subprocess.run is _ORIGINAL_SUBPROCESS_RUN
        and os.environ.get("LOOPX_TEST_FORCE_SUBPROCESS_CLI") != "1"
        and os.environ.get("LOOPX_USAGE_PING") != "1"
    )


def _cli_subprocess_env() -> dict[str, str]:
    """Pin subprocess imports to this checkout ahead of any caller PYTHONPATH."""
    env = dict(os.environ)
    existing = [entry for entry in env.get("PYTHONPATH", "").split(os.pathsep) if entry]
    root_str = str(ROOT)
    ordered = [root_str, *(entry for entry in existing if entry != root_str)]
    env["PYTHONPATH"] = os.pathsep.join(ordered)
    return env


def _fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, *, later_vision: bool = False, future_monitor: bool = True, initial_todos: list[dict] | None = None, handoff_mode: str = "soft_claim"):
    if provider == "sqlite" and "--experimental-sqlite" not in os.environ.get("NODE_OPTIONS", "").split():
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime = tmp_path / "project", tmp_path / "runtime"
    project.mkdir()
    state = project / "ACTIVE_GOAL_STATE.md"
    state.write_text("---\nstatus: active\n---\n\n# Synthetic Goal\n\n## Objective\nDeliver the independently accepted source outcome.\n\n## Agent Todo\n")
    index = runtime / "goals" / GOAL / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True)
    evidence = index.parent / "synthetic-artifact.json"
    report = index.parent / "synthetic-artifact.md"
    evidence.write_text(json.dumps({"ok": True, "fixture": "public-safe-replan"}))
    report.write_text("# Synthetic source audit\n")
    runs = history()
    for row in runs:
        row.update(json_path=str(evidence), markdown_path=str(report))
    runs[0]["agent_vision"] = compact_goal_vision_packet(normalize_goal_vision_packet({
        "goal_id": GOAL, "agent_id": AGENT, "state": "vision_drift_detected",
        "vision_patch": {"acceptance_summary": "Independently validate a source artifact.",
                         "advancement_policy": "repeat_until_closed"},
    }, goal_id=GOAL, agent_id=AGENT))
    if later_vision:
        # A settled periodic review is older than the new acceptance gap.
        # The real guard must not turn its vision-patch label into a waiver.
        old = {**runs[1], "generated_at": "2026-08-01T00:29:00Z",
            "autonomous_replan_ack": {
                "schema_version": "autonomous_replan_ack_v0", "recorded": True,
                "delta_contract": {"delta_kinds": ["goal_vision_patch"]},
                "semantic_delta": {"accepted": True, "outcomes": ["fresh_vision_path_outcome"],
                    "satisfying_outcomes": ["fresh_vision_path_outcome"],
                    "trigger_kinds": ["periodic_review_due"], "trigger_checkpoints": [],
                    "obligation_id": "replan-1111111111111111"}}}
        runs = [{**runs[0], "generated_at": "2026-08-01T00:30:00Z"}, old]
    index.write_text("".join(json.dumps(row) + "\n" for row in reversed(runs)))
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": GOAL, "status": "active", "repo": str(project), "state_file": state.name,
        "domain": "synthetic-replan",
        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
        "quota": {"compute": 1.0, "window_hours": 24},
        "coordination": {"agent_model": "peer_v1", "registered_agents": [AGENT, "different-agent"]},
    }]}))
    initialize_canonical_authority(runtime, GOAL, build_todo_runtime_shadow_projection(
        goal_id=GOAL, todos=initial_todos or [], handoff_mode=handoff_mode, leases=[],
    ), state_path=state, provider=provider)

    def call(*args: str, expected_code: int = 0, via_subprocess: bool = False) -> dict:
        # This fixture inspects the authority decision; checkpoint tests cover
        # presentation and follow its captured reader to the delivered policy.
        if args[:2] == ("quota", "should-run") and not any(
            arg in {"--context-delivery", "--scheduler-observation"} or arg.startswith("--context-delivery=") for arg in args
        ):
            args = (*args, "--context-delivery", "off")
        if not via_subprocess and _can_run_cli_inprocess():
            with effect_runtime_request_scope(), redirect_stderr(io.StringIO()):
                returncode, payload = run_json_cli_inprocess(
                    *args,
                    registry_path=registry,
                    runtime_root=runtime,
                    cwd=ROOT,
                    env_overrides={"LOOPX_USAGE_PING": "0"},
                )
        else:
            result = subprocess.run([sys.executable, "-m", "loopx.cli", "--registry", str(registry),
                "--runtime-root", str(runtime), "--format", "json", *args], cwd=ROOT,
                env=_cli_subprocess_env(), capture_output=True, text=True, timeout=60)
            returncode = result.returncode
            payload = json.loads(result.stdout)
        assert returncode == expected_code, {k: payload.get(k) for k in ["error", "reason", "autonomous_replan_obligation", "heartbeat_receipt", "goal_frontier_projection"]}
        return payload

    if later_vision and future_monitor:
        call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
            "--text", "Observe the independent external gate", "--task-class", "continuous_monitor",
            "--action-kind", "monitor", "--target-key", "external-gate",
            "--cadence", "30m", "--next-due-at", "2099-01-01T00:00:00Z",
            "--expires-at", "2099-01-02T00:00:00Z")
    return call, runtime, index


def _guard(call, turn: str = TURN, *, expected_code: int = 0):
    return call("quota", "should-run", "--codex-app", "--goal-id", GOAL,
                "--agent-id", AGENT, "--turn-instance-id", turn,
                "--codex-app-current-rrule", "FREQ=MINUTELY;INTERVAL=3", expected_code=expected_code)


def _add(call, obligation_id: str):
    return call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Independently verify the source artifact", "--task-class", "advancement_task",
        "--action-kind", "validate", "--target-key", "independent-source-artifact",
        "--operation-id", "periodic-source-successor", "--replan-obligation-id", obligation_id)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("foreign_stride", [False, True])
def test_settled_successor_decision_links_its_delivery_in_the_next_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, foreign_stride: bool,
) -> None:
    call, _, _ = _fixture(tmp_path, monkeypatch, provider, later_vision=True, future_monitor=False)
    original = _guard(call)
    obligation = original["heartbeat_receipt"]["settlement_identity"]["replan_obligation_id"]
    assert original["decision"] == "autonomous_replan_required"
    created = call(
        "todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Verify an independent source", "--task-class", "advancement_task",
        "--action-kind", "verify", "--required-capability", "filesystem_read",
        "--target-key", "independent-source-result",
        "--operation-id", "source-result-successor", "--replan-obligation-id", obligation,
        "--turn-instance-id", TURN,
    )
    todo = created["todo_id"]
    opening = tmp_path / "decision.json"
    stride = original["replan_action_packet"]["stride_control"]["minimal_example"]
    if foreign_stride:
        foreign_obligation = "replan-0000000000000000"
        assert foreign_obligation != obligation
        stride = {**stride, "reference_obligation_id": foreign_obligation}
    vision = stride_vision(stride, evidence_ref="evidence:independent-source-basis")
    if foreign_stride:
        # Keep the explicit creation used by the independent review reproducer.
        vision["todo_delta"] = [f"create:{todo}"]
    opening.write_text(json.dumps(vision))
    from loopx import state_refresh

    base_now = datetime.fromisoformat(state_refresh.now_local())
    with monkeypatch.context() as ack_clock:
        ack_clock.setattr(
            state_refresh,
            "now_local",
            lambda: (base_now - timedelta(seconds=2)).isoformat(timespec="seconds"),
        )
        ack = call(
            "refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
            "--replan-obligation-id", obligation, "--turn-instance-id", TURN,
            "--progress-scope", "agent_lane", "--classification", "select_independent_source",
            "--delivery-boundary", "semantic_closeout", "--delivery-batch-scale", "implementation",
            "--delivery-outcome", "outcome_progress", "--agent-vision-json", str(opening),
            "--settle-turn", "--settlement-receipt", "--no-global-sync", "--suppress-external-sinks",
        )
    assert ack["autonomous_replan_ack"]["source"] == "refresh_state"
    delta = ack["autonomous_replan_ack"]["semantic_delta"]
    assert delta["satisfying_outcomes"] == ["new_runnable_successor"]
    assert delta["successor_todo_id"] == todo
    assert ack["settlement_progress"]["state"] == "settled"
    assert [receipt["step_kind"] for receipt in ack["settlement_result"]["receipts"]] == [
        "validation", "durable_writeback", "quota_spend",
    ]

    work_turn = "turn-independent-source-result"
    admitted = _guard(call, work_turn)
    assert admitted["normal_delivery_allowed"] and admitted["selected_todo"]["todo_id"] == todo
    completed = call("todo", "complete", "--goal-id", GOAL, "--agent-id", AGENT, "--todo-id", todo,
        "--turn-instance-id", work_turn, "--evidence", "evidence:verified-independent-source")
    assert completed["status"] == "done"
    work = tmp_path / "delivery.json"
    work.write_text(json.dumps({
        "state": "vision_patch_proposed", "vision_patch": {"acceptance_summary": "One source verified. Coverage remains open."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "replan",
            "prior_assumption": "The independent source might change the acceptance basis.",
            "observed_reality": "The source supplied the missing verification.",
            "changed": ["Use the independently verified source for subsequent coverage."],
            "evidence_refs": ["evidence:verified-independent-source"]},
    }))
    with monkeypatch.context() as delivery_clock:
        delivery_clock.setattr(
            state_refresh,
            "now_local",
            lambda: (base_now - timedelta(seconds=1)).isoformat(timespec="seconds"),
        )
        delivery = call(
            "refresh-state", "--goal-id", GOAL, "--agent-id", AGENT, "--todo-id", todo,
            "--turn-instance-id", work_turn, "--classification", "verify_independent_source",
            "--delivery-boundary", "semantic_closeout", "--delivery-batch-scale", "implementation",
            "--delivery-outcome", "outcome_progress", "--agent-vision-json", str(work),
            "--progress-result-class", "advanced", "--progress-evidence-id", "evidence:verified-independent-source",
            "--delivery-workspace-path", str(tmp_path / "project"),
            "--settle-turn", "--settlement-receipt", "--no-global-sync", "--suppress-external-sinks",
        )
    assert delivery["settlement_progress"]["state"] == "settled"
    assert delivery["delivery_workspace"]["workspace_kind"] == "local_goal_workspace"
    original_reentry = _guard(call)
    assert original_reentry["heartbeat_receipt"]["settlement_identity"] == original["heartbeat_receipt"]["settlement_identity"]
    assert original_reentry["effective_action"] == "heartbeat_settled_skip"

    capture_dir = tmp_path / "followthrough-capture"
    next_review = call(
        "quota", "should-run", "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT,
        "--turn-instance-id", "turn-review-independent-source", "--decision-output-dir", str(capture_dir),
    )
    assert next_review["decision"] == "autonomous_replan_required"
    capture = capture_dir / "decision.json"
    review = call(
        "quota", "replan-view", "--decision-file", str(capture),
        "--capture-sha256", sha256(capture.read_bytes()).hexdigest(),
        "--source-hash", next_review["contract_binding"]["content_hash"], "--replan-stage", "review",
    )
    if foreign_stride:
        assert review["decision_followthrough"] is None
        return
    followthrough = review["decision_followthrough"]
    previous = followthrough["previous_decision"]
    assert previous["turn_instance_id"] == TURN
    assert previous["replan_obligation_id"] == obligation
    assert previous["todo_id"] is None
    assert previous["stride_decision"]["reference_obligation_id"] == obligation
    assert followthrough["execution_and_goal_gain"] == "unknown"
    planned, = followthrough["planned_work"]
    assert planned["todo_id"] == todo and planned["current"]["status"] == "done"
    ref, = planned["observation_refs"]
    work_result = call("history", "--goal-id", GOAL, "--agent-id", AGENT, "--evidence-ref", ref)["evidence"]
    assert work_result["progress_observation"]["evidence_ids"] == ["evidence:verified-independent-source"]
    previous_result = call("history", "--goal-id", GOAL, "--agent-id", AGENT,
        "--evidence-ref", previous["evidence_ref"])["evidence"]
    assert previous_result == previous


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_linked_replan_successor_uses_the_original_turn(tmp_path, monkeypatch, provider):
    from loopx.global_registry import sync_project_registry_to_global

    call, _, _ = _fixture(tmp_path, monkeypatch, provider, future_monitor=False)
    guard = _guard(call)
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    projection = sync_project_registry_to_global(
        registry_path=tmp_path / "registry.json", runtime_root_override=str(tmp_path / "shared-runtime"),
        goal_id=GOAL,
    )
    assert projection["ok"], projection
    command = [str(Path(sys.executable).parent / "loopx"), "--registry", projection["global_registry"],
               "--format", "json", "todo", "add", "--goal-id", GOAL, "--role", "agent",
               "--claimed-by", AGENT, "--text", "Independently verify the source artifact",
               "--task-class", "advancement_task", "--action-kind", "validate", "--target-key",
               "independent-source-artifact", "--operation-id", "linked-source-successor",
               "--replan-obligation-id", identity["replan_obligation_id"], "--turn-instance-id", TURN]
    first = subprocess.run(command, cwd=tmp_path / "project", capture_output=True, text=True, timeout=60)
    assert first.returncode == 0, first.stdout + first.stderr
    accepted = json.loads(first.stdout)
    assert accepted["settlement_identity"] == identity
    assert accepted["replan_transition"]["turn_boundary"] == "settle_original_turn_before_end"
    second = subprocess.run(command, cwd=tmp_path / "project", capture_output=True, text=True, timeout=60)
    assert second.returncode == 1 and "no open replan obligation" in json.loads(second.stdout)["error"]
    saved = call("todo", "list", "--goal-id", GOAL, "--todo-id", accepted["todo_id"])
    assert saved["todo"]["replan_obligation_id"] == identity["replan_obligation_id"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_original_vision_review_accepts_bound_successor_after_frontier_changes(
    tmp_path, monkeypatch, provider,
):
    call, _, _ = _fixture(tmp_path, monkeypatch, provider, later_vision=True, future_monitor=False)
    original = _guard(call)
    assert original["autonomous_replan_obligation"]["triggers"][0]["kind"] == "vision_acceptance_gap"
    identity = original["heartbeat_receipt"]["settlement_identity"]
    obligation = identity["replan_obligation_id"]
    command = (
        "todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Independently verify the artifact", "--task-class", "advancement_task",
        "--action-kind", "validate", "--target-key", "verification-artifact",
        "--operation-id", "vision-source-successor",
    )
    call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
         "--text", "Advance another available source", "--task-class", "advancement_task",
         "--action-kind", "validate", "--target-key", "another-source")
    binding = ("--replan-obligation-id", obligation)
    denied = call(*command, *binding, expected_code=1)
    assert "no open replan obligation" in denied["error"]
    for attempted in (
        (*binding, "--turn-instance-id", "different-turn"),
        ("--replan-obligation-id", "replan-2222222222222222", "--turn-instance-id", TURN),
        (*binding, "--turn-instance-id", TURN, "--claimed-by", "different-agent"),
    ):
        denied = call(*command, *attempted, expected_code=1)
        assert "no open replan obligation" in denied["error"]

    deferred = (
        *command, *binding, "--turn-instance-id", TURN, "--status", "deferred",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
    )
    pending = (
        *command, *binding, "--turn-instance-id", TURN,
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
    )
    for args in (deferred, (*deferred, "--dry-run"), pending):
        rejected = call(*args, expected_code=1)
        assert "must be runnable before creation" in rejected["error"]
        assert rejected.get("replan_transition") is None
    # Use the same operation id after denial to prove no non-runnable Todo
    # was committed and no transition was recorded for either attempt.
    accepted = call(*command, *binding, "--turn-instance-id", TURN,
                    "--resume-when", "resume_at:2000-01-01T00:00:00Z")
    assert accepted["settlement_identity"] == identity
    assert accepted["replan_transition"]["outcome"] == "new_runnable_successor"
    denied = call(*command, *binding, "--turn-instance-id", TURN, expected_code=1)
    assert "no open replan obligation" in denied["error"]
    saved = call("todo", "list", "--goal-id", GOAL, "--todo-id", accepted["todo_id"])
    assert saved["todo"]["replan_obligation_id"] == obligation


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_receipt_bound_successor_does_not_probe_indexed_artifacts(
    tmp_path, monkeypatch, capsys, provider,
):
    from loopx.cli import main
    from loopx.control_plane.work_items.autonomous_replan_ack import load_receipt_replan_ack_candidates
    from loopx.history import load_index_snapshot

    call, runtime, index = _fixture(tmp_path, monkeypatch, provider, later_vision=True, future_monitor=False)
    identity = _guard(call)["heartbeat_receipt"]["settlement_identity"]
    call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
         "--text", "Advance another available source", "--task-class", "advancement_task",
         "--action-kind", "validate", "--target-key", "another-source")

    # These observation-only paths are intentionally absent. Keep the original
    # decision history and receipt while making an artifact sweep detectable.
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    artifacts = set()
    for position, row in enumerate(rows):
        for field, extension in (("json_path", ".json"), ("markdown_path", ".md")):
            artifact = tmp_path / f"unavailable-{position}{extension}"
            artifacts.add(str(artifact))
            row[field] = str(artifact)
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    observed = set()
    real_stat = os.stat

    def observe(path, **kwargs):
        if isinstance(path, (str, Path)) and os.fspath(path) in artifacts:
            observed.add(os.fspath(path))
        return real_stat(path, **kwargs)

    args = [
        "--registry", str(tmp_path / "registry.json"), "--runtime-root", str(runtime),
        "--format", "json", "todo", "add", "--goal-id", GOAL, "--role", "agent",
        "--claimed-by", AGENT, "--text", "Verify an independent artifact",
        "--task-class", "advancement_task", "--action-kind", "verify",
        "--target-key", "independent-artifact", "--operation-id", "artifact-successor",
        "--replan-obligation-id", identity["replan_obligation_id"], "--turn-instance-id", TURN,
    ]
    receipt_args = ("todo", "receipt", "--goal-id", GOAL, "--operation-id", "artifact-successor")
    with monkeypatch.context() as patch:
        patch.setattr(os, "stat", observe)
        assert main([*args, "--dry-run"]) == 0
        assert json.loads(capsys.readouterr().out)["dry_run"] is True
        assert call(*receipt_args)["status"] == "missing"
        assert main(args) == 0
        accepted = json.loads(capsys.readouterr().out)
        assert accepted["settlement_identity"] == identity
        assert accepted["replan_transition"]["outcome"] == "new_runnable_successor"
        original_receipt = call(*receipt_args)
        assert original_receipt["status"] == "found"
        assert main(args) == 1
        assert "no open replan obligation" in json.loads(capsys.readouterr().out)["error"]
        assert call(*receipt_args)["receipts"] == original_receipt["receipts"]
        assert not observed

        assert load_receipt_replan_ack_candidates(
            runtime, goal_id=GOAL, agent_id=AGENT, obligation_id=identity["replan_obligation_id"],
        ) == []
        assert not observed

        displayed = load_index_snapshot(index).records
        assert displayed and all(not row["json_exists"] and not row["markdown_exists"] for row in displayed)
        assert observed == artifacts

    saved = call("todo", "list", "--goal-id", GOAL, "--todo-id", accepted["todo_id"])
    assert saved["todo"]["replan_obligation_id"] == identity["replan_obligation_id"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_projected_successor_closeout_guard_executes_original_turn(tmp_path, monkeypatch, provider):
    from loopx.command_invocation import loopx_cli_route
    from loopx.control_plane.scheduler.execution_context import scheduler_execution_context_for_runtime_profile
    from loopx.control_plane.work_items.interaction_contract import interaction_next_cli_actions
    from loopx.control_plane.work_items.progress_observation import build_replan_action_packet

    call, _, _ = _fixture(tmp_path, monkeypatch, provider)
    original = _guard(call)
    identity = original["heartbeat_receipt"]["settlement_identity"]
    # Exercise the existing bounded-research successor projection over a real guard.
    original["replan_action_packet"] = build_replan_action_packet(
        original["autonomous_replan_obligation"], goal_id=GOAL, agent_id=AGENT,
        bounded_research_frontier={"selected_gap": {
            "successor_summary": "Independently verify the source artifact",
            "successor_binding": {"action_kind": "validate", "target_key": "independent-source-artifact"},
        }},
    )
    cli = Path(sys.executable).parent / ("loopx.exe" if os.name == "nt" else "loopx")
    with loopx_cli_route(str(cli)):
        actions = interaction_next_cli_actions(
            original, mode="autonomous_replan", capability_reentry_resolved=True,
            settlement_plan=original["interaction_contract"]["cli_channel"]["settlement_plan"],
            scheduler_execution_context=scheduler_execution_context_for_runtime_profile("codex_app_heartbeat"),
            runtime_root=original["runtime_root"], registry_path=str(tmp_path / "registry.json"),
            turn_instance_id=TURN,
        )
    command = actions[1]
    tokens = shlex.split(command)
    if os.name == "nt":
        assert tokens.pop(0) == "&"
    _add(call, identity["replan_obligation_id"])
    result = subprocess.run(
        [*tokens, "--context-delivery", "off"],
        capture_output=True, text=True, timeout=60,
    )
    reread = json.loads(result.stdout)
    assert result.returncode == 0, reread.get("error") or reread.get("reason") or reread
    assert reread["heartbeat_receipt"]["settlement_identity"] == identity
    assert reread["replan_action_packet"]["settlement_only"] is True
    if os.name == "nt":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        assert shell is not None
        result = subprocess.run(
            [shell, "-NoProfile", "-Command", command + "; exit $LASTEXITCODE"],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "PATH": str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"]},
        )
        native = read_cli_policy_payload(result.stdout, returncode=result.returncode)
        assert result.returncode == 0, native
        assert native["heartbeat_receipt"]["settlement_identity"] == identity


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_projected_terminal_replan_fields_execute_without_guessed_flags(tmp_path, monkeypatch, provider):
    from copy import deepcopy
    from loopx.install_contract import render_host_cli_command

    call, _, index = _fixture(tmp_path, monkeypatch, provider, future_monitor=False)
    # The complete delivery has no remaining Todo; retain its accepted mainline.
    rows = [json.loads(row) for row in index.read_text().splitlines()]
    vision = deepcopy(next(row["agent_vision"] for row in rows if "agent_vision" in row))
    original = _guard(call)
    identity = original["heartbeat_receipt"]["settlement_identity"]
    contract = original["replan_action_packet"]["writeback_contract"]
    context = original["autonomous_replan_obligation"]["replan_context"]
    assert context["evidence"]
    for row in context["evidence"]:
        read = row.get("read_action") or context["evidence_read_action_template"].replace("{evidence_ref}", row["evidence_ref"])
        detail = call(*shlex.split(read)[1:])
        assert detail["evidence"]["evidence_ref"] == row["evidence_ref"]
    terminal = contract["no_followup_requirements"]
    assert terminal["cli_args"] == ["--progress-result-class", "no_followup",
        "--progress-coverage-scope-id", "<coverage-scope-id>", "--progress-evidence-id", "<evidence-id>",
        "--agent-vision-json", "<file>"]
    assert terminal["vision_fields"] == {"state": "no_followup", "path_delta.outcome": "stop"}
    assert "vision_patch" in terminal["preserve"]
    vision["state"] = terminal["vision_fields"]["state"]
    vision["path_delta"] = {
        "schema_version": "goal_path_delta_v0", "outcome": terminal["vision_fields"]["path_delta.outcome"],
        "prior_assumption": "The bounded source scope could need more work.",
        "observed_reality": "Independent validation covers the complete source scope.",
        "stopped": ["Repeated source checks"], "evidence_refs": ["validation:complete-source"],
    }
    vision["stride_decision"] = deepcopy(
        original["replan_action_packet"]["stride_control"]["minimal_example"]
    )
    path = tmp_path / "author's terminal.json"
    path.write_text(json.dumps(vision), encoding="utf-8")
    command = next(action for action in original["interaction_contract"]["cli_channel"]["next_cli_actions"]
                   if "refresh-state" in action)
    argv = shlex.split(command)
    # Replace only the caller-authored values in the projected template.
    argv[argv.index("--agent-vision-json") + 1] = str(path)
    values = {"<file>": str(path), "<coverage-scope-id>": "scope:complete-source",
              "<evidence-id>": "validation:complete-source"}
    for flag, value in zip(terminal["cli_args"][::2], terminal["cli_args"][1::2], strict=True):
        if flag in argv:
            argv[argv.index(flag) + 1] = values.get(value, value)
        else:
            argv.extend([flag, values.get(value, value)])
    argv.extend(["--no-global-sync", "--suppress-external-sinks"])
    if os.name == "nt":
        shell = shutil.which("pwsh") or shutil.which("powershell")
        assert shell is not None
        # Exercise the native shell, including a quoted executable and apostrophe.
        argv[0] = str(Path(sys.executable).parent / "loopx.exe")
        invocation = [shell, "-NoProfile", "-Command", render_host_cli_command(argv) + "; exit $LASTEXITCODE"]
    else:
        invocation = [sys.executable, "-m", "loopx.cli", *argv[1:]]
    result = subprocess.run(invocation, capture_output=True, text=True, timeout=60)
    written = json.loads(result.stdout)
    assert result.returncode == 0, json.dumps(written, ensure_ascii=False)
    assert written["settlement_identity"] == identity
    assert written["autonomous_replan_ack"]["semantic_delta"]["satisfying_outcomes"] == ["coverage_backed_no_followup"]
    spent = call(*shlex.split(written["settlement_owed"]["command"])[1:])
    assert spent["settlement_progress"]["state"] == "settled"
    assert call(*shlex.split(written["settlement_owed"]["command"])[1:])["idempotent_replay"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("context_delivery", ["off", "on"])
def test_successor_cli_reads_policy_with_context_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    context_delivery: str,
) -> None:
    tmp_path = tmp_path.resolve()
    call, _, _ = _fixture(tmp_path, monkeypatch, provider)
    native, captures = tmp_path / "native", tmp_path / "captures"
    native.mkdir(mode=0o700)
    captures.mkdir(mode=0o700)
    presented = call(
        "quota", "should-run", "--codex-app", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-instance-id", TURN,
        "--codex-app-current-rrule", "FREQ=MINUTELY;INTERVAL=3",
        "--context-delivery", context_delivery,
        "--codex-context-dir", str(native), "--decision-output-root", str(captures),
    )
    if context_delivery == "on":
        assert presented["schema_version"] == "context_capture_navigation_v1"
    # Observe the complete current policy after checking native transport.
    policy = read_cli_policy_payload(json.dumps(presented), returncode=0)
    assert policy["decision"] == "autonomous_replan_required"
    assert policy["heartbeat_receipt"]["turn_instance_id"] == TURN
    identity = policy["heartbeat_receipt"]["settlement_identity"]
    assert (identity["goal_id"], identity["agent_id"]) == (GOAL, AGENT)
    assert identity["binding_kind"] == "autonomous_replan"
    assert policy["execution_obligation"]["must_attempt_work"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_machine_default_stride_due_allows_evidence_linked_terminal_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    call, runtime, index = _fixture(tmp_path, monkeypatch, provider, future_monitor=False)
    assert "stride_strategy" not in json.loads((tmp_path / "registry.json").read_text())["goals"][0].get("execution_profile", {})
    owner = build_builtin_machine_configuration_registry()
    configuration = {"schema_version": "loopx_machine_configuration_v0", "namespaces": {
        "todo_replan_cadence": {"schema_version": "todo_replan_cadence_machine_defaults_v2",
            "count_unit": "completed_todos", "count": 1,
            "stride_strategy": "evidence_conditioned_v1"}}}
    preview = configure_machine_configuration(
        runtime_root=runtime, registry=owner, configuration=configuration)
    configure_machine_configuration(
        runtime_root=runtime, registry=owner, configuration=configuration,
        execute=True, expected_plan_revision=preview["plan_revision"])

    turn = "machine-default-terminal-review"
    guard = _guard(call, turn)
    obligation = guard["autonomous_replan_obligation"]
    assert "periodic_review_due" in {trigger["kind"] for trigger in obligation["triggers"]}
    control = guard["replan_action_packet"]["stride_control"]
    assert control["strategy_version"] == "evidence_conditioned_v1"
    common = ("refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
        "--replan-obligation-id", obligation["obligation_id"], "--turn-instance-id", turn,
        "--classification", "source_review", "--delivery-batch-scale", "single_surface",
        "--delivery-outcome", "outcome_gap", "--progress-result-class", "blocked",
        "--progress-blocker-id", "fixture:unverified-source",
        "--progress-evidence-id", "fixture:provenance-refusal",
        "--no-global-sync", "--suppress-external-sinks")
    before = index.read_bytes()
    rejected = call(*common, expected_code=1)
    assert "stride_decision" in rejected["error"]
    assert index.read_bytes() == before

    decision = {
        "schema_version": "stride_decision_v2", "strategy_version": "evidence_conditioned_v1",
        "reference_context_id": control["reference_context_id"],
        "reference_obligation_id": obligation["obligation_id"],
        "basis": "uncertain_evidence", "action": "verify",
        "axes": {
            "work_slice": {"plan": "Complete the source provenance check.",
                "reason": "The pending decision needs one independent result."},
            "route_distance": {"plan": "Retain the current method while checking provenance.",
                "reason": "No result yet supports replacing the route."},
            "validation_scope": {"plan": "Check the source and a contrary case.",
                "reason": "Both outcomes distinguish a valid source from a false lead."}},
        "next_probe": {"scope": "One complete provenance verification.",
            "prediction": "Only checked source evidence supports continuation.",
            "adoption_criterion": "Adopt only after the checked source meets acceptance.",
            "cost_bound": "One source and its contrary case.",
            "minimum_evidence": "A checked source result and contrary-case result."}}
    packet = {"schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed",
        "vision_patch": {"acceptance_summary": "The source outcome remains unproven."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "stop",
            "prior_assumption": "The source might support the next decision.",
            "observed_reality": "The source still lacks independent validation.",
            "retained": ["Original source acceptance"],
            "changed": ["Stop this route until the source is checked"],
            "evidence_refs": ["evidence:source-provenance-review"]},
        "stride_decision": decision}
    packet_path = tmp_path / "terminal-review.json"
    packet_path.write_text(json.dumps(packet))
    accepted = call(*common, "--agent-vision-json", str(packet_path))
    assert accepted["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True
    assert json.loads(Path(accepted["json_path"]).read_text())["agent_vision"]["stride_decision"] == decision


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("objective", [
    "Deliver the independently accepted source outcome.",
    "Read /home/runner/work/task.md and preserve the accepted quality target.",
])
def test_real_mcp_replan_delivers_objective_and_evidence_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, objective: str,
) -> None:
    _fixture(tmp_path, monkeypatch, provider, later_vision=True)
    state = tmp_path / "project/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text().replace(
        "Deliver the independently accepted source outcome.", objective))
    control = GoalModeMCPControlPlane(
        GoalModeMCPConfig(server_name="synthetic-replan", runtime_profile="claude_code",
                          legacy_host_surface="claude_code"),
        lambda: {"goal_id": GOAL, "agent_id": AGENT, "registry": str(tmp_path / "registry.json")},
    )
    # Select the test checkout's real CLI, rather than an unrelated global install.
    control.command_prefix = lambda: [sys.executable, "-m", "loopx.cli"]
    packet = json.loads(control.should_run())
    assert packet["ok"] is True
    assert packet["decision"] == "autonomous_replan_required"
    guidance = " ".join(packet["replan_action_packet"]["planning_guidance"])
    assert "provisional agent-created candidate rules" in guidance
    assert "relax frozen acceptance" in guidance
    assert packet["autonomous_replan_obligation"]["required"] is True
    core = packet["autonomous_replan_obligation"]["replan_context"]["core_goal"]
    assert core["objective"] == objective
    assert core["objective_source"] == "active_state"
    assert packet["interaction_contract"]["cli_channel"]["spend_allowed_now"] is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("ack_at,gap_at,replan", [
    ("2026-08-01T00:30:00.000100Z", "2026-08-01T00:30:00.000900Z", True),
    ("2026-08-01T00:30:00.000100Z", "2026-08-01T00:30:00.000100Z", False),
    ("2026-08-01T08:30:00.000100+08:00", "2026-08-01T00:30:00.000100Z", False),
    ("2026-02-30T00:00:00Z", "2026-02-28T00:00:00Z", True),
])
def test_real_guard_uses_strict_microsecond_vision_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    ack_at: str, gap_at: str, replan: bool,
) -> None:
    call, _, index = _fixture(tmp_path, monkeypatch, provider, later_vision=True)
    # Author only this disposable fixture's history, before its first guard.
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    for row in rows:
        row["generated_at"] = ack_at if row.get("autonomous_replan_ack") else gap_at
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    invalid_history = ack_at == "2026-02-30T00:00:00Z"
    guarded = _guard(call, expected_code=1 if invalid_history else 0)
    if invalid_history:
        # Rejecting the ACK exposes the invalid durable source to context
        # validation. Fail closed before committing any settlement receipt.
        assert guarded["should_run"] is False
        assert guarded["heartbeat_receipt"]["status"] == "write_failed"
        return
    assert guarded["goal_frontier_projection"]["acceptance_gaps"]
    assert bool(guarded.get("autonomous_replan_obligation")) is replan
    assert guarded["should_run"] is replan
    assert guarded["decision"] == ("autonomous_replan_required" if replan else "skip")


@pytest.mark.parametrize(("provider", "later_vision", "interleaved_ack"), [
    pytest.param("sqlite", False, False, id="periodic-sqlite"),
    pytest.param("file", True, False, id="later-vision-file"),
    pytest.param("sqlite", True, "precise", id="precise-newer-review-sqlite"),
    pytest.param("file", True, "same_second", id="same-second-review-file"),
])
def test_successor_guard_returns_original_settlement_not_repeated_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, later_vision: bool, interleaved_ack: bool | str,
) -> None:
    call, runtime, index = _fixture(tmp_path, monkeypatch, provider, later_vision=later_vision)
    original = _guard(call)
    if later_vision:
        assert original["goal_frontier_projection"]["normalized_progress"]["agent_monitor_open_count"] == 1
        assert original["decision"] == "autonomous_replan_required"
        assert original["execution_obligation"]["must_attempt_work"] is True
        assert original["autonomous_replan_obligation"]["triggers"][0]["kind"] == "vision_acceptance_gap"
        assert original["autonomous_replan_obligation"]["rearmed_after_obligation_id"] == "replan-1111111111111111"
    core_goal = original["autonomous_replan_obligation"]["replan_context"]["core_goal"]
    assert core_goal["objective"] == "Deliver the independently accepted source outcome."
    assert core_goal["objective_source"] == "active_state"
    identity = original["heartbeat_receipt"]["settlement_identity"]
    assert identity["binding_kind"] == "autonomous_replan"
    obligation_id = identity["replan_obligation_id"]
    added = _add(call, obligation_id)
    assert added["replan_transition"]["recorded"] is True
    assert added["replan_transition"]["outcome"] == "new_runnable_successor"

    if interleaved_ack:
        # A distinct newer review is source history, not settlement proof for
        # this Turn. It must not replace the original predecessor/digest.
        prior = next(
            row for row in reversed([json.loads(line) for line in index.read_text().splitlines()])
            if row.get("autonomous_replan_ack")
        )
        newer = json.loads(json.dumps(prior))
        admitted = datetime.fromisoformat(original["heartbeat_receipt"]["recorded_at"].replace("Z", "+00:00"))
        newer["generated_at"] = (
            admitted.replace(microsecond=0) if interleaved_ack == "same_second"
            else admitted + timedelta(microseconds=1)
        ).isoformat()
        newer["autonomous_replan_ack"]["semantic_delta"]["obligation_id"] = "replan-2222222222222222"
        with index.open("a") as stream:
            stream.write(json.dumps(newer) + "\n")

    # This same-Turn read is a closeout query, not permission for the new work.
    reread = _guard(call)
    assert reread["heartbeat_receipt"]["settlement_identity"] == identity
    assert reread.get("selected_todo") is None
    assert reread["autonomous_replan_obligation"]["resolution_mode"] == "receipt_bound_replan_settlement"
    packet = reread["replan_action_packet"]
    assert packet["obligation_id"] == obligation_id
    assert packet["successor_todo_id"] == added["todo_id"]
    assert packet["writeback_contract"]["preferred_input"] == "canonical_successor_transition"
    cli = reread["interaction_contract"]["cli_channel"]
    assert [step["kind"] for step in cli["settlement_plan"]["ordered_steps"]] == [
        "validation", "durable_writeback", "quota_spend",
    ]
    actions = cli["next_cli_actions"]
    assert len(actions) == 2
    assert all("todo add" not in command for command in actions)
    assert all("--replan-obligation-id " + obligation_id in command for command in actions)
    assert all("--turn-instance-id " + TURN in command for command in actions)
    envelope = call("quota", "should-run", "--codex-app", "--goal-id", GOAL,
                    "--agent-id", AGENT, "--turn-instance-id", TURN)
    assert envelope["replan_action_packet"]["settlement_only"] is True
    assert envelope["interaction_contract"]["cli_channel"]["next_cli_actions"] == actions
    assert envelope["contract_binding"]["source_decision_hash"]
    assert envelope["contract_binding"]["content_hash"]
    assert envelope["heartbeat_receipt"]["settlement_identity"] == identity
    premature_spend = call(*shlex.split(actions[1])[1:], expected_code=1)
    assert premature_spend.get("appended") is not True
    assert not any(json.loads(line).get("classification") == "quota_slot_spent"
                   for line in index.read_text().splitlines())

    # Execute the returned commands unchanged; no invented progress fields,
    # successor completion or unverified spend admission are supplied by us.
    refreshed = call(*shlex.split(actions[0])[1:], "--no-global-sync", "--suppress-external-sinks")
    assert refreshed["settlement_progress"]["state"] == "spend_required"
    persisted = json.loads(Path(refreshed["json_path"]).read_text())
    assert persisted["autonomous_replan_ack"]["semantic_delta"]["obligation_id"] == obligation_id
    pending = _guard(call)
    assert pending["heartbeat_receipt"]["settlement_identity"] == identity
    assert pending["settlement_progress"]["state"] == "spend_required"
    assert pending["settlement_owed"]["effect_id"] == identity["effect_id"]
    pending_cli = pending["interaction_contract"]["cli_channel"]
    spend_actions = pending_cli["next_cli_actions"]
    assert spend_actions == [actions[1]]
    assert pending["settlement_owed"]["command"] == actions[1]
    pending_plan = pending_cli["settlement_plan"]
    assert pending_plan["identity"] == identity
    assert pending_plan["ordered_steps"] == [cli["settlement_plan"]["ordered_steps"][-1]]
    pending_envelope = call("quota", "should-run", "--codex-app", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-instance-id", TURN)
    assert pending_envelope["interaction_contract"]["cli_channel"]["next_cli_actions"] == spend_actions
    assert pending_envelope["interaction_contract"]["cli_channel"]["settlement_plan"] == pending_plan
    assert pending_envelope["contract_binding"]["source_decision_hash"]
    assert pending_envelope["contract_binding"]["content_hash"]
    assert pending_envelope["heartbeat_receipt"]["settlement_identity"] == identity
    spent = call(*shlex.split(spend_actions[0])[1:])
    assert spent["settlement_progress"]["state"] == "settled"
    assert spent["appended"] is True
    assert call(*shlex.split(actions[1])[1:])["appended"] is False
    settled = _guard(call)
    assert settled["effective_action"] == "heartbeat_settled_skip"
    assert settled.get("selected_todo") is None
    hint = settled["scheduler_hint"]
    assert hint["action"] == "preserve_current_schedule"
    assert hint["app_automation"]["host_action"] == "none"
    assert "recommended_rrule" not in hint["app_automation"]
    assert "ack_hint" not in hint["app_automation"]
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert sum(row.get("classification") == "quota_slot_spent" for row in rows) == 1
    todo = call("todo", "list", "--goal-id", GOAL, "--todo-id", added["todo_id"])["todo"]
    assert todo["status"] == "open"
    # A later display/priority head must not displace the accepted new route.
    competing = call("todo", "add", "--goal-id", GOAL, "--role", "agent",
        "--claimed-by", AGENT, "--text", "[P0] Validate the older independent route",
        "--task-class", "advancement_task", "--action-kind", "validate",
        "--operation-id", "competing-prior-route")
    fresh = _guard(call, "turn-independent-vision-review")
    assert fresh["effective_action"] != "heartbeat_settled_skip"
    assert fresh["scheduler_hint"]["action"] == "run_now"
    assert fresh["scheduler_hint"]["app_automation"]["recommended_interval_minutes"] == 3
    assert fresh["goal_frontier_projection"]["acceptance_gaps"]
    assert fresh["goal_frontier_projection"]["vision_continuation_audit"]["decision"] == "acceptance_gap_open"
    assert fresh["selected_todo"]["todo_id"] == added["todo_id"]
    assert fresh["agent_lane_next_action"]["todo_id"] == added["todo_id"]
    portfolio = fresh["action_portfolio"]
    assert portfolio["primary"]["todo_id"] == added["todo_id"]
    assert any(row["todo_id"] == competing["todo_id"] and row["selection_role"] == "alternative"
               for row in portfolio["suggested_actions"])


@pytest.mark.parametrize(("provider", "invalidation", "later_vision"), [
    pytest.param("sqlite", "wrong_owner", True, id="wrong-owner-later-vision-sqlite"),
    pytest.param("file", "deferred", False, id="deferred-periodic-file"),
    pytest.param("file", "unclaimed", True, id="unclaimed-later-vision-file"),
])
def test_invalidated_successor_cannot_rebind_or_close_original_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, invalidation: str, later_vision: bool,
) -> None:
    call, runtime, index = _fixture(tmp_path, monkeypatch, provider, later_vision=later_vision)
    original = _guard(call)
    identity = original["heartbeat_receipt"]["settlement_identity"]
    added = _add(call, identity["replan_obligation_id"])
    prior_guard = _guard(call)
    prior_actions = prior_guard["interaction_contract"]["cli_channel"]["next_cli_actions"]
    edit = {"wrong_owner": ["--claimed-by", "different-agent"],
            "deferred": ["--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z"],
            "unclaimed": ["--clear-claim"]}[invalidation]
    call("todo", "update", "--goal-id", GOAL, "--agent-id", AGENT,
         "--todo-id", added["todo_id"], *edit)
    # Losing the successor invalidates its settlement proof. The same Turn
    # can still review the original obligation from current canonical facts.
    guarded = _guard(call)
    assert guarded["heartbeat_receipt"]["settlement_identity"] == identity
    assert guarded["heartbeat_receipt"]["event_id"] == prior_guard["heartbeat_receipt"]["event_id"]
    obligation = guarded["autonomous_replan_obligation"]
    assert guarded["effective_action"] == "autonomous_replan_required"
    assert obligation["selection_binding"] == "heartbeat_receipt"
    assert obligation["obligation_id"] == identity["replan_obligation_id"]
    assert obligation["replan_context"]["obligation_id"] == identity["replan_obligation_id"]
    assert guarded.get("selected_todo") is None
    assert (guarded.get("autonomous_replan_obligation") or {}).get("resolution_mode") != "receipt_bound_replan_settlement"
    assert (guarded.get("replan_action_packet") or {}).get("settlement_only") is not True
    denied = call(*shlex.split(prior_actions[0])[1:], "--no-global-sync",
                  "--suppress-external-sinks", expected_code=1)
    assert denied.get("appended") is not True
    denied_spend = call(*shlex.split(prior_actions[1])[1:], expected_code=1)
    assert denied_spend.get("appended") is not True
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert not any(row.get("classification") == "quota_slot_spent" for row in rows)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_later_vision_replan_can_close_covered_frontier_and_settle_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    call, _, index = _fixture(tmp_path, monkeypatch, provider, later_vision=True, future_monitor=False)
    state = tmp_path / "project" / "ACTIVE_GOAL_STATE.md"
    # Terminal convergence requires explicit complete sources, never absence.
    state.write_text(state.read_text() + "\n## User Todo / Owner Review Reading Queue\n")
    covered = call("todo", "add", "--goal-id", GOAL, "--role", "agent", "--claimed-by", AGENT,
        "--text", "Observe the now covered source", "--task-class", "continuous_monitor",
        "--action-kind", "monitor", "--target-key", "covered-source", "--cadence", "30m",
        "--next-due-at", "2099-01-01T00:00:00Z", "--expires-at", "2099-01-02T00:00:00Z")
    call("todo", "complete", "--goal-id", GOAL, "--todo-id", covered["todo_id"],
        "--agent-id", AGENT, "--no-follow-up", "--evidence", "Declared source coverage is complete.")
    guard = _guard(call)
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    assert identity["binding_kind"] == "autonomous_replan"
    assert guard["autonomous_replan_obligation"]["triggers"][0]["kind"] == "vision_acceptance_gap"
    # A real empty-frontier CLI wake still receives the scoped next-step review.
    assert any("An empty Todo queue is not a scope limit" in item
               for item in guard["replan_action_packet"]["planning_guidance"])
    # The real provider/CLI entry delivers objective and evidence advice while
    # retaining the same independently covered frontier and single-debit path.
    guidance = " ".join(guard["replan_action_packet"]["planning_guidance"])
    assert "provisional agent-created candidate rules" in guidance
    assert "relax frozen acceptance" in guidance
    binding = ("--goal-id", GOAL, "--agent-id", AGENT,
               "--turn-instance-id", TURN, "--replan-obligation-id", identity["replan_obligation_id"])
    vision = tmp_path / "covered-vision.json"
    vision.write_text(json.dumps({
        "schema_version": "goal_vision_replan_contract_v0", "state": "no_followup",
        "vision_patch": {"acceptance_summary": "The independently accepted source outcome is covered."},
        "path_delta": {"schema_version": "goal_path_delta_v0", "outcome": "stop",
            "prior_assumption": "The source frontier still needs another bounded probe.",
            "observed_reality": "The declared coverage is complete and no successor remains.",
            "retained": ["the independently accepted source contract"],
            "evidence_refs": ["evidence:source-coverage"]},
    }))
    refreshed = call("refresh-state", *binding,
        "--classification", "covered_frontier_closeout", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--agent-vision-json", str(vision),
        "--progress-result-class", "no_followup", "--progress-coverage-scope-id", "source-coverage",
        "--progress-coverage-complete", "--progress-evidence-id", "evidence:source-coverage",
        "--no-global-sync", "--suppress-external-sinks")
    assert refreshed["settlement_progress"]["state"] == "spend_required"
    pending = _guard(call)
    assert pending["heartbeat_receipt"]["settlement_identity"] == identity
    assert pending["settlement_progress"]["state"] == "spend_required"
    assert pending.get("selected_todo") is None
    assert pending["should_run"] is True
    assert pending["normal_delivery_allowed"] is False
    cli = pending["interaction_contract"]["cli_channel"]
    plan = cli["settlement_plan"]
    assert plan["identity"] == identity
    assert [step["kind"] for step in plan["ordered_steps"]] == ["quota_spend"]
    command = pending["settlement_owed"]["command"]
    assert cli["next_cli_actions"] == [command]
    spent = call(*shlex.split(command)[1:])
    assert spent["appended"] is True
    assert spent["settlement_progress"]["state"] == "settled"
    assert call("quota", "spend-slot", *binding, "--slots", "1", "--source", "heartbeat", "--execute")["appended"] is False
    terminal = _guard(call, "turn-after-covered-vision-closeout")
    assert terminal["ok"] is True
    assert terminal["effective_action"] == "terminal_no_followup"
    assert terminal["should_run"] is False
    assert terminal.get("autonomous_replan_obligation") is None
    # A terminal execution frontier does not silently declare the Goal achieved.
    assert json.loads((tmp_path / "registry.json").read_text())["goals"][0]["status"] == "active"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert sum(row.get("classification") == "quota_slot_spent" for row in rows) == 1
